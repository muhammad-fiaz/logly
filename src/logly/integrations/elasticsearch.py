"""Elasticsearch integration for Logly.

Provides ``ElasticsearchSink`` that indexes log entries into Elasticsearch.

Requires ``elasticsearch``.

Install with::

    # Option 1: uv (recommended)
    uv add logly[elasticsearch]

    # Option 2: pip
    pip install "logly[elasticsearch]"

    # Option 3: uv without extras
    uv add elasticsearch

    # Option 4: pip without extras
    pip install elasticsearch
"""

from __future__ import annotations

import base64
import datetime
import json
import re
import urllib.parse
import urllib.request
from typing import Any

_TIME_INDEX_RE = re.compile(r"\{time:([^}]+)\}")

_IMPORT_MSG = (  # pragma: no cover
    "elasticsearch is required for Logly Elasticsearch integration.\n"
    "Install with one of:\n"
    "  uv add logly[elasticsearch]       # recommended\n"
    "  pip install logly[elasticsearch]\n"
    "  uv add elasticsearch\n"
    "  pip install elasticsearch"
)  # pragma: no cover

__all__ = ["ElasticsearchSink"]


class ElasticsearchSink:
    """Index log entries into Elasticsearch.

    Posts each log message as a JSON document to the Elasticsearch
    ``_bulk`` API.

    Usage::

        from logly import logger
        from logly.integrations.elasticsearch import ElasticsearchSink

        logger.add(
            ElasticsearchSink(
                "http://localhost:9200",
                index="logs-{time:YYYY.MM.DD}",
            ),
            level="WARNING",
        )

    Args:
        endpoint: Elasticsearch URL.
        index: Index name pattern (supports ``{time:FORMAT}``).
        timeout: HTTP request timeout in seconds.
        username: Optional basic auth username.
        password: Optional basic auth password.
    """

    def __init__(
        self,
        endpoint: str = "http://localhost:9200",
        *,
        index: str = "logly-logs",
        timeout: float = 5.0,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        """Initialize the Elasticsearch sink.

        Args:
            endpoint: Elasticsearch URL.
            index: Index name pattern (supports ``{time:FORMAT}``).
            timeout: HTTP request timeout in seconds.
            username: Optional basic auth username.
            password: Optional basic auth password.
        """
        self._client: Any = None
        self._use_client = False
        self._password = password
        try:
            from elasticsearch import Elasticsearch  # pragma: no cover

            kwargs: dict[str, Any] = {"hosts": [endpoint], "request_timeout": timeout}
            if username and password:
                kwargs["basic_auth"] = (username, password)
            self._client = Elasticsearch(**kwargs)
            self._use_client = True
        except ImportError:
            pass

        self.endpoint = endpoint.rstrip("/")
        self.index = index
        self.timeout = timeout
        self._auth = None
        if username and password:
            self._auth = base64.b64encode(f"{username}:{password}".encode()).decode()
        self._logly_close_on_remove = True

    def _resolve_index(self) -> str:
        """Render ``{time:FORMAT}`` tokens in the index pattern using UTC time."""
        if "{time:" not in self.index:
            return self.index
        now = datetime.datetime.now(tz=datetime.timezone.utc)

        def _replace(match: re.Match[str]) -> str:
            fmt = match.group(1)
            fmt = (
                fmt.replace("YYYY", "%Y")
                .replace("YY", "%y")
                .replace("MM", "%m")
                .replace("DD", "%d")
                .replace("HH", "%H")
                .replace("mm", "%M")
                .replace("ss", "%S")
            )
            return now.strftime(fmt)

        return _TIME_INDEX_RE.sub(_replace, self.index)

    def write(self, message: str) -> None:
        """Index one log entry."""
        from logly.integrations._utils import (  # noqa: PLC0415
            json_default,
            redact_url,
            report_error,
            strip_ansi,
            suppress_logly_recursion,
        )

        msg = strip_ansi(message.rstrip("\n"))
        index_name = self._resolve_index()
        try:
            with suppress_logly_recursion():
                if self._use_client and self._client is not None:
                    self._client.index(  # pragma: no cover
                        index=index_name,
                        document={"message": msg},
                    )
                    return

                # Fallback to raw HTTP
                doc = json.dumps({"message": msg}, default=json_default).encode("utf-8")
                encoded_index = urllib.parse.quote(index_name, safe="")
                url = f"{self.endpoint}/{encoded_index}/_doc"
                headers: dict[str, str] = {"Content-Type": "application/json"}
                if self._auth:
                    headers["Authorization"] = f"Basic {self._auth}"

                request = urllib.request.Request(url, data=doc, headers=headers, method="POST")
                with urllib.request.urlopen(
                    request, timeout=self.timeout
                ) as response:  # pragma: no cover
                    response.read()
        except Exception as exc:
            err_msg = str(exc)
            password = getattr(self, "_password", None)
            if password:
                err_msg = err_msg.replace(password, "***")
            report_error(
                "ElasticsearchSink", RuntimeError(f"{redact_url(self.endpoint)}: {err_msg}")
            )

    def flush(self) -> None:
        """Flush Elasticsearch bulk operations."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        if self._use_client and self._client is not None:
            try:
                self._client.indices.refresh(index=self._resolve_index())  # pragma: no cover
            except Exception as exc:
                report_error("ElasticsearchSink", exc)

    def close(self) -> None:
        """Close the Elasticsearch client."""
        from logly.integrations._utils import report_error  # noqa: PLC0415

        if self._use_client and self._client is not None:
            try:
                self._client.close()  # pragma: no cover
            except Exception as exc:
                report_error("ElasticsearchSink", exc)
