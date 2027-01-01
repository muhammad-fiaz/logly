"""FastAPI middleware integration.

Provides ``LoglyMiddleware`` for ASGI applications (FastAPI, Starlette).

Requires ``starlette`` (installed automatically with ``fastapi``).

Install with::

    # Option 1: uv (recommended)
    uv add logly[fastapi]

    # Option 2: pip
    pip install "logly[fastapi]"

    # Option 3: uv without extras
    uv add fastapi starlette

    # Option 4: pip without extras
    pip install fastapi starlette
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any

from logly import logger

_IMPORT_MSG = (  # pragma: no cover
    "starlette is required for LoglyMiddleware.\n"
    "Install with one of:\n"
    "  uv add logly[fastapi]       # recommended\n"
    "  pip install logly[fastapi]\n"
    "  uv add fastapi starlette\n"
    "  pip install fastapi starlette"
)  # pragma: no cover

__all__ = ["LoglyMiddleware"]


def _check_starlette() -> None:
    """Verify starlette is available.

    Raises:
        ImportError: If ``starlette`` is not installed.
    """
    try:
        from starlette.middleware.base import BaseHTTPMiddleware  # noqa: F401  # pragma: no cover
    except ImportError:
        raise ImportError(_IMPORT_MSG) from None  # pragma: no cover


class LoglyMiddleware:
    """Pure ASGI middleware that contextualizes each request with metadata.

    Adds ``request_id``, ``method``, ``path``, ``client``, and ``user_agent``
    to the Logly context for the duration of each HTTP or WebSocket request
    and logs the response status code and duration on completion.

    Usage::

        from fastapi import FastAPI
        from logly.integrations.fastapi import LoglyMiddleware

        app = FastAPI()
        app.add_middleware(LoglyMiddleware)
    """

    def __init__(self, app: Callable[..., Any], **kwargs: Any) -> None:
        """Initialize the ASGI middleware.

        Args:
            app: The ASGI application to wrap.
            **kwargs: Accepted for backwards compatibility (unused).
        """
        _ = kwargs
        _check_starlette()
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)

        request_id = str(uuid.uuid4())
        method = scope.get("method", "WS" if scope["type"] == "websocket" else "UNKNOWN")
        path = scope.get("path", "/")
        client_info = scope.get("client")
        client = str(client_info[0]) if client_info else "unknown"
        user_agent = ""
        for raw_key, raw_val in scope.get("headers") or ():
            if bytes(raw_key).lower() == b"user-agent":
                user_agent = bytes(raw_val).decode("latin-1", errors="replace")
                break

        status_code: int | None = None

        async def _send_wrapper(message: Any) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = message.get("status")
            await send(message)

        with logger.contextualize(
            request_id=request_id,
            method=method,
            path=path,
            client=client,
            user_agent=user_agent,
        ):
            start = time.perf_counter()
            try:
                await self.app(scope, receive, _send_wrapper)
                elapsed_ms = (time.perf_counter() - start) * 1000
                if status_code is not None:
                    logger.info("{} {} {} {:.1f}ms", method, path, status_code, elapsed_ms)
                else:
                    logger.info("{} {} {:.1f}ms", method, path, elapsed_ms)
            except Exception:
                elapsed_ms = (time.perf_counter() - start) * 1000
                logger.exception("{} {} failed {:.1f}ms", method, path, elapsed_ms)
                raise
