"""PropagateHandler - bridges Logly messages back to stdlib logging.

Use this when you want Logly's logger to forward messages to Python's
standard ``logging`` module, for example to feed into existing monitoring
or log aggregation tools that hook into stdlib logging.

Install with::

    # Option 1: uv (recommended)
    uv add logly

    # Option 2: pip
    pip install logly
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

__all__ = ["PropagateHandler"]


class PropagateHandler(logging.Handler):
    """A ``logging.Handler`` that routes Logly records into stdlib logging.

    This handler acts as a bridge from Logly to Python's standard logging
    system. It implements the ``write()`` interface expected by Logly's
    sink API, so it can be added via ``logger.add()``.

    Usage::

        from logly import logger
        from logly.integrations.propagate import PropagateHandler

        logger.add(PropagateHandler(), format="{message}")

    Any message logged through Logly will be emitted via the root logger
    (or the logger specified by ``name``).

    Args:
        name: Name of the stdlib logger to emit to (default ``"logly"``).
        level: Logging level threshold (default ``NOTSET``).
    """

    def __init__(self, name: str = "logly", level: int = logging.NOTSET) -> None:
        """Initialize the propagate handler.

        Args:
            name: Name of the stdlib logger to emit to.
            level: Logging level threshold.
        """
        super().__init__(level=level)
        self._logger = logging.getLogger(name)

    def emit(self, record: logging.LogRecord) -> None:
        """Emit a stdlib log record (no-op, this is a destination, not a source).

        Args:
            record: The log record (unused).
        """

    def _emit_line(self, message: str, record: Mapping[str, Any] | None = None) -> None:
        from logly.integrations._utils import (  # noqa: PLC0415
            canonical_from_priority,
            level_from_record,
            priority_from_record,
        )

        level_name = level_from_record(record, message)
        canonical_map: dict[str, int] = {
            "TRACE": logging.DEBUG,
            "DEBUG": logging.DEBUG,
            "INFO": logging.INFO,
            "NOTICE": logging.INFO,
            "SUCCESS": logging.INFO,
            "AUDIT": logging.INFO,
            "WARNING": logging.WARNING,
            "ERROR": logging.ERROR,
            "FAIL": logging.ERROR,
            "CRITICAL": logging.CRITICAL,
            "FATAL": logging.CRITICAL,
        }
        level = canonical_map.get(level_name)
        if level is None:
            bucket = canonical_from_priority(priority_from_record(record, level_name))
            level = canonical_map.get(bucket, logging.INFO)

        self._logger.log(level, message.rstrip())

    def write(self, message: str) -> None:
        """Write a formatted Logly message to stdlib logging."""
        self._emit_line(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Write a Logly record to stdlib logging using its real level."""
        self._emit_line(message, record=record)

    def flush(self) -> None:
        """Flush is a no-op for stdlib logging."""
