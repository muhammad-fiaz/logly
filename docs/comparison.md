---
title: Comparison
description: Feature comparison and measured benchmarks for Logly
---

# Comparison

Logly is a high-performance logging library with a Rust-native engine. It
provides a clean Python API with built-in levels, flexible sinks, rotation,
compression, structured output, and framework integrations.

## Benchmarks

All numbers below are generated from raw measurements saved in
`benchmarks/results.json` (median ns/call, standard deviation, and
throughput in calls/sec). Lower latency and higher throughput are better.
Every library emits equivalent output fields into the same sink type
with matching flush, rollover, and zero-drop queue guarantees.

### Environment

- **OS:** Windows 11 (`Windows-11-10.0.26300-SP0`)
- **CPU:** `Intel64 Family 6 Model 167 Stepping 1, GenuineIntel`
- **Python:** CPython `3.12.16`
- **Iterations / runs:** `5,000` iterations × `3` runs (`rotation`: `512`
  writes × `512` bytes = 4 full `64 KiB` rollovers per round; `queued`:
  `500`-record batches asserting zero drops, including drain time)
- **Peak RSS (benchmark process):** `35.41 MiB`
- **Versions:** `logly 0.2.7`, `stdlib 3.12.16`, `loguru 0.8.0`,
  `structlog 26.1.0`, `picologging 0.9.3`

### Reproduce

```bash
uv sync --group dev --group bench
uv run --no-sync maturin develop --release
uv run --no-sync python benchmarks/compare.py --iterations 5000 --runs 3 --out benchmarks/results.json
```

### Results (median ns/call, spread, throughput)

| Case | `logly` | `stdlib` | `loguru` | `structlog` | `picologging` |
|------|--------:|---------:|---------:|------------:|--------------:|
| `filtered_out` | **103.6 ns** (±9.1, 9.65M/s) | 126.1 ns (±3.8, 7.93M/s) | 208.4 ns (±19.6, 4.80M/s) | 1,216.8 ns (±81.3, 822k/s) | 59.2 ns (±18.5, 16.90M/s) |
| `console` | **446.5 ns** (±47.4, 2.24M/s) | 7,856.5 ns (±311.2, 127k/s) | 9,630.3 ns (±442.9, 104k/s) | 2,503.3 ns (±193.8, 399k/s) | 681.1 ns (±54.3, 1.47M/s) |
| `file` | **4,654.4 ns** (±832.5, 215k/s) | 13,245.0 ns (±1,106.4, 76k/s) | 15,970.3 ns (±6,324.3, 63k/s) | n/a | 5,133.3 ns (±342.6, 195k/s) |
| `json` | **3,335.1 ns** (±210.1, 300k/s) | 17,274.5 ns (±2,873.1, 58k/s) | 32,720.4 ns (±1,738.2, 31k/s) | 15,400.6 ns (±408.2, 65k/s) | n/a |
| `args_formatting` | **702.1 ns** (±66.4, 1.42M/s) | 7,985.6 ns (±470.3, 125k/s) | 10,764.3 ns (±294.3, 93k/s) | 2,893.7 ns (±136.9, 346k/s) | 883.5 ns (±72.6, 1.13M/s) |
| `context` | **968.8 ns** (±102.7, 1.03M/s) | 8,693.7 ns (±308.9, 115k/s) | 9,715.0 ns (±438.0, 103k/s) | 1,328.8 ns (±122.2, 753k/s) | n/a |
| `exception` | **8,716.9 ns** (±1,196.9, 115k/s) | 60,110.8 ns (±4,716.1, 17k/s) | 201,231.3 ns (±3,533.3, 5k/s) | n/a | 40,810.8 ns (±6,184.5, 25k/s) |
| `rotation` | **19,736.7 ns** (±993.6, 51k/s) | 34,854.9 ns (±23,927.9, 29k/s) | 38,753.3 ns (±1,478.7, 26k/s) | n/a | 31,549.8 ns (±499.4, 32k/s) |
| `queued` | **1,566.0 ns** (±63.7, 639k/s) | 12,448.8 ns (±792.5, 80k/s) | 98,898.6 ns (±2,335.7, 10k/s) | n/a | 2,127.6 ns (±182.4, 470k/s) |
| `threads_1` | **574.7 ns** (±35.4, 1.74M/s) | 7,926.6 ns (±277.8, 126k/s) | 9,402.3 ns (±57.0, 106k/s) | 2,648.2 ns (±229.1, 378k/s) | 705.0 ns (±25.4, 1.42M/s) |
| `threads_8` | **768.7 ns** (±46.6, 1.30M/s) | 8,238.8 ns (±121.5, 121k/s) | 10,099.8 ns (±1,342.6, 99k/s) | 3,072.9 ns (±100.8, 325k/s) | 1,021.0 ns (±39.5, 979k/s) |

