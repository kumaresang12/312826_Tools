from fastapi import HTTPException, status
 
class ResidencyViolation(HTTPException):
    def __init__(self, tenant_id: str, required_region: list[str], requested_region: str):
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "error": {
                    "code": "RESIDENCY_VIOLATION",
                    "message": "Artifact cannot be stored in this region",
                    "details": {
                        "tenant_id": tenant_id,
                        "required_region": required_region,
                        "requested_region": requested_region
                    }
                }
            }
        )
 
class TenantNotFound(HTTPException):
    def __init__(self, tenant_id: str):
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": {
                    "code": "TENANT_NOT_FOUND",
                    "message": "requested tenant is not available, please check and give correct one",
                    "details": {"tenant_id": tenant_id}
                }
            }
        )
 
class InvalidArtifactType(HTTPException):
    def __init__(self, allowed_types: list, requested_type: str):
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": {
                    "code": "INVALID_ARTIFACT_TYPE",
                    "message": f"Artifact type '{requested_type}' is not supported",
                    "details": {"allowed_types": allowed_types}
                }
            }
        )