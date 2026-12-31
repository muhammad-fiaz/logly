"""Graylog GELF integration for Logly.

Provides ``GraylogSink`` that sends log entries in GELF format to
Graylog over TCP or UDP.

No extra dependencies required - uses only the Python standard library.

Install with::

    # Option 1: uv (recommended)
    uv add logly

    # Option 2: pip
    pip install logly
"""

from __future__ import annotations

import json
import platform
import random
import socket
import struct
import time
import zlib
from collections.abc import Mapping
from typing import Any

__all__ = ["GraylogSink"]

_GELF_LEVEL_MAP: dict[str, int] = {
    "TRACE": 7,
    "DEBUG": 7,
    "INFO": 6,
    "NOTICE": 6,
    "SUCCESS": 6,
    "WARNING": 4,
    "ERROR": 3,
    "FAIL": 3,
    "CRITICAL": 2,
    "FATAL": 2,
    "AUDIT": 6,
}


class GraylogSink:
    """Send log entries in GELF format to a Graylog server.

    Formats log entries as GELF (Graylog Extended Log Format) and sends
    them over TCP or UDP. Supports GELF 1.0 and 1.1.

    Usage::

        from logly import logger
        from logly.integrations.graylog import GraylogSink

        logger.add(
            GraylogSink(
                host="localhost",
                port=12201,
                protocol="udp",
                graylog_version="1.1",
            ),
            level="INFO",
        )

    Args:
        host: Graylog server hostname or IP.
        port: Graylog server port.
        protocol: Transport protocol (``"tcp"`` or ``"udp"``).
        graylog_version: GELF version (``"1.0"`` or ``"1.1"``).
        chunk_size: Maximum chunk size in bytes for UDP (default 8192).
        facility: Optional facility name for the GELF message.
        hostname: Override hostname field (defaults to system hostname).
        timeout: Socket timeout in seconds.

    Raises:
        ValueError: If an unsupported protocol or GELF version is specified.
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 12201,
        *,
        protocol: str = "udp",
        graylog_version: str = "1.1",
        chunk_size: int = 8192,
        facility: str | None = None,
        hostname: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Initialize the Graylog sink.

        Args:
            host: Graylog server hostname or IP.
            port: Graylog server port.
            protocol: Transport protocol (``"tcp"`` or ``"udp"``).
            graylog_version: GELF version (``"1.0"`` or ``"1.1"``).
            chunk_size: Maximum chunk size for UDP.
            facility: Optional facility name.
            hostname: Override hostname.
            timeout: Socket timeout in seconds.

        Raises:
            ValueError: If an unsupported protocol or GELF version is specified.
        """
        if protocol not in ("tcp", "udp"):
            raise ValueError(f"Unsupported protocol: {protocol!r}, use 'tcp' or 'udp'")
        if graylog_version not in ("1.0", "1.1"):
            raise ValueError(f"Unsupported GELF version: {graylog_version!r}")

        self.host = host
        self.port = port
        self.protocol = protocol
        self.graylog_version = graylog_version
        self.chunk_size = chunk_size
        self.facility = facility
        self.hostname_override = hostname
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
            canonical_from_priority,
            json_default,
            level_from_record,
            priority_from_record,
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        msg = strip_ansi(message.rstrip("\n"))
        hostname = self.hostname_override or platform.node()
        if record is not None:
            level_name = level_from_record(record, msg)
            gelf_level = _GELF_LEVEL_MAP.get(level_name)
            if gelf_level is None:
                bucket = canonical_from_priority(priority_from_record(record, level_name))
                gelf_level = _GELF_LEVEL_MAP.get(bucket, 6)
        else:
            gelf_level = _GELF_LEVEL_MAP.get(self._detect_level(msg), 6)

        event: dict[str, Any] = {
            "version": self.graylog_version,
            "host": hostname,
            "short_message": msg,
            "level": gelf_level,
            "timestamp": time.time(),
        }

        if self.facility:
            event["facility"] = self.facility

        payload = json.dumps(event, default=json_default).encode("utf-8")

        # GELF 1.1 TCP forbids compression because null bytes delimit frames.
        if self.protocol == "udp" and self.graylog_version == "1.1" and len(payload) > 100:
            compressed = zlib.compress(payload)
            if len(compressed) < len(payload):
                payload = compressed

        try:
            with suppress_logly_recursion():
                if self.protocol == "udp" and len(payload) > self.chunk_size:
                    self._send_chunked(payload)
                else:
                    sock = self._get_socket()
                    if self.protocol == "tcp":
                        sock.sendall(payload + b"\x00")  # pragma: no cover
                    else:
                        dest = self._sockaddr or (self.host, self.port)
                        sock.sendto(payload, dest)  # pragma: no cover
        except Exception as exc:
            report_error("GraylogSink", exc)
            self.close()

    def write(self, message: str) -> None:
        """Send one log entry as GELF to Graylog.

        Args:
            message: The formatted log message to send.
        """
        self._emit(message, record=None)

    def write_record(self, message: str, record: Mapping[str, Any]) -> None:
        """Send one Logly record to Graylog using its real level."""
        self._emit(message, record=record)

    def _send_chunked(self, data: bytes) -> None:
        """Send data as GELF chunks over UDP.

        GELF chunked messages start with the 2-byte magic header
        ``0x1e 0x0f``, followed by an 8-byte message ID, 1-byte sequence
        number, and 1-byte chunk count (maximum 128 chunks).

        Args:
            data: The complete GELF message bytes.
        """
        sock = self._get_socket()
        dest = self._sockaddr or (self.host, self.port)
        message_id = random.getrandbits(64)
        num_chunks = (len(data) + self.chunk_size - 1) // self.chunk_size
        if num_chunks > 128:
            raise ValueError(f"GELF message requires {num_chunks} chunks (max 128)")

        for i in range(num_chunks):
            chunk = data[i * self.chunk_size : (i + 1) * self.chunk_size]
            header = b"\x1e\x0f" + struct.pack(">QBB", message_id, i, num_chunks)
            sock.sendto(header + chunk, dest)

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
        """Flush pending data (no-op for Graylog handler)."""

    def close(self) -> None:
        """Close the socket connection."""
        if self._socket is not None:
            try:
                self._socket.close()  # pragma: no cover
            except Exception:
                pass
            self._socket = None
