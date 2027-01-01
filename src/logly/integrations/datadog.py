"""Datadog integration for Logly.

Provides ``DatadogSink`` that sends log records to Datadog
via the Logs API (HTTP).

No extra dependencies required - uses ``urllib.request`` from the
Python standard library.

Install with::

    # Option 1: uv (recommended)
    uv add logly

    # Option 2: pip
    pip install logly
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Mapping
from typing import Any

_SITE_RE = re.compile(r"^[A-Za-z0-9.-]+$")

__all__ = ["DatadogSink"]


class DatadogSink:
    """Send log entries to Datadog via the Logs API.

    Posts each log message as a JSON payload to the Datadog Logs API
    endpoint (``https://http-intake.logs.datadoghq.com/api/v2/logs``).

    Usage::

        from logly import logger
        from logly.integrations.datadog import DatadogSink

        logger.add(
            DatadogSink(
                api_key="your-datadog-api-key",
                service="my-service",
                tags=["env:production"],
            ),
            level="WARNING",
        )

    Args:
        api_key: Datadog API key.
        host: Hostname to attach to log entries.
        source: Source attribute (default: ``"python"``).
        service: Service name to attach to log entries.
        tags: List of tags to attach to log entries.
        site: Datadog site (default: ``"datadoghq.com"``).
        timeout: HTTP request timeout in seconds.

    Raises:
        ValueError: If ``api_key`` is empty or ``None``.
    """

    _DEFAULT_URL = "https://http-intake.logs.datadoghq.com/api/v2/logs"

    def __init__(
        self,
        api_key: str = "",
        *,
        host: str | None = None,
        source: str | None = None,
        service: str | None = None,
        tags: list[str] | None = None,
        site: str = "datadoghq.com",
        timeout: float = 5.0,
    ) -> None:
        """Initialize the Datadog sink.

        Args:
            api_key: Datadog API key.
            host: Hostname to attach to log entries.
            source: Source attribute (default: ``"python"``).
            service: Service name to attach to log entries.
            tags: List of tags to attach to log entries.
            site: Datadog site domain.
            timeout: HTTP request timeout in seconds.

        Raises:
            ValueError: If ``api_key`` is empty or ``None``.
        """
        if not api_key:
            raise ValueError("A Datadog API key is required for the Datadog handler.")
        if not site or not _SITE_RE.match(site):
            raise ValueError(f"Invalid Datadog site domain: {site!r}")
        self._api_key = api_key
        self._host = host
        self._source = source or "python"
        self._service = service
        self._tags = tags
        self._site = site
        self._timeout = timeout
        self._url = f"https://http-intake.logs.{site}/api/v2/logs"

    def _emit(self, message: str, record: Mapping[str, Any] | None = None) -> None:
        from logly.integrations._utils import (  # noqa: PLC0415
            level_from_record,
            priority_from_record,
            strip_ansi,
        )

        msg = strip_ansi(message.rstrip("\n"))
        if record is not None:
            level_name = level_from_record(record, msg)
            severity = self._map_level(level_name, priority_from_record(record, level_name))
        else:
            severity = self._detect_severity(msg)

        log_data: dict[str, Any] = {
            "message": msg,
            "status": severity,
            "ddsource": self._source,
        }
        if self._host:
            log_data["host"] = self._host
        if self._service:
            log_data["service"] = self._service
        if self._tags:
            log_data["ddtags"] = ",".join(self._tags)

        self._send_log(log_data)

    def write(self, message: str) -> None:
        """Send one log entry to Datadog.

        Args:
            message: The formatted log message to send.
        """
        self._emit(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Send one Logly record to Datadog using its real level."""
        self._emit(message, record=record)

    @staticmethod
    def _map_level(level_name: str, priority: int) -> str:
        from logly.integrations._utils import canonical_from_priority  # noqa: PLC0415

        mapping = {
            "TRACE": "debug",
            "DEBUG": "debug",
            "INFO": "info",
            "NOTICE": "info",
            "SUCCESS": "info",
            "AUDIT": "info",
            "WARNING": "warning",
            "ERROR": "error",
            "FAIL": "error",
            "CRITICAL": "critical",
            "FATAL": "critical",
        }
        if level_name in mapping:
            return mapping[level_name]
        return mapping.get(canonical_from_priority(priority), "info")

    def _detect_severity(self, message: str) -> str:
        """Detect log severity from message content.

        Args:
            message: The log message string.

        Returns:
            Datadog status string.
        """
        from logly.integrations._utils import detect_canonical_level  # noqa: PLC0415

        canonical = detect_canonical_level(message)
        if canonical == "CRITICAL":
            return "critical"
        if canonical == "ERROR":
            return "error"
        if canonical == "WARNING":
            return "warning"
        if canonical in ("DEBUG", "TRACE"):
            return "debug"
        return "info"

    def _send_log(self, log_data: dict[str, Any]) -> None:
        """Send a log entry to the Datadog Logs API.

        Args:
            log_data: Log payload dictionary.
        """
        from logly.integrations._utils import (  # noqa: PLC0415
            json_default,
            report_error,
            suppress_logly_recursion,
        )

        payload = json.dumps(log_data, default=json_default).encode("utf-8")
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "DD-API-KEY": self._api_key,
        }

        request = urllib.request.Request(
            self._url,
            data=payload,
            headers=headers,
            method="POST",
        )
        try:
            with (
                suppress_logly_recursion(),
                urllib.request.urlopen(
                    request, timeout=self._timeout
                ) as response,  # pragma: no cover
            ):
                response.read()
        except Exception as exc:
            err_msg = str(exc).replace(self._api_key, "***")
            report_error("DatadogSink", RuntimeError(err_msg))

    def flush(self) -> None:
        """No-op for Datadog sink."""

    def close(self) -> None:
        """No-op for Datadog sink."""
