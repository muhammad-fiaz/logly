---
title: Seq
description: Send log records to Seq structured log server.
---

# Seq

`SeqSink` sends structured log events to Seq via the HTTP Ingest API. No extra dependencies required.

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
from logly.integrations.seq import SeqSink

logger.add(
    SeqSink(
        server_url="http://localhost:5341",
    )
)
```

## Full Example

```python
from logly import logger
from logly.integrations.seq import SeqSink

logger.add(
    SeqSink(
        server_url="http://localhost:5341",
        api_key="your-api-key",
    ),
    level="INFO",
)

logger.info("Order placed", order_id="ord-456", total=99.99)
logger.warning("Stock low", product_widget=3)
```

## Parameters (`SeqSink`)

| Parameter | Type | Default |
|-----------|------|---------|
| `server_url` | `str` | `''` |
| `api_key` | `str \| None` | `None` |
| `event_template` | `dict[str, Any] \| None` | `None` |
| `timeout` | `float` | `5.0` |

## Behavior on Failure

An empty `server_url` raises `ValueError`. Network and HTTP errors are written to stderr with `api_key` and URL secrets redacted. Literal braces are preserved via `@m`.
