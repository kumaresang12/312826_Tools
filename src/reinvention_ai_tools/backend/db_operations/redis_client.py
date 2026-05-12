"""
Redis client for idempotency and caching
"""

import logging
import redis
from reinvention_ai_tools.config import settings

logger = logging.getLogger(__name__)

class RedisClient:
    """
    Singleton Redis client for the application.
    """
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(RedisClient, cls).__new__(cls)
            cls._instance.client = redis.from_url(
                settings.REDIS_URL,
                decode_responses=True
            )
        return cls._instance

    def get(self, key: str) -> str:
        """Get value for a key"""
        return self.client.get(key)

    def set(self, key: str, value: str, ex: int = None) -> bool:
        """Set value for a key with optional TTL"""
        return self.client.set(key, value, ex=ex)

    def exists(self, key: str) -> bool:
        """Check if a key exists"""
        logger.debug("Redis exists check: key=%s", key)
        return self.client.exists(key) > 0

    def delete(self, key: str) -> bool:
        """Delete a key"""
        return self.client.delete(key) > 0

    def delete_all(self):
        """Delete all keys"""
        return self.client.flushdb()

    deleteAll = delete_all

redis_client = RedisClient()

