"""Regression tests for stdlib network, log aggregation, and webhook sinks."""

from __future__ import annotations

import datetime
import json
import re
import urllib.error
import urllib.request
from typing import Any, Literal
from unittest.mock import MagicMock, patch

import pytest

from logly.integrations.datadog import DatadogSink
from logly.integrations.discord import DiscordHandler
from logly.integrations.email import EmailHandler
from logly.integrations.graylog import GraylogSink
from logly.integrations.http import HttpHandler
from logly.integrations.logstash import LogstashSink
from logly.integrations.loki import LokiSink
from logly.integrations.seq import SeqSink
from logly.integrations.slack import SlackHandler


def test_graylog_udp_chunked_header_has_magic_bytes() -> None:
    packets: list[bytes] = []
    fake_sock = MagicMock()
    fake_sock.sendto.side_effect = lambda data, _addr: packets.append(data)

    sink = GraylogSink(
        host="127.0.0.1",
        port=12201,
        protocol="udp",
        graylog_version="1.0",
        chunk_size=64,
    )
    sink._socket = fake_sock
    sink.write("A" * 200)

    assert len(packets) > 1
    for pkt in packets:
        assert pkt[:2] == b"\x1e\x0f"


def test_graylog_tcp_is_uncompressed_and_null_terminated() -> None:
    sent: list[bytes] = []
    fake_sock = MagicMock()
    fake_sock.sendall.side_effect = sent.append

    sink = GraylogSink(
        host="127.0.0.1",
        port=12201,
        protocol="tcp",
        graylog_version="1.1",
    )
    sink._socket = fake_sock
    sink.write("hello tcp " * 30)

    assert len(sent) == 1
    assert sent[0].endswith(b"\x00")
    parsed = json.loads(sent[0][:-1].decode("utf-8"))
    assert parsed["version"] == "1.1"
    assert "hello tcp" in parsed["short_message"]


def test_graylog_reports_error_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    fake_sock = MagicMock()
    fake_sock.sendto.side_effect = OSError("udp send failed")

    sink = GraylogSink(host="127.0.0.1", port=12201, protocol="udp")
    sink._socket = fake_sock
    sink.write("boom")

    assert "GraylogSink" in capsys.readouterr().err


def test_logstash_timestamp_has_real_milliseconds_and_reports_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    events: list[dict[str, Any]] = []
    fake_sock = MagicMock()
    fake_sock.sendto.side_effect = lambda data, _addr: events.append(
        json.loads(data.decode("utf-8"))
    )

    fixed_dt = datetime.datetime(2027, 1, 1, 12, 30, 45, 123000, tzinfo=datetime.timezone.utc)
    sink = LogstashSink(host="127.0.0.1", port=5959, protocol="udp")
    sink._socket = fake_sock
    with patch("logly.integrations.logstash.datetime") as fake_dt_mod:
        fake_dt_mod.datetime.now.return_value = fixed_dt
        fake_dt_mod.timezone = datetime.timezone
        sink.write("hello")

    assert events[0]["@timestamp"] == "2027-01-01T12:30:45.123Z"

    fake_sock.sendto.side_effect = TimeoutError("timed out")
    sink.write("fail")
    assert "LogstashSink" in capsys.readouterr().err


def test_seq_uses_rendered_message_field_and_reports_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    payloads: list[dict[str, Any]] = []

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def read(self) -> bytes:
            return b"{}"

    def _fake_open(req: urllib.request.Request, timeout: float = 5.0) -> _Resp:
        assert isinstance(req.data, bytes)
        payloads.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    sink = SeqSink(server_url="http://127.0.0.1:5341")
    with patch("urllib.request.urlopen", side_effect=_fake_open):
        sink.write("literal {brace} value")

    assert payloads[0]["@m"] == "literal {brace} value"
    assert "MessageTemplate" not in payloads[0]

    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
        sink.write("fail")
    assert "SeqSink" in capsys.readouterr().err


