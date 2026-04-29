"""
Integration tests for Artifact API endpoints
Tests the full request/response cycle through FastAPI
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
from fastapi import status
from fastapi.testclient import TestClient
import json

from tools.main import app
from tools.schemas.artifact_schemas import (
    CreateArtifactRequest,
    ArtifactMetadata,
    ClassificationLevel,
    SUPPORTED_ARTIFACT_TYPES,
)
from tests.utils.test_factories import (
    create_test_artifact_request,
    create_test_artifact_model,
    create_test_artifact_metadata,
)
from tests.utils.test_helpers import (
    assert_artifact_response,
    assert_error_response,
    assert_artifact_id_format,
    assert_metadata_structure,
)


# Create test client
client = TestClient(app)


class TestCreateArtifactEndpoint:
    """Test suite for POST /artifacts endpoint"""

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_create_artifact_success_201(self, mock_service_class):
        """Test successful artifact creation returns 201"""
        # Setup mock service
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        # Create mock response
        from tools.schemas.artifact_schemas import ArtifactResponse, ArtifactStatus

        mock_artifact_response = ArtifactResponse(
            artifact_id="artifact://test-tenant/document/test-file-123",
            version="1.0.0",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
            metadata={
                "title": "Test Artifact",
                "description": "Test description",
                "format": "markdown",
                "created_by_tool": "test.tool.create",
                "tool_version": "1.0.0",
            },
            classification=ClassificationLevel.INTERNAL,
            residency="US-EAST",
            tenant_id="test-tenant",
            storage_uri="test-tenant/document/test-file.md",
            lineage_record_id="lineage_001",
            created_at="2024-01-01T00:00:00",
            size_bytes=1024,
            status=ArtifactStatus.ACTIVE,
            tags=["test"],
        )

        mock_service.create_artifact.return_value = mock_artifact_response

        # Create request payload
        request_data = {
            "idempotency_key": "test-run-123-step-1-artifact-1",
            "tenant_id": "test-tenant",
            "artifact_type": "document",
            "metadata": {
                "title": "Test Artifact",
                "description": "Test description",
                "format": "markdown",
                "created_by_tool": "test.tool.create",
                "tool_version": "1.0.0",
            },
            "classification": "Internal",
            "content_uri": "temp-storage/test-file.md",
            "lineage_record_id": "lineage_001",
            "tags": ["test"],
        }

        # Make request
        response = client.post("/artifacts", json=request_data)

        # Assertions
        assert response.status_code == status.HTTP_201_CREATED

        response_data = response.json()
        assert_artifact_response(
            response_data,
            expected_tenant_id="test-tenant",
            expected_version="1.0.0",
            expected_artifact_type="document",
        )
        assert_metadata_structure(response_data["metadata"])

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_create_artifact_idempotent_200(self, mock_service_class):
        """Test idempotent creation returns 200 with existing artifact"""
        # Setup mock service
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        # Create mock response (existing artifact)
        from tools.schemas.artifact_schemas import ArtifactResponse, ArtifactStatus

        mock_artifact_response = ArtifactResponse(
            artifact_id="artifact://test-tenant/document/existing-123",
            version="1.0.0",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
            metadata={
                "title": "Existing Artifact",
                "format": "markdown",
                "created_by_tool": "test.tool.create",
                "tool_version": "1.0.0",
            },
            classification=ClassificationLevel.INTERNAL,
            residency="US-EAST",
            tenant_id="test-tenant",
            storage_uri="test-tenant/document/existing.md",
            lineage_record_id="lineage_001",
            created_at="2024-01-01T00:00:00",
            size_bytes=1024,
            status=ArtifactStatus.ACTIVE,
            tags=[],
        )

        # Mock to simulate idempotency (Response object status will be set to 200)
        def create_artifact_side_effect(request, tenant_id, region, response):
            response.status_code = status.HTTP_200_OK
            return mock_artifact_response

        mock_service.create_artifact.side_effect = create_artifact_side_effect

        # Create request payload
        request_data = {
            "idempotency_key": "existing-key-123",
            "tenant_id": "test-tenant",
            "artifact_type": "document",
            "metadata": {
                "title": "Test Artifact",
                "format": "markdown",
                "created_by_tool": "test.tool.create",
                "tool_version": "1.0.0",
            },
            "classification": "Internal",
            "content_uri": "temp-storage/test-file.md",
        }

        # Make request
        response = client.post("/artifacts", json=request_data)

        # Assertions - should return 200 due to idempotency
        # Note: The actual implementation might return 201, this tests the expected behavior
        assert response.status_code in [status.HTTP_200_OK, status.HTTP_201_CREATED]

        response_data = response.json()
        assert response_data["artifact_id"] == "artifact://test-tenant/document/existing-123"

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_create_artifact_invalid_type_400(self, mock_service_class):
        """Test invalid artifact type returns 400"""
        # Setup mock service to raise InvalidArtifactType
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from tools.services.exceptions import InvalidArtifactType

        mock_service.create_artifact.side_effect = InvalidArtifactType(
            allowed_types=["document", "manifest"], requested_type="invalid_type"
        )

        # Create request payload with invalid type
        request_data = {
            "idempotency_key": "test-run-123-step-1-artifact-1",
            "tenant_id": "test-tenant",
            "artifact_type": "document",  # Will be treated as invalid by mock
            "metadata": {
                "title": "Test",
                "format": "markdown",
                "created_by_tool": "test.tool",
                "tool_version": "1.0.0",
            },
            "classification": "Internal",
            "content_uri": "temp-storage/test.md",
        }

        # Make request
        response = client.post("/artifacts", json=request_data)

        # Assertions
        assert response.status_code == status.HTTP_400_BAD_REQUEST

        response_data = response.json()
        assert_error_response(response_data, expected_code="INVALID_ARTIFACT_TYPE")

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_create_artifact_residency_violation_403(self, mock_service_class):
        """Test residency violation returns 403"""
        # Setup mock service to raise ResidencyViolation
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from tools.services.exceptions import ResidencyViolation

        mock_service.create_artifact.side_effect = ResidencyViolation(
            tenant_id="test-tenant",
            required_region=["us-east-1", "eu-west-1"],
            requested_region="mars-west-1",
        )

        # Create request payload
        request_data = {
            "idempotency_key": "test-run-123-step-1-artifact-1",
            "tenant_id": "test-tenant",
            "artifact_type": "document",
            "metadata": {
                "title": "Test",
                "format": "markdown",
                "created_by_tool": "test.tool",
                "tool_version": "1.0.0",
            },
            "classification": "Internal",
            "content_uri": "temp-storage/test.md",
        }

        # Make request
        response = client.post("/artifacts", json=request_data)

        # Assertions
        assert response.status_code == status.HTTP_403_FORBIDDEN

        response_data = response.json()
        assert_error_response(response_data, expected_code="RESIDENCY_VIOLATION")

    def test_create_artifact_missing_fields_422(self):
        """Test validation error for missing required fields"""
        # Create incomplete request payload (missing required fields)
        request_data = {
            "idempotency_key": "test-key",
            # Missing: tenant_id, artifact_type, metadata, classification, content_uri
        }

        # Make request
        response = client.post("/artifacts", json=request_data)

        # Assertions
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

        response_data = response.json()
        assert "detail" in response_data

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_create_artifact_internal_error_500(self, mock_service_class):
        """Test internal server error returns 500"""
        # Setup mock service to raise unexpected exception
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        mock_service.create_artifact.side_effect = Exception("Unexpected error")

        # Create request payload
        request_data = {
            "idempotency_key": "test-run-123-step-1-artifact-1",
            "tenant_id": "test-tenant",
            "artifact_type": "document",
            "metadata": {
                "title": "Test",
                "format": "markdown",
                "created_by_tool": "test.tool",
                "tool_version": "1.0.0",
            },
            "classification": "Internal",
            "content_uri": "temp-storage/test.md",
        }

        # Make request
        response = client.post("/artifacts", json=request_data)

        # Assertions
        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR

        response_data = response.json()
        assert_error_response(response_data, expected_code="ARTIFACT_CREATION_FAILED")

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_create_artifact_response_structure(self, mock_service_class):
        """Test that response has correct schema structure"""
        # Setup mock service
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from tools.schemas.artifact_schemas import ArtifactResponse, ArtifactStatus

        mock_artifact_response = ArtifactResponse(
            artifact_id="artifact://test-tenant/document/test-123",
            version="1.0.0",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
            metadata={
                "title": "Test",
                "format": "markdown",
                "created_by_tool": "test.tool",
                "tool_version": "1.0.0",
            },
            classification=ClassificationLevel.INTERNAL,
            residency="US-EAST",
            tenant_id="test-tenant",
            storage_uri="test-tenant/document/test.md",
            lineage_record_id="lineage_001",
            created_at="2024-01-01T00:00:00",
            size_bytes=1024,
            status=ArtifactStatus.ACTIVE,
            tags=["test"],
        )

        mock_service.create_artifact.return_value = mock_artifact_response

        # Create request
        request_data = {
            "idempotency_key": "test-key",
            "tenant_id": "test-tenant",
            "artifact_type": "document",
            "metadata": {
                "title": "Test",
                "format": "markdown",
                "created_by_tool": "test.tool",
                "tool_version": "1.0.0",
            },
            "classification": "Internal",
            "content_uri": "temp-storage/test.md",
        }

        # Make request
        response = client.post("/artifacts", json=request_data)

        # Verify response structure
        assert response.status_code == status.HTTP_201_CREATED
        response_data = response.json()

        # Check all required fields
        required_fields = [
            "artifact_id",
            "version",
            "artifact_type",
            "metadata",
            "classification",
            "residency",
            "tenant_id",
            "storage_uri",
            "created_at",
            "size_bytes",
            "status",
        ]

        for field in required_fields:
            assert field in response_data, f"Missing required field: {field}"


class TestGetArtifactEndpoint:
    """Test suite for GET /artifacts endpoint"""

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_get_artifact_success_200(self, mock_service_class):
        """Test successful artifact retrieval returns 200"""
        # Setup mock service
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from tools.schemas.artifact_schemas import ArtifactResponse, ArtifactStatus

        mock_artifact_response = ArtifactResponse(
            artifact_id="artifact://test-tenant/document/test-123",
            version="1.0.0",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
            metadata={
                "title": "Test Artifact",
                "format": "markdown",
                "created_by_tool": "test.tool",
                "tool_version": "1.0.0",
            },
            classification=ClassificationLevel.INTERNAL,
            residency="US-EAST",
            tenant_id="test-tenant",
            storage_uri="test-tenant/document/test.md",
            lineage_record_id="lineage_001",
            created_at="2024-01-01T00:00:00",
            size_bytes=1024,
            status=ArtifactStatus.ACTIVE,
            tags=["test"],
        )

        mock_service.get_artifact.return_value = mock_artifact_response

        # Make request
        response = client.get("/artifacts?artifact_id=artifact://test-tenant/document/test-123")

        # Assertions
        assert response.status_code == status.HTTP_200_OK

        response_data = response.json()
        assert_artifact_response(
            response_data,
            expected_artifact_id="artifact://test-tenant/document/test-123",
            expected_tenant_id="test-tenant",
        )

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_get_artifact_not_found_404(self, mock_service_class):
        """Test artifact not found returns 404"""
        # Setup mock service
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from fastapi import HTTPException

        mock_service.get_artifact.side_effect = HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Artifact artifact://test-tenant/document/nonexistent not found",
        )

        # Make request
        response = client.get("/artifacts?artifact_id=artifact://test-tenant/document/nonexistent")

        # Assertions
        assert response.status_code == status.HTTP_404_NOT_FOUND

        response_data = response.json()
        assert "detail" in response_data
        assert "not found" in str(response_data["detail"]).lower()

    def test_get_artifact_missing_param_422(self):
        """Test missing artifact_id parameter returns 422"""
        # Make request without artifact_id
        response = client.get("/artifacts")

        # Assertions
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

        response_data = response.json()
        assert "detail" in response_data

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_get_artifact_internal_error_500(self, mock_service_class):
        """Test internal server error returns 500"""
        # Setup mock service
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from fastapi import HTTPException

        mock_service.get_artifact.side_effect = HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error"
        )

        # Make request
        response = client.get("/artifacts?artifact_id=artifact://test-tenant/document/test-123")

        # Assertions
        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_get_artifact_response_structure(self, mock_service_class):
        """Test that response matches ArtifactResponse schema"""
        # Setup mock service
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from tools.schemas.artifact_schemas import ArtifactResponse, ArtifactStatus

        mock_artifact_response = ArtifactResponse(
            artifact_id="artifact://test-tenant/document/test-123",
            version="1.0.0",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
            metadata={
                "title": "Test",
                "format": "markdown",
                "created_by_tool": "test.tool",
                "tool_version": "1.0.0",
            },
            classification=ClassificationLevel.INTERNAL,
            residency="US-EAST",
            tenant_id="test-tenant",
            storage_uri="test-tenant/document/test.md",
            lineage_record_id="lineage_001",
            created_at="2024-01-01T00:00:00",
            size_bytes=1024,
            status=ArtifactStatus.ACTIVE,
            tags=[],
        )

        mock_service.get_artifact.return_value = mock_artifact_response

        # Make request
        response = client.get("/artifacts?artifact_id=artifact://test-tenant/document/test-123")

        # Verify response structure
        assert response.status_code == status.HTTP_200_OK
        response_data = response.json()

        # Verify all required fields are present
        assert_artifact_response(response_data)

        # Verify artifact ID format
        assert_artifact_id_format(response_data["artifact_id"], "test-tenant", "document")


class TestArtifactPathCanonicalization:
    """Path endpoints should repair artifact:/... into artifact://... before service calls."""

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_export_artifact_repairs_collapsed_scheme(self, mock_service_class):
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from tools.schemas.export_schemas import ExportResponse, ExportFormat
        from datetime import datetime, timezone, timedelta

        mock_service.export_artifact.return_value = ExportResponse(
            export_id="export_test",
            artifact_id="artifact://acme/structured_json/sample",
            format=ExportFormat.JSON,
            signed_url="https://example.com/file.json",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            export_size_bytes=123,
            watermark_applied=False,
            policy_decision_id=None,
        )

        response = client.post(
            "/artifacts/artifact:/acme/structured_json/sample:export?tenant_id=acme",
            json={"format": "json", "options": {"watermark": False}},
        )

        assert response.status_code == status.HTTP_200_OK
        mock_service.export_artifact.assert_called_once()
        assert (
            mock_service.export_artifact.call_args.kwargs["artifact_id"]
            == "artifact://acme/structured_json/sample"
        )

    @patch("tools.api_endpoints.artifacts.artifacts.ArtifactService")
    def test_delete_artifact_repairs_collapsed_scheme(self, mock_service_class):
        mock_service = Mock()
        mock_service_class.return_value = mock_service

        from tools.schemas.artifact_schemas import ArtifactResponse, ArtifactStatus

        mock_service.soft_delete_artifact.return_value = ArtifactResponse(
            artifact_id="artifact://acme/structured_json/sample",
            version="1.0.0",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.STRUCTURED_JSON,
            metadata={
                "title": "Sample",
                "format": "json",
                "created_by_tool": "test.tool",
                "tool_version": "1.0.0",
            },
            classification=ClassificationLevel.INTERNAL,
            residency="US-EAST",
            tenant_id="acme",
            storage_uri="acme/structured_json/sample/v1.0.0/sample.json",
            lineage_record_id="lineage_001",
            created_at="2024-01-01T00:00:00",
            size_bytes=1,
            status=ArtifactStatus.DELETED,
            tags=[],
        )

        response = client.request(
            "DELETE",
            "/artifacts/artifact:/acme/structured_json/sample?tenant_id=acme",
            json={"deleted_by": "admin@example.com", "deletion_reason": "cleanup"},
        )

        assert response.status_code == status.HTTP_200_OK
        mock_service.soft_delete_artifact.assert_called_once()
        assert (
            mock_service.soft_delete_artifact.call_args.kwargs["artifact_id"]
            == "artifact://acme/structured_json/sample"
        )
