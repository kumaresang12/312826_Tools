"""
Pytest configuration and fixtures for artifact API tests
"""

import pytest
from unittest.mock import Mock, MagicMock, patch
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import sessionmaker, Session
from fastapi.testclient import TestClient
from datetime import datetime, timedelta
import json
import asyncio

from reinvention_ai_tools.backend.db_operations.database import Base
from reinvention_ai_tools.backend.data_models.artifact import Artifact as ArtifactModel, ArtifactVersion as VersionModel
from reinvention_ai_tools.backend.data_models.lineage import LineageRecord
from reinvention_ai_tools.backend.schemas.artifact_schemas import (
    CreateArtifactRequest,
    ArtifactMetadata,
    ClassificationLevel,
    SUPPORTED_ARTIFACT_TYPES
)


# Test Database Setup
@pytest.fixture(scope="function")
async def async_db_session():
    """
    Create a test async database session with automatic rollback after each test.
    Uses SQLite async in-memory database for fast test execution.
    """
    # Create async SQLite database
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    
    # Create async session
    TestingAsyncSessionLocal = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False
    )
    
    async with TestingAsyncSessionLocal() as session:
        yield session
        
    # Cleanup
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    
    await engine.dispose()


@pytest.fixture(scope="function")
def db_session():
    """
    Create a test database session with automatic rollback after each test.
    Uses SQLite in-memory database for fast test execution.
    """
    # Create in-memory SQLite database
    from sqlalchemy import create_engine as sync_create_engine
    engine = sync_create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(engine)
    
    # Create session
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestingSessionLocal()
    
    yield session
    
    # Rollback and cleanup
    session.rollback()
    session.close()
    Base.metadata.drop_all(engine)


@pytest.fixture(scope="function")
def mock_redis_client():
    """
    Mock Redis client for idempotency testing.
    """
    mock_redis = Mock()
    mock_redis.client = Mock()
    
    # Setup storage dict to simulate Redis behavior
    storage = {}
    
    def get_side_effect(key):
        value = storage.get(key)
        if value:
            return json.dumps(value).encode() if isinstance(value, dict) else value.encode()
        return None
    
    def set_side_effect(key, value, ex=None):
        if isinstance(value, str):
            try:
                storage[key] = json.loads(value)
            except json.JSONDecodeError:
                storage[key] = value
        else:
            storage[key] = value
        return True
    
    def delete_side_effect(key):
        if key in storage:
            del storage[key]
        return True
    
    mock_redis.get = Mock(side_effect=get_side_effect)
    mock_redis.set = Mock(side_effect=set_side_effect)
    mock_redis.delete = Mock(side_effect=delete_side_effect)
    mock_redis.client.keys = Mock(return_value=list(storage.keys()))
    
    return mock_redis


@pytest.fixture(scope="function")
def mock_minio_client():
    """
    Mock MinIO client for storage operations.
    """
    mock_minio = Mock()
    
    # Mock copy_file_into_artifact
    def copy_file_side_effect(content_uri, tenant_id, artifact_type):
        return {
            "bucket": "artifacts-us-east",
            "object_name": f"{tenant_id}/{artifact_type}/test-file.md",
            "sha256": "abc123def456"
        }
    
    # Mock stat_object
    mock_stat = Mock()
    mock_stat.size = 1024
    mock_stat.etag = "test-etag-123"
    
    mock_minio.stat_object = Mock(return_value=mock_stat)
    
    return mock_minio, copy_file_side_effect


@pytest.fixture
def test_tenant_id():
    """Test tenant ID"""
    return "test-tenant"


@pytest.fixture
def test_region():
    """Test region"""
    return "us-east-1"


@pytest.fixture
def test_artifact_metadata():
    """
    Sample artifact metadata for testing.
    """
    return ArtifactMetadata(
        title="Test Artifact",
        description="Test artifact for unit testing",
        format="markdown",
        created_by_tool="test.tool.create",
        tool_version="1.0.0"
    )


@pytest.fixture
def test_artifact_request(test_artifact_metadata):
    """
    Sample CreateArtifactRequest for testing.
    """
    return CreateArtifactRequest(
        idempotency_key="test-run-123-step-1-artifact-1",
        tenant_id="test-tenant",
        artifact_type=SUPPORTED_ARTIFACT_TYPES.DOCUMENT,
        metadata=test_artifact_metadata,
        classification=ClassificationLevel.INTERNAL,
        content_uri="temp-storage/test-file.md",
        lineage_record_id="lineage_test_001",
        tags=["test", "unit-test"]
    )


@pytest.fixture
def test_artifact_model(test_tenant_id):
    """
    Sample Artifact database model for testing.
    """
    return ArtifactModel(
        artifact_id=f"artifact://{test_tenant_id}/document/test-file.md_1234567890",
        tenant_id=test_tenant_id,
        version="1.0.0",
        artifact_type="document",
        classification="Internal",
        residency="US-EAST",
        storage_uri=f"{test_tenant_id}/document/test-file.md",
        size_bytes=1024,
        content_hash="test-etag-123",
        metadata_json={
            "title": "Test Artifact",
            "description": "Test artifact",
            "format": "markdown",
            "created_by_tool": "test.tool.create",
            "tool_version": "1.0.0"
        },
        tags=["test"],
        lineage_record_id="lineage_test_001",
        created_by_tool="test.tool.create",
        tool_version="1.0.0",
        status="active",
        retention_expires_at=datetime.utcnow() + timedelta(days=90)
    )


@pytest.fixture
def test_lineage_record(test_tenant_id):
    """
    Sample LineageRecord for testing.
    """
    return LineageRecord(
        lineage_record_id="lineage_test_001",
        tool_id="test.tool.create",
        tool_version="1.0.0",
        tenant_id=test_tenant_id,
        record_hash="abc123def456",
        artifact_type="document"
    )


@pytest.fixture
def fastapi_test_client():
    """
    FastAPI TestClient for integration tests.
    """
    from reinvention_ai_tools.main import app
    return TestClient(app)


@pytest.fixture(autouse=False)
def clean_test_data(db_session):
    """
    Cleanup fixture to remove test data after tests.
    This is not auto-used, only apply when needed.
    """
    yield
    
    # Clean up all test data
    db_session.query(VersionModel).delete()
    db_session.query(ArtifactModel).delete()
    db_session.query(LineageRecord).delete()
    db_session.commit()
