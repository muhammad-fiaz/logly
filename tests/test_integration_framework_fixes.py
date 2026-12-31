"""Regression tests for web framework, worker, and library integration fixes."""

from __future__ import annotations

import asyncio
import logging
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def test_fastapi_middleware_pure_asgi_captures_status_client_and_ua() -> None:
    from logly import logger
    from logly.integrations.fastapi import LoglyMiddleware

    records: list[dict[str, Any]] = []

    def _sink(msg: str) -> None:
        pass

    async def _app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    sid = logger.add(_sink, level="DEBUG", format="{message}")
    captured_msgs: list[str] = []
    sid2 = logger.add(captured_msgs.append, level="INFO", format="{message}")
    try:
        with patch.dict(
            sys.modules,
            {"starlette.middleware.base": types.SimpleNamespace(BaseHTTPMiddleware=object)},
        ):
            mw = LoglyMiddleware(_app)
            scope = {
                "type": "http",
                "method": "POST",
                "path": "/items",
                "client": ("127.0.0.1", 5555),
                "headers": [(b"user-agent", b"test-agent/1.0")],
            }
            orig_ctx = logger.contextualize

            def _spy_ctx(**kw: Any) -> Any:
                records.append(kw)
                return orig_ctx(**kw)

            with patch.object(logger, "contextualize", side_effect=_spy_ctx):
                asyncio.run(mw(scope, AsyncMock(), AsyncMock()))
    finally:
        logger.remove(sid)
        logger.remove(sid2)

    assert records[0]["client"] == "127.0.0.1"
    assert records[0]["user_agent"] == "test-agent/1.0"
    assert any("201" in m and "POST" in m and "/items" in m for m in captured_msgs)


def test_starlette_middleware_pure_asgi_captures_metadata_and_status() -> None:
    from logly import logger
    from logly.integrations.starlette import LoglyMiddleware

    records: list[dict[str, Any]] = []
    captured_msgs: list[str] = []

    async def _app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 204, "headers": []})

    sid = logger.add(captured_msgs.append, level="INFO", format="{message}")
    try:
        with patch.dict(
            sys.modules,
            {"starlette.middleware.base": types.SimpleNamespace(BaseHTTPMiddleware=object)},
        ):
            mw = LoglyMiddleware(_app)
            scope = {
                "type": "http",
                "method": "DELETE",
                "path": "/items/1",
                "client": ("10.0.0.2", 8080),
                "headers": [(b"user-agent", b"starlette-test/2.0")],
            }
            orig_ctx = logger.contextualize

            def _spy_ctx(**kw: Any) -> Any:
                records.append(kw)
                return orig_ctx(**kw)

            with patch.object(logger, "contextualize", side_effect=_spy_ctx):
                asyncio.run(mw(scope, AsyncMock(), AsyncMock()))
    finally:
        logger.remove(sid)

    assert records[0]["method"] == "DELETE"
    assert records[0]["path"] == "/items/1"
    assert records[0]["client"] == "10.0.0.2"
    assert records[0]["user_agent"] == "starlette-test/2.0"
    assert any("204" in m for m in captured_msgs)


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


def test_django_middleware_supports_async_view() -> None:
    from logly import logger
    from logly.integrations import django as django_mod

    seen_ctx: list[dict[str, Any]] = []
    captured_msgs: list[str] = []

    async def _async_view(_req: Any) -> Any:
        await asyncio.sleep(0)
        rec = logger.opt(record=True).log("INFO", "inside async view")
        if isinstance(rec, dict):
            extra = rec.get("extra")
            if isinstance(extra, dict):
                seen_ctx.append(extra)
        return types.SimpleNamespace(status_code=200)

    req = types.SimpleNamespace(method="GET", path="/async", META={"REMOTE_ADDR": "127.0.0.1"})
    sid = logger.add(captured_msgs.append, level="INFO", format="{message}")
    try:
        with patch.object(django_mod, "_has_django", True):
            mw = django_mod.LoglyMiddleware(_async_view)
            resp = asyncio.run(mw(req))
    finally:
        logger.remove(sid)
    assert resp.status_code == 200
    assert seen_ctx and "request_id" in seen_ctx[0]
    assert any("200" in m and "/async" in m for m in captured_msgs)


def test_gunicorn_passes_format_and_deduplicates_stderr_sink() -> None:
    from logly.integrations import gunicorn as gun_mod

    with patch.object(gun_mod, "logger") as mock_logger:
        gun_mod.setup_gunicorn_logging(level="INFO", format="{level} {message}")
        gun_mod.setup_gunicorn_logging(level="INFO", format="{level} {message}")
    assert mock_logger.add.call_count == 1
    assert mock_logger.add.call_args.kwargs["format"] == "{level} {message}"


def test_uvicorn_forwards_exc_info_and_deduplicates_stderr_sink() -> None:
    from logly.integrations import uvicorn as uv_mod

    try:
        raise ValueError("uv boom")
    except ValueError:
        exc_info = sys.exc_info()
    rec = logging.LogRecord("uvicorn.error", logging.ERROR, "", 0, "err", (), exc_info)
    with patch.object(uv_mod, "logger") as mock_logger:
        uv_mod._UvicornHandler().emit(rec)
    assert mock_logger.opt.call_args.kwargs["exception"] is exc_info[1]

    with patch.object(uv_mod, "logger") as mock_logger:
        uv_mod.setup_uvicorn_logging(level="INFO")
        uv_mod.setup_uvicorn_logging(level="INFO")
    assert mock_logger.add.call_count == 1


def test_sqlalchemy_patch_engine_reports_error(capsys: pytest.CaptureFixture[str]) -> None:
    from logly.integrations import sqlalchemy as sa_mod

    class _BadEngine:
        @property
        def echo(self) -> bool:
            return False

        @echo.setter
        def echo(self, _value: bool) -> None:
            raise RuntimeError("cannot set echo")

    sa_mod.patch_engine(_BadEngine())
    assert "sqlalchemy" in capsys.readouterr().err


def test_apscheduler_and_rq_report_emit_errors(capsys: pytest.CaptureFixture[str]) -> None:
    from logly.integrations import apscheduler as ap_mod
    from logly.integrations import rq as rq_mod

    rec = logging.LogRecord("job", logging.INFO, "", 0, "run", (), None)
    with patch.object(ap_mod, "logger") as mock_logger:
        mock_logger.opt.return_value.log.side_effect = RuntimeError("ap fail")
        ap_mod.APSchedulerHandler().emit(rec)
    with patch.object(rq_mod, "logger") as mock_logger:
        mock_logger.opt.return_value.log.side_effect = RuntimeError("rq fail")
        rq_mod.RQHandler().emit(rec)

    err = capsys.readouterr().err
    assert "APSchedulerHandler" in err
    assert "RQHandler" in err


def test_rich_sink_flush_handles_file_without_flush() -> None:
    from logly.integrations.rich import LoglyRichSink

    sink = object.__new__(LoglyRichSink)
    sink._console = types.SimpleNamespace(file=object())
    sink.flush()


def test_structlog_processor_uses_fallback_logger_name() -> None:
    from logly.integrations import structlog as sl_mod

    fake_sl = MagicMock()
    with (
        patch.dict(sys.modules, {"structlog": fake_sl}),
        patch.object(sl_mod, "logger") as mock_logger,
    ):
        mock_logger.bind.return_value = mock_logger
        chain = sl_mod.logly_processor(logger_name="fallback-app")
        chain[-1](None, "info", {"event": "hello"})
    mock_logger.bind.assert_called_with(logger_name="fallback-app")
