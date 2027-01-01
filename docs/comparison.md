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
- **Peak RSS (benchmark process):** `34.89 MiB`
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
| `filtered_out` | **120.7 ns** (±3.4, 8.28M/s) | 144.1 ns (±11.2, 6.94M/s) | 209.9 ns (±46.4, 4.76M/s) | 1,266.1 ns (±73.7, 790k/s) | 59.2 ns (±11.9, 16.90M/s) |
| `console` | **525.5 ns** (±11.0, 1.90M/s) | 10,196.4 ns (±3,240.2, 98k/s) | 10,818.6 ns (±310.9, 92k/s) | 2,853.2 ns (±48.2, 350k/s) | 724.3 ns (±54.5, 1.38M/s) |
| `file` | **5,205.7 ns** (±312.0, 192k/s) | 15,374.5 ns (±6,227.4, 65k/s) | 16,641.1 ns (±6,675.0, 60k/s) | n/a | 5,340.8 ns (±6,403.6, 187k/s) |
| `json` | **3,775.7 ns** (±191.0, 265k/s) | 19,165.2 ns (±481.2, 52k/s) | 34,339.0 ns (±666.8, 29k/s) | 16,937.2 ns (±6,311.2, 59k/s) | n/a |
| `args_formatting` | **813.2 ns** (±87.4, 1.23M/s) | 9,512.0 ns (±261.8, 105k/s) | 11,818.3 ns (±146.3, 85k/s) | 3,340.8 ns (±27.4, 299k/s) | 1,006.9 ns (±25.4, 993k/s) |
| `context` | **1,135.4 ns** (±31.6, 881k/s) | 10,251.1 ns (±314.9, 98k/s) | 10,785.9 ns (±216.0, 93k/s) | 1,488.3 ns (±22.4, 672k/s) | n/a |
| `exception` | **57,096.4 ns** (±3,155.8, 18k/s) | 61,988.0 ns (±1,315.1, 16k/s) | 208,420.5 ns (±2,147.1, 5k/s) | n/a | 41,891.6 ns (±1,884.6, 24k/s) |
| `rotation` | **17,859.4 ns** (±2,006.2, 56k/s) | 30,351.4 ns (±632.8, 33k/s) | 37,022.7 ns (±746.3, 27k/s) | n/a | 30,653.5 ns (±994.0, 33k/s) |
| `queued` | **1,674.2 ns** (±60.4, 597k/s) | 15,348.2 ns (±1,953.9, 65k/s) | 99,665.0 ns (±8,506.1, 10k/s) | n/a | 2,178.6 ns (±246.1, 459k/s) |
| `threads_1` | **589.5 ns** (±78.8, 1.70M/s) | 9,291.5 ns (±1,042.7, 108k/s) | 9,587.5 ns (±160.8, 104k/s) | 2,572.5 ns (±76.0, 389k/s) | 750.0 ns (±18.3, 1.33M/s) |
| `threads_8` | **800.0 ns** (±32.5, 1.25M/s) | 8,747.4 ns (±905.1, 114k/s) | 9,933.8 ns (±170.3, 101k/s) | 2,857.8 ns (±425.5, 350k/s) | 974.1 ns (±27.4, 1.03M/s) |

### Notes on Results & Losses

Logly leads 9 of the 11 cases (`console`, `file`, `json`, `args_formatting`,
`context`, `rotation`, `queued`, `threads_1`, and `threads_8`).

- **`filtered_out` (`logly` 120.7 ns vs `picologging` 59.2 ns):**
  `picologging.Logger.info` is a C `METH_FASTCALL` function, avoiding Python
  frame creation and `*args`/`**kwargs` tuple/dict packing. Logly's `info()`
  wrapper is pure Python, keeping standard Python introspection and
  subclassing behavior. Logly leads `stdlib` (144.1 ns), `loguru` (209.9 ns),
  and `structlog` (1,266.1 ns).
- **`exception` (`logly` 57.1 µs vs `picologging` 41.9 µs):**
  `traceback.format_exception()` accounts for ~45.5 µs on this Python 3.12.16
  Windows build. `picologging` skips part of that Python overhead in C++,
  while Logly still leads `stdlib` (62.0 µs) and `loguru` (208.4 µs).
- **`json` parity:** All four libraries supporting structured JSON emit the
  same 10-field envelope (`time`, `level`, `message`, `name`, `process`,
  `file.{name,path}`, `line`, `function`, `module`, `thread`) to the same
  stream sink (`_NullStream`). Logly (`3.78 µs`) is 4.5× faster than
  `structlog` (`16.94 µs`), 5.1× faster than `stdlib` (`19.17 µs`), and
  9.1× faster than `loguru` (`34.34 µs`).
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
