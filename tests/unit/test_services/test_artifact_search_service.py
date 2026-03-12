import pytest
from fastapi import HTTPException, status
from pydantic import ValidationError

from reinvention_ai_tools.backend.schemas.artifact_schemas import (
    SearchFilters,
    SearchRequest,
    SearchSortBy,
)
from reinvention_ai_tools.backend.services.artifact_service import ArtifactService


class _MockResult:
    def __init__(self, scalar_value=None, rows=None):
        self._scalar_value = scalar_value
        self._rows = rows or []

    def scalar_one(self):
        return self._scalar_value

    def all(self):
        return self._rows


class _MockSession:
    def __init__(self, execute_results):
        self._execute_results = list(execute_results)
        self.execute_calls = 0

    async def execute(self, _stmt):
        result = self._execute_results[self.execute_calls]
        self.execute_calls += 1
        return result


class _MockAsyncSessionLocal:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_search_artifacts_success(monkeypatch):
    rows = [
        type(
            "Row",
            (),
            {
                "artifact_id": "artifact://acme/structured_json/a1",
                "version": "1.0.0",
                "artifact_type": "structured_json",
                "title": "Execution result: tools.rfp.generateSummary",
                "classification": "Internal",
                "created_at": "2026-02-26T12:39:59.474192Z",
                "size_bytes": 952782,
                "relevance_score": 0.4,
            },
        )(),
        type(
            "Row",
            (),
            {
                "artifact_id": "artifact://acme/structured_json/a2",
                "version": "1.0.0",
                "artifact_type": "structured_json",
                "title": "Execution result: tools.rfp.generateSummary",
                "classification": "Internal",
                "created_at": "2026-02-25T17:22:43.092598Z",
                "size_bytes": 982851,
                "relevance_score": 0.3,
            },
        )(),
    ]
    session = _MockSession(
        [
            _MockResult(scalar_value=3),  # total_count
            _MockResult(rows=rows),  # paginated rows
        ]
    )
    monkeypatch.setattr(
        "reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal",
        lambda: _MockAsyncSessionLocal(session),
    )

    service = ArtifactService()
    request = SearchRequest(
        query="generateSummary",
        filters=SearchFilters(tenant_id="acme", artifact_type="structured_json"),
        sort_by=SearchSortBy.RELEVANCE,
        limit=2,
        offset=0,
    )
    response = await service.search_artifacts(request=request, tenant_id="acme")

    assert len(response.results) == 2
    assert response.pagination.total_count == 3
    assert response.pagination.limit == 2
    assert response.pagination.offset == 0
    assert response.pagination.has_more is True
    assert response.query_metadata.total_hits == 3
    assert response.query_metadata.query == "generateSummary"
    assert session.execute_calls == 2


@pytest.mark.asyncio
async def test_search_artifacts_tenant_mismatch_rejected():
    service = ArtifactService()
    request = SearchRequest(
        query="summary",
        filters=SearchFilters(tenant_id="globex"),
        sort_by=SearchSortBy.CREATED_AT_DESC,
        limit=10,
        offset=0,
    )

    with pytest.raises(HTTPException) as exc:
        await service.search_artifacts(request=request, tenant_id="acme")

    assert exc.value.status_code == status.HTTP_400_BAD_REQUEST
    assert "tenant_id" in str(exc.value.detail)


def test_search_request_requires_filters_and_tenant_id():
    with pytest.raises(ValidationError):
        SearchRequest(
            query="summary",
            sort_by=SearchSortBy.RELEVANCE,
            limit=10,
            offset=0,
        )

    with pytest.raises(ValidationError):
        SearchRequest(
            query="summary",
            filters={},
            sort_by=SearchSortBy.RELEVANCE,
            limit=10,
            offset=0,
        )
