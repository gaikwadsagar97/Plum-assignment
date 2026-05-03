# Architecture

## 1. Goals

The assignment lays down six non-negotiable behaviours; this architecture maps each to a concrete component:

| Requirement | Component |
|---|---|
| Accept a claim submission | `app/api.py`, `ui/streamlit_app.py`, `app/models.py::ClaimSubmission` |
| Catch document problems early | `app/agents/verifier.py` |
| Extract structured information | `app/agents/extractor.py` (Gemini) |
| Make a claim decision | `app/agents/adjudicator.py` |
| Make every decision explainable | `app/orchestrator.py` builds `ClaimTrace`; persisted to disk |
| Handle failures gracefully | `Orchestrator._run_stage` wraps every agent and falls back to a typed degraded result |

## 2. The pipeline

```
ClaimSubmission
      │
      ▼
┌─────────────────────────┐  BLOCKED ──► user_message ► return
│ 1. DocumentVerifier     │ ─────────────────────────────────►
└─────────────────────────┘
      │ OK
      ▼
┌─────────────────────────┐  UNREADABLE ──► user_message ► return
│ 2. DocumentExtractor    │ ─────────────────────────────────►
│    (Gemini Vision)      │
└─────────────────────────┘
      │ OK / DEGRADED
      ▼
┌─────────────────────────┐  IDENTITY_MISMATCH ──► user_message ► return
│ 3. CrossDocValidator    │ ────────────────────────────────────►
└─────────────────────────┘
      │ OK
      ▼
┌─────────────────────────┐
│ 4. FraudAgent           │
└─────────────────────────┘
      │
      ▼
┌─────────────────────────┐
│ 5. Adjudicator (rules)  │ ──► APPROVED / PARTIAL / REJECTED / MANUAL_REVIEW
└─────────────────────────┘
      │
      ▼
   ClaimResponse + ClaimTrace persisted to traces/{claim_id}.json
```

Every stage produces a Pydantic result with a `status: StageStatus` field. The orchestrator inspects `status` to decide whether to continue, block, or downgrade — exceptions are caught and converted into typed `FAILED` results so the pipeline keeps going.

## 3. Component responsibilities

### Document Verifier
- Reads `policy.document_requirements[claim_category]` to know what's required.
- Compares uploaded `actual_type` against required + optional.
- Builds a member-facing `user_message` that **names** the type uploaded and the type required (TC001).
- Pure logic; cannot fail. Status: `OK | BLOCKED`.

### Document Extractor
- Two modes:
    - **Test mode** (`InputDocument.content` or `patient_name_on_doc` set): pass-through normalisation. No LLM call.
    - **Real mode** (`InputDocument.file_bytes` + `mime_type`): Gemini Vision call with strict JSON schema and warning capture for low-confidence fields.
- If a doc is marked `UNREADABLE` (or quality is detected as such), the stage status becomes `BLOCKED` and a clear "please re-upload that file" message is built — without rejecting the claim. (TC002.)
- Per-doc failures degrade rather than crash; the document is kept with `confidence=0.4` and warnings.

### Cross-Document Validator
- Aggregates `patient_name` across all extracted documents.
- If more than one distinct name → `IDENTITY_MISMATCH` with both names visible in the message (TC003).
- Confirms the patient name matches the claiming member or one of their dependents.

### Fraud Agent
- Computes a 0-1 score from policy-driven thresholds:
    - **Same-day claim count** > policy limit
    - **Multiple distinct providers** on the same day
    - **High-value claim** above auto-review threshold
    - **Document alteration** warnings from the extractor
- Sets `requires_manual_review` whenever any HIGH-severity signal fires or score ≥ 0.80 (configurable in policy).

### Adjudicator
The hardest part. Order of checks matters and is documented in the breakdown trace:

