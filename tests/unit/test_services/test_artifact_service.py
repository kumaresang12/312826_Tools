"""
Unit tests for ArtifactService
Tests the core business logic of artifact creation and retrieval
"""

import pytest
from unittest.mock import Mock, patch, MagicMock, AsyncMock
from datetime import datetime, timedelta
import json
from fastapi import HTTPException, Response, status

from src.reinvention_ai_tools.backend.services.artifact_service import ArtifactService
from src.reinvention_ai_tools.backend.data_models.artifact import Artifact as ArtifactModel, ArtifactVersion as VersionModel
from src.reinvention_ai_tools.backend.data_models.lineage import LineageRecord
from src.reinvention_ai_tools.backend.schemas.artifact_schemas import (
    CreateArtifactRequest,
    ArtifactMetadata,
    ClassificationLevel,
    SUPPORTED_ARTIFACT_TYPES,
    ArtifactStatus
)
from src.reinvention_ai_tools.backend.services.exceptions import InvalidArtifactType, ResidencyViolation
from tests.utils.test_factories import (
    create_test_artifact_request,
    create_test_artifact_model,
    create_test_lineage_record
)
from tests.utils.test_helpers import (
    assert_artifact_id_format,
    assert_semver_format
)


def create_mock_async_session():
    """Helper to create a mock async session with proper execute/scalars support"""
    mock_db = AsyncMock()
    mock_result = AsyncMock()
    mock_result.scalars.return_value.first.return_value = None
    mock_db.execute.return_value = mock_result
    mock_db.add = Mock()
    mock_db.commit = AsyncMock()
    mock_db.refresh = AsyncMock()
    mock_db.rollback = AsyncMock()
    return mock_db


