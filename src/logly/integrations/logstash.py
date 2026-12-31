"""Logstash integration for Logly.

Provides ``LogstashSink`` that sends log entries as JSON to Logstash
over TCP or UDP.

No extra dependencies required - uses only the Python standard library.

Install with::

    # Option 1: uv (recommended)
    uv add logly

    # Option 2: pip
    pip install logly
"""

from __future__ import annotations

import datetime
import json
import socket
from collections.abc import Mapping
from typing import Any

__all__ = ["LogstashSink"]


class LogstashSink:
    """Send log entries as JSON to a Logstash instance.

    Formats log entries as JSON in the Logstash event format and sends
    them over TCP or UDP.

    Usage::

        from logly import logger
        from logly.integrations.logstash import LogstashSink

        logger.add(
            LogstashSink(
                host="localhost",
                port=5959,
                protocol="tcp",
                message_type="logstash",
                tags=["app", "production"],
            ),
            level="INFO",
        )

    Args:
        host: Logstash server hostname or IP.
        port: Logstash server port.
        protocol: Transport protocol (``"tcp"`` or ``"udp"``).
        message_type: Logstash message type field.
        tags: Optional list of tags to add to each event.
        key_prefix: Optional prefix for all field names.
        timeout: Socket timeout in seconds.

    Raises:
        ValueError: If an unsupported protocol is specified.
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 5959,
        *,
        protocol: str = "tcp",
        message_type: str = "logstash",
        tags: list[str] | None = None,
        key_prefix: str = "",
        timeout: float = 5.0,
    ) -> None:
        """Initialize the Logstash sink.

        Args:
            host: Logstash server hostname or IP.
            port: Logstash server port.
            protocol: Transport protocol (``"tcp"`` or ``"udp"``).
            message_type: Logstash message type field.
            tags: Optional list of tags.
            key_prefix: Optional prefix for field names.
            timeout: Socket timeout in seconds.

        Raises:
            ValueError: If an unsupported protocol is specified.
        """
        if protocol not in ("tcp", "udp"):
            raise ValueError(f"Unsupported protocol: {protocol!r}, use 'tcp' or 'udp'")

        self.host = host
        self.port = port
        self.protocol = protocol
        self.message_type = message_type
        self.tags = tags or []
        self.key_prefix = key_prefix
        self.timeout = timeout
        self._socket: socket.socket | None = None
        self._sockaddr: tuple[Any, ...] | None = None
        self._logly_close_on_remove = True

    def _get_socket(self) -> socket.socket:
        """Get or create the socket connection.

        Returns:
            A connected socket instance.
        """
        if self._socket is None:
            if self.protocol == "tcp":
                self._socket = socket.create_connection(
                    (self.host, self.port), timeout=self.timeout
                )
            else:
                infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_DGRAM)
                family, socktype, proto, _canon, sockaddr = infos[0]
                sock = socket.socket(family, socktype, proto)
                sock.settimeout(self.timeout)
                self._socket = sock
                self._sockaddr = sockaddr
        return self._socket

    def _emit(self, message: str, record: Mapping[str, Any] | None = None) -> None:
        from logly.integrations._utils import (  # noqa: PLC0415
            json_default,
            level_from_record,
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        msg = strip_ansi(message.rstrip("\n"))
        if record is not None:
            level_name = level_from_record(record, msg)
            level = "DEBUG" if level_name == "TRACE" else level_name
        else:
            level = self._detect_level(msg)
        now = datetime.datetime.now(tz=datetime.timezone.utc)
        timestamp = f"{now.strftime('%Y-%m-%dT%H:%M:%S')}.{now.microsecond // 1000:03d}Z"
        event: dict[str, Any] = {
            "@timestamp": timestamp,
            "@version": "1",
            "message": msg,
            "level": level,
        }

        if self.message_type:
            event["type"] = self.message_type

        if self.tags:
            event["tags"] = self.tags

        if self.key_prefix:
            prefixed: dict[str, Any] = {}
            for key, value in event.items():
                prefixed[f"{self.key_prefix}{key}"] = value
            event = prefixed

        payload = json.dumps(event, default=json_default)

        try:
            with suppress_logly_recursion():
                if self.protocol == "tcp":
                    data = (payload + "\n").encode("utf-8")
                    sock = self._get_socket()
                    sock.sendall(data)  # pragma: no cover
                else:
                    data = payload.encode("utf-8")
                    sock = self._get_socket()
                    dest = self._sockaddr or (self.host, self.port)
                    sock.sendto(data, dest)  # pragma: no cover
        except Exception as exc:
            report_error("LogstashSink", exc)
            self.close()

    def write(self, message: str) -> None:
        """Send one log entry as JSON to Logstash.

        Args:
            message: The formatted log message to send.
        """
        self._emit(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Send one Logly record to Logstash using its real level."""
        self._emit(message, record=record)

    @staticmethod
    def _detect_level(message: str) -> str:
        """Detect log level from message content.

        Args:
            message: The log message string.

        Returns:
            Level name string.
        """
        from logly.integrations._utils import detect_canonical_level  # noqa: PLC0415

        canonical = detect_canonical_level(message)
        if canonical == "TRACE":
            return "DEBUG"
        return canonical

    def flush(self) -> None:
        """Flush pending data (no-op for Logstash handler)."""

    def close(self) -> None:
        """Close the socket connection."""
        if self._socket is not None:
            try:
                self._socket.close()  # pragma: no cover
            except Exception:
                pass
            self._socket = None
