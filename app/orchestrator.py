"""Pipeline Orchestrator.

Sequences agents, collects a complete trace, and degrades gracefully when
individual components fail.

Pipeline:
    1. Document Verification (BLOCKING)
    2. Document Extraction (Gemini)  — degrade on failure
       — sync via ``process()``, async/parallel via ``process_async()``
    3. Cross-Document Validation (BLOCKING — identity mismatch)
    4. Fraud / Risk Scoring        — degrade on failure
    5. Adjudication (rules)        — never skipped
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Awaitable, Callable, Optional

from .agents.adjudicator import Adjudicator
from .agents.extractor import DocumentExtractor
from .agents.fraud import FraudAgent
from .agents.validator import CrossDocumentValidator
from .agents.verifier import DocumentVerifier
from .config import get_settings
from .llm import GeminiClient
from .models import (
    AdjudicationResult,
    ClaimResponse,
    ClaimSubmission,
    ClaimTrace,
    Decision,
    ExtractionResult,
    FraudResult,
    StageStatus,
    TraceEvent,
    VerificationResult,
    utc_now_iso,
)
from .policy import PolicyEngine, load_policy

logger = logging.getLogger(__name__)


class ClaimsOrchestrator:
    def __init__(
        self,
        policy: Optional[PolicyEngine] = None,
        llm: Optional[GeminiClient] = None,
    ):
        self.policy = policy or load_policy()
        self.llm = llm or GeminiClient()
        self.verifier = DocumentVerifier(self.policy)
        self.extractor = DocumentExtractor(self.llm)
        self.cross_validator = CrossDocumentValidator(self.policy)
        self.fraud_agent = FraudAgent(self.policy)
        self.adjudicator = Adjudicator(self.policy)
        self.settings = get_settings()

    # ------------------------------------------------------------------
    def process(self, claim: ClaimSubmission) -> ClaimResponse:
        """Synchronous pipeline. Documents are extracted serially."""
        return self._run_pipeline(
            claim,
            extract=lambda: self.extractor.extract_all(
                claim.documents, simulate_failure=claim.simulate_component_failure
            ),
        )

    async def process_async(self, claim: ClaimSubmission) -> ClaimResponse:
        """Async pipeline. Document extraction fans out in parallel.

        For multi-document claims this can roughly halve wall-clock time
        because Gemini calls are I/O-bound and easily overlapped.
        """
        # We still call the synchronous ``_run_pipeline`` body, but feed it
        # an extraction step that awaits the async extractor.
        result_holder: list[ExtractionResult] = []

        async def _extract_async():
            res = await self.extractor.extract_all_async(
                claim.documents, simulate_failure=claim.simulate_component_failure
            )
            result_holder.append(res)
            return res

        # Pre-run the async extraction so the rest of the pipeline can be
        # plain-sync (verification, fraud, adjudication are all CPU-bound
        # rules and don't benefit from async).
        await _extract_async()
        prefetched = result_holder[0]
        return self._run_pipeline(claim, extract=lambda: prefetched)

    # ------------------------------------------------------------------
    def _run_pipeline(
        self,
        claim: ClaimSubmission,
        *,
        extract: Callable[[], ExtractionResult],
    ) -> ClaimResponse:
        claim_id = f"CLM_{uuid.uuid4().hex[:10].upper()}"
        trace = ClaimTrace(
            claim_id=claim_id,
            member_id=claim.member_id,
            started_at=utc_now_iso(),
        )

        verification: Optional[VerificationResult] = None
        extraction: Optional[ExtractionResult] = None
        fraud: Optional[FraudResult] = None
        adjudication: Optional[AdjudicationResult] = None

        # ---- Stage 1: document verification ---------------------------
        verification = self._run_stage(
            trace, "document_verification",
            lambda: self.verifier.verify(claim),
            on_fail=lambda e: VerificationResult(
                status=StageStatus.FAILED,
                required_types=[], optional_types=[], uploaded_types=[],
                user_message=f"Verification component failed: {e}",
            ),
        )

        if verification.status == StageStatus.BLOCKED:
            return self._finalize(
                claim, claim_id, trace,
                verification=verification,
                user_message=verification.user_message,
                blocked=True,
            )

        # ---- Stage 2: extraction --------------------------------------
        extraction = self._run_stage(
            trace, "document_extraction",
            extract,
            on_fail=lambda e: ExtractionResult(
                status=StageStatus.FAILED,
                documents=[],
                user_message=f"Extraction failed: {e}",
            ),
        )

        if extraction.status == StageStatus.BLOCKED:
            # unreadable documents — ask member to re-upload
            return self._finalize(
                claim, claim_id, trace,
                verification=verification,
                extraction=extraction,
                user_message=extraction.user_message,
                blocked=True,
            )

        # ---- Stage 3: cross-document validation -----------------------
        cross = self._run_stage(
            trace, "cross_document_validation",
            lambda: self.cross_validator.validate(claim, extraction),
            on_fail=lambda e: VerificationResult(
                status=StageStatus.FAILED,
                required_types=[], optional_types=[], uploaded_types=[],
                user_message=f"Cross-validation failed: {e}",
            ),
        )
        if cross.status == StageStatus.BLOCKED:
            return self._finalize(
                claim, claim_id, trace,
                verification=verification,
                extraction=extraction,
                user_message=cross.user_message,
                blocked=True,
                extra_user_message_label="Cross-document",
            )

        # ---- Stage 4: fraud -------------------------------------------
        fraud = self._run_stage(
            trace, "fraud_detection",
            lambda: self.fraud_agent.evaluate(claim, extraction),
            on_fail=lambda e: FraudResult(status=StageStatus.FAILED, score=0.0, signals=[]),
        )

        # ---- Stage 5: adjudication ------------------------------------
        adjudication = self._run_stage(
            trace, "adjudication",
            lambda: self.adjudicator.adjudicate(claim, extraction, fraud),
            on_fail=lambda e: AdjudicationResult(
                status=StageStatus.FAILED,
                decision=Decision.MANUAL_REVIEW,
                approved_amount=0.0,
                claimed_amount=claim.claimed_amount,
                reasons=[f"Adjudication crashed: {e}. Routed to manual review."],
                confidence_score=0.3,
                notes=["Manual review required (adjudicator failure)."],
            ),
        )

        # If anything degraded, surface that in notes / reduce confidence
        if extraction.status == StageStatus.DEGRADED or fraud.status == StageStatus.FAILED:
            adjudication.notes.append(
                "One or more pipeline components degraded. Manual review recommended."
            )
            adjudication.confidence_score = round(
                max(0.0, adjudication.confidence_score - 0.15), 2
            )

        return self._finalize(
            claim, claim_id, trace,
            verification=verification,
            extraction=extraction,
            fraud=fraud,
            adjudication=adjudication,
        )

    # ------------------------------------------------------------------
    def _run_stage(self, trace: ClaimTrace, stage: str, fn, *, on_fail):
        t0 = time.perf_counter()
        try:
            result = fn()
            duration = (time.perf_counter() - t0) * 1000
            trace.events.append(
                TraceEvent(
                    stage=stage,
                    status=getattr(result, "status", StageStatus.OK),
                    summary=self._summarize(stage, result),
                    details=self._safe_dump(result),
                    duration_ms=round(duration, 2),
                )
            )
            return result
        except Exception as e:  # noqa: BLE001
            logger.exception("Stage %s crashed", stage)
            duration = (time.perf_counter() - t0) * 1000
            fallback = on_fail(e)
            trace.events.append(
                TraceEvent(
                    stage=stage,
                    status=StageStatus.FAILED,
                    summary=f"{stage} failed: {e}",
                    details={"error": str(e), "fallback_used": True},
                    duration_ms=round(duration, 2),
                )
            )
            return fallback

    @staticmethod
    def _summarize(stage: str, result) -> str:
        if hasattr(result, "decision"):
            return f"{stage} → {result.decision} (₹{getattr(result, 'approved_amount', 0):,.2f})"
        if hasattr(result, "issues") and result.issues:
            return f"{stage} → {result.status} ({len(result.issues)} issue(s))"
        return f"{stage} → {getattr(result, 'status', 'OK')}"

    @staticmethod
    def _safe_dump(obj) -> dict:
        try:
            return json.loads(obj.model_dump_json())
        except Exception:  # noqa: BLE001
            return {"_repr": str(obj)}

    # ------------------------------------------------------------------
    def _finalize(
        self,
        claim: ClaimSubmission,
        claim_id: str,
        trace: ClaimTrace,
        *,
        verification: Optional[VerificationResult] = None,
        extraction: Optional[ExtractionResult] = None,
        fraud: Optional[FraudResult] = None,
        adjudication: Optional[AdjudicationResult] = None,
        user_message: Optional[str] = None,
        blocked: bool = False,
        extra_user_message_label: Optional[str] = None,
    ) -> ClaimResponse:
        trace.finished_at = utc_now_iso()

        if blocked:
            response = ClaimResponse(
                claim_id=claim_id,
                decision=None,
                approved_amount=0.0,
                claimed_amount=claim.claimed_amount,
                confidence_score=1.0,  # confident the *block* is correct
                user_message=user_message,
                reasons=["Claim halted before adjudication."]
                + ([extra_user_message_label] if extra_user_message_label else []),
                verification=verification,
                extraction=extraction,
                fraud=fraud,
                adjudication=None,
                trace=trace,
            )
        else:
            assert adjudication is not None
            response = ClaimResponse(
                claim_id=claim_id,
                decision=adjudication.decision,
                approved_amount=adjudication.approved_amount,
                claimed_amount=adjudication.claimed_amount,
                confidence_score=adjudication.confidence_score,
                user_message=self._user_message_for_decision(adjudication),
                reasons=adjudication.reasons,
                rejection_reasons=adjudication.rejection_reasons,
                line_item_decisions=adjudication.line_item_decisions,
                calculation_breakdown=adjudication.calculation_breakdown,
                notes=adjudication.notes,
                verification=verification,
                extraction=extraction,
                fraud=fraud,
                adjudication=adjudication,
                trace=trace,
            )

        # persist trace to disk
        try:
            path = self.settings.TRACE_DIR / f"{claim_id}.json"
            path.write_text(response.model_dump_json(indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            logger.exception("Failed to persist trace for %s", claim_id)

        return response

    @staticmethod
    def _user_message_for_decision(adj: AdjudicationResult) -> str:
        d = adj.decision
        if d == Decision.APPROVED:
            return (
                f"Your claim has been approved for ₹{adj.approved_amount:,.2f}. "
                + " ".join(adj.notes)
            ).strip()
        if d == Decision.PARTIAL:
            return (
                f"Your claim was partially approved for ₹{adj.approved_amount:,.2f}. "
                "Some line items were not covered — see the itemised decisions."
            )
        if d == Decision.REJECTED:
            return "Your claim has been rejected. Reason(s): " + "; ".join(adj.reasons)
        return (
            "Your claim has been routed for manual review. We'll get back to you "
            "shortly. " + " ".join(adj.reasons)
        )
