"""Tests for custom rotated-file naming (issue #140).

A namer callable customizes the destination path used when a file sink
rotates. It receives the default rotated path and must return the actual
destination path (a string or a path-like object). Invalid or
already-existing results fall back to the default naming.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from logly import logger


def test_namer_receives_default_path_and_returns_custom_name(
    tmp_path: Path,
) -> None:
    """The namer is called with the default rotated path."""
    log_file = tmp_path / "app.log"
    calls: list[str] = []

    def namer(default_path: str) -> str:
        calls.append(default_path)
        return f"{default_path}.custom"

    sink_id = logger.add(str(log_file), rotation="10 B", namer=namer, level="DEBUG")
    for i in range(5):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    assert len(calls) >= 1
    for call in calls:
        assert ".log" in call
    # Rotated files use the custom suffix.
    rotated = list(tmp_path.glob("app.log.*.custom"))
    assert len(rotated) >= 1
    # The active log file still exists.
    assert log_file.exists()


def test_namer_can_return_path_object(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"

    def namer(default_path: str) -> Path:
        return Path(f"{default_path}.custom")

    sink_id = logger.add(str(log_file), rotation="10 B", namer=namer, level="DEBUG")
    for i in range(5):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    assert list(tmp_path.glob("app.log.*.custom"))


def test_namer_invalid_result_falls_back_to_default(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"

    def namer(default_path: str) -> object:
        return 123

    sink_id = logger.add(
        str(log_file),
        rotation="10 B",
        namer=namer,  # type: ignore[arg-type]
        level="DEBUG",
    )
    for i in range(5):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    # No custom-suffixed rotated files: the default naming was used.
    assert list(tmp_path.glob("*.custom")) == []
    rotated = list(tmp_path.glob("app.log.*"))
    assert len(rotated) >= 1


def test_namer_raising_exception_falls_back_to_default(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"

    def namer(default_path: str) -> str:
        raise RuntimeError("namer failure")

    sink_id = logger.add(str(log_file), rotation="10 B", namer=namer, level="DEBUG")
    for i in range(5):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    assert list(tmp_path.glob("*.custom")) == []
    assert list(tmp_path.glob("app.log.*"))


def test_namer_returning_existing_path_falls_back(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"

    def namer(default_path: str) -> str:
        return str(log_file)

    sink_id = logger.add(str(log_file), rotation="10 B", namer=namer, level="DEBUG")
    for i in range(5):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    # The namer result collided with the live log file, so the default
    # naming was used instead.
    assert list(tmp_path.glob("*.custom")) == []
    assert list(tmp_path.glob("app.log.*"))


def test_namer_with_retention_and_compression(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"

    def namer(default_path: str) -> str:
        return f"{default_path}.custom"

    sink_id = logger.add(
        str(log_file),
        rotation="10 B",
        retention=1,
        compression="gzip",
        namer=namer,
        level="DEBUG",
    )
    for i in range(8):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    # With compression the rotated file is archived as `<rotated>.gz`,
    # so the custom namer result appears in the archive name.
    rotated = list(tmp_path.glob("app.log.*.custom.gz"))
    assert len(rotated) >= 1
    for path in rotated:
        with gzip.open(path, "rt") as handle:
            content = handle.read()
        assert "message" in content


def test_namer_with_retention_without_compression(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"

    def namer(default_path: str) -> str:
        return f"{default_path}.custom"

    sink_id = logger.add(
        str(log_file),
        rotation="10 B",
        retention=2,
        namer=namer,
        level="DEBUG",
    )
    for i in range(12):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    # Retention prunes the custom-named rotated files too, even though
    # their names do not follow the default rotation pattern.
    rotated = list(tmp_path.glob("app.log.*.custom"))
    assert 0 < len(rotated) <= 2


def test_namer_with_callable_rotation_condition(tmp_path: Path) -> None:
    """Rotation condition and namer are separate callbacks that compose."""
    log_file = tmp_path / "app.log"
    conditions: list[int] = []
    named: list[str] = []

    def condition(path: str, size: int) -> bool:
        conditions.append(size)
        return size >= 20

    def namer(default_path: str) -> str:
        named.append(default_path)
        return f"{default_path}.custom"

    sink_id = logger.add(
        str(log_file),
        rotation=condition,
        namer=namer,
        level="DEBUG",
    )
    for i in range(5):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    assert conditions
    assert named
    assert list(tmp_path.glob("app.log.*.custom"))


def test_namer_requires_file_path_sink() -> None:
    def namer(default_path: str) -> str:
        return default_path

    with pytest.raises(ValueError):
        logger.add("stderr", rotation="10 B", namer=namer)


def test_namer_must_be_callable() -> None:
    with pytest.raises(TypeError):
        logger.add("app.log", rotation="10 B", namer="not-callable")  # type: ignore[arg-type]


def test_namer_extensionless_with_compression_avoids_double_dot(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"

    def namer(default_path: str) -> str:
        return str(tmp_path / f"archive_{Path(default_path).name.replace('.', '_')}")

    sink_id = logger.add(
        str(log_file),
        rotation="10 B",
        compression="gzip",
        namer=namer,
        level="DEBUG",
    )
    for i in range(4):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    double_dot = list(tmp_path.glob("*..gz"))
    assert double_dot == []
    archives = list(tmp_path.glob("archive_*.gz"))
    assert len(archives) >= 1


def test_namer_creates_parent_directory(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"
    archive_dir = tmp_path / "nested" / "archives"

    def namer(default_path: str) -> str:
        return str(archive_dir / Path(default_path).name)

    sink_id = logger.add(str(log_file), rotation="10 B", namer=namer, level="DEBUG")
    for i in range(4):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    assert archive_dir.is_dir()
    assert len(list(archive_dir.glob("app.log.*"))) >= 1


def test_namer_whitespace_falls_back_to_default(tmp_path: Path) -> None:
    log_file = tmp_path / "app.log"
    sink_id = logger.add(
        str(log_file),
        rotation="10 B",
        namer=lambda _p: "   ",
        level="DEBUG",
    )
    for i in range(4):
        logger.info(f"message {i} padding padding padding")
    logger.remove(sink_id)

    assert len(list(tmp_path.glob("app.log.*"))) >= 1


def test_namer_concurrent_rotation_with_compression(tmp_path: Path) -> None:
    import concurrent.futures

    log_file = tmp_path / "app.log"

    def namer(default_path: str) -> str:
        return f"{default_path}.custom"

    sink_id = logger.add(
        str(log_file),
        rotation="20 B",
        compression="gzip",
        namer=namer,
        level="DEBUG",
    )

    def worker(tid: int) -> None:
        for i in range(5):
            logger.info(f"thread {tid} msg {i} padding")

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(worker, range(4)))
    logger.remove(sink_id)

    archives = list(tmp_path.glob("app.log.*.custom.gz"))
    assert len(archives) >= 1


def test_bare_catch_decorator_and_class_rejection() -> None:
    from logly import Logger

    log = Logger()
    messages: list[str] = []
    log.add(lambda m: messages.append(m), level="ERROR", format="{level}:{message}")

    @log.catch
    def boom() -> str:
        raise ValueError("bare catch")

    assert boom() is None
    assert any("An error has been caught" in m for m in messages)

    with pytest.raises(TypeError):

        @log.catch
        class NotAFunction:
            pass


def test_configure_returns_handler_ids() -> None:
    from logly import Logger

    log = Logger()
    ids = log.configure(handlers=[{"sink": lambda _m: None, "level": "INFO"}])
    assert isinstance(ids, list)
    assert len(ids) == 1
    log.remove()
