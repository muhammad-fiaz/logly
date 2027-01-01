"""Tests for FastAPI integration."""

from __future__ import annotations

import asyncio
import sys
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from logly.integrations.fastapi import LoglyMiddleware


class TestFastAPIMiddlewareInit:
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


class TestFastAPIMiddlewareCall:
    def test_call_lifespan_passthrough(self) -> None:
        mock_base = MagicMock()
        with patch.dict(sys.modules, {"starlette.middleware.base": mock_base}):
            app = AsyncMock()
            middleware = LoglyMiddleware(app, level="INFO")
            scope = {"type": "lifespan"}
            receive = AsyncMock()
            send = AsyncMock()
            asyncio.run(middleware(scope, receive, send))
            app.assert_awaited_once_with(scope, receive, send)

    def test_call_http_logs(self) -> None:
        mock_base = MagicMock()
        with patch.dict(sys.modules, {"starlette.middleware.base": mock_base}):
            app = AsyncMock()
            middleware = LoglyMiddleware(app, level="INFO")
            scope = {"type": "http", "method": "POST", "path": "/api/test"}
            receive = AsyncMock()
            send = AsyncMock()
            asyncio.run(middleware(scope, receive, send))
            app.assert_awaited_once()
            assert app.await_args is not None
            assert app.await_args.args[:2] == (scope, receive)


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
