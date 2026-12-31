"""Azure Monitor / Application Insights integration for Logly.

Provides ``AzureMonitorSink`` that sends log entries to Azure Monitor
via OpenTelemetry.

Requires ``opentelemetry-api`` and ``azure-monitor-opentelemetry``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[azure]

    # Option 2: pip
    pip install "logly[azure]"

    # Option 3: uv without extras
    uv add opentelemetry-api azure-monitor-opentelemetry

    # Option 4: pip without extras
    pip install opentelemetry-api azure-monitor-opentelemetry
"""

from __future__ import annotations

import importlib.util
from collections.abc import Mapping
from typing import Any

try:  # pragma: no cover
    _has_otel: bool = importlib.util.find_spec("opentelemetry") is not None
except (ModuleNotFoundError, ValueError):  # pragma: no cover
    _has_otel = False
try:  # pragma: no cover
    _has_azure_monitor = importlib.util.find_spec("azure.monitor") is not None
except (ModuleNotFoundError, ValueError):  # pragma: no cover
    _has_azure_monitor = False

_IMPORT_MSG = (  # pragma: no cover
    "opentelemetry-api and azure-monitor-opentelemetry "
    "are required for Logly Azure Monitor integration.\n"
    "Install with one of:\n"
    "  uv add logly[azure]       # recommended\n"
    "  pip install logly[azure]\n"
    "  uv add opentelemetry-api azure-monitor-opentelemetry\n"
    "  pip install opentelemetry-api azure-monitor-opentelemetry"
)  # pragma: no cover

__all__ = ["AzureMonitorSink"]


class AzureMonitorSink:
    """Send log entries to Azure Monitor via OpenTelemetry.

    Usage::

        from logly import logger
        from logly.integrations.azure_monitor import AzureMonitorSink

        logger.add(
            AzureMonitorSink(
                connection_string="InstrumentationKey=...;IngestionEndpoint=...",
            ),
            level="WARNING",
        )

    Args:
        connection_string: Azure Monitor connection string. If ``None``,
            ``instrumentation_key`` must be provided.
        instrumentation_key: Application Insights instrumentation key.
            Ignored if ``connection_string`` is provided.

    Raises:
        ImportError: If required packages are not installed.
    """

    def __init__(
        self,
        *,
        connection_string: str | None = None,
        instrumentation_key: str | None = None,
    ) -> None:
        """Initialize the Azure Monitor sink.

        Args:
            connection_string: Azure Monitor connection string.
            instrumentation_key: Application Insights instrumentation key.

        Raises:
            ImportError: If required packages are not installed.
        """
        if not _has_otel or not _has_azure_monitor:  # pragma: no cover
            raise ImportError(_IMPORT_MSG)  # pragma: no cover

        from azure.monitor.opentelemetry import configure_azure_monitor  # pragma: no cover

        kwargs: dict[str, Any] = {}
        if connection_string:
            kwargs["connection_string"] = connection_string
        elif instrumentation_key:
            kwargs["instrumentation_key"] = instrumentation_key

        configure_azure_monitor(**kwargs)  # pragma: no cover

        from opentelemetry._logs import get_logger_provider  # pragma: no cover

        self._provider: Any = get_logger_provider()
        self._logger: Any = self._provider.get_logger("logly.azure_monitor")
        self._logly_close_on_remove = True

    def _emit(self, message: str, record: Mapping[str, Any] | None = None) -> None:
        from logly.integrations._utils import (  # noqa: PLC0415
            canonical_from_priority,
            level_from_record,
            priority_from_record,
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        msg = strip_ansi(message.rstrip("\n"))
        attributes: dict[str, Any] = {}
        if record is not None:
            level_name = level_from_record(record, msg)
            extra = record.get("extra")
            if isinstance(extra, Mapping):
                attributes.update({str(k): str(v) for k, v in extra.items()})
            exc_text = record.get("exception")
            if exc_text:
                attributes["exception.message"] = str(exc_text)
            bucket = {
                "TRACE": "TRACE",
                "DEBUG": "TRACE",
                "INFO": "INFO",
                "NOTICE": "INFO",
                "SUCCESS": "INFO",
                "AUDIT": "INFO",
                "WARNING": "WARN",
                "ERROR": "ERROR",
                "FAIL": "ERROR",
                "CRITICAL": "FATAL",
                "FATAL": "FATAL",
            }.get(level_name)
            if bucket is None:
                c = canonical_from_priority(priority_from_record(record, level_name))
                bucket = {
                    "CRITICAL": "FATAL",
                    "ERROR": "ERROR",
                    "WARNING": "WARN",
                    "TRACE": "TRACE",
                    "DEBUG": "TRACE",
                }.get(c, "INFO")
            severity = bucket
        else:
            severity = self._detect_severity(msg)

        try:
            from opentelemetry._logs import SeverityNumber

            severity_number = getattr(SeverityNumber, severity, SeverityNumber.INFO)
        except (ImportError, AttributeError):
            severity_number = 9  # INFO

        try:
            with suppress_logly_recursion():
                self._logger.emit(
                    severity_number=severity_number,
                    body=msg,
                    attributes=attributes,
                )
        except Exception as exc:
            report_error("AzureMonitorSink", exc)

    def write(self, message: str) -> None:
        """Send one log entry to Azure Monitor.

        Args:
            message: The formatted log message to send.
        """
        self._emit(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Send one Logly record to Azure Monitor using its real level."""
        self._emit(message, record=record)

    @staticmethod
    def _detect_severity(message: str) -> str:
        """Detect log severity from message content.

        Maps Logly levels to OTel ``SeverityNumber`` attribute names:

        - ``TRACE``, ``DEBUG`` -> ``TRACE``
        - ``INFO``, ``NOTICE``, ``SUCCESS`` -> ``INFO``
        - ``WARNING`` -> ``WARN``
        - ``ERROR``, ``FAIL`` -> ``ERROR``
        - ``CRITICAL``, ``FATAL`` -> ``FATAL``

        Args:
            message: The log message string.

        Returns:
            OTel ``SeverityNumber`` attribute name.
        """
        from logly.integrations._utils import detect_canonical_level  # noqa: PLC0415

        canonical = detect_canonical_level(message)
        if canonical == "CRITICAL":
            return "FATAL"
        if canonical == "ERROR":
            return "ERROR"
        if canonical == "WARNING":
            return "WARN"
        if canonical in ("NOTICE", "SUCCESS", "INFO"):
            return "INFO"
        return "TRACE"

    def flush(self) -> None:
        """Flush pending log records."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            if hasattr(self._provider, "force_flush"):
                self._provider.force_flush()  # pragma: no cover
        except Exception as exc:
            report_error("AzureMonitorSink", exc)

    def close(self) -> None:
        """Shut down the logger provider."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            if hasattr(self._provider, "shutdown"):
                self._provider.shutdown()  # pragma: no cover
        except Exception as exc:
            report_error("AzureMonitorSink", exc)