1. **Submission window** (only if `submitted_on` is supplied)
2. **Excluded conditions** — checked before waiting period (an excluded condition is forever excluded, not just deferred). TC012.
3. **Waiting period** — initial 30-day + condition-specific.
4. **Per-claim limit** — applies to CONSULTATION (other categories use their own sub-limits).
5. **Pre-authorisation** — high-value MRI / CT / PET tests.
6. **Line-item exclusions** — emits PARTIAL when some lines are excluded.
7. **Financial calculations**: network discount → co-pay → annual cap. The order is critical; TC010 explicitly tests "discount before co-pay".
8. **Fraud override** → MANUAL_REVIEW.
9. **Confidence calculation** — deterministic, function of doc quality / partials / degradation.

### Orchestrator
- Runs each stage inside `_run_stage`, which catches exceptions, attaches a fallback result, and records duration in the trace.
- Persists the entire response (including trace) to `traces/{claim_id}.json` for later operational review.
- TC011: when extraction is told to simulate a failure, the orchestrator records FAILED in the trace, the adjudicator runs against the partial extraction (which falls back to total amount), and the response carries a reduced confidence + a "manual review recommended" note.

## 4. Considered and rejected

| Considered | Rejected because |
|---|---|
| Single mega-LLM prompt that does verification + extraction + adjudication | No determinism, no auditable trace, can't be unit-tested, and policy logic must be data-driven per the spec. |
| Hard-coding rules in the adjudicator | Explicit anti-pattern in the assignment ("Do not hardcode policy logic."). |
| LangChain / LangGraph framework | The orchestration is straightforward sequential with optional fan-out. Adding a framework adds dependencies and obscures the trace. A typed, hand-written orchestrator is clearer here. |
| Async-everywhere | Only the extraction stage benefits from concurrency; the rest is microsecond-cheap. Adding `asyncio` would complicate the codebase for negligible gain at the assignment scale. |
| Direct DB persistence | A flat-file trace folder is enough for the assignment and is easy to inspect. A real production system would use Postgres + S3 for documents. |

## 5. Limitations & how they'd be addressed at 10x

| Limitation | At 10x |
|---|---|
| Synchronous extraction is the throughput bottleneck. | Run document extraction in `asyncio.gather`; cap concurrency per Gemini quota; cache prompt prefixes. |
| Single-process orchestrator. | Make each stage a Celery / Temporal task with retries; orchestrator becomes a workflow graph. |
| Policy reload requires a restart (cached). | Move policy to a versioned store (Git-backed YAML or DB); refresh via webhook; sign each decision with the policy version it used. |
| All fraud rules are deterministic. | Add a learned-component (gradient-boosted classifier) over historical labelled outcomes; keep the rules as a safety net. |
| Trace is JSON files. | Stream events to Kafka / OpenTelemetry; index in OpenSearch; build a "claim viewer" UI for ops. |
| No idempotency. | Adopt an `Idempotency-Key` header on `POST /claims/submit`; store request hashes for 24h. |
| Member roster is loaded from the policy file. | Member service via gRPC; orchestrator becomes a thin caller. |

## 6. Failure model

The system distinguishes:

- **BLOCKED**: a hard pre-condition is unmet (wrong docs, unreadable docs, identity mismatch). User is told what to fix.
- **DEGRADED**: a stage produced a partial result (e.g. one document failed to extract). Pipeline continues but confidence is reduced and notes are appended.
- **FAILED**: a stage threw. The orchestrator captures it in the trace and substitutes a typed fallback result. Adjudicator can still run.
- **MANUAL_REVIEW**: a real decision routed to a human (fraud signals or post-failure caution).

This four-state model keeps the API contract small while giving operations enough detail to triage every outcome.

## 7. Observability

For every claim, the persisted trace contains:

- `started_at` / `finished_at`
- For each stage: `stage`, `status`, `summary`, `details` (the full result object), `duration_ms`
- The original submission and the final response

Anyone on the ops team can answer "why did this claim get this decision?" by reading a single JSON file. No need to read code or chase logs.
