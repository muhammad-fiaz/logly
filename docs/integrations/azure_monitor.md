---
title: Azure Monitor
description: Send log records to Azure Monitor/Application Insights.
---

# Azure Monitor

`AzureMonitorSink` sends log records to Azure Monitor or Application Insights. Supports connection string configuration and severity mapping.

## Installation

This integration requires the `azure-monitor-opentelemetry-exporter` package.

::: code-group

```bash [uv]
uv add logly[azure]
```

```bash [pip]
pip install "logly[azure]"
```

```bash [uv (without extras)]
uv add azure-monitor-opentelemetry-exporter
```

```bash [pip (without extras)]
pip install azure-monitor-opentelemetry-exporter
```

:::

::: warning Missing Dependency
If `azure.monitor.opentelemetry.exporter` is not installed, you'll see:

```
ModuleNotFoundError: No module named 'azure.monitor'
```
:::

## Usage

```python
from logly import logger
from logly.integrations.azure_monitor import AzureMonitorSink

logger.add(AzureMonitorSink(connection_string="InstrumentationKey=..."))
```

## Full Example

```python
from logly import logger
from logly.integrations.azure_monitor import AzureMonitorSink

logger.add(
    AzureMonitorSink(
        connection_string="InstrumentationKey=abc123;IngestionEndpoint=https://.../",
    ),
    level="INFO",
)

logger.info("Request processed")
logger.error("Downstream service unavailable", service="payments")
```

## Parameters (`AzureMonitorSink`)

| Parameter | Type | Default |
|-----------|------|---------|
| `connection_string` | `str \| None` | `None` |
| `instrumentation_key` | `str \| None` | `None` |

## Behavior on Failure

Missing `opentelemetry-api` or `azure-monitor-opentelemetry` raises `ImportError` naming `logly[azure]`. Emit, flush, and shutdown failures are reported to stderr without crashing the application. `logger.remove()` flushes and shuts down the provider.
