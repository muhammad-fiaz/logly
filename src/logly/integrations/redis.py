"""Redis integration for Logly.

Provides ``RedisHandler`` that pushes log entries to Redis lists or streams.

Requires ``redis``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[redis]

    # Option 2: pip
    pip install "logly[redis]"

    # Option 3: uv without extras
    uv add redis

    # Option 4: pip without extras
    pip install redis
"""

from __future__ import annotations

import importlib.util
import json
import time
from typing import Literal

_IMPORT_MSG = (  # pragma: no cover
    "redis is required for Logly Redis integration.\n"
    "Install with one of:\n"
    "  uv add logly[redis]       # recommended\n"
    "  pip install logly[redis]\n"
    "  uv add redis\n"
    "  pip install redis"
)  # pragma: no cover

__all__ = ["RedisHandler"]


class RedisHandler:
    """Push log entries to Redis lists or streams.

    Usage::

        from logly import logger
        from logly.integrations.redis import RedisHandler

        handler = RedisHandler(
            "redis://localhost:6379/0",
            key="app:logs",
            mode="list",
        )
        logger.add(handler, level="WARNING")

    Args:
        url: Redis connection URL.
        key: Redis key for log storage.
        mode: Storage mode - ``"list"`` (LPUSH) or ``"stream"`` (XADD).
        timeout: Socket timeout in seconds.
        max_stream_len: Maximum stream length when using stream mode.
    """

    def __init__(
        self,
        url: str = "redis://localhost:6379/0",
        *,
        key: str = "logly:logs",
        mode: Literal["list", "stream"] = "list",
        timeout: float = 5.0,
        max_stream_len: int = 10000,
    ) -> None:
        """Initialize the Redis handler.

        Args:
            url: Redis connection URL.
            key: Redis key for log storage.
            mode: Storage mode - ``"list"`` (LPUSH) or ``"stream"`` (XADD).
            timeout: Socket timeout in seconds.
            max_stream_len: Maximum stream length when using stream mode.

        Raises:
            ImportError: If ``redis`` is not installed.
        """
        if importlib.util.find_spec("redis") is None:  # pragma: no cover
            raise ImportError(_IMPORT_MSG)  # pragma: no cover

        if max_stream_len <= 0:
            raise ValueError(f"max_stream_len must be positive, got {max_stream_len}")

        redis_mod = importlib.import_module("redis")  # pragma: no cover

        self._client = redis_mod.Redis.from_url(
            url,
            socket_timeout=timeout,
            socket_connect_timeout=timeout,
            decode_responses=True,
        )
        self.key = key
        self.mode = mode
        self.max_stream_len = max_stream_len
        self._logly_close_on_remove = True

    def write(self, message: str) -> None:
        """Push one log entry to Redis."""
        from logly.integrations._utils import (  # noqa: PLC0415
            json_default,
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        entry = json.dumps(
            {
                "message": strip_ansi(message.rstrip("\n")),
                "timestamp": time.time(),
            },
            default=json_default,
        )

        try:
            with suppress_logly_recursion():
                if self.mode == "stream":
                    self._client.xadd(  # pragma: no cover
                        self.key,
                        {"message": entry},
                        maxlen=self.max_stream_len,
                    )
                else:
                    pipe = self._client.pipeline(transaction=True)
                    pipe.lpush(self.key, entry)  # pragma: no cover
                    pipe.ltrim(self.key, 0, self.max_stream_len - 1)  # pragma: no cover
                    pipe.execute()  # pragma: no cover
        except Exception as exc:
            report_error("RedisHandler", RuntimeError(type(exc).__name__))

    def flush(self) -> None:
        """No-op for Redis handler."""

    def close(self) -> None:
        """Close the Redis connection."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            self._client.close()  # pragma: no cover
        except Exception as exc:
            report_error("RedisHandler", RuntimeError(type(exc).__name__))
