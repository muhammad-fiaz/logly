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

### Environment

- **OS:** Windows 11 (`Windows-11-10.0.26300-SP0`)
- **CPU:** `Intel64 Family 6 Model 167 Stepping 1, GenuineIntel`
- **Python:** CPython `3.12.16`
- **Peak RSS (benchmark process):** `33.27 MiB`
- **Versions:** `logly 0.2.6`, `stdlib 3.12.16`, `loguru 0.8.0`,
  `structlog 26.1.0`, `picologging 0.9.3`

### Reproduce

```bash
uv sync --group dev --group bench
uv run --no-sync maturin develop --release
uv run --no-sync python benchmarks/compare.py --iterations 5000 --out benchmarks/results.json
```

### Results (median ns/call, spread, throughput)

| Case | `logly` | `stdlib` | `loguru` | `structlog` | `picologging` |
|------|--------:|---------:|---------:|------------:|--------------:|
| `filtered_out` | **104.2 ns** (±6.5, 9.60M/s) | 134.8 ns (±3.0, 7.42M/s) | 204.8 ns (±16.2, 4.88M/s) | 973.9 ns (±53.0, 1.03M/s) | 61.0 ns (±19.7, 16.40M/s) |
| `console` | **2,314.7 ns** (±185.4, 432k/s) | 8,600.3 ns (±1,398.8, 116k/s) | 9,496.7 ns (±420.5, 105k/s) | 2,590.4 ns (±145.5, 386k/s) | 682.0 ns (±31.8, 1.47M/s) |
| `file` | **6,906.3 ns** (±693.7, 145k/s) | 14,497.6 ns (±801.5, 69k/s) | 16,705.1 ns (±1,319.7, 60k/s) | n/a | n/a |
| `json` | **6,695.8 ns** (±246.3, 149k/s) | 9,652.3 ns (±690.9, 104k/s) | 33,653.2 ns (±6,704.8, 30k/s) | 4,007.5 ns (±302.2, 250k/s) | n/a |
| `args_formatting` | **2,498.8 ns** (±286.7, 400k/s) | 8,076.6 ns (±803.1, 124k/s) | 11,852.3 ns (±4,195.8, 84k/s) | 4,525.5 ns (±495.6, 221k/s) | 869.4 ns (±54.3, 1.15M/s) |
| `context` | **2,553.5 ns** (±440.0, 392k/s) | 8,396.7 ns (±748.7, 119k/s) | 9,687.4 ns (±343.5, 103k/s) | 3,096.4 ns (±270.7, 323k/s) | n/a |
| `exception` | **17,010.6 ns** (±1,948.2, 59k/s) | 23,359.1 ns (±4,634.0, 43k/s) | 25,036.4 ns (±1,624.9, 40k/s) | n/a | n/a |
| `rotation` | **13,078.8 ns** (±44,047.2, 76k/s) | 23,678.8 ns (±22,863.6, 42k/s) | 30,201.5 ns (±30,327.9, 33k/s) | n/a | n/a |
| `queued` | **13,269.7 ns** (75k/s) | 12,977.4 ns (77k/s) | 109,563.5 ns (9.1k/s) | n/a | n/a |
| `threads_1` | **2,524.0 ns** (396k/s) | 7,902.4 ns (127k/s) | 10,575.2 ns (95k/s) | 3,981.8 ns (251k/s) | 694.9 ns (1.44M/s) |
| `threads_8` | **8,843.6 ns** (113k/s) | 7,963.5 ns (126k/s) | 14,769.4 ns (68k/s) | 3,934.1 ns (254k/s) | 976.8 ns (1.02M/s) |

### Notes on Results & Losses

- **`picologging`** is faster in the five micro-cases it supports
  (`filtered_out`, `console`, `args_formatting`, `threads_1`,
  `threads_8`). It is a minimal C++ extension that does not support Python
  3.13+ and omits structured JSON serialization, context binding, custom
  levels, rotation, compression, and queued background sinks.
- **`json` (`logly` vs `structlog`)**: `logly` (`serialize=True`) emits a
  full structured envelope (`time`, `level`, `message`, `name`, `process`,
  `file`, `line`, `function`, `module`, `thread`) and captures caller
  metadata and thread name on every call. The `structlog` benchmark case
  renders only the event dict (`event` + `target`) to a no-op logger.
- **`queued` (`logly` vs `stdlib`)**: `logly` (`13.3 µs`) and `stdlib`
  `QueueHandler`/`QueueListener` (`13.0 µs`) are within ~2%, and both
  include full drain/completion time.
- **`threads_8`**: under 8-thread contention on a single Python callable
  sink, `logly` (`8.8 µs`) crosses the Rust↔Python boundary to attach and
  invoke the callable per record, trailing `stdlib` (`8.0 µs`),
  `structlog` (`3.9 µs`), and `picologging` (`1.0 µs`), while leading
  `loguru` (`14.8 µs`).
- **`rotation`**: high stdev across all three libraries reflects periodic
  64 KB file rollover and rename syscalls inside the measurement rounds.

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
