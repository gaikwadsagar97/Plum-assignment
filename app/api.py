"""FastAPI app — claim submission endpoint with file uploads + JSON path."""
from __future__ import annotations

import json
import logging
from typing import List, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .config import get_settings
from .models import ClaimSubmission, InputDocument
from .orchestrator import ClaimsOrchestrator
from .policy import load_policy

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)

app = FastAPI(
    title="Plum Claims AI",
    version="1.0.0",
    description="Multi-agent health-insurance claims adjudication.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_orchestrator: Optional[ClaimsOrchestrator] = None


def get_orchestrator() -> ClaimsOrchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = ClaimsOrchestrator()
    return _orchestrator


# ---------------------------------------------------------------------------
@app.get("/health")
def health():
    settings = get_settings()
    return {
        "status": "ok",
        "model": settings.LLM_MODEL,
        "llm_configured": bool(settings.GEMINI_API_KEY),
    }


@app.get("/policy/summary")
def policy_summary():
    p = load_policy()
    return {
        "policy_id": p.policy_id,
        "categories": list(p.opd_categories.keys()),
        "per_claim_limit": p.per_claim_limit(),
        "annual_opd_limit": p.annual_opd_limit(),
        "network_hospitals": p.network_hospitals,
        "members": [
            {"member_id": m["member_id"], "name": m["name"], "relationship": m["relationship"]}
            for m in p._members.values()  # noqa: SLF001
        ],
    }


@app.post("/claims/submit")
async def submit_claim(payload: ClaimSubmission):
    """Submit a claim using the JSON path (test cases / programmatic).

    Uses the async pipeline so multi-document claims extract in parallel.
    For real file uploads, use ``/claims/submit-files``.
    """
    try:
        response = await get_orchestrator().process_async(payload)
        return JSONResponse(json.loads(response.model_dump_json()))
    except Exception as e:  # noqa: BLE001
        logger.exception("Claim processing failed")
        raise HTTPException(status_code=500, detail=str(e)) from e


@app.post("/claims/submit-files")
async def submit_claim_files(
    member_id: str = Form(...),
    policy_id: str = Form(...),
    claim_category: str = Form(...),
    treatment_date: str = Form(...),
    claimed_amount: float = Form(...),
    hospital_name: Optional[str] = Form(None),
    ytd_claims_amount: float = Form(0.0),
    document_types: str = Form("[]"),  # JSON list mirroring files order
    files: List[UploadFile] = File(...),
):
    """Submit a claim with real uploaded files.

    ``document_types`` is a JSON-encoded list of declared types (one per file)
    so the verifier knows what the user *says* each file is. The extractor
    can override with its own decision.
    """
    try:
        declared = json.loads(document_types) if document_types else []
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="document_types must be a JSON list")

    if declared and len(declared) != len(files):
        raise HTTPException(
            status_code=400,
            detail="document_types length must match the number of uploaded files",
        )

    docs: List[InputDocument] = []
    for i, f in enumerate(files):
        body = await f.read()
        docs.append(
            InputDocument(
                file_id=f"F{i+1:03d}",
                file_name=f.filename,
                actual_type=declared[i] if declared else None,
                file_bytes=body,
                mime_type=f.content_type or "application/octet-stream",
            )
        )

    submission = ClaimSubmission(
        member_id=member_id,
        policy_id=policy_id,
        claim_category=claim_category,
        treatment_date=treatment_date,
        claimed_amount=claimed_amount,
        hospital_name=hospital_name,
        ytd_claims_amount=ytd_claims_amount,
        documents=docs,
    )
    response = await get_orchestrator().process_async(submission)
    return JSONResponse(json.loads(response.model_dump_json()))


@app.get("/claims/{claim_id}")
def get_claim(claim_id: str):
    p = get_settings().TRACE_DIR / f"{claim_id}.json"
    if not p.exists():
        raise HTTPException(status_code=404, detail="Claim not found")
    return JSONResponse(json.loads(p.read_text(encoding="utf-8")))
