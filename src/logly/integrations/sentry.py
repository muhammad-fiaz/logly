"""Sentry integration for Logly.

Provides ``SentrySink`` that captures error events to Sentry.

Requires ``sentry-sdk``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[sentry]

    # Option 2: pip
    pip install "logly[sentry]"

    # Option 3: uv without extras
    uv add sentry-sdk

    # Option 4: pip without extras
    pip install sentry-sdk
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    pass

_IMPORT_MSG = (  # pragma: no cover
    "sentry-sdk is required for Logly Sentry integration.\n"
    "Install with one of:\n"
    "  uv add logly[sentry]       # recommended\n"
    "  pip install logly[sentry]\n"
    "  uv add sentry-sdk\n"
    "  pip install sentry-sdk"
)  # pragma: no cover

__all__ = ["SentrySink"]

_LoglyLevel = Literal[
    "TRACE",
    "DEBUG",
    "INFO",
    "NOTICE",
    "SUCCESS",
    "WARNING",
    "ERROR",
    "FAIL",
    "CRITICAL",
    "FATAL",
    "AUDIT",
]
_SentryLevel = Literal["debug", "info", "warning", "error", "fatal"]

_SENTRY_LEVEL_MAP: dict[str, _SentryLevel] = {
    "TRACE": "debug",
    "DEBUG": "debug",
    "INFO": "info",
    "NOTICE": "info",
    "SUCCESS": "info",
    "WARNING": "warning",
    "ERROR": "error",
    "FAIL": "error",
    "CRITICAL": "fatal",
    "FATAL": "fatal",
    "AUDIT": "info",
}


class SentrySink:
    """Forward error-level logs to Sentry.

    Only messages at WARNING level and above are sent as Sentry events.

    Usage::

        from logly import logger
        from logly.integrations.sentry import SentrySink

        logger.add(SentrySink(dsn="https://...@sentry.io/..."), level="WARNING")

    Args:
        dsn: Sentry DSN. If ``None``, uses ``sentry_sdk.init()`` defaults.
        environment: Sentry environment tag.
        release: Sentry release tag.
        level: Minimum Logly level to forward (default: ``"WARNING"``).
    """

    def __init__(
        self,
        dsn: str | None = None,
        *,
        environment: str | None = None,
        release: str | None = None,
        level: _LoglyLevel = "WARNING",
    ) -> None:
        """Initialize the Sentry sink.

        Args:
            dsn: Sentry DSN. If ``None``, uses ``sentry_sdk.init()`` defaults.
            environment: Sentry environment tag.
            release: Sentry release tag.
            level: Minimum Logly level to forward.

        Raises:
            ImportError: If ``sentry-sdk`` is not installed.
        """
        try:
            import sentry_sdk  # pragma: no cover
        except ImportError:
            raise ImportError(_IMPORT_MSG) from None  # pragma: no cover

        self._level = level.upper()
        init_kwargs: dict[str, Any] = {}
        if dsn:
            init_kwargs["dsn"] = dsn
        if environment:
            init_kwargs["environment"] = environment
        if release:
            init_kwargs["release"] = release

        sentry_sdk.init(**init_kwargs)  # pragma: no cover

    def _emit(self, message: str, record: Mapping[str, Any] | None = None) -> None:
        try:
            import sentry_sdk  # noqa: PLC0415  # pragma: no cover
        except ImportError:
            return

        from logly.integrations._utils import (  # noqa: PLC0415
            canonical_from_priority,
            detect_canonical_level,
            level_from_record,
            priority_from_record,
            strip_ansi,
        )

        msg = strip_ansi(message.rstrip("\n"))
        if record is not None:
            level_name = level_from_record(record, msg)
            detected_level: _SentryLevel = _SENTRY_LEVEL_MAP.get(
                level_name
            ) or _SENTRY_LEVEL_MAP.get(
                canonical_from_priority(priority_from_record(record, level_name)),
                "info",
            )
        else:
            detected_level = _SENTRY_LEVEL_MAP.get(detect_canonical_level(msg), "info")

        level_order: dict[str, int] = {"debug": 0, "info": 1, "warning": 2, "error": 3, "fatal": 4}
        threshold = level_order.get(_SENTRY_LEVEL_MAP.get(self._level, "warning"), 2)
        if level_order.get(detected_level, 1) < threshold:
            return

        with sentry_sdk.new_scope() as scope:
            scope.set_level(detected_level)
            sentry_sdk.capture_message(msg, level=detected_level)  # pragma: no cover

    def write(self, message: str) -> None:
        """Capture one log message as a Sentry event."""
        self._emit(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Capture one Logly record as a Sentry event using its real level."""
        self._emit(message, record=record)

    def flush(self) -> None:
        """Flush Sentry transport."""
        try:
            import sentry_sdk  # pragma: no cover

            sentry_sdk.flush()  # pragma: no cover
        except ImportError:
            pass

    def close(self) -> None:
        """Close Sentry client."""
        self.flush()
