"""Regression tests verifying integration sinks use the real record level."""

from __future__ import annotations

import json
import logging
import sys
import types
from typing import Any, Literal
from unittest.mock import MagicMock, patch

from logly import Logger
from logly.integrations.datadog import DatadogSink
from logly.integrations.graylog import GraylogSink
from logly.integrations.logstash import LogstashSink
from logly.integrations.propagate import PropagateHandler
from logly.integrations.seq import SeqSink

_AMBIGUOUS_CASES = [
    ("INFO", "0 errors"),
    ("INFO", "failover complete"),
    ("WARNING", "all success, no critical issues"),
]


def _run_sink(sink: object, level: str, message: str, *, enqueue: bool = False) -> None:
    lg = Logger()
    sid = lg.add(sink, level="TRACE", format="{message}", enqueue=enqueue)
    try:
        lg.log(level, message)
        lg.complete()
    finally:
        lg.remove(sid)


def test_propagate_uses_real_level_and_custom_level() -> None:
    seen: list[tuple[int, str, str]] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append((record.levelno, record.levelname, record.getMessage()))

    stdlib_logger = logging.getLogger("logly_real_level_prop")
    stdlib_logger.handlers = [_Capture()]
    stdlib_logger.setLevel(logging.DEBUG)
    stdlib_logger.propagate = False
    try:
        sink = PropagateHandler("logly_real_level_prop")
        for lvl, msg in _AMBIGUOUS_CASES:
            _run_sink(sink, lvl, msg)
        _run_sink(sink, "INFO", "queued 0 errors", enqueue=True)
    finally:
        stdlib_logger.handlers.clear()

    assert [row[0] for row in seen] == [
        logging.INFO,
        logging.INFO,
        logging.WARNING,
        logging.INFO,
    ]


def test_datadog_uses_real_level_and_custom_level() -> None:
    payloads: list[dict[str, Any]] = []

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def read(self) -> bytes:
            return b"{}"

    def _fake_urlopen(req: Any, timeout: float = 5.0) -> _Resp:
        payloads.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    lg = Logger()
    lg.level("DD_CUSTOM_WARN", no=42)
    sink = DatadogSink(api_key="test-key")
    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        for lvl, msg in _AMBIGUOUS_CASES:
            _run_sink(sink, lvl, msg)
        _run_sink(sink, "DD_CUSTOM_WARN", "custom msg")

    assert [p["status"] for p in payloads] == ["info", "info", "warning", "warning"]


def test_seq_uses_real_level_and_custom_level() -> None:
    payloads: list[dict[str, Any]] = []

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def read(self) -> bytes:
            return b"{}"

    def _fake_urlopen(req: Any, timeout: float = 5.0) -> _Resp:
        payloads.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    lg = Logger()
    lg.level("SEQ_CUSTOM_ERR", no=52)
    sink = SeqSink(server_url="http://127.0.0.1:5341")
    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        for lvl, msg in _AMBIGUOUS_CASES:
            _run_sink(sink, lvl, msg)
        _run_sink(sink, "SEQ_CUSTOM_ERR", "custom msg")

    assert [p["@l"] for p in payloads] == ["Information", "Information", "Warning", "Error"]


def test_graylog_uses_real_level() -> None:
    events: list[dict[str, Any]] = []
    fake_sock = MagicMock()
    fake_sock.sendto.side_effect = lambda data, _addr: events.append(
        json.loads(data.decode("utf-8"))
    )

    sink = GraylogSink(host="127.0.0.1", port=12201, protocol="udp", graylog_version="1.0")
    sink._socket = fake_sock
    lg = Logger()
    sid = lg.add(sink, level="TRACE", format="{message}")
    try:
        for lvl, msg in _AMBIGUOUS_CASES:
            lg.log(lvl, msg)
        lg.complete()
    finally:
        lg.remove(sid)

    assert [e["level"] for e in events] == [6, 6, 4]


