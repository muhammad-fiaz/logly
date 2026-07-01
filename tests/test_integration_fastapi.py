"""Tests for FastAPI integration."""

from __future__ import annotations

import asyncio
import sys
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
        inner = AsyncMock()
        mock_base.BaseHTTPMiddleware.return_value = inner
        with patch.dict(sys.modules, {"starlette.middleware.base": mock_base}):
            app = AsyncMock()
            middleware = LoglyMiddleware(app, level="INFO")
            scope = {"type": "lifespan"}
            receive = AsyncMock()
            send = AsyncMock()
            asyncio.run(middleware(scope, receive, send))
            inner.assert_called_once_with(scope, receive, send)

    def test_call_http_logs(self) -> None:
        mock_base = MagicMock()
        inner = AsyncMock()
        mock_base.BaseHTTPMiddleware.return_value = inner
        with patch.dict(sys.modules, {"starlette.middleware.base": mock_base}):
            app = AsyncMock()
            middleware = LoglyMiddleware(app, level="INFO")
            scope = {"type": "http", "method": "POST", "path": "/api/test"}
            receive = AsyncMock()
            send = AsyncMock()
            asyncio.run(middleware(scope, receive, send))
            inner.assert_called_once_with(scope, receive, send)
