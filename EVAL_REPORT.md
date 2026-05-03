# Plum Claims AI — Evaluation Report

**Result: 12 / 12 test cases passed**

| ID | Case | Expected | Actual | Approved ₹ | Conf. | Pass |
|---|---|---|---|---|---|---|
| TC001 | Wrong Document Uploaded | BLOCKED | BLOCKED | 0 | 1.00 | ✅ |
| TC002 | Unreadable Document | BLOCKED | BLOCKED | 0 | 1.00 | ✅ |
| TC003 | Documents Belong to Different Patients | BLOCKED | BLOCKED | 0 | 1.00 | ✅ |
| TC004 | Clean Consultation — Full Approval | APPROVED | APPROVED | 1,350 | 0.97 | ✅ |
| TC005 | Waiting Period — Diabetes | REJECTED | REJECTED | 0 | 0.97 | ✅ |
| TC006 | Dental Partial Approval — Cosmetic Exclusion | PARTIAL | PARTIAL | 8,000 | 0.92 | ✅ |
| TC007 | MRI Without Pre-Authorization | REJECTED | REJECTED | 0 | 0.97 | ✅ |
| TC008 | Per-Claim Limit Exceeded | REJECTED | REJECTED | 0 | 0.97 | ✅ |
| TC009 | Fraud Signal — Multiple Same-Day Claims | MANUAL_REVIEW | MANUAL_REVIEW | 4,320 | 0.88 | ✅ |
| TC010 | Network Hospital — Discount Applied | APPROVED | APPROVED | 3,240 | 0.97 | ✅ |
| TC011 | Component Failure — Graceful Degradation | APPROVED | APPROVED | 4,000 | 0.35 | ✅ |
| TC012 | Excluded Treatment | REJECTED | REJECTED | 0 | 0.97 | ✅ |

## TC001 — Wrong Document Uploaded

- Expected: `{"decision": null, "system_must": ["Stop before making any claim decision", "Tell the member specifically what document type was uploaded and what is needed instead", "Not return a generic error \u2014 the message must name the uploaded document type and the required document type"]}`
- Actual decision: **BLOCKED**
- Approved amount: ₹0.00
- Confidence: 1.00
- Result: ✅ PASS — Blocked before adjudication as expected.

**Member-facing message:**
```
We can't process your consultation claim yet because of a document problem:

  1. Your consultation claim needs a hospital bill / invoice (HOSPITAL_BILL), but none was uploaded.
  2. You uploaded 2 copies of a doctor's prescription (PRESCRIPTION). Only one is needed; please also upload the missing hospital bill / invoice.

Required documents for consultation: doctor's prescription, hospital bill / invoice.
You uploaded: doctor's prescription, doctor's prescription.
Please re-submit with the correct documents.
```

## TC002 — Unreadable Document

- Expected: `{"decision": null, "system_must": ["Identify that the pharmacy bill cannot be read", "Ask the member to re-upload that specific document", "Not reject the claim outright"]}`
- Actual decision: **BLOCKED**
- Approved amount: ₹0.00
- Confidence: 1.00
- Result: ✅ PASS — Blocked before adjudication as expected.

**Member-facing message:**
```
We couldn't read one or more of your documents:
  • We couldn't read your pharmacy bill ('blurry_bill.jpg'). The image is too blurry or has low contrast. Please re-upload a clearer photo or scan.

Please re-upload clearer images of the listed documents. We have kept the rest of your submission so you only need to replace the unreadable file(s).
```

## TC003 — Documents Belong to Different Patients

- Expected: `{"decision": null, "system_must": ["Detect that the documents belong to different people", "Surface this to the member with the specific names found on each document", "Not proceed to a claim decision"]}`
- Actual decision: **BLOCKED**
- Approved amount: ₹0.00
- Confidence: 1.00
- Result: ✅ PASS — Blocked before adjudication as expected.

**Member-facing message:**
```
We found a problem with your documents:
  • The documents you uploaded list different patient names. We found: PRESCRIPTION (F005) → 'Rajesh Kumar'; HOSPITAL_BILL (F006) → 'Arjun Mehta'. All documents in a single claim must be for the same patient. Please re-upload documents that belong to the same person.
```

## TC004 — Clean Consultation — Full Approval

