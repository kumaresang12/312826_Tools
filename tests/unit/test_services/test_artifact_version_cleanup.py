from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from reinvention_ai_tools.backend.schemas.artifact_schemas import CreateVersionRequest
from reinvention_ai_tools.backend.services.artifact_service import ArtifactService


class _MockScalarResult:
    def __init__(self, value):
        self._value = value

    def scalars(self):
        return self

    def first(self):
        return self._value


class _MockSession:
    def __init__(self, execute_results, commit_error=None):
        self._execute_results = list(execute_results)
        self._commit_error = commit_error
        self.rollback_called = False

    async def execute(self, _stmt):
        return self._execute_results.pop(0)

    async def commit(self):
        if self._commit_error:
            raise self._commit_error

    async def rollback(self):
        self.rollback_called = True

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


def _base_rows():
    artifact_row = SimpleNamespace(
        artifact_id="artifact://acme/structured_json/report",
        tenant_id="acme",
        artifact_type="structured_json",
        created_by_tool="tools.search",
        tool_version="1.0.0",
        lineage_record_id="lineage_existing",
        content_hash="oldhash",
        size_bytes=100,
        parent_version="1.0.0",
        version="1.0.0",
        storage_uri="acme/structured_json/report/v1.0.0/report.json",
    )
    parent_row = SimpleNamespace(version="1.0.0")
    return artifact_row, parent_row


@pytest.mark.asyncio
async def test_invalid_lineage_id_rejected_before_copy(monkeypatch):
    artifact_row, parent_row = _base_rows()
    session = _MockSession(
        [
            _MockScalarResult(artifact_row),  # artifact row
            _MockScalarResult(parent_row),  # parent row
            _MockScalarResult(None),  # existing new version row
        ]
    )
    copy_called = {"value": False}

    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal",
        lambda: _MockAsyncSessionLocal(session),
    )

    def _copy_not_expected(*args, **kwargs):
        copy_called["value"] = True
        return {}

    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.copy_file_into_artifact",
        _copy_not_expected,
    )

    request = CreateVersionRequest(
        new_version="1.1.0",
        parent_version="1.0.0",
        content_uri="s3://temp-bucket/run/output.json",
        lineage_record_id="invalid-format",
    )

    service = ArtifactService()
    with pytest.raises(HTTPException) as exc:
        await service.create_artifact_version(
            artifact_id="artifact://acme/structured_json/report",
            request=request,
            tenant_id="acme",
            region="us-east-1",
        )

    assert exc.value.status_code == 400
    assert "lineage_record_id" in str(exc.value.detail)
    assert copy_called["value"] is False


@pytest.mark.asyncio
async def test_cleans_up_copied_version_object_on_commit_failure(monkeypatch):
    artifact_row, parent_row = _base_rows()
    session = _MockSession(
        [
            _MockScalarResult(artifact_row),  # artifact row
            _MockScalarResult(parent_row),  # parent row
            _MockScalarResult(None),  # existing new version row
        ],
        commit_error=RuntimeError("commit failed"),
    )
    remove_calls = []

    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal",
        lambda: _MockAsyncSessionLocal(session),
    )
    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.copy_file_into_artifact",
        lambda *args, **kwargs: {
            "bucket": "artifacts-us-east",
            "object_name": kwargs.get("object_name_override"),
            "sha256": "newhash",
        },
    )

    mock_minio = SimpleNamespace(
        stat_object=lambda _bucket, _object: SimpleNamespace(size=200),
        remove_object=lambda bucket, object_name: remove_calls.append((bucket, object_name)),
    )
    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.minio_client",
        mock_minio,
    )

    request = CreateVersionRequest(
        new_version="1.1.0",
        parent_version="1.0.0",
        content_uri="s3://temp-bucket/run/output.json",
    )

    service = ArtifactService()
    with pytest.raises(RuntimeError):
        await service.create_artifact_version(
            artifact_id="artifact://acme/structured_json/report",
            request=request,
            tenant_id="acme",
            region="us-east-1",
        )

    assert session.rollback_called is True
    assert remove_calls, "Expected cleanup of copied object on post-copy failure"
