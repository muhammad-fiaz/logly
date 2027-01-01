"""PostgreSQL integration for Logly.

Provides ``PostgresHandler`` that inserts log entries into PostgreSQL tables.

Requires ``psycopg2``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[postgresql]

    # Option 2: pip
    pip install "logly[postgresql]"

    # Option 3: uv without extras
    uv add psycopg2-binary

    # Option 4: pip without extras
    pip install psycopg2-binary
"""

from __future__ import annotations

import importlib.util
import re
import time

_IMPORT_MSG = (  # pragma: no cover
    "psycopg2 is required for Logly PostgreSQL integration.\n"
    "Install with one of:\n"
    "  uv add logly[postgresql]       # recommended\n"
    "  pip install logly[postgresql]\n"
    "  uv add psycopg2-binary\n"
    "  pip install psycopg2-binary"
)  # pragma: no cover

__all__ = ["PostgresHandler"]

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS {table} (
    id SERIAL PRIMARY KEY,
    message TEXT NOT NULL,
    timestamp DOUBLE PRECISION NOT NULL,
    created_at TIMESTAMP DEFAULT NOW()
)
"""

_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


class PostgresHandler:
    """Insert log entries into a PostgreSQL table.

    Usage::

        from logly import logger
        from logly.integrations.postgresql import PostgresHandler

        handler = PostgresHandler(
            "postgresql://user:pass@localhost:5432/logs",
            table="app_logs",
        )
        logger.add(handler, level="WARNING")

    Args:
        dsn: PostgreSQL connection string.
        table: Table name for log storage.
        create_table: Automatically create table if it does not exist.
    """

    def __init__(
        self,
        dsn: str = "postgresql://localhost:5432/logly",
        *,
        table: str = "logly_logs",
        create_table: bool = True,
    ) -> None:
        """Initialize the PostgreSQL handler.

        Args:
            dsn: PostgreSQL connection string.
            table: Table name for log storage.
            create_table: Automatically create table if it does not exist.

        Raises:
            ImportError: If ``psycopg2`` is not installed.
        """
        if importlib.util.find_spec("psycopg2") is None:  # pragma: no cover
            raise ImportError(_IMPORT_MSG)  # pragma: no cover

        if not _IDENTIFIER_RE.match(table) or len(table.encode("utf-8")) > 63:
            raise ValueError(
                f"Invalid table name {table!r}. Table names must be alphanumeric identifiers "
                "of at most 63 bytes."
            )

        import psycopg2 as _psycopg2  # noqa: PLC0415  # pragma: no cover

        self._conn = _psycopg2.connect(dsn, connect_timeout=5)  # pragma: no cover
        self._table = table
        self._logly_close_on_remove = True

        if create_table:
            self._ensure_table()

    def _ensure_table(self) -> None:
        """Create the log table if it does not exist."""
        with self._conn.cursor() as cur:
            cur.execute(_CREATE_TABLE_SQL.format(table=self._table))  # pragma: no cover
        self._conn.commit()  # pragma: no cover

    def write(self, message: str) -> None:
        """Insert one log entry into PostgreSQL."""
        from logly.integrations._utils import (  # noqa: PLC0415
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        try:
            with suppress_logly_recursion():
                with self._conn.cursor() as cur:
                    cur.execute(  # pragma: no cover
                        f"INSERT INTO {self._table} (message, timestamp) VALUES (%s, %s)",
                        (strip_ansi(message.rstrip("\n")), time.time()),
                    )
                self._conn.commit()  # pragma: no cover
        except Exception as exc:
            try:
                self._conn.rollback()
            except Exception:
                pass
            report_error("PostgresHandler", RuntimeError(type(exc).__name__))

    def flush(self) -> None:
        """Commit any pending transaction."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            self._conn.commit()  # pragma: no cover
        except Exception as exc:
            report_error("PostgresHandler", RuntimeError(type(exc).__name__))

    def close(self) -> None:
        """Close the PostgreSQL connection."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        try:
            self._conn.close()  # pragma: no cover
        except Exception as exc:
            report_error("PostgresHandler", RuntimeError(type(exc).__name__))