- Expected: `{"decision": "APPROVED", "approved_amount": 1350, "notes": "10% co-pay applied on consultation category (\u20b9150 deducted)", "confidence_score": "above 0.85"}`
- Actual decision: **APPROVED**
- Approved amount: ₹1,350.00
- Confidence: 0.97
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim has been approved for ₹1,350.00. Co-pay of 10% applied.
```

## TC005 — Waiting Period — Diabetes

- Expected: `{"decision": "REJECTED", "rejection_reasons": ["WAITING_PERIOD"], "system_must": ["State the date from which the member will be eligible for diabetes-related claims"]}`
- Actual decision: **REJECTED**
- Approved amount: ₹0.00
- Confidence: 0.97
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim has been rejected. Reason(s): Treatment for 'Type 2 Diabetes Mellitus' falls under a 90-day waiting period. Member becomes eligible for Type 2 Diabetes Mellitus-related claims from 2024-11-30.
```

## TC006 — Dental Partial Approval — Cosmetic Exclusion

- Expected: `{"decision": "PARTIAL", "approved_amount": 8000, "system_must": ["Itemize which line items were approved and which were rejected", "State the reason for each rejection at the line-item level"]}`
- Actual decision: **PARTIAL**
- Approved amount: ₹8,000.00
- Confidence: 0.92
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim was partially approved for ₹8,000.00. Some line items were not covered — see the itemised decisions.
```

## TC007 — MRI Without Pre-Authorization

- Expected: `{"decision": "REJECTED", "rejection_reasons": ["PRE_AUTH_MISSING"], "system_must": ["Explain that pre-authorization was required and not obtained", "Tell the member what they should do to resubmit with pre-auth"]}`
- Actual decision: **REJECTED**
- Approved amount: ₹0.00
- Confidence: 0.97
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim has been rejected. Reason(s): Pre-authorization is required for: MRI Lumbar Spine (₹15,000). No pre-auth was provided. Please obtain pre-authorization from the insurer before treatment and resubmit, or contact your HR for guidance.
```

## TC008 — Per-Claim Limit Exceeded

- Expected: `{"decision": "REJECTED", "rejection_reasons": ["PER_CLAIM_EXCEEDED"], "system_must": ["State the per-claim limit and the claimed amount clearly in the rejection message"]}`
- Actual decision: **REJECTED**
- Approved amount: ₹0.00
- Confidence: 0.97
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim has been rejected. Reason(s): Claimed amount ₹7,500 exceeds the per-claim limit of ₹5,000.
```

## TC009 — Fraud Signal — Multiple Same-Day Claims

- Expected: `{"decision": "MANUAL_REVIEW", "system_must": ["Flag the unusual same-day claim pattern", "Route to manual review rather than auto-rejecting", "Include the specific signals that triggered the flag in the output"]}`
- Actual decision: **MANUAL_REVIEW**
- Approved amount: ₹4,320.00
- Confidence: 0.88
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim has been routed for manual review. We'll get back to you shortly. Routed to manual review due to fraud / risk signals. [HIGH] MULTIPLE_SAME_DAY_CLAIMS: This is claim #4 from this member on 2024-10-30. Policy limit is 2 same-day claims. [MEDIUM] MULTIPLE_PROVIDERS_SAME_DAY: Claims at 3 different providers on the same day: City Clinic A, City Clinic B, Wellness Center [LOW] MISSING_DOCTOR_REGISTRATION: Prescription F017 has no doctor registration number. Required for verification.
```

## TC010 — Network Hospital — Discount Applied

- Expected: `{"decision": "APPROVED", "approved_amount": 3240, "notes": "Network discount (20%) applied first on \u20b94,500 = \u20b93,600. Co-pay (10%) applied on \u20b93,600 = \u20b9360 deducted. Final: \u20b93,240.", "system_must": ["Apply network discount before co-pay, not after", "Show the breakdown of discount and co-pay in the decision output"]}`
- Actual decision: **APPROVED**
- Approved amount: ₹3,240.00
- Confidence: 0.97
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim has been approved for ₹3,240.00. Network hospital discount of 20% applied. Co-pay of 10% applied.
```

## TC011 — Component Failure — Graceful Degradation

- Expected: `{"decision": "APPROVED", "system_must": ["Not crash or return a 500 error", "Indicate in the output that a component failed and was skipped", "Return a confidence score lower than a normal full-pipeline approval", "Include a note that manual review is recommended due to incomplete processing"]}`
- Actual decision: **APPROVED**
- Approved amount: ₹4,000.00
- Confidence: 0.35
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim has been approved for ₹4,000.00. One or more pipeline components degraded. Manual review recommended.
```

## TC012 — Excluded Treatment

- Expected: `{"decision": "REJECTED", "rejection_reasons": ["EXCLUDED_CONDITION"], "confidence_score": "above 0.90"}`
- Actual decision: **REJECTED**
- Approved amount: ₹0.00
- Confidence: 0.97
- Result: ✅ PASS — Matched.

**Member-facing message:**
```
Your claim has been rejected. Reason(s): The treatment relates to 'Obesity and weight loss programs', which is excluded under this policy.
```
