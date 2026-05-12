"""MinIO client helpers for artifact storage."""

from __future__ import annotations

import io
import os
import time
import hashlib
from typing import Any
from urllib.parse import urlparse, unquote
from datetime import timedelta

import structlog
from minio import Minio
from minio.error import S3Error
from reinvention_ai_tools.config import settings
from minio.commonconfig import CopySource
from fastapi import HTTPException

logger = structlog.get_logger(__name__)

_DEFAULT_BUCKET = "output-tools-jtbd-text-to-ppt"


def _minio_enabled() -> bool:
    """Check if MinIO credentials are configured."""
    return bool(os.getenv("MINIO_ACCESS_KEY") and os.getenv("MINIO_SECRET_KEY"))


def _resolve_bucket() -> str:
    """Resolve bucket name from environment variables or settings."""
    return os.getenv("MINIO_BUCKET") or os.getenv("S3_BUCKET") or (settings.MINIO_BUCKET if settings else _DEFAULT_BUCKET)


_legacy_minio_client = None
_public_minio_client = None


def _get_legacy_client() -> Minio:
    """Get or create legacy MinIO client instance."""
    global _legacy_minio_client
    if _legacy_minio_client is None:
        endpoint = os.getenv("MINIO_ENDPOINT", settings.MINIO_ENDPOINT if settings else "localhost:9000")
        access_key = os.getenv("MINIO_ACCESS_KEY", settings.MINIO_ACCESS_KEY if settings else "")
        secret_key = os.getenv("MINIO_SECRET_KEY", settings.MINIO_SECRET_KEY if settings else "")
        secure = os.getenv("MINIO_SECURE", "false").lower() in {"1", "true", "yes"}

        _legacy_minio_client = Minio(
            endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure
        )
    return _legacy_minio_client


def _get_public_client() -> Minio:
    """Get or create MinIO client for presigned URL generation using public endpoint.

    This client is configured with the public endpoint so presigned URLs
    are signed with the correct host for external access. We pre-seed the
    region cache to avoid network calls (which would fail from inside containers).
    """
    global _public_minio_client
    if _public_minio_client is None:
        endpoint = os.getenv("MINIO_PUBLIC_ENDPOINT", settings.MINIO_PUBLIC_ENDPOINT if settings else "localhost:9000")
        access_key = os.getenv("MINIO_ACCESS_KEY", settings.MINIO_ACCESS_KEY if settings else "")
        secret_key = os.getenv("MINIO_SECRET_KEY", settings.MINIO_SECRET_KEY if settings else "")
        secure = os.getenv("MINIO_SECURE", "false").lower() in {"1", "true", "yes"}

        _public_minio_client = Minio(
            endpoint,
            access_key=access_key,
            secret_key=secret_key,
            secure=secure
        )
        # Pre-seed region cache to avoid network calls from inside container.
        # MinIO uses us-east-1 as default region.
        bucket = _resolve_bucket()
        _public_minio_client._region_map[bucket] = "us-east-1"
    return _public_minio_client


client = _get_legacy_client()

def ensure_bucket():
    """Ensure the bucket exists, create if it doesn't."""
    client = _get_legacy_client()
    bucket = _resolve_bucket()
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket, location="us-east-1")
    return bucket


def upload_artifact_content(
    content_uri: str,
    metadata: dict,
    region: str,
) -> str:
    """Upload temp content to permanent artifact storage."""
    client = _get_legacy_client()
    bucket = ensure_bucket()

    parsed = urlparse(content_uri)

    # Support plain filesystem paths and file:// URIs
    if parsed.scheme in ("", "file"):
        file_path = unquote(parsed.path if parsed.scheme == "file" else content_uri)
    else:
        logger.error(
            "Unsupported content_uri scheme for upload_artifact_content",
            content_uri=content_uri,
            scheme=parsed.scheme,
        )
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported content_uri scheme: {parsed.scheme!r}",
        )

    if not os.path.isfile(file_path):
        logger.error(
            "Content file not found for upload_artifact_content",
            content_uri=content_uri,
            resolved_path=file_path,
        )
        raise HTTPException(
            status_code=400,
            detail=f"Content file not found: {file_path}",
        )

    filename = os.path.basename(file_path)
    object_name = f"artifacts/{metadata['tenant_id']}/{filename}_{int(time.time())}"

    file_size = os.path.getsize(file_path)
    logger.debug(
        "Uploading artifact content to MinIO",
        bucket=bucket,
        object_name=object_name,
        file_path=file_path,
        file_size=file_size,
    )

    start_time = time.time()
    with open(file_path, "rb") as data:
        client.put_object(
            bucket_name=bucket,
            object_name=object_name,
            data=data,
            length=file_size,
            metadata=metadata,
            content_type="application/octet-stream",
        )
    duration = time.time() - start_time

    try:
        obj_stat = client.stat_object(bucket, object_name)
        etag = obj_stat.etag
    except S3Error as exc:
        logger.warning(
            "Uploaded artifact but failed to stat object",
            bucket=bucket,
            object_name=object_name,
            error=str(exc),
        )
        etag = None

    logger.debug(
        "MinIO upload completed",
        object_name=object_name,
        bucket=bucket,
        duration=duration,
        etag=etag,
    )
    return object_name


