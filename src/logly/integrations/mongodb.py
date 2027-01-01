"""MongoDB integration for Logly.

Provides ``MongoHandler`` that inserts log entries into MongoDB collections.

Requires ``pymongo``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[mongodb]

    # Option 2: pip
    pip install "logly[mongodb]"

    # Option 3: uv without extras
    uv add pymongo

    # Option 4: pip without extras
    pip install pymongo
"""

from __future__ import annotations

import importlib.util
import time
from typing import Any

_IMPORT_MSG = (  # pragma: no cover
    "pymongo is required for Logly MongoDB integration.\n"
    "Install with one of:\n"
    "  uv add logly[mongodb]       # recommended\n"
    "  pip install logly[mongodb]\n"
    "  uv add pymongo\n"
    "  pip install pymongo"
)  # pragma: no cover

__all__ = ["MongoHandler"]


class MongoHandler:
    """Insert log entries into a MongoDB collection.

    Usage::

        from logly import logger
        from logly.integrations.mongodb import MongoHandler

        handler = MongoHandler(
            "mongodb://localhost:27017",
            database="logs",
            collection="app_logs",
        )
        logger.add(handler, level="WARNING")

    Args:
        uri: MongoDB connection URI.
        database: Database name.
        collection: Collection name.
        timeout: Socket timeout in seconds.
    """

    def __init__(
        self,
        uri: str = "mongodb://localhost:27017",
        *,
        database: str = "logly",
        collection: str = "logs",
        timeout: float = 5.0,
    ) -> None:
        """Initialize the MongoDB handler.

        Args:
            uri: MongoDB connection URI.
            database: Database name.
            collection: Collection name.
            timeout: Socket timeout in seconds.

        Raises:
            ImportError: If ``pymongo`` is not installed.
        """
        if importlib.util.find_spec("pymongo") is None:  # pragma: no cover
            raise ImportError(_IMPORT_MSG)  # pragma: no cover

        from pymongo import MongoClient  # noqa: PLC0415  # pragma: no cover

        timeout_ms = int(timeout * 1000)
        self._uri = uri
        self._client: Any = MongoClient(
            uri,
            serverSelectionTimeoutMS=timeout_ms,
            connectTimeoutMS=timeout_ms,
            socketTimeoutMS=timeout_ms,
        )
        self._collection: Any = self._client[database][collection]
        self._logly_close_on_remove = True

    def write(self, message: str) -> None:
        """Insert one log entry into MongoDB."""
        from logly.integrations._utils import (  # noqa: PLC0415
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        try:
            with suppress_logly_recursion():
                self._collection.insert_one(  # pragma: no cover
                    {
                        "message": strip_ansi(message.rstrip("\n")),
                        "timestamp": time.time(),
                    }
                )
        except Exception as exc:
            report_error("MongoHandler", RuntimeError(type(exc).__name__))

    def flush(self) -> None:
        """No-op for MongoDB handler."""

    def close(self) -> None:
        """Close the MongoDB client."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            self._client.close()  # pragma: no cover
        except Exception as exc:
            report_error("MongoHandler", RuntimeError(type(exc).__name__))