def test_http_get_omits_body_and_redacts_error_url(
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen_data: list[bytes | None] = []

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def read(self) -> bytes:
            return b"ok"

    def _fake_open(req: urllib.request.Request, timeout: float = 5.0) -> _Resp:
        seen_data.append(req.data)  # type: ignore[arg-type]
        return _Resp()

    handler = HttpHandler(
        "https://example.invalid/logs?token=SUPER_SECRET",
        method="GET",
    )
    with patch("urllib.request.urlopen", side_effect=_fake_open):
        handler.write("ping")
    assert seen_data == [None]

    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError("failed https://example.invalid/logs?token=SUPER_SECRET"),
    ):
        handler.write("fail")
    err = capsys.readouterr().err
    assert "HttpHandler" in err
    assert "SUPER_SECRET" not in err


def test_datadog_validates_site_and_reports_error_without_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(ValueError, match="site"):
        DatadogSink(api_key="DD_SECRET_KEY", site="https://evil.invalid/path")

    sink = DatadogSink(api_key="DD_SECRET_KEY")
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("DD_SECRET_KEY boom")):
        sink.write("hello")
    err = capsys.readouterr().err
    assert "DatadogSink" in err
    assert "DD_SECRET_KEY" not in err


def test_loki_uses_time_ns_and_does_not_crash_logger_on_error(
    capfd: pytest.CaptureFixture[str],
) -> None:
    from logly import Logger

    payloads: list[dict[str, Any]] = []

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def read(self) -> bytes:
            return b""

    def _fake_open(req: urllib.request.Request, timeout: float = 5.0) -> _Resp:
        assert isinstance(req.data, bytes)
        payloads.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    sink = LokiSink("http://127.0.0.1:3100/loki/api/v1/push?api_key=LOKI_SECRET")
    with (
        patch("time.time_ns", return_value=1700000000123456789),
        patch("urllib.request.urlopen", side_effect=_fake_open),
    ):
        sink.write("loki msg")
    assert payloads[0]["streams"][0]["values"][0][0] == "1700000000123456789"

    lg = Logger()
    sid = lg.add(sink, format="{message}")
    try:
        with patch("urllib.request.urlopen", side_effect=OSError("connection refused")):
            lg.info("down")
    finally:
        lg.remove(sid)
    assert "connection refused" in capfd.readouterr().err


def test_discord_truncates_2000_chars_and_reports_error_redacted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    payloads: list[dict[str, Any]] = []

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def read(self) -> bytes:
            return b""

    def _fake_open(req: urllib.request.Request, timeout: float = 10.0) -> _Resp:
        assert isinstance(req.data, bytes)
        payloads.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    handler = DiscordHandler("https://discord.invalid/api/webhooks/1/SECRET_TOKEN")
    with patch("urllib.request.urlopen", side_effect=_fake_open):
        handler.write("x" * 2500)
    assert len(payloads[0]["content"]) == 2000

    with patch("urllib.request.urlopen", side_effect=OSError("network down SECRET_TOKEN")):
        handler.write("fail")
    err = capsys.readouterr().err
    assert "DiscordHandler" in err
    assert "SECRET_TOKEN" not in err


def test_slack_reports_error_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    handler = SlackHandler("https://hooks.slack.invalid/services/T/B/SLACK_SECRET")
    with patch("urllib.request.urlopen", side_effect=OSError("network down SLACK_SECRET")):
        handler.write("fail")
    err = capsys.readouterr().err
    assert "SlackHandler" in err
    assert "SLACK_SECRET" not in err


def test_email_sanitizes_subject_prefix_and_reports_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent_msgs: list[str] = []

    class _FakeSMTP:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def starttls(self) -> None:
            pass

        def login(self, *args: Any) -> None:
            pass

        def sendmail(self, _from: str, _to: list[str], raw: str) -> None:
            sent_msgs.append(raw)

        def quit(self) -> None:
            pass

    handler = EmailHandler(
        from_addr="from@example.com",
        to_addrs=["to@example.com"],
        subject_prefix="[Logly]\r\nBcc: evil@example.com",
    )
    with patch("smtplib.SMTP", _FakeSMTP):
        handler.write("hello")

    subject_lines = [line for line in sent_msgs[0].splitlines() if line.startswith("Subject:")]
    assert subject_lines and "Bcc:" in subject_lines[0]
    assert re.search(r"^Bcc:", sent_msgs[0], re.MULTILINE) is None

    with patch("smtplib.SMTP", side_effect=OSError("smtp down")):
        handler.write("fail")
    assert "EmailHandler" in capsys.readouterr().err
