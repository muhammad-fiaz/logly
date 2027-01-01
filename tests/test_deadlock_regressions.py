"""Timeout-guarded concurrency, re-entrancy, and deadlock regression tests."""

from __future__ import annotations

import asyncio
import io
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from logly import Logger


def _run_with_timeout(fn: Callable[[], None], timeout: float = 5.0) -> None:
    """Run ``fn`` in a daemon thread and fail loudly if it deadlocks."""
    errors: list[BaseException] = []

    def _target() -> None:
        try:
            fn()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    assert not thread.is_alive(), f"deadlock detected: timed out after {timeout}s"
    if errors:
        raise errors[0]


def test_reentrant_logging_inside_plain_sink() -> None:
    def _case() -> None:
        lg = Logger()
        seen: list[str] = []
        guard = {"active": False}

        def sink(msg: str) -> None:
            seen.append(msg.strip())
            if not guard["active"]:
                guard["active"] = True
                lg.info("nested-plain")

        lg.add(sink, level="INFO", format="{message}")
        lg.info("outer-plain")
        assert seen == ["outer-plain", "nested-plain"]
        lg.remove()

    _run_with_timeout(_case)


def test_reentrant_logging_inside_filter_and_formatter() -> None:
    def _case() -> None:
        lg = Logger()
        out = io.StringIO()
        state = {"in_filter": False, "in_fmt": False}

        def flt(record: dict[str, object]) -> bool:
            if not state["in_filter"] and record["message"] == "outer":
                state["in_filter"] = True
                lg.info("from-filter")
            return True

        def fmt(record: dict[str, object]) -> str:
            if not state["in_fmt"] and record["message"] == "outer":
                state["in_fmt"] = True
                lg.info("from-formatter")
            return str(record["message"])

        lg.add(out, level="INFO", filter=flt, format=fmt)
        lg.info("outer")
        lines = out.getvalue().splitlines()
        assert "outer" in lines
        assert "from-filter" in lines
        assert "from-formatter" in lines
        lg.remove()

    _run_with_timeout(_case)


def test_enqueue_callback_calling_log_complete_and_remove_no_deadlock() -> None:
    """Regression test for engine.write() held while joining EnqueueSink."""

    def _case() -> None:
        lg = Logger()
        done = threading.Event()
        holder: dict[str, int] = {}
        entered = threading.Event()

        def sink(msg: str) -> None:
            if "trigger" in msg and not entered.is_set():
                entered.set()
                lg.info("from-worker")
                lg.complete()
                if "id" in holder:
                    lg.remove(holder["id"])
                done.set()

        sid = lg.add(sink, level="INFO", format="{message}", enqueue=True)
        holder["id"] = sid
        lg.info("trigger")
        assert done.wait(timeout=4.0), "worker callback did not finish"
        lg.complete()

    _run_with_timeout(_case, timeout=8.0)


def test_remove_from_other_thread_while_enqueue_worker_logs() -> None:
    """Thread A removes an EnqueueSink while its worker logs back to lg."""

    def _case() -> None:
        lg = Logger()
        in_cb = threading.Event()
        proceed = threading.Event()
        secondary: list[str] = []
        lg.add(secondary.append, level="INFO", format="{message}")

        def worker_sink(msg: str) -> None:
            if "hold" in msg:
                in_cb.set()
                proceed.wait(timeout=2.0)
                lg.info("worker-reentered-during-remove")

        sid = lg.add(worker_sink, level="INFO", format="{message}", enqueue=True)
        lg.info("hold")
        assert in_cb.wait(timeout=3.0)

        remover = threading.Thread(target=lambda: lg.remove(sid), daemon=True)
        remover.start()
        time.sleep(0.05)
        proceed.set()
        remover.join(timeout=4.0)
        assert not remover.is_alive(), "remove() deadlocked with enqueue worker"
        assert "worker-reentered-during-remove" in "".join(secondary)
        lg.remove()

    _run_with_timeout(_case, timeout=8.0)


def test_add_remove_inside_callback_and_concurrent_race() -> None:
    def _case() -> None:
        lg = Logger()
        added: list[int] = []

        def cb(msg: str) -> None:
            if msg.strip() == "spawn":
                added.append(lg.add(lambda _m: None, level="INFO", format="{message}"))

        sid = lg.add(cb, level="INFO", format="{message}")
        lg.info("spawn")
        lg.remove(sid)
        for aid in added:
            lg.remove(aid)

        # Concurrent add/remove stress: no removed sink may receive new logs.
        for _ in range(30):
            events: list[str] = []
            removed = threading.Event()
            lock = threading.Lock()

            def _sink(
                msg: str,
                ev: list[str] = events,
                flg: threading.Event = removed,
                lk: threading.Lock = lock,
            ) -> None:
                if flg.is_set():
                    with lk:
                        ev.append(msg)

            s = lg.add(_sink, level="INFO", format="{message}")
            stop = threading.Event()

            def _writer(st: threading.Event = stop) -> None:
                while not st.is_set():
                    lg.info("race")

            t = threading.Thread(target=_writer, daemon=True)
            t.start()
            lg.remove(s)
            removed.set()
            stop.set()
            t.join(timeout=2.0)
            # After remove() returned, no fresh write should hit the removed sink
            # via a stale single_py_sink slot.
            before = len(events)
            lg.info("after-remove")
            assert len(events) == before

    _run_with_timeout(_case, timeout=30.0)


