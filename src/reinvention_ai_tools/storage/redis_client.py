"""
Redis client for idempotency and caching.

Provides both synchronous (RedisClient) and asynchronous (AsyncRedisClient)
clients for Redis operations.
"""

from typing import Optional

import logging
import redis
import redis.asyncio as aioredis
from reinvention_ai_tools.config import settings

logger = logging.getLogger(__name__)


class RedisClient:
    """
    Singleton synchronous Redis client for the application.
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


class AsyncRedisClient:
    """
    Singleton asynchronous Redis client for non-blocking operations.
    
    Uses redis.asyncio (built into redis-py >= 4.2) to avoid blocking
    the event loop during Redis I/O operations.
    """
    _instance: Optional["AsyncRedisClient"] = None
    _client: Optional[aioredis.Redis] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(AsyncRedisClient, cls).__new__(cls)
        return cls._instance

    @property
    def client(self) -> aioredis.Redis:
        """Lazily initialize the async Redis client."""
        if self._client is None:
            self._client = aioredis.from_url(
                settings.REDIS_URL,
                decode_responses=True
            )
        return self._client

    async def get(self, key: str) -> Optional[str]:
        """Get value for a key (async)"""
        return await self.client.get(key)

    async def set(self, key: str, value: str, ex: Optional[int] = None) -> bool:
        """Set value for a key with optional TTL (async)"""
        return await self.client.set(key, value, ex=ex)

    async def exists(self, key: str) -> bool:
        """Check if a key exists (async)"""
        return await self.client.exists(key) > 0

    async def delete(self, key: str) -> bool:
        """Delete a key (async)"""
        return await self.client.delete(key) > 0

    async def delete_all(self):
        """Delete all keys (async)"""
        return await self.client.flushdb()

    async def close(self):
        """Close the Redis connection."""
        if self._client is not None:
            await self._client.close()
            self._client = None


redis_client = RedisClient()
async_redis_client = AsyncRedisClient()