def test_logstash_uses_real_level_and_custom_level() -> None:
    events: list[dict[str, Any]] = []
    fake_sock = MagicMock()
    fake_sock.sendto.side_effect = lambda data, _addr: events.append(
        json.loads(data.decode("utf-8"))
    )

    lg = Logger()
    lg.level("LS_CUSTOM", no=35)
    sink = LogstashSink(host="127.0.0.1", port=5959, protocol="udp")
    sink._socket = fake_sock
    sid = lg.add(sink, level="TRACE", format="{message}")
    try:
        for lvl, msg in _AMBIGUOUS_CASES:
            lg.log(lvl, msg)
        lg.log("LS_CUSTOM", "0 errors")
        lg.complete()
    finally:
        lg.remove(sid)

    assert [e["level"] for e in events] == ["INFO", "INFO", "WARNING", "LS_CUSTOM"]


def test_prometheus_uses_real_level_and_custom_level() -> None:
    labels_seen: list[str] = []

    class _Metric:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def labels(self, **kwargs: str) -> _Metric:
            labels_seen.append(kwargs["level"])
            return self

        def inc(self) -> None:
            pass

        def observe(self, _v: float) -> None:
            pass

        def set(self, _v: float) -> None:
            pass

    fake_prom = types.SimpleNamespace(Counter=_Metric, Gauge=_Metric, Histogram=_Metric)
    with patch.dict(sys.modules, {"prometheus_client": fake_prom}):
        from logly.integrations.prometheus import PrometheusLogSink

        lg = Logger()
        lg.level("PROM_CUSTOM", no=35)
        sink = PrometheusLogSink()
        for lvl, msg in _AMBIGUOUS_CASES:
            _run_sink(sink, lvl, msg)
        _run_sink(sink, "PROM_CUSTOM", "0 errors")

    assert labels_seen == ["INFO", "INFO", "WARNING", "PROM_CUSTOM"]


def test_sentry_uses_real_level_and_custom_level() -> None:
    captured: list[str] = []

    class _Scope:
        def __enter__(self) -> _Scope:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def set_level(self, _level: str) -> None:
            pass

    fake_sentry = types.SimpleNamespace(
        init=lambda **kw: None,
        new_scope=_Scope,
        capture_message=lambda _msg, level="info": captured.append(level),
        flush=lambda: None,
    )
    with patch.dict(sys.modules, {"sentry_sdk": fake_sentry}):
        from logly.integrations.sentry import SentrySink

        lg = Logger()
        lg.level("SENTRY_CUSTOM", no=55)
        sink = SentrySink(level="INFO")
        for lvl, msg in _AMBIGUOUS_CASES:
            _run_sink(sink, lvl, msg)
        _run_sink(sink, "SENTRY_CUSTOM", "0 errors")

    assert captured == ["info", "info", "warning", "error"]


def test_newrelic_uses_real_level() -> None:
    recorded: list[str] = []
    fake_agent = types.SimpleNamespace(
        initialize=lambda *a, **kw: None,
        application=lambda: object(),
        record_log_event=lambda _msg, level=None, **_kw: recorded.append(str(level)),
    )
    fake_nr = types.SimpleNamespace(agent=fake_agent)
    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.dict(sys.modules, {"newrelic": fake_nr, "newrelic.agent": fake_agent}),
    ):
        from logly.integrations.newrelic import NewRelicSink

        sink = NewRelicSink()
        for lvl, msg in _AMBIGUOUS_CASES:
            _run_sink(sink, lvl, msg)

    assert recorded == ["INFO", "INFO", "WARNING"]


