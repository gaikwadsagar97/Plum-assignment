# Plum Claims AI 🩺

**A multi-agent health-insurance claims adjudication system** built for the Plum AI Engineer assignment. Powered by Google Gemini.

> **Eval status: 12 / 12 assignment test cases passing · 42 / 42 unit tests passing.**

---

## What it does

When an employee submits a health-insurance claim with documents (prescriptions, bills, lab reports), this system:

1. **Verifies the right documents were uploaded** — and if not, tells the member exactly what they sent vs. what is needed.
2. **Extracts structured data** from each document using Gemini Vision (or pre-supplied test data).
3. **Cross-checks the documents** for identity/consistency (TC003 — different patients).
4. **Detects fraud signals** — same-day claim spikes, multiple providers, high-value claims.
5. **Adjudicates** against the policy rules — waiting periods, exclusions, per-claim limits, pre-authorisation, network discount → co-pay → caps.
6. **Returns an explainable decision** with line-item-level reasoning and a complete trace.
7. **Degrades gracefully** if any component fails — never crashes; lowers confidence; flags for manual review.

---

## Architecture (high level)

```
                          ┌──────────────────┐
                          │  ClaimSubmission │
                          └────────┬─────────┘
                                   ▼
              ┌────────────────────────────────────────┐
              │      ClaimsOrchestrator (trace)        │
              └────────────────────────────────────────┘
       ┌────────┬─────────┬──────────────┬──────────┬──────────┐
       ▼        ▼         ▼              ▼          ▼          ▼
   Verifier  Extractor  CrossDoc      Fraud     Adjudicator  Trace
  (rules)   (Gemini)    Validator    (rules)    (rules)     writer
```

Every stage produces a strongly-typed Pydantic result that is recorded in the `ClaimTrace`. See [`docs/architecture.md`](docs/architecture.md) for the full design rationale and [`docs/component_contracts.md`](docs/component_contracts.md) for each component's I/O contract.

---

## Project layout

```
.
├── app/
│   ├── __init__.py
│   ├── api.py               # FastAPI app
│   ├── config.py            # Settings (env-driven)
│   ├── llm.py               # Gemini client (JSON mode + retries)
│   ├── models.py            # Pydantic data contracts
│   ├── orchestrator.py      # Pipeline runner with trace
│   ├── policy.py            # Policy engine (data-driven)
│   └── agents/
│       ├── verifier.py      # Document Verification agent
│       ├── extractor.py     # Document Extraction agent (Gemini)
│       ├── validator.py     # Cross-document validator
│       ├── fraud.py         # Fraud / risk agent
│       └── adjudicator.py   # Decision agent (policy rules)
├── ui/streamlit_app.py      # Streamlit UI
├── scripts/run_eval.py      # Runs all 12 test cases & emits report
├── tests/                   # Unit + end-to-end tests
├── assignment/              # Provided assignment files (untouched)
├── docs/
│   ├── architecture.md
│   └── component_contracts.md
├── EVAL_REPORT.md           # Generated eval report (12 / 12)
├── eval_report.json
└── requirements.txt
```

---

## Setup

### 1. Prerequisites
- Python 3.11+ (3.13 verified)
- A Gemini API key

### 2. Install
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Configure
A `.env` file at the project root is already wired up. It must contain:
```
GEMINI_API_KEY=your_key_here
LLM_MODEL=gemini-2.5-flash-lite
```

> **Note:** The 12 assignment test cases ship with pre-extracted `content` payloads, so they run **without** any LLM calls. Real image / PDF uploads from the UI use Gemini Vision and require a working key.

---

## Run

### A. Streamlit UI (recommended)
```powershell
streamlit run ui/streamlit_app.py
```
Opens at <http://localhost:8501>. Three tabs:
- **Submit a claim** — pick a member, upload documents, see the decision + trace.
- **Run test suite** — runs all 12 cases and shows pass/fail with full traces.
- **Policy** — peek at the loaded policy.

### B. FastAPI backend
```powershell
uvicorn app.api:app --reload --port 8000
```
- `GET  /health`
- `GET  /policy/summary`
- `POST /claims/submit`         (JSON path)
- `POST /claims/submit-files`   (multipart with file uploads)
- `GET  /claims/{claim_id}`     (retrieve persisted trace)

