"""Regression tests for lazy evaluation (issue #141)."""

from __future__ import annotations

import pytest

from logly import Logger


def test_lazy_skips_callables_below_min_sink_level(
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Issue #141: lazy callables must not execute when level < min sink level."""
    log = Logger()
    log.add("stderr", level="WARNING", format="{level}:{message}")
    calls: list[str] = []

    def expensive() -> str:
        calls.append("called")
        return "hi"

    log.opt(lazy=True).debug("lol {}", expensive)
    log.opt(lazy=True).info("inf lol {}", expensive)
    log.opt(lazy=True).warning("warn lol {}", expensive)

    assert len(calls) == 1
    captured = capfd.readouterr()
    assert "WARNING:warn lol hi" in captured.err
    assert "DEBUG:" not in captured.err
    assert "INFO:" not in captured.err


def test_lazy_skips_kwargs_below_min_sink_level() -> None:
    log = Logger()
    messages: list[str] = []
    log.add(lambda m: messages.append(m), level="ERROR", format="{message}")
    calls = 0

    def compute() -> str:
        nonlocal calls
        calls += 1
        return "computed"

    log.opt(lazy=True).warning("val={v}", v=compute)
    assert calls == 0
    log.opt(lazy=True).error("val={v}", v=compute)
    assert calls == 1
    assert any("val=computed" in m for m in messages)


def test_lazy_respects_bound_clone_after_sink_reconfiguration() -> None:
    log = Logger()
    log.add(lambda _m: None, level="DEBUG")
    bound = log.bind(req_id="123")
    log.remove()
    log.add(lambda _m: None, level="ERROR")

    calls = 0

    def fn() -> str:
        nonlocal calls
        calls += 1
        return "x"

    bound.opt(lazy=True).info("skip {}", fn)
    assert calls == 0
    bound.opt(lazy=True).error("emit {}", fn)
    assert calls == 1


def test_lazy_with_no_sinks_does_not_evaluate() -> None:
    log = Logger()
    calls = 0

    def fn() -> str:
        nonlocal calls
        calls += 1
        return "x"

    log.opt(lazy=True).critical("{}", fn)
    assert calls == 0


def test_lazy_with_disabled_logger_does_not_evaluate() -> None:
    log = Logger()
    log.add(lambda _m: None, level="DEBUG")
    log.disable("logly")
    calls = 0

    def fn() -> str:
        nonlocal calls
        calls += 1
        return "x"

    log.opt(lazy=True).error("{}", fn)
    assert calls == 0