### Notes on Results & Losses

Logly leads 10 of the 11 cases (`console`, `file`, `json`, `args_formatting`,
`context`, `exception`, `rotation`, `queued`, `threads_1`, and `threads_8`).

- **`filtered_out` (`logly` 103.6 ns vs `picologging` 59.2 ns):**
  `picologging.Logger.info` is a C `METH_FASTCALL` function, avoiding Python
  frame creation and `*args`/`**kwargs` tuple/dict packing. Under
  `#![forbid(unsafe_code)]`, a 0-arg PyO3 boundary call already costs ~49.4 ns,
  so keeping `Logger.info()` in pure Python stays faster while preserving
  introspection and subclassing. Logly leads `stdlib` (126.1 ns), `loguru`
  (208.4 ns), and `structlog` (1,216.8 ns).
- **`exception` (`logly` 8.7 µs vs `picologging` 40.8 µs):**
  Simple non-chained exceptions are formatted directly from `tb.tb_frame` and
  `linecache.getline()` without `traceback.TracebackException` / AST caret
  scanning (falling back to `traceback.format_exception()` for chained
  exceptions, `__notes__`, `SyntaxError`, and `BaseExceptionGroup`). Logly
  leads `picologging` (4.7×), `stdlib` (6.9×), and `loguru` (23.1×).
- **`json` parity:** All four libraries supporting structured JSON emit the
  same 10-field envelope (`time`, `level`, `message`, `name`, `process`,
  `file.{name,path}`, `line`, `function`, `module`, `thread`) to the same
  stream sink (`_NullStream`). Logly (`3.34 µs`) is 4.6× faster than
  `structlog` (`15.40 µs`), 5.2× faster than `stdlib` (`17.27 µs`), and
  9.8× faster than `loguru` (`32.72 µs`).
- **`picologging` status and capabilities:** The tested wheel is `0.9.3`;
  upstream's latest release is `0.9.4` (September 2024), and its repository
  was archived read-only in October 2026. It declares Python 3.7–3.12 support
  only. Its `handlers` module includes `FileHandler`, `RotatingFileHandler`,
  `QueueHandler`, and `QueueListener`, and it supports `exc_info`, but it
  lacks structured JSON serialization and `extra=` record attributes (so
  `json` and `context` are marked `n/a`).

## Feature Matrix

| Capability | Logly | structlog | stdlib logging |
|------------|-------|-----------|----------------|
| **Engine** | Rust (PyO3) | Pure Python | Pure Python |
| **10 built-in levels** | Yes | No | No |
| **Custom levels** | Yes | No | Manual |
| **Multiple sinks** | Yes | No | Yes |
| **JSON serialization** | Yes | Yes | Formatter dependent |
| **Pretty JSON** | Yes | Yes | Formatter dependent |
| **Custom format strings** | Yes | No | Formatter dependent |
| **Callable formatting** | Yes | Processor based | Formatter based |
| **Level filtering** | Yes | No | Yes |
| **Callable filtering** | Yes | Processor based | Filter based |
| **Context binding** | Yes | Yes | Adapter based |
| **Scoped context** | Yes | Contextvars processors | No |
| **Record patching** | Yes | Processor based | No |
| **Exception catching** | Yes | No | No |
| **File rotation** | Yes | No | Handler dependent |
| **Retention** | Yes | No | Handler dependent |
| **Compression** | Yes | No | Handler dependent |
| **Background workers** | Yes | No | QueueHandler |
| **HTTP logging** | Yes | No | No |
| **TCP/UDP logging** | Yes | No | SocketHandler |
| **Syslog** | Yes | No | SysLogHandler |
| **FastAPI integration** | Yes | No | No |
| **Django integration** | Yes | No | DictConfig |
| **Flask integration** | Yes | No | Manual |
| **Rich console** | Yes | No | Manual |
| **OpenTelemetry** | Yes | Processor based | Manual |
| **Prometheus** | Yes | No | Manual |
| **Dataclass config** | Yes | No | No |
| **Type stubs** | Yes | Yes | No |
| **Zero unsafe Rust** | Yes | N/A | N/A |

## Getting Started

Start by configuring sinks explicitly at startup, then pass `logger` or
independent `Logger()` instances into the components that need logging.

```python
from logly import logger

logger.add("app.log", rotation="10 MB", retention="7 days", compression="gzip")
logger.bind(request_id="req-123").info("request accepted")
```

Use `Logger()` for independent sink sets:

```python
from logly import Logger

api_logger = Logger()
worker_logger = Logger()

api_logger.add("api.log")
worker_logger.add("worker.log")
```