def copy_file_into_artifact(
    content_uri: str,
    tenant_id: str,
    artifact_type: str,
    object_name_override: str | None = None,
) -> dict[str, Any]:
    """
    Copy object from temp-storage bucket to permanent bucket after validation.
    """
    client = _get_legacy_client()
    logger.debug("copy_file_into_artifact", content_uri=content_uri)

    clean_uri = content_uri.split("?")[0]
    parsed_url = urlparse(clean_uri)

    if parsed_url.path.startswith("/browser/"):
        raise HTTPException(
            status_code=400,
            detail="MinIO browser URLs are not allowed. Use bucket/object path."
        )

    # Normalize path
    path = parsed_url.path.lstrip("/")
    path_parts = path.split("/")

    if len(path_parts) < 2:
        raise HTTPException(
            status_code=400,
            detail="Invalid content_uri. Expected format: bucket/object"
        )

    source_bucket = path_parts[0]
    source_object = unquote("/".join(path_parts[1:]))

    # Validation
    try:
        client.stat_object(source_bucket, source_object)
        logger.debug("source object validated", object=source_object, bucket=source_bucket)
    except S3Error as e:
        logger.warning("S3Error validating source object", code=e.code, error=str(e))
        if e.code == "InvalidBucketName":
            raise HTTPException(
                status_code=404,
                detail=f"{e.code}: {e.message}"
            )
        elif e.code == "NoSuchKey":
            raise HTTPException(
                status_code=404,
                detail=f"{e.code}: {e.message}"
            )
        else:
            raise HTTPException(
                status_code=500,
                detail=f"Error checking source file: {str(e)}"
            )

    content_hash = compute_sha256(source_bucket, source_object)
    logger.debug("content hash computed", sha256=content_hash)

    dest_bucket = ensure_bucket()

    filename = unquote(path_parts[-1])
    dest_object_name = object_name_override or f"{tenant_id}/{artifact_type}/{filename}"

    logger.debug("copying object", dest_bucket=dest_bucket, dest_object=dest_object_name)

    try:
        client.copy_object(
            bucket_name=dest_bucket,
            object_name=dest_object_name,
            source=CopySource(source_bucket, source_object),
        )
    except S3Error as e:
        raise HTTPException(status_code=500, detail=f"Copy failed: {str(e)}")

    return {
        "bucket": dest_bucket,
        "object_name": dest_object_name,
        "sha256": content_hash
    }


def delete_temp_artifact(content_uri: str):
    """
    Delete object referenced by content_uri from MinIO temp storage.

    Supported formats:
    - temp-storage/file.md
    - /temp-storage/file.md

    NOT supported:
    - http://localhost:9001/browser/...
    """
    client = _get_legacy_client()
    logger.debug("delete_temp_artifact", content_uri=content_uri)

    # Remove query params
    clean_uri = content_uri.split("?")[0]

    parsed_url = urlparse(clean_uri)

    # Explicitly block MinIO Console URLs
    if parsed_url.path.startswith("/browser/"):
        logger.debug("skipping delete — browser URL detected", content_uri=content_uri)
        return

    # Normalize path
    path = parsed_url.path.lstrip("/")
    path_parts = path.split("/")

    if len(path_parts) < 2:
        logger.warning("invalid content_uri, skipping delete", content_uri=content_uri)
        return

    source_bucket = path_parts[0]
    source_object = unquote("/".join(path_parts[1:]))

    logger.debug("deleting temp object", bucket=source_bucket, object=source_object)

    try:
        client.stat_object(source_bucket, source_object)

        client.remove_object(
            bucket_name=source_bucket,
            object_name=source_object
        )

        logger.info("temp file deleted", bucket=source_bucket, object=source_object)

    except S3Error as e:
        if e.code == "NoSuchKey":
            logger.debug("temp file already deleted", bucket=source_bucket, object=source_object)
        else:
            logger.warning(
                "artifact created but temp cleanup failed",
                error=str(e),
                bucket=source_bucket,
                object=source_object,
            )


