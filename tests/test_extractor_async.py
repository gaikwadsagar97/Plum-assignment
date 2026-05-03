"""Tests for async extraction and the OCR fallback path."""
import asyncio
import time
from typing import Any, Dict, List, Optional

import pytest

from app.agents.extractor import DocumentExtractor
from app.llm import LLMError, LLMResult
from app.models import (
    ClaimSubmission,
    DocumentQuality,
    DocumentType,
    InputDocument,
    StageStatus,
)
from app.orchestrator import ClaimsOrchestrator


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class FakeLLM:
    """Drop-in replacement for GeminiClient in tests."""

    def __init__(
        self,
        structured: Optional[Dict[str, Any]] = None,
        ocr: Optional[Dict[str, Any]] = None,
        delay: float = 0.0,
        raise_on_structured: bool = False,
    ):
        self.is_ready = True
        self.structured = structured or {}
        self.ocr = ocr or {}
        self.delay = delay
        self.raise_on_structured = raise_on_structured
        self.calls: List[str] = []

    def generate_json(self, prompt, *, system=None, images=None, temperature=0.1):
        self.calls.append("structured")
        if self.delay:
            time.sleep(self.delay)
        if self.raise_on_structured:
            raise LLMError("simulated structured failure")
        return LLMResult(data=self.structured, raw_text="{}", model="fake")

    def ocr_image(self, image_bytes, mime_type="image/jpeg", *, declared_type=None):
        self.calls.append("ocr")
        if self.delay:
            time.sleep(self.delay)
        return LLMResult(data=self.ocr, raw_text="{}", model="fake")

    async def generate_json_async(self, *args, **kwargs):
        return await asyncio.to_thread(self.generate_json, *args, **kwargs)

    async def ocr_image_async(self, *args, **kwargs):
        return await asyncio.to_thread(self.ocr_image, *args, **kwargs)


# ---------------------------------------------------------------------------
# OCR fallback
# ---------------------------------------------------------------------------
def test_ocr_fallback_recovers_thin_extraction():
    """Structured returns nothing useful → OCR pass should run and recover."""
    fake = FakeLLM(
        structured={
            "document_type": "PRESCRIPTION",
            "quality": "DEGRADED",
            "confidence": 0.2,
            "fields": {},  # nothing
            "line_items": [],
        },
        ocr={
            "raw_text": "Dr. Arun Sharma\nKA/45678/2015\nViral Fever",
            "document_type": "PRESCRIPTION",
            "quality": "DEGRADED",
            "confidence": 0.55,
            "fields": {
                "doctor_name": "Dr. Arun Sharma",
                "doctor_registration": "KA/45678/2015",
                "diagnosis": "Viral Fever",
            },
            "line_items": [],
        },
    )
    extractor = DocumentExtractor(llm=fake)
    doc = InputDocument(
        file_id="F1",
        actual_type="PRESCRIPTION",
        file_bytes=b"fake-bytes",
        mime_type="image/jpeg",
    )
    result = extractor.extract_all([doc])
    assert result.status == StageStatus.DEGRADED
    out = result.documents[0]
    assert out.fields.get("doctor_name") == "Dr. Arun Sharma"
    assert any("OCR fallback recovered" in w for w in out.warnings)
    assert "ocr" in fake.calls


def test_ocr_fallback_runs_for_unreadable_test_doc_with_bytes():
    """A test-mode UNREADABLE doc that *also* has bytes triggers OCR."""
    fake = FakeLLM(
        ocr={
            "raw_text": "Pharmacy Bill ... Total 800",
            "document_type": "PHARMACY_BILL",
            "quality": "DEGRADED",
            "confidence": 0.5,
            "fields": {"total": 800},
            "line_items": [{"description": "Medicines", "amount": 800}],
        }
    )
    extractor = DocumentExtractor(llm=fake)
    doc = InputDocument(
        file_id="F1",
        actual_type="PHARMACY_BILL",
        quality="UNREADABLE",
        file_bytes=b"fake-bytes",
        mime_type="image/jpeg",
    )
    result = extractor.extract_all([doc])
    out = result.documents[0]
    assert out.quality == DocumentQuality.DEGRADED
    assert out.fields.get("total") == 800
    assert "ocr" in fake.calls