def test_google_cloud_logging_uses_real_level() -> None:
    severities: list[str] = []

    class _GCLLogger:
        def log_struct(self, _data: dict[str, Any], severity: str = "INFO", **_kw: Any) -> None:
            severities.append(severity)

    class _GCLClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def logger(self, _name: str) -> _GCLLogger:
            return _GCLLogger()

        def close(self) -> None:
            pass

    fake_gcl = types.SimpleNamespace(Client=_GCLClient)
    fake_cloud = types.SimpleNamespace(logging=fake_gcl)
    fake_google = types.SimpleNamespace(cloud=fake_cloud)
    with patch.dict(
        sys.modules,
        {
            "google": fake_google,
            "google.cloud": fake_cloud,
            "google.cloud.logging": fake_gcl,
        },
    ):
        from logly.integrations import google_cloud_logging as gcl_mod

        with patch.object(gcl_mod, "_has_google_cloud_logging", True):
            sink = gcl_mod.GoogleCloudLoggingSink(project_id="demo")
            for lvl, msg in _AMBIGUOUS_CASES:
                _run_sink(sink, lvl, msg)

    assert severities == ["INFO", "INFO", "WARNING"]


def test_opentelemetry_uses_real_level() -> None:
    emitted: list[int] = []

    class _Sev:
        TRACE = types.SimpleNamespace(value=1)
        DEBUG = types.SimpleNamespace(value=5)
        INFO = types.SimpleNamespace(value=9)
        WARN = types.SimpleNamespace(value=13)
        ERROR = types.SimpleNamespace(value=17)
        FATAL = types.SimpleNamespace(value=21)

    class _OTelLogger:
        def emit(self, severity_number: int = 9, **_kw: Any) -> None:
            emitted.append(severity_number)

    class _Provider:
        def __init__(self, **_kw: Any) -> None:
            pass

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
        "opentelemetry._logs": types.SimpleNamespace(SeverityNumber=_Sev),
        "opentelemetry.sdk": types.SimpleNamespace(),
        "opentelemetry.sdk._logs": types.SimpleNamespace(LoggerProvider=_Provider),
        "opentelemetry.sdk.resources": types.SimpleNamespace(
            SERVICE_NAME="service.name",
            Resource=_Resource,
        ),
    }
    with patch.dict(sys.modules, mods):
        from logly.integrations.opentelemetry import OTelLogSink

        sink = OTelLogSink(service_name="svc")
        for lvl, msg in _AMBIGUOUS_CASES:
            _run_sink(sink, lvl, msg)

    assert emitted == [9, 9, 13]


def test_azure_monitor_uses_real_level() -> None:
    emitted: list[Any] = []

    class _Sev:
        TRACE = 1
        DEBUG = 5
        INFO = 9
        WARN = 13
        ERROR = 17
        FATAL = 21

    class _AZLogger:
        def emit(self, severity_number: Any = 9, **_kw: Any) -> None:
            emitted.append(severity_number)

    class _Provider:
        def get_logger(self, _name: str) -> _AZLogger:
            return _AZLogger()

        def force_flush(self) -> None:
            pass

        def shutdown(self) -> None:
            pass

    mods: dict[str, Any] = {
        "azure": types.SimpleNamespace(),
        "azure.monitor": types.SimpleNamespace(),
        "azure.monitor.opentelemetry": types.SimpleNamespace(
            configure_azure_monitor=lambda **_kw: None
        ),
        "opentelemetry": types.SimpleNamespace(),
        "opentelemetry._logs": types.SimpleNamespace(
            SeverityNumber=_Sev,
            get_logger_provider=lambda: _Provider(),
        ),
        "opentelemetry.sdk": types.SimpleNamespace(),
        "opentelemetry.sdk._logs": types.SimpleNamespace(LoggerProvider=_Provider),
    }
    with patch.dict(sys.modules, mods):
        from logly.integrations import azure_monitor as az_mod

        with (
            patch.object(az_mod, "_has_otel", True),
            patch.object(az_mod, "_has_azure_monitor", True),
        ):
            sink = az_mod.AzureMonitorSink(connection_string="InstrumentationKey=test")
            for lvl, msg in _AMBIGUOUS_CASES:
                _run_sink(sink, lvl, msg)

    assert emitted == [9, 9, 13]
