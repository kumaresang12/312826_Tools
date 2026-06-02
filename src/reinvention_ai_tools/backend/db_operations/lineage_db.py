"""Async database operations for the lineage subsystem.

All queries are tenant-scoped and use parameterised statements to prevent
SQL injection.  Recursive CTEs are used for ancestry / derivation graph
traversal with configurable max-depth to bound execution time.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import and_, func, literal, literal_column, select, text, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from reinvention_ai_tools.backend.data_models.artifact import Artifact as ArtifactModel
from reinvention_ai_tools.backend.data_models.lineage import (
    LineageGraphEdge,
    LineageIntegrityCheck,
    LineageRecord,
)


# ---------------------------------------------------------------------------
# Lineage record CRUD
# ---------------------------------------------------------------------------

async def insert_lineage_record(db: AsyncSession, record: LineageRecord) -> None:
    """Append-only INSERT of a lineage record."""
    db.add(record)
    await db.flush()


async def insert_graph_edges(db: AsyncSession, edges: List[LineageGraphEdge]) -> None:
    """Bulk insert lineage graph edges."""
    if edges:
        db.add_all(edges)
        await db.flush()


async def get_lineage_record(
    db: AsyncSession,
    lineage_record_id: str,
    tenant_id: str,
) -> Optional[LineageRecord]:
    """Fetch a single lineage record scoped to tenant."""
    result = await db.execute(
        select(LineageRecord).where(
            and_(
                LineageRecord.lineage_record_id == lineage_record_id,
                LineageRecord.tenant_id == tenant_id,
            )
        )
    )
    return result.scalars().first()


async def get_lineage_for_artifact(
    db: AsyncSession,
    artifact_id: str,
    tenant_id: str,
) -> Optional[LineageRecord]:
    """Return the most recent lineage record for an artifact."""
    result = await db.execute(
        select(LineageRecord)
        .where(
            and_(
                LineageRecord.artifact_id == artifact_id,
                LineageRecord.tenant_id == tenant_id,
            )
        )
        .order_by(LineageRecord.created_at.desc())
        .limit(1)
    )
    return result.scalars().first()


# ---------------------------------------------------------------------------
# Recursive CTE: Ancestry (trace inputs backward)
# ---------------------------------------------------------------------------

async def get_ancestry(
    db: AsyncSession,
    artifact_id: str,
    max_depth: int,
    tenant_id: str,
) -> List[Dict[str, Any]]:
    """Walk `lineage_graph_edges` backward via a recursive CTE.

    Returns a list of dicts with keys:
    artifact_id, version, lineage_record_id, tool_id, depth
    """
    query = text("""
        WITH RECURSIVE ancestry AS (
            SELECT e.source_artifact_id AS artifact_id,
                   e.source_version     AS version,
                   e.lineage_record_id,
                   e.tool_id,
                   1 AS depth
            FROM   lineage_graph_edges e
            WHERE  e.target_artifact_id = :artifact_id
              AND  e.tenant_id = :tenant_id

            UNION ALL

            SELECT e.source_artifact_id,
                   e.source_version,
                   e.lineage_record_id,
                   e.tool_id,
                   a.depth + 1
            FROM   ancestry a
            JOIN   lineage_graph_edges e
              ON   e.target_artifact_id = a.artifact_id
             AND   e.tenant_id = :tenant_id
            WHERE  a.depth < :max_depth
        )
        SELECT DISTINCT ON (artifact_id) artifact_id, version, lineage_record_id, tool_id, depth
        FROM   ancestry
        ORDER  BY artifact_id, depth
    """)
    result = await db.execute(
        query,
        {"artifact_id": artifact_id, "tenant_id": tenant_id, "max_depth": max_depth},
    )
    return [dict(row._mapping) for row in result.fetchall()]


# ---------------------------------------------------------------------------
# Recursive CTE: Derivations (trace outputs forward)
# ---------------------------------------------------------------------------

async def get_derivations(
    db: AsyncSession,
    artifact_id: str,
    max_depth: int,
    tenant_id: str,
) -> List[Dict[str, Any]]:
    """Walk `lineage_graph_edges` forward via a recursive CTE."""
    query = text("""
        WITH RECURSIVE derivations AS (
            SELECT e.target_artifact_id AS artifact_id,
                   e.target_version     AS version,
                   e.lineage_record_id,
                   e.tool_id,
                   1 AS depth
            FROM   lineage_graph_edges e
            WHERE  e.source_artifact_id = :artifact_id
              AND  e.tenant_id = :tenant_id

            UNION ALL

            SELECT e.target_artifact_id,
                   e.target_version,
                   e.lineage_record_id,
                   e.tool_id,
                   d.depth + 1
            FROM   derivations d
            JOIN   lineage_graph_edges e
              ON   e.source_artifact_id = d.artifact_id
             AND   e.tenant_id = :tenant_id
            WHERE  d.depth < :max_depth
        )
        SELECT DISTINCT ON (artifact_id) artifact_id, version, lineage_record_id, tool_id, depth
        FROM   derivations
        ORDER  BY artifact_id, depth
    """)
    result = await db.execute(
        query,
        {"artifact_id": artifact_id, "tenant_id": tenant_id, "max_depth": max_depth},
    )
    return [dict(row._mapping) for row in result.fetchall()]


# ---------------------------------------------------------------------------
# Impact helpers
# ---------------------------------------------------------------------------

async def get_dependent_count(
    db: AsyncSession,
    artifact_id: str,
    tenant_id: str,
) -> int:
    """Return count of direct + transitive dependents (max depth 10)."""
    rows = await get_derivations(db, artifact_id, max_depth=10, tenant_id=tenant_id)
    return len(rows)


# ---------------------------------------------------------------------------
# Artifact metadata enrichment (batch)
# ---------------------------------------------------------------------------

async def get_artifacts_by_ids(
    db: AsyncSession,
    artifact_ids: List[str],
    tenant_id: str,
) -> Dict[str, ArtifactModel]:
    """Fetch multiple artifacts in a single query (avoids N+1)."""
    if not artifact_ids:
        return {}
    result = await db.execute(
        select(ArtifactModel).where(
            and_(
                ArtifactModel.artifact_id.in_(artifact_ids),
                ArtifactModel.tenant_id == tenant_id,
            )
        )
    )
    return {a.artifact_id: a for a in result.scalars().all()}


# ---------------------------------------------------------------------------
# Integrity verification helpers
# ---------------------------------------------------------------------------

async def get_records_for_integrity_check(
    db: AsyncSession,
    record_ids: Optional[List[str]],
    window_hours: int,
    tenant_id: str,
) -> Sequence[LineageRecord]:
    """Fetch lineage records that need integrity verification."""
    conditions = [LineageRecord.tenant_id == tenant_id]
    if record_ids:
        conditions.append(LineageRecord.lineage_record_id.in_(record_ids))
    else:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
        conditions.append(LineageRecord.created_at >= cutoff)
    result = await db.execute(select(LineageRecord).where(and_(*conditions)))
    return result.scalars().all()


async def insert_integrity_check(db: AsyncSession, check: LineageIntegrityCheck) -> None:
    """Persist an integrity check result."""
    db.add(check)
    await db.flush()
