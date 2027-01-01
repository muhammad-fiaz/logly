"""Cross-library logging benchmark suite for Logly.

Usage:
    python benchmarks/compare.py [--iterations N] [--out benchmarks/results.json]

Compares logly, stdlib logging, loguru, structlog, and picologging on
equivalent work (same output text, destination, level, and flushing).
Reports median ns/call, spread (stdev), throughput (calls/s), and peak
RSS, and writes raw JSON metadata with Python, OS, CPU, and versions.
"""

from __future__ import annotations

import io
import json
import logging
import logging.handlers
import platform
import queue
import statistics
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any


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


def _measure(fn: Callable[[], Any], iterations: int, rounds: int = 15) -> dict[str, float]:
    fn()  # warmup
    batch = max(1, iterations // rounds)
    samples: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter_ns()
        for _ in range(batch):
            fn()
        samples.append((time.perf_counter_ns() - t0) / batch)
    median_ns = statistics.median(samples)
    stdev_ns = statistics.stdev(samples) if len(samples) > 1 else 0.0
    ops_per_sec = 1e9 / median_ns if median_ns > 0 else 0.0
    return {
        "median_ns": round(median_ns, 1),
        "stdev_ns": round(stdev_ns, 1),
        "ops_per_sec": round(ops_per_sec, 0),
    }


def _measure_mt(fn: Callable[[], Any], total: int, threads: int) -> dict[str, float]:
    per_thread = max(1, total // threads)
    t0 = time.perf_counter_ns()
    workers = [
        threading.Thread(target=lambda: [fn() for _ in range(per_thread)]) for _ in range(threads)
    ]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    elapsed_ns = time.perf_counter_ns() - t0
    actual = per_thread * threads
    median_ns = elapsed_ns / actual
    return {
        "median_ns": round(median_ns, 1),
        "stdev_ns": 0.0,
        "ops_per_sec": round(1e9 / median_ns if median_ns > 0 else 0.0, 0),
    }


def _bench_logly(iterations: int, tmp_dir: Path) -> dict[str, Any]:
    from logly import Logger

    results: dict[str, Any] = {}
    sample_exc = ValueError("boom")

    def _discard(_msg: str) -> None:
        pass

    lg_filt = Logger()
    lg_filt.add(_discard, level="ERROR", format="{message}")
    results["filtered_out"] = _measure(lambda: lg_filt.info("skip {}", 1), iterations)
    lg_filt.remove()

    buf = io.StringIO()
    lg_con = Logger()
    lg_con.add(buf, level="INFO", format="{message}")
    results["console"] = _measure(lambda: lg_con.info("hello world"), iterations)
    lg_con.remove()

    lg_args = Logger()
    lg_args.add(_discard, level="INFO", format="{message}")
    results["args_formatting"] = _measure(
        lambda: lg_args.info("hello {} {}", "world", 42), iterations
    )
    lg_args.remove()

    lg_ctx = Logger().bind(user="alice", req="r1")
    lg_ctx.add(_discard, level="INFO", format="{message}")
    results["context"] = _measure(lambda: lg_ctx.info("hello"), iterations)
    lg_ctx.remove()

    lg_json = Logger()
    lg_json.add(_discard, level="INFO", serialize=True)
    results["json"] = _measure(lambda: lg_json.info("hello {}", "world"), iterations)
    lg_json.remove()

    lg_exc = Logger()
    lg_exc.add(_discard, level="ERROR", format="{message}")
    results["exception"] = _measure(
        lambda: lg_exc.opt(exception=sample_exc).error("failed"), max(100, iterations // 5)
    )
    lg_exc.remove()

    fpath = tmp_dir / "logly.log"
    lg_file = Logger()
    lg_file.add(str(fpath), level="INFO", format="{message}")
    results["file"] = _measure(lambda: lg_file.info("hello world"), iterations)
    lg_file.complete()
    lg_file.remove()

    rpath = tmp_dir / "logly_rot.log"
    lg_rot = Logger()
    lg_rot.add(str(rpath), level="INFO", format="{message}", rotation="64 KB", retention=3)
    payload = "r" * 512
    results["rotation"] = _measure(lambda: lg_rot.info(payload), max(100, iterations // 5))
    lg_rot.complete()
    lg_rot.remove()

    lg_q = Logger()
    lg_q.add(_discard, level="INFO", format="{message}", enqueue=True)
    t0 = time.perf_counter_ns()
    for _ in range(iterations):
        try:
            lg_q.info("hello")
        except RuntimeError:
            pass
    lg_q.complete()
    elapsed = time.perf_counter_ns() - t0
    lg_q.remove()
    results["queued"] = {
        "median_ns": round(elapsed / iterations, 1),
        "stdev_ns": 0.0,
        "ops_per_sec": round(1e9 * iterations / elapsed if elapsed > 0 else 0.0, 0),
    }

    lg_mt = Logger()
    lg_mt.add(_discard, level="INFO", format="{message}")
    results["threads_1"] = _measure_mt(lambda: lg_mt.info("mt"), iterations, 1)
    results["threads_8"] = _measure_mt(lambda: lg_mt.info("mt"), iterations, 8)
    lg_mt.remove()

    return results


def _bench_stdlib(iterations: int, tmp_dir: Path) -> dict[str, Any]:
    results: dict[str, Any] = {}
    sample_exc = ValueError("boom")

    class _DiscardHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            self.format(record)

    def _make(handler: logging.Handler, level: int = logging.INFO) -> logging.Logger:
        lg = logging.getLogger(f"bench_stdlib_{id(handler)}")
        lg.handlers = [handler]
        lg.setLevel(level)
        lg.propagate = False
        return lg

    h_filt = _DiscardHandler(level=logging.ERROR)
    h_filt.setFormatter(logging.Formatter("%(message)s"))
    lg_filt = _make(h_filt, level=logging.ERROR)
    results["filtered_out"] = _measure(lambda: lg_filt.info("skip %s", 1), iterations)

    buf = io.StringIO()
    h_con = logging.StreamHandler(buf)
    h_con.setFormatter(logging.Formatter("%(message)s"))
    lg_con = _make(h_con)
    results["console"] = _measure(lambda: lg_con.info("hello world"), iterations)

    h_args = _DiscardHandler()
    h_args.setFormatter(logging.Formatter("%(message)s"))
    lg_args = _make(h_args)
    results["args_formatting"] = _measure(
        lambda: lg_args.info("hello %s %s", "world", 42), iterations
    )

    lg_ctx = _make(h_args)
    results["context"] = _measure(
        lambda: lg_ctx.info("hello", extra={"user": "alice", "req": "r1"}), iterations
    )

    class _JsonHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            json.dumps({"level": record.levelname, "message": record.getMessage()})

    lg_json = _make(_JsonHandler())
    results["json"] = _measure(lambda: lg_json.info("hello %s", "world"), iterations)

    lg_exc = _make(h_args)
    results["exception"] = _measure(
        lambda: lg_exc.error("failed", exc_info=sample_exc), max(100, iterations // 5)
    )

    fpath = tmp_dir / "stdlib.log"
    h_file = logging.FileHandler(fpath, encoding="utf-8")
    h_file.setFormatter(logging.Formatter("%(message)s"))
    lg_file = _make(h_file)
    results["file"] = _measure(lambda: lg_file.info("hello world"), iterations)
    h_file.close()

    rpath = tmp_dir / "stdlib_rot.log"
    h_rot = logging.handlers.RotatingFileHandler(rpath, maxBytes=65536, backupCount=3)
    h_rot.setFormatter(logging.Formatter("%(message)s"))
    lg_rot = _make(h_rot)
    payload = "r" * 512
    results["rotation"] = _measure(lambda: lg_rot.info(payload), max(100, iterations // 5))
    h_rot.close()

    q: queue.SimpleQueue[logging.LogRecord] = queue.SimpleQueue()
    qh = logging.handlers.QueueHandler(q)
    ql = logging.handlers.QueueListener(q, h_args)
    ql.start()
    lg_q = _make(qh)
    t0 = time.perf_counter_ns()
    for _ in range(iterations):
        lg_q.info("hello")
    ql.stop()
    elapsed = time.perf_counter_ns() - t0
    results["queued"] = {
        "median_ns": round(elapsed / iterations, 1),
        "stdev_ns": 0.0,
        "ops_per_sec": round(1e9 * iterations / elapsed if elapsed > 0 else 0.0, 0),
    }

    lg_mt = _make(h_args)
    results["threads_1"] = _measure_mt(lambda: lg_mt.info("mt"), iterations, 1)
    results["threads_8"] = _measure_mt(lambda: lg_mt.info("mt"), iterations, 8)
    return results


def _bench_loguru(iterations: int, tmp_dir: Path) -> dict[str, Any] | None:
    try:
        from loguru import logger as loguru_logger
    except ImportError:
        return None

    results: dict[str, Any] = {}
    sample_exc = ValueError("boom")

    def _discard(_msg: str) -> None:
        pass

    loguru_logger.remove()
    sid = loguru_logger.add(_discard, level="ERROR", format="{message}")
    results["filtered_out"] = _measure(lambda: loguru_logger.info("skip {}", 1), iterations)
    loguru_logger.remove(sid)

    buf = io.StringIO()
    sid = loguru_logger.add(buf, level="INFO", format="{message}")
    results["console"] = _measure(lambda: loguru_logger.info("hello world"), iterations)
    loguru_logger.remove(sid)

    sid = loguru_logger.add(_discard, level="INFO", format="{message}")
    results["args_formatting"] = _measure(
        lambda: loguru_logger.info("hello {} {}", "world", 42), iterations
    )
    bound = loguru_logger.bind(user="alice", req="r1")
    results["context"] = _measure(lambda: bound.info("hello"), iterations)
    results["exception"] = _measure(
        lambda: loguru_logger.opt(exception=sample_exc).error("failed"), max(100, iterations // 5)
    )
    results["threads_1"] = _measure_mt(lambda: loguru_logger.info("mt"), iterations, 1)
    results["threads_8"] = _measure_mt(lambda: loguru_logger.info("mt"), iterations, 8)
    loguru_logger.remove(sid)

    sid = loguru_logger.add(_discard, level="INFO", serialize=True)
    results["json"] = _measure(lambda: loguru_logger.info("hello {}", "world"), iterations)
    loguru_logger.remove(sid)

    fpath = tmp_dir / "loguru.log"
    sid = loguru_logger.add(str(fpath), level="INFO", format="{message}")
    results["file"] = _measure(lambda: loguru_logger.info("hello world"), iterations)
    loguru_logger.remove(sid)

    rpath = tmp_dir / "loguru_rot.log"
    sid = loguru_logger.add(
        str(rpath), level="INFO", format="{message}", rotation="64 KB", retention=3
    )
    payload = "r" * 512
    results["rotation"] = _measure(lambda: loguru_logger.info(payload), max(100, iterations // 5))
    loguru_logger.remove(sid)

    sid = loguru_logger.add(_discard, level="INFO", format="{message}", enqueue=True)
    t0 = time.perf_counter_ns()
    for _ in range(iterations):
        loguru_logger.info("hello")
    loguru_logger.complete()
    elapsed = time.perf_counter_ns() - t0
    loguru_logger.remove(sid)
    results["queued"] = {
        "median_ns": round(elapsed / iterations, 1),
        "stdev_ns": 0.0,
        "ops_per_sec": round(1e9 * iterations / elapsed if elapsed > 0 else 0.0, 0),
    }
    return results


def _bench_structlog(iterations: int, _tmp_dir: Path) -> dict[str, Any] | None:
    try:
        import structlog
    except ImportError:
        return None

    results: dict[str, Any] = {}

    class _NullLogger:
        def msg(self, _message: str) -> None:
            pass

        info = debug = warning = error = msg

    def _plain_renderer(_logger: Any, _name: str, event_dict: dict[str, Any]) -> str:
        return str(event_dict["event"])

    buf = io.StringIO()
    structlog.configure(
        processors=[_plain_renderer],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=lambda: structlog.PrintLogger(buf),
    )
    sl_con = structlog.get_logger()
    results["console"] = _measure(lambda: sl_con.info("hello world"), iterations)

    structlog.configure(
        processors=[structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR),
        logger_factory=lambda: _NullLogger(),
    )
    sl_filt = structlog.get_logger()
    results["filtered_out"] = _measure(lambda: sl_filt.info("skip"), iterations)

    structlog.configure(
        processors=[structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=lambda: _NullLogger(),
    )
    sl = structlog.get_logger()
    results["json"] = _measure(lambda: sl.info("hello", target="world"), iterations)
    results["args_formatting"] = _measure(lambda: sl.info("hello", a="world", b=42), iterations)
    bound = sl.bind(user="alice", req="r1")
    results["context"] = _measure(lambda: bound.info("hello"), iterations)
    results["threads_1"] = _measure_mt(lambda: sl.info("mt"), iterations, 1)
    results["threads_8"] = _measure_mt(lambda: sl.info("mt"), iterations, 8)
    for k in ("file", "exception", "rotation", "queued"):
        results[k] = "n/a"
    return results


def _bench_picologging(iterations: int, tmp_dir: Path) -> dict[str, Any] | None:
    try:
        import picologging
    except ImportError:
        return None

    results: dict[str, Any] = {}

    class _DiscardHandler(picologging.Handler):
        def emit(self, record: Any) -> None:
            self.format(record)

    h_filt = _DiscardHandler(level=picologging.ERROR)
    h_filt.setFormatter(picologging.Formatter("%(message)s"))
    lg_filt = picologging.getLogger("bench_pico_filt")
    lg_filt.handlers = [h_filt]
    lg_filt.setLevel(picologging.ERROR)
    lg_filt.propagate = False
    results["filtered_out"] = _measure(lambda: lg_filt.info("skip %s", 1), iterations)

    buf = io.StringIO()
    h_con = picologging.StreamHandler(buf)
    h_con.setFormatter(picologging.Formatter("%(message)s"))
    lg_con = picologging.getLogger("bench_pico_con")
    lg_con.handlers = [h_con]
    lg_con.setLevel(picologging.INFO)
    lg_con.propagate = False
    results["console"] = _measure(lambda: lg_con.info("hello world"), iterations)

    h_args = _DiscardHandler()
    h_args.setFormatter(picologging.Formatter("%(message)s"))
    lg_args = picologging.getLogger("bench_pico_args")
    lg_args.handlers = [h_args]
    lg_args.setLevel(picologging.INFO)
    lg_args.propagate = False
    results["args_formatting"] = _measure(
        lambda: lg_args.info("hello %s %s", "world", 42), iterations
    )
    results["threads_1"] = _measure_mt(lambda: lg_args.info("mt"), iterations, 1)
    results["threads_8"] = _measure_mt(lambda: lg_args.info("mt"), iterations, 8)
    for k in ("json", "context", "exception", "file", "rotation", "queued"):
        results[k] = "n/a"
    return results


def main() -> None:
    iterations = (
        int(sys.argv[sys.argv.index("--iterations") + 1]) if "--iterations" in sys.argv else 2000
    )
    out_path = (
        Path(sys.argv[sys.argv.index("--out") + 1])
        if "--out" in sys.argv
        else Path("benchmarks/results.json")
    )

    tmp_dir = Path(tempfile.mkdtemp())
    all_results: dict[str, Any] = {}
    for name, fn in (
        ("logly", _bench_logly),
        ("stdlib", _bench_stdlib),
        ("loguru", _bench_loguru),
        ("structlog", _bench_structlog),
        ("picologging", _bench_picologging),
    ):
        res = fn(iterations, tmp_dir)
        if res is not None:
            all_results[name] = res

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
    libs = list(all_results.keys())
    header = "| Case | " + " | ".join(libs) + " |"
    sep = "|---|" + "|".join("---:" for _ in libs) + "|"
    print(header)
    print(sep)
    for case in cases:
        cells = []
        for lib in libs:
            val = all_results[lib].get(case, "n/a")
            cells.append("n/a" if val == "n/a" else f"{val['median_ns']:.1f} ns")
        print(f"| `{case}` | " + " | ".join(cells) + " |")

    peak_rss = _peak_rss_mb()
    report = {
        "meta": {
            "python": platform.python_version(),
            "os": platform.platform(),
            "cpu": platform.processor() or platform.machine(),
            "iterations": iterations,
            "peak_rss_mib": round(peak_rss, 2),
            "versions": {lib: _pkg_version(lib) for lib in libs},
        },
        "results": all_results,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nSaved raw results to {out_path} (peak RSS: {peak_rss:.2f} MiB)")


if __name__ == "__main__":
    main()
