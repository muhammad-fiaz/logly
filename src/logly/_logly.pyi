"""Logly type stubs.

Provides type annotations for the native ``logly._logly`` extension
module. Logly is a Rust-powered, high-performance logging library for
Python with structured sinks, custom levels, rotation, compression, and
telemetry integrations.
"""

import os
from collections.abc import Callable, Sequence
from typing import Any, final

from logly.models import PrettyJsonConfig

__all__ = [
    "BatchHttpJsonSink",
    "HttpJsonSink",
    "SyslogSink",
    "TcpSink",
    "UdpSink",
    "_Logger",
    "__version__",
    "colorize",
    "format_exception_text",
    "inspect_level",
    "list_levels",
    "paint_themed",
    "parse_compression_str",
    "parse_retention_str",
    "parse_rich_markup",
    "parse_rotation_str",
    "register_custom_level",
    "render_message",
    "resolve_level_name",
    "strip_rich_tags",
    "unsupported",
]
__version__: str
"""Current version of the logly package."""

@final
class _Logger:
    """Native Rust logger engine (internal).

    This class wraps the PyO3-based Rust implementation and provides
    low-level logging operations. It is not intended for direct use;
    use :class:`~logly.Logger` instead.

    The engine manages sink dispatch, level filtering, format rendering,
    and record construction entirely in Rust for maximum performance.
    """

    def __new__(cls) -> _Logger:
        """Initialize a new native Rust logger engine."""
        ...
    def add(
        self,
        sink: Any,
        *,
        level: str = "INFO",
        format: str | Callable[[dict[str, Any]], str] | None = None,
        colorize: bool | None = None,
        serialize: bool = False,
        pretty_json: bool | PrettyJsonConfig | None = None,
        enqueue: bool = False,
        enqueue_capacity: int = 1000,
        enqueue_policy: str = "drop_newest",
        rotation: Any | None = None,
        retention: Any | None = None,
        compression: Any | None = None,
        namer: Callable[[str], str | os.PathLike[str]] | None = None,
        delay: bool = False,
        watch: bool = False,
        mode: str = "a",
        encoding: str = "utf-8",
        filter: Any | None = None,
        patch: Any | None = None,
    ) -> int:
        """Add a sink to the native engine.

        Args:
            sink: The sink target (file path, callable, or sink object).
            level: Minimum log level for this sink.
            format: Format template string or callable formatter.
            colorize: Whether to colorize output. ``None`` auto-detects.
            serialize: Whether to output JSON instead of plain text.
            pretty_json: Whether to pretty-print JSON output.
            enqueue: Whether to use background queue for async dispatch.
            rotation: Rotation policy (size, time, clock, or weekday).
            retention: Retention policy (count or time-based).
            compression: Compression codec for rotated files.
            namer: Custom rotated-file naming function for file sinks.
                It receives the default rotated path and returns the
                destination path for the rotated file (a string or a
                path-like object). Invalid or already-existing results
                fall back to the default naming.
            delay: Whether to delay file creation until first log.
            watch: Whether to watch for file changes.
            mode: File open mode (``"a"`` for append, ``"w"`` for overwrite).
            encoding: File encoding (default ``"utf-8"``).
            filter: Filter callable or mapping for selective logging.
            patch: Patcher callable to modify records before dispatch.

        Returns:
            Integer sink ID for later removal.
        """
        ...
    def remove(self, sink_id: int | None = None) -> None:
        """Remove a sink or all sinks from the engine.

        Args:
            sink_id: The sink ID to remove. If ``None``, removes all sinks.
        """
        ...
    def dropped_count(self, sink_id: int | None = None) -> int:
        """Return dropped record count for one sink or summed across all sinks."""
        ...
    def complete(self) -> None:
        """Wait for all enqueued messages to be processed.

        Blocks until the background worker queue is drained. Should be
        called before process exit when using ``enqueue=True`` sinks.
        """
        ...
    def min_level(self) -> int | None:
        """Return the minimum numeric priority among active sinks, or None if no sinks exist."""
        ...
    def enable(self, name: str) -> None:
        """Enable logging for a logger name.

        Names match exactly.

        Args:
            name: Logger name to enable (e.g. ``"app"``).
        """
        ...
    def disable(self, name: str) -> None:
        """Disable logging for a logger name.

        Names match exactly.

        Args:
            name: Logger name to disable (e.g. ``"app"``).
        """
        ...
    def log(self, level: str, message: str) -> None:
        """Log a message at a named level.

        Args:
            level: Level name (e.g. ``"INFO"``, ``"ERROR"``).
            message: The log message text.
        """
        ...
    def log_plain(self, level: str, message: str, name: str) -> None:
        """Fast positional path for plain messages without metadata."""
        ...
    def log_ctx(self, level: str, message: str, name: str, extra: dict[str, str]) -> None:
        """Fast positional path for messages with string extra fields."""
        ...
    def log_structured(
        self,
        level: str,
        message: str,
        *,
        name: str | None = None,
        file: str | None = None,
        line: int | None = None,
        function: str | None = None,
        module: str | None = None,
        thread_name: str | None = None,
        process_id: int | None = None,
        extra: dict[str, str] | None = None,
        exception: str | None = None,
        colors: bool = False,
    ) -> None:
        """Log a structured message with full record metadata.

        Args:
            level: Level name (e.g. ``"INFO"``).
            message: The log message text.
            name: Logger name.
            file: Source file path.
            line: Source line number.
            function: Source function name.
            module: Source module name.
            thread_name: Thread name.
            process_id: Process ID.
            extra: Additional key-value pairs to attach.
            exception: Formatted exception text.
            colors: Whether to apply ANSI color codes.
        """
        ...
    def trace(self, message: str) -> None:
        """Log at TRACE level (priority 5).

        Args:
            message: The log message text.
        """
        ...
    def debug(self, message: str) -> None:
        """Log at DEBUG level (priority 10).

        Args:
            message: The log message text.
        """
        ...
    def info(self, message: str) -> None:
        """Log at INFO level (priority 20).

        Args:
            message: The log message text.
        """
        ...
    def notice(self, message: str) -> None:
        """Log at NOTICE level (priority 25).

        Args:
            message: The log message text.
        """
        ...
    def success(self, message: str) -> None:
        """Log at SUCCESS level (priority 30).

        Args:
            message: The log message text.
        """
        ...
    def warning(self, message: str) -> None:
        """Log at WARNING level (priority 40).

        Args:
            message: The log message text.
        """
        ...
    def warn(self, message: str) -> None:
        """Alias for :meth:`warning`.

        Args:
            message: The log message text.
        """
        ...
    def error(self, message: str) -> None:
        """Log at ERROR level (priority 50).

        Args:
            message: The log message text.
        """
        ...
    def fail(self, message: str) -> None:
        """Log at FAIL level (priority 55).

        Args:
            message: The log message text.
        """
        ...
    def critical(self, message: str) -> None:
        """Log at CRITICAL level (priority 60).

        Args:
            message: The log message text.
        """
        ...
    def fatal(self, message: str) -> None:
        """Log at FATAL level (priority 70).

        Args:
            message: The log message text.
        """
        ...
    def audit(self, message: str) -> None:
        """Log at AUDIT level (custom, must be registered first).

        Args:
            message: The log message text.
        """
        ...

