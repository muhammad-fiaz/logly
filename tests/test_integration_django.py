"""Tests for Django integration."""

from __future__ import annotations

import asyncio
import logging
import sys
import types
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from logly.integrations.django import (
    LoglyHandler,
    LoglyMiddleware,
    _resolve_level,
)


class TestResolveLevel:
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

    def test_custom_level_fallback(self) -> None:
        record = logging.LogRecord("test", 25, "", 0, "msg", (), None)
        record.levelname = "CUSTOM"
        assert _resolve_level(record) == "CUSTOM"


class TestDjangoLoglyHandler:
    def test_emit_routes_to_logly(self) -> None:
        handler = LoglyHandler()
        record = logging.LogRecord("test", logging.INFO, "", 0, "hello", (), None)
        with patch("logly.integrations.django.logger") as mock_logger:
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
        with patch("logly.integrations.django.logger") as mock_logger:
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


class TestDjangoMiddleware:
    def test_init_requires_django(self) -> None:
        with patch("logly.integrations.django._has_django", False):
            with pytest.raises(ImportError, match="django is required"):
                LoglyMiddleware(get_response=MagicMock())

    def test_get_client_ip_forwarded(self) -> None:
        request = MagicMock()
        request.META = {"HTTP_X_FORWARDED_FOR": "1.2.3.4, 5.6.7.8", "REMOTE_ADDR": "9.9.9.9"}
        assert LoglyMiddleware._get_client_ip(request) == "1.2.3.4"

    def test_get_client_ip_remote_addr(self) -> None:
        request = MagicMock()
        request.META = {"REMOTE_ADDR": "9.9.9.9"}
        assert LoglyMiddleware._get_client_ip(request) == "9.9.9.9"

    def test_get_client_ip_unknown(self) -> None:
        request = MagicMock()
        request.META = {}
        assert LoglyMiddleware._get_client_ip(request) == "unknown"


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
