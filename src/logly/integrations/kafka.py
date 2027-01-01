"""Kafka integration for Logly.

Provides ``KafkaHandler`` that publishes log entries to Kafka topics.

Requires ``confluent-kafka``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[kafka]

    # Option 2: pip
    pip install "logly[kafka]"

    # Option 3: uv without extras
    uv add confluent-kafka

    # Option 4: pip without extras
    pip install confluent-kafka
"""

from __future__ import annotations

import importlib.util
import json
import time

_IMPORT_MSG = (  # pragma: no cover
    "confluent-kafka is required for Logly Kafka integration.\n"
    "Install with one of:\n"
    "  uv add logly[kafka]       # recommended\n"
    "  pip install logly[kafka]\n"
    "  uv add confluent-kafka\n"
    "  pip install confluent-kafka"
)  # pragma: no cover

__all__ = ["KafkaHandler"]


class KafkaHandler:
    """Publish log entries to a Kafka topic.

    Usage::

        from logly import logger
        from logly.integrations.kafka import KafkaHandler

        handler = KafkaHandler(
            "localhost:9092",
            topic="app-logs",
            client_id="logly-producer",
        )
        logger.add(handler, level="WARNING")

    Args:
        bootstrap_servers: Comma-separated list of broker addresses.
        topic: Kafka topic to publish log messages to.
        client_id: Client identifier for the Kafka producer.
        acks: Acknowledgment mode (``"all"``, ``"1"``, ``"0"``).
        timeout: Delivery timeout in seconds.
    """

    def __init__(
        self,
        bootstrap_servers: str = "localhost:9092",
        *,
        topic: str = "logly-logs",
        client_id: str = "logly-producer",
        acks: str = "1",
        timeout: float = 5.0,
    ) -> None:
        """Initialize the Kafka handler.

        Args:
            bootstrap_servers: Comma-separated list of broker addresses.
            topic: Kafka topic to publish log messages to.
            client_id: Client identifier for the Kafka producer.
            acks: Acknowledgment mode (``"all"``, ``"1"``, ``"0"``).
            timeout: Delivery timeout in seconds.

        Raises:
            ImportError: If ``confluent-kafka`` is not installed.
        """
        if importlib.util.find_spec("confluent_kafka") is None:  # pragma: no cover
            raise ImportError(_IMPORT_MSG)  # pragma: no cover

        from confluent_kafka import (
            Producer,  # type: ignore[import-untyped]  # noqa: PLC0415  # pragma: no cover
        )

        self._producer = Producer(
            {
                "bootstrap.servers": bootstrap_servers,
                "client.id": client_id,
                "acks": acks,
                "message.timeout.ms": int(timeout * 1000),
            }
        )
        self.topic = topic
        self._timeout = timeout
        self._logly_close_on_remove = True

    @staticmethod
    def _on_delivery(err: object, _msg: object) -> None:
        if err is not None:
            from logly.integrations._utils import report_error  # noqa: PLC0415

            report_error(
                "KafkaHandler",
                err if isinstance(err, BaseException) else RuntimeError(str(err)),
            )

    def write(self, message: str) -> None:
        """Produce one log message to Kafka."""
        from logly.integrations._utils import (  # noqa: PLC0415
            json_default,
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        payload = json.dumps(
            {
                "message": strip_ansi(message.rstrip("\n")),
                "timestamp": time.time(),
            },
            default=json_default,
        ).encode("utf-8")

        try:
            with suppress_logly_recursion():
                self._producer.produce(  # pragma: no cover
                    self.topic, value=payload, on_delivery=self._on_delivery
                )
                self._producer.poll(0)  # pragma: no cover
        except Exception as exc:
            report_error("KafkaHandler", exc)

    def flush(self) -> None:
        """Flush pending messages to Kafka."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            self._producer.flush(timeout=getattr(self, "_timeout", 5.0))  # pragma: no cover
        except Exception as exc:
            report_error("KafkaHandler", exc)

    def close(self) -> None:
        """Flush and close the Kafka producer."""
        self.flush()
