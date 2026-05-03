"""Document Verification Agent.

Responsibility:
    Decide *before* any LLM extraction or claim adjudication whether the
    member uploaded the right kinds of documents for their claim category.

Contract:
    Input:  ClaimSubmission, PolicyEngine
    Output: VerificationResult
              - status=BLOCKED if anything is wrong (member is shown a
                specific message naming what they uploaded vs what is
                required)
              - status=OK otherwise
    Errors: Pure logic; cannot raise.
"""
from __future__ import annotations

from typing import List

from ..models import (
    ClaimSubmission,
    DocumentType,
    StageStatus,
    VerificationIssue,
    VerificationResult,
)
from ..policy import PolicyEngine

_TYPE_HUMAN = {
    "PRESCRIPTION": "doctor's prescription",
    "HOSPITAL_BILL": "hospital bill / invoice",
    "PHARMACY_BILL": "pharmacy bill",
    "LAB_REPORT": "lab / pathology report",
    "DIAGNOSTIC_REPORT": "diagnostic / imaging report",
    "DENTAL_REPORT": "dental report",
    "DISCHARGE_SUMMARY": "hospital discharge summary",
    "UNKNOWN": "unrecognised document",
}


def _human(t: str) -> str:
    return _TYPE_HUMAN.get(t, t.replace("_", " ").lower())


class DocumentVerifier:
    def __init__(self, policy: PolicyEngine):
        self.policy = policy

    def verify(self, claim: ClaimSubmission) -> VerificationResult:
        category = (
            claim.claim_category
            if isinstance(claim.claim_category, str)
            else claim.claim_category.value
        )
        required = self.policy.required_documents(category)
        optional = self.policy.optional_documents(category)
        allowed = set(required) | set(optional)

        uploaded_types: List[str] = []
        issues: List[VerificationIssue] = []

        for doc in claim.documents:
            t = (
                doc.actual_type.value
                if isinstance(doc.actual_type, DocumentType)
                else (doc.actual_type or "UNKNOWN")
            )
            uploaded_types.append(t)

        # ---- Missing required docs --------------------------------------
        missing = [r for r in required if r not in uploaded_types]
        for m in missing:
            issues.append(
                VerificationIssue(
                    code="MISSING_REQUIRED",
                    message=(
                        f"Your {category.lower()} claim needs a {_human(m)} "
                        f"({m}), but none was uploaded."
                    ),
                    expected=m,
                )
            )

        # ---- Wrong type uploaded (extra) --------------------------------
        # If the user uploaded only docs that don't satisfy the requirement
        # call out each one specifically.
        for doc, t in zip(claim.documents, uploaded_types):
            if t not in allowed and t != "UNKNOWN":
                issues.append(
                    VerificationIssue(
                        code="WRONG_TYPE_UPLOADED",
                        message=(
                            f"You uploaded a {_human(t)} ({t}) named "
                            f"'{doc.file_name or doc.file_id}'. This document "
                            f"type is not accepted for a {category.lower()} "
                            f"claim. Required: "
                            f"{', '.join(_human(r) for r in required)}."
                        ),
                        file_id=doc.file_id,
                        found=t,
                        expected=", ".join(required),
                    )
                )

        # ---- Duplicates of the same required type when one is missing ---
        # e.g. two PRESCRIPTIONs uploaded but HOSPITAL_BILL missing -> tell
        # the member exactly what they actually sent and what is missing.
        if missing:
            counts: dict[str, int] = {}
            for t in uploaded_types:
                counts[t] = counts.get(t, 0) + 1
            duplicates = [t for t, c in counts.items() if c > 1 and t in allowed]
            for d in duplicates:
                issues.append(
                    VerificationIssue(
                        code="DUPLICATE_TYPE",
                        message=(
                            f"You uploaded {counts[d]} copies of a {_human(d)} "
                            f"({d}). Only one is needed; please also upload the "
                            f"missing {', '.join(_human(m) for m in missing)}."
                        ),
                        found=d,
                    )
                )

        if issues:
            user_message = self._build_user_message(category, required, uploaded_types, issues)
            return VerificationResult(
                status=StageStatus.BLOCKED,
                required_types=required,
                optional_types=optional,
                uploaded_types=uploaded_types,
                issues=issues,
                user_message=user_message,
            )

        return VerificationResult(
            status=StageStatus.OK,
            required_types=required,
            optional_types=optional,
            uploaded_types=uploaded_types,
            issues=[],
            user_message=None,
        )

    @staticmethod
    def _build_user_message(
        category: str,
        required: List[str],
        uploaded: List[str],
        issues: List[VerificationIssue],
    ) -> str:
        lines = [
            f"We can't process your {category.lower()} claim yet because of a "
            f"document problem:",
            "",
        ]
        for i, issue in enumerate(issues, 1):
            lines.append(f"  {i}. {issue.message}")
        lines.append("")
        lines.append(
            "Required documents for "
            f"{category.lower()}: "
            f"{', '.join(_human(r) for r in required)}."
        )
        lines.append(
            "You uploaded: "
            f"{', '.join(_human(u) for u in uploaded) if uploaded else 'nothing'}."
        )
        lines.append("Please re-submit with the correct documents.")
        return "\n".join(lines)