@final
class HttpJsonSink:
    """HTTP JSON sink for sending logs to HTTP endpoints.

    Posts log records as JSON to a specified HTTP endpoint. Useful for
    log aggregation services like Loki, Elasticsearch, or custom APIs.

    Usage::

        from logly import logger
        from logly._logly import HttpJsonSink

        logger.add(HttpJsonSink(url="http://localhost:3100/loki/api/v1/push"))

    Args:
        url: HTTP endpoint URL to post logs to.
        method: HTTP method (default ``"POST"``).
        headers: List of ``(name, value)`` header tuples.
        timeout: Request timeout in seconds (default ``30``).
    """

    def __new__(
        cls,
        url: str,
        *,
        method: str = "POST",
        headers: list[tuple[str, str]] | None = None,
        timeout: int = 30,
    ) -> HttpJsonSink: ...
    def write(self, line: str) -> None:
        """Write a formatted log line to the HTTP endpoint.

        Args:
            line: The formatted log line to send.
        """
        ...
    def flush(self) -> None:
        """Flush any pending writes."""
        ...

@final
class BatchHttpJsonSink:
    """Batch HTTP JSON sink for sending logs to HTTP endpoints in batches.

    Collects log records and sends them as a JSON array to reduce HTTP
    requests. More efficient for high-throughput logging scenarios.

    Usage::

        from logly import BatchHttpJsonSink, logger

        sink = BatchHttpJsonSink(
            url="https://logs.example.com/ingest",
            batch_size=100,
            flush_interval=5,
            headers=[("Authorization", "Bearer token")],
        )
        logger.add(sink, level="INFO")

    Args:
        url: HTTP endpoint URL to post logs to.
        method: HTTP method (default ``"POST"``).
        headers: List of ``(name, value)`` header tuples.
        timeout: Request timeout in seconds (default ``30``).
        batch_size: Maximum records per batch (default ``100``).
        flush_interval: Maximum seconds between flushes (default ``5``).
    """

    def __new__(
        cls,
        url: str,
        *,
        method: str = "POST",
        headers: list[tuple[str, str]] | None = None,
        timeout: int = 30,
        batch_size: int = 100,
        flush_interval: int = 5,
    ) -> BatchHttpJsonSink: ...
    def write(self, line: str) -> None:
        """Write a formatted log line to the batch buffer.

        Args:
            line: The formatted log line to add to the batch.
        """
        ...
    def flush(self) -> None:
        """Flush all buffered records to the HTTP endpoint."""
        ...
    def buffer_len(self) -> int:
        """Return the number of buffered records."""
        ...

