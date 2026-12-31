"""Regression tests for integration bugs found during audit."""

from __future__ import annotations

import logging
import sys
import types
from typing import Literal
from unittest.mock import MagicMock, patch

from logly import Logger
from logly.integrations.propagate import PropagateHandler


def test_propagate_handler_routes_messages_through_write() -> None:
    received: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            received.append(record.getMessage())

    stdlib_logger = logging.getLogger("logly_propagate_audit")
    stdlib_logger.handlers = [_CaptureHandler()]
    stdlib_logger.setLevel(logging.DEBUG)
    stdlib_logger.propagate = False
    try:
        lg = Logger()
        lg.add(PropagateHandler(name="logly_propagate_audit"), format="{level} | {message}")
        lg.info("hello propagate")
        lg.complete()
        lg.remove()
    finally:
        stdlib_logger.handlers.clear()

    assert received == ["INFO | hello propagate"]


def test_prometheus_sink_handles_message_without_level_token() -> None:
    labels_seen: list[str] = []

    class _FakeMetric:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def labels(self, **kwargs: str) -> _FakeMetric:
            labels_seen.append(kwargs["level"])
            return self

        def inc(self) -> None:
            pass

        def observe(self, value: float) -> None:
            pass

        def set(self, value: float) -> None:
            pass

    fake_mod = types.SimpleNamespace(
        Counter=_FakeMetric,
        Gauge=_FakeMetric,
        Histogram=_FakeMetric,
    )
    with patch.dict(sys.modules, {"prometheus_client": fake_mod}):
        from logly.integrations.prometheus import PrometheusLogSink

        sink = PrometheusLogSink()
        sink.write("plain message without severity keyword")

    assert labels_seen == ["INFO"]


def test_sentry_sink_prefers_highest_severity_token() -> None:
    captured: list[tuple[str, str]] = []

    class _FakeScope:
        def __enter__(self) -> _FakeScope:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def set_level(self, level: str) -> None:
            pass

    fake_sentry = types.SimpleNamespace(
        init=lambda **kw: None,
        new_scope=_FakeScope,
        capture_message=lambda msg, level="info": captured.append((level, msg)),
        flush=lambda: None,
    )
    with patch.dict(sys.modules, {"sentry_sdk": fake_sentry}):
        from logly.integrations.sentry import SentrySink

        sink = SentrySink(level="WARNING")
        sink.write("ERROR | debug info happened")

    assert captured == [("error", "ERROR | debug info happened")]


def test_logstash_sink_closes_socket_on_send_error() -> None:
    from logly.integrations.logstash import LogstashSink

    fake_sock = MagicMock()
    fake_sock.sendall.side_effect = OSError("broken pipe")
    sink = LogstashSink(protocol="tcp")
    sink._socket = fake_sock
    sink.write("INFO | boom")
    fake_sock.close.assert_called_once()
    assert sink._socket is None


def test_graylog_sink_closes_socket_on_send_error() -> None:
    from logly.integrations.graylog import GraylogSink

    fake_sock = MagicMock()
    fake_sock.sendto.side_effect = OSError("network down")
    sink = GraylogSink(protocol="udp")
    sink._socket = fake_sock
    sink.write("INFO | boom")
    fake_sock.close.assert_called_once()
    assert sink._socket is None


def test_flask_before_and_teardown_enter_and_exit_context() -> None:
    from logly import logger
    from logly.integrations import flask as flask_integration

    class _FakeG:
        pass

    class _FakeRequest:
        method = "GET"
        path = "/items"

    class _FakeApp:
        def __init__(self) -> None:
            self.before_fn: object = None
            self.after_fn: object = None
            self.teardown_fn: object = None
            self.logger = logging.getLogger("logly_flask_audit")

        def before_request(self, fn: object) -> object:
            self.before_fn = fn
            return fn

        def after_request(self, fn: object) -> object:
            self.after_fn = fn
            return fn

        def teardown_request(self, fn: object) -> object:
            self.teardown_fn = fn
            return fn

    fake_g = _FakeG()
    fake_flask = types.SimpleNamespace(Flask=object, g=fake_g, request=_FakeRequest())
    app = _FakeApp()
    captured: list[dict[str, object]] = []

    def _rec_sink(msg: str) -> None:
        pass

    sid = logger.add(_rec_sink, level="DEBUG", format="{message}")
    try:
        with (
            patch.object(flask_integration, "_has_flask", True),
            patch.dict(sys.modules, {"flask": fake_flask}),
        ):
            flask_integration.init_app(app)
            assert callable(app.before_fn)
            assert callable(app.teardown_fn)
            app.before_fn()
            rec_inside = logger.opt(record=True).log("INFO", "inside")
            app.teardown_fn(None)
            rec_outside = logger.opt(record=True).log("INFO", "outside")
            if rec_inside is not None:
                captured.append(rec_inside)
            if rec_outside is not None:
                captured.append(rec_outside)
    finally:
        logger.remove()
        logger.add(sys.stderr, level="DEBUG")
        _ = sid

    assert len(captured) == 2
    inside_extra = captured[0]["extra"]
    outside_extra = captured[1]["extra"]
    assert isinstance(inside_extra, dict) and "request_id" in inside_extra
    assert isinstance(outside_extra, dict) and "request_id" not in outside_extra


def test_optional_cloud_integrations_import_without_parent_packages() -> None:
    import importlib

    for mod_name in (
        "logly.integrations.azure_monitor",
        "logly.integrations.google_cloud_logging",
    ):
        saved = sys.modules.pop(mod_name, None)
        try:
            mod = importlib.import_module(mod_name)
            assert mod is not None
        finally:
            if saved is not None:
                sys.modules[mod_name] = saved
