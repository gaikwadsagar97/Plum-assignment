"""Run all 12 assignment test cases and emit an eval report.

Usage:
    python -m scripts.run_eval                # runs everything, prints report
    python -m scripts.run_eval --json out.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.models import ClaimSubmission  # noqa: E402
from app.orchestrator import ClaimsOrchestrator  # noqa: E402


def _matches(expected, response) -> tuple[bool, str]:
    exp_decision = expected.get("decision")
    actual_decision = response.get("decision")

    # Case where expected is null (blocked early) — actual must also be null
    if exp_decision is None:
        if actual_decision is not None:
            return False, f"Expected to block early but system decided {actual_decision}."
        return True, "Blocked before adjudication as expected."

    if exp_decision != actual_decision:
        return False, f"Expected {exp_decision}, got {actual_decision}."

    # Optional checks
    if "approved_amount" in expected:
        exp_amt = float(expected["approved_amount"])
        got = float(response.get("approved_amount", 0))
        if abs(exp_amt - got) > 1.0:
            return False, f"Expected approved ₹{exp_amt:,.0f}, got ₹{got:,.0f}."

    if "rejection_reasons" in expected:
        exp_reasons = set(expected["rejection_reasons"])
        got_reasons = set(response.get("rejection_reasons", []))
        if not exp_reasons.issubset(got_reasons):
            return False, f"Missing rejection reason(s): {exp_reasons - got_reasons}."

    if "confidence_score" in expected and isinstance(expected["confidence_score"], str):
        # e.g. "above 0.85"
        s = expected["confidence_score"].strip().lower()
        if s.startswith("above"):
            threshold = float(s.split()[-1])
            if float(response.get("confidence_score", 0)) < threshold:
                return False, f"Confidence {response.get('confidence_score')} < {threshold}."

    return True, "Matched."


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path, default=None, help="Write detailed JSON report")
    parser.add_argument("--md", type=Path, default=None, help="Write Markdown report")
    args = parser.parse_args()

    settings = get_settings()
    cases = json.loads(Path(settings.TEST_CASES_FILE).read_text(encoding="utf-8"))["test_cases"]
    orch = ClaimsOrchestrator()

    report = []
    print("\n" + "=" * 78)
    print(" PLUM CLAIMS AI — EVALUATION REPORT")
    print("=" * 78)

    passed = 0
    for tc in cases:
        sub = ClaimSubmission(**tc["input"])
        resp_obj = orch.process(sub)
        resp = json.loads(resp_obj.model_dump_json())

        ok, note = _matches(tc["expected"], resp)
        if ok:
            passed += 1

        decision_str = resp.get("decision") or "BLOCKED"
        print(f"\n[{tc['case_id']}] {tc['case_name']}")
        print(f"  decision: {decision_str:<14}  approved: ₹{resp.get('approved_amount', 0):>10,.2f}"
              f"   confidence: {resp.get('confidence_score', 0):.2f}")
        print(f"  status  : {'PASS ✅' if ok else 'FAIL ❌'} — {note}")
        if resp.get("user_message"):
            msg = resp["user_message"].splitlines()[0][:120]
            print(f"  message : {msg}")

        report.append({
            "case_id": tc["case_id"],
            "case_name": tc["case_name"],
            "expected": tc["expected"],
            "actual_decision": resp.get("decision"),
            "actual_approved_amount": resp.get("approved_amount"),
            "confidence_score": resp.get("confidence_score"),
            "user_message": resp.get("user_message"),
            "rejection_reasons": resp.get("rejection_reasons"),
            "passed": ok,
            "note": note,
            "trace_event_count": len(resp.get("trace", {}).get("events", [])),
            "claim_id": resp.get("claim_id"),
        })

    print("\n" + "-" * 78)
    print(f" TOTAL: {passed}/{len(cases)} passed")
    print("-" * 78 + "\n")

    if args.json:
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"  → wrote JSON report to {args.json}")

    if args.md:
        lines = [
            "# Plum Claims AI — Evaluation Report",
            "",
            f"**Result: {passed} / {len(cases)} test cases passed**",
            "",
            "| ID | Case | Expected | Actual | Approved ₹ | Conf. | Pass |",
            "|---|---|---|---|---|---|---|",
        ]
        for r in report:
            lines.append(
                f"| {r['case_id']} | {r['case_name']} | "
                f"{r['expected'].get('decision') or 'BLOCKED'} | "
                f"{r['actual_decision'] or 'BLOCKED'} | "
                f"{r['actual_approved_amount'] or 0:,.0f} | "
                f"{r['confidence_score'] or 0:.2f} | "
                f"{'✅' if r['passed'] else '❌'} |"
            )
        lines.append("")
        for r in report:
            lines.append(f"## {r['case_id']} — {r['case_name']}")
            lines.append("")
            lines.append(f"- Expected: `{json.dumps(r['expected'])}`")
            lines.append(f"- Actual decision: **{r['actual_decision'] or 'BLOCKED'}**")
            lines.append(f"- Approved amount: ₹{r['actual_approved_amount'] or 0:,.2f}")
            lines.append(f"- Confidence: {r['confidence_score'] or 0:.2f}")
            lines.append(f"- Result: {'✅ PASS' if r['passed'] else '❌ FAIL'} — {r['note']}")
            if r["user_message"]:
                lines.append("")
                lines.append("**Member-facing message:**")
                lines.append("```")
                lines.append(r["user_message"])
                lines.append("```")
            lines.append("")
        args.md.write_text("\n".join(lines), encoding="utf-8")
        print(f"  → wrote Markdown report to {args.md}")

    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
