"""Streamlit UI for Plum Claims AI.

Two tabs:
    1. Submit a Claim — pick a member, category, upload documents.
    2. Run Test Suite — execute the assignment's 12 test cases and show
       pass/fail with full traces.

The UI calls the orchestrator in-process (no need to spin up the API).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import streamlit as st

# Make the project root importable when running `streamlit run ui/streamlit_app.py`
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.models import ClaimSubmission, InputDocument  # noqa: E402
from app.orchestrator import ClaimsOrchestrator  # noqa: E402
from app.policy import load_policy  # noqa: E402

st.set_page_config(page_title="Plum Claims AI", page_icon="🩺", layout="wide")


@st.cache_resource
def get_orchestrator() -> ClaimsOrchestrator:
    return ClaimsOrchestrator()


@st.cache_resource
def get_policy():
    return load_policy()


# ---------------------------------------------------------------------------
def render_decision(resp: dict):
    decision = resp.get("decision")
    color = {
        "APPROVED": "#16a34a",
        "PARTIAL": "#f59e0b",
        "REJECTED": "#dc2626",
        "MANUAL_REVIEW": "#3b82f6",
        None: "#6b7280",
    }.get(decision, "#6b7280")
    label = decision or "BLOCKED"
    st.markdown(
        f"<div style='padding:18px;border-radius:10px;background:{color};"
        f"color:white;font-size:22px;font-weight:600'>"
        f"Decision: {label} &nbsp;•&nbsp; Approved: ₹{resp.get('approved_amount', 0):,.2f} "
        f"of ₹{resp.get('claimed_amount', 0):,.2f} &nbsp;•&nbsp; "
        f"Confidence: {resp.get('confidence_score', 0):.2f}"
        f"</div>",
        unsafe_allow_html=True,
    )

    if resp.get("user_message"):
        st.info(resp["user_message"])

    cols = st.columns(2)
    with cols[0]:
        if resp.get("reasons"):
            st.subheader("Reasons")
            for r in resp["reasons"]:
                st.markdown(f"- {r}")
        if resp.get("rejection_reasons"):
            st.subheader("Rejection codes")
            st.code(", ".join(resp["rejection_reasons"]))
        if resp.get("notes"):
            st.subheader("Notes")
            for n in resp["notes"]:
                st.markdown(f"- {n}")

    with cols[1]:
        if resp.get("calculation_breakdown"):
            st.subheader("Calculation breakdown")
            for line in resp["calculation_breakdown"]:
                st.markdown(f"- {line}")
        if resp.get("line_item_decisions"):
            st.subheader("Line items")
            st.dataframe(resp["line_item_decisions"], hide_index=True)

    with st.expander("🔬 Full trace (every stage, every check)"):
        for ev in resp.get("trace", {}).get("events", []):
            st.markdown(
                f"**{ev['stage']}** — {ev['status']} "
                f"({ev.get('duration_ms', 0):.1f} ms)"
            )
            st.caption(ev.get("summary", ""))
            st.json(ev.get("details", {}), expanded=False)

    with st.expander("🧾 Raw response JSON"):
        st.json(resp)


def submit_tab():
    st.header("Submit a claim")
    policy = get_policy()
    members = list(policy._members.values())  # noqa: SLF001
    member_options = {f"{m['member_id']} — {m['name']} ({m['relationship']})": m["member_id"] for m in members}

    with st.form("claim_form", clear_on_submit=False):
        col1, col2 = st.columns(2)
        with col1:
            member_label = st.selectbox("Member", list(member_options.keys()))
            category = st.selectbox(
                "Claim category",
                ["CONSULTATION", "DIAGNOSTIC", "PHARMACY", "DENTAL", "VISION", "ALTERNATIVE_MEDICINE"],
            )
            treatment_date = st.date_input("Treatment date").isoformat()
        with col2:
            claimed_amount = st.number_input("Claimed amount (₹)", min_value=0.0, value=1500.0, step=100.0)
            hospital_name = st.text_input("Hospital name (optional)", "")
            ytd = st.number_input("Year-to-date claims (₹)", min_value=0.0, value=0.0, step=500.0)

        st.markdown("**Upload documents**")
        files = st.file_uploader(
            "Add one or more documents (images / PDFs)",
            type=["jpg", "jpeg", "png", "pdf"],
            accept_multiple_files=True,
        )
        declared_types: list[str] = []
        if files:
            type_options = [
                "PRESCRIPTION", "HOSPITAL_BILL", "PHARMACY_BILL", "LAB_REPORT",
                "DIAGNOSTIC_REPORT", "DENTAL_REPORT", "DISCHARGE_SUMMARY",
            ]
            for f in files:
                declared_types.append(
                    st.selectbox(f"Type for `{f.name}`", type_options, key=f"type_{f.name}")
                )

        submitted = st.form_submit_button("Submit claim")

    if submitted:
        if not files:
            st.error("Please upload at least one document.")
            return

        member_id = member_options[member_label]
        docs: list[InputDocument] = []
        for i, f in enumerate(files):
            docs.append(
                InputDocument(
                    file_id=f"F{i+1:03d}",
                    file_name=f.name,
                    actual_type=declared_types[i],
                    file_bytes=f.getvalue(),
                    mime_type=f.type or "image/jpeg",
                )
            )
        sub = ClaimSubmission(
            member_id=member_id,
            policy_id=policy.policy_id,
            claim_category=category,
            treatment_date=treatment_date,
            claimed_amount=claimed_amount,
            hospital_name=hospital_name or None,
            ytd_claims_amount=ytd,
            documents=docs,
        )
        with st.spinner("Running multi-agent pipeline…"):
            resp = json.loads(get_orchestrator().process(sub).model_dump_json())
        render_decision(resp)


def eval_tab():
    st.header("Run the 12 test cases")
    settings = get_settings()
    cases = json.loads(Path(settings.TEST_CASES_FILE).read_text(encoding="utf-8"))["test_cases"]

    if st.button("▶ Run all test cases"):
        results = []
        progress = st.progress(0.0, text="Running…")
        orch = get_orchestrator()
        for i, tc in enumerate(cases, 1):
            progress.progress(i / len(cases), text=f"Running {tc['case_id']}…")
            sub = ClaimSubmission(**tc["input"])
            resp = json.loads(orch.process(sub).model_dump_json())
            results.append({"case": tc, "response": resp})
        st.session_state["results"] = results
        progress.empty()

    results = st.session_state.get("results")
    if not results:
        st.info("Click ▶ to run.")
        return

    summary_rows = []
    for r in results:
        tc = r["case"]
        resp = r["response"]
        expected = tc["expected"].get("decision")
        actual = resp.get("decision")
        match = (
            "✅" if (expected == actual or (expected is None and actual is None)) else "❌"
        )
        summary_rows.append(
            {
                "ID": tc["case_id"],
                "Case": tc["case_name"],
                "Expected": expected or "(blocked)",
                "Got": actual or "(blocked)",
                "Approved ₹": resp.get("approved_amount", 0),
                "Confidence": resp.get("confidence_score", 0),
                "Match": match,
            }
        )

    st.subheader("Summary")
    st.dataframe(summary_rows, hide_index=True)

    for r in results:
        tc = r["case"]
        with st.expander(f"{tc['case_id']} — {tc['case_name']}"):
            st.markdown(f"**Description**: {tc['description']}")
            st.markdown(f"**Expected**: `{json.dumps(tc['expected'])}`")
            render_decision(r["response"])


def policy_tab():
    st.header("Policy summary")
    p = get_policy()
    st.json({
        "policy_id": p.policy_id,
        "per_claim_limit": p.per_claim_limit(),
        "annual_opd_limit": p.annual_opd_limit(),
        "categories": list(p.opd_categories.keys()),
        "network_hospitals": p.network_hospitals,
        "fraud_thresholds": p.fraud_rules(),
        "members_count": len(p._members),  # noqa: SLF001
    })


def main():
    st.title("🩺 Plum Claims AI")
    st.caption("Multi-agent claims adjudication powered by Gemini")
    settings = get_settings()
    if not settings.GEMINI_API_KEY:
        st.warning("GEMINI_API_KEY is not set — only the test-case path will work (real image uploads need the key).")
    else:
        st.success(f"Connected to Gemini model: `{settings.LLM_MODEL}`")

    tab1, tab2, tab3 = st.tabs(["Submit a claim", "Run test suite", "Policy"])
    with tab1:
        submit_tab()
    with tab2:
        eval_tab()
    with tab3:
        policy_tab()


if __name__ == "__main__":
    main()
