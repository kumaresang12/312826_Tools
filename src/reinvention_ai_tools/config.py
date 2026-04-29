"""
Application configuration
"""

from pathlib import Path
from pydantic_settings import BaseSettings
from typing import List


from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"  # packages/tools/.env

class Settings(BaseSettings):
    # Load env file relative to this package (so cwd doesn't matter)
    model_config = SettingsConfigDict(env_file=str(_ENV_FILE), extra="ignore", case_sensitive=True)
#class Settings(BaseSettings):
    """Application settings"""

    # Application
    APP_NAME: str = "Tools API"
    VERSION: str = "1.0.0"
    REGION: str = "US-EAST"
    DEBUG: bool = False

    # Database
    DATABASE_URL: str = "postgresql://reinvention_ai_tools:reinvention_ai_tools@localhost:6025/reinvention_ai_tools"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_IDEMPOTENCY_TTL: int = 3600  # 1 hour

    # OPA (Security Spine)
    OPA_URL: str = "http://localhost:8181"
    OPA_TIMEOUT: int = 5

    # Vault
    VAULT_URL: str = "http://localhost:8200"
    VAULT_ROLE: str = "tools-role"
    VAULT_TIMEOUT: int = 5

    MCP_URL: str = "http://localhost:8025"

    # Kafka (Events)
    KAFKA_BOOTSTRAP_SERVERS: str = "localhost:9092"
    KAFKA_TOPIC_PREFIX: str = "tools"

    # S3 Storage
    S3_BUCKET: str = "tools-artifacts"
    AWS_REGION: str = "us-east-1"
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""

    # Security
    JWT_SECRET_KEY: str = ""
    JWT_ALGORITHM: str = "HS256"
    ALLOWED_ORIGINS: List[str] = ["*"]

    # Keycloak / Auth
    KEYCLOAK_URL: str = ""
    REALM: str = ""
    KEYCLOAK_CLIENT_ID: str = ""
    KEYCLOAK_CLIENT_SECRET: str = ""
    EXPECTED_AUDIENCE: str = ""
    KEYCLOAK_JWKS_URL: str = ""
    VERIFY_TOKEN_SIGNATURE: bool = False
    MCP_AUTH_ENABLED: bool = False  # Set to False to disable JWT auth for MCP server
    MCP_REQUIRED_ROLES: List[str] = ["manager"]

    # Backend FastAPI Auth
    BACKEND_AUTH_ENABLED: bool = False  # Set to True to enable JWT auth for backend API
    BACKEND_EXPECTED_AUDIENCE: str = ""  # Backend's own audience (falls back to EXPECTED_AUDIENCE)
    BACKEND_REQUIRED_ROLES: List[str] = []  # Default required roles for backend endpoints

    # Export Settings
    EXPORT_RETENTION_DAYS: int = 90
    MAX_EXPORT_SIZE_MB: int = 100

    # Lineage
    LINEAGE_INTEGRITY_CHECK_INTERVAL_HOURS: int = 24

    # MinIO (S3-compatible)
    MINIO_ENDPOINT: str =  "127.0.0.1:9000"
    MINIO_ACCESS_KEY: str =  "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET: str = "artifacts-us-east"
    MINIO_PUBLIC_ENDPOINT: str = "127.0.0.1:9001"
 

    # LLM configuration (LiteLLM proxy)
    LLM_API_KEY: str = ""
    LLM_MODEL: str = ""
    LLM_API_BASE: str = ""  # LiteLLM proxy URL
    LLM_TEMPERATURE: str = "0.2"  # default temperature; overridable per request

    # Residency
    SUPPORTED_REGIONS: List[str] = ["us-east-1", "eu-west-1"]

    # Notifications (Kafka-based, via reinvention-notifications library)
    NOTIFICATION_ENABLED: bool = False
    NOTIFICATION_KAFKA_BROKERS: str = "localhost:29092"
    NOTIFICATION_KAFKA_SECURITY_PROTOCOL: str = "PLAINTEXT"
    # Comma-separated list of tool namespaces that should fire notifications on completion.
    # Empty string means no tools fire notifications.
    NOTIFICATION_TOOL_NAMESPACES: str = ""

settings = Settings()
