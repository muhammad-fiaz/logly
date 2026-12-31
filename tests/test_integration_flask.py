"""Tests for Flask integration."""

from __future__ import annotations

import logging
import sys
import types
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from logly.integrations.flask import (
    LoglyHandler,
    _resolve_level,
    init_app,
)


class TestFlaskResolveLevel:
    def test_debug(self) -> None:
        record = logging.LogRecord("test", logging.DEBUG, "", 0, "msg", (), None)
        assert _resolve_level(record) == "DEBUG"

    def test_info(self) -> None:
        record = logging.LogRecord("test", logging.INFO, "", 0, "msg", (), None)
        assert _resolve_level(record) == "INFO"

    def test_warning(self) -> None:
        record = logging.LogRecord("test", logging.WARNING, "", 0, "msg", (), None)
        assert _resolve_level(record) == "WARNING"

    def test_error(self) -> None:
        record = logging.LogRecord("test", logging.ERROR, "", 0, "msg", (), None)
        assert _resolve_level(record) == "ERROR"

    def test_critical(self) -> None:
        record = logging.LogRecord("test", logging.CRITICAL, "", 0, "msg", (), None)
        assert _resolve_level(record) == "CRITICAL"


class TestFlaskLoglyHandler:
    def test_emit_routes_to_logly(self) -> None:
        handler = LoglyHandler()
        record = logging.LogRecord("test", logging.INFO, "", 0, "hello", (), None)
        with patch("logly.integrations.flask.logger") as mock_logger:
            mock_logger.opt.return_value.log = MagicMock()
            handler.emit(record)
            mock_logger.opt.return_value.log.assert_called_once()

    def test_emit_with_exception(self) -> None:
        handler = LoglyHandler()
        try:
            raise ValueError("boom")
        except ValueError:
            exc_info = sys.exc_info()
        record = logging.LogRecord("test", logging.ERROR, "", 0, "err", (), exc_info)
        with patch("logly.integrations.flask.logger") as mock_logger:
            mock_logger.opt.return_value.log = MagicMock()
            handler.emit(record)
            assert mock_logger.opt.call_args[1]["exception"] is not None

    def test_emit_none_record(self) -> None:
        handler = LoglyHandler()
        handler.emit(None)

    def test_handle_error(self) -> None:
        handler = LoglyHandler()
        with patch("builtins.print") as mock_print:
            handler.handleError(None)
            mock_print.assert_called_once()

    def test_handle_error_print_exception(self) -> None:
        handler = LoglyHandler()
        with patch("builtins.print", side_effect=Exception("fail")):
            handler.handleError(None)


class TestFlaskInitApp:
    def test_init_app_requires_flask(self) -> None:
        with patch("logly.integrations.flask._has_flask", False):
            with pytest.raises(ImportError, match="Flask"):
                init_app(MagicMock())

    def test_init_app_registers_hooks(self) -> None:
        mock_app = MagicMock()
        mock_app.before_request = MagicMock(side_effect=lambda f: f)
        mock_app.after_request = MagicMock(side_effect=lambda f: f)
        mock_app.teardown_request = MagicMock(side_effect=lambda f: f)
        mock_flask_g = MagicMock()
        mock_flask_request = MagicMock()
        mock_flask_module = MagicMock()
        mock_flask_module.g = mock_flask_g
        mock_flask_module.request = mock_flask_request
        with patch("logly.integrations.flask._has_flask", True):
            with patch("logly.integrations.flask.logger") as mock_logger:
                mock_logger.add = MagicMock()
                with patch.dict("sys.modules", {"flask": mock_flask_module}):
                    init_app(mock_app, level="DEBUG")
                    mock_app.before_request.assert_called()
                    mock_app.after_request.assert_called()
                    mock_app.teardown_request.assert_called()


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


def test_flask_init_app_is_idempotent_and_guards_missing_start() -> None:
    from logly.integrations import flask as flask_mod

    hooks: dict[str, list[Any]] = {"before": [], "after": [], "teardown": []}

    class _FakeApp:
        def __init__(self) -> None:
            self.extensions: dict[str, Any] = {}
            self.logger = logging.getLogger("logly_flask_idem_test")

        def before_request(self, fn: Any) -> Any:
            hooks["before"].append(fn)
            return fn

        def after_request(self, fn: Any) -> Any:
            hooks["after"].append(fn)
            return fn

        def teardown_request(self, fn: Any) -> Any:
            hooks["teardown"].append(fn)
            return fn

    fake_flask = types.SimpleNamespace(
        g=types.SimpleNamespace(),
        request=types.SimpleNamespace(method="GET", path="/"),
    )
    app = _FakeApp()
    with (
        patch.object(flask_mod, "_has_flask", True),
        patch.object(flask_mod, "logger") as mock_logger,
        patch.dict(sys.modules, {"flask": fake_flask}),
    ):
        flask_mod.init_app(app)
        flask_mod.init_app(app)
        assert len(hooks["before"]) == 1
        assert len(hooks["after"]) == 1
        assert len(hooks["teardown"]) == 1
        assert mock_logger.add.call_count == 1
        resp = types.SimpleNamespace(status_code=200)
        assert hooks["after"][0](resp) is resp
