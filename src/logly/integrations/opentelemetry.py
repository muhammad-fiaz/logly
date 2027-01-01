"""OpenTelemetry integration for Logly.

Provides ``OTelLogSink`` that exports log records to OpenTelemetry collectors.

Requires ``opentelemetry-api`` and ``opentelemetry-sdk``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[opentelemetry]

    # Option 2: pip
    pip install "logly[opentelemetry]"

    # Option 3: uv without extras
    uv add opentelemetry-api opentelemetry-sdk

    # Option 4: pip without extras
    pip install opentelemetry-api opentelemetry-sdk
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_IMPORT_MSG = (  # pragma: no cover
    "opentelemetry-api and opentelemetry-sdk are required.\n"
    "Install with one of:\n"
    "  uv add logly[opentelemetry]       # recommended\n"
    "  pip install logly[opentelemetry]\n"
    "  uv add opentelemetry-api opentelemetry-sdk\n"
    "  pip install opentelemetry-api opentelemetry-sdk"
)  # pragma: no cover

__all__ = ["OTelLogSink"]


class OTelLogSink:
    """Send log records to OpenTelemetry log collector.

    Usage::

        from logly import logger
        from logly.integrations.opentelemetry import OTelLogSink

        logger.add(OTelLogSink(service_name="my-service"), level="INFO")

    Args:
        service_name: Service name for the OTel resource.
        endpoint: OTLP endpoint URL (default: ``http://localhost:4318``).
        protocol: Export protocol, ``"http"`` or ``"grpc"``.
    """

    def __init__(
        self,
        service_name: str = "logly",
        endpoint: str = "http://localhost:4318",
        protocol: str = "http",
    ) -> None:
        """Initialize the OpenTelemetry sink.

        Args:
            service_name: Service name for the OTel resource.
            endpoint: OTLP endpoint URL.
            protocol: Export protocol, ``"http"`` or ``"grpc"``.

        Raises:
            ImportError: If OpenTelemetry packages are not installed.
        """
        try:
            from opentelemetry.sdk._logs import (
                LoggerProvider as SDKLoggerProvider,  # pragma: no cover
            )
            from opentelemetry.sdk.resources import SERVICE_NAME, Resource  # pragma: no cover
        except ImportError:
            raise ImportError(_IMPORT_MSG) from None  # pragma: no cover

        self._service_name = service_name
        self._endpoint = endpoint
        self._protocol = protocol

        resource = Resource.create({SERVICE_NAME: service_name})
        self._provider: Any = SDKLoggerProvider(resource=resource)
        self._attach_exporter(endpoint, protocol)
        self._otel_logger: Any = self._provider.get_logger(service_name)
        self._logly_close_on_remove = True

    def _attach_exporter(self, endpoint: str, protocol: str) -> None:
        """Attach an OTLP exporter and batch processor when installed."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        exporter: Any = None
        try:
            if protocol == "grpc":
                from opentelemetry.exporter.otlp.proto.grpc.log_exporter import (  # pragma: no cover
                    OTLPLogExporter as GrpcOTLPLogExporter,
                )

                exporter = GrpcOTLPLogExporter(endpoint=endpoint)
            else:
                target = endpoint.rstrip("/")
                if not target.endswith("/v1/logs"):
                    target = f"{target}/v1/logs"
                try:
                    from opentelemetry.exporter.otlp.proto.http.log_exporter import (  # pragma: no cover
                        OTLPLogExporter as HttpOTLPLogExporter,
                    )
                except ImportError:
                    from opentelemetry.exporter.otlp.proto.http._log_exporter import (  # pragma: no cover
                        OTLPLogExporter as HttpOTLPLogExporter,
                    )

                exporter = HttpOTLPLogExporter(endpoint=target)
        except ImportError:
            return
        except Exception as exc:
            report_error("OTelLogSink", exc)
            return

        if exporter is None or not hasattr(self._provider, "add_log_record_processor"):
            return
        try:
            from opentelemetry.sdk._logs.export import (  # pragma: no cover
                BatchLogRecordProcessor,
            )

            self._provider.add_log_record_processor(BatchLogRecordProcessor(exporter))
        except ImportError:
            pass
        except Exception as exc:
            report_error("OTelLogSink", exc)

    def _emit(self, message: str, record: Mapping[str, Any] | None = None) -> None:
        from logly.integrations._utils import (  # noqa: PLC0415
            level_from_record,
            priority_from_record,
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        clean = strip_ansi(message.rstrip("\n"))
        attributes: dict[str, Any] = {}
        if record is not None:
            level_name = level_from_record(record, clean)
            severity = self._severity_for_level(
                level_name, priority_from_record(record, level_name)
            )
            extra = record.get("extra")
            if isinstance(extra, Mapping):
                attributes.update({str(k): str(v) for k, v in extra.items()})
            exc_text = record.get("exception")
            if exc_text:
                attributes["exception.message"] = str(exc_text)
        else:
            severity = self._resolve_severity(clean)
        try:
            with suppress_logly_recursion():
                if attributes:
                    self._otel_logger.emit(
                        severity_number=severity, body=clean, attributes=attributes
                    )
                else:
                    self._otel_logger.emit(severity_number=severity, body=clean)
        except Exception as exc:
            report_error("OTelLogSink", exc)

    def write(self, message: str) -> None:
        """Forward one rendered message to the OTel logger."""
        self._emit(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Forward one Logly record to the OTel logger using its real level."""
        self._emit(message, record=record)

    @staticmethod
    def _severity_for_level(level_name: str, priority: int) -> int:
        from logly.integrations._utils import canonical_from_priority  # noqa: PLC0415

        try:
            from opentelemetry._logs import SeverityNumber  # pragma: no cover
        except (ImportError, AttributeError):
            return 9

        bucket = {
            "TRACE": "TRACE",
            "DEBUG": "DEBUG",
            "INFO": "INFO",
            "NOTICE": "INFO",
            "SUCCESS": "INFO",
            "AUDIT": "INFO",
            "WARNING": "WARNING",
            "ERROR": "ERROR",
            "FAIL": "ERROR",
            "CRITICAL": "CRITICAL",
            "FATAL": "CRITICAL",
        }.get(level_name) or canonical_from_priority(priority)
        if bucket == "CRITICAL":
            return SeverityNumber.FATAL.value
        if bucket == "ERROR":
            return SeverityNumber.ERROR.value
        if bucket == "WARNING":
            return SeverityNumber.WARN.value
        if bucket == "TRACE":
            return SeverityNumber.TRACE.value
        if bucket == "DEBUG":
            return SeverityNumber.DEBUG.value
        return SeverityNumber.INFO.value

    @staticmethod
    def _resolve_severity(message: str) -> int:
        """Resolve OTel ``SeverityNumber`` from message content.

        Maps Logly levels to OTel severity integers:

        - ``TRACE`` -> 1 (TRACE)
        - ``DEBUG`` -> 5 (DEBUG)
        - ``INFO``, ``NOTICE``, ``SUCCESS`` -> 9 (INFO)
        - ``WARNING`` -> 13 (WARN)
        - ``ERROR``, ``FAIL`` -> 17 (ERROR)
        - ``CRITICAL``, ``FATAL`` -> 21 (FATAL)

        Args:
            message: The formatted log message string.

        Returns:
            OTel ``SeverityNumber`` integer value.
        """
        try:
            from opentelemetry._logs import SeverityNumber  # pragma: no cover
        except (ImportError, AttributeError):
            return 9

        from logly.integrations._utils import detect_canonical_level  # noqa: PLC0415

        canonical = detect_canonical_level(message)
        if canonical == "CRITICAL":
            return SeverityNumber.FATAL.value
        if canonical == "ERROR":
            return SeverityNumber.ERROR.value
        if canonical == "WARNING":
            return SeverityNumber.WARN.value
        if canonical == "TRACE":
            return SeverityNumber.TRACE.value
        if canonical == "DEBUG":
            return SeverityNumber.DEBUG.value
        return SeverityNumber.INFO.value

    def flush(self) -> None:
        """Flush the OTel log provider."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            self._provider.force_flush()  # pragma: no cover
        except Exception as exc:
            report_error("OTelLogSink", exc)

    def close(self) -> None:
        """Shut down the OTel log provider."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            self._provider.shutdown()  # pragma: no cover
        except Exception as exc:
            report_error("OTelLogSink", exc)
