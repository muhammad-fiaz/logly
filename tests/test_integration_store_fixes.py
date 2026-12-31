"""Regression tests for data-store and message-broker integration fixes."""

from __future__ import annotations

import datetime
import sys
import types
import urllib.request
from typing import Any, Literal
from unittest.mock import MagicMock, patch

import pytest


def test_elasticsearch_passes_timeout_and_sanitizes_http_url() -> None:
    captured_kwargs: list[dict[str, Any]] = []

    class _FakeES:
        def __init__(self, **kw: Any) -> None:
            captured_kwargs.append(kw)

        def index(self, **_kw: Any) -> None:
            pass

        def close(self) -> None:
            pass

    with patch.dict(sys.modules, {"elasticsearch": types.SimpleNamespace(Elasticsearch=_FakeES)}):
        from logly.integrations.elasticsearch import ElasticsearchSink

        ElasticsearchSink("https://es.invalid:9200/", index="logs-{time:YYYY.MM.DD}", timeout=7.5)
    assert captured_kwargs[0]["request_timeout"] == 7.5

    seen_urls: list[str] = []

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> Literal[False]:
            return False

        def read(self) -> bytes:
            return b"{}"

    def _fake_open(req: urllib.request.Request, timeout: float = 5.0) -> _Resp:
        seen_urls.append(req.full_url)
        return _Resp()

    fixed = datetime.datetime(2027, 1, 2, 0, 0, 0, tzinfo=datetime.timezone.utc)
    with patch.dict(sys.modules, {"elasticsearch": None}):  # type: ignore[dict-item]
        from logly.integrations.elasticsearch import ElasticsearchSink

        sink = ElasticsearchSink("http://127.0.0.1:9200/", index="logs-{time:YYYY.MM.DD}")
        with (
            patch("logly.integrations.elasticsearch.datetime") as fake_dt,
            patch("urllib.request.urlopen", side_effect=_fake_open),
        ):
            fake_dt.datetime.now.return_value = fixed
            fake_dt.timezone = datetime.timezone
            sink.write("hello")

    assert seen_urls == ["http://127.0.0.1:9200/logs-2027.01.02/_doc"]


def test_kafka_uses_configured_timeout_and_delivery_callback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    producers: list[Any] = []

    class _Producer:
        def __init__(self, _conf: dict[str, Any]) -> None:
            self.last_flush: float | None = None
            self.callback: Any = None
            producers.append(self)

        def produce(self, _topic: str, value: bytes, on_delivery: Any = None) -> None:
            self.callback = on_delivery

        def poll(self, _t: float) -> None:
            pass

        def flush(self, timeout: float = 5.0) -> None:
            self.last_flush = timeout

    fake_ck = types.SimpleNamespace(Producer=_Producer)
    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.dict(sys.modules, {"confluent_kafka": fake_ck}),
    ):
        from logly.integrations.kafka import KafkaHandler

        handler = KafkaHandler("127.0.0.1:9092", timeout=2.5)
        handler.write("hi")
        assert callable(producers[0].callback)
        producers[0].callback(RuntimeError("broker down"), None)
        handler.flush()
    assert producers[0].last_flush == 2.5
    assert "KafkaHandler" in capsys.readouterr().err


def test_mongodb_sets_timeouts_and_reports_redacted_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen_kwargs: list[dict[str, Any]] = []

    class _Collection:
        def insert_one(self, _doc: dict[str, Any]) -> None:
            raise RuntimeError("auth failed MONGO_SECRET")

    class _RealClient:
        def __init__(self, _uri: str, **kw: Any) -> None:
            seen_kwargs.append(kw)

        def __getitem__(self, _name: str) -> Any:
            return {"logs": _Collection()}

        def close(self) -> None:
            pass

    fake_pm = types.SimpleNamespace(MongoClient=_RealClient)
    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.dict(sys.modules, {"pymongo": fake_pm}),
    ):
        from logly.integrations.mongodb import MongoHandler

        handler = MongoHandler("mongodb://admin:MONGO_SECRET@127.0.0.1:27017", timeout=3.0)
        handler.write("boom")

    assert seen_kwargs[0]["connectTimeoutMS"] == 3000
    assert seen_kwargs[0]["socketTimeoutMS"] == 3000
    err = capsys.readouterr().err
    assert "MongoHandler" in err
    assert "MONGO_SECRET" not in err


