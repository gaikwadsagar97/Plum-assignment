"""End-to-end tests via the orchestrator using the assignment's 12 test cases."""
import json
from pathlib import Path

import pytest

from app.config import get_settings
from app.models import ClaimSubmission
from app.orchestrator import ClaimsOrchestrator


@pytest.fixture(scope="module")
def cases():
    p = Path(get_settings().TEST_CASES_FILE)
    return json.loads(p.read_text(encoding="utf-8"))["test_cases"]


@pytest.fixture(scope="module")
def orch():
    return ClaimsOrchestrator()


def _run(orch, tc):
    sub = ClaimSubmission(**tc["input"])
    return json.loads(orch.process(sub).model_dump_json())


def test_tc001_wrong_document(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC001")
    r = _run(orch, tc)
    assert r["decision"] is None  # blocked
    msg = r["user_message"]
    assert "PRESCRIPTION" in msg and "HOSPITAL_BILL" in msg


def test_tc002_unreadable_document(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC002")
    r = _run(orch, tc)
    assert r["decision"] is None
    assert "re-upload" in r["user_message"].lower() or "blurry" in r["user_message"].lower()


def test_tc003_identity_mismatch(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC003")
    r = _run(orch, tc)
    assert r["decision"] is None
    assert "Rajesh" in r["user_message"] and "Arjun" in r["user_message"]


def test_tc004_clean_consultation_approved(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC004")
    r = _run(orch, tc)
    assert r["decision"] == "APPROVED"
    assert abs(r["approved_amount"] - 1350.0) < 1
    assert r["confidence_score"] >= 0.85


def test_tc005_waiting_period_diabetes(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC005")
    r = _run(orch, tc)
    assert r["decision"] == "REJECTED"
    assert "WAITING_PERIOD" in r["rejection_reasons"]
    # eligible_from date must appear in message
    assert "2024-11-30" in r["user_message"] or "2024-11-30" in " ".join(r["reasons"])


def test_tc006_dental_partial(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC006")
    r = _run(orch, tc)
    assert r["decision"] == "PARTIAL"
    assert abs(r["approved_amount"] - 8000) < 1
    li = r["line_item_decisions"]
    assert any(d["description"] == "Root Canal Treatment" and d["approved"] for d in li)
    assert any(d["description"] == "Teeth Whitening" and not d["approved"] for d in li)


def test_tc007_mri_pre_auth_missing(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC007")
    r = _run(orch, tc)
    assert r["decision"] == "REJECTED"
    assert "PRE_AUTH_MISSING" in r["rejection_reasons"]


def test_tc008_per_claim_exceeded(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC008")
    r = _run(orch, tc)
    assert r["decision"] == "REJECTED"
    assert "PER_CLAIM_EXCEEDED" in r["rejection_reasons"]
    assert "5,000" in " ".join(r["reasons"]) or "5000" in " ".join(r["reasons"])


def test_tc009_fraud_manual_review(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC009")
    r = _run(orch, tc)
    assert r["decision"] == "MANUAL_REVIEW"
    assert any("MULTIPLE_SAME_DAY_CLAIMS" in s["code"] for s in r["fraud"]["signals"])


def test_tc010_network_discount_then_copay(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC010")
    r = _run(orch, tc)
    assert r["decision"] == "APPROVED"
    assert abs(r["approved_amount"] - 3240.0) < 1


def test_tc011_component_failure_graceful(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC011")
    r = _run(orch, tc)
    assert r["decision"] in {"APPROVED", "MANUAL_REVIEW"}
    # confidence should be lower than a clean approval
    assert r["confidence_score"] < 0.85
    assert any(
        ev["status"] in {"DEGRADED", "FAILED"} or "fail" in ev.get("summary", "").lower()
        for ev in r["trace"]["events"]
    )


def test_tc012_excluded_obesity(orch, cases):
    tc = next(c for c in cases if c["case_id"] == "TC012")
    r = _run(orch, tc)
    assert r["decision"] == "REJECTED"
    assert "EXCLUDED_CONDITION" in r["rejection_reasons"]
    assert r["confidence_score"] >= 0.90
