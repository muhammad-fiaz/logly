---
title: Troubleshooting
description: Common issues and solutions for Logly
---

# Troubleshooting

## Common Issues

### No output appears

**Symptoms:** Logger calls produce no visible output.

**Cause:** No sinks configured or all sinks filtered out.

**Solution:**

```python
from logly import logger

# Check if sinks are configured
print(f"Number of sinks: {len(logger._sink_configs)}")

# Add a stderr sink if none exist
logger.add(sys.stderr, level="DEBUG")
```

### Messages appear twice

**Symptoms:** Each log message prints to stderr twice.

**Cause:** Multiple handlers attached to the same stream.

**Solution:**

```python
import sys
from logly import logger

# Remove all existing handlers
logger.remove()

# Add only one stderr handler
logger.add(sys.stderr, level="INFO")
```

### Enqueue queue overflows and drops records

**Symptoms:** `logger.dropped_count()` increases or fewer records appear than
were logged with `enqueue=True`.

**Cause:** Application threads are producing logs faster than the worker thread
can consume them, filling the bounded queue (default `enqueue_capacity=1000`,
`enqueue_policy="drop_newest"`).

**Solutions:**

```python
from logly import logger

# 1. Raise queue capacity or switch overflow policy
logger.add("app.log", enqueue=True, enqueue_capacity=8192, enqueue_policy="block")

# 2. Or keep the newest records by evicting the oldest queued record
logger.add("app.log", enqueue=True, enqueue_policy="drop_oldest")

# 3. Monitor drops
print("Dropped records:", logger.dropped_count())

# 4. Or use synchronous logging / a higher minimum level
logger.add("app.log", level="WARNING")
```

### Rotation not working

**Symptoms:** Files not rotating at expected intervals.

**Cause:** Rotation checks happen only when a new message is logged.

**Solution:**

```python
from logly import logger

# Ensure rotation check happens
logger.add(
    "app.log",
    rotation="100 MB",  # or "daily", "weekly"
    retention="30 days",
)

# Force rotation check by logging a message
logger.info("Rotation check triggered")
```

### Memory usage growing

**Symptoms:** Application memory increases over time.

**Cause:** Large log files accumulating without retention policy.

**Solution:**

```python
from logly import logger

# Add retention policy
logger.add(
    "app.log",
    rotation="daily",
    retention="30 days",  # Keep only last 30 days
    compression="gzip",  # Compress old files
)
```

### Exceptions not captured

**Symptoms:** `logger.exception()` doesn't show traceback.

**Cause:** Called outside an active exception context.

**Solution:**

```python
from logly import logger

try:
    1 / 0
except ZeroDivisionError:
    # Must be called inside except block
    logger.exception("Division by zero")
    # Or use catch() decorator
```

### Extra fields not showing

**Symptoms:** `{extra[key]}` in format shows empty or raises error.

**Cause:** Extra fields not bound correctly.

**Solution:**

```python
from logly import logger

# Correct: bind before logging
bound_logger = logger.bind(user_id="12345")
bound_logger.info("User logged in")

# Wrong: binding after logging
logger.info("User logged in")  # No extra fields here
logger.bind(user_id="12345")  # This creates a new logger instance
```

## Performance Issues

### Slow logging in hot path

**Solutions:**

```python
from logly import logger

# 1. Use lazy evaluation
logger.opt(lazy=True).debug("Expensive: {}", lambda: expensive_computation())

# 2. Use level check before logging
if logger._core.engine.is_enabled("DEBUG"):
    logger.debug("Only computed if enabled")

# 3. Use enqueue for I/O-bound sinks
logger.add("app.log", enqueue=True)
```

### High CPU usage

**Solutions:**

```python
from logly import logger

# 1. Reduce log level in production
logger.add("app.log", level="WARNING")

# 2. Use simpler format
logger.add("app.log", format="{message}")

# 3. Disable diagnose in production
logger.add("app.log", diagnose=False)
```

## Integration Issues

### FastAPI middleware not logging requests

**Solution:**

```python
from fastapi import FastAPI
from logly.integrations.fastapi import LoglyMiddleware

app = FastAPI()
app.add_middleware(LoglyMiddleware)

# Verify middleware is added
print(app.user_middleware)
```

### Django integration not working

**Solution:**

```python
# settings.py
LOGGING = {
    "version": 1,
    "handlers": {
        "logly": {
            "class": "logly.integrations.django.LoglyHandler",
        },
    },
    "root": {
        "handlers": ["logly"],
        "level": "DEBUG",
    },
}
```

### Structlog compatibility

**Solution:**

```python
import structlog
from logly.integrations.structlog import logly_processor

structlog.configure(
    processors=[logly_processor()],
    logger_factory=structlog.PrintLoggerFactory(),
    wrapper_class=structlog.BoundLogger,
)
```

## Debugging

### Enable debug output

```python
from logly import logger

# Add debug sink
logger.add(sys.stderr, level="DEBUG", format="{time} | {level} | {name} | {message}")

# Log with extra context
logger.bind(component="auth").debug("Processing login request")
```

### Inspect logger state

```python
from logly import logger

# Check configured sinks
print(f"Sinks: {len(logger._sink_configs)}")

# Check bound context
print(f"Context: {logger._context}")

# Check level
print(f"Level: {logger._level}")
```

## Known limitations

- **`filtered_out` call overhead:** `Logger.info()` stays a pure-Python
  wrapper to preserve introspection and subclassing. Under
  `#![forbid(unsafe_code)]`, a 0-arg PyO3 boundary call already costs ~49.4 ns,
  so pure C `METH_FASTCALL` loggers are faster on filtered-out calls
  (`103.6 ns` vs `59.2 ns` on CPython 3.12.16 Windows 11). Exception formatting
  is handled by `_format_exception_fast()` (`8.7 µs`, 4.7× faster than
  `picologging`). See [Comparison](../comparison.md).
- **Signal safety:** Python signal handlers should avoid heavy I/O or calling
  `complete()`/`remove()` on loggers whose locks may already be held on the
  interrupted thread.

## Unsupported targets

The following targets are not built or published as prebuilt wheels (users on
these targets may still attempt to build from the `sdist`):

- **`musllinux` on `s390x` (`s390x-unknown-linux-musl`):** Rust Tier 3 target
  with no prebuilt `rustup` std artifacts; QEMU Alpine edge builds exceeded
  60 minutes. `manylinux_2_28_s390x` wheels remain published.
- **`PyPy 3.11` on Windows:** Upstream PyPy 3.11.17 Windows non-BMP Unicode
  path bug causes `os.listdir`/`shutil.rmtree` to fail with
  `UnicodeEncodeError: surrogates not allowed` on emoji paths (Linux and macOS
  PyPy 3.11 pass). PyPy wheels are not published to PyPI.
- **`GraalPy 25.4`:** Multithreaded `add()`/`remove()` stress completes with
  zero deadlocks (`129s` for 30 rounds, ~4.3s/round) and all GC-cycle tests
  pass, but GraalPy's C-API overhead makes it unsuitable for prebuilt wheels.
  GraalPy wheels are not published to PyPI.

