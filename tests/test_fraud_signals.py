"""Tests for the expanded fraud signal set."""
from datetime import date, timedelta

from app.agents.fraud import FraudAgent, _looks_valid_registration
from app.models import (
    ClaimSubmission,
    DocumentQuality,
    DocumentType,
    ExtractedDocument,
    ExtractionResult,
    InputDocument,
    StageStatus,
)
from app.policy import load_policy


def _claim(**overrides):
    base = dict(
        member_id="EMP001",
        policy_id="PLUM_GHI_2024",
        claim_category="CONSULTATION",
        treatment_date="2024-11-01",
        claimed_amount=1500.0,
        documents=[
            InputDocument(file_id="F1", actual_type="PRESCRIPTION"),
            InputDocument(file_id="F2", actual_type="HOSPITAL_BILL"),
        ],
    )
    base.update(overrides)
    return ClaimSubmission(**base)


def _extraction(*docs: ExtractedDocument) -> ExtractionResult:
    return ExtractionResult(status=StageStatus.OK, documents=list(docs))


def _prescription(reg=None, file_id="F1") -> ExtractedDocument:
    return ExtractedDocument(
        file_id=file_id,
        document_type=DocumentType.PRESCRIPTION,
        quality=DocumentQuality.GOOD,
        confidence=0.95,
        fields={"doctor_registration": reg} if reg is not None else {},
    )


def test_round_amount_pattern_fires_on_clean_thousands():
    fa = FraudAgent(load_policy())
    res = fa.evaluate(_claim(claimed_amount=10000.0), _extraction(_prescription("KA/45678/2015")))
    assert any(s.code == "ROUND_AMOUNT_PATTERN" for s in res.signals)


def test_round_amount_pattern_does_not_fire_below_threshold():
    fa = FraudAgent(load_policy())
    res = fa.evaluate(_claim(claimed_amount=4000.0), _extraction(_prescription("KA/45678/2015")))
    assert not any(s.code == "ROUND_AMOUNT_PATTERN" for s in res.signals)


def test_round_amount_pattern_does_not_fire_on_odd_amount():
    fa = FraudAgent(load_policy())
    res = fa.evaluate(_claim(claimed_amount=7547.0), _extraction(_prescription("KA/45678/2015")))
    assert not any(s.code == "ROUND_AMOUNT_PATTERN" for s in res.signals)


def test_future_treatment_date_fires_and_forces_review():
    fa = FraudAgent(load_policy())
    future = (date.today() + timedelta(days=10)).isoformat()
    res = fa.evaluate(
        _claim(treatment_date=future),
        _extraction(_prescription("KA/45678/2015")),
    )
    assert any(s.code == "FUTURE_TREATMENT_DATE" for s in res.signals)
    assert res.requires_manual_review is True


def test_monthly_velocity_exceeded_signal():
    fa = FraudAgent(load_policy())
    history = [
        {"claim_id": f"CLM_{i}", "date": "2024-10-15", "amount": 500.0}
        for i in range(7)  # 7 prior + current = 8, limit is 6
    ]
    res = fa.evaluate(
        _claim(claims_history=history, claimed_amount=1500.0),
        _extraction(_prescription("KA/45678/2015")),
    )
    assert any(s.code == "MONTHLY_VELOCITY_EXCEEDED" for s in res.signals)
    assert res.requires_manual_review is True


def test_duplicate_bill_amount_signal():
    fa = FraudAgent(load_policy())
    history = [
        {"claim_id": "CLM_X", "date": "2024-10-20", "amount": 1500.0, "provider": "X Clinic"}
    ]
    res = fa.evaluate(
        _claim(claims_history=history, claimed_amount=1500.0),
        _extraction(_prescription("KA/45678/2015")),
    )
    assert any(s.code == "DUPLICATE_BILL_AMOUNT" for s in res.signals)


def test_missing_doctor_registration_signal():
    fa = FraudAgent(load_policy())
    res = fa.evaluate(_claim(), _extraction(_prescription(reg=None)))
    assert any(s.code == "MISSING_DOCTOR_REGISTRATION" for s in res.signals)


def test_invalid_doctor_registration_format_signal():
    fa = FraudAgent(load_policy())
    res = fa.evaluate(_claim(), _extraction(_prescription(reg="ABC123")))
    assert any(s.code == "INVALID_REGISTRATION_FORMAT" for s in res.signals)


def test_valid_doctor_registration_passes_silently():
    fa = FraudAgent(load_policy())
    res = fa.evaluate(_claim(), _extraction(_prescription(reg="KA/45678/2015")))
    codes = {s.code for s in res.signals}
    assert "MISSING_DOCTOR_REGISTRATION" not in codes
    assert "INVALID_REGISTRATION_FORMAT" not in codes


def test_ayurveda_registration_recognised():
    assert _looks_valid_registration("AYUR/KL/2345/2019")
    assert _looks_valid_registration("KA/45678/2015")
    assert not _looks_valid_registration("XYZ-123")
    assert not _looks_valid_registration("")
    assert not _looks_valid_registration(None)


def test_weekend_high_value_signal():
    fa = FraudAgent(load_policy())
    # 2024-10-27 is a Sunday (weekday()==6)
    res = fa.evaluate(
        _claim(treatment_date="2024-10-27", claimed_amount=15000.0),
        _extraction(_prescription("KA/45678/2015")),
    )
    assert any(s.code == "WEEKEND_HIGH_VALUE" for s in res.signals)
