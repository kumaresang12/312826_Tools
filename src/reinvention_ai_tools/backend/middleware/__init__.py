"""Backend middleware package."""

from .event_logging import EventLoggingMiddleware

__all__ = ["EventLoggingMiddleware"]
