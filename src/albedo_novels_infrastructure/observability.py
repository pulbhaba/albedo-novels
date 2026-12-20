"""Application logging for the Lambda and local adapters.

Both adapters configure the ``albedo_novels`` logger hierarchy, so every
application logger (for example ``albedo_novels.migrations``) inherits one
handler and one level. The level comes from ``LOG_LEVEL`` (default ``INFO``).
The hierarchy does not propagate to the root logger, so records are never
written twice by handlers installed elsewhere (for example by Uvicorn).
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import logging
import os
import sys
from typing import Any, TextIO


LOGGER_NAME = "albedo_novels"
DEFAULT_LOG_LEVEL = logging.INFO
LOCAL_LOG_FORMAT = "%(levelname)s:     %(name)s - %(message)s"
_HANDLER_MARKER = "_albedo_novels_handler"
_CONFIGURED = False


class JsonFormatter(logging.Formatter):
    """Format log records as one JSON object per line for CloudWatch Insights."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        for field in ("event", "method", "path", "status_code", "duration_ms", "request_id"):
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def configured_log_level(environment: Mapping[str, str] | None = None) -> int:
    """Return the level named by ``LOG_LEVEL``; unset, blank, or unknown names mean INFO."""
    values = os.environ if environment is None else environment
    name = values.get("LOG_LEVEL", "").strip().upper()
    level = logging.getLevelName(name) if name else DEFAULT_LOG_LEVEL
    return level if isinstance(level, int) else DEFAULT_LOG_LEVEL


def configure_logging() -> logging.Logger:
    """Configure a process-wide JSON logger once per warm Lambda runtime."""
    global _CONFIGURED
    logger = logging.getLogger(LOGGER_NAME)
    if not _CONFIGURED:
        _install_handler(logging.StreamHandler(sys.stdout), JsonFormatter())
        _CONFIGURED = True
    return logger


def configure_local_logging(stream: TextIO | None = None) -> logging.Logger:
    """Configure plain-text application logging for the local server.

    Writes to ``stream`` (standard error by default, like Uvicorn). Calling it
    again replaces the handler it installed earlier instead of adding another.
    """
    return _install_handler(
        logging.StreamHandler(sys.stderr if stream is None else stream),
        logging.Formatter(LOCAL_LOG_FORMAT),
    )


def _install_handler(handler: logging.Handler, formatter: logging.Formatter) -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    for existing in list(logger.handlers):
        if getattr(existing, _HANDLER_MARKER, False):
            logger.removeHandler(existing)
    handler.setFormatter(formatter)
    setattr(handler, _HANDLER_MARKER, True)
    logger.addHandler(handler)
    logger.setLevel(configured_log_level())
    logger.propagate = False
    return logger
