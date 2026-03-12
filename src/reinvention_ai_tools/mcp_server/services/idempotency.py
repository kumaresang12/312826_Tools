"""
Idempotency service for MCP tool calls using Redis.

This module provides idempotency checking for tool calls by caching results in Redis.
For duplicate calls (same tool name + arguments), the cached result is returned.

Uses async Redis client to avoid blocking the event loop during I/O operations.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Optional

from reinvention_ai_tools.storage.redis_client import async_redis_client
from reinvention_ai_tools.config import settings

logger = logging.getLogger(__name__)

IDEMPOTENCY_KEY_PREFIX = "mcp:idempotency:"


def generate_idempotency_key(tool_name: str, arguments: dict[str, Any]) -> str:
    """
    Generate a unique idempotency key based on tool name and arguments.
    
    Args:
        tool_name: The name of the tool being called
        arguments: The arguments passed to the tool
        
    Returns:
        A unique hash-based key for Redis
    """
    args_str = json.dumps(arguments, sort_keys=True, default=str)
    
    combined = f"{tool_name}:{args_str}"
    
    hash_value = hashlib.sha256(combined.encode('utf-8')).hexdigest()
    
    return f"{IDEMPOTENCY_KEY_PREFIX}{tool_name}:{hash_value}"


async def get_cached_result(idempotency_key: str) -> Optional[dict[str, Any]]:
    """
    Check if a cached result exists for the given idempotency key.
    
    Args:
        idempotency_key: The Redis key to check
        
    Returns:
        The cached result dict if exists, None otherwise
    """
    try:
        cached = await async_redis_client.get(idempotency_key)
        if cached:
            logger.info(
                "Idempotency cache hit",
                extra={"idempotency_key": idempotency_key}
            )
            return json.loads(cached)
        return None
    except Exception as e:
        logger.warning(
            "Failed to get cached result from Redis",
            extra={"idempotency_key": idempotency_key, "error": str(e)}
        )
        return None


async def cache_result(idempotency_key: str, result: dict[str, Any], ttl: Optional[int] = None) -> bool:
    """
    Cache a tool execution result in Redis (async).
    
    Args:
        idempotency_key: The Redis key to store the result
        result: The result dict to cache
        ttl: Time-to-live in seconds (defaults to REDIS_IDEMPOTENCY_TTL from settings)
        
    Returns:
        True if caching was successful, False otherwise
    """
    if ttl is None:
        ttl = settings.REDIS_IDEMPOTENCY_TTL
    
    try:
        result_json = json.dumps(result, default=str)
        await async_redis_client.set(idempotency_key, result_json, ex=ttl)
        logger.info(
            "Cached tool result for idempotency",
            extra={"idempotency_key": idempotency_key, "ttl": ttl}
        )
        return True
    except Exception as e:
        logger.warning(
            "Failed to cache result in Redis",
            extra={"idempotency_key": idempotency_key, "error": str(e)}
        )
        return False


async def invalidate_cache(tool_name: str, arguments: dict[str, Any]) -> bool:
    """
    Invalidate a cached result for a specific tool call (async).
    
    Args:
        tool_name: The name of the tool
        arguments: The arguments passed to the tool
        
    Returns:
        True if invalidation was successful, False otherwise
    """
    idempotency_key = generate_idempotency_key(tool_name, arguments)
    try:
        await async_redis_client.delete(idempotency_key)
        logger.info(
            "Invalidated idempotency cache",
            extra={"idempotency_key": idempotency_key, "tool_name": tool_name}
        )
        return True
    except Exception as e:
        logger.warning(
            "Failed to invalidate cache",
            extra={"idempotency_key": idempotency_key, "error": str(e)}
        )
        return False


class IdempotencyChecker:
    """
    Async utility class for idempotency checking.
    
    Usage:
        checker = IdempotencyChecker(tool_name, arguments)
        cached_result = await checker.get_cached()
        if cached_result:
            return cached_result
        
        # Execute tool...
        result = await execute_tool()
        
        await checker.cache(result)
    """
    
    def __init__(self, tool_name: str, arguments: dict[str, Any], ttl: Optional[int] = None):
        self.tool_name = tool_name
        self.arguments = arguments
        self.ttl = ttl
        self.idempotency_key = generate_idempotency_key(tool_name, arguments)
        self._is_duplicate = False
    
    async def get_cached(self) -> Optional[dict[str, Any]]:
        """Check for and return cached result if exists (async)."""
        result = await get_cached_result(self.idempotency_key)
        if result:
            self._is_duplicate = True
        return result
    
    async def cache(self, result: dict[str, Any]) -> bool:
        """Cache the result if not already cached (async)."""
        if not self._is_duplicate:
            return await cache_result(self.idempotency_key, result, self.ttl)
        return True
    
    @property
    def is_duplicate(self) -> bool:
        """Returns True if a cached result was found."""
        return self._is_duplicate
