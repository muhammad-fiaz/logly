# Changelog

All notable changes to Logly are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.7] - Unreleased

### Breaking / Behavior Changes

- **Literal message markup by default (#146):** Angle-bracket text (`<...>`) in
  messages, format arguments, extra/context values, exception text, tracebacks,
  and records routed through `InterceptHandler` is now preserved literally
  across console, file, callable, stream, serialized, and enqueued sinks.
  Markup is still applied in format templates. To interpret markup inside a
  message body, explicitly opt in with `logger.opt(colors=True)`; unknown tags
  remain literal.
- **Removed unused optional extras:** Removed the unused `discord` and `slack`
  optional dependency extras from `pyproject.toml`.

### Performance

- Replaced `Logger`'s hot-path dispatch for plain calls with cached sink flags
  (`_simple_sink_ref`, `_is_plain_opts`, `_bound_str`) and direct positional
  `log_plain` / `log_ctx` native calls, skipping `traceback.format_exception()`
  when `backtrace`, patchers, and `record=True` are all disabled.
- Added lock-free `AtomicBool`-guarded built-in level lookup in `levels`,
  pre-compiled `TemplateSegment` formatting with a plain-message fast path in
  `format`, and single-buffer `JsonFormatter::format_compact` with whole-second
  cached local timestamps.
- Switched `PyLogger.engine` to `std::sync::RwLock`, cached the bound `.write`
  method in a GC-tracked slot, added a sole-`PyObjectSink` direct dispatch path
  to avoid unnecessary `detach`/`attach` GIL round-trips, and added a
  zero-allocation thread-local buffer path for plain `{message}` Python sinks.
- Replaced `BackgroundWorker`'s `Mutex<usize>` pending counter with
  `AtomicUsize`, added `BackgroundWorker::new_batched()`, added
  `Sink::handle_batch()` and `Sink::is_nonblocking()`, and updated
  `EnqueueSink` + `PyObjectSink` to drain up to 64 records per
  `Python::attach()` while skipping GIL detach on non-blocking queue sends.
- Tracked open file byte sizes in `FileSink`, cached archive mtimes in
  `compress`, cached sink snapshots in `core`, cached filename-to-module
  lookups in `logger.py`, and removed dead `color::is_terminal`.
- Replaced `benchmarks/micro.py` with the cross-library `benchmarks/compare.py`
  suite enforcing field, sink, rollover, and zero-drop queue parity.

### Bug Fixes

- Implemented Python GC traversal (`__traverse__`) and clearing (`__clear__`)
  for `PyLogger` slots across sinks, formatters, filters, patchers, namers, and
  rotation predicates to break reference cycles cleanly.
- Fixed deadlocks in `enqueue` completion, worker teardown, and syslog, and
  stopped owned async loops on `remove()` while pruning completed futures.
- Prevented panics and stack overflows during markup parsing, handled invalid
  strftime specs, Unicode format specs, elapsed tokens, and escaped braces, and
  validated rotation/retention configuration against overflow.
- Coerced `extra` values safely, handled non-UTF-8 surrogates, avoided
  `record` keyword collisions, and reported callback errors instead of
  silently swallowing them.
- Passed the real record level through `write_record` to integrations instead
  of inferring severity from message text, guarded dotted `find_spec` calls,
  closed owned sinks on `remove()`, guarded recursion, and fixed framework,
  data-store, broker, cloud, observability, and network integrations.
- Fixed `configure(patcher=...)` and `configure(extra=...)` so cached fast
  dispatch flags stay synchronized.

### Packaging & CI

- Updated `Cargo.toml` to drop deprecated `pyo3/extension-module`, modernized
  `pyproject.toml` (`bindings = "pyo3"`, `license = "MIT"`, `license-files`,
  `maturin>=1.14.1,<2.0`), and added the `bench` dependency group.
- Expanded CI testing and release workflows for Linux (`manylinux` and
  `musllinux`), Windows (`x64`, `x86`, `arm64`), macOS (`arm64`, Intel),
  free-threaded `3.14t`/`3.15t`, `linux/386` container pytest, `sdist` twine
  validation, and experimental `3.16`/`3.16t`/`abi3t`/PyPy/GraalPy jobs, with
  `id-token: write` scoped strictly to the PyPI publish job.
