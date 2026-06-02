"""Batch integrity verification for lineage records.

Recomputes SHA-256 hashes and verifies HMAC signatures to detect
tampering in the append-only lineage store.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from reinvention_ai_tools.backend.data_models.lineage import LineageIntegrityCheck
from reinvention_ai_tools.backend.db_operations import lineage_db
from reinvention_ai_tools.backend.db_operations.database import AsyncSessionLocal
from reinvention_ai_tools.backend.lineage.integrity.signature_service import SignatureService
from reinvention_ai_tools.backend.schemas.lineage_schemas import (
    IntegrityCheckStatus,
    IntegrityRecordResult,
    LineageIntegrityRequest,
    LineageIntegrityResponse,
)
from reinvention_ai_tools.config import settings


class IntegrityChecker:
    """Verify tamper-evidence of lineage records."""

    async def verify_lineage_integrity(
        self,
        request: LineageIntegrityRequest,
        tenant_id: str,
    ) -> LineageIntegrityResponse:
        started_at = datetime.now(timezone.utc)
        results: list[IntegrityRecordResult] = []
        passed = 0
        failed = 0

        async with AsyncSessionLocal() as db:
            records = await lineage_db.get_records_for_integrity_check(
                db,
                record_ids=request.lineage_record_ids,
                window_hours=request.verification_window_hours,
                tenant_id=tenant_id,
            )

            for rec in records:
                expected_hash = SignatureService.compute_record_hash(
                    lineage_record_id=rec.lineage_record_id,
                    artifact_id=rec.artifact_id,
                    tool_id=rec.tool_id,
                    tool_version=rec.tool_version,
                    inputs=rec.inputs,
                    tenant_id=rec.tenant_id,
                    created_at=rec.created_at,
                )

                error_msg = None
                if expected_hash != rec.record_hash:
                    error_msg = "Hash mismatch (record may have been tampered with)"
                elif rec.signature and not SignatureService.verify_signature(
                    rec.record_hash, rec.signature
                ):
                    error_msg = "Signature verification failed"

                is_valid = error_msg is None
                if is_valid:
                    passed += 1
                else:
                    failed += 1

                results.append(
                    IntegrityRecordResult(
                        lineage_record_id=rec.lineage_record_id,
                        is_valid=is_valid,
                        error_message=error_msg,
                    )
                )

            # Persist check result
            check = LineageIntegrityCheck(
                check_started_at=started_at,
                check_completed_at=datetime.now(timezone.utc),
                total_records_checked=len(results),
                records_passed=passed,
                records_failed=failed,
                failures=[r.model_dump() for r in results if not r.is_valid] or None,
                status="completed",
                region=settings.REGION,
            )
            await lineage_db.insert_integrity_check(db, check)
            await db.commit()
            check_id = str(check.check_id)

        return LineageIntegrityResponse(
            check_id=check_id,
            total_records_checked=len(results),
            records_passed=passed,
            records_failed=failed,
            results=results,
            status=IntegrityCheckStatus.COMPLETED,
        )