def test_ocr_fallback_keeps_unreadable_when_ocr_also_empty():
    fake = FakeLLM(
        structured={"document_type": "HOSPITAL_BILL", "quality": "UNREADABLE", "confidence": 0.1, "fields": {}},
        ocr={"raw_text": "", "document_type": "UNKNOWN", "quality": "UNREADABLE", "confidence": 0.1, "fields": {}},
    )
    extractor = DocumentExtractor(llm=fake)
    doc = InputDocument(
        file_id="F1",
        actual_type="HOSPITAL_BILL",
        file_bytes=b"fake",
        mime_type="image/jpeg",
    )
    result = extractor.extract_all([doc])
    assert result.status == StageStatus.BLOCKED
    assert "re-upload" in (result.user_message or "").lower()


def test_ocr_skipped_when_structured_extraction_is_already_good():
    fake = FakeLLM(
        structured={
            "document_type": "PRESCRIPTION",
            "quality": "GOOD",
            "confidence": 0.9,
            "fields": {"doctor_name": "Dr. X", "doctor_registration": "KA/45678/2015"},
        }
    )
    extractor = DocumentExtractor(llm=fake)
    doc = InputDocument(
        file_id="F1",
        actual_type="PRESCRIPTION",
        file_bytes=b"fake",
        mime_type="image/jpeg",
    )
    extractor.extract_all([doc])
    assert "ocr" not in fake.calls


# ---------------------------------------------------------------------------
# Async extraction
# ---------------------------------------------------------------------------
def test_async_extraction_runs_in_parallel():
    """3 docs at 0.2s each should finish in ~0.2s, not ~0.6s."""
    fake = FakeLLM(
        structured={
            "document_type": "PRESCRIPTION",
            "quality": "GOOD",
            "confidence": 0.9,
            "fields": {"doctor_name": "Dr. X", "doctor_registration": "KA/45678/2015"},
        },
        delay=0.2,
    )
    extractor = DocumentExtractor(llm=fake)
    docs = [
        InputDocument(
            file_id=f"F{i}",
            actual_type="PRESCRIPTION",
            file_bytes=b"fake",
            mime_type="image/jpeg",
        )
        for i in range(3)
    ]
    t0 = time.perf_counter()
    result = asyncio.run(extractor.extract_all_async(docs))
    elapsed = time.perf_counter() - t0
    assert len(result.documents) == 3
    # Wall-clock should be close to a single doc, with generous slack for CI.
    assert elapsed < 0.5, f"expected ~0.2s parallel, got {elapsed:.2f}s"


def test_async_pipeline_smoke():
    """ClaimsOrchestrator.process_async returns the same shape as process()."""
    orch = ClaimsOrchestrator()
    sub = ClaimSubmission(
        member_id="EMP001",
        policy_id="PLUM_GHI_2024",
        claim_category="CONSULTATION",
        treatment_date="2024-11-01",
        claimed_amount=1500.0,
        documents=[
            InputDocument(
                file_id="F1",
                actual_type="PRESCRIPTION",
                content={
                    "doctor_name": "Dr. Arun Sharma",
                    "doctor_registration": "KA/45678/2015",
                    "patient_name": "Rajesh Kumar",
                    "diagnosis": "Viral Fever",
                },
            ),
            InputDocument(
                file_id="F2",
                actual_type="HOSPITAL_BILL",
                content={
                    "patient_name": "Rajesh Kumar",
                    "total": 1500,
                    "line_items": [{"description": "Consultation Fee", "amount": 1500}],
                },
            ),
        ],
    )
    resp = asyncio.run(orch.process_async(sub))
    assert resp.decision is not None
    assert resp.claim_id.startswith("CLM_")