def test_full_enqueue_queue_does_not_hang() -> None:
    def _case() -> None:
        lg = Logger()
        gate = threading.Event()
        dropped = 0

        def slow_sink(_msg: str) -> None:
            gate.wait(timeout=0.5)

        lg.add(slow_sink, level="INFO", format="{message}", enqueue=True)
        try:
            for i in range(1500):
                try:
                    lg.info(f"msg-{i}")
                except RuntimeError:
                    dropped += 1
        finally:
            gate.set()
            lg.complete()
            lg.remove()
        assert dropped > 0, "expected DropNewest backpressure to report dropped records"

    _run_with_timeout(_case, timeout=30.0)


def test_shutdown_flushes_pending_enqueued_records(tmp_path: Path) -> None:
    out = tmp_path / "shutdown.log"
    script = (
        "from logly import Logger\n"
        "lg = Logger()\n"
        f"lg.add({str(out)!r}, level='INFO', format='{{message}}', enqueue=True)\n"
        "for i in range(25):\n"
        "    lg.info(f'item-{i}')\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", script],
        timeout=10,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 25
    assert lines[0] == "item-0"
    assert lines[-1] == "item-24"


def test_async_sink_error_reported_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    async def bad_sink(_msg: str) -> None:
        raise RuntimeError("async-boom")

    lg = Logger()
    lg.add(bad_sink, level="INFO", format="{message}")
    lg.info("hello")
    lg.complete()
    lg.remove()
    err = capsys.readouterr().err
    assert "async-boom" in err


def test_many_threads_during_rotation_and_compression(tmp_path: Path) -> None:
    def _case() -> None:
        log_file = tmp_path / "stress.log"
        lg = Logger()
        lg.add(
            str(log_file),
            level="INFO",
            format="{message}",
            rotation="4 KB",
            compression="gzip",
            retention=5,
        )
        barrier = threading.Barrier(8)

        def _worker(tid: int) -> None:
            barrier.wait()
            for i in range(80):
                lg.info(f"t{tid}-i{i}-" + ("x" * 100))

        threads = [threading.Thread(target=_worker, args=(t,)) for t in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30.0)
            assert not t.is_alive()
        lg.complete()
        lg.remove()
        assert log_file.exists()
        assert list(tmp_path.glob("*.gz"))

    _run_with_timeout(_case, timeout=45.0)


def test_bare_relative_filename_sink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    lg = Logger()
    lg.add("bare.log", level="INFO", format="{message}")
    lg.info("relative-ok")
    lg.complete()
    lg.remove()
    assert (tmp_path / "bare.log").read_text(encoding="utf-8").strip() == "relative-ok"


def test_async_event_loop_concurrent_logging() -> None:
    seen: list[str] = []

    async def _sink(msg: str) -> None:
        await asyncio.sleep(0)
        seen.append(msg.strip())

    async def _run() -> None:
        lg = Logger()
        lg.add(_sink, level="INFO", format="{message}")
        for i in range(20):
            lg.info(f"a-{i}")
        # Calling complete() from inside the running loop must not deadlock.
        lg.complete()
        await asyncio.sleep(0.05)
        lg.remove()

    _run_with_timeout(lambda: asyncio.run(_run()), timeout=8.0)
    assert len(seen) == 20


def test_fork_child_can_log_cleanly(tmp_path: Path) -> None:
    if not hasattr(os, "fork"):
        return
    import signal

    out = tmp_path / "fork.log"
    lg = Logger()
    lg.add(str(out), level="INFO", format="{message}", enqueue=True)
    lg.info("parent-before")
    pid = os.fork()
    if pid == 0:  # pragma: no cover - child process
        child_lg = Logger()
        child_lg.add(str(tmp_path / "child.log"), level="INFO", format="{message}")
        child_lg.info("child-ok")
        child_lg.remove()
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
    lg.complete()
    lg.remove()
    assert status == 0
    assert (tmp_path / "child.log").read_text(encoding="utf-8").strip() == "child-ok"
