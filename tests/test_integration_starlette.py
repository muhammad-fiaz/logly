"""Tests for Starlette integration."""

from __future__ import annotations

import asyncio
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from logly.integrations.starlette import LoglyMiddleware


class TestLoglyMiddlewareInit:
    def test_init_import_guard(self) -> None:
        saved = sys.modules.get("starlette.middleware.base")
        sys.modules["starlette.middleware.base"] = None  # type: ignore[assignment]
        try:
            with pytest.raises(ImportError, match="starlette"):
                LoglyMiddleware(app=MagicMock())
        finally:
            if saved is not None:
                sys.modules["starlette.middleware.base"] = saved
            else:
                sys.modules.pop("starlette.middleware.base", None)

    def test_init_default(self) -> None:
        mock_base = MagicMock()
        with patch.dict(sys.modules, {"starlette.middleware.base": mock_base}):
            app = MagicMock()
            middleware = LoglyMiddleware(app, level="INFO")
            assert middleware is not None


class TestLoglyMiddlewareCall:
    def test_call_non_http_passthrough(self) -> None:
        mock_base = MagicMock()
        with patch.dict(sys.modules, {"starlette.middleware.base": mock_base}):
            app = AsyncMock()
            middleware = LoglyMiddleware(app, level="INFO")
            scope = {"type": "lifespan"}
            receive = AsyncMock()
            send = AsyncMock()
            asyncio.run(middleware(scope, receive, send))
            app.assert_awaited_once_with(scope, receive, send)

    def test_call_http_logs_request(self) -> None:
        mock_base = MagicMock()
        with patch.dict(sys.modules, {"starlette.middleware.base": mock_base}):
            app = AsyncMock()
            middleware = LoglyMiddleware(app, level="INFO")
            scope = {"type": "http", "method": "GET", "path": "/test"}
            receive = AsyncMock()
            send = AsyncMock()
            asyncio.run(middleware(scope, receive, send))
            app.assert_awaited_once()
            assert app.await_args is not None
            assert app.await_args.args[:2] == (scope, receive)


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
