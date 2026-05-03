"""Thin Gemini client with structured JSON output, retries, and timeout handling.

All LLM use in this project flows through here so failures are uniform and
the rest of the system can stay LLM-agnostic.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import google.generativeai as genai
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .config import get_settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Raised on unrecoverable LLM failure."""


class LLMTimeoutError(LLMError):
    pass


class LLMParseError(LLMError):
    pass


@dataclass
class LLMResult:
    data: Dict[str, Any]
    raw_text: str
    model: str


_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.DOTALL)


def _extract_json(text: str) -> Any:
    """Best-effort JSON extraction from an LLM response."""
    text = (text or "").strip()
    if not text:
        raise LLMParseError("Empty LLM response")

    # 1. fenced block
    m = _JSON_BLOCK_RE.search(text)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass

    # 2. raw
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 3. greedy braces
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        chunk = text[start : end + 1]
        try:
            return json.loads(chunk)
        except json.JSONDecodeError as e:
            raise LLMParseError(f"Could not parse JSON from LLM: {e}") from e

    raise LLMParseError("No JSON object found in LLM response")


class GeminiClient:
    """Wrapper around google-generativeai with JSON-mode and timeouts."""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        settings = get_settings()
        self.api_key = api_key or settings.GEMINI_API_KEY
        self.model_name = model or settings.LLM_MODEL
        self.timeout = settings.LLM_TIMEOUT_SECONDS

        if not self.api_key:
            logger.warning("GEMINI_API_KEY is not set — LLM calls will fail")
        else:
            genai.configure(api_key=self.api_key)

        self._model = genai.GenerativeModel(self.model_name) if self.api_key else None

    @property
    def is_ready(self) -> bool:
        return self._model is not None

    @retry(
        reraise=True,
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=4),
        retry=retry_if_exception_type(LLMError),
    )
    def generate_json(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        images: Optional[List[Dict[str, Any]]] = None,
        temperature: float = 0.1,
    ) -> LLMResult:
        """Call Gemini and parse a JSON object from the response.

        ``images`` is a list of dicts with ``mime_type`` and ``data`` (bytes).
        """
        if not self._model:
            raise LLMError("Gemini client is not configured (missing API key)")

        parts: List[Any] = []
        if system:
            parts.append(system + "\n\n")
        parts.append(prompt)
        if images:
            for img in images:
                parts.append({"mime_type": img["mime_type"], "data": img["data"]})

        cfg = {
            "temperature": temperature,
            "response_mime_type": "application/json",
            "max_output_tokens": 2048,
        }

        try:
            resp = self._model.generate_content(
                parts,
                generation_config=cfg,
                request_options={"timeout": self.timeout},
            )
        except Exception as e:  # noqa: BLE001
            msg = str(e).lower()
            if "deadline" in msg or "timeout" in msg:
                raise LLMTimeoutError(str(e)) from e
            raise LLMError(f"Gemini call failed: {e}") from e

        text = getattr(resp, "text", None) or ""
        try:
            data = _extract_json(text)
        except LLMParseError:
            # one repair attempt
            repair = self._model.generate_content(
                f"Reformat the following as valid JSON only, no commentary:\n{text}",
                generation_config={
                    "temperature": 0,
                    "response_mime_type": "application/json",
                },
                request_options={"timeout": self.timeout},
            )
            data = _extract_json(getattr(repair, "text", "") or "")

        if not isinstance(data, dict):
            raise LLMParseError(f"Expected JSON object, got: {type(data).__name__}")
        return LLMResult(data=data, raw_text=text, model=self.model_name)

    # ------------------------------------------------------------------
    # Async wrapper — runs the blocking call in a thread so the FastAPI /
    # orchestrator pipeline can ``asyncio.gather`` multiple extractions in
    # parallel instead of doing them serially.
    # ------------------------------------------------------------------
    async def generate_json_async(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        images: Optional[List[Dict[str, Any]]] = None,
        temperature: float = 0.1,
    ) -> LLMResult:
        return await asyncio.to_thread(
            self.generate_json,
            prompt,
            system=system,
            images=images,
            temperature=temperature,
        )

    # ------------------------------------------------------------------
    # OCR fallback — used by the Document Extractor when a structured
    # extraction returns nothing usable (UNREADABLE quality, low confidence,
    # or all fields null). The prompt is deliberately permissive: it asks
    # the model to *transcribe* anything visible and to return its best
    # guess at the structured fields, marking everything as low-confidence.
    # ------------------------------------------------------------------
    OCR_SYSTEM = (
        "You are an OCR specialist for Indian medical documents. The image you "
        "are about to see is low quality (blurry, skewed, partial shadows, "
        "rubber stamps over text, or handwritten). Your job is two-fold:\n"
        "  1. Transcribe ALL legible text verbatim into ``raw_text`` — preserve "
        "     line breaks. Use '???' for any token you genuinely cannot read.\n"
        "  2. Best-effort populate the structured fields. If a field is "
        "     uncertain, still include your best guess but lower the per-field "
        "     confidence and add a warning. Do not fabricate amounts.\n"
        "Return ONLY valid JSON."
    )

    OCR_SCHEMA = {
        "raw_text": "string  (full transcription, preserve line breaks)",
        "document_type": "PRESCRIPTION | HOSPITAL_BILL | PHARMACY_BILL | LAB_REPORT | DIAGNOSTIC_REPORT | DENTAL_REPORT | DISCHARGE_SUMMARY | UNKNOWN",
        "quality": "DEGRADED | UNREADABLE",
        "confidence": "0.0 - 1.0  (overall — should be <= 0.6 for OCR fallback)",
        "fields": {
            "patient_name": "string|null",
            "doctor_name": "string|null",
            "doctor_registration": "string|null",
            "hospital_name": "string|null",
            "date": "YYYY-MM-DD|null",
            "diagnosis": "string|null",
            "treatment": "string|null",
            "total": "number|null",
        },
        "line_items": [{"description": "string", "amount": "number"}],
        "warnings": ["short strings describing illegible/obscured parts"],
    }

    def ocr_image(
        self,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        *,
        declared_type: Optional[str] = None,
    ) -> LLMResult:
        """Run an aggressive OCR pass on a single image."""
        prompt = (
            "Transcribe and structure this medical document. Even if the image "
            "is blurry or partial, extract whatever you can.\n\n"
            f"The user declared this as type: {declared_type or 'UNKNOWN'}.\n\n"
            "Return JSON exactly matching this schema:\n"
            f"{json.dumps(self.OCR_SCHEMA, indent=2)}"
        )
        return self.generate_json(
            prompt,
            system=self.OCR_SYSTEM,
            images=[{"mime_type": mime_type, "data": image_bytes}],
            temperature=0.0,
        )

    async def ocr_image_async(
        self,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        *,
        declared_type: Optional[str] = None,
    ) -> LLMResult:
        return await asyncio.to_thread(
            self.ocr_image, image_bytes, mime_type, declared_type=declared_type
        )
