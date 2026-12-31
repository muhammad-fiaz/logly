"""Regression tests for cloud and observability integration fixes."""

from __future__ import annotations

import datetime
import sys
import types
from typing import Any, Literal
from unittest.mock import MagicMock, patch

import pytest


def test_azure_monitor_uses_global_logger_provider_and_reports_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    global_provider = MagicMock()
    global_logger = MagicMock()
    global_provider.get_logger.return_value = global_logger
    global_provider.force_flush.side_effect = RuntimeError("flush boom")

    bare_provider_cls = MagicMock()

    mods: dict[str, Any] = {
        "azure": types.SimpleNamespace(),
        "azure.monitor": types.SimpleNamespace(),
        "azure.monitor.opentelemetry": types.SimpleNamespace(
            configure_azure_monitor=lambda **_kw: None
        ),
        "opentelemetry": types.SimpleNamespace(),
        "opentelemetry._logs": types.SimpleNamespace(
            SeverityNumber=types.SimpleNamespace(INFO=9, WARN=13, ERROR=17, FATAL=21, TRACE=1),
            get_logger_provider=lambda: global_provider,
        ),
        "opentelemetry.sdk": types.SimpleNamespace(),
        "opentelemetry.sdk._logs": types.SimpleNamespace(LoggerProvider=bare_provider_cls),
    }
    from logly.integrations import azure_monitor as az_mod

    with (
        patch.object(az_mod, "_has_otel", True),
        patch.object(az_mod, "_has_azure_monitor", True),
        patch.dict(sys.modules, mods),
    ):
        sink = az_mod.AzureMonitorSink(connection_string="InstrumentationKey=test")
        bare_provider_cls.assert_not_called()
        assert sink._provider is global_provider
        sink.flush()
    assert "AzureMonitorSink" in capsys.readouterr().err


def test_opentelemetry_attaches_otlp_http_exporter_and_attributes() -> None:
    created_exporters: list[dict[str, Any]] = []
    processors: list[Any] = []
    emitted: list[dict[str, Any]] = []

    class _Exporter:
        def __init__(self, **kw: Any) -> None:
            created_exporters.append(kw)

    class _Processor:
        def __init__(self, exporter: Any) -> None:
            self.exporter = exporter

    class _OTelLogger:
        def emit(self, **kw: Any) -> None:
            emitted.append(kw)

    class _Provider:
        def __init__(self, **_kw: Any) -> None:
            pass

        def add_log_record_processor(self, proc: Any) -> None:
            processors.append(proc)

        def get_logger(self, _name: str) -> _OTelLogger:
            return _OTelLogger()

        def force_flush(self) -> None:
            pass

        def shutdown(self) -> None:
            pass

    class _Resource:
        @staticmethod
        def create(_attrs: dict[str, Any]) -> object:
            return object()

    mods: dict[str, Any] = {
        "opentelemetry": types.SimpleNamespace(),
        "opentelemetry._logs": types.SimpleNamespace(
            SeverityNumber=types.SimpleNamespace(
                TRACE=types.SimpleNamespace(value=1),
                DEBUG=types.SimpleNamespace(value=5),
                INFO=types.SimpleNamespace(value=9),
                WARN=types.SimpleNamespace(value=13),
                ERROR=types.SimpleNamespace(value=17),
                FATAL=types.SimpleNamespace(value=21),
            )
        ),
        "opentelemetry.sdk": types.SimpleNamespace(),
        "opentelemetry.sdk._logs": types.SimpleNamespace(LoggerProvider=_Provider),
        "opentelemetry.sdk._logs.export": types.SimpleNamespace(BatchLogRecordProcessor=_Processor),
        "opentelemetry.sdk.resources": types.SimpleNamespace(
            SERVICE_NAME="service.name",
            Resource=_Resource,
        ),
        "opentelemetry.exporter": types.SimpleNamespace(),
        "opentelemetry.exporter.otlp": types.SimpleNamespace(),
        "opentelemetry.exporter.otlp.proto": types.SimpleNamespace(),
        "opentelemetry.exporter.otlp.proto.http": types.SimpleNamespace(),
        "opentelemetry.exporter.otlp.proto.http.log_exporter": types.SimpleNamespace(
            OTLPLogExporter=_Exporter
        ),
    }
    with patch.dict(sys.modules, mods):
        from logly.integrations.opentelemetry import OTelLogSink

        sink = OTelLogSink(service_name="svc", endpoint="http://127.0.0.1:4318", protocol="http")
        sink.write_record("hello", {"level": "INFO", "extra": {"req": "r1"}})

    assert len(created_exporters) == 1
    assert created_exporters[0]["endpoint"] == "http://127.0.0.1:4318/v1/logs"
    assert len(processors) == 1
    assert emitted[0]["attributes"] == {"req": "r1"}