class TestArtifactServiceCreate:
    """Test suite for ArtifactService.create_artifact method"""
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @patch('tools.services.artifact_service.copy_file_into_artifact')
    @patch('tools.services.artifact_service.minio_client')
    @patch('tools.services.artifact_service.delete_temp_artifact')
    @pytest.mark.asyncio
    async def test_create_artifact_success(
        self,
        mock_delete_temp,
        mock_minio_client,
        mock_copy_file,
        mock_redis_class,
        mock_session_class
    ):
        """Test successful artifact creation with all components"""
        # Setup async context manager for AsyncSessionLocal
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        mock_redis = Mock()
        mock_redis.get.return_value = None  # No cache hit
        mock_redis_class.return_value = mock_redis
        
        # Mock copy_file_into_artifact
        mock_copy_file.return_value = {
            "bucket": "artifacts-us-east",
            "object_name": "test-tenant/document/test-file.md",
            "sha256": "abc123def456"
        }
        
        # Mock MinIO stat
        mock_stat = Mock()
        mock_stat.size = 2048
        mock_stat.etag = "etag-123"
        mock_minio_client.stat_object.return_value = mock_stat
        
        # Create test request
        request = create_test_artifact_request(
            tenant_id="test-tenant",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT
        )
        
        # Execute
        service = ArtifactService()
        response_mock = Response()
        result = await service.create_artifact(request, "test-tenant", "us-east-1", response_mock)
        
        # Assertions
        assert result is not None
        assert result.tenant_id == "test-tenant"
        assert result.version == "1.0.0"
        assert result.artifact_type == SUPPORTED_ARTIFACT_TYPES.DOCUMENT
        assert result.classification == ClassificationLevel.INTERNAL
        assert result.status == ArtifactStatus.ACTIVE
        assert result.size_bytes == 2048
        
        # Verify artifact ID format
        assert_artifact_id_format(result.artifact_id, "test-tenant", "document")
        
        # Verify database operations
        assert mock_db.add.call_count >= 2  # Artifact + Version + Lineage
        assert mock_db.commit.call_count >= 2
        
        # Verify Redis caching
        mock_redis.set.assert_called_once()
        
        # Verify temp cleanup
        mock_delete_temp.assert_called_once()
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @pytest.mark.asyncio
    async def test_create_artifact_idempotency_hit(
        self,
        mock_redis_class,
        mock_session_class
    ):
        """Test that existing artifact is returned on idempotency key match"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        # Create existing artifact
        existing_artifact = create_test_artifact_model(
            artifact_id="artifact://test-tenant/document/existing-123",
            tenant_id="test-tenant"
        )
        
        # Mock Redis to return cached artifact ID
        mock_redis = Mock()
        cached_data = json.dumps({
            "idempotency_key": "test-key",
            "tenant_id": "test-tenant",
            "artifact_id": existing_artifact.artifact_id
        })
        mock_redis.get.return_value = cached_data.encode()
        mock_redis_class.return_value = mock_redis
        
        # Mock DB to return existing artifact
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = existing_artifact
        mock_db.execute.return_value = mock_result
        
        # Create request
        request = create_test_artifact_request(idempotency_key="test-key")
        
        # Execute
        service = ArtifactService()
        response_mock = Response()
        result = await service.create_artifact(request, "test-tenant", "us-east-1", response_mock)
        
        # Assertions
        assert result.artifact_id == existing_artifact.artifact_id
        assert response_mock.status_code == status.HTTP_200_OK
        
        # Verify no new artifact was created
        mock_db.add.assert_not_called()
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @pytest.mark.asyncio
    async def test_create_artifact_invalid_type(
        self,
        mock_redis_class,
        mock_session_class
    ):
        """Test that InvalidArtifactType is raised for unsupported types"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        mock_redis = Mock()
        mock_redis.get.return_value = None
        mock_redis_class.return_value = mock_redis
        
        # Create request with invalid type
        request = create_test_artifact_request()
        request.artifact_type = Mock(value="invalid_type")
        
        # Execute and assert exception
        service = ArtifactService()
        response_mock = Response()
        
        with pytest.raises(InvalidArtifactType) as exc_info:
            await service.create_artifact(request, "test-tenant", "us-east-1", response_mock)
        
        assert "invalid_type" in str(exc_info.value)
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @pytest.mark.asyncio
    async def test_create_artifact_residency_violation(
        self,
        mock_redis_class,
        mock_session_class
    ):
        """Test that ResidencyViolation is raised for unsupported regions"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        mock_redis = Mock()
        mock_redis.get.return_value = None
        mock_redis_class.return_value = mock_redis
        
        # Create request
        request = create_test_artifact_request()
        
        # Execute with unsupported region
        service = ArtifactService()
        response_mock = Response()
        
        with pytest.raises(ResidencyViolation) as exc_info:
            await service.create_artifact(request, "test-tenant", "mars-west-1", response_mock)
        
        assert "mars-west-1" in str(exc_info.value)
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @patch('tools.services.artifact_service.copy_file_into_artifact')
    @pytest.mark.asyncio
    async def test_create_artifact_storage_failure(
        self,
        mock_copy_file,
        mock_redis_class,
        mock_session_class
    ):
        """Test that storage failure raises HTTPException"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        mock_redis = Mock()
        mock_redis.get.return_value = None
        mock_redis_class.return_value = mock_redis
        
        # Mock storage failure
        from minio.error import S3Error
        mock_copy_file.side_effect = S3Error(
            "NoSuchBucket",
            "The bucket does not exist",
            resource="/test-bucket",
            request_id="123",
            host_id="456",
            response="error"
        )
        
        # Create request
        request = create_test_artifact_request()
        
        # Execute and assert exception
        service = ArtifactService()
        response_mock = Response()
        
        with pytest.raises(HTTPException) as exc_info:
            await service.create_artifact(request, "test-tenant", "us-east-1", response_mock)
        
        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert "ARTIFACT_STORAGE_FAILED" in str(exc_info.value.detail)
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @patch('tools.services.artifact_service.copy_file_into_artifact')
    @patch('tools.services.artifact_service.minio_client')
    @pytest.mark.asyncio
    async def test_create_artifact_database_failure(
        self,
        mock_minio_client,
        mock_copy_file,
        mock_redis_class,
        mock_session_class
    ):
        """Test that database failure triggers rollback and cleanup"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        mock_redis = Mock()
        mock_redis.get.return_value = None
        mock_redis_class.return_value = mock_redis
        
        # Mock successful storage
        mock_copy_file.return_value = {
            "bucket": "artifacts-us-east",
            "object_name": "test-tenant/document/test-file.md",
            "sha256": "abc123"
        }
        
        mock_stat = Mock()
        mock_stat.size = 1024
        mock_stat.etag = "etag-123"
        mock_minio_client.stat_object.return_value = mock_stat
        
        # Mock DB to raise exception on commit
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result
        mock_db.commit.side_effect = Exception("Database error")
        
        # Create request
        request = create_test_artifact_request()
        
        # Execute and assert exception
        service = ArtifactService()
        response_mock = Response()
        
        with pytest.raises(Exception) as exc_info:
            await service.create_artifact(request, "test-tenant", "us-east-1", response_mock)
        
        assert "Database error" in str(exc_info.value)
        
        # Verify rollback and cleanup
        mock_db.rollback.assert_called_once()
        mock_redis.delete.assert_called_once()
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @patch('tools.services.artifact_service.copy_file_into_artifact')
    @patch('tools.services.artifact_service.minio_client')
    @patch('tools.services.artifact_service.delete_temp_artifact')
    @pytest.mark.asyncio
    async def test_create_artifact_lineage_creation(
        self,
        mock_delete_temp,
        mock_minio_client,
        mock_copy_file,
        mock_redis_class,
        mock_session_class
    ):
        """Test that lineage record is created when not provided"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        mock_redis = Mock()
        mock_redis.get.return_value = None
        mock_redis_class.return_value = mock_redis
        
        mock_copy_file.return_value = {
            "bucket": "artifacts-us-east",
            "object_name": "test-tenant/document/test-file.md",
            "sha256": "abc123"
        }
        
        mock_stat = Mock()
        mock_stat.size = 1024
        mock_stat.etag = "etag-123"
        mock_minio_client.stat_object.return_value = mock_stat
        
        # Mock DB - no existing lineage
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result
        
        # Create request without lineage_record_id
        request = create_test_artifact_request(lineage_record_id=None)
        
        # Execute
        service = ArtifactService()
        response_mock = Response()
        result = await service.create_artifact(request, "test-tenant", "us-east-1", response_mock)
        
        # Verify lineage was created (3 adds: lineage, artifact, version)
        assert mock_db.add.call_count >= 3

    @patch('tools.services.artifact_service.send_event')
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @patch('tools.services.artifact_service.copy_file_into_artifact')
    @patch('tools.services.artifact_service.minio_client')
    @patch('tools.services.artifact_service.delete_temp_artifact')
    @pytest.mark.asyncio
    async def test_create_artifact_emits_created_event(
        self,
        mock_delete_temp,
        mock_minio_client,
        mock_copy_file,
        mock_redis_class,
        mock_session_class,
        mock_send_event,
    ):
        """On success, send_event is called once with event_type tools.artifact.created
        and context fields matching the request/tenant."""
        mock_send_event.return_value = None

        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager

        mock_redis = Mock()
        mock_redis.get.return_value = None
        mock_redis_class.return_value = mock_redis

        mock_copy_file.return_value = {
            "bucket": "artifacts-us-east",
            "object_name": "test-tenant/document/test-file.md",
            "sha256": "abc123def456",
        }

        mock_stat = Mock()
        mock_stat.size = 2048
        mock_stat.etag = "etag-123"
        mock_minio_client.stat_object.return_value = mock_stat

        request = create_test_artifact_request(
            tenant_id="test-tenant",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
        )

        service = ArtifactService()
        result = await service.create_artifact(request, "test-tenant", "us-east-1", Response())

        assert result is not None

        mock_send_event.assert_awaited_once()
        call_kwargs = mock_send_event.call_args

        assert call_kwargs.kwargs.get("event_type") == "tools.artifact.created"

        context = call_kwargs.kwargs.get("context")
        assert context is not None
        assert context.tenant_id == "test-tenant"
        assert context.tool_id == request.metadata.created_by_tool
        assert context.actor_type == "system"

        payload = call_kwargs.kwargs.get("payload")
        assert payload is not None
        assert payload["artifact_type"] == SUPPORTED_ARTIFACT_TYPES.DOCUMENT.value
        assert payload["tool_id"] == request.metadata.created_by_tool

    @patch('tools.services.artifact_service.send_event')
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @patch('tools.services.artifact_service.RedisClient')
    @patch('tools.services.artifact_service.copy_file_into_artifact')
    @patch('tools.services.artifact_service.minio_client')
    @patch('tools.services.artifact_service.delete_temp_artifact')
    @pytest.mark.asyncio
    async def test_create_artifact_send_event_exception_is_swallowed(
        self,
        mock_delete_temp,
        mock_minio_client,
        mock_copy_file,
        mock_redis_class,
        mock_session_class,
        mock_send_event,
    ):
        """When send_event raises an exception, create_artifact still returns the
        artifact successfully — the exception must not propagate to the caller."""
        mock_send_event.side_effect = RuntimeError("Kafka unavailable")

        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager

        mock_redis = Mock()
        mock_redis.get.return_value = None
        mock_redis_class.return_value = mock_redis

        mock_copy_file.return_value = {
            "bucket": "artifacts-us-east",
            "object_name": "test-tenant/document/test-file.md",
            "sha256": "abc123def456",
        }

        mock_stat = Mock()
        mock_stat.size = 2048
        mock_stat.etag = "etag-123"
        mock_minio_client.stat_object.return_value = mock_stat

        request = create_test_artifact_request(
            tenant_id="test-tenant",
            artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
        )

        service = ArtifactService()
        result = await service.create_artifact(request, "test-tenant", "us-east-1", Response())

        assert result is not None
        assert result.tenant_id == "test-tenant"
        mock_send_event.assert_awaited_once()


