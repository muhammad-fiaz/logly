"""Regression tests for GC collection of reference cycles through PyLogger."""

from __future__ import annotations

import gc
import io
import sys
import weakref
from pathlib import Path
from typing import Any

import pytest

from logly import Logger

pytestmark = pytest.mark.skipif(
    sys.implementation.name != "cpython",
    reason="tp_traverse/tp_clear cycle collection through Py<PyAny> slots is CPython-specific",
)


class _CyclicSink:
    def __init__(self, lg: Logger) -> None:
        self.lg = lg
        self.buf = bytearray(65536)

    def __call__(self, message: str) -> None:
        pass


def test_cyclic_sink_object_collected_without_remove() -> None:
    lg = Logger()
    sink = _CyclicSink(lg)
    wr_logger = weakref.ref(lg)
    wr_sink = weakref.ref(sink)
    lg.add(sink, format="{message}")
    del lg, sink
    # Multiple passes allow multi-pass collectors (such as free-threaded
    # CPython 3.15t+ deferred-free and PyPy) to finalize cleared cycles.
    for _ in range(3):
        gc.collect()
    assert wr_logger() is None, "Logger leaked in cycle via callable sink object"
    assert wr_sink() is None, "Sink leaked in cycle via callable sink object"


def test_cyclic_enqueue_sink_collected_without_remove() -> None:
    import time

    lg = Logger()
    sink = _CyclicSink(lg)
    wr_logger = weakref.ref(lg)
    wr_sink = weakref.ref(sink)
    lg.add(sink, format="{message}", enqueue=True)
    lg.info("queued")
    del lg, sink
    # On free-threaded Python (3.15t+), the enqueue worker thread may
    # concurrently hold a stack reference while finishing the queued call,
    # and multi-pass collectors finalize cleared cycles over multiple passes.
    deadline = time.monotonic() + 2.0
    for _ in range(3):
        gc.collect()
    while (wr_logger() is not None or wr_sink() is not None) and time.monotonic() < deadline:
        time.sleep(0.01)
        gc.collect()
    assert wr_logger() is None, "Logger leaked in cycle via enqueue sink"
    assert wr_sink() is None, "Sink leaked in cycle via enqueue sink"


@pytest.mark.parametrize("role", ["sink", "filter", "format", "patch", "namer", "rotation"])
def test_logger_cycle_collected_without_remove(tmp_path: Path, role: str) -> None:
    lg = Logger()
    holder: list[Any] = [lg, bytearray(65536)]

    # Capture via a factory parameter so `del holder` does not clear the cell
    # inside the callback closure.
    def _make_cb(captured: list[Any] = holder, kind: str = role) -> Any:
        def cb(*args: object) -> Any:
            _ = captured
            if kind in ("filter", "rotation"):
                return True
            if kind == "format":
                return "{message}"
            if kind == "namer":
                return str(args[0])
            return None

        return cb

    cb = _make_cb()
    wr_logger = weakref.ref(lg)
    wr_cb = weakref.ref(cb)
    if role == "sink":
        lg.add(cb, format="{message}")
    elif role == "filter":
        lg.add(io.StringIO(), filter=cb, format="{message}")
    elif role == "format":
        lg.add(io.StringIO(), format=cb)
    elif role == "patch":
        lg.add(io.StringIO(), patch=cb, format="{message}")
    elif role == "namer":
        lg.add(str(tmp_path / "namer.log"), namer=cb, format="{message}")
    elif role == "rotation":
        lg.add(str(tmp_path / "rot.log"), rotation=cb, format="{message}")

    del lg, cb, holder, _make_cb
    for _ in range(3):
        gc.collect()

    assert wr_logger() is None, f"Logger leaked in cycle via {role}"
    assert wr_cb() is None, f"Callback leaked in cycle via {role}"
