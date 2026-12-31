"""Regression tests for integration sink shutdown and recursion guards."""

from __future__ import annotations

import logging

from logly import Logger
from logly.integrations._utils import suppress_logly_recursion
from logly.integrations.stdlib import InterceptHandler


def test_remove_flushes_and_closes_opted_in_sink() -> None:
    events: list[str] = []

    class _OwnedSink:
        _logly_close_on_remove = True

        def write(self, _message: str) -> None:
            events.append("write")

        def flush(self) -> None:
            events.append("flush")

        def close(self) -> None:
            events.append("close")

    lg = Logger()
    sid = lg.add(_OwnedSink(), format="{message}")
    lg.info("hello")
    lg.remove(sid)

    assert events == ["write", "flush", "close"]


def test_remove_does_not_close_regular_user_stream() -> None:
    events: list[str] = []

    class _UserStream:
        def write(self, _message: str) -> None:
            events.append("write")

        def close(self) -> None:
            events.append("close")

    lg = Logger()
    sid = lg.add(_UserStream(), format="{message}")
    lg.info("hello")
    lg.remove(sid)

    assert events == ["write"]


def test_intercept_handler_skips_reentrant_calls_inside_integration_sink() -> None:
    emitted: list[str] = []
    from logly import logger

    sid = logger.add(emitted.append, level="DEBUG", format="{message}")
    try:
        handler = InterceptHandler()
        rec = logging.LogRecord(
            name="urllib3.connectionpool",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg="internal http debug",
            args=(),
            exc_info=None,
        )
        with suppress_logly_recursion():
            handler.emit(rec)
    finally:
        logger.remove(sid)

    assert emitted == []
