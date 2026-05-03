# Component Contracts

Every agent in the pipeline takes a typed input, produces a typed output with an explicit `status`, and never raises exceptions to the caller (the orchestrator wraps each call in `_run_stage`). This document records the contract for each.

All types are Pydantic models defined in `app/models.py`.

---

## 1. `DocumentVerifier` — `app/agents/verifier.py`

**Purpose**: Hard gate that checks whether the documents the user uploaded match what the policy requires for the claim category. Runs first.

**Method**
```python
DocumentVerifier(policy: PolicyEngine).verify(submission: ClaimSubmission) -> VerificationResult
```

**Inputs**
- `submission.category` — drives which document set is required.
- `submission.documents[*].actual_type` — what the user said the file is.

**Output: `VerificationResult`**
| Field | Meaning |
|---|---|
| `status` | `OK` (everything required is present) or `BLOCKED` (something is missing or wrong-typed). |
| `issues` | List of `VerificationIssue` with codes `MISSING_REQUIRED`, `WRONG_TYPE_UPLOADED`, `DUPLICATE_TYPE`. |
| `user_message` | Human-readable string naming exactly what was uploaded vs. expected. |

**Failure mode**: pure logic, no I/O, cannot fail. Status drives orchestrator routing.

---

## 2. `DocumentExtractor` — `app/agents/extractor.py`

**Purpose**: Convert each `InputDocument` into structured fields and line items.

**Method**
```python
DocumentExtractor(llm: GeminiClient | None).extract(submission: ClaimSubmission) -> ExtractionResult
```

**Modes**
- **Test mode** — `InputDocument.content` is provided (or a `patient_name_on_doc` hint). Pass-through with normalisation. No LLM call.
- **Real mode** — `InputDocument.file_bytes` + `mime_type`. Calls Gemini Vision with a JSON-only prompt and a strict schema.

**Output: `ExtractionResult`**
| Field | Meaning |
|---|---|
| `status` | `OK` / `DEGRADED` (some docs failed) / `BLOCKED` (one or more docs unreadable). |
| `documents` | List of `ExtractedDocument` (file_id, document_type, quality, confidence, fields, line_items, warnings). |
| `issues` | Per-document warnings (low confidence, alteration suspicion, etc.). |
| `user_message` | Set when status is BLOCKED, e.g. "Please re-upload your bill — we couldn't read it." |

**Failure mode**: per-document try/except. A single doc failure produces a degraded `ExtractedDocument` (confidence 0.4, warning attached) and `status=DEGRADED`. Total failure (LLM down + no test content) still returns a typed result.

---

## 3. `CrossDocumentValidator` — `app/agents/validator.py`

**Purpose**: Sanity-check across the set of extracted documents.

**Method**
```python
CrossDocumentValidator(policy: PolicyEngine).validate(
    submission: ClaimSubmission,
    extraction: ExtractionResult,
) -> VerificationResult
```

**Output: `VerificationResult`** (same shape as the verifier).

**Issue codes raised**
- `IDENTITY_MISMATCH` — multiple distinct `patient_name`s across docs.
- `MEMBER_MISMATCH` — patient name doesn't match member or any dependent.

**Failure mode**: pure; doesn't crash on missing fields.

---

## 4. `FraudAgent` — `app/agents/fraud.py`

**Purpose**: Score the claim for risk, set the manual-review flag.

**Method**
```python
FraudAgent(policy: PolicyEngine).evaluate(
    submission: ClaimSubmission,
    extraction: ExtractionResult,
) -> FraudResult
```

**Signals**
| Code | Severity | Trigger |
|---|---|---|
| `MULTIPLE_SAME_DAY_CLAIMS` | HIGH | `claims_today_count >= policy.fraud_rules.same_day_claims_threshold` |
| `MULTIPLE_PROVIDERS_SAME_DAY` | HIGH | distinct providers today > 1 |
| `HIGH_VALUE_CLAIM` | MEDIUM | total ≥ `auto_review_amount` |
| `DOCUMENT_ALTERATION` | HIGH | extractor flagged any doc with alteration warning |

**Output: `FraudResult`**
| Field | Meaning |
|---|---|
| `score` | 0-1, max signal severity weighted. |
| `signals` | List of fired signals with details. |
| `requires_manual_review` | True if any HIGH signal or score ≥ 0.80. |

**Failure mode**: pure; safe defaults (score 0.0).

---

## 5. `Adjudicator` — `app/agents/adjudicator.py`

**Purpose**: Apply policy rules to extraction + fraud and produce the final decision.

**Method**
```python
Adjudicator(policy: PolicyEngine).adjudicate(
    submission: ClaimSubmission,
    extraction: ExtractionResult,
    fraud: FraudResult,
) -> AdjudicationResult
```

**Decision rule order** (codified, see `architecture.md` §3 for the why):
1. Submission window
2. Excluded conditions
3. Waiting periods (initial + condition-specific)
4. Per-claim limit (CONSULTATION only)
5. Pre-authorisation
6. Line-item exclusions → PARTIAL trigger
7. Network discount → co-pay → annual cap
8. Fraud override → MANUAL_REVIEW
9. Confidence

**Output: `AdjudicationResult`**
| Field | Meaning |
|---|---|
| `decision` | `APPROVED` / `PARTIAL` / `REJECTED` / `MANUAL_REVIEW` |
| `approved_amount` | Final payable rupees. |
| `claimed_amount` | Total before adjustments. |
| `breakdown` | Ordered list of `BreakdownStep(label, amount_delta, note)` — the full math trail. |
| `line_items` | Per-line `LineItemDecision(description, amount, decision, reason)`. |
| `rejection_reasons` | Member-readable bullet list. |
| `confidence` | 0-1, deterministic. |
| `user_message` | Final member-facing copy. |

**Failure mode**: catches missing extraction gracefully; falls back to claimed amount with reduced confidence and a "manual review" note (TC011).

---

## 6. `ClaimsOrchestrator` — `app/orchestrator.py`

**Purpose**: Run the pipeline, build the trace, persist results.

**Method**
```python
ClaimsOrchestrator().process(submission: ClaimSubmission) -> ClaimResponse
```

**Behaviour**
- Wraps every agent call in `_run_stage(name, fn, on_fail=...)`.
- Records `TraceEvent(stage, status, summary, details, duration_ms)` for each stage.
- Stops the pipeline early when verifier or extractor or validator returns `BLOCKED`.
- Always writes `traces/{claim_id}.json` before returning.

**Output: `ClaimResponse`**
| Field | Meaning |
|---|---|
| `claim_id` | UUID. |
| `decision` | `AdjudicationResult` or `None` if pipeline blocked. |
| `verification` / `extraction` / `cross_validation` / `fraud` | The typed results. |
| `trace` | The full `ClaimTrace`. |
| `user_message` | The single string we'd show the member. |

**Failure mode**: never raises. If something truly catastrophic happens (e.g. policy file missing), the response carries a `MANUAL_REVIEW` decision with `confidence=0.0` and a clear admin-side message.

---

## Cross-cutting conventions

- **Typed status everywhere** — every result has `status: StageStatus`. The orchestrator branches on it; callers never need to inspect exceptions.
- **No silent defaults in policy** — every value the adjudicator uses comes from `policy_terms.json` via `PolicyEngine`. Missing keys raise on load, not at decision time.
- **Confidence is deterministic** — given the same inputs, the same confidence comes out. Calculated from doc quality, fraud, partials, and degradation flags.
- **Every member-facing message is built in the agent that has the most context** — the verifier names the missing doc; the extractor names the unreadable file; the adjudicator explains the financial math.
