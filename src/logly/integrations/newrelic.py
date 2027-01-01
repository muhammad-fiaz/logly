"""New Relic integration for Logly.

Provides ``NewRelicSink`` that sends log records to New Relic
via the ``newrelic.agent`` API.

Requires ``newrelic``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[newrelic]

    # Option 2: pip
    pip install "logly[newrelic]"

    # Option 3: uv without extras
    uv add newrelic

    # Option 4: pip without extras
    pip install newrelic
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Mapping
from typing import Any

_IMPORT_MSG = (  # pragma: no cover
    "newrelic is required for Logly New Relic integration.\n"
    "Install with one of:\n"
    "  uv add logly[newrelic]       # recommended\n"
    "  pip install logly[newrelic]\n"
    "  uv add newrelic\n"
    "  pip install newrelic"
)  # pragma: no cover

__all__ = ["NewRelicSink"]


class NewRelicSink:
    """Send log entries to New Relic via the agent API.

    Usage::

        from logly import logger
        from logly.integrations.newrelic import NewRelicSink

        logger.add(
            NewRelicSink(
                license_key="your-license-key",
                app_name="My Application",
            ),
            level="WARNING",
        )

    Args:
        license_key: New Relic license key. If ``None``, relies on
            ``NEW_RELIC_LICENSE_KEY`` environment variable.
        app_name: Application name in New Relic. If ``None``, relies on
            ``NEW_RELIC_APP_NAME`` environment variable.

    Raises:
        ImportError: If ``newrelic`` is not installed.
    """

    def __init__(
        self,
        *,
        license_key: str | None = None,
        app_name: str | None = None,
    ) -> None:
        """Initialize the New Relic sink.

        Args:
            license_key: New Relic license key.
            app_name: Application name in New Relic.

        Raises:
            ImportError: If ``newrelic`` is not installed.
        """
        if importlib.util.find_spec("newrelic") is None:  # pragma: no cover
            raise ImportError(_IMPORT_MSG)  # pragma: no cover

        import newrelic.agent  # pragma: no cover

        # newrelic.agent.initialize() only accepts config-file-style
        # options, so credentials are passed via the documented
        # environment variables instead of keyword arguments.
        if license_key:
            os.environ["NEW_RELIC_LICENSE_KEY"] = license_key
        if app_name:
            os.environ["NEW_RELIC_APP_NAME"] = app_name

        newrelic.agent.initialize()  # pragma: no cover

        self._license_key = license_key
        self._application = newrelic.agent.application()  # pragma: no cover

    def _emit(self, message: str, record: Mapping[str, Any] | None = None) -> None:
        import datetime  # noqa: PLC0415

        import newrelic.agent  # noqa: PLC0415  # pragma: no cover

        from logly.integrations._utils import (  # noqa: PLC0415
            canonical_from_priority,
            level_from_record,
            priority_from_record,
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        msg = strip_ansi(message.rstrip("\n"))
        call_kwargs: dict[str, Any] = {"application": self._application}
        if record is not None:
            level_name = level_from_record(record, msg)
            if level_name in ("NOTICE", "SUCCESS", "AUDIT"):
                severity = "INFO"
            elif level_name == "TRACE":
                severity = "DEBUG"
            elif level_name in ("DEBUG", "INFO", "WARNING", "ERROR", "FAIL", "CRITICAL", "FATAL"):
                severity = level_name
            else:
                bucket = canonical_from_priority(priority_from_record(record, level_name))
                severity = "DEBUG" if bucket == "TRACE" else bucket
            extra = record.get("extra")
            if isinstance(extra, Mapping) and extra:
                call_kwargs["attributes"] = {str(k): str(v) for k, v in extra.items()}
            ts = record.get("time")
            if isinstance(ts, datetime.datetime):
                call_kwargs["timestamp"] = ts.timestamp()
            elif isinstance(ts, (int, float)) and not isinstance(ts, bool):
                call_kwargs["timestamp"] = float(ts)
        else:
            severity = self._detect_severity(msg)

        try:
            with suppress_logly_recursion():
                newrelic.agent.record_log_event(  # pragma: no cover
                    msg,
                    level=severity,
                    **call_kwargs,
                )
        except Exception as exc:
            err_msg = str(exc)
            license_key = getattr(self, "_license_key", None)
            if license_key:
                err_msg = err_msg.replace(license_key, "***")
            report_error("NewRelicSink", RuntimeError(err_msg))

    def write(self, message: str) -> None:
        """Send one log entry to New Relic.

        Args:
            message: The formatted log message to send.
        """
        self._emit(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Send one Logly record to New Relic using its real level."""
        self._emit(message, record=record)

    @staticmethod
    def _detect_severity(message: str) -> str:
        """Detect log severity from message content.

        Args:
            message: The log message string.

        Returns:
            New Relic severity string.
        """
        from logly.integrations._utils import detect_canonical_level  # noqa: PLC0415

        canonical = detect_canonical_level(message)
        if canonical in ("NOTICE", "SUCCESS"):
            return "INFO"
        if canonical == "TRACE":
            return "DEBUG"
        return canonical

    def flush(self) -> None:
        """No-op for New Relic sink."""

    def close(self) -> None:
        """No-op for New Relic sink."""