def test_cloudwatch_sorts_events_closes_client_and_reports_errors(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from logly.integrations.aws_cloudwatch import CloudWatchSink

    mock_boto3 = MagicMock()
    mock_client = MagicMock()
    mock_client.exceptions.ResourceAlreadyExistsException = RuntimeError
    mock_boto3.client.return_value = mock_client

    with (
        patch("importlib.util.find_spec", return_value=MagicMock()),
        patch.dict(sys.modules, {"boto3": mock_boto3}),
    ):
        sink = CloudWatchSink(log_group="g", log_stream="s")
        sink._buffer = [
            {"timestamp": 300, "message": "third"},
            {"timestamp": 100, "message": "first"},
            {"timestamp": 200, "message": "second"},
        ]
        sink.flush()
        sent = mock_client.put_log_events.call_args.kwargs["logEvents"]
        assert [e["timestamp"] for e in sent] == [100, 200, 300]

        mock_client.put_log_events.side_effect = RuntimeError("throttled")
        sink._buffer = [{"timestamp": 400, "message": "fourth"}]
        sink.flush()
        assert "CloudWatchSink" in capsys.readouterr().err

        sink.close()
        mock_client.close.assert_called_once()


def test_google_cloud_logging_passes_resource_and_reports_close_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured: list[dict[str, Any]] = []

    class _GCLLogger:
        def log_struct(self, data: dict[str, Any], **kw: Any) -> None:
            captured.append({"data": data, **kw})

    class _GCLClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def logger(self, _name: str) -> _GCLLogger:
            return _GCLLogger()

        def close(self) -> None:
            raise RuntimeError("close boom")

    fake_res = object()
    fake_gcl = types.SimpleNamespace(Client=_GCLClient)
    fake_cloud = types.SimpleNamespace(logging=fake_gcl)
    fake_google = types.SimpleNamespace(cloud=fake_cloud)

    from logly.integrations import google_cloud_logging as gcl_mod

    with (
        patch.object(gcl_mod, "_has_google_cloud_logging", True),
        patch.dict(
            sys.modules,
            {
                "google": fake_google,
                "google.cloud": fake_cloud,
                "google.cloud.logging": fake_gcl,
            },
        ),
    ):
        sink = gcl_mod.GoogleCloudLoggingSink(project_id="demo", resource=fake_res)
        sink.write_record("hi", {"level": "INFO", "extra": {"env": "prod"}})
        sink.close()

    assert captured[0]["resource"] is fake_res
    assert captured[0]["data"]["env"] == "prod"
    assert "GoogleCloudLoggingSink" in capsys.readouterr().err


def test_newrelic_forwards_attributes_and_timestamp() -> None:
    calls: list[dict[str, Any]] = []
    fake_agent = types.SimpleNamespace(
        initialize=lambda *a, **kw: None,
        application=lambda: object(),
        record_log_event=lambda msg, **kw: calls.append({"msg": msg, **kw}),
    )
    fake_nr = types.SimpleNamespace(agent=fake_agent)
    ts = datetime.datetime(2027, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)

    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.dict(sys.modules, {"newrelic": fake_nr, "newrelic.agent": fake_agent}),
    ):
        from logly.integrations.newrelic import NewRelicSink

        sink = NewRelicSink()
        sink.write_record("hello", {"level": "INFO", "time": ts, "extra": {"k": "v"}})

    assert calls[0]["attributes"] == {"k": "v"}
    assert calls[0]["timestamp"] == ts.timestamp()


def test_sentry_sets_extra_attributes_and_reports_flush_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    extras_seen: list[tuple[str, Any]] = []

    class _Scope:
        def __enter__(self) -> _Scope:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def set_level(self, _level: str) -> None:
            pass

        def set_extra(self, key: str, value: Any) -> None:
            extras_seen.append((key, value))

    def _fail_flush() -> None:
        raise RuntimeError("sentry flush boom")

    fake_sentry = types.SimpleNamespace(
        init=lambda **kw: None,
        new_scope=_Scope,
        capture_message=lambda _msg, level="info": None,
        flush=_fail_flush,
    )
    with patch.dict(sys.modules, {"sentry_sdk": fake_sentry}):
        from logly.integrations.sentry import SentrySink

        sink = SentrySink(level="INFO")
        sink.write_record("msg", {"level": "ERROR", "extra": {"user": "alice"}})
        sink.flush()

    assert ("user", "alice") in extras_seen
    assert "SentrySink" in capsys.readouterr().err