@final
class TcpSink:
    """TCP sink for sending logs over TCP connections.

    Maintains a persistent TCP connection and sends log lines delimited
    by a configurable separator.

    Usage::

        from logly import logger
        from logly._logly import TcpSink

        logger.add(TcpSink(host="127.0.0.1", port=514))

    Args:
        host: Remote host address (default ``"127.0.0.1"``).
        port: Remote port number (default ``514``).
        delimiter: Line delimiter (default ``"\\n"``).
    """

    def __new__(
        cls, host: str = "127.0.0.1", port: int = 514, delimiter: str = "\n"
    ) -> TcpSink: ...
    def connect(self) -> None:
        """Establish the TCP connection."""
        ...
    def write(self, line: str) -> None:
        """Write a formatted log line over TCP.

        Args:
            line: The formatted log line to send.
        """
        ...
    def flush(self) -> None:
        """Flush any pending writes."""
        ...

@final
class UdpSink:
    """UDP sink for sending logs over UDP.

    Sends each log line as a separate UDP datagram. Suitable for
    high-throughput logging where occasional packet loss is acceptable.

    Usage::

        from logly import logger
        from logly._logly import UdpSink

        logger.add(UdpSink(host="127.0.0.1", port=514))

    Args:
        host: Remote host address (default ``"127.0.0.1"``).
        port: Remote port number (default ``514``).
    """

    def __new__(cls, host: str = "127.0.0.1", port: int = 514) -> UdpSink: ...
    def write(self, line: str) -> None:
        """Write a formatted log line over UDP.

        Args:
            line: The formatted log line to send.
        """
        ...
    def flush(self) -> None:
        """Flush the sink (no-op; UDP delivery is fire-and-forget)."""
        ...

@final
class SyslogSink:
    """Syslog sink for sending logs to syslog servers.

    Supports both RFC 3164 (BSD) and RFC 5424 (modern) formats over
    TCP or UDP transport.

    Usage::

        from logly import logger
        from logly._logly import SyslogSink

        logger.add(SyslogSink(host="127.0.0.1", port=514))

    Args:
        host: Syslog server address (default ``"127.0.0.1"``).
        port: Syslog server port (default ``514``).
        facility: Syslog facility (default ``"USER"``). Common values:
            ``"KERN"``, ``"USER"``, ``"MAIL"``, ``"DAEMON"``, ``"AUTH"``,
            ``"SYSLOG"``, ``"LPR"``, ``"NEWS"``, ``"UUCP"``, ``"CRON"``,
            ``"LOCAL0"``-``"LOCAL7"``
        transport: Transport protocol (default ``"UDP"``). Use ``"TCP"`` for
            reliable delivery.
        format: Syslog format (default ``"RFC3164"``). Use ``"RFC5424"`` for
            the modern format.
        process_name: Process name for syslog identification.
    """

    def __new__(
        cls,
        host: str = "127.0.0.1",
        port: int = 514,
        facility: str = "USER",
        transport: str = "UDP",
        format: str = "RFC3164",
        process_name: str = "logly",
    ) -> SyslogSink: ...
    def write(self, line: str) -> None:
        """Write a formatted log line to the syslog server.

        Args:
            line: The formatted log line to send.
        """
        ...
    def flush(self) -> None:
        """Flush any pending writes."""
        ...

def register_custom_level(
    name: str,
    priority: int,
    color: str | None = None,
    icon: str | None = None,
) -> str:
    """Register a custom log level.

    Args:
        name: Level name (e.g. ``"VERBOSE"``).
        priority: Numeric priority (lower = more verbose).
        color: Optional ANSI color code (e.g. ``"red"``, ``"#ff0000"``).
        icon: Optional icon/emoji for the level (e.g. ``">"``).

    Returns:
        The registered level name.

    Example::

        register_custom_level("VERBOSE", 5, "cyan", icon=">")
        logger.log("VERBOSE", "Detailed info")
    """
    ...

def inspect_level(name: str) -> tuple[str, int, str | None, str | None]:
    """Inspect a log level's configuration.

    Args:
        name: Level name to inspect.

    Returns:
        Tuple of ``(name, numeric_priority, color_or_none, icon_or_none)``.

    Example::

        name, pri, color, icon = inspect_level("INFO")
        # ("INFO", 20, None, None)
    """
    ...

def list_levels() -> list[str]:
    """List all registered level names in severity order.

    Returns:
        List of level name strings.

    Example::

        levels = list_levels()
        # ["TRACE", "DEBUG", "INFO", "NOTICE", "SUCCESS", ...]
    """
    ...

def unsupported(name: str) -> None:
    """Mark a feature as unsupported.

    Args:
        name: Feature name.
    """
    ...

def parse_rotation_str(value: str) -> str:
    """Parse a rotation string into a normalized value.

    Args:
        value: Rotation string (e.g. ``"10 MB"``).

    Returns:
        Normalized rotation value.

    Example::

        parse_rotation_str("10 MB")  # "10485760"
        parse_rotation_str("daily")  # "daily"
    """
    ...

def parse_retention_str(value: str) -> str:
    """Parse a retention string into a normalized value.

    Args:
        value: Retention string (e.g. ``"30 days"``).

    Returns:
        Normalized retention value.

    Example::

        parse_retention_str("30 days")  # "2592000"
    """
    ...

def parse_compression_str(value: str) -> str:
    """Parse a compression string into a normalized codec name.

    Args:
        value: Compression string (e.g. ``"gzip"``).

    Returns:
        Normalized codec name.

    Example::

        parse_compression_str("gz")  # "gzip"
    """
    ...

def resolve_level_name(value: str) -> str:
    """Resolve a level name or number to its canonical name.

    Args:
        value: Level name or numeric string.

    Returns:
        Canonical level name.

    Example::

        resolve_level_name("20")  # "INFO"
        resolve_level_name("info")  # "INFO"
    """
    ...

def format_exception_text(exc: Any, backtrace: bool = False) -> str | None:
    """Format an exception as a text string.

    Args:
        exc: Exception instance.
        backtrace: Whether to include full backtrace with variable values.

    Returns:
        Formatted exception text, or ``None`` if formatting fails.

    Example::

        try:
            1 / 0
        except Exception as e:
            text = format_exception_text(e)
    """
    ...

def render_message(
    message: str,
    args: Sequence[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    lazy: bool = False,
) -> str:
    """Render a log message with format arguments.

    Args:
        message: Format string with ``{}`` or ``{name}`` placeholders.
        args: Positional format arguments.
        kwargs: Keyword format arguments.
        lazy: Whether to defer formatting.

    Returns:
        Rendered message string.

    Example::

        render_message("Hello {}", ["world"])  # "Hello world"
        render_message("User {name}", kwargs={"name": "alice"})  # "User alice"
    """
    ...

def strip_rich_tags(text: str) -> str:
    """Strip Rich-style ``<tag>`` and ``</tag>`` markup from a string.

    Removes HTML-like tags such as ``<bold>``, ``<red>``, ``</green>``, etc.,
    returning plain text without ANSI escape codes. Useful when you need
    clean text for file output or external services.

    Args:
        text: String that may contain Rich-style markup tags.

    Returns:
        The string with all ``<tag>`` and ``</tag>`` sequences removed.

    Example::

        strip_rich_tags("<bold>Hello</bold> <red>World</red>")
        # Returns: "Hello World"
    """
    ...

def paint_themed(text: str, level_name: str, colorize: bool = True) -> str:
    """Apply theme-aware coloring based on a logical level name.

    Maps a level name (e.g. ``"success"``, ``"error"``) to the appropriate
    ANSI color based on the built-in theme.

    Args:
        text: The text to colorize.
        level_name: Logical level name (e.g. ``"success"``, ``"error"``).
        colorize: Whether to emit ANSI codes. If ``False``, returns text unchanged.

    Returns:
        The text wrapped in ANSI color codes, or plain text if ``colorize=False``.

    Example::

        paint_themed("Done!", "success", colorize=True)
        # Returns: "\\033[32mDone!\\033[0m" (green text)
    """
    ...

def colorize(text: str, color: str, colorize: bool = True) -> str:
    """Colorize text with a named ANSI color.

    Wraps the given text in ANSI escape codes for the specified color.
    If ``colorize`` is ``False``, returns the text unchanged.

    Args:
        text: The text to colorize.
        color: ANSI color name (e.g. ``"red"``, ``"bold_blue"``, ``"green"``).
        colorize: Whether to emit ANSI codes.

    Returns:
        The text wrapped in ANSI color codes, or plain text if ``colorize=False``.

    Example::

        colorize("Error!", "red", colorize=True)
        # Returns: "\\033[31mError!\\033[0m"
    """
    ...

def parse_rich_markup(text: str, colorize: bool) -> str:
    """Parse Rich-style markup tags and return ANSI-escaped text.

    Supports both ``<tag>`` (angle-bracket) and ``[tag]`` (Rich-style) syntax.
    For ``<tag>`` syntax, also supports comma-separated tokens like ``<bold, cyan, white>``.
    For ``[tag]`` syntax, supports Rich conventions like ``[red]``, ``[on red]``,
    ``[bold red on white]``.

    Args:
        text: Text containing markup tags.
        colorize: Whether to convert tags to ANSI escape codes. If ``False``, tags are stripped.

    Returns:
        The text with markup tags converted to ANSI escape sequences, or plain text if ``colorize=False``.

    Example::

        parse_rich_markup("<bold>hello</bold>", True)
        # Returns: "\\033[1mhello\\033[0m"

        parse_rich_markup("[red]error[/red]", True)
        # Returns: "\\033[31merror\\033[0m"

        parse_rich_markup("<bold, cyan>text</>", True)
        # Returns: "\\033[1;36mtext\\033[0m"
    """
    ...
