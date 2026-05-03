"""Fraud / Risk Agent.

Responsibility:
    Score the claim for fraud signals based on submission patterns,
    document content, and policy thresholds. Emits MANUAL_REVIEW
    recommendation when warranted.

Signals emitted:
    - MULTIPLE_SAME_DAY_CLAIMS    same-day claim count breaches policy limit
    - MULTIPLE_PROVIDERS_SAME_DAY 2+ distinct providers on the same day
    - HIGH_VALUE_CLAIM            claimed amount over auto-review threshold
    - MONTHLY_VELOCITY_EXCEEDED   > monthly_claims_limit in last 30 days
    - DUPLICATE_BILL_AMOUNT       same amount as a recent claim
    - ROUND_AMOUNT_PATTERN        suspiciously round high-value amount
    - FUTURE_TREATMENT_DATE       treatment date is in the future
    - WEEKEND_HIGH_VALUE          high-value claim on a weekend
    - MISSING_DOCTOR_REGISTRATION prescription with no/invalid registration
    - INVALID_REGISTRATION_FORMAT registration doesn't match Indian formats
    - DOCUMENT_ALTERATION         doc warnings mention alteration/correction

Contract:
    Input:  ClaimSubmission, ExtractionResult, PolicyEngine
    Output: FraudResult
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import List, Optional

from ..models import (
    ClaimSubmission,
    DocumentType,
    ExtractionResult,
    FraudResult,
    FraudSignal,
    StageStatus,
)
from ..policy import PolicyEngine


# Indian medical-council registration formats (per sample_documents_guide.md).
# State code (2 letters) / digits / 4-digit year, OR Ayurveda national format.
_REG_PATTERNS = [
    re.compile(r"^[A-Z]{2}/\d{3,6}/\d{4}$"),                      # KA/45678/2015
    re.compile(r"^AYUR/[A-Z]{2}/\d{3,6}/\d{4}$"),                 # AYUR/KL/2345/2019
]


def _looks_valid_registration(reg: Optional[str]) -> bool:
    if not reg:
        return False
    s = str(reg).strip().upper().replace(" ", "")
    return any(p.match(s) for p in _REG_PATTERNS)


def _parse_iso(s: Optional[str]) -> Optional[date]:
    if not s:
        return None
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


class FraudAgent:
    def __init__(self, policy: PolicyEngine):
        self.policy = policy

    def evaluate(
        self, claim: ClaimSubmission, extraction: ExtractionResult
    ) -> FraudResult:
        rules = self.policy.fraud_rules()
        signals: List[FraudSignal] = []
        score = 0.0

        treatment_date = _parse_iso(claim.treatment_date)

        # ---- Same-day claim count -------------------------------------
        same_day_limit = int(rules.get("same_day_claims_limit", 2))
        same_day = [
            h for h in claim.claims_history
            if str(h.get("date", "")).startswith(claim.treatment_date[:10])
        ]
        # The current claim counts as +1
        if len(same_day) + 1 > same_day_limit:
            signals.append(
                FraudSignal(
                    code="MULTIPLE_SAME_DAY_CLAIMS",
                    severity="HIGH",
                    message=(
                        f"This is claim #{len(same_day) + 1} from this member on "
                        f"{claim.treatment_date}. Policy limit is {same_day_limit} "
                        "same-day claims."
                    ),
                    evidence={
                        "same_day_count": len(same_day) + 1,
                        "limit": same_day_limit,
                        "prior_claims": same_day,
                    },
                )
            )
            score += 0.55

        # ---- Multiple distinct providers same day ---------------------
        providers = {h.get("provider") for h in same_day if h.get("provider")}
        if len(providers) >= 2:
            signals.append(
                FraudSignal(
                    code="MULTIPLE_PROVIDERS_SAME_DAY",
                    severity="MEDIUM",
                    message=(
                        f"Claims at {len(providers)} different providers on the "
                        "same day: " + ", ".join(sorted(providers))
                    ),
                    evidence={"providers": sorted(providers)},
                )
            )
            score += 0.20

        # ---- High-value threshold -------------------------------------
        auto_review = float(rules.get("auto_manual_review_above", 25000))
        if claim.claimed_amount >= auto_review:
            signals.append(
                FraudSignal(
                    code="HIGH_VALUE_CLAIM",
                    severity="MEDIUM",
                    message=(
                        f"Claimed amount ₹{claim.claimed_amount:,.0f} ≥ auto-review "
                        f"threshold ₹{auto_review:,.0f}."
                    ),
                    evidence={
                        "claimed_amount": claim.claimed_amount,
                        "threshold": auto_review,
                    },
                )
            )
            score += 0.30

        # ---- Monthly velocity (rolling 30 days) -----------------------
        monthly_limit = int(rules.get("monthly_claims_limit", 6))
        if treatment_date is not None:
            window_start = treatment_date - timedelta(days=30)
            recent = [
                h for h in claim.claims_history
                if (d := _parse_iso(h.get("date"))) and window_start <= d <= treatment_date
            ]
            if len(recent) + 1 > monthly_limit:
                signals.append(
                    FraudSignal(
                        code="MONTHLY_VELOCITY_EXCEEDED",
                        severity="HIGH",
                        message=(
                            f"{len(recent) + 1} claims in the last 30 days "
                            f"(policy limit: {monthly_limit})."
                        ),
                        evidence={
                            "rolling_30d_count": len(recent) + 1,
                            "limit": monthly_limit,
                        },
                    )
                )
                score += 0.35

        # ---- Duplicate bill amount in recent history ------------------
        recent_amounts = [
            (h.get("date"), float(h.get("amount") or 0))
            for h in claim.claims_history
            if h.get("amount") is not None
        ]
        dup_matches = [
            (d, a) for d, a in recent_amounts
            if abs(a - float(claim.claimed_amount)) < 0.01 and a > 0
        ]
        if dup_matches:
            signals.append(
                FraudSignal(
                    code="DUPLICATE_BILL_AMOUNT",
                    severity="MEDIUM",
                    message=(
                        f"Claimed amount ₹{claim.claimed_amount:,.2f} matches "
                        f"{len(dup_matches)} prior claim(s) by this member."
                    ),
                    evidence={"matches": dup_matches},
                )
            )
            score += 0.15

        # ---- Round-amount pattern -------------------------------------
        # Suspiciously round amounts on high-value claims are a known
        # fabricated-bill heuristic (real Indian bills rarely hit a clean
        # multiple of 1,000 above ₹5k).
        amt = float(claim.claimed_amount)
        if amt >= 5000 and amt == round(amt) and int(amt) % 1000 == 0:
            signals.append(
                FraudSignal(
                    code="ROUND_AMOUNT_PATTERN",
                    severity="LOW",
                    message=(
                        f"Claimed amount ₹{amt:,.0f} is an exact multiple of "
                        "₹1,000 — common in fabricated bills."
                    ),
                    evidence={"claimed_amount": amt},
                )
            )
            score += 0.05

        # ---- Future treatment date ------------------------------------
        if treatment_date is not None and treatment_date > date.today():
            signals.append(
                FraudSignal(
                    code="FUTURE_TREATMENT_DATE",
                    severity="HIGH",
                    message=(
                        f"Treatment date {treatment_date.isoformat()} is in the "
                        "future. This is not possible for a legitimate claim."
                    ),
                    evidence={"treatment_date": treatment_date.isoformat()},
                )
            )
            score += 0.50

        # ---- Weekend high-value claim ---------------------------------
        # Most Indian out-patient clinics are closed Sundays; weekend
        # high-value claims warrant a second look.
        if treatment_date is not None and treatment_date.weekday() == 6 and amt >= auto_review / 2:
            signals.append(
                FraudSignal(
                    code="WEEKEND_HIGH_VALUE",
                    severity="LOW",
                    message=(
                        f"High-value claim (₹{amt:,.0f}) on a Sunday "
                        f"({treatment_date.isoformat()}) — verify provider was open."
                    ),
                    evidence={
                        "treatment_date": treatment_date.isoformat(),
                        "weekday": treatment_date.strftime("%A"),
                    },
                )
            )
            score += 0.05

        # ---- Doctor registration validation (prescriptions) -----------
        for d in extraction.documents:
            if d.document_type != DocumentType.PRESCRIPTION:
                continue
            reg = (d.fields or {}).get("doctor_registration")
            if not reg:
                signals.append(
                    FraudSignal(
                        code="MISSING_DOCTOR_REGISTRATION",
                        severity="LOW",
                        message=(
                            f"Prescription {d.file_id} has no doctor registration "
                            "number. Required for verification."
                        ),
                        evidence={"file_id": d.file_id},
                    )
                )
                score += 0.05
            elif not _looks_valid_registration(str(reg)):
                signals.append(
                    FraudSignal(
                        code="INVALID_REGISTRATION_FORMAT",
                        severity="MEDIUM",
                        message=(
                            f"Doctor registration '{reg}' on {d.file_id} does not "
                            "match a known Indian medical-council format "
                            "(e.g. KA/45678/2015 or AYUR/KL/2345/2019)."
                        ),
                        evidence={"file_id": d.file_id, "registration": reg},
                    )
                )
                score += 0.10

        # ---- Document alteration warnings -----------------------------
        for d in extraction.documents:
            for w in d.warnings:
                if "alter" in w.lower() or "correction" in w.lower():
                    signals.append(
                        FraudSignal(
                            code="DOCUMENT_ALTERATION",
                            severity="HIGH",
                            message=f"Document {d.file_id}: {w}",
                            evidence={"file_id": d.file_id},
                        )
                    )
                    score += 0.20

        score = min(score, 1.0)
        threshold = float(rules.get("fraud_score_manual_review_threshold", 0.80))
        manual_codes = {
            "MULTIPLE_SAME_DAY_CLAIMS",
            "MONTHLY_VELOCITY_EXCEEDED",
            "FUTURE_TREATMENT_DATE",
            "DOCUMENT_ALTERATION",
        }
        requires_review = (
            score >= threshold
            or any(s.code in manual_codes for s in signals)
            or claim.claimed_amount >= auto_review
        )

        return FraudResult(
            status=StageStatus.OK,
            score=score,
            signals=signals,
            requires_manual_review=requires_review,
        )
