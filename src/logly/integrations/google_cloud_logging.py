"""Google Cloud Logging integration for Logly.

Provides ``GoogleCloudLoggingSink`` that sends log entries to
Google Cloud Logging (formerly Stackdriver).

Requires ``google-cloud-logging``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[gcloud]

    # Option 2: pip
    pip install "logly[gcloud]"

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
    "  uv add logly[gcloud]       # recommended\n"
    "  pip install logly[gcloud]\n"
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
        struct_data: dict[str, Any] = {"message": msg}
        if record is not None:
            level_name = level_from_record(record, msg)
            extra = record.get("extra")
            if isinstance(extra, Mapping):
                for k, v in extra.items():
                    if k != "message":
                        struct_data[str(k)] = v
            exc_text = record.get("exception")
            if exc_text:
                struct_data["exception"] = str(exc_text)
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

        call_kwargs: dict[str, Any] = {"severity": severity}
        resource = getattr(self, "_resource", None)
        if resource is not None:
            call_kwargs["resource"] = resource

        try:
            with suppress_logly_recursion():
                self._gcl_logger.log_struct(struct_data, **call_kwargs)  # pragma: no cover
        except Exception as exc:
            report_error("GoogleCloudLoggingSink", exc)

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
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            self._client.close()  # pragma: no cover
        except Exception as exc:
            report_error("GoogleCloudLoggingSink", exc)
