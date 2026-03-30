from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from reinvention_ai_tools.backend.schemas.artifact_schemas import (
    ArtifactMetadata,
    ClassificationLevel,
    CreateArtifactRequest,
    SUPPORTED_ARTIFACT_TYPES,
)
from reinvention_ai_tools.backend.services.artifact_service import ArtifactService


class _MockScalarResult:
    def __init__(self, value):
        self._value = value

    def scalars(self):
        return self

    def first(self):
        return self._value


class _MockSession:
    def __init__(self, execute_results):
        self._execute_results = list(execute_results)
        self.rollback_called = False
        self.commit_called = False

    async def execute(self, _stmt):
        return self._execute_results.pop(0)

    async def rollback(self):
        self.rollback_called = True

    async def commit(self):
        self.commit_called = True

    def add(self, _obj):
        return None

    async def flush(self):
        return None


class _MockAsyncSessionLocal:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _MockRedis:
    def __init__(self):
        self.deleted_keys = []

    def get(self, _key):
        return None

    def delete(self, key):
        self.deleted_keys.append(key)

    def set(self, _key, _value, ex=None):
        return None


def _build_request(base_artifact_id=None):
    return CreateArtifactRequest(
        idempotency_key="run-100-step-1-artifact-1",
        tenant_id="acme",
        artifact_type=SUPPORTED_ARTIFACT_TYPES.STRUCTURED_JSON,
        metadata=ArtifactMetadata(
            title="artifact",
            format="json",
            created_by_tool="tools.search",
            tool_version="1.0.0",
        ),
        classification=ClassificationLevel.INTERNAL,
        content_uri="s3://temp-bucket/run-100/output.json",
        base_artifact_id=base_artifact_id,
    )


@pytest.mark.asyncio
async def test_base_artifact_id_validation_happens_before_copy(monkeypatch):
    tenant_row = SimpleNamespace(tenant_id="acme")
    session = _MockSession([_MockScalarResult(tenant_row)])
    redis = _MockRedis()
    copy_called = {"value": False}

    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal",
        lambda: _MockAsyncSessionLocal(session),
    )
    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.RedisClient",
        lambda: redis,
    )

    def _copy_not_expected(*args, **kwargs):
        copy_called["value"] = True
        return {}

    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.copy_file_into_artifact",
        _copy_not_expected,
    )

    service = ArtifactService()
    request = _build_request(base_artifact_id="artifact://globex/structured_json/some-slug")

    with pytest.raises(HTTPException) as exc:
        await service.create_artifact(request=request, tenant_id="acme", region="us-east-1")

    assert exc.value.status_code == 400
    assert "base_artifact_id tenant_id mismatch" in str(exc.value.detail)
    assert copy_called["value"] is False


@pytest.mark.asyncio
async def test_cleans_up_copied_object_on_post_copy_failure(monkeypatch):
    tenant_row = SimpleNamespace(tenant_id="acme")
    session = _MockSession([_MockScalarResult(tenant_row)])
    redis = _MockRedis()
    remove_calls = []

    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal",
        lambda: _MockAsyncSessionLocal(session),
    )
    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.RedisClient",
        lambda: redis,
    )
    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.copy_file_into_artifact",
        lambda *args, **kwargs: {
            "bucket": "artifacts-us-east",
            "object_name": kwargs.get("object_name_override"),
            "sha256": "abc123",
        },
    )

    def _stat_object_raises(_bucket, _object):
        raise RuntimeError("stat failed after copy")

    def _remove_object(bucket, object_name):
        remove_calls.append((bucket, object_name))

    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.minio_client",
        SimpleNamespace(stat_object=_stat_object_raises, remove_object=_remove_object),
    )

    service = ArtifactService()
    request = _build_request()

    with pytest.raises(RuntimeError):
        await service.create_artifact(request=request, tenant_id="acme", region="us-east-1")

    assert remove_calls, "Expected copied object cleanup on failure after copy"
