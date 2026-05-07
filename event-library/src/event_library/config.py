# src/event_library/config.py
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    KAFKA_BOOTSTRAP_SERVERS: str = "localhost:9092"
    KAFKA_TOPIC_PREFIX: str = "events"

    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()