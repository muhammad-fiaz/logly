"""Shared utilities for Logly integrations."""

from __future__ import annotations

import dataclasses
import datetime
import enum
import pathlib
import re
import sys
import threading
import urllib.parse
import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any

from logly import logger

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_BUILTIN_PRIORITIES: dict[str, int] = {
    "TRACE": 5,
    "DEBUG": 10,
    "INFO": 20,
    "NOTICE": 25,
    "SUCCESS": 30,
    "AUDIT": 35,
    "WARNING": 40,
    "ERROR": 50,
    "FAIL": 55,
    "CRITICAL": 60,
    "FATAL": 70,
}
_SECRET_QUERY_KEYS = frozenset(
    {"api_key", "apikey", "key", "token", "access_token", "password", "secret", "sig", "signature"}
)
_recursion_tls = threading.local()


def strip_ansi(text: str) -> str:
    """Remove ANSI escape codes from *text*.

    Args:
        text: String that may contain ANSI color/style codes.

    Returns:
        The string with all ANSI escape sequences removed.
    """
    return _ANSI_RE.sub("", text)


_configured_stderr_sinks: dict[str, tuple[object, int | None]] = {}


def ensure_stderr_sink(key: str, target_logger: Any, **add_kwargs: Any) -> None:
    """Attach a stderr sink once per *key* unless removed or logger changed."""
    prev = _configured_stderr_sinks.get(key)
    if prev is not None and prev[0] is target_logger:
        configs = getattr(target_logger, "_sink_configs", None)
        if not isinstance(configs, dict) or prev[1] in configs:
            return
    sink_id = target_logger.add("stderr", **add_kwargs)
    _configured_stderr_sinks[key] = (target_logger, sink_id if isinstance(sink_id, int) else None)


def report_error(source: str, exc: BaseException) -> None:
    """Write an integration failure to stderr without crashing the caller."""
    if sys.stderr is None:
        return
    try:
        sys.stderr.write(f"logly: {source} error: {exc}\n")
    except Exception:
        pass


def redact_url(url: str) -> str:
    """Strip credentials and secret query parameters from a URL or DSN."""
    try:
        parsed = urllib.parse.urlsplit(url)
        netloc = parsed.netloc
        if "@" in netloc:
            netloc = f"***@{netloc.rsplit('@', 1)[1]}"
        query = parsed.query
        if query:
            pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
            redacted = [(k, "***" if k.lower() in _SECRET_QUERY_KEYS else v) for k, v in pairs]
            query = urllib.parse.urlencode(redacted)
        return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, query, parsed.fragment))
    except Exception:
        return "<redacted-url>"


def json_default(value: Any) -> Any:
    """Serialize common non-JSON Python values safely."""
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return value.total_seconds()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, (uuid.UUID, pathlib.PurePath)):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    try:
        return str(value)
    except Exception:
        return "<unrepresentable>"


def level_from_record(record: Mapping[str, Any] | None, message: str = "") -> str:
    """Return the exact record level name when available.

    Uses ``record["level"]`` directly so message content never overrides
    the true level. Falls back to :func:`detect_canonical_level` only when
    called without a record (e.g. direct ``sink.write(msg)``).
    """
    if record is not None and record.get("level"):
        return str(record["level"]).upper()
    return detect_canonical_level(message)


def priority_from_record(record: Mapping[str, Any] | None, level: str) -> int:
    """Return numeric priority from *record* or the built-in level table."""
    if record is not None:
        raw = record.get("priority")
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
    return _BUILTIN_PRIORITIES.get(level.upper(), 20)


def canonical_from_priority(priority: int) -> str:
    """Map a numeric Logly priority to a canonical severity bucket."""
    if priority >= 60:
        return "CRITICAL"
    if priority >= 50:
        return "ERROR"
    if priority >= 40:
        return "WARNING"
    if priority >= 20:
        return "INFO"
    if priority >= 10:
        return "DEBUG"
    return "TRACE"


@contextmanager
def suppress_logly_recursion() -> Generator[None, None, None]:
    """Mark the current thread as executing inside an integration sink."""
    prev = getattr(_recursion_tls, "depth", 0)
    _recursion_tls.depth = prev + 1
    try:
        yield
    finally:
        _recursion_tls.depth = prev


def is_recursion_suppressed() -> bool:
    """Return True if the current thread is inside an integration sink."""
    return bool(getattr(_recursion_tls, "depth", 0))


def detect_canonical_level(message: str) -> str:
    """Infer a canonical level name from a formatted log message.

    Checks level tokens in severity-priority order so a message containing
    multiple tokens (e.g. ``"CRITICAL ... ERROR ..."``) resolves to the
    most severe one.

    Args:
        message: The formatted log message string.

    Returns:
        One of ``"CRITICAL"``, ``"ERROR"``, ``"WARNING"``, ``"NOTICE"``,
        ``"SUCCESS"``, ``"TRACE"``, ``"DEBUG"``, or ``"INFO"``.
    """
    upper = message.upper()
    if "FATAL" in upper or "CRITICAL" in upper:
        return "CRITICAL"
    if "ERROR" in upper or "FAIL" in upper:
        return "ERROR"
    if "WARNING" in upper or "WARN" in upper:
        return "WARNING"
    if "NOTICE" in upper:
        return "NOTICE"
    if "SUCCESS" in upper:
        return "SUCCESS"
    if "TRACE" in upper:
        return "TRACE"
    if "DEBUG" in upper:
        return "DEBUG"
    return "INFO"


def cli_echo(message: Any = None, *, err: bool = False) -> None:
    """Route CLI ``echo`` output through Logly (shared by click/typer).

    Args:
        message: Message to log. ``None`` is a no-op.
        err: If ``True``, log at ``WARNING``; otherwise ``INFO``.
    """
    if message is None:
        return
    level = "WARNING" if err else "INFO"
    try:
        logger.log(level, str(message))
    except Exception as exc:
        report_error("cli_echo", exc)