def test_postgresql_identifier_length_and_rollback_on_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    connect_calls: list[dict[str, Any]] = []
    fake_conn = MagicMock()
    fake_cursor = MagicMock()
    fake_cursor.__enter__.return_value = fake_cursor
    fake_cursor.__exit__.return_value = False
    fake_conn.cursor.return_value = fake_cursor

    def _connect(_dsn: str, **kw: Any) -> MagicMock:
        connect_calls.append(kw)
        return fake_conn

    fake_pg = types.SimpleNamespace(connect=_connect)
    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.dict(sys.modules, {"psycopg2": fake_pg}),
    ):
        from logly.integrations.postgresql import PostgresHandler

        with pytest.raises(ValueError, match="table name"):
            PostgresHandler("postgresql://u:PG_SECRET@127.0.0.1/db", table="a" * 64)

        handler = PostgresHandler(
            "postgresql://u:PG_SECRET@127.0.0.1/db",
            table="app_logs",
            create_table=False,
        )
        fake_cursor.execute.side_effect = RuntimeError("insert failed PG_SECRET")
        handler.write("boom")

    assert connect_calls[0]["connect_timeout"] == 5
    fake_conn.rollback.assert_called_once()
    err = capsys.readouterr().err
    assert "PostgresHandler" in err
    assert "PG_SECRET" not in err


def test_rabbitmq_closes_connection_on_publish_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_chan = MagicMock()
    fake_chan.is_open = True
    fake_chan.basic_publish.side_effect = RuntimeError("publish failed RMQ_SECRET")
    fake_conn = MagicMock()
    fake_conn.is_open = True
    fake_pika = types.SimpleNamespace(BasicProperties=MagicMock())

    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.dict(sys.modules, {"pika": fake_pika}),
    ):
        from logly.integrations.rabbitmq import RabbitMQHandler

        handler = RabbitMQHandler("amqp://u:RMQ_SECRET@127.0.0.1:5672/")
        handler._connection = fake_conn
        handler._channel = fake_chan
        handler.write("boom")

    fake_chan.close.assert_called_once()
    fake_conn.close.assert_called_once()
    err = capsys.readouterr().err
    assert "RabbitMQHandler" in err
    assert "RMQ_SECRET" not in err


def test_redis_validates_max_stream_len_and_pipelines_list(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_pipe = MagicMock()
    fake_client = MagicMock()
    fake_client.pipeline.return_value = fake_pipe
    fake_redis_mod = types.SimpleNamespace(
        Redis=types.SimpleNamespace(from_url=lambda _url, **_kw: fake_client)
    )
    with (
        patch("importlib.util.find_spec", return_value=object()),
        patch.dict(sys.modules, {"redis": fake_redis_mod}),
    ):
        from logly.integrations.redis import RedisHandler

        with pytest.raises(ValueError, match="max_stream_len"):
            RedisHandler("redis://:REDIS_SECRET@127.0.0.1:6379/0", max_stream_len=0)

        handler = RedisHandler("redis://:REDIS_SECRET@127.0.0.1:6379/0", mode="list")
        handler.write("hello")
        fake_client.pipeline.assert_called_once_with(transaction=True)
        fake_pipe.lpush.assert_called_once()
        fake_pipe.ltrim.assert_called_once()
        fake_pipe.execute.assert_called_once()

        fake_pipe.execute.side_effect = RuntimeError("redis down REDIS_SECRET")
        handler.write("fail")

    err = capsys.readouterr().err
    assert "RedisHandler" in err
    assert "REDIS_SECRET" not in err
