"""Lineage service — business logic for lineage CRUD, ancestry, derivations, impact."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from reinvention_ai_tools.backend.data_models.lineage import LineageGraphEdge, LineageRecord
from reinvention_ai_tools.backend.db_operations import lineage_db
from reinvention_ai_tools.backend.db_operations.database import AsyncSessionLocal
from reinvention_ai_tools.backend.db_operations.redis_client import RedisClient
from reinvention_ai_tools.backend.lineage.integrity.signature_service import SignatureService
from reinvention_ai_tools.backend.schemas.lineage_schemas import (
    AncestryNode,
    DerivationNode,
    LineageAncestryResponse,
    LineageCreateRequest,
    LineageDerivationsResponse,
    LineageImpactResponse,
    LineageMetadataOut,
    LineageResponse,
    RiskLevel,
)
from reinvention_ai_tools.config import settings

_DEFAULT_MAX_DEPTH = 5
_MAX_DEPTH_CAP = 10

redis_client = RedisClient()


class LineageService:
    """Orchestrates lineage record creation, graph queries, and caching."""

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    async def create_lineage_record(
        self,
        request: LineageCreateRequest,
        tenant_id: str,
    ) -> LineageResponse:
        """Create an immutable, tamper-evident lineage record + graph edges."""
        lineage_id = request.lineage_record_id or f"lineage_{uuid.uuid4().hex}"
        now = datetime.now(timezone.utc)

        inputs_dict = request.inputs.model_dump(mode="json") if request.inputs else {}
        execution_dict = request.execution.model_dump(mode="json") if request.execution else {}
        governance_dict = request.governance.model_dump(mode="json") if request.governance else {}

        record_hash = SignatureService.compute_record_hash(
            lineage_record_id=lineage_id,
            artifact_id=request.artifact_id,
            tool_id=request.created_by.tool_id,
            tool_version=request.created_by.tool_version,
            inputs=inputs_dict,
            tenant_id=tenant_id,
            created_at=now,
        )
        signature = SignatureService.sign_record(record_hash)

        parameters_hash = None
        if request.inputs and request.inputs.parameters:
            parameters_hash = request.inputs.parameters_hash

        record = LineageRecord(
            lineage_record_id=lineage_id,
            artifact_id=request.artifact_id,
            artifact_version=request.artifact_version,
            artifact_type=request.artifact_type,
            tool_id=request.created_by.tool_id,
            tool_version=request.created_by.tool_version,
            run_id=request.created_by.run_id,
            step_id=request.created_by.step_id,
            invocation_id=request.created_by.invocation_id or f"inv_{uuid.uuid4().hex[:12]}",
            inputs=inputs_dict,
            parameters_hash=parameters_hash,
            tenant_id=tenant_id,
            region=request.governance.region if request.governance else settings.REGION,
            classification=request.governance.classification if request.governance else None,
            policy_decisions=governance_dict.get("policy_decisions", []),
            execution=execution_dict,
            trace_id=request.trace_id,
            created_at=now,
            created_by_system=f"tools-api-{settings.REGION.lower()}",
            record_hash=record_hash,
            signature=signature,
        )

        async with AsyncSessionLocal() as db:
            await lineage_db.insert_lineage_record(db, record)

            # Build graph edges from input artifact refs
            edges: List[LineageGraphEdge] = []
            for ref in (request.inputs.artifact_refs if request.inputs else []):
                edges.append(
                    LineageGraphEdge(
                        source_artifact_id=ref.artifact_id,
                        source_version=ref.artifact_version,
                        target_artifact_id=request.artifact_id,
                        target_version=request.artifact_version,
                        lineage_record_id=lineage_id,
                        tool_id=request.created_by.tool_id,
                        tenant_id=tenant_id,
                    )
                )
            if edges:
                await lineage_db.insert_graph_edges(db, edges)

            await db.commit()

        return self._record_to_response(record)

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def get_lineage_record(
        self,
        lineage_record_id: str,
        tenant_id: str,
    ) -> Optional[LineageResponse]:
        cache_key = f"lineage:record:{tenant_id}:{lineage_record_id}"
        cached = redis_client.get(cache_key)
        if cached:
            return LineageResponse.model_validate_json(cached)

        async with AsyncSessionLocal() as db:
            record = await lineage_db.get_lineage_record(db, lineage_record_id, tenant_id)
            if not record:
                return None
            response = self._record_to_response(record)
            redis_client.set(cache_key, response.model_dump_json(), ex=settings.LINEAGE_CACHE_TTL)
            return response

    # ------------------------------------------------------------------
    # Ancestry
    # ------------------------------------------------------------------

    async def get_ancestry(
        self,
        artifact_id: str,
        max_depth: Optional[int],
        tenant_id: str,
    ) -> LineageAncestryResponse:
        depth = min(max_depth or _DEFAULT_MAX_DEPTH, _MAX_DEPTH_CAP)

        cache_key = f"lineage:ancestry:{tenant_id}:{artifact_id}:{depth}"
        cached = redis_client.get(cache_key)
        if cached:
            return LineageAncestryResponse.model_validate_json(cached)

        async with AsyncSessionLocal() as db:
            rows = await lineage_db.get_ancestry(db, artifact_id, depth, tenant_id)

            # Batch-enrich with artifact metadata
            artifact_ids = [r["artifact_id"] for r in rows]
            artifacts_map = await lineage_db.get_artifacts_by_ids(db, artifact_ids, tenant_id)

        nodes: List[AncestryNode] = []
        max_depth_reached = 0
        for row in rows:
            art = artifacts_map.get(row["artifact_id"])
            nodes.append(
                AncestryNode(
                    artifact_id=row["artifact_id"],
                    artifact_version=row.get("version"),
                    artifact_type=getattr(art, "artifact_type", None) if art else None,
                    created_by_tool=row.get("tool_id"),
                    created_at=getattr(art, "created_at", None) if art else None,
                    depth=row["depth"],
                )
            )
            max_depth_reached = max(max_depth_reached, row["depth"])

        response = LineageAncestryResponse(
            artifact_id=artifact_id,
            ancestry=nodes,
            total_ancestors=len(nodes),
            max_depth_reached=max_depth_reached,
        )
        redis_client.set(cache_key, response.model_dump_json(), ex=settings.LINEAGE_CACHE_TTL)
        return response

    # ------------------------------------------------------------------
    # Derivations
    # ------------------------------------------------------------------

    async def get_derivations(
        self,
        artifact_id: str,
        max_depth: Optional[int],
        tenant_id: str,
    ) -> LineageDerivationsResponse:
        depth = min(max_depth or _DEFAULT_MAX_DEPTH, _MAX_DEPTH_CAP)

        cache_key = f"lineage:derivations:{tenant_id}:{artifact_id}:{depth}"
        cached = redis_client.get(cache_key)
        if cached:
            return LineageDerivationsResponse.model_validate_json(cached)

        async with AsyncSessionLocal() as db:
            rows = await lineage_db.get_derivations(db, artifact_id, depth, tenant_id)

            artifact_ids = [r["artifact_id"] for r in rows]
            artifacts_map = await lineage_db.get_artifacts_by_ids(db, artifact_ids, tenant_id)

        nodes: List[DerivationNode] = []
        max_depth_reached = 0
        for row in rows:
            art = artifacts_map.get(row["artifact_id"])
            nodes.append(
                DerivationNode(
                    artifact_id=row["artifact_id"],
                    artifact_version=row.get("version"),
                    artifact_type=getattr(art, "artifact_type", None) if art else None,
                    created_by_tool=row.get("tool_id"),
                    created_at=getattr(art, "created_at", None) if art else None,
                    depth=row["depth"],
                )
            )
            max_depth_reached = max(max_depth_reached, row["depth"])

        response = LineageDerivationsResponse(
            artifact_id=artifact_id,
            derivations=nodes,
            total_derivations=len(nodes),
            max_depth_reached=max_depth_reached,
        )
        redis_client.set(cache_key, response.model_dump_json(), ex=settings.LINEAGE_CACHE_TTL)
        return response

    # ------------------------------------------------------------------
    # Impact analysis
    # ------------------------------------------------------------------

    async def get_impact_analysis(
        self,
        artifact_id: str,
        tenant_id: str,
    ) -> LineageImpactResponse:
        derivations_resp = await self.get_derivations(artifact_id, _MAX_DEPTH_CAP, tenant_id)
        count = derivations_resp.total_derivations

        if count == 0:
            risk = RiskLevel.LOW
        elif count <= 5:
            risk = RiskLevel.MEDIUM
        elif count <= 20:
            risk = RiskLevel.HIGH
        else:
            risk = RiskLevel.CRITICAL

        return LineageImpactResponse(
            artifact_id=artifact_id,
            dependent_artifacts=derivations_resp.derivations,
            dependent_count=count,
            risk_level=risk,
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _record_to_response(record: LineageRecord) -> LineageResponse:
        from reinvention_ai_tools.backend.schemas.lineage_schemas import CreatedBy

        return LineageResponse(
            lineage_record_id=record.lineage_record_id,
            artifact_id=record.artifact_id,
            artifact_version=record.artifact_version,
            artifact_type=record.artifact_type,
            created_by=CreatedBy(
                tool_id=record.tool_id,
                tool_version=record.tool_version,
                run_id=record.run_id,
                step_id=record.step_id,
                invocation_id=record.invocation_id,
            ),
            inputs=record.inputs or {},
            governance={
                "tenant_id": record.tenant_id,
                "region": record.region,
                "classification": record.classification,
                "policy_decisions": record.policy_decisions or [],
            },
            execution=record.execution or {},
            trace_id=record.trace_id,
            lineage_metadata=LineageMetadataOut(
                created_at=record.created_at,
                created_by_system=record.created_by_system,
                record_hash=record.record_hash,
                signature=record.signature,
                previous_record_hash=record.previous_record_hash,
                chain_index=record.chain_index,
            ),
        )
