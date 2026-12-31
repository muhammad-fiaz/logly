"""Micro-benchmarks for the Logly hot path (stdlib only).

Usage:
    python benchmarks/micro.py [--iterations N]

Reports median nanoseconds per log call for disabled, console, file,
formatted, JSON, lazy, bound-context, and enqueue logging.
"""

from __future__ import annotations

import gc
import io
import os
import statistics
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path


def _peak_rss_mb() -> float:
    """Return process peak RSS / working set in MiB when available."""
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


def _bench(label: str, iterations: int, func) -> float:
    func()  # warmup
    samples: list[float] = []
    batch = max(1, iterations // 20)
    for _ in range(20):
        start = time.perf_counter_ns()
        for _ in range(batch):
            func()
        samples.append((time.perf_counter_ns() - start) / batch)
    med = statistics.median(samples)
    print(f"{label:28s} {med:12.1f} ns/call")
    return med


def main() -> None:
    iterations = (
        int(sys.argv[sys.argv.index("--iterations") + 1]) if "--iterations" in sys.argv else 2000
    )

    t_imp0 = time.perf_counter_ns()
    import logly
    from logly import Logger

    t_imp1 = time.perf_counter_ns()
    print(f"import logly                 {(t_imp1 - t_imp0) / 1e6:12.2f} ms")
    pkg_dir = Path(logly.__file__).parent
    pyd_files = list(pkg_dir.glob("_logly*"))
    if pyd_files:
        print(
            f"extension size               {pyd_files[0].stat().st_size / 1024:12.1f} KiB ({pyd_files[0].name})"
        )

    def discard(_msg: str) -> None:
        pass

    quiet = Logger()
    quiet.disable("logly")
    _bench("disabled logger", iterations, lambda: quiet.info("hidden {}", 1))

    filtered = Logger()
    filtered.add(discard, level="ERROR", format="{message}")
    _bench("filtered-out call", iterations, lambda: filtered.info("skip {}", 1))

    plain = Logger()
    plain.add(discard, format="{message}")
    _bench("console callback", iterations, lambda: plain.info("hello {}", "world"))

    formatted = Logger()
    formatted.add(discard)
    _bench("default format", iterations, lambda: formatted.info("hello {}", "world"))

    json_log = Logger()
    json_log.add(discard, serialize=True)
    _bench("json serialize", iterations, lambda: json_log.info("hello {}", "world"))

    exc_log = Logger()
    exc_log.add(discard, format="{message}")
    sample_exc = ValueError("boom")
    _bench(
        "exception object",
        max(200, iterations // 5),
        lambda: exc_log.opt(exception=sample_exc).error("err"),
    )

    lazy = Logger()
    lazy.add(discard, format="{message}")
    _bench("lazy argument", iterations, lambda: lazy.opt(lazy=True).info("v=[{}]", lambda: "x"))

    bound = Logger().bind(user="alice", request="r1")
    bound.add(discard, format="{message}")
    _bench("bound context", iterations, lambda: bound.info("hello"))

    many_sinks = Logger()
    for _ in range(8):
        many_sinks.add(discard, format="{level} | {message}")
    _bench(
        "8 sinks same record", max(200, iterations // 2), lambda: many_sinks.info("fanout {}", 1)
    )

    large_msg = "x" * 16384
    large_log = Logger()
    large_log.add(discard, format="{message}")
    _bench("large message (16 KiB)", max(200, iterations // 5), lambda: large_log.info(large_msg))

    def _mt_bench() -> None:
        mt_log = Logger()
        mt_log.add(discard, format="{message}")
        per_thread = max(100, iterations // 4)
        threads = [
            threading.Thread(target=lambda: [mt_log.info("mt {}", i) for i in range(per_thread)])
            for _ in range(4)
        ]
        t0 = time.perf_counter_ns()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        total = per_thread * 4
        print(f"{'4 threads concurrent':28s} {(time.perf_counter_ns() - t0) / total:12.1f} ns/call")

    _mt_bench()

    tmp_dir = Path(tempfile.mkdtemp())
    tmp = tmp_dir / "bench.log"
    file_log = Logger()
    file_log.add(str(tmp), format="{message}")
    _bench("file sink", iterations, lambda: file_log.info("hello {}", "world"))
    file_log.complete()
    file_log.remove()

    rot_path = tmp_dir / "rot.log"
    rot_log = Logger()
    rot_log.add(
        str(rot_path), format="{message}", rotation="64 KB", retention=3, compression="gzip"
    )
    rot_payload = "r" * 1024
    t_rot0 = time.perf_counter_ns()
    for _ in range(200):
        rot_log.info(rot_payload)
    rot_log.complete()
    rot_log.remove()
    print(
        f"{'rotate+retain+gzip (200x1K)':28s} {(time.perf_counter_ns() - t_rot0) / 200:12.1f} ns/call"
    )

    dropped = 0

    def enqueue_one() -> None:
        nonlocal dropped
        try:
            queued.info("hello")
        except RuntimeError:
            dropped += 1

    queued = Logger()
    queued.add(io.StringIO(), format="{message}", enqueue=True)
    _bench("enqueue sink", iterations, enqueue_one)
    queued.complete()
    queued.remove()
    if dropped:
        print(f"(enqueue drops under load: {dropped})")

    gc.collect()
    tracemalloc.start()
    s0 = tracemalloc.take_snapshot()
    for i in range(1000):
        plain.info("alloc {}", i)
    s1 = tracemalloc.take_snapshot()
    tracemalloc.stop()
    alloc_b = sum(d.size_diff for d in s1.compare_to(s0, "lineno"))
    print(f"{'tracemalloc (1000 calls)':28s} {alloc_b:12d} B diff")
    print(f"{'peak RSS':28s} {_peak_rss_mb():12.2f} MiB")
    _ = os.getpid()
    print("done")


if __name__ == "__main__":
    main()
