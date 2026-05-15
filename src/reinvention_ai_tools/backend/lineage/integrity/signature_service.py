"""HMAC-SHA256 signing and verification for lineage tamper-evidence."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Dict

from reinvention_ai_tools.config import settings


class SignatureService:
    """Stateless service for computing hashes and HMAC signatures on lineage records."""

    @staticmethod
    def _canonical_payload(fields: Dict[str, Any]) -> bytes:
        """Produce a deterministic byte string from *fields* for hashing.

        Keys are sorted, ``default=str`` handles datetime / UUID objects.
        """
        return json.dumps(fields, sort_keys=True, default=str).encode("utf-8")

    @classmethod
    def compute_record_hash(
        cls,
        lineage_record_id: str,
        artifact_id: str | None,
        tool_id: str,
        tool_version: str,
        inputs: Any,
        tenant_id: str,
        created_at: Any,
    ) -> str:
        """Return hex-encoded SHA-256 hash of the canonical lineage fields."""
        payload = cls._canonical_payload(
            {
                "lineage_record_id": lineage_record_id,
                "artifact_id": artifact_id,
                "tool_id": tool_id,
                "tool_version": tool_version,
                "inputs": inputs,
                "tenant_id": tenant_id,
                "created_at": created_at,
            }
        )
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def sign_record(record_hash: str) -> str:
        """Return hex-encoded HMAC-SHA256 of *record_hash* using the configured secret."""
        secret = (settings.LINEAGE_HMAC_SECRET or "").encode("utf-8")
        return hmac.new(secret, record_hash.encode("utf-8"), hashlib.sha256).hexdigest()

    @classmethod
    def verify_signature(cls, record_hash: str, signature: str) -> bool:
        """Constant-time comparison of expected vs actual HMAC."""
        expected = cls.sign_record(record_hash)
        return hmac.compare_digest(expected, signature)
