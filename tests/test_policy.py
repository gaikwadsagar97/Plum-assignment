"""Tests for the PolicyEngine."""
from app.policy import load_policy


def test_member_lookup():
    p = load_policy()
    assert p.get_member("EMP001")["name"] == "Rajesh Kumar"
    assert p.get_member("UNKNOWN") is None


def test_required_documents():
    p = load_policy()
    assert "PRESCRIPTION" in p.required_documents("CONSULTATION")
    assert "HOSPITAL_BILL" in p.required_documents("CONSULTATION")
    assert "PRESCRIPTION" in p.required_documents("PHARMACY")


def test_waiting_period_diabetes():
    p = load_policy()
    # EMP005 joined 2024-09-01; diabetes claim on 2024-10-15 → only 44 days
    v = p.waiting_period_violation("EMP005", "2024-10-15", "Type 2 Diabetes Mellitus")
    assert v is not None
    assert v["rule"] == "SPECIFIC_CONDITION_WAITING_PERIOD"
    assert v["required_days"] == 90


def test_waiting_period_passes_for_old_member():
    p = load_policy()
    # EMP001 joined 2024-04-01; viral fever later → no waiting issue
    v = p.waiting_period_violation("EMP001", "2024-11-01", "Viral Fever")
    assert v is None


def test_excluded_obesity():
    p = load_policy()
    assert p.is_excluded_condition("Morbid Obesity — BMI 37") is not None
    assert p.is_excluded_condition("Bariatric Consultation") is not None


def test_per_claim_limit():
    p = load_policy()
    assert p.per_claim_limit() == 5000


def test_pre_auth_for_mri():
    p = load_policy()
    flagged = p.needs_pre_auth(
        "DIAGNOSTIC", [{"description": "MRI Lumbar Spine", "amount": 15000}]
    )
    assert len(flagged) == 1


def test_pre_auth_skipped_for_low_value_mri():
    p = load_policy()
    flagged = p.needs_pre_auth(
        "DIAGNOSTIC", [{"description": "MRI Lumbar Spine", "amount": 5000}]
    )
    assert flagged == []


def test_network_hospital_match():
    p = load_policy()
    assert p.is_network_hospital("Apollo Hospitals")
    assert p.is_network_hospital("Fortis Healthcare, Bengaluru")
    assert not p.is_network_hospital("Random Clinic")


def test_dental_excluded_procedure():
    p = load_policy()
    assert p.line_item_excluded("DENTAL", "Teeth Whitening") is not None
    assert p.line_item_excluded("DENTAL", "Root Canal Treatment") is None
