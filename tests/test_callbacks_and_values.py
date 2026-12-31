"""Regression tests for callback behavior and surrogate string handling."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from logly import Logger


def test_sink_patch_coerces_non_str_extra_and_message() -> None:
    lg = Logger()
    messages: list[str] = []

    def patcher(record: dict[str, Any]) -> None:
        record["extra"]["count"] = 42
        record["extra"]["flag"] = True
        record["message"] = 999

    lg.add(
        messages.append,
        level="DEBUG",
        format="{extra[count]}:{extra[flag]}:{message}",
        patch=patcher,
    )
    lg.info("hi")
    lg.remove()
    assert messages == ["42:True:999\n"]


def test_python_patcher_exception_reported_to_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    lg = Logger()
    messages: list[str] = []

    def bad_patcher(record: dict[str, Any]) -> None:
        raise RuntimeError("patch boom")

    patched = lg.patch(bad_patcher)
    patched.add(messages.append, level="DEBUG", format="{message}")
    patched.info("still logged")
    patched.remove()
    assert messages == ["still logged\n"]
    assert "patch boom" in capsys.readouterr().err


def test_namer_exception_reported_to_stderr(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    lg = Logger()
    log_file = tmp_path / "namer.log"

    def bad_namer(default_path: str) -> str:
        raise RuntimeError("namer boom")

    lg.add(str(log_file), rotation="10 B", namer=bad_namer, level="DEBUG")
    for i in range(5):
        lg.info("message {} padding padding padding", i)
    lg.remove()
    assert "namer boom" in capfd.readouterr().err


def test_surrogate_strings_do_not_raise() -> None:
    lg = Logger()
    messages: list[str] = []
    lg.add(messages.append, level="DEBUG", format="{extra[k]}|{message}")
    lg.bind(k="ex\ud800tra").info("hi\ud800there {}", "ar\ud800g")
    lg.remove()
    assert messages == ["ex?tra|hi?there ar?g\n"]