def compute_sha256(bucket: str, object_name: str) -> str:
    """
    Compute SHA-256 hash of a MinIO object by streaming it.
    """
    client = _get_legacy_client()
    sha256 = hashlib.sha256()

    try:
        response = client.get_object(bucket, object_name)
        try:
            for chunk in response.stream(32 * 1024):  # 32 KB chunks
                sha256.update(chunk)
        finally:
            response.close()
            response.release_conn()
    except S3Error as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to compute SHA-256: {str(e)}"
        )

    return sha256.hexdigest()


def get_object_bytes(bucket: str, object_name: str) -> bytes | None:
    """Fetch object bytes from MinIO. Returns None when object is missing."""
    client = _get_legacy_client()
    try:
        response = client.get_object(bucket, object_name)
    except S3Error as exc:
        if exc.code in {"NoSuchKey", "NoSuchBucket"}:
            logger.warning(
                "minio_get_object_not_found",
                bucket=bucket,
                key=object_name,
                error=str(exc),
            )
            return None
        logger.warning("minio_get_object_failed", bucket=bucket, key=object_name, error=str(exc))
        return None
    except Exception as exc:
        logger.warning("minio_get_object_failed", bucket=bucket, key=object_name, error=str(exc))
        return None

    try:
        return response.read()
    except Exception as exc:
        logger.warning("minio_read_object_failed", bucket=bucket, key=object_name, error=str(exc))
        return None
    finally:
        try:
            response.close()
            response.release_conn()
        except Exception:
            pass


def upload_bytes(
    content: bytes,
    filename: str,
    prefix: str = "pptx",
    bucket: str | None = None,
    content_type: str = "application/vnd.openxmlformats-officedocument.presentationml.presentation",
) -> dict[str, Any]:
    """Upload bytes to MinIO storage."""
    client = _get_legacy_client()
    if client is None:
        return {"stored": False, "error": "MinIO credentials not configured"}

    target_bucket = bucket or _resolve_bucket()
    object_name = f"{prefix}/{filename}" if prefix else filename

    try:
        if not client.bucket_exists(target_bucket):
            client.make_bucket(target_bucket)

        client.put_object(
            target_bucket,
            object_name,
            data=io.BytesIO(content),
            length=len(content),
            content_type=content_type,
        )
    except S3Error as exc:
        logger.warning("minio_upload_failed", error=str(exc))
        return {"stored": False, "error": str(exc)}
    except Exception as exc:
        logger.warning("minio_upload_failed", error=str(exc))
        return {"stored": False, "error": str(exc)}

    return {
        "stored": True,
        "bucket": target_bucket,
        "key": object_name,
        "endpoint": os.getenv("MINIO_ENDPOINT", "minio:9000"),
    }

def build_download_url(
    bucket: str,
    key: str,
    expires_seconds: int | None = None,
) -> str | None:
    """Return a presigned download URL for a MinIO object.

    Uses the public endpoint client so signatures are valid for external access.
    """
    client = _get_public_client()
    # Pre-seed region cache for this bucket to avoid network calls
    if bucket not in client._region_map:
        client._region_map[bucket] = "us-east-1"
    ttl = expires_seconds
    if ttl is None:
        ttl_env = os.getenv("MINIO_PRESIGN_EXPIRES")
        if ttl_env:
            try:
                ttl = int(ttl_env)
            except ValueError:
                ttl = None
    if not ttl or ttl <= 0:
        ttl = 3600
    try:
        url = client.presigned_get_object(
            bucket,
            key,
            expires=timedelta(seconds=ttl),
        )
        return url
    except Exception as exc:
        logger.warning("minio_presign_failed", error=str(exc), bucket=bucket, key=key)
        return None
 