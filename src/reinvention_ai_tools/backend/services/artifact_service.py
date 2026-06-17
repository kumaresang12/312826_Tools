"""Artifact Service implementation."""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from fastapi import HTTPException, Response, status
from minio.error import S3Error
from sqlalchemy import Text, asc, cast, desc, func, literal, or_, select
from sqlalchemy.exc import IntegrityError

from reinvention_ai_tools.backend.data_models.artifact import (
    Artifact as ArtifactModel,
    ArtifactVersion as VersionModel,
)
from reinvention_ai_tools.backend.data_models.lineage import LineageRecord
from reinvention_ai_tools.backend.data_models.tenant import TenantSettings
from reinvention_ai_tools.backend.db_operations.database import AsyncSessionLocal
from reinvention_ai_tools.backend.db_operations.redis_client import RedisClient
from reinvention_ai_tools.backend.schemas.artifact_schemas import (
    ArtifactSummary,
    ArtifactResponse,
    ArtifactStatus,
    ArtifactVersionListResponse,
    ArtifactVersionSummary,
    CreateArtifactRequest,
    CreateVersionRequest,
    Pagination,
    QueryMetadata,
    SearchRequest,
    SearchResponse,
    SearchSortBy,
    SoftDeleteArtifactRequest,
    SUPPORTED_ARTIFACT_TYPES,
)
from reinvention_ai_tools.backend.schemas.export_schemas import (
    ARTIFACT_TYPE_EXPORT_FORMATS,
    ExportRequest,
    ExportResponse,
)
from reinvention_ai_tools.backend.services.exceptions import (
    InvalidArtifactType,
    ResidencyViolation,
    TenantNotFound,
)
from reinvention_ai_tools.backend.utils.artifact_id import canonicalize_artifact_id
from reinvention_ai_tools.config import settings
from reinvention_ai_tools.storage.minio_client import (
    client as minio_client,
    copy_file_into_artifact,
    delete_temp_artifact,
    build_download_url,
    _resolve_bucket,
)
from event_library import send_event, EventContext


