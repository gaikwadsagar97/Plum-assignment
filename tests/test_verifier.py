"""Tests for the Document Verifier."""
from app.agents.verifier import DocumentVerifier
from app.models import ClaimSubmission, InputDocument
from app.policy import load_policy


def _claim(category, doc_types):
    return ClaimSubmission(
        member_id="EMP001",
        policy_id="PLUM_GHI_2024",
        claim_category=category,
        treatment_date="2024-11-01",
        claimed_amount=1500,
        documents=[
            InputDocument(file_id=f"F{i}", file_name=f"doc{i}.jpg", actual_type=t)
            for i, t in enumerate(doc_types)
        ],
    )


def test_consultation_with_two_prescriptions_blocks():
    v = DocumentVerifier(load_policy())
    res = v.verify(_claim("CONSULTATION", ["PRESCRIPTION", "PRESCRIPTION"]))
    assert res.status.value == "BLOCKED"
    # message must name both the uploaded type and the missing one
    assert "PRESCRIPTION" in res.user_message
    assert "HOSPITAL_BILL" in res.user_message
    codes = {i.code for i in res.issues}
    assert "MISSING_REQUIRED" in codes


def test_consultation_with_correct_docs_passes():
    v = DocumentVerifier(load_policy())
    res = v.verify(_claim("CONSULTATION", ["PRESCRIPTION", "HOSPITAL_BILL"]))
    assert res.status.value == "OK"


def test_pharmacy_missing_pharmacy_bill():
    v = DocumentVerifier(load_policy())
    res = v.verify(_claim("PHARMACY", ["PRESCRIPTION"]))
    assert res.status.value == "BLOCKED"
    assert "PHARMACY_BILL" in res.user_message
