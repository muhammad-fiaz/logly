from __future__ import annotations

import json
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from logly.integrations.redis import RedisHandler


class TestRedisHandlerInit:
    def test_init_import_guard(self) -> None:
        with patch("importlib.util.find_spec", return_value=None):
            with pytest.raises(ImportError, match="redis is required"):
                RedisHandler("redis://localhost:6379/0")

    def test_init_creates_client(self) -> None:
        mock_redis = MagicMock()
        mock_client = MagicMock()
        mock_redis.Redis.from_url.return_value = mock_client
        with patch("importlib.util.find_spec", return_value=MagicMock()):
            with patch.dict(sys.modules, {"redis": mock_redis}):
                handler = RedisHandler("redis://localhost:6379/0", key="test:logs")
                assert handler.key == "test:logs"
                assert handler.mode == "list"
                mock_redis.Redis.from_url.assert_called_once()

    def test_init_default_params(self) -> None:
        mock_redis = MagicMock()
        mock_client = MagicMock()
        mock_redis.Redis.from_url.return_value = mock_client
        with patch("importlib.util.find_spec", return_value=MagicMock()):
            with patch.dict(sys.modules, {"redis": mock_redis}):
                handler = RedisHandler()
                assert handler.key == "logly:logs"
                assert handler.mode == "list"
                assert handler.max_stream_len == 10000

    def test_init_stream_mode(self) -> None:
        mock_redis = MagicMock()
        mock_client = MagicMock()
        mock_redis.Redis.from_url.return_value = mock_client
        with patch("importlib.util.find_spec", return_value=MagicMock()):
            with patch.dict(sys.modules, {"redis": mock_redis}):
                handler = RedisHandler(mode="stream")
                assert handler.mode == "stream"


class TestRedisHandlerWrite:
    def _make_handler(self, mode: str = "list") -> RedisHandler:
        mock_redis = MagicMock()
        mock_client = MagicMock()
        mock_redis.Redis.from_url.return_value = mock_client
        with patch("importlib.util.find_spec", return_value=MagicMock()):
            with patch.dict(sys.modules, {"redis": mock_redis}):
                handler = RedisHandler(mode=mode)  # type: ignore[arg-type]
        return handler

    def test_write_list_mode(self) -> None:
        handler = self._make_handler(mode="list")
        handler.write("hello redis\n")
        pipe = handler._client.pipeline.return_value
        pipe.lpush.assert_called_once()
        pipe.ltrim.assert_called_once()
        pipe.execute.assert_called_once()

    def test_write_stream_mode(self) -> None:
        handler = self._make_handler(mode="stream")
        handler.write("hello redis\n")
        handler._client.xadd.assert_called_once()

    def test_write_strips_newline(self) -> None:
        handler = self._make_handler(mode="list")
        handler.write("msg\n")
        pipe = handler._client.pipeline.return_value
        call_args = pipe.lpush.call_args
        entry = json.loads(call_args[0][1])
        assert entry["message"] == "msg"

    def test_write_empty_message(self) -> None:
        handler = self._make_handler(mode="list")
        handler.write("\n")
        pipe = handler._client.pipeline.return_value
        pipe.lpush.assert_called_once()
        pipe.execute.assert_called_once()


class TestRedisHandlerFlush:
    def test_flush_noop(self) -> None:
        mock_redis = MagicMock()
        mock_client = MagicMock()
        mock_redis.Redis.from_url.return_value = mock_client
        with patch("importlib.util.find_spec", return_value=MagicMock()):
            with patch.dict(sys.modules, {"redis": mock_redis}):
                handler = RedisHandler()
                handler.flush()


class TestRedisHandlerClose:
    def test_close_calls_client_close(self) -> None:
        mock_redis = MagicMock()
        mock_client = MagicMock()
        mock_redis.Redis.from_url.return_value = mock_client
        with patch("importlib.util.find_spec", return_value=MagicMock()):
            with patch.dict(sys.modules, {"redis": mock_redis}):
                handler = RedisHandler()
                handler.close()
                mock_client.close.assert_called_once()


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
