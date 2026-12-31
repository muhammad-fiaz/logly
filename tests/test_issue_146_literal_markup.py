"""Regression tests for issue #146: literal markup handling across sinks.

Angle-bracket text, HTML entities, backslash paths, and style-like brackets
in messages, format arguments, extra/context values, exception text,
tracebacks, and InterceptHandler records must remain literal by default.
Format template markup continues to be applied (or stripped when
colorize=False), and message markup is interpreted only when explicitly
enabled via ``opt(colors=True)`` with unknown tags left literal.
"""

from __future__ import annotations

import io
import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from logly import Logger
from logly.integrations.stdlib import InterceptHandler

_PAYLOADS: list[tuple[str, str]] = [
    ("repr", repr(object())),
    ("module", "<module>"),
    ("generic", "List<int>"),
    ("compare", "a < b > c"),
    ("html", "<div><b>hi</b></div>"),
    ("entity", "&lt;tag&gt; &amp;"),
    ("backslash", r"C:\Users\name\file.txt"),
    ("bracket", "[red]Error[/red]"),
]


def _run_sink(
    tmp_path: Path,
    sink_kind: str,
    colorize: bool,
    payloads: list[str],
    *,
    fmt: str = "{message}",
    serialize: bool = False,
    opt_colors: bool = False,
    via_args: bool = False,
) -> list[str]:
    if sink_kind == "console":
        code = (
            "import json, sys\n"
            "from logly import Logger\n"
            "lg = Logger()\n"
            f"lg.add('stdout', level='DEBUG', format={fmt!r}, "
            f"colorize={colorize!r}, serialize={serialize!r})\n"
            f"for p in {payloads!r}:\n"
            f"    view = lg.opt(colors={opt_colors!r})\n"
            + ("    view.info('{}', p)\n" if via_args else "    view.info(p)\n")
            + "lg.complete()\n"
            "lg.remove()\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.splitlines()

    lg = Logger()
    captured: list[str] = []
    target: Any
    log_file: Path | None = None
    stream_buf: io.StringIO | None = None
    enqueue = sink_kind == "enqueue"

    if sink_kind == "file":
        log_file = tmp_path / f"out_{colorize}_{serialize}_{opt_colors}_{via_args}.log"
        target = str(log_file)
    elif sink_kind == "callable":
        target = captured.append
    elif sink_kind == "stream":
        stream_buf = io.StringIO()
        target = stream_buf
    elif sink_kind == "async":

        async def _sink(msg: str) -> None:
            captured.append(msg)

        target = _sink
    elif sink_kind == "enqueue":
        target = captured.append
    else:
        raise ValueError(sink_kind)

    sink_id = lg.add(
        target,
        level="DEBUG",
        format=fmt,
        colorize=colorize,
        serialize=serialize,
        enqueue=enqueue,
    )
    try:
        view = lg.opt(colors=opt_colors)
        for p in payloads:
            if via_args:
                view.info("{}", p)
            else:
                view.info(p)
        lg.complete()
    finally:
        lg.remove(sink_id)

    if log_file is not None:
        return log_file.read_text(encoding="utf-8").splitlines()
    if stream_buf is not None:
        return stream_buf.getvalue().splitlines()
    return [line.rstrip("\n") for line in captured]


@pytest.mark.parametrize(
    "sink_kind",
    ["console", "file", "callable", "stream", "async", "enqueue"],
)
@pytest.mark.parametrize("colorize", [False, True])
def test_default_messages_are_literal_across_sinks(
    tmp_path: Path,
    sink_kind: str,
    colorize: bool,
) -> None:
    payloads = [v for _, v in _PAYLOADS]
    lines = _run_sink(
        tmp_path, sink_kind, colorize, payloads, fmt="<green>{level}</green> | {message}"
    )
    assert len(lines) == len(payloads)
    for line, (label, expected) in zip(lines, _PAYLOADS, strict=True):
        if colorize and sink_kind != "file":
            assert "\x1b[32mINFO\x1b[0m | " in line, (sink_kind, label, line)
            body = line.split("\x1b[32mINFO\x1b[0m | ", 1)[1]
        else:
            assert line.startswith("INFO | "), (sink_kind, label, line)
            body = line[len("INFO | ") :]
        assert body == expected, (sink_kind, colorize, label, body, expected)


@pytest.mark.parametrize(
    "sink_kind",
    ["console", "file", "callable", "stream", "async", "enqueue"],
)
@pytest.mark.parametrize("colorize", [False, True])
def test_format_args_are_literal_across_sinks(
    tmp_path: Path,
    sink_kind: str,
    colorize: bool,
) -> None:
    payloads = [v for _, v in _PAYLOADS]
    lines = _run_sink(
        tmp_path,
        sink_kind,
        colorize,
        payloads,
        fmt="<level>{level}</level> | {message}",
        via_args=True,
    )
    assert len(lines) == len(payloads)
    for line, (label, expected) in zip(lines, _PAYLOADS, strict=True):
        if colorize and sink_kind != "file":
            assert "\x1b[" in line, (sink_kind, label, line)
            assert line.endswith(f" | {expected}"), (sink_kind, label, line, expected)
        else:
            assert line == f"INFO | {expected}", (sink_kind, label, line, expected)


@pytest.mark.parametrize(
    "sink_kind",
    ["console", "file", "callable", "stream", "async", "enqueue"],
)
@pytest.mark.parametrize("colorize", [False, True])
def test_serialized_sink_preserves_literal_payloads(
    tmp_path: Path,
    sink_kind: str,
    colorize: bool,
) -> None:
    payloads = [v for _, v in _PAYLOADS]
    lines = _run_sink(
        tmp_path,
        sink_kind,
        colorize,
        payloads,
        serialize=True,
    )
    assert len(lines) == len(payloads)
    for line, (label, expected) in zip(lines, _PAYLOADS, strict=True):
        data = json.loads(line)
        assert data["message"] == expected, (sink_kind, colorize, label, data)


@pytest.mark.parametrize("colorize", [False, True])
def test_extra_and_context_values_are_literal(tmp_path: Path, colorize: bool) -> None:
    for label, payload in _PAYLOADS:
        lg = Logger()
        msgs: list[str] = []
        fp = tmp_path / f"extra_{colorize}_{label}.log"
        lg.add(
            msgs.append,
            level="DEBUG",
            format="<cyan>{extra[k]}</cyan> | {message}",
            colorize=colorize,
        )
        lg.add(str(fp), level="DEBUG", format="<cyan>{extra[k]}</cyan> | {message}", colorize=False)
        with lg.contextualize(k=payload):
            lg.info("ctx")
        lg.bind(k=payload).info("bind")
        lg.complete()
        lg.remove()

        file_lines = fp.read_text(encoding="utf-8").splitlines()
        assert file_lines == [f"{payload} | ctx", f"{payload} | bind"], label
        if colorize:
            assert msgs == [
                f"\x1b[36m{payload}\x1b[0m | ctx\n",
                f"\x1b[36m{payload}\x1b[0m | bind\n",
            ], label
        else:
            assert msgs == [f"{payload} | ctx\n", f"{payload} | bind\n"], label


@pytest.mark.parametrize("colorize", [False, True])
def test_exception_text_and_traceback_are_literal(tmp_path: Path, colorize: bool) -> None:
    lg = Logger()
    msgs: list[str] = []
    fp = tmp_path / f"exc_{colorize}.log"
    lg.add(msgs.append, level="DEBUG", format="<red>{level}</red> | {message}", colorize=colorize)
    lg.add(str(fp), level="DEBUG", format="<red>{level}</red> | {message}", colorize=False)
    try:
        raise ValueError("bad <module> List<int> a < b > c [red]x[/red] &lt;y&gt;")
    except ValueError as exc:
        lg.opt(exception=exc).error("failed <tag>")
    lg.complete()
    lg.remove()

    expected_frag = "bad <module> List<int> a < b > c [red]x[/red] &lt;y&gt;"
    assert "failed <tag>" in msgs[0]
    assert expected_frag in msgs[0]
    assert "<module>" in msgs[0]  # traceback/exception text preserved literally
    file_text = fp.read_text(encoding="utf-8")
    assert "failed <tag>" in file_text
    assert expected_frag in file_text


@pytest.mark.parametrize("colorize", [False, True])
def test_intercept_handler_preserves_literal_text(tmp_path: Path, colorize: bool) -> None:
    from logly import logger as global_logger

    captured: list[str] = []
    fp = tmp_path / f"intercept_{colorize}.log"
    sid1 = global_logger.add(
        captured.append,
        level="DEBUG",
        format="<green>{level}</green> | {message}",
        colorize=colorize,
    )
    sid2 = global_logger.add(
        str(fp), level="DEBUG", format="<green>{level}</green> | {message}", colorize=False
    )
    stdlib_logger = logging.getLogger(f"test_146_{colorize}")
    stdlib_logger.handlers = [InterceptHandler()]
    stdlib_logger.setLevel(logging.INFO)
    stdlib_logger.propagate = False
    try:
        for _, payload in _PAYLOADS:
            stdlib_logger.info(payload)
        global_logger.complete()
    finally:
        stdlib_logger.handlers.clear()
        global_logger.remove(sid1)
        global_logger.remove(sid2)

    file_lines = fp.read_text(encoding="utf-8").splitlines()
    for line, (label, expected) in zip(file_lines, _PAYLOADS, strict=True):
        assert line == f"INFO | {expected}", label
    for line, (label, expected) in zip(captured, _PAYLOADS, strict=True):
        if colorize:
            assert line == f"\x1b[32mINFO\x1b[0m | {expected}\n", label
        else:
            assert line == f"INFO | {expected}\n", label


def test_opt_colors_interprets_known_and_preserves_unknown(tmp_path: Path) -> None:
    lg = Logger()
    color_msgs: list[str] = []
    plain_msgs: list[str] = []
    json_msgs: list[str] = []
    fp = tmp_path / "opt_colors.log"
    lg.add(
        color_msgs.append, level="DEBUG", format="<green>{level}</green> | {message}", colorize=True
    )
    lg.add(
        plain_msgs.append,
        level="DEBUG",
        format="<green>{level}</green> | {message}",
        colorize=False,
    )
    lg.add(str(fp), level="DEBUG", format="<green>{level}</green> | {message}", colorize=False)
    lg.add(json_msgs.append, level="DEBUG", serialize=True)

    obj_repr = repr(object())
    lg.opt(colors=True).info(
        f"<red>hi</red> [bold]yo[/bold] <module> List<int> a < b > c {obj_repr} <div>x</div>"
    )
    lg.complete()
    lg.remove()

    assert (
        color_msgs[0]
        == f"\x1b[32mINFO\x1b[0m | \x1b[31mhi\x1b[0m \x1b[1myo\x1b[0m <module> List<int> a < b > c {obj_repr} <div>x</div>\n"
    )
    expected_plain = f"INFO | hi yo <module> List<int> a < b > c {obj_repr} <div>x</div>\n"
    assert plain_msgs[0] == expected_plain
    assert fp.read_text(encoding="utf-8") == expected_plain
    # Serialized JSON must not contain raw ANSI escape sequences.
    data = json.loads(json_msgs[0])
    assert "\x1b[" not in data["message"]
    assert "<module>" in data["message"]


def test_plain_template_still_colorizes_level_with_angle_in_message() -> None:
    lg = Logger()
    msgs: list[str] = []
    lg.level("ORANGE_146", no=33, color="rgb(255, 128, 0)")
    lg.add(msgs.append, level="TRACE", format="{level}: {message}", colorize=True)
    lg.log("ORANGE_146", "List<int> <module>")
    lg.remove()
    assert msgs == ["\x1b[38;2;255;128;0mORANGE_146: List<int> <module>\x1b[0m\n"]
