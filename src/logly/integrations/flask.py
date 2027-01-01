"""Flask integration for Logly.

Provides ``LoglyHandler`` and ``LoglyMiddleware`` for Flask applications.

Requires ``flask``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[flask]

    # Option 2: pip
    pip install "logly[flask]"

    # Option 3: uv without extras
    uv add flask

    # Option 4: pip without extras
    pip install flask
"""

from __future__ import annotations

import logging
import sys
import time
import uuid
from typing import Any

from logly import logger
from logly.integrations.stdlib import _resolve_level

try:
    from flask import Flask, g, request  # pragma: no cover

    _has_flask: bool = True
except ImportError:
    Flask = None  # type: ignore[assignment,misc]  # noqa: F811
    g = None  # type: ignore[assignment]  # noqa: F811
    request = None  # type: ignore[assignment]  # noqa: F811
    _has_flask = False

_IMPORT_MSG = (  # pragma: no cover
    "flask is required for Logly Flask integration.\n"
    "Install with one of:\n"
    "  uv add logly[flask]       # recommended\n"
    "  pip install logly[flask]\n"
    "  uv add flask\n"
    "  pip install flask"
)  # pragma: no cover

__all__ = ["LoglyHandler", "init_app"]


class LoglyHandler(logging.Handler):
    """Route Flask/stdlib logging records through Logly.

    Usage::

        from flask import Flask
        from logly.integrations.flask import LoglyHandler

        app = Flask(__name__)
        app.logger.handlers = [LoglyHandler()]
    """

    def emit(self, record: logging.LogRecord | None) -> None:
        """Emit a log record through Logly.

        Args:
            record: The log record to emit. If ``None``, this is a no-op.
        """
        if record is None:
            return
        try:
            level = _resolve_level(record)
        except Exception:
            level = record.levelname.upper()

        exc: BaseException | None = None
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]

        logger.opt(exception=exc).log(level, record.getMessage())

    def handleError(self, record: logging.LogRecord | None) -> None:  # noqa: N802
        """Prevent logging errors from causing recursive failures.

        Args:
            record: The log record that caused the error (unused).
        """
        if sys.stderr is not None:
            try:
                print("Logly LoglyHandler error:", file=sys.stderr)  # noqa: T201
            except Exception:
                pass


def init_app(app: Any, **kwargs: Any) -> None:
    """Initialize Logly on a Flask app.

    Adds request context, error handling, and configures stdlib logging.

    Usage::

        from flask import Flask
        from logly.integrations.flask import init_app

        app = Flask(__name__)
        init_app(app)

    Args:
        app: Flask application instance.
        **kwargs: Additional arguments passed to ``logger.add()``.
    """
    if not _has_flask:  # pragma: no cover
        raise ImportError(_IMPORT_MSG)  # pragma: no cover

    from flask import g as _g  # pragma: no cover
    from flask import request as _request  # pragma: no cover

    extensions = getattr(app, "extensions", None)
    if isinstance(extensions, dict):
        if extensions.get("logly"):
            return
        extensions["logly"] = True

    @app.before_request
    def _logly_before_request() -> None:
        _g.logly_request_id = str(uuid.uuid4())
        _g.logly_start = time.perf_counter()
        ctx = logger.contextualize(
            request_id=_g.logly_request_id,
            method=_request.method,
            path=_request.path,
        )
        ctx.__enter__()
        _g._logly_ctx = ctx

    @app.after_request
    def _logly_after_request(response: Any) -> Any:
        start = getattr(_g, "logly_start", None)
        if start is not None:
            elapsed_ms = (time.perf_counter() - start) * 1000
            logger.info(
                "{} {} {} {:.1f}ms",
                _request.method,
                _request.path,
                response.status_code,
                elapsed_ms,
            )
        return response

    @app.teardown_request
    def _logly_teardown_request(exc: BaseException | None) -> None:
        if exc is not None:
            logger.exception("request failed: {}", exc)
        ctx = getattr(_g, "_logly_ctx", None)
        if ctx is not None:
            _g._logly_ctx = None
            ctx.__exit__(None, None, None)

    # Route Flask logs through Logly
    app.logger.handlers = [LoglyHandler()]
    app.logger.propagate = False
    for name in ("werkzeug", "flask.app"):
        log = logging.getLogger(name)
        log.handlers = [LoglyHandler()]
        log.propagate = False

    logger.add("stderr", level=kwargs.pop("level", "INFO"), **kwargs)
