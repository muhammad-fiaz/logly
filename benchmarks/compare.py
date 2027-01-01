"""Cross-library logging benchmark suite for Logly.

Usage:
    python benchmarks/compare.py [--iterations N] [--runs R] [--out benchmarks/results.json]
                                 [--only LIB] [--case CASE]

Compares logly, stdlib logging, loguru, structlog, and picologging on
equivalent work:
- Identical rendered message text and structured envelope fields.
- Identical sink type (`_NullStream` / `io.StringIO` / real file).
- Identical per-record flush behavior on file and rotation sinks.
- Exact integer rollovers per round for rotation (low variance).
- Zero dropped records on queued sinks (full drain time included).
- Repeated runs reporting median, stdev, min, max, ops/s, and peak RSS.
"""

from __future__ import annotations

import datetime
import io
import json
import logging
import logging.handlers
import os
import platform
import queue
import shutil
import statistics
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any

_ROTATION_MAX_BYTES = 65536
_ROTATION_PAYLOAD = "r" * 511  # 512 bytes with trailing newline
_ROTATION_PER_ROUND = 512  # exactly 4 rollovers of 64 KiB per round
_QUEUED_BATCH = 500  # below Logly's bounded 1000-item queue (zero drops)
_PROCESS_ID = os.getpid()


class _NullStream:
    """Minimal stream sink matching standard file-like `.write()` / `.flush()`."""

    def write(self, _data: str) -> int:
        return len(_data)

    def flush(self) -> None:
        pass


class _CountingStream:
    """Thread-safe counting stream sink verifying zero dropped records."""

    def __init__(self) -> None:
        self.count = 0
        self._lock = threading.Lock()

    def write(self, _data: str) -> int:
        with self._lock:
            self.count += 1
        return len(_data)

    def flush(self) -> None:
        pass


def _peak_rss_mb() -> float:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.windll.psapi
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_PMC),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.PeakWorkingSetSize / (1024 * 1024)
    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return usage / (1024 * 1024 if sys.platform == "darwin" else 1024)
    except Exception:
        return 0.0


def _pkg_version(name: str) -> str:
    if name == "stdlib":
        return platform.python_version()
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "not-installed"


def _sample_exception() -> ValueError:
    try:
        raise ValueError("boom")
    except ValueError as exc:
        return exc


def _stats(samples: list[float]) -> dict[str, float]:
    median_ns = statistics.median(samples)
    stdev_ns = statistics.stdev(samples) if len(samples) > 1 else 0.0
    ops_per_sec = 1e9 / median_ns if median_ns > 0 else 0.0
    return {
        "median_ns": round(median_ns, 1),
        "stdev_ns": round(stdev_ns, 1),
        "min_ns": round(min(samples), 1),
        "max_ns": round(max(samples), 1),
        "ops_per_sec": round(ops_per_sec, 0),
    }