Open <http://localhost:8000/docs> for interactive Swagger UI.

### C. Run the eval (12 test cases)
```powershell
python -m scripts.run_eval --md EVAL_REPORT.md --json eval_report.json
```

### D. Run tests
```powershell
python -m pytest -q
```

---

## Key design decisions

| Decision | Why |
|---|---|
| **Multi-agent pipeline** with strict typed contracts | Each agent is independently testable, replaceable, and produces a slice of the trace. Earns the bonus called out in the assignment. |
| **Policy engine reads JSON, never hard-codes rules** | The assignment explicitly forbids hard-coding. Switching to a different employer's policy is a config change. |
| **Two extraction modes** (test content + Gemini Vision) | The 12 test cases provide pre-extracted `content`. Real uploads go through Gemini. The code path is identical from there on. |
| **Verification is a hard gate** | TC001/2/3 require stopping *before* spending LLM cycles or making decisions. The verifier returns BLOCKED with a member-facing message that names what was uploaded vs. what is needed. |
| **Exclusion check before waiting period** | An obesity claim is excluded forever, not deferred. Order matters for explainability (TC012). |
| **`StageStatus` enum in every result** | The orchestrator inspects `status` instead of catching exceptions to decide whether to continue. Failures are first-class, not exceptional. |
| **Trace is persisted to disk** (`traces/{claim_id}.json`) | Operations team can pull up any claim later. |
| **Confidence is a function of inputs**, not LLM bravado | Computed deterministically from doc quality, fraud score, partials, and degradation. Reproducible. |
| **Gemini OCR fallback** when structured extraction returns nothing | If the structured pass yields empty fields or `UNREADABLE`, a second Gemini call runs with a permissive OCR prompt before we give up and ask the member to re-upload. Result is marked `DEGRADED` with a warning so adjudication can lower confidence. |
| **Async/parallel extraction** (`extract_all_async` + `process_async`) | Multi-document claims fan out via `asyncio.gather`, roughly halving wall-clock time. The FastAPI endpoints `await` the async pipeline. The sync `process()` path is preserved for the eval harness and tests. |
| **11 fraud signals**, not 4 | In addition to the originals (same-day duplicates, multiple providers, high-value, doc alteration) the agent now checks: monthly velocity vs. policy `monthly_claims_limit`, duplicate bill amounts, round-amount patterns (≥₹5,000, multiple of ₹1,000), future treatment dates, weekend high-value claims, missing/invalid doctor registration format. Manual-review trigger codes are explicit, so adding signals never silently changes decisions on existing cases. |

---

## What I'd change with more time

- **Policy versioning** + an "as-of" date for waiting-period math (currently uses today).
- **Persistent claims store** (Postgres) + idempotency keys.
- **LLM-driven adjudication explanations** — the rules engine produces structured output; an LLM could turn it into truly human prose for member-facing copy.
- **Geo-clustering of providers** as another fraud signal, plus a model for typical bill-amount distribution per category.
- **Tesseract as a third-tier fallback** below Gemini OCR for fully offline operation.

See [`docs/architecture.md`](docs/architecture.md) for more.

---

## Eval report

Latest run: see [`EVAL_REPORT.md`](EVAL_REPORT.md).

| ID | Case | Decision | Match |
|----|------|----------|-------|
| TC001 | Wrong Document Uploaded | BLOCKED | ✅ |
| TC002 | Unreadable Document | BLOCKED | ✅ |
| TC003 | Documents Belong to Different Patients | BLOCKED | ✅ |
| TC004 | Clean Consultation — Full Approval | APPROVED ₹1,350 | ✅ |
| TC005 | Waiting Period — Diabetes | REJECTED | ✅ |
| TC006 | Dental Partial Approval | PARTIAL ₹8,000 | ✅ |
| TC007 | MRI Without Pre-Authorization | REJECTED | ✅ |
| TC008 | Per-Claim Limit Exceeded | REJECTED | ✅ |
| TC009 | Fraud Signal — Same-Day Claims | MANUAL_REVIEW | ✅ |
| TC010 | Network Hospital — Discount Applied | APPROVED ₹3,240 | ✅ |
| TC011 | Component Failure — Graceful Degradation | APPROVED ₹4,000 | ✅ |
| TC012 | Excluded Treatment | REJECTED | ✅ |

**12 / 12.**
