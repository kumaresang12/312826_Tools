"""
Test helper functions for assertions and common test operations.
"""

from typing import Dict, Any, Optional
from tools.schemas.artifact_schemas import ArtifactResponse, SUPPORTED_ARTIFACT_TYPES


def assert_artifact_response(
    response_data: Dict[str, Any],
    expected_artifact_id: Optional[str] = None,
    expected_tenant_id: Optional[str] = None,
    expected_version: Optional[str] = None,
    expected_artifact_type: Optional[str] = None,
    expected_classification: Optional[str] = None
) -> None:
    """
    Assert that artifact response has correct structure and values.
    
    Args:
        response_data: Response data to validate
        expected_artifact_id: Expected artifact ID
        expected_tenant_id: Expected tenant ID
        expected_version: Expected version
        expected_artifact_type: Expected artifact type
        expected_classification: Expected classification
    """
    # Required fields
    assert "artifact_id" in response_data, "Response missing 'artifact_id'"
    assert "version" in response_data, "Response missing 'version'"
    assert "artifact_type" in response_data, "Response missing 'artifact_type'"
    assert "metadata" in response_data, "Response missing 'metadata'"
    assert "classification" in response_data, "Response missing 'classification'"
    assert "residency" in response_data, "Response missing 'residency'"
    assert "tenant_id" in response_data, "Response missing 'tenant_id'"
    assert "storage_uri" in response_data, "Response missing 'storage_uri'"
    assert "created_at" in response_data, "Response missing 'created_at'"
    assert "size_bytes" in response_data, "Response missing 'size_bytes'"
    assert "status" in response_data, "Response missing 'status'"
    
    # Validate types
    assert isinstance(response_data["artifact_id"], str), "artifact_id should be string"
    assert isinstance(response_data["version"], str), "version should be string"
    assert isinstance(response_data["tenant_id"], str), "tenant_id should be string"
    assert isinstance(response_data["metadata"], dict), "metadata should be dict"
    assert isinstance(response_data["size_bytes"], int), "size_bytes should be int"
    
    # Validate expected values if provided
    if expected_artifact_id:
        assert response_data["artifact_id"] == expected_artifact_id, \
            f"Expected artifact_id '{expected_artifact_id}', got '{response_data['artifact_id']}'"
    
    if expected_tenant_id:
        assert response_data["tenant_id"] == expected_tenant_id, \
            f"Expected tenant_id '{expected_tenant_id}', got '{response_data['tenant_id']}'"
    
    if expected_version:
        assert response_data["version"] == expected_version, \
            f"Expected version '{expected_version}', got '{response_data['version']}'"
    
    if expected_artifact_type:
        assert response_data["artifact_type"] == expected_artifact_type, \
            f"Expected artifact_type '{expected_artifact_type}', got '{response_data['artifact_type']}'"
    
    if expected_classification:
        assert response_data["classification"] == expected_classification, \
            f"Expected classification '{expected_classification}', got '{response_data['classification']}'"


def assert_error_response(
    response_data: Dict[str, Any],
    expected_code: Optional[str] = None,
    expected_message_contains: Optional[str] = None
) -> None:
    """
    Assert that error response has correct structure.
    
    Args:
        response_data: Error response data
        expected_code: Expected error code
        expected_message_contains: String that should be in error message
    """
    assert "detail" in response_data, "Error response missing 'detail'"
    
    detail = response_data["detail"]
    
    # Check if detail is a dict (structured error) or string
    if isinstance(detail, dict):
        assert "code" in detail, "Structured error missing 'code'"
        assert "message" in detail, "Structured error missing 'message'"
        
        if expected_code:
            assert detail["code"] == expected_code, \
                f"Expected code '{expected_code}', got '{detail['code']}'"
        
        if expected_message_contains:
            assert expected_message_contains in detail["message"], \
                f"Expected message to contain '{expected_message_contains}', got '{detail['message']}'"
    else:
        # Simple string error
        if expected_message_contains:
            assert expected_message_contains in detail, \
                f"Expected message to contain '{expected_message_contains}', got '{detail}'"


def assert_artifact_id_format(artifact_id: str, tenant_id: str, artifact_type: str) -> None:
    """
    Assert that artifact ID follows the expected format.
    Format: artifact://{tenant_id}/{artifact_type}/{filename}
    
    Args:
        artifact_id: Artifact ID to validate
        tenant_id: Expected tenant ID
        artifact_type: Expected artifact type
    """
    assert artifact_id.startswith("artifact://"), \
        f"Artifact ID should start with 'artifact://', got '{artifact_id}'"
    
    parts = artifact_id.replace("artifact://", "").split("/")
    assert len(parts) >= 3, \
        f"Artifact ID should have at least 3 parts, got {len(parts)}: {artifact_id}"
    
    assert parts[0] == tenant_id, \
        f"Expected tenant_id '{tenant_id}' in artifact ID, got '{parts[0]}'"
    
    assert parts[1] == artifact_type, \
        f"Expected artifact_type '{artifact_type}' in artifact ID, got '{parts[1]}'"


def assert_metadata_structure(metadata: Dict[str, Any]) -> None:
    """
    Assert that metadata has required fields.
    
    Args:
        metadata: Metadata dictionary to validate
    """
    required_fields = ["title", "format", "created_by_tool", "tool_version"]
    
    for field in required_fields:
        assert field in metadata, f"Metadata missing required field '{field}'"
    
    assert isinstance(metadata["title"], str), "title should be string"
    assert isinstance(metadata["format"], str), "format should be string"
    assert isinstance(metadata["created_by_tool"], str), "created_by_tool should be string"
    assert isinstance(metadata["tool_version"], str), "tool_version should be string"


def validate_semver(version: str) -> bool:
    """
    Validate semantic version format (MAJOR.MINOR.PATCH).
    
    Args:
        version: Version string to validate
    
    Returns:
        True if valid semver format
    """
    import re
    pattern = r'^\d+\.\d+\.\d+$'
    return bool(re.match(pattern, version))


def assert_semver_format(version: str) -> None:
    """
    Assert that version follows semantic versioning format.
    
    Args:
        version: Version string to validate
    """
    assert validate_semver(version), \
        f"Version '{version}' does not follow semver format (MAJOR.MINOR.PATCH)"