def _measure(
    fn: Callable[[], Any],
    iterations: int,
    rounds: int = 15,
    runs: int = 3,
    setup: Callable[[], None] | None = None,
) -> dict[str, float]:
    batch = max(1, iterations // rounds)
    samples: list[float] = []
    for _ in range(runs):
        fn()  # warmup per run
        for _ in range(rounds):
            if setup is not None:
                setup()
            t0 = time.perf_counter_ns()
            for _ in range(batch):
                fn()
            samples.append((time.perf_counter_ns() - t0) / batch)
    return _stats(samples)


def _measure_whole_round(
    round_fn: Callable[[], int],
    rounds: int = 9,
    runs: int = 2,
    cleanup: Callable[[], None] | None = None,
) -> dict[str, float]:
    """Measure a complete round (e.g. exact rotations or queue enqueue+drain)."""
    samples: list[float] = []
    for _ in range(runs):
        round_fn()  # warmup
        if cleanup is not None:
            cleanup()
        for _ in range(rounds):
            t0 = time.perf_counter_ns()
            count = round_fn()
            elapsed = time.perf_counter_ns() - t0
            samples.append(elapsed / count)
            if cleanup is not None:
                cleanup()
    return _stats(samples)


def _measure_mt(
    fn: Callable[[], Any], total: int, threads: int, rounds: int = 5, runs: int = 2
) -> dict[str, float]:
    per_thread = max(1, total // threads)
    samples: list[float] = []
    for _ in range(runs):
        fn()  # warmup
        for _ in range(rounds):
            barrier = threading.Barrier(threads)

            def _worker(b: threading.Barrier = barrier) -> None:
                b.wait()
                for _ in range(per_thread):
                    fn()

            workers = [threading.Thread(target=_worker) for _ in range(threads)]
            t0 = time.perf_counter_ns()
            for w in workers:
                w.start()
            for w in workers:
                w.join()
            elapsed_ns = time.perf_counter_ns() - t0
            samples.append(elapsed_ns / (per_thread * threads))
    return _stats(samples)


def _clear_dir(path: Path) -> None:
    if path.exists():
        for child in path.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    pass
    else:
        path.mkdir(parents=True, exist_ok=True)


def _bench_logly(
    iterations: int, tmp_dir: Path, runs: int, only_case: str | None
) -> dict[str, Any]:
    from logly import Logger

    results: dict[str, Any] = {}
    sample_exc = _sample_exception()
    null_stream = _NullStream()

    def _want(case: str) -> bool:
        return only_case is None or only_case == case

    if _want("filtered_out"):
        lg = Logger()
        lg.add(null_stream, level="ERROR", format="{message}")
        results["filtered_out"] = _measure(lambda: lg.info("skip {}", 1), iterations, runs=runs)
        lg.remove()

    if _want("console"):
        buf = io.StringIO()
        lg = Logger()
        lg.add(buf, level="INFO", format="{message}")
        results["console"] = _measure(
            lambda: lg.info("hello world"),
            iterations,
            runs=runs,
            setup=lambda: (buf.seek(0), buf.truncate(0)),
        )
        lg.remove()

    if _want("args_formatting"):
        lg = Logger()
        lg.add(null_stream, level="INFO", format="{message}")
        results["args_formatting"] = _measure(
            lambda: lg.info("hello {} {}", "world", 42), iterations, runs=runs
        )
        lg.remove()

    if _want("context"):
        lg = Logger().bind(user="alice", req="r1")
        lg.add(null_stream, level="INFO", format="{message} {extra[user]} {extra[req]}")
        results["context"] = _measure(lambda: lg.info("hello"), iterations, runs=runs)
        lg.remove()

    if _want("json"):
        lg = Logger()
        lg.add(null_stream, level="INFO", serialize=True)
        results["json"] = _measure(lambda: lg.info("hello {}", "world"), iterations, runs=runs)
        lg.remove()

    if _want("exception"):
        lg = Logger()
        lg.add(null_stream, level="ERROR", format="{message}")
        results["exception"] = _measure(
            lambda: lg.opt(exception=sample_exc).error("failed"),
            max(200, iterations // 4),
            runs=runs,
        )
        lg.remove()

    if _want("file"):
        fpath = tmp_dir / "logly.log"
        lg = Logger()
        lg.add(str(fpath), level="INFO", format="{message}")
        results["file"] = _measure(lambda: lg.info("hello world"), iterations, runs=runs)
        lg.complete()
        lg.remove()

    if _want("rotation"):
        rdir = tmp_dir / "logly_rot"
        rdir.mkdir(parents=True, exist_ok=True)
        rpath = rdir / "app.log"

        def _rot_round() -> int:
            lg = Logger()
            lg.add(
                str(rpath),
                level="INFO",
                format="{message}",
                rotation="64 KB",
                retention=3,
            )
            for _ in range(_ROTATION_PER_ROUND):
                lg.info(_ROTATION_PAYLOAD)
            lg.complete()
            lg.remove()
            return _ROTATION_PER_ROUND

        results["rotation"] = _measure_whole_round(
            _rot_round, rounds=7, runs=runs, cleanup=lambda: _clear_dir(rdir)
        )

    if _want("queued"):

        def _q_round() -> int:
            counter = _CountingStream()
            lg = Logger()
            lg.add(counter, level="INFO", format="{message}", enqueue=True)
            for _ in range(_QUEUED_BATCH):
                lg.info("hello")
            lg.complete()
            lg.remove()
            if counter.count != _QUEUED_BATCH:
                raise RuntimeError(f"logly dropped records: {counter.count}/{_QUEUED_BATCH}")
            return _QUEUED_BATCH

        results["queued"] = _measure_whole_round(_q_round, rounds=7, runs=runs)

    if _want("threads_1") or _want("threads_8"):
        lg = Logger()
        lg.add(null_stream, level="INFO", format="{message}")
        if _want("threads_1"):
            results["threads_1"] = _measure_mt(lambda: lg.info("mt"), iterations, 1, runs=runs)
        if _want("threads_8"):
            results["threads_8"] = _measure_mt(lambda: lg.info("mt"), iterations, 8, runs=runs)
        lg.remove()

    return results


def _bench_stdlib(
    iterations: int, tmp_dir: Path, runs: int, only_case: str | None
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    sample_exc = _sample_exception()
    null_stream = _NullStream()

    def _want(case: str) -> bool:
        return only_case is None or only_case == case

    def _make(handler: logging.Handler, level: int = logging.INFO) -> logging.Logger:
        lg = logging.getLogger(f"bench_stdlib_{id(handler)}_{time.monotonic_ns()}")
        lg.handlers = [handler]
        lg.setLevel(level)
        lg.propagate = False
        return lg

    if _want("filtered_out"):
        h = logging.StreamHandler(null_stream)
        h.setFormatter(logging.Formatter("%(message)s"))
        lg = _make(h, level=logging.ERROR)
        results["filtered_out"] = _measure(lambda: lg.info("skip %s", 1), iterations, runs=runs)

    if _want("console"):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(logging.Formatter("%(message)s"))
        lg = _make(h)
        results["console"] = _measure(
            lambda: lg.info("hello world"),
            iterations,
            runs=runs,
            setup=lambda: (buf.seek(0), buf.truncate(0)),
        )

    if _want("args_formatting"):
        h = logging.StreamHandler(null_stream)
        h.setFormatter(logging.Formatter("%(message)s"))
        lg = _make(h)
        results["args_formatting"] = _measure(
            lambda: lg.info("hello %s %s", "world", 42), iterations, runs=runs
        )

    if _want("context"):
        h = logging.StreamHandler(null_stream)
        h.setFormatter(logging.Formatter("%(message)s %(user)s %(req)s"))
        lg = _make(h)
        results["context"] = _measure(
            lambda: lg.info("hello", extra={"user": "alice", "req": "r1"}),
            iterations,
            runs=runs,
        )

    if _want("json"):

        class _JsonHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                ts = (
                    datetime.datetime.fromtimestamp(record.created)
                    .astimezone()
                    .isoformat(timespec="milliseconds")
                )
                line = json.dumps(
                    {
                        "time": ts,
                        "level": record.levelname,
                        "message": record.getMessage(),
                        "name": record.name,
                        "process": record.process,
                        "file": {"name": record.filename, "path": record.pathname},
                        "line": record.lineno,
                        "function": record.funcName,
                        "module": record.module,
                        "thread": record.threadName,
                    },
                    separators=(",", ":"),
                )
                null_stream.write(f"{line}\n")

        lg = _make(_JsonHandler())
        results["json"] = _measure(lambda: lg.info("hello %s", "world"), iterations, runs=runs)

    if _want("exception"):
        h = logging.StreamHandler(null_stream)
        h.setFormatter(logging.Formatter("%(message)s"))
        lg = _make(h)
        results["exception"] = _measure(
            lambda: lg.error("failed", exc_info=sample_exc),
            max(200, iterations // 4),
            runs=runs,
        )

    if _want("file"):
        fpath = tmp_dir / "stdlib.log"
        h_file = logging.FileHandler(fpath, encoding="utf-8")
        h_file.setFormatter(logging.Formatter("%(message)s"))
        lg = _make(h_file)
        results["file"] = _measure(lambda: lg.info("hello world"), iterations, runs=runs)
        h_file.close()

    if _want("rotation"):
        rdir = tmp_dir / "stdlib_rot"
        rdir.mkdir(parents=True, exist_ok=True)
        rpath = rdir / "app.log"

        def _rot_round() -> int:
            h_rot = logging.handlers.RotatingFileHandler(
                rpath, maxBytes=_ROTATION_MAX_BYTES, backupCount=3, encoding="utf-8"
            )
            h_rot.setFormatter(logging.Formatter("%(message)s"))
            lg = _make(h_rot)
            for _ in range(_ROTATION_PER_ROUND):
                lg.info(_ROTATION_PAYLOAD)
            h_rot.close()
            return _ROTATION_PER_ROUND

        results["rotation"] = _measure_whole_round(
            _rot_round, rounds=7, runs=runs, cleanup=lambda: _clear_dir(rdir)
        )

    if _want("queued"):

        def _q_round() -> int:
            counter = _CountingStream()
            h_q = logging.StreamHandler(counter)
            h_q.setFormatter(logging.Formatter("%(message)s"))
            q: queue.SimpleQueue[logging.LogRecord] = queue.SimpleQueue()
            qh = logging.handlers.QueueHandler(q)
            ql = logging.handlers.QueueListener(q, h_q)
            ql.start()
            lg = _make(qh)
            for _ in range(_QUEUED_BATCH):
                lg.info("hello")
            ql.stop()
            if counter.count != _QUEUED_BATCH:
                raise RuntimeError(f"stdlib dropped records: {counter.count}/{_QUEUED_BATCH}")
            return _QUEUED_BATCH

        results["queued"] = _measure_whole_round(_q_round, rounds=7, runs=runs)

    if _want("threads_1") or _want("threads_8"):
        h = logging.StreamHandler(null_stream)
        h.setFormatter(logging.Formatter("%(message)s"))
        lg = _make(h)
        if _want("threads_1"):
            results["threads_1"] = _measure_mt(lambda: lg.info("mt"), iterations, 1, runs=runs)
        if _want("threads_8"):
            results["threads_8"] = _measure_mt(lambda: lg.info("mt"), iterations, 8, runs=runs)

    return results


def _bench_loguru(
    iterations: int, tmp_dir: Path, runs: int, only_case: str | None
) -> dict[str, Any] | None:
    try:
        from loguru import logger as loguru_logger
    except ImportError:
        return None

    results: dict[str, Any] = {}
    sample_exc = _sample_exception()
    null_stream = _NullStream()

    def _want(case: str) -> bool:
        return only_case is None or only_case == case

    loguru_logger.remove()

    if _want("filtered_out"):
        sid = loguru_logger.add(null_stream, level="ERROR", format="{message}")
        results["filtered_out"] = _measure(
            lambda: loguru_logger.info("skip {}", 1), iterations, runs=runs
        )
        loguru_logger.remove(sid)

    if _want("console"):
        buf = io.StringIO()
        sid = loguru_logger.add(buf, level="INFO", format="{message}")
        results["console"] = _measure(
            lambda: loguru_logger.info("hello world"),
            iterations,
            runs=runs,
            setup=lambda: (buf.seek(0), buf.truncate(0)),
        )
        loguru_logger.remove(sid)

    if _want("args_formatting"):
        sid = loguru_logger.add(null_stream, level="INFO", format="{message}")
        results["args_formatting"] = _measure(
            lambda: loguru_logger.info("hello {} {}", "world", 42),
            iterations,
            runs=runs,
        )
        loguru_logger.remove(sid)

    if _want("context"):
        sid = loguru_logger.add(
            null_stream, level="INFO", format="{message} {extra[user]} {extra[req]}"
        )
        bound = loguru_logger.bind(user="alice", req="r1")
        results["context"] = _measure(lambda: bound.info("hello"), iterations, runs=runs)
        loguru_logger.remove(sid)

    if _want("json"):
        sid = loguru_logger.add(null_stream, level="INFO", serialize=True)
        results["json"] = _measure(
            lambda: loguru_logger.info("hello {}", "world"), iterations, runs=runs
        )
        loguru_logger.remove(sid)

    if _want("exception"):
        sid = loguru_logger.add(null_stream, level="ERROR", format="{message}")
        results["exception"] = _measure(
            lambda: loguru_logger.opt(exception=sample_exc).error("failed"),
            max(200, iterations // 4),
            runs=runs,
        )
        loguru_logger.remove(sid)

    if _want("file"):
        fpath = tmp_dir / "loguru.log"
        sid = loguru_logger.add(str(fpath), level="INFO", format="{message}")
        results["file"] = _measure(lambda: loguru_logger.info("hello world"), iterations, runs=runs)
        loguru_logger.remove(sid)

    if _want("rotation"):
        rdir = tmp_dir / "loguru_rot"
        rdir.mkdir(parents=True, exist_ok=True)
        rpath = rdir / "app.log"

        def _rot_round() -> int:
            sid = loguru_logger.add(
                str(rpath),
                level="INFO",
                format="{message}",
                rotation=_ROTATION_MAX_BYTES,
                retention=3,
            )
            for _ in range(_ROTATION_PER_ROUND):
                loguru_logger.info(_ROTATION_PAYLOAD)
            loguru_logger.remove(sid)
            return _ROTATION_PER_ROUND

        results["rotation"] = _measure_whole_round(
            _rot_round, rounds=7, runs=runs, cleanup=lambda: _clear_dir(rdir)
        )

    if _want("queued"):

        def _q_round() -> int:
            counter = _CountingStream()
            sid = loguru_logger.add(counter, level="INFO", format="{message}", enqueue=True)
            for _ in range(_QUEUED_BATCH):
                loguru_logger.info("hello")
            loguru_logger.complete()
            loguru_logger.remove(sid)
            if counter.count != _QUEUED_BATCH:
                raise RuntimeError(f"loguru dropped records: {counter.count}/{_QUEUED_BATCH}")
            return _QUEUED_BATCH

        results["queued"] = _measure_whole_round(_q_round, rounds=7, runs=runs)

    if _want("threads_1") or _want("threads_8"):
        sid = loguru_logger.add(null_stream, level="INFO", format="{message}")
        if _want("threads_1"):
            results["threads_1"] = _measure_mt(
                lambda: loguru_logger.info("mt"), iterations, 1, runs=runs
            )
        if _want("threads_8"):
            results["threads_8"] = _measure_mt(
                lambda: loguru_logger.info("mt"), iterations, 8, runs=runs
            )
        loguru_logger.remove(sid)

    return results


def _bench_structlog(
    iterations: int, _tmp_dir: Path, runs: int, only_case: str | None
) -> dict[str, Any] | None:
    try:
        import structlog
    except ImportError:
        return None

    results: dict[str, Any] = {}
    null_stream = _NullStream()

    def _want(case: str) -> bool:
        return only_case is None or only_case == case

    def _plain_renderer(_logger: Any, _name: str, ed: dict[str, Any]) -> str:
        return str(ed["event"])

    def _args_renderer(_logger: Any, _name: str, ed: dict[str, Any]) -> str:
        return f"{ed['event']} {ed['a']} {ed['b']}"

    def _ctx_renderer(_logger: Any, _name: str, ed: dict[str, Any]) -> str:
        return f"{ed['event']} {ed['user']} {ed['req']}"

    def _envelope_proc(_logger: Any, _name: str, ed: dict[str, Any]) -> dict[str, Any]:
        pathname = str(ed.get("pathname", ""))
        return {
            "time": ed.get("timestamp", ""),
            "level": str(ed.get("level", "")).upper(),
            "message": f"{ed['event']} {ed['target']}" if "target" in ed else str(ed["event"]),
            "name": "structlog",
            "process": _PROCESS_ID,
            "file": {"name": os.path.basename(pathname), "path": pathname},
            "line": ed.get("lineno", 0),
            "function": ed.get("func_name", ""),
            "module": ed.get("module", ""),
            "thread": threading.current_thread().name,
        }

    if _want("filtered_out"):
        structlog.configure(
            processors=[_plain_renderer],
            wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR),
            logger_factory=lambda: structlog.PrintLogger(null_stream),
        )
        sl = structlog.get_logger()
        results["filtered_out"] = _measure(lambda: sl.info("skip"), iterations, runs=runs)

    if _want("console"):
        buf = io.StringIO()
        structlog.configure(
            processors=[_plain_renderer],
            wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
            logger_factory=lambda: structlog.PrintLogger(buf),
        )
        sl = structlog.get_logger()
        results["console"] = _measure(
            lambda: sl.info("hello world"),
            iterations,
            runs=runs,
            setup=lambda: (buf.seek(0), buf.truncate(0)),
        )

    if _want("args_formatting"):
        structlog.configure(
            processors=[_args_renderer],
            wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
            logger_factory=lambda: structlog.PrintLogger(null_stream),
        )
        sl = structlog.get_logger()
        results["args_formatting"] = _measure(
            lambda: sl.info("hello", a="world", b=42), iterations, runs=runs
        )

    if _want("context"):
        structlog.configure(
            processors=[_ctx_renderer],
            wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
            logger_factory=lambda: structlog.PrintLogger(null_stream),
        )
        bound = structlog.get_logger().bind(user="alice", req="r1")
        results["context"] = _measure(lambda: bound.info("hello"), iterations, runs=runs)

    if _want("json"):
        structlog.configure(
            processors=[
                structlog.processors.add_log_level,
                structlog.processors.TimeStamper(fmt="iso", utc=False),
                structlog.processors.CallsiteParameterAdder(
                    {
                        structlog.processors.CallsiteParameter.PATHNAME,
                        structlog.processors.CallsiteParameter.LINENO,
                        structlog.processors.CallsiteParameter.FUNC_NAME,
                        structlog.processors.CallsiteParameter.MODULE,
                    }
                ),
                _envelope_proc,
                structlog.processors.JSONRenderer(separators=(",", ":")),
            ],
            wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
            logger_factory=lambda: structlog.PrintLogger(null_stream),
        )
        sl = structlog.get_logger()
        results["json"] = _measure(lambda: sl.info("hello", target="world"), iterations, runs=runs)

    if _want("threads_1") or _want("threads_8"):
        structlog.configure(
            processors=[_plain_renderer],
            wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
            logger_factory=lambda: structlog.PrintLogger(null_stream),
        )
        sl = structlog.get_logger()
        if _want("threads_1"):
            results["threads_1"] = _measure_mt(lambda: sl.info("mt"), iterations, 1, runs=runs)
        if _want("threads_8"):
            results["threads_8"] = _measure_mt(lambda: sl.info("mt"), iterations, 8, runs=runs)

    for k in ("file", "exception", "rotation", "queued"):
        if _want(k):
            results[k] = "n/a"
    return results


def _bench_picologging(
    iterations: int, tmp_dir: Path, runs: int, only_case: str | None
) -> dict[str, Any] | None:
    try:
        import picologging
        import picologging.handlers
    except ImportError:
        return None

    results: dict[str, Any] = {}
    null_stream = _NullStream()
    sample_exc = _sample_exception()

    def _want(case: str) -> bool:
        return only_case is None or only_case == case

    def _make(handler: Any, level: int = picologging.INFO) -> Any:
        lg = picologging.getLogger(f"bench_pico_{id(handler)}_{time.monotonic_ns()}")
        lg.handlers = [handler]
        lg.setLevel(level)
        lg.propagate = False
        return lg

    if _want("filtered_out"):
        h = picologging.StreamHandler(null_stream)
        h.setFormatter(picologging.Formatter("%(message)s"))
        lg = _make(h, level=picologging.ERROR)
        results["filtered_out"] = _measure(lambda: lg.info("skip %s", 1), iterations, runs=runs)

    if _want("console"):
        buf = io.StringIO()
        h = picologging.StreamHandler(buf)
        h.setFormatter(picologging.Formatter("%(message)s"))
        lg = _make(h)
        results["console"] = _measure(
            lambda: lg.info("hello world"),
            iterations,
            runs=runs,
            setup=lambda: (buf.seek(0), buf.truncate(0)),
        )

    if _want("args_formatting"):
        h = picologging.StreamHandler(null_stream)
        h.setFormatter(picologging.Formatter("%(message)s"))
        lg = _make(h)
        results["args_formatting"] = _measure(
            lambda: lg.info("hello %s %s", "world", 42), iterations, runs=runs
        )

    if _want("exception"):
        h = picologging.StreamHandler(null_stream)
        try:
            h.setFormatter(picologging.Formatter("%(message)s"))
            lg = _make(h)
            results["exception"] = _measure(
                lambda: lg.error("failed", exc_info=sample_exc),
                max(200, iterations // 4),
                runs=runs,
            )
        except Exception:
            results["exception"] = "n/a"

    if _want("file"):
        fpath = tmp_dir / "pico.log"
        h_file = picologging.FileHandler(str(fpath), encoding="utf-8")
        h_file.setFormatter(picologging.Formatter("%(message)s"))
        lg = _make(h_file)
        results["file"] = _measure(lambda: lg.info("hello world"), iterations, runs=runs)
        h_file.close()

    if _want("rotation"):
        rdir = tmp_dir / "pico_rot"
        rdir.mkdir(parents=True, exist_ok=True)
        rpath = rdir / "app.log"

        def _rot_round() -> int:
            h_rot = picologging.handlers.RotatingFileHandler(
                str(rpath),
                maxBytes=_ROTATION_MAX_BYTES,
                backupCount=3,
                encoding="utf-8",
            )
            h_rot.setFormatter(picologging.Formatter("%(message)s"))
            lg = _make(h_rot)
            for _ in range(_ROTATION_PER_ROUND):
                lg.info(_ROTATION_PAYLOAD)
            h_rot.close()
            return _ROTATION_PER_ROUND

        results["rotation"] = _measure_whole_round(
            _rot_round, rounds=7, runs=runs, cleanup=lambda: _clear_dir(rdir)
        )

    if _want("queued"):

        def _q_round() -> int:
            counter = _CountingStream()
            h_q = picologging.StreamHandler(counter)
            h_q.setFormatter(picologging.Formatter("%(message)s"))
            q: queue.SimpleQueue[Any] = queue.SimpleQueue()
            qh = picologging.handlers.QueueHandler(q)
            ql = picologging.handlers.QueueListener(q, h_q)
            ql.start()
            lg = _make(qh)
            for _ in range(_QUEUED_BATCH):
                lg.info("hello")
            ql.stop()
            if counter.count != _QUEUED_BATCH:
                raise RuntimeError(f"picologging dropped records: {counter.count}/{_QUEUED_BATCH}")
            return _QUEUED_BATCH

        results["queued"] = _measure_whole_round(_q_round, rounds=7, runs=runs)

    if _want("threads_1") or _want("threads_8"):
        h = picologging.StreamHandler(null_stream)
        h.setFormatter(picologging.Formatter("%(message)s"))
        lg = _make(h)
        if _want("threads_1"):
            results["threads_1"] = _measure_mt(lambda: lg.info("mt"), iterations, 1, runs=runs)
        if _want("threads_8"):
            results["threads_8"] = _measure_mt(lambda: lg.info("mt"), iterations, 8, runs=runs)

    for k in ("json", "context"):
        if _want(k):
            results[k] = "n/a"
    return results


def _arg_value(flag: str, default: str | None = None) -> str | None:
    if flag in sys.argv:
        idx = sys.argv.index(flag)
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1]
    return default


def main() -> None:
    iterations = int(_arg_value("--iterations", "5000") or "5000")
    runs = int(_arg_value("--runs", "3") or "3")
    out_path = Path(_arg_value("--out", "benchmarks/results.json") or "benchmarks/results.json")
    only_lib = _arg_value("--only")
    only_case = _arg_value("--case")

    tmp_dir = Path(tempfile.mkdtemp(prefix="logly_bench_"))
    try:
        all_results: dict[str, Any] = {}
        runners: tuple[tuple[str, Callable[..., dict[str, Any] | None]], ...] = (
            ("logly", _bench_logly),
            ("stdlib", _bench_stdlib),
            ("loguru", _bench_loguru),
            ("structlog", _bench_structlog),
            ("picologging", _bench_picologging),
        )
        for name, fn in runners:
            if only_lib and name != only_lib:
                continue
            res = fn(iterations, tmp_dir, runs, only_case)
            if res is not None:
                all_results[name] = res
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    cases = [
        "filtered_out",
        "console",
        "file",
        "json",
        "args_formatting",
        "context",
        "exception",
        "rotation",
        "queued",
        "threads_1",
        "threads_8",
    ]
    if only_case:
        cases = [only_case]
    libs = list(all_results.keys())
    header = "| Case | " + " | ".join(libs) + " |"
    sep = "|---|" + "|".join("---:" for _ in libs) + "|"
    print(header)
    print(sep)
    for case in cases:
        cells = []
        for lib in libs:
            val = all_results[lib].get(case, "n/a")
            cells.append(
                "n/a" if val == "n/a" else f"{val['median_ns']:.1f} ns (±{val['stdev_ns']:.1f})"
            )
        print(f"| `{case}` | " + " | ".join(cells) + " |")

    peak_rss = _peak_rss_mb()
    report = {
        "meta": {
            "python": platform.python_version(),
            "os": platform.platform(),
            "cpu": platform.processor() or platform.machine(),
            "iterations": iterations,
            "runs": runs,
            "rotation_max_bytes": _ROTATION_MAX_BYTES,
            "rotation_per_round": _ROTATION_PER_ROUND,
            "queued_batch": _QUEUED_BATCH,
            "peak_rss_mib": round(peak_rss, 2),
            "versions": {lib: _pkg_version(lib) for lib in libs},
        },
        "results": all_results,
    }
    if only_lib is None and only_case is None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nSaved raw results to {out_path} (peak RSS: {peak_rss:.2f} MiB)")


if __name__ == "__main__":
    main()
