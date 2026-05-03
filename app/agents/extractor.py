"""Document Parsing / Extraction Agent (Gemini-powered).

Responsibility:
    Convert each uploaded document into a structured ExtractedDocument.

Operating modes:
    1. **Test mode** — input doc has ``content`` already supplied (this is
       how the assignment's ``test_cases.json`` provides ground-truth
       extracted content). We pass it through as-is, normalising fields.
    2. **Real mode** — input doc has ``file_bytes`` + ``mime_type``. We
       call Gemini Vision with a strict JSON schema prompt. If that
       returns nothing usable (low confidence / no fields), we fall back
       to a more permissive OCR-style prompt.

Async:
    ``extract_all_async`` fans out across documents with ``asyncio.gather``
    so multi-document claims are processed in parallel rather than
    serially. The synchronous ``extract_all`` remains for callers that
    don't want an event loop.

Contract:
    Input:  list[InputDocument], claim_category
    Output: ExtractionResult
    Errors: Never crashes; sets per-document quality=UNREADABLE and
            status=DEGRADED on extraction failure.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from ..llm import GeminiClient, LLMError
from ..models import (
    DocumentQuality,
    DocumentType,
    ExtractedDocument,
    ExtractionResult,
    InputDocument,
    StageStatus,
    VerificationIssue,
)

logger = logging.getLogger(__name__)


EXTRACTION_SYSTEM = """You are a medical document extraction expert for an Indian
health-insurance claims system. Extract structured data from the document image
provided. Be conservative: if a field is illegible or not visible, use null. Do
not invent data. Return ONLY valid JSON matching the schema."""


EXTRACTION_SCHEMA_HINT = {
    "document_type": "PRESCRIPTION | HOSPITAL_BILL | PHARMACY_BILL | LAB_REPORT | DIAGNOSTIC_REPORT | DENTAL_REPORT | DISCHARGE_SUMMARY | UNKNOWN",
    "quality": "GOOD | DEGRADED | UNREADABLE",
    "confidence": "0.0 - 1.0",
    "fields": {
        "patient_name": "string|null",
        "patient_age": "number|null",
        "patient_gender": "M|F|null",
        "doctor_name": "string|null",
        "doctor_registration": "string|null  e.g. KA/45678/2015",
        "hospital_name": "string|null",
        "date": "YYYY-MM-DD|null",
        "diagnosis": "string|null",
        "treatment": "string|null",
        "medicines": ["string", "..."],
        "tests_ordered": ["string", "..."],
        "total": "number|null",
    },
    "line_items": [{"description": "string", "amount": "number"}],
    "warnings": ["short strings describing illegible/obscured parts"],
}


class DocumentExtractor:
    def __init__(self, llm: Optional[GeminiClient] = None):
        self.llm = llm or GeminiClient()

    # ------------------------------------------------------------------
    def extract_all(
        self, docs: List[InputDocument], *, simulate_failure: bool = False
    ) -> ExtractionResult:
        """Synchronous extraction (one doc at a time)."""
        per_doc = [self._extract_safely(d, simulate_failure=simulate_failure) for d in docs]
        return self._build_result(per_doc, docs)

    async def extract_all_async(
        self, docs: List[InputDocument], *, simulate_failure: bool = False
    ) -> ExtractionResult:
        """Async extraction — fans out across documents in parallel.

        Each document is run on a worker thread so independent Gemini calls
        overlap. The result is identical to ``extract_all``.
        """
        if not docs:
            return ExtractionResult(status=StageStatus.OK, documents=[], issues=[])

        async def _run(d: InputDocument) -> ExtractedDocument:
            return await asyncio.to_thread(
                self._extract_safely, d, simulate_failure
            )

        per_doc: List[ExtractedDocument] = await asyncio.gather(*(_run(d) for d in docs))
        return self._build_result(list(per_doc), docs)

    # ------------------------------------------------------------------
    def _extract_safely(
        self, doc: InputDocument, simulate_failure: bool = False
    ) -> ExtractedDocument:
        """Run ``_extract_one`` with fallback handling. Never raises."""
        try:
            if simulate_failure:
                raise LLMError("Simulated component failure (TC011)")
            return self._extract_one(doc)
        except LLMError as e:
            logger.warning("Extraction failed for %s: %s", doc.file_id, e)
            return ExtractedDocument(
                file_id=doc.file_id,
                document_type=DocumentType(
                    doc.actual_type.value if isinstance(doc.actual_type, DocumentType)
                    else (doc.actual_type or "UNKNOWN")
                ),
                quality=DocumentQuality.DEGRADED,
                confidence=0.4,
                fields={},
                warnings=[f"Extraction failed: {e}. Used fallback."],
            )

    def _build_result(
        self, per_doc: List[ExtractedDocument], inputs: List[InputDocument]
    ) -> ExtractionResult:
        issues: List[VerificationIssue] = []
        any_failed = False
        any_unreadable = False
        any_ocr_recovered = False

        # Build a quick lookup so we can grab original file names for messaging.
        name_lookup = {d.file_id: (d.file_name or d.file_id) for d in inputs}

        for ext in per_doc:
            if any(w.startswith("Extraction failed") for w in ext.warnings):
                any_failed = True
            if any(w.startswith("OCR fallback recovered") for w in ext.warnings):
                any_ocr_recovered = True
            if ext.quality == DocumentQuality.UNREADABLE:
                any_unreadable = True
                issues.append(
                    VerificationIssue(
                        code="UNREADABLE",
                        file_id=ext.file_id,
                        found=ext.document_type.value,
                        message=(
                            f"We couldn't read your {ext.document_type.value.lower().replace('_', ' ')} "
                            f"('{name_lookup.get(ext.file_id, ext.file_id)}'). The image is too blurry "
                            "or has low contrast. Please re-upload a clearer photo or scan."
                        ),
                    )
                )

        if any_unreadable:
            return ExtractionResult(
                status=StageStatus.BLOCKED,
                documents=per_doc,
                issues=issues,
                user_message=self._unreadable_message(issues),
            )

        status = StageStatus.OK
        if any_failed or any_ocr_recovered:
            status = StageStatus.DEGRADED
        return ExtractionResult(status=status, documents=per_doc, issues=issues)

    def _extract_one(self, doc: InputDocument) -> ExtractedDocument:
        # Test-mode: content already supplied (or only patient name hint)
        if doc.content is not None or doc.patient_name_on_doc:
            return self._from_test_content(doc)

        # Test-mode quality hint with no content (e.g., UNREADABLE blurry bill)
        # If we ALSO have raw bytes, try the OCR fallback before giving up.
        is_unreadable_hint = doc.quality == DocumentQuality.UNREADABLE or (
            isinstance(doc.quality, str) and doc.quality == "UNREADABLE"
        )
        if is_unreadable_hint:
            if doc.file_bytes and self.llm.is_ready:
                ocr = self._ocr_fallback(doc, reason="declared_unreadable")
                if ocr is not None:
                    return ocr
            return ExtractedDocument(
                file_id=doc.file_id,
                document_type=self._coerce_type(doc.actual_type),
                quality=DocumentQuality.UNREADABLE,
                confidence=0.1,
                fields={},
                warnings=["Document marked unreadable — extraction skipped."],
            )

        # Real mode: image / pdf bytes
        if not doc.file_bytes:
            # No content + no bytes: treat as missing
            return ExtractedDocument(
                file_id=doc.file_id,
                document_type=self._coerce_type(doc.actual_type),
                quality=DocumentQuality.DEGRADED,
                confidence=0.3,
                fields={},
                warnings=["No file bytes and no test content provided."],
            )
        return self._extract_with_gemini(doc)

    # ------------------------------------------------------------------
    def _from_test_content(self, doc: InputDocument) -> ExtractedDocument:
        c: Dict[str, Any] = dict(doc.content) if doc.content else {}
        # Normalise patient name — explicit hint always wins
        if doc.patient_name_on_doc:
            c["patient_name"] = doc.patient_name_on_doc

        line_items = list(c.get("line_items", []))
        quality = (
            DocumentQuality(doc.quality.value) if isinstance(doc.quality, DocumentQuality)
            else DocumentQuality(doc.quality) if isinstance(doc.quality, str) and doc.quality
            else DocumentQuality.GOOD
        )
        return ExtractedDocument(
            file_id=doc.file_id,
            document_type=self._coerce_type(doc.actual_type),
            quality=quality,
            confidence=0.95 if quality == DocumentQuality.GOOD else 0.5,
            fields=c,
            line_items=line_items,
        )

    @staticmethod
    def _coerce_type(t: Any) -> DocumentType:
        if isinstance(t, DocumentType):
            return t
        if isinstance(t, str) and t in DocumentType.__members__:
            return DocumentType(t)
        return DocumentType.UNKNOWN

    # ------------------------------------------------------------------
    # Real-mode extraction with automatic OCR fallback.
    #
    # We try the strict structured prompt first (cheap, high-precision).
    # If the result is *thin* — declared UNREADABLE, low confidence, no
    # populated fields, or no line items on a bill — we re-run the image
    # through the OCR-style prompt which is more permissive and will at
    # least transcribe whatever text is visible.
    # ------------------------------------------------------------------
    _OCR_CONFIDENCE_THRESHOLD = 0.45

    def _extract_with_gemini(self, doc: InputDocument) -> ExtractedDocument:
        prompt = (
            "Extract structured data from the medical document image.\n\n"
            "Return JSON exactly matching this schema (use null/[] when unknown):\n"
            f"{json.dumps(EXTRACTION_SCHEMA_HINT, indent=2)}\n\n"
            f"Hint: This document was uploaded as type "
            f"'{(doc.actual_type.value if isinstance(doc.actual_type, DocumentType) else doc.actual_type) or 'UNKNOWN'}'. "
            "Confirm or correct the document_type field accordingly."
        )
        result = self.llm.generate_json(
            prompt,
            system=EXTRACTION_SYSTEM,
            images=[{"mime_type": doc.mime_type or "image/jpeg", "data": doc.file_bytes}],
        )
        ext = self._build_extracted(doc, result.data, raw=result.raw_text)

        # Decide whether to fall back to OCR.
        if self._needs_ocr_fallback(ext):
            ocr = self._ocr_fallback(doc, reason="thin_extraction", structured=ext)
            if ocr is not None:
                return ocr
        return ext

    @staticmethod
    def _needs_ocr_fallback(ext: ExtractedDocument) -> bool:
        if ext.quality == DocumentQuality.UNREADABLE:
            return True
        if ext.confidence < DocumentExtractor._OCR_CONFIDENCE_THRESHOLD:
            return True
        # Empty / nothing-useful extraction
        non_null_fields = sum(1 for v in (ext.fields or {}).values() if v not in (None, "", [], {}))
        if non_null_fields == 0 and not ext.line_items:
            return True
        return False

    def _ocr_fallback(
        self,
        doc: InputDocument,
        *,
        reason: str,
        structured: Optional[ExtractedDocument] = None,
    ) -> Optional[ExtractedDocument]:
        """Run the OCR-style permissive prompt on the image.

        Returns ``None`` if the LLM is not configured or the OCR pass also
        fails — caller falls back to the structured (or stub) result.
        """
        if not (doc.file_bytes and self.llm.is_ready):
            return None
        try:
            declared = (
                doc.actual_type.value if isinstance(doc.actual_type, DocumentType)
                else (doc.actual_type or "UNKNOWN")
            )
            res = self.llm.ocr_image(
                doc.file_bytes,
                mime_type=doc.mime_type or "image/jpeg",
                declared_type=declared,
            )
        except LLMError as e:
            logger.warning("OCR fallback failed for %s: %s", doc.file_id, e)
            if structured is not None:
                structured.warnings.append(f"OCR fallback also failed: {e}")
            return None

        ocr_ext = self._build_extracted(doc, res.data, raw=res.raw_text, ocr=True)

        # Recovery decision: did OCR get us anything the structured pass missed?
        ocr_has_content = bool(
            (ocr_ext.fields and any(v for v in ocr_ext.fields.values()))
            or ocr_ext.line_items
            or (res.data.get("raw_text") or "").strip()
        )
        if not ocr_has_content:
            # OCR didn't recover anything either → keep UNREADABLE.
            ocr_ext.quality = DocumentQuality.UNREADABLE
            ocr_ext.confidence = min(ocr_ext.confidence, 0.15)
            ocr_ext.warnings.append(
                f"OCR fallback ({reason}) returned no usable content — document is unreadable."
            )
            return ocr_ext

        # OCR recovered something — clamp quality to DEGRADED and surface it.
        if ocr_ext.quality == DocumentQuality.UNREADABLE:
            ocr_ext.quality = DocumentQuality.DEGRADED
        ocr_ext.confidence = min(ocr_ext.confidence, 0.6)
        ocr_ext.warnings.insert(
            0, f"OCR fallback recovered content from a {reason.replace('_', ' ')} document."
        )
        return ocr_ext

    def _build_extracted(
        self,
        doc: InputDocument,
        data: Dict[str, Any],
        *,
        raw: Optional[str] = None,
        ocr: bool = False,
    ) -> ExtractedDocument:
        try:
            doc_type = DocumentType(data.get("document_type") or "UNKNOWN")
        except ValueError:
            doc_type = DocumentType.UNKNOWN
        # If model didn't say, prefer the user's declared type.
        if doc_type == DocumentType.UNKNOWN:
            doc_type = self._coerce_type(doc.actual_type)
        try:
            quality = DocumentQuality(data.get("quality") or ("DEGRADED" if ocr else "GOOD"))
        except ValueError:
            quality = DocumentQuality.DEGRADED if ocr else DocumentQuality.GOOD
        return ExtractedDocument(
            file_id=doc.file_id,
            document_type=doc_type,
            quality=quality,
            confidence=float(data.get("confidence", 0.5 if ocr else 0.7)),
            fields=data.get("fields") or {},
            line_items=data.get("line_items") or [],
            warnings=list(data.get("warnings") or []),
            raw_extraction=raw,
        )

    # ------------------------------------------------------------------
    @staticmethod
    def _unreadable_message(issues: List[VerificationIssue]) -> str:
        bullets = "\n".join(f"  • {i.message}" for i in issues if i.code == "UNREADABLE")
        return (
            "We couldn't read one or more of your documents:\n"
            f"{bullets}\n\n"
            "Please re-upload clearer images of the listed documents. We have "
            "kept the rest of your submission so you only need to replace the "
            "unreadable file(s)."
        )
