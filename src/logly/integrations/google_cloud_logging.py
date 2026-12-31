"""Google Cloud Logging integration for Logly.

Provides ``GoogleCloudLoggingSink`` that sends log entries to
Google Cloud Logging (formerly Stackdriver).

Requires ``google-cloud-logging``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[google-cloud-logging]

    # Option 2: pip
    pip install "logly[google-cloud-logging]"

    # Option 3: uv without extras
    uv add google-cloud-logging

    # Option 4: pip without extras
    pip install google-cloud-logging
"""

from __future__ import annotations

import importlib.util
from collections.abc import Mapping
from typing import Any

try:  # pragma: no cover
    _has_google_cloud_logging: bool = importlib.util.find_spec("google.cloud.logging") is not None
except (ModuleNotFoundError, ValueError):  # pragma: no cover
    _has_google_cloud_logging = False

_IMPORT_MSG = (  # pragma: no cover
    "google-cloud-logging is required for Logly Google Cloud Logging integration.\n"
    "Install with one of:\n"
    "  uv add logly[google-cloud-logging]       # recommended\n"
    "  pip install logly[google-cloud-logging]\n"
    "  uv add google-cloud-logging\n"
    "  pip install google-cloud-logging"
)  # pragma: no cover

__all__ = ["GoogleCloudLoggingSink"]


class GoogleCloudLoggingSink:
    """Send log entries to Google Cloud Logging.

    Usage::

        from logly import logger
        from logly.integrations.google_cloud_logging import GoogleCloudLoggingSink

        logger.add(
            GoogleCloudLoggingSink(
                project_id="my-project",
                log_name="my-app",
            ),
            level="WARNING",
        )

    Args:
        project_id: Google Cloud project ID.
        log_name: Name of the log to write to.
        resource: Optional ``google.cloud.logging.Resource`` object.
            If ``None``, a generic global resource is used.
        credentials: Optional ``google.auth.credentials.Credentials`` object.
            If ``None``, uses Application Default Credentials.

    Raises:
        ImportError: If ``google-cloud-logging`` is not installed.
    """

    def __init__(
        self,
        project_id: str = "",
        *,
        log_name: str = "logly",
        resource: Any = None,
        credentials: Any = None,
    ) -> None:
        """Initialize the Google Cloud Logging sink.

        Args:
            project_id: Google Cloud project ID.
            log_name: Name of the log to write to.
            resource: Optional ``google.cloud.logging.Resource`` object.
            credentials: Optional ``google.auth.credentials.Credentials`` object.

        Raises:
            ImportError: If ``google-cloud-logging`` is not installed.
        """
        if not _has_google_cloud_logging:  # pragma: no cover
            raise ImportError(_IMPORT_MSG)  # pragma: no cover

        from google.cloud.logging import Client as _GCLClient  # pragma: no cover

        client_kwargs: dict[str, Any] = {}
        if project_id:
            client_kwargs["project"] = project_id
        if credentials is not None:
            client_kwargs["credentials"] = credentials

        self._client = _GCLClient(**client_kwargs)
        self._log_name = log_name
        self._resource = resource
        self._gcl_logger = self._client.logger(log_name)

    def _emit(self, message: str, record: Mapping[str, Any] | None = None) -> None:
        from logly.integrations._utils import (  # noqa: PLC0415
            canonical_from_priority,
            level_from_record,
            priority_from_record,
            strip_ansi,
        )

        msg = strip_ansi(message.rstrip("\n"))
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
        else:
            severity = self._detect_severity(msg)

        struct_data: dict[str, Any] = {
            "message": msg,
        }

        self._gcl_logger.log_struct(  # pragma: no cover
            struct_data,
            severity=severity,
        )

    def write(self, message: str) -> None:
        """Send one log entry to Google Cloud Logging.

        Args:
            message: The formatted log message to send.
        """
        self._emit(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Send one Logly record to Google Cloud Logging using its real level."""
        self._emit(message, record=record)

    @staticmethod
    def _detect_severity(message: str) -> str:
        """Detect log severity from message content.

        Args:
            message: The log message string.

        Returns:
            Google Cloud Logging severity string.
        """
        from logly.integrations._utils import detect_canonical_level  # noqa: PLC0415

        canonical = detect_canonical_level(message)
        if canonical in ("NOTICE", "SUCCESS"):
            return "INFO"
        if canonical == "TRACE":
            return "DEBUG"
        return canonical

    def flush(self) -> None:
        """No-op for Google Cloud Logging sink."""

    def close(self) -> None:
        """Close the underlying client."""
        try:
            self._client.close()  # pragma: no cover
        except Exception:
            pass
