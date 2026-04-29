"""Retry logic with exponential backoff."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")

logger = logging.getLogger(__name__)


async def with_retry(
    fn: Callable[..., Awaitable[T]],
    *args: object,
    retries: int = 3,
    backoff_ms: int = 500,
    **kwargs: object,
) -> T:
    """Execute an async function with exponential backoff retry logic."""
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return await fn(*args, **kwargs)
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                wait = (backoff_ms * (2 ** (attempt - 1))) / 1000
                logger.warning(
                    "Attempt %d/%d failed (%s), retrying in %.1fs",
                    attempt,
                    retries,
                    exc,
                    wait,
                )
                await asyncio.sleep(wait)
    raise last_exc
