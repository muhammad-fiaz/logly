"""Tests for fork-safe logger rebuild and non-weakrefable callable collection."""

from __future__ import annotations

import functools
import gc
import io
import multiprocessing
import os
import threading
import time
import weakref
from pathlib import Path
from typing import Any

import pytest

from logly import Logger


class _SlottedCallable:
    """Callable without __weakref__ to test non-weakrefable cycle collection."""

    __slots__ = ("buf", "lg")

    def __init__(self, lg: Logger) -> None:
        self.lg = lg
        self.buf = bytearray(32768)

    def __call__(self, _message: str) -> None:
        pass


class _BoundMethodOwner:
    def __init__(self, lg: Logger) -> None:
        self.lg = lg
        self.buf = bytearray(32768)

    def handle(self, _message: str) -> None:
        pass


class _SlottedStream:
    __slots__ = ("buf", "lg")

    def __init__(self, lg: Logger) -> None:
        self.lg = lg
        self.buf = bytearray(32768)

    def write(self, _message: str) -> int:
        return len(_message)

    def flush(self) -> None:
        pass


def test_non_weakrefable_slotted_callable_collected_without_remove() -> None:
    lg = Logger()
    cb = _SlottedCallable(lg)
    wr_lg = weakref.ref(lg)
    lg.add(cb, format="{message}")
    lg.info("ok")
    del lg, cb
    for _ in range(5):
        gc.collect()
    assert wr_lg() is None, "Logger leaked in cycle via non-weakrefable __slots__ callable"


def test_non_weakrefable_bound_method_and_partial_collected() -> None:
    # Bound method
    lg1 = Logger()
    owner = _BoundMethodOwner(lg1)
    wr_lg1 = weakref.ref(lg1)
    wr_owner = weakref.ref(owner)
    lg1.add(owner.handle, format="{message}")
    lg1.info("bound")
    del lg1, owner
    for _ in range(5):
        gc.collect()
    assert wr_lg1() is None, "Logger leaked in cycle via bound method"
    assert wr_owner() is None, "Bound method owner leaked"

    # functools.partial
    lg2 = Logger()
    holder = [lg2, bytearray(32768)]

    def _fn(captured: list[object], _msg: str) -> None:
        _ = captured

    p = functools.partial(_fn, holder)
    wr_lg2 = weakref.ref(lg2)
    lg2.add(p, format="{message}")
    lg2.info("partial")
    del lg2, holder, p, _fn
    for _ in range(5):
        gc.collect()
    assert wr_lg2() is None, "Logger leaked in cycle via functools.partial"


def test_non_weakrefable_stream_collected_without_remove() -> None:
    lg = Logger()
    stream = _SlottedStream(lg)
    wr_lg = weakref.ref(lg)
    lg.add(stream, format="{message}")
    lg.info("stream")
    del lg, stream
    for _ in range(5):
        gc.collect()
    assert wr_lg() is None, "Logger leaked in cycle via non-weakrefable stream"


class _SlottedFilter:
    __slots__ = ("lg",)

    def __init__(self, lg: Logger) -> None:
        self.lg = lg

    def __call__(self, _record: dict[str, object]) -> bool:
        return True


def test_repeated_add_remove_non_weakrefable_releases_boxes() -> None:
    lg = Logger()
    for _ in range(50):
        cb = _SlottedCallable(lg)
        flt = _SlottedFilter(lg)
        sid = lg.add(cb, format="{message}")
        lg.add(io.StringIO(), filter=flt, format="{message}")
        lg.remove(sid)
        lg.remove()
    assert lg._weak_boxes == {}


def test_fork_rebuilds_workers_without_duplicates_or_loss(tmp_path: Path) -> None:
    if not hasattr(os, "fork"):
        return
    import signal

    shared_log = tmp_path / "fork_shared.log"
    lg = Logger()
    lg.add(str(shared_log), level="INFO", format="{message}", enqueue=True)
    for i in range(10):
        lg.info(f"parent-pre-{i}")

    pid = os.fork()
    if pid == 0:  # pragma: no cover - child process
        for i in range(10):
            lg.info(f"child-{i}")
        lg.complete()
        os._exit(0)

    deadline = time.monotonic() + 10.0
    wnohang: int = getattr(os, "WNOHANG", 0)
    status: int | None = None
    while time.monotonic() < deadline:
        waited, st = os.waitpid(pid, wnohang)
        if waited == pid:
            status = st
            break
        time.sleep(0.02)
    if status is None:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        os.waitpid(pid, 0)
        pytest.fail("forked child hung and was killed after 10s")
    assert status == 0
    for i in range(10):
        lg.info(f"parent-post-{i}")
    lg.complete()
    lg.remove()

    lines = shared_log.read_text(encoding="utf-8").splitlines()
    for i in range(10):
        assert lines.count(f"parent-pre-{i}") == 1
        assert lines.count(f"parent-post-{i}") == 1
        assert lines.count(f"child-{i}") == 1


def _mp_child(log_path: str, ready: object) -> None:
    _ = ready
    lg = Logger()
    lg.add(log_path, level="INFO", format="{message}", enqueue=True)
    for i in range(5):
        lg.info(f"mp-child-{i}")
    lg.complete()
    lg.remove()


def test_multiprocessing_fork_with_threads(tmp_path: Path) -> None:
    if not hasattr(os, "fork"):
        return
    log_path = tmp_path / "mp_fork.log"
    lg = Logger()
    lg.add(str(log_path), level="INFO", format="{message}", enqueue=True)
    stop = threading.Event()

    def _bg() -> None:
        idx = 0
        while not stop.is_set():
            lg.info(f"bg-{idx}")
            idx += 1

    t = threading.Thread(target=_bg, daemon=True)
    t.start()
    ctx: Any = multiprocessing.get_context("fork")
    p = ctx.Process(target=_mp_child, args=(str(log_path), None))
    p.start()
    p.join(timeout=10.0)
    stop.set()
    t.join(timeout=5.0)
    lg.complete()
    lg.remove()
    assert p.exitcode == 0
    content = log_path.read_text(encoding="utf-8")
    for i in range(5):
        assert f"mp-child-{i}" in content
