"""Tests for configurable enqueue capacity, overflow policies, and dropped count."""

from __future__ import annotations

import asyncio
import threading

import pytest

from logly import Logger


def test_drop_newest_policy_and_dropped_count() -> None:
    lg = Logger()
    gate = threading.Event()
    seen: list[str] = []

    def slow_sink(msg: str) -> None:
        gate.wait(timeout=2.0)
        seen.append(msg.strip())

    sid = lg.add(
        slow_sink,
        level="INFO",
        format="{message}",
        enqueue=True,
        enqueue_capacity=4,
        enqueue_policy="drop_newest",
    )
    dropped = 0
    try:
        for i in range(40):
            try:
                lg.info(f"n-{i}")
            except RuntimeError:
                dropped += 1
    finally:
        gate.set()
        lg.complete()

    assert dropped > 0
    assert lg.dropped_count(sid) == dropped
    assert lg.dropped_count() == dropped
    assert len(seen) + dropped == 40
    # After remove(), aggregate dropped_count preserves historical drops.
    lg.remove(sid)
    assert lg.dropped_count() == dropped


def test_drop_oldest_policy_keeps_newest_records() -> None:
    lg = Logger()
    gate = threading.Event()
    entered = threading.Event()
    seen: list[str] = []

    def slow_sink(msg: str) -> None:
        entered.set()
        gate.wait(timeout=2.0)
        seen.append(msg.strip())

    sid = lg.add(
        slow_sink,
        level="INFO",
        format="{message}",
        enqueue=True,
        enqueue_capacity=3,
        enqueue_policy="drop_oldest",
    )
    try:
        lg.info("first")
        assert entered.wait(timeout=2.0)
        for i in range(10):
            lg.info(f"msg-{i}")
    finally:
        gate.set()
        lg.complete()

    assert lg.dropped_count(sid) > 0
    assert "msg-9" in seen
    assert len(seen) + lg.dropped_count(sid) == 11
    lg.remove(sid)


def test_block_policy_delivers_all_records_without_drops() -> None:
    lg = Logger()
    seen: list[str] = []

    def sink(msg: str) -> None:
        seen.append(msg.strip())

    sid = lg.add(
        sink,
        level="INFO",
        format="{message}",
        enqueue=True,
        enqueue_capacity=4,
        enqueue_policy="block",
    )
    for i in range(80):
        lg.info(f"b-{i}")
    lg.complete()
    assert lg.dropped_count(sid) == 0
    assert len(seen) == 80
    lg.remove(sid)


def test_block_policy_inside_sink_and_asyncio_loop_never_deadlocks() -> None:
    lg = Logger()
    gate = threading.Event()
    entered = threading.Event()
    reentered = threading.Event()

    def sink(msg: str) -> None:
        if msg.strip() == "seed":
            entered.set()
            gate.wait(timeout=1.0)
            # Logging from inside the worker thread with a full block queue
            # must fall back to non-blocking instead of self-deadlocking.
            try:
                lg.info("from-worker-full")
            except RuntimeError:
                pass
            reentered.set()

    lg.add(
        sink,
        level="INFO",
        format="{message}",
        enqueue=True,
        enqueue_capacity=2,
        enqueue_policy="block",
    )
    done = threading.Event()

    def _run() -> None:
        try:
            lg.info("seed")
            assert entered.wait(timeout=2.0)

            async def _inside_loop() -> None:
                for i in range(10):
                    try:
                        lg.info(f"loop-{i}")
                    except RuntimeError:
                        pass

            asyncio.run(_inside_loop())
        finally:
            gate.set()
            lg.complete()
            lg.remove()
            done.set()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout=6.0)
    assert not t.is_alive(), "block enqueue deadlocked inside sink or asyncio loop"
    assert done.is_set()
    assert reentered.is_set()


def test_invalid_enqueue_options_raise_value_error() -> None:
    lg = Logger()
    with pytest.raises(ValueError, match="enqueue_capacity"):
        lg.add(lambda _m: None, enqueue=True, enqueue_capacity=0)
    with pytest.raises(ValueError, match="enqueue_policy"):
        lg.add(lambda _m: None, enqueue=True, enqueue_policy="bogus")  # type: ignore[arg-type]
