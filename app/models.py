"""Pydantic data models — the contracts between every component."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Timezone-aware UTC timestamp formatted as ``...Z`` (Zulu)."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------
class ClaimCategory(str, Enum):
    CONSULTATION = "CONSULTATION"
    DIAGNOSTIC = "DIAGNOSTIC"
    PHARMACY = "PHARMACY"
    DENTAL = "DENTAL"
    VISION = "VISION"
    ALTERNATIVE_MEDICINE = "ALTERNATIVE_MEDICINE"


class DocumentType(str, Enum):
    PRESCRIPTION = "PRESCRIPTION"
    HOSPITAL_BILL = "HOSPITAL_BILL"
    PHARMACY_BILL = "PHARMACY_BILL"
    LAB_REPORT = "LAB_REPORT"
    DIAGNOSTIC_REPORT = "DIAGNOSTIC_REPORT"
    DENTAL_REPORT = "DENTAL_REPORT"
    DISCHARGE_SUMMARY = "DISCHARGE_SUMMARY"
    UNKNOWN = "UNKNOWN"


class DocumentQuality(str, Enum):
    GOOD = "GOOD"
    DEGRADED = "DEGRADED"
    UNREADABLE = "UNREADABLE"


class Decision(str, Enum):
    APPROVED = "APPROVED"
    PARTIAL = "PARTIAL"
    REJECTED = "REJECTED"
    MANUAL_REVIEW = "MANUAL_REVIEW"


class StageStatus(str, Enum):
    OK = "OK"
    BLOCKED = "BLOCKED"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
class InputDocument(BaseModel):
    """An incoming document.

    The system can be driven from real uploads (file_bytes / mime_type) **or** from
    test-case JSON which already supplies pre-extracted ``content`` and a hint of
    the ``actual_type``. Both paths are first-class.
    """

    file_id: str
    file_name: Optional[str] = None
    actual_type: Optional[DocumentType] = None  # ground truth hint (test mode)
    quality: Optional[DocumentQuality] = None  # test-mode hint
    patient_name_on_doc: Optional[str] = None  # test-mode hint
    content: Optional[Dict[str, Any]] = None  # pre-extracted payload (test mode)
    file_bytes: Optional[bytes] = None  # real upload bytes
    mime_type: Optional[str] = None


class ClaimSubmission(BaseModel):
    member_id: str
    policy_id: str
    claim_category: ClaimCategory
    treatment_date: str  # ISO date
    claimed_amount: float
    hospital_name: Optional[str] = None
    ytd_claims_amount: float = 0.0
    claims_history: List[Dict[str, Any]] = Field(default_factory=list)
    documents: List[InputDocument]
    simulate_component_failure: bool = False  # for TC011
    submitted_on: Optional[str] = None  # ISO date, defaults to treatment_date

    class Config:
        use_enum_values = True


# ---------------------------------------------------------------------------
# Stage outputs (component contracts)
# ---------------------------------------------------------------------------
class VerificationIssue(BaseModel):
    code: str  # MISSING_REQUIRED, WRONG_TYPE_UPLOADED, UNREADABLE, IDENTITY_MISMATCH
    message: str
    file_id: Optional[str] = None
    expected: Optional[str] = None
    found: Optional[str] = None


class VerificationResult(BaseModel):
    status: StageStatus
    required_types: List[str]
    optional_types: List[str]
    uploaded_types: List[str]
    issues: List[VerificationIssue] = Field(default_factory=list)
    user_message: Optional[str] = None  # what the member sees when blocked


class ExtractedDocument(BaseModel):
    file_id: str
    document_type: DocumentType
    quality: DocumentQuality
    confidence: float = 1.0
    fields: Dict[str, Any] = Field(default_factory=dict)
    line_items: List[Dict[str, Any]] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    raw_extraction: Optional[str] = None


class ExtractionResult(BaseModel):
    status: StageStatus
    documents: List[ExtractedDocument] = Field(default_factory=list)
    issues: List[VerificationIssue] = Field(default_factory=list)
    user_message: Optional[str] = None


class FraudSignal(BaseModel):
    code: str
    severity: str  # LOW / MEDIUM / HIGH
    message: str
    evidence: Dict[str, Any] = Field(default_factory=dict)


class FraudResult(BaseModel):
    status: StageStatus
    score: float = 0.0  # 0-1
    signals: List[FraudSignal] = Field(default_factory=list)
    requires_manual_review: bool = False


class LineItemDecision(BaseModel):
    description: str
    amount: float
    approved_amount: float
    approved: bool
    reason: str


class AdjudicationResult(BaseModel):
    status: StageStatus
    decision: Decision
    approved_amount: float = 0.0
    claimed_amount: float
    reasons: List[str] = Field(default_factory=list)
    rejection_reasons: List[str] = Field(default_factory=list)
    line_item_decisions: List[LineItemDecision] = Field(default_factory=list)
    calculation_breakdown: List[str] = Field(default_factory=list)
    confidence_score: float = 1.0
    notes: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Trace
# ---------------------------------------------------------------------------
class TraceEvent(BaseModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    stage: str
    status: StageStatus
    summary: str
    details: Dict[str, Any] = Field(default_factory=dict)
    duration_ms: Optional[float] = None


class ClaimTrace(BaseModel):
    claim_id: str
    member_id: str
    started_at: str
    finished_at: Optional[str] = None
    events: List[TraceEvent] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Final response
# ---------------------------------------------------------------------------
class ClaimResponse(BaseModel):
    claim_id: str
    decision: Optional[Decision] = None  # None if blocked before adjudication
    approved_amount: float = 0.0
    claimed_amount: float
    confidence_score: float = 0.0
    user_message: Optional[str] = None
    reasons: List[str] = Field(default_factory=list)
    rejection_reasons: List[str] = Field(default_factory=list)
    line_item_decisions: List[LineItemDecision] = Field(default_factory=list)
    calculation_breakdown: List[str] = Field(default_factory=list)
    notes: List[str] = Field(default_factory=list)

    verification: Optional[VerificationResult] = None
    extraction: Optional[ExtractionResult] = None
    fraud: Optional[FraudResult] = None
    adjudication: Optional[AdjudicationResult] = None
    trace: ClaimTrace
