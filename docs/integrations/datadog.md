---
title: Datadog
description: Send log records to Datadog Logs.
---

# Datadog

`DatadogSink` sends log records to Datadog via the HTTP Logs API. No extra dependencies required.

## Installation

No extra dependencies are needed (stdlib only).

::: code-group

```bash [uv]
uv add logly
```

```bash [pip]
pip install logly
```

:::

## Usage

```python
from logly import logger
from logly.integrations.datadog import DatadogSink

logger.add(
    DatadogSink(
        api_key="your-datadog-api-key",
        service="my-app",
    )
)
```

## Full Example

```python
from logly import logger
from logly.integrations.datadog import DatadogSink

logger.add(
    DatadogSink(
        api_key="abc123def456",
        service="my-api",
        source="python",
        tags=["env:production", "team:backend"],
        host="web-01",
    ),
    level="INFO",
)

logger.info("User signed up", user_id="u-123")
logger.warning("High memory usage", usage_pct=92)
```

## Parameters (`DatadogSink`)

| Parameter | Type | Default |
|-----------|------|---------|
| `api_key` | `str` | `''` |
| `host` | `str \| None` | `None` |
| `source` | `str \| None` | `None` |
| `service` | `str \| None` | `None` |
| `tags` | `list[str] \| None` | `None` |
| `site` | `str` | `'datadoghq.com'` |
| `timeout` | `float` | `5.0` |

## Behavior on Failure

An empty `api_key` or invalid `site` domain raises `ValueError`. Network and HTTP failures are written to stderr with `api_key` redacted so the application does not crash.