class TestArtifactServiceGet:
    """Test suite for ArtifactService.get_artifact method"""
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_get_artifact_success(self, mock_session_class):
        """Test successful artifact retrieval"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        # Create test artifact
        test_artifact = create_test_artifact_model(
            artifact_id="artifact://test-tenant/document/test-123",
            tenant_id="test-tenant"
        )
        
        # Mock DB execute with proper async result
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = test_artifact
        mock_db.execute.return_value = mock_result
        
        # Execute
        service = ArtifactService()
        result = await service.get_artifact("artifact://test-tenant/document/test-123", "test-tenant")
        
        # Assertions
        assert result is not None
        assert result.artifact_id == test_artifact.artifact_id
        assert result.tenant_id == "test-tenant"
        assert result.version == "1.0.0"
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_get_artifact_not_found(self, mock_session_class):
        """Test HTTPException 404 when artifact doesn't exist"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        # Mock DB to return None
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result
        
        # Execute and assert exception
        service = ArtifactService()
        
        with pytest.raises(HTTPException) as exc_info:
            await service.get_artifact("artifact://test-tenant/document/nonexistent", "test-tenant")
        
        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
        assert "not found" in str(exc_info.value.detail).lower()
    
    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_get_artifact_database_error(self, mock_session_class):
        """Test error handling for database failures"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager
        
        # Mock DB to raise exception
        mock_db.execute.side_effect = Exception("Database connection error")
        
        # Execute and assert exception
        service = ArtifactService()
        
        with pytest.raises(HTTPException) as exc_info:
            await service.get_artifact("artifact://test-tenant/document/test-123", "test-tenant")
        
        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert "Failed to get artifact" in str(exc_info.value.detail)


class TestArtifactServiceHelpers:
    """Test suite for ArtifactService helper methods"""
    
    def test_to_response_mapping(self):
        """Test correct mapping from DB model to response schema"""
        # Create test artifact model
        test_artifact = create_test_artifact_model(
            artifact_id="artifact://test-tenant/document/test-file",
            tenant_id="test-tenant",
            version="1.0.0",
            artifact_type="document",
            classification="Internal",
            size_bytes=2048
        )
        
        # Execute
        service = ArtifactService()
        result = service._to_response(test_artifact)
        
        # Assertions
        assert result.artifact_id == test_artifact.artifact_id
        assert result.tenant_id == test_artifact.tenant_id
        assert result.version == test_artifact.version
        assert result.artifact_type == test_artifact.artifact_type
        assert result.classification == test_artifact.classification
        assert result.residency == test_artifact.residency
        assert result.storage_uri == test_artifact.storage_uri
        assert result.size_bytes == test_artifact.size_bytes
        assert result.status == test_artifact.status
        assert result.lineage_record_id == test_artifact.lineage_record_id
        assert result.metadata == test_artifact.metadata_json
        assert result.tags == test_artifact.tags
        
        # Verify response is correct type
        from tools.schemas.artifact_schemas import ArtifactResponse
        assert isinstance(result, ArtifactResponse)


class TestArtifactServiceSoftDelete:
    """Test suite for ArtifactService.soft_delete_artifact method"""

    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_soft_delete_artifact_success(self, mock_session_class):
        """Test successful soft deletion of an artifact"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager

        # Create existing active artifact
        existing_artifact = create_test_artifact_model(
            artifact_id="artifact://test-tenant/document/test-file-123",
            tenant_id="test-tenant",
            status=ArtifactStatus.ACTIVE.value,
        )
        existing_artifact.legal_hold = False
        existing_artifact.deleted_at = None
        existing_artifact.deleted_by = None
        existing_artifact.deletion_reason = None

        # Mock DB to return existing artifact
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = existing_artifact
        mock_db.execute.return_value = mock_result

        # Create soft delete request
        from src.reinvention_ai_tools.backend.schemas.artifact_schemas import SoftDeleteArtifactRequest
        delete_request = SoftDeleteArtifactRequest(
            deleted_by="admin@example.com",
            deletion_reason="No longer needed"
        )

        # Execute
        service = ArtifactService()
        result = await service.soft_delete_artifact(
            artifact_id="artifact://test-tenant/document/test-file-123",
            tenant_id="test-tenant",
            request=delete_request
        )

        # Assertions
        assert result is not None
        assert existing_artifact.status == ArtifactStatus.DELETED.value
        assert existing_artifact.deleted_by == "admin@example.com"
        assert existing_artifact.deletion_reason == "No longer needed"
        assert existing_artifact.deleted_at is not None
        mock_db.commit.assert_called_once()

    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_soft_delete_artifact_not_found(self, mock_session_class):
        """Test soft delete returns 404 for non-existent artifact"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager

        # Mock DB to return None (artifact not found)
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = None
        mock_db.execute.return_value = mock_result

        # Create soft delete request
        from src.reinvention_ai_tools.backend.schemas.artifact_schemas import SoftDeleteArtifactRequest
        delete_request = SoftDeleteArtifactRequest(
            deleted_by="admin@example.com",
            deletion_reason="Cleanup"
        )

        # Execute and assert 404
        service = ArtifactService()
        with pytest.raises(HTTPException) as exc_info:
            await service.soft_delete_artifact(
                artifact_id="artifact://test-tenant/document/nonexistent",
                tenant_id="test-tenant",
                request=delete_request
            )

        assert exc_info.value.status_code == status.HTTP_404_NOT_FOUND
        assert "not found" in str(exc_info.value.detail).lower()
        mock_db.commit.assert_not_called()

    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_soft_delete_artifact_already_deleted(self, mock_session_class):
        """Test soft delete returns 400 for already-deleted artifact"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager

        # Create existing artifact that is already deleted
        deleted_artifact = create_test_artifact_model(
            artifact_id="artifact://test-tenant/document/deleted-file",
            tenant_id="test-tenant",
            status=ArtifactStatus.DELETED.value,
        )
        deleted_artifact.legal_hold = False

        # Mock DB to return deleted artifact
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = deleted_artifact
        mock_db.execute.return_value = mock_result

        # Create soft delete request
        from src.reinvention_ai_tools.backend.schemas.artifact_schemas import SoftDeleteArtifactRequest
        delete_request = SoftDeleteArtifactRequest(
            deleted_by="admin@example.com",
            deletion_reason="Trying to delete again"
        )

        # Execute and assert 400
        service = ArtifactService()
        with pytest.raises(HTTPException) as exc_info:
            await service.soft_delete_artifact(
                artifact_id="artifact://test-tenant/document/deleted-file",
                tenant_id="test-tenant",
                request=delete_request
            )

        assert exc_info.value.status_code == status.HTTP_400_BAD_REQUEST
        assert "already deleted" in str(exc_info.value.detail).lower()
        mock_db.commit.assert_not_called()

    @patch('tools.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_soft_delete_artifact_legal_hold_protection(self, mock_session_class):
        """Test soft delete returns 403 for artifact under legal hold"""
        # Setup async context manager
        mock_db = create_mock_async_session()
        async_context_manager = AsyncMock()
        async_context_manager.__aenter__.return_value = mock_db
        async_context_manager.__aexit__.return_value = None
        mock_session_class.return_value = async_context_manager

        # Create existing artifact with legal hold
        protected_artifact = create_test_artifact_model(
            artifact_id="artifact://test-tenant/document/protected-file",
            tenant_id="test-tenant",
            status=ArtifactStatus.ACTIVE.value,
        )
        protected_artifact.legal_hold = True

        # Mock DB to return protected artifact
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = protected_artifact
        mock_db.execute.return_value = mock_result

        # Create soft delete request
        from src.reinvention_ai_tools.backend.schemas.artifact_schemas import SoftDeleteArtifactRequest
        delete_request = SoftDeleteArtifactRequest(
            deleted_by="admin@example.com",
            deletion_reason="Attempting to delete protected artifact"
        )

        # Execute and assert 403
        service = ArtifactService()
        with pytest.raises(HTTPException) as exc_info:
            await service.soft_delete_artifact(
                artifact_id="artifact://test-tenant/document/protected-file",
                tenant_id="test-tenant",
                request=delete_request
            )

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        assert "legal hold" in str(exc_info.value.detail).lower()
        mock_db.commit.assert_not_called()


class TestArtifactServiceExport:
    """Test suite for ArtifactService.export_artifact method."""


    def _make_artifact(self, artifact_type: str = "document", classification: str = "Internal") -> object:
        artifact = create_test_artifact_model(
            artifact_id=f"artifact://test-tenant/{artifact_type}/test-file-abc123",
            tenant_id="test-tenant",
            artifact_type=artifact_type,
            classification=classification,
            storage_uri=f"test-tenant/{artifact_type}/test-file.md",
            size_bytes=4096,
        )
        return artifact

    def _make_export_request(self, fmt: str = "pdf", version: str | None = None, watermark: bool = True):
        from src.reinvention_ai_tools.backend.schemas.export_schemas import ExportRequest, ExportFormat, ExportOptions
        return ExportRequest(
            format=ExportFormat(fmt),
            version=version,
            options=ExportOptions(watermark=watermark),
        )

    # ------------------------------------------------------------------ format allowlist

    @patch('src.reinvention_ai_tools.backend.services.artifact_service.build_download_url')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service._resolve_bucket')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_export_allowed_format_returns_response(
        self, mock_session_class, mock_resolve_bucket, mock_build_url
    ):
        """An allowed format for a document artifact returns a successful ExportResponse."""
        mock_db = create_mock_async_session()
        ctx = AsyncMock()
        ctx.__aenter__.return_value = mock_db
        ctx.__aexit__.return_value = None
        mock_session_class.return_value = ctx

        test_artifact = self._make_artifact(artifact_type="document")
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = test_artifact
        mock_db.execute.return_value = mock_result

        mock_resolve_bucket.return_value = "test-bucket"
        mock_build_url.return_value = "https://example.com/signed-url"

        service = ArtifactService()
        result = await service.export_artifact(
            artifact_id=test_artifact.artifact_id,
            tenant_id="test-tenant",
            request=self._make_export_request(fmt="pdf"),
        )

        assert result.signed_url == "https://example.com/signed-url"
        assert result.artifact_id == test_artifact.artifact_id
        from src.reinvention_ai_tools.backend.schemas.export_schemas import ExportFormat
        assert result.format == ExportFormat.PDF

    @patch('src.reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_export_denied_format_raises_403(self, mock_session_class):
        """A format not in the allowlist for the artifact type raises HTTP 403 EXPORT_DENIED."""
        mock_db = create_mock_async_session()
        ctx = AsyncMock()
        ctx.__aenter__.return_value = mock_db
        ctx.__aexit__.return_value = None
        mock_session_class.return_value = ctx

        # document allows pdf/markdown; json is not allowed
        test_artifact = self._make_artifact(artifact_type="document")
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = test_artifact
        mock_db.execute.return_value = mock_result

        service = ArtifactService()
        with pytest.raises(HTTPException) as exc_info:
            await service.export_artifact(
                artifact_id=test_artifact.artifact_id,
                tenant_id="test-tenant",
                request=self._make_export_request(fmt="json"),
            )

        assert exc_info.value.status_code == status.HTTP_403_FORBIDDEN
        detail = exc_info.value.detail
        assert detail["code"] == "EXPORT_DENIED"
        assert "json" in detail["message"]
        assert detail["artifact_type"] == "document"
        assert "requested_format" in detail
        assert "allowed_formats" in detail

    @patch('src.reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_export_denied_format_does_not_use_nested_error_key(self, mock_session_class):
        """The 403 detail must NOT be wrapped under an 'error' key (shape consistency check)."""
        mock_db = create_mock_async_session()
        ctx = AsyncMock()
        ctx.__aenter__.return_value = mock_db
        ctx.__aexit__.return_value = None
        mock_session_class.return_value = ctx

        test_artifact = self._make_artifact(artifact_type="manifest")  # allows json/yaml
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = test_artifact
        mock_db.execute.return_value = mock_result

        service = ArtifactService()
        with pytest.raises(HTTPException) as exc_info:
            await service.export_artifact(
                artifact_id=test_artifact.artifact_id,
                tenant_id="test-tenant",
                request=self._make_export_request(fmt="csv"),
            )

        detail = exc_info.value.detail
        # Top-level keys should be code/message/…, not a nested {"error": {...}}
        assert "error" not in detail, (
            "detail must not nest payload under 'error' key – use flat structure"
        )
        assert "code" in detail

    # ------------------------------------------------------------------ watermark behavior

    @patch('src.reinvention_ai_tools.backend.services.artifact_service.build_download_url')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service._resolve_bucket')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_export_watermark_forced_for_confidential(
        self, mock_session_class, mock_resolve_bucket, mock_build_url
    ):
        """watermark_applied must be True for Confidential artifacts regardless of options."""
        mock_db = create_mock_async_session()
        ctx = AsyncMock()
        ctx.__aenter__.return_value = mock_db
        ctx.__aexit__.return_value = None
        mock_session_class.return_value = ctx

        confidential_artifact = self._make_artifact(
            artifact_type="document", classification="Confidential"
        )
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = confidential_artifact
        mock_db.execute.return_value = mock_result

        mock_resolve_bucket.return_value = "test-bucket"
        mock_build_url.return_value = "https://example.com/signed-url"

        service = ArtifactService()
        result = await service.export_artifact(
            artifact_id=confidential_artifact.artifact_id,
            tenant_id="test-tenant",
            request=self._make_export_request(fmt="pdf", watermark=False),
        )

        assert result.watermark_applied is True

    @patch('src.reinvention_ai_tools.backend.services.artifact_service.build_download_url')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service._resolve_bucket')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_export_watermark_forced_for_restricted(
        self, mock_session_class, mock_resolve_bucket, mock_build_url
    ):
        """watermark_applied must be True for Restricted artifacts regardless of options."""
        mock_db = create_mock_async_session()
        ctx = AsyncMock()
        ctx.__aenter__.return_value = mock_db
        ctx.__aexit__.return_value = None
        mock_session_class.return_value = ctx

        restricted_artifact = self._make_artifact(
            artifact_type="document", classification="Restricted"
        )
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = restricted_artifact
        mock_db.execute.return_value = mock_result

        mock_resolve_bucket.return_value = "test-bucket"
        mock_build_url.return_value = "https://example.com/signed-url"

        service = ArtifactService()
        result = await service.export_artifact(
            artifact_id=restricted_artifact.artifact_id,
            tenant_id="test-tenant",
            request=self._make_export_request(fmt="pdf", watermark=False),
        )

        assert result.watermark_applied is True

    @patch('src.reinvention_ai_tools.backend.services.artifact_service.build_download_url')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service._resolve_bucket')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_export_watermark_follows_options_for_internal(
        self, mock_session_class, mock_resolve_bucket, mock_build_url
    ):
        """For non-sensitive classifications, watermark_applied follows the request options."""
        mock_db = create_mock_async_session()
        ctx = AsyncMock()
        ctx.__aenter__.return_value = mock_db
        ctx.__aexit__.return_value = None
        mock_session_class.return_value = ctx

        internal_artifact = self._make_artifact(
            artifact_type="document", classification="Internal"
        )
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = internal_artifact
        mock_db.execute.return_value = mock_result

        mock_resolve_bucket.return_value = "test-bucket"
        mock_build_url.return_value = "https://example.com/signed-url"

        service = ArtifactService()

        result_with = await service.export_artifact(
            artifact_id=internal_artifact.artifact_id,
            tenant_id="test-tenant",
            request=self._make_export_request(fmt="pdf", watermark=True),
        )
        assert result_with.watermark_applied is True

        mock_result2 = AsyncMock()
        mock_result2.scalars.return_value.first.return_value = internal_artifact
        mock_db.execute.return_value = mock_result2

        result_without = await service.export_artifact(
            artifact_id=internal_artifact.artifact_id,
            tenant_id="test-tenant",
            request=self._make_export_request(fmt="pdf", watermark=False),
        )
        assert result_without.watermark_applied is False

    # ------------------------------------------------------------------ build_download_url failure

    @patch('src.reinvention_ai_tools.backend.services.artifact_service.build_download_url')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service._resolve_bucket')
    @patch('src.reinvention_ai_tools.backend.services.artifact_service.AsyncSessionLocal')
    @pytest.mark.asyncio
    async def test_export_raises_500_when_signed_url_is_none(
        self, mock_session_class, mock_resolve_bucket, mock_build_url
    ):
        """When build_download_url returns None the service must raise HTTP 500 EXPORT_FAILED."""
        mock_db = create_mock_async_session()
        ctx = AsyncMock()
        ctx.__aenter__.return_value = mock_db
        ctx.__aexit__.return_value = None
        mock_session_class.return_value = ctx

        test_artifact = self._make_artifact(artifact_type="document")
        mock_result = AsyncMock()
        mock_result.scalars.return_value.first.return_value = test_artifact
        mock_db.execute.return_value = mock_result

        mock_resolve_bucket.return_value = "test-bucket"
        mock_build_url.return_value = None  # simulate presign failure

        service = ArtifactService()
        with pytest.raises(HTTPException) as exc_info:
            await service.export_artifact(
                artifact_id=test_artifact.artifact_id,
                tenant_id="test-tenant",
                request=self._make_export_request(fmt="pdf"),
            )

        assert exc_info.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        detail = exc_info.value.detail
        assert detail["code"] == "EXPORT_FAILED"
        assert "signed" in detail["message"].lower() or "url" in detail["message"].lower()