class ArtifactService:
    """Service for managing artifacts, versions and lineage."""

    _SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
    _LINEAGE_ID_RE = re.compile(r"^lineage_[A-Za-z0-9][A-Za-z0-9._-]*$")
    _SLUG_SANITIZE_RE = re.compile(r"[^a-z0-9]+")
    _SLUG_HYPHEN_RE = re.compile(r"-{2,}")
    _SLUG_BASE_MAX_LEN = 96
    _SLUG_SUFFIX_LEN = 12

    @classmethod
    def _parse_semver(cls, version: str) -> tuple[int, int, int]:
        match = cls._SEMVER_RE.match(version or "")
        if not match:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid semantic version '{version}'. Expected MAJOR.MINOR.PATCH",
            )
        return int(match.group(1)), int(match.group(2)), int(match.group(3))

    @classmethod
    def _assert_new_version_gt_parent(cls, new_version: str, parent_version: str) -> None:
        if cls._parse_semver(new_version) <= cls._parse_semver(parent_version):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"New version '{new_version}' must be greater than parent '{parent_version}'",
            )

    @staticmethod
    def _idempotency_cache_key(tenant_id: str, key: str) -> str:
        return f"artifact:idempotency:{tenant_id}:{key}"

    @staticmethod
    def _extract_source_filename(content_uri: str) -> str:
        clean_uri = content_uri.split("?")[0]
        parsed = urlparse(clean_uri)
        path = parsed.path.lstrip("/")
        path_parts = [p for p in path.split("/") if p]
        if len(path_parts) >= 2:
            return unquote(path_parts[-1])
        return Path(content_uri).name or "artifact.bin"

    @classmethod
    def _normalize_artifact_slug(cls, raw_slug: str) -> str:
        candidate = cls._SLUG_SANITIZE_RE.sub("-", (raw_slug or "").lower())
        candidate = cls._SLUG_HYPHEN_RE.sub("-", candidate).strip("-")
        candidate = candidate[: cls._SLUG_BASE_MAX_LEN].strip("-")
        return candidate or "artifact"

    @classmethod
    def _build_artifact_slug(cls, source_filename: str, idempotency_key: str) -> str:
        normalized_idempotency_key = (idempotency_key or "").strip()
        if not normalized_idempotency_key:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="idempotency_key must be a non-empty string",
            )
        safe_stem = cls._normalize_artifact_slug(Path(source_filename).stem)
        deterministic_suffix = hashlib.sha256(normalized_idempotency_key.encode("utf-8")).hexdigest()[
            : cls._SLUG_SUFFIX_LEN
        ]
        seconds = datetime.utcnow().strftime("%S")
        nonce = uuid.uuid4().hex[:8]
        return f"{safe_stem}{seconds}-{deterministic_suffix}-{nonce}"

    @staticmethod
    def _build_versioned_object_name(
        tenant_id: str,
        artifact_type: str,
        artifact_slug: str,
        version: str,
        filename: str,
    ) -> str:
        return f"{tenant_id}/{artifact_type}/{artifact_slug}/v{version}/{filename}"

    @staticmethod
    def _delete_artifact_object_best_effort(bucket: str | None, object_name: str | None) -> None:
        if not bucket or not object_name:
            return
        try:
            minio_client.remove_object(bucket, object_name)
        except Exception:
            pass

    @staticmethod
    def _parse_artifact_id(artifact_id: str) -> tuple[str, str, str]:
        artifact_id = canonicalize_artifact_id(artifact_id)
        prefix = "artifact://"
        if not artifact_id.startswith(prefix):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid artifact_id '{artifact_id}'",
            )
        parts = artifact_id[len(prefix):].split("/")
        if len(parts) < 3:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid artifact_id '{artifact_id}'",
            )
        return parts[0], parts[1], "/".join(parts[2:])

    @classmethod
    def _is_valid_lineage_id(cls, lineage_id: str | None) -> bool:
        if not lineage_id:
            return False
        return bool(cls._LINEAGE_ID_RE.match(lineage_id))

    async def create_artifact(
        self,
        request: CreateArtifactRequest,
        tenant_id: str,
        region: str,
        jwt_token: str | None = None,
        response: Response | None = None,
    ) -> ArtifactResponse:
        """Create a new artifact and its initial 1.0.0 version."""
        async with AsyncSessionLocal() as db:
            redis_client = RedisClient()
            cache_key = self._idempotency_cache_key(tenant_id, request.idempotency_key)
            copied_bucket: str | None = None
            copied_object_name: str | None = None
            try:
                if request.artifact_type not in SUPPORTED_ARTIFACT_TYPES:
                    raise InvalidArtifactType(
                        allowed_types=[t.value for t in SUPPORTED_ARTIFACT_TYPES],
                        requested_type=request.artifact_type.value,
                    )
                if region not in settings.SUPPORTED_REGIONS:
                    raise ResidencyViolation(
                        tenant_id=tenant_id,
                        required_region=settings.SUPPORTED_REGIONS,
                        requested_region=region,
                    )

                tenant = (
                    await db.execute(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
                ).scalars().first()
                if not tenant:
                    raise TenantNotFound(tenant_id=tenant_id)

                cached_data = redis_client.get(cache_key)
                if cached_data:
                    try:
                        data = json.loads(cached_data) if isinstance(cached_data, str) else cached_data
                        existing_artifact_id = data.get("artifact_id") if isinstance(data, dict) else str(data)
                    except Exception:
                        existing_artifact_id = str(cached_data)
                    existing_artifact = (
                        await db.execute(
                            select(ArtifactModel).where(
                                ArtifactModel.artifact_id == existing_artifact_id,
                                ArtifactModel.tenant_id == tenant_id,
                            )
                        )
                    ).scalars().first()
                    if existing_artifact:
                        if response:
                            response.status_code = status.HTTP_200_OK
                        return self._to_response(existing_artifact)

                artifact_type = request.artifact_type.value
                version = "1.0.0"
                filename = self._extract_source_filename(request.content_uri)
                artifact_slug = self._build_artifact_slug(filename, request.idempotency_key)
                artifact_id = f"artifact://{tenant_id}/{artifact_type}/{artifact_slug}"
                if request.base_artifact_id:
                    parsed_tenant, parsed_type, parsed_slug = self._parse_artifact_id(request.base_artifact_id)
                    if parsed_tenant != tenant_id:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="base_artifact_id tenant_id mismatch",
                        )
                    if parsed_type != artifact_type:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="base_artifact_id artifact_type mismatch",
                        )
                    artifact_id = request.base_artifact_id
                    artifact_slug = self._normalize_artifact_slug(parsed_slug)

                object_path = self._build_versioned_object_name(
                    tenant_id=tenant_id,
                    artifact_type=artifact_type,
                    artifact_slug=artifact_slug,
                    version=version,
                    filename=filename,
                )

                requested_lineage_id = (
                    request.lineage_record_id if self._is_valid_lineage_id(request.lineage_record_id) else None
                )
                lineage_record = None
                lineage_id = requested_lineage_id or f"lineage_{uuid.uuid4().hex}"
                if requested_lineage_id:
                    lineage_record = (
                        await db.execute(
                            select(LineageRecord).where(LineageRecord.lineage_record_id == requested_lineage_id)
                        )
                    ).scalars().first()
                    if lineage_record:
                        if lineage_record.tenant_id != tenant_id:
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail="lineage_record_id tenant_id mismatch",
                            )
                        if (
                            lineage_record.artifact_id != artifact_id
                            or lineage_record.artifact_version != version
                            or lineage_record.artifact_type != artifact_type
                        ):
                            raise HTTPException(
                                status_code=status.HTTP_409_CONFLICT,
                                detail=(
                                    "lineage_record_id already bound to a different artifact context; "
                                    "lineage records are append-only"
                                ),
                            )

                try:
                    storage_result = copy_file_into_artifact(
                        request.content_uri,
                        tenant_id,
                        artifact_type,
                        object_name_override=object_path,
                    )
                    copied_bucket = storage_result.get("bucket")
                    copied_object_name = storage_result.get("object_name") or object_path
                    content_hash = storage_result.get("sha256")
                    obj_stat = minio_client.stat_object(storage_result.get("bucket"), object_path)
                except S3Error:
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail={"code": "ARTIFACT_STORAGE_FAILED", "message": "Failed to move artifact to permanent storage"},
                    )
                if not lineage_record:
                    # Break FK cycle cleanly:
                    # - lineage_records.artifact_id -> artifacts.artifact_id
                    # - artifacts.lineage_record_id -> lineage_records.lineage_record_id
                    # Insert lineage row first with nullable artifact_id, then backfill artifact_id after artifact insert.
                    lineage_record = LineageRecord(
                        lineage_record_id=lineage_id,
                        artifact_id=None,
                        artifact_version=version,
                        artifact_type=artifact_type,
                        tool_id=request.metadata.created_by_tool,
                        tool_version=request.metadata.tool_version,
                        tenant_id=tenant_id,
                        record_hash=content_hash or "",
                    )
                    db.add(lineage_record)
                    await db.flush()

                retention_days = getattr(settings, "EXPORT_RETENTION_DAYS", 90)
                artifact = ArtifactModel(
                    artifact_id=artifact_id,
                    tenant_id=tenant_id,
                    version=version,
                    parent_version=None,
                    artifact_type=artifact_type,
                    classification=request.classification.value,
                    residency=settings.REGION,
                    storage_uri=object_path,
                    size_bytes=int(getattr(obj_stat, "size", 0) or 0),
                    content_hash=content_hash or "",
                    metadata_json=request.metadata.model_dump(),
                    tags=request.tags or [],
                    lineage_record_id=lineage_id,
                    created_by_tool=request.metadata.created_by_tool,
                    tool_version=request.metadata.tool_version,
                    status=ArtifactStatus.ACTIVE.value,
                    retention_expires_at=datetime.utcnow() + timedelta(days=retention_days),
                )
                initial_version = VersionModel(
                    artifact_id=artifact_id,
                    tenant_id=tenant_id,
                    version=version,
                    parent_version=None,
                    change_summary="Initial version",
                    created_by_tool=request.metadata.created_by_tool,
                    lineage_record_id=lineage_id,
                    status=ArtifactStatus.ACTIVE.value,
                )
                db.add(artifact)
                db.add(initial_version)
                if lineage_record.artifact_id is None:
                    lineage_record.artifact_id = artifact_id
                try:
                    await db.commit()
                except IntegrityError:
                    await db.rollback()
                    existing_artifact = (
                        await db.execute(
                            select(ArtifactModel).where(
                                ArtifactModel.artifact_id == artifact_id,
                                ArtifactModel.tenant_id == tenant_id,
                            )
                        )
                    ).scalars().first()
                    if existing_artifact:
                        self._delete_artifact_object_best_effort(copied_bucket, copied_object_name)
                        if response:
                            response.status_code = status.HTTP_200_OK
                        return self._to_response(existing_artifact)
                    raise

                redis_client.set(
                    cache_key,
                    json.dumps(
                        {
                            "idempotency_key": request.idempotency_key,
                            "tenant_id": tenant_id,
                            "artifact_id": artifact.artifact_id,
                        }
                    ),
                    ex=settings.REDIS_IDEMPOTENCY_TTL,
                )
                try:
                    delete_temp_artifact(request.content_uri)
                except Exception:
                    pass
                try:
                    await send_event(
                        event_type="tools.artifact.created",
                        context=EventContext(
                            artifact_id=str(uuid.uuid5(uuid.NAMESPACE_URL, artifact.artifact_id)),
                            tenant_id=tenant_id,
                            region=region,
                            tool_id=request.metadata.created_by_tool,
                            actor_type="system",
                            jwt_token=jwt_token,
                        ),
                        payload={
                            "artifact_id": artifact.artifact_id,
                            "artifact_type": artifact_type,
                            "version": version,
                            "classification": request.classification.value,
                            "tags": request.tags or [],
                            "size_bytes": artifact.size_bytes,
                            "lineage_record_id": lineage_id,
                            "tool_id": request.metadata.created_by_tool,
                        },
                    )
                except Exception:
                    pass
                return self._to_response(artifact)
            except (ResidencyViolation, InvalidArtifactType):
                raise
            except Exception:
                await db.rollback()
                redis_client.delete(cache_key)
                self._delete_artifact_object_best_effort(copied_bucket, copied_object_name)
                raise

    async def create_artifact_version(
        self,
        artifact_id: str,
        request: CreateVersionRequest,
        tenant_id: str,
        region: str,
        jwt_token: str | None = None,
    ) -> ArtifactResponse:
        """Create a new immutable version for an existing artifact."""
        artifact_id = canonicalize_artifact_id(artifact_id)
        if region not in settings.SUPPORTED_REGIONS:
            raise ResidencyViolation(
                tenant_id=tenant_id,
                required_region=settings.SUPPORTED_REGIONS,
                requested_region=region,
            )
        self._assert_new_version_gt_parent(request.new_version, request.parent_version)

        async with AsyncSessionLocal() as db:
            copied_bucket: str | None = None
            copied_object_name: str | None = None
            try:
                artifact_row = (
                    await db.execute(
                        select(ArtifactModel).where(
                            ArtifactModel.artifact_id == artifact_id,
                            ArtifactModel.tenant_id == tenant_id,
                        ).with_for_update()
                    )
                ).scalars().first()
                if artifact_row is None:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Artifact {artifact_id} not found")

                parent_row = (
                    await db.execute(
                        select(VersionModel).where(
                            VersionModel.artifact_id == artifact_id,
                            VersionModel.tenant_id == tenant_id,
                            VersionModel.version == request.parent_version,
                        )
                    )
                ).scalars().first()
                if parent_row is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Parent version '{request.parent_version}' not found",
                    )

                existing = (
                    await db.execute(
                        select(VersionModel).where(
                            VersionModel.artifact_id == artifact_id,
                            VersionModel.tenant_id == tenant_id,
                            VersionModel.version == request.new_version,
                        )
                    )
                ).scalars().first()
                if existing:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Version '{request.new_version}' already exists for '{artifact_id}'",
                    )

                parsed_tenant, parsed_type, artifact_slug = self._parse_artifact_id(artifact_id)
                if parsed_tenant != tenant_id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="artifact_id tenant_id mismatch",
                    )
                if parsed_type != artifact_row.artifact_type:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="artifact_id artifact_type mismatch",
                    )

                lineage_record = None
                if request.lineage_record_id:
                    if not self._is_valid_lineage_id(request.lineage_record_id):
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Invalid lineage_record_id format. Expected prefix 'lineage_'",
                        )
                    lineage_record = (
                        await db.execute(
                            select(LineageRecord).where(
                                LineageRecord.lineage_record_id == request.lineage_record_id
                            )
                        )
                    ).scalars().first()
                    if lineage_record:
                        if lineage_record.tenant_id != tenant_id:
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST,
                                detail="lineage_record_id tenant_id mismatch",
                            )
                        if (
                            lineage_record.artifact_id != artifact_id
                            or lineage_record.artifact_version != request.new_version
                            or lineage_record.artifact_type != artifact_row.artifact_type
                        ):
                            raise HTTPException(
                                status_code=status.HTTP_409_CONFLICT,
                                detail=(
                                    "lineage_record_id already bound to a different artifact context; "
                                    "lineage records are append-only"
                                ),
                            )

                filename = self._extract_source_filename(request.content_uri)
                object_path = self._build_versioned_object_name(
                    tenant_id=tenant_id,
                    artifact_type=artifact_row.artifact_type,
                    artifact_slug=artifact_slug,
                    version=request.new_version,
                    filename=filename,
                )
                storage_result = copy_file_into_artifact(
                    request.content_uri,
                    tenant_id,
                    artifact_row.artifact_type,
                    object_name_override=object_path,
                )
                copied_bucket = storage_result.get("bucket")
                copied_object_name = storage_result.get("object_name") or object_path
                content_hash = storage_result.get("sha256") or artifact_row.content_hash
                try:
                    obj_stat = minio_client.stat_object(storage_result.get("bucket"), object_path)
                    object_size = int(getattr(obj_stat, "size", 0) or 0)
                except Exception:
                    object_size = int(artifact_row.size_bytes or 0)

                version_row = VersionModel(
                    artifact_id=artifact_id,
                    tenant_id=tenant_id,
                    version=request.new_version,
                    parent_version=request.parent_version,
                    change_summary=request.change_summary,
                    created_by_tool=artifact_row.created_by_tool,
                    lineage_record_id=artifact_row.lineage_record_id,
                    status=ArtifactStatus.ACTIVE.value,
                )
                db.add(version_row)

                artifact_row.parent_version = request.parent_version
                artifact_row.version = request.new_version
                artifact_row.storage_uri = object_path
                artifact_row.size_bytes = object_size
                artifact_row.content_hash = content_hash
                if request.lineage_record_id:
                    if not lineage_record:
                        lineage_record = LineageRecord(
                            lineage_record_id=request.lineage_record_id,
                            artifact_id=artifact_id,
                            artifact_version=request.new_version,
                            artifact_type=artifact_row.artifact_type,
                            tool_id=artifact_row.created_by_tool,
                            tool_version=artifact_row.tool_version,
                            tenant_id=tenant_id,
                            record_hash=content_hash or "",
                        )
                        db.add(lineage_record)
                        await db.flush()
                    version_row.lineage_record_id = request.lineage_record_id
                    artifact_row.lineage_record_id = request.lineage_record_id

                await db.commit()
                try:
                    delete_temp_artifact(request.content_uri)
                except Exception:
                    pass
                try:
                    await send_event(
                        event_type="tools.artifact.versioned",
                        context=EventContext(
                            artifact_id=artifact_id,
                            tenant_id=tenant_id,
                            region=region,
                            tool_id=artifact_row.created_by_tool,
                            actor_type="system",
                            jwt_token=jwt_token,
                        ),
                        payload={
                            "artifact_id": artifact_id,
                            "artifact_type": artifact_row.artifact_type,
                            "version": request.new_version,
                            "parent_version": request.parent_version,
                            "change_summary": request.change_summary,
                            "size_bytes": object_size,
                        },
                    )
                except Exception:
                    pass
                return self._to_response(artifact_row)
            except Exception:
                await db.rollback()
                self._delete_artifact_object_best_effort(copied_bucket, copied_object_name)
                raise

    async def get_artifact(
        self,
        artifact_id: str,
        tenant_id: str,
        version: str | None = None,
    ) -> ArtifactResponse:
        """Get artifact by id and optional version."""
        artifact_id = canonicalize_artifact_id(artifact_id)
        async with AsyncSessionLocal() as db:
            artifact = (
                await db.execute(
                    select(ArtifactModel).where(
                        ArtifactModel.artifact_id == artifact_id,
                        ArtifactModel.tenant_id == tenant_id,
                    )
                )
            ).scalars().first()
            if not artifact:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Artifact {artifact_id} not found")

            if version and version != artifact.version:
                version_row = (
                    await db.execute(
                        select(VersionModel).where(
                            VersionModel.artifact_id == artifact_id,
                            VersionModel.tenant_id == tenant_id,
                            VersionModel.version == version,
                        )
                    )
                ).scalars().first()
                if version_row is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Version '{version}' not found for artifact {artifact_id}",
                    )
                artifact.version = version_row.version
                artifact.parent_version = version_row.parent_version
                if version_row.lineage_record_id:
                    artifact.lineage_record_id = version_row.lineage_record_id
            return self._to_response(artifact)

    async def list_artifact_versions(self, artifact_id: str, tenant_id: str) -> ArtifactVersionListResponse:
        """Return all versions for a given artifact, newest first."""
        artifact_id = canonicalize_artifact_id(artifact_id)
        async with AsyncSessionLocal() as db:
            artifact = (
                await db.execute(
                    select(ArtifactModel).where(
                        ArtifactModel.artifact_id == artifact_id,
                        ArtifactModel.tenant_id == tenant_id,
                    )
                )
            ).scalars().first()
            if artifact is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Artifact {artifact_id} not found")

            rows = (
                await db.execute(
                    select(VersionModel).where(
                        VersionModel.artifact_id == artifact_id,
                        VersionModel.tenant_id == tenant_id,
                    ).order_by(VersionModel.created_at.desc())
                )
            ).scalars().all()
            versions = [
                ArtifactVersionSummary(
                    artifact_id=row.artifact_id,
                    version=row.version,
                    parent_version=row.parent_version,
                    change_summary=row.change_summary,
                    created_at=row.created_at,
                    lineage_record_id=row.lineage_record_id,
                    status=row.status,
                )
                for row in rows
            ]
            return ArtifactVersionListResponse(artifact_id=artifact_id, versions=versions)

    async def search_artifacts(self, request: SearchRequest, tenant_id: str) -> SearchResponse:
        """Search artifacts with full-text query, filters and pagination."""
        start = time.perf_counter()
        filters = request.filters

        # Enforce tenant isolation in query path irrespective of client payload.
        effective_tenant_id = tenant_id
        if filters and filters.tenant_id and filters.tenant_id != tenant_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="filters.tenant_id must match authenticated tenant context",
            )

        conditions = [
            ArtifactModel.tenant_id == effective_tenant_id,
            ArtifactModel.status == ArtifactStatus.ACTIVE.value,
        ]

        if filters:
            if filters.artifact_type:
                conditions.append(ArtifactModel.artifact_type == filters.artifact_type.value)
            if filters.classification:
                conditions.append(ArtifactModel.classification == filters.classification.value)
            if filters.tags:
                conditions.append(ArtifactModel.tags.op("&&")(filters.tags))
            if filters.created_after:
                conditions.append(ArtifactModel.created_at >= filters.created_after)
            if filters.created_before:
                conditions.append(ArtifactModel.created_at <= filters.created_before)

        normalized_query = (request.query or "").strip()
        requested_sort = request.sort_by
        # metadata_json is a JSON column; use PostgreSQL ->> extraction for text search compatibility.
        title_expr = func.coalesce(ArtifactModel.metadata_json.op("->>")("title"), "")
        should_rank_by_relevance = requested_sort == SearchSortBy.RELEVANCE and bool(normalized_query)
        relevance_expr = None

        if normalized_query:
            description_expr = func.coalesce(ArtifactModel.metadata_json.op("->>")("description"), "")
            tags_expr = func.coalesce(func.array_to_string(ArtifactModel.tags, literal(" ")), "")
            search_text_expr = func.concat(
                title_expr,
                literal(" "),
                description_expr,
                literal(" "),
                tags_expr,
            )
            ts_query = func.plainto_tsquery("english", normalized_query)
            ts_vector = func.to_tsvector("english", search_text_expr)
            if should_rank_by_relevance:
                relevance_expr = func.ts_rank(ts_vector, ts_query)
            conditions.append(
                or_(
                    ts_vector.op("@@")(ts_query),
                    cast(ArtifactModel.tags, Text).ilike(f"%{normalized_query}%"),
                )
            )

        async with AsyncSessionLocal() as db:
            total_count_stmt = select(func.count()).select_from(ArtifactModel).where(*conditions)
            total_count = int((await db.execute(total_count_stmt)).scalar_one() or 0)

            base_stmt = (
                select(
                    ArtifactModel.artifact_id,
                    ArtifactModel.version,
                    ArtifactModel.artifact_type,
                    title_expr.label("title"),
                    ArtifactModel.classification,
                    ArtifactModel.created_at,
                    ArtifactModel.size_bytes,
                )
                .where(*conditions)
            )

            if requested_sort == SearchSortBy.RELEVANCE:
                if should_rank_by_relevance and relevance_expr is not None:
                    base_stmt = base_stmt.order_by(
                        relevance_expr.desc(),
                        ArtifactModel.created_at.desc(),
                        ArtifactModel.artifact_id.asc(),
                    )
                else:
                    base_stmt = base_stmt.order_by(
                        ArtifactModel.created_at.desc(),
                        ArtifactModel.artifact_id.asc(),
                    )
            elif requested_sort == SearchSortBy.CREATED_AT_ASC:
                base_stmt = base_stmt.order_by(asc(ArtifactModel.created_at), asc(ArtifactModel.artifact_id))
            elif requested_sort == SearchSortBy.SIZE_DESC:
                base_stmt = base_stmt.order_by(desc(ArtifactModel.size_bytes), desc(ArtifactModel.created_at))
            else:
                base_stmt = base_stmt.order_by(desc(ArtifactModel.created_at), asc(ArtifactModel.artifact_id))

            rows = (
                await db.execute(
                    base_stmt.offset(request.offset).limit(request.limit)
                )
            ).all()

        results = [
            ArtifactSummary(
                artifact_id=row.artifact_id,
                version=row.version,
                artifact_type=row.artifact_type,
                title=row.title or "",
                classification=row.classification,
                created_at=row.created_at,
                size_bytes=int(row.size_bytes or 0),
            )
            for row in rows
        ]

        has_more = request.offset + len(results) < total_count
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        return SearchResponse(
            results=results,
            pagination=Pagination(
                total_count=total_count,
                limit=request.limit,
                offset=request.offset,
                has_more=has_more,
            ),
            query_metadata=QueryMetadata(
                query=normalized_query or None,
                total_hits=total_count,
                search_time_ms=max(elapsed_ms, 0),
            ),
        )

    async def soft_delete_artifact(
        self,
        artifact_id: str,
        tenant_id: str,
        request: SoftDeleteArtifactRequest,
        jwt_token: str | None = None,
    ) -> ArtifactResponse:
        """Soft delete an artifact by marking it as deleted."""
        artifact_id = canonicalize_artifact_id(artifact_id)
        async with AsyncSessionLocal() as db:
            artifact = (
                await db.execute(
                    select(ArtifactModel).where(
                        ArtifactModel.artifact_id == artifact_id,
                        ArtifactModel.tenant_id == tenant_id,
                    ).with_for_update()
                )
            ).scalars().first()

            if not artifact:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Artifact {artifact_id} not found",
                )

            if artifact.status == ArtifactStatus.DELETED.value:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Artifact {artifact_id} is already deleted",
                )

            if artifact.legal_hold:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Artifact {artifact_id} is under legal hold and cannot be deleted",
                )

            artifact.status = ArtifactStatus.DELETED.value
            artifact.deleted_at = datetime.utcnow()
            artifact.deleted_by = request.deleted_by
            artifact.deletion_reason = request.deletion_reason

            await db.commit()
            await db.refresh(artifact)

            try:
                await send_event(
                    event_type="tools.artifact.deleted",
                    context=EventContext(
                        artifact_id=artifact_id,
                        tenant_id=tenant_id,
                        tool_id=artifact.created_by_tool,
                        actor_type="system",
                        jwt_token=jwt_token,
                    ),
                    payload={
                        "artifact_id": artifact_id,
                        "artifact_type": artifact.artifact_type,
                        "version": artifact.version,
                        "deleted_by": request.deleted_by,
                        "deletion_reason": request.deletion_reason,
                        "deleted_at": str(artifact.deleted_at),
                    },
                )
            except Exception:
                pass

            return self._to_response(artifact)

    async def export_artifact(
        self,
        artifact_id: str,
        tenant_id: str,
        request: ExportRequest,
    ) -> ExportResponse:
        """Validate format eligibility, generate a signed URL and return an ExportResponse."""
        artifact_id = canonicalize_artifact_id(artifact_id)
        artifact = await self.get_artifact(artifact_id, tenant_id, version=request.version)

        artifact_type = (
            artifact.artifact_type.value
            if hasattr(artifact.artifact_type, "value")
            else str(artifact.artifact_type)
        )
        available_formats = ARTIFACT_TYPE_EXPORT_FORMATS.get(artifact_type, [])

        if request.format not in available_formats:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "EXPORT_DENIED",
                    "message": f"Export format '{request.format}' not allowed for artifact type '{artifact_type}'",
                    "artifact_type": artifact_type,
                    "requested_format": request.format,
                    "allowed_formats": [f.value for f in available_formats],
                },
            )

        classification = (
            artifact.classification.value
            if hasattr(artifact.classification, "value")
            else str(artifact.classification)
        )
        watermark_required = classification in ("Confidential", "Restricted")
        options = request.options
        watermark_applied = watermark_required or (options.watermark if options else True)

        export_id = f"export_{uuid.uuid4().hex[:12]}"
        expires_seconds = 86400

        bucket = _resolve_bucket()
        signed_url = build_download_url(
            bucket=bucket,
            key=artifact.storage_uri,
            expires_seconds=expires_seconds,
        )
        if signed_url is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "code": "EXPORT_FAILED",
                    "message": "Failed to generate signed download URL for artifact",
                },
            )

        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_seconds)

        return ExportResponse(
            export_id=export_id,
            artifact_id=artifact_id,
            format=request.format,
            signed_url=signed_url,
            expires_at=expires_at,
            export_size_bytes=artifact.size_bytes,
            watermark_applied=watermark_applied,
            policy_decision_id=None,  # populated after OPA integration
        )

    def _to_response(self, model: ArtifactModel) -> ArtifactResponse:
        """Map DB model to API response schema."""
        return ArtifactResponse(
            artifact_id=model.artifact_id,
            version=model.version,
            artifact_type=model.artifact_type,
            metadata=model.metadata_json or {},
            classification=model.classification,
            residency=model.residency,
            tenant_id=model.tenant_id,
            storage_uri=model.storage_uri,
            lineage_record_id=model.lineage_record_id,
            created_at=model.created_at,
            size_bytes=model.size_bytes or 0,
            status=model.status,
            tags=model.tags or [],
        )
 
 