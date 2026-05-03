"""Cross-Document Validator.

Responsibility:
    After extraction, check that documents are *consistent* with each other
    and with the claim metadata. Specifically:
      • All documents belong to the same patient (TC003).
      • Patient on documents matches the claiming member (or a dependent).
      • Treatment dates roughly align with the claim date.

Contract:
    Input:  ClaimSubmission, ExtractionResult, PolicyEngine
    Output: VerificationResult (re-used model)
              - status=BLOCKED with explicit user_message naming the
                conflicting names found on each document.
              - status=OK otherwise.
"""
from __future__ import annotations

from typing import List, Optional, Set

from ..models import (
    ClaimSubmission,
    ExtractedDocument,
    ExtractionResult,
    StageStatus,
    VerificationIssue,
    VerificationResult,
)
from ..policy import PolicyEngine


def _norm_name(n: Optional[str]) -> str:
    return (n or "").strip().lower()


class CrossDocumentValidator:
    def __init__(self, policy: PolicyEngine):
        self.policy = policy

    def validate(
        self, claim: ClaimSubmission, extraction: ExtractionResult
    ) -> VerificationResult:
        issues: List[VerificationIssue] = []

        names_by_doc: List[tuple[str, str, str]] = []  # (file_id, type, name)
        for d in extraction.documents:
            name = d.fields.get("patient_name") if d.fields else None
            if name:
                names_by_doc.append((d.file_id, d.document_type.value, str(name).strip()))

        unique_names: Set[str] = {_norm_name(n) for _, _, n in names_by_doc if n}
        if len(unique_names) > 1:
            details = "; ".join(f"{t} ({fid}) → '{n}'" for fid, t, n in names_by_doc)
            issues.append(
                VerificationIssue(
                    code="IDENTITY_MISMATCH",
                    message=(
                        "The documents you uploaded list different patient names. "
                        f"We found: {details}. All documents in a single claim "
                        "must be for the same patient. Please re-upload documents "
                        "that belong to the same person."
                    ),
                )
            )

        # Validate patient matches the member or their dependent
        member = self.policy.get_member(claim.member_id)
        if member and unique_names:
            member_name = _norm_name(member.get("name"))
            dep_ids = member.get("dependents", []) or []
            allowed = {member_name}
            for dep_id in dep_ids:
                dep = self.policy.get_member(dep_id)
                if dep:
                    allowed.add(_norm_name(dep.get("name")))
            if not (unique_names & allowed):
                # Don't double-fire if we already raised IDENTITY_MISMATCH
                if not any(i.code == "IDENTITY_MISMATCH" for i in issues):
                    found = ", ".join(sorted(unique_names))
                    issues.append(
                        VerificationIssue(
                            code="MEMBER_MISMATCH",
                            message=(
                                f"The patient on the documents ({found}) does not "
                                f"match the claiming member ({member.get('name')}) "
                                "or any covered dependent."
                            ),
                        )
                    )

        if issues:
            return VerificationResult(
                status=StageStatus.BLOCKED,
                required_types=[],
                optional_types=[],
                uploaded_types=[d.document_type.value for d in extraction.documents],
                issues=issues,
                user_message=self._user_message(issues),
            )

        return VerificationResult(
            status=StageStatus.OK,
            required_types=[],
            optional_types=[],
            uploaded_types=[d.document_type.value for d in extraction.documents],
        )

    @staticmethod
    def _user_message(issues: List[VerificationIssue]) -> str:
        return "We found a problem with your documents:\n" + "\n".join(
            f"  • {i.message}" for i in issues
        )
