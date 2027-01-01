//! Python bindings for the Logly Rust engine.
//!
//! This is the **only** crate allowed to depend on `pyo3`. It composes the
//! workspace crates, registers Python-facing classes/functions, converts
//! between Python types and the crates' native types, releases the GIL
//! around blocking operations, and maps `LoglyError` variants to Python
//! exception types. Contains no logging business logic.

#![deny(missing_docs)]
#![forbid(unsafe_code)]
#![warn(clippy::all)]
#![warn(clippy::pedantic)]

use engine::LoggerEngine;
use error::LoglyError;
use filter::LevelFilter;
use format::{JsonFormatter, TemplateFormatter};
use levels::{level, levels, register_level_with_icon};
use pyo3::IntoPyObject;
use pyo3::PyTraverseError;
use pyo3::exceptions::{PyKeyError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::gc::PyVisit;
use pyo3::prelude::*;
use sink::{ConsoleSink, EnqueueSink, FileSink, Stream};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::{Arc, Mutex};

// Network sink imports
use network::{
    HttpJsonConfig, HttpMethod, SyslogConfig, SyslogFacility, SyslogFormat, SyslogTransport,
    TcpConfig, UdpConfig,
};

fn to_py_error(error: LoglyError) -> PyErr {
    match error {
        LoglyError::InvalidLevel(message) | LoglyError::Config(message) => {
            PyValueError::new_err(message)
        }
        LoglyError::Sink(message)
        | LoglyError::Formatter(message)
        | LoglyError::Filter(message)
        | LoglyError::Rotation(message)
        | LoglyError::Compression(message)
        | LoglyError::Concurrency(message)
        | LoglyError::Context(message)
        | LoglyError::Schedule(message) => PyRuntimeError::new_err(message),
        LoglyError::Io(error) => PyRuntimeError::new_err(error.to_string()),
    }
}

fn record_to_py_dict<'py>(
    py: Python<'py>,
    record: &record::LogRecord,
) -> Bound<'py, pyo3::types::PyDict> {
    use pyo3::types::PyDateTime;
    use pyo3::types::PyDelta;

    let record_dict = pyo3::types::PyDict::new(py);

    let duration = record
        .timestamp
        .duration_since(std::time::SystemTime::UNIX_EPOCH)
        .unwrap_or_default();
    #[expect(clippy::cast_precision_loss)]
    let secs = duration.as_secs() as f64 + f64::from(duration.subsec_nanos()) / 1e9;

    // Build datetime object from timestamp. Every step here is fallible
    // (interpreter state, out-of-range values), and this runs on the logging
    // hot path for formatter/filter/patch callbacks, so never panic: fall
    // back to the raw epoch float if datetime construction fails.
    if let Ok(dt) = PyDateTime::from_timestamp(py, secs, None) {
        let _ = record_dict.set_item("time", dt);
    } else if let Ok(datetime_mod) = py.import("datetime")
        && let Ok(dt_cls) = datetime_mod.getattr("datetime")
        && let Ok(utcfromtimestamp) = dt_cls.getattr("utcfromtimestamp")
        && let Ok(fallback) = utcfromtimestamp.call1((secs,))
        && let Ok(fallback_dt) = fallback.cast_into::<pyo3::types::PyDateTime>()
    {
        let _ = record_dict.set_item("time", fallback_dt);
    } else {
        let _ = record_dict.set_item("time", secs);
    }

    // Build timedelta for elapsed time since logger creation.
    #[allow(clippy::cast_possible_truncation)]
    if let Some(elapsed_secs) = record.elapsed_secs {
        let days = (elapsed_secs / 86400.0) as i32;
        let remaining = elapsed_secs - (f64::from(days) * 86400.0);
        let hours = (remaining / 3600.0) as i32;
        let remaining = remaining - (f64::from(hours) * 3600.0);
        let minutes = (remaining / 60.0) as i32;
        let remaining = remaining - (f64::from(minutes) * 60.0);
        let seconds = remaining as i32;
        let microseconds = ((remaining - f64::from(seconds)) * 1_000_000.0) as i32;
        match PyDelta::new(
            py,
            days,
            hours * 3600 + minutes * 60 + seconds,
            microseconds,
            true,
        ) {
            Ok(td) => {
                let _ = record_dict.set_item("elapsed", td);
            }
            Err(_) => {
                let _ = record_dict.set_item("elapsed", py.None());
            }
        }
    } else {
        let _ = record_dict.set_item("elapsed", py.None());
    }

    let extra = pyo3::types::PyDict::new(py);
    for (k, v) in &record.extra {
        let _ = extra.set_item(k, v);
    }

    let _ = record_dict.set_item("message", &record.message);
    let _ = record_dict.set_item("level", record.level.name());
    let _ = record_dict.set_item("priority", record.level.priority());
    let _ = record_dict.set_item("name", &record.name);

    // record["file"] as pathlib.PurePosixPath
    let file_str = record.file.as_deref().unwrap_or("");
    let pathlib_mod = py.import("pathlib");
    if let Ok(mod_obj) = pathlib_mod {
        if let Ok(pure_posix) = mod_obj.getattr("PurePosixPath") {
            if let Ok(path_obj) = pure_posix.call1((file_str,)) {
                let _ = record_dict.set_item("file", path_obj);
            } else {
                let _ = record_dict.set_item("file", file_str);
            }
        } else {
            let _ = record_dict.set_item("file", file_str);
        }
    } else {
        let _ = record_dict.set_item("file", file_str);
    }

    let _ = record_dict.set_item("line", record.line.unwrap_or(0));
    let _ = record_dict.set_item("function", record.function.as_deref().unwrap_or(""));
    let _ = record_dict.set_item("module", record.module.as_deref().unwrap_or(""));
    let _ = record_dict.set_item("thread", record.thread_name.as_deref().unwrap_or(""));
    let _ = record_dict.set_item("process", record.process_id);
    let _ = record_dict.set_item("extra", extra);

    // Exception is kept as formatted string from Rust side.
    // Python-side code reconstructs the full exception tuple when needed.
    if let Some(ref exc_str) = record.exception {
        let _ = record_dict.set_item("exception", exc_str);
    } else {
        let _ = record_dict.set_item("exception", py.None());
    }

    record_dict
}

fn update_record_from_py_dict(
    record: &mut record::LogRecord,
    record_dict: &Bound<'_, pyo3::types::PyDict>,
) -> PyResult<()> {
    if let Some(msg_val) = record_dict.get_item("message")? {
        record.message = msg_val
            .extract::<String>()
            .or_else(|_| msg_val.str().map(|s| s.to_string_lossy().into_owned()))?;
    }
    if let Some(level_val) = record_dict.get_item("level")?
        && let Ok(level_str) = level_val.extract::<String>()
        && let Ok(lvl) = levels::level(&level_str)
    {
        record.level = lvl;
    }
    if let Some(name_val) = record_dict.get_item("name")? {
        record.name = name_val.extract::<String>()?;
    }
    if let Some(file_val) = record_dict.get_item("file")?
        && let Ok(s) = file_val.extract::<String>()
    {
        record.file = Some(s);
    }
    if let Some(line_val) = record_dict.get_item("line")?
        && !line_val.is_none()
        && !line_val.is_instance_of::<pyo3::types::PyBool>()
    {
        record.line = Some(line_val.extract::<u32>()?);
    }
    if let Some(func_val) = record_dict.get_item("function")? {
        record.function = Some(func_val.extract::<String>()?);
    }
    if let Some(mod_val) = record_dict.get_item("module")? {
        record.module = Some(mod_val.extract::<String>()?);
    }
    if let Some(thread_val) = record_dict.get_item("thread")? {
        record.thread_name = Some(thread_val.extract::<String>()?);
    }
    if let Some(process_val) = record_dict.get_item("process")? {
        record.process_id = process_val.extract::<u32>()?;
    }
    if let Some(extra_val) = record_dict.get_item("extra")?
        && let Ok(extra_dict) = extra_val.cast::<pyo3::types::PyDict>()
    {
        let mut new_extra = std::collections::BTreeMap::new();
        for (k, v) in extra_dict.iter() {
            let k_str = k
                .extract::<String>()
                .or_else(|_| k.str().map(|s| s.to_string_lossy().into_owned()))?;
            let v_str = v
                .extract::<String>()
                .or_else(|_| v.str().map(|s| s.to_string_lossy().into_owned()))?;
            new_extra.insert(k_str, v_str);
        }
        record.extra = new_extra;
    }
    if let Some(exc_val) = record_dict.get_item("exception")? {
        if exc_val.is_none() {
            record.exception = None;
        } else if let Ok(s) = exc_val.extract::<String>() {
            record.exception = Some(s);
        }
    }
    Ok(())
}

/// Shared, GC-clearable slot for a Python object retained by a sink.
///
/// On `CPython`, `PyLogger::__traverse__` and `PyLogger::__clear__` discover and
/// break reference cycles across sinks, formatters, filters, patchers, namers,
/// and rotation predicates without leaking `pyo3` into the pure-Rust crates.
/// On `PyPy` and `GraalPy`, tracing GCs do not traverse C-API `tp_traverse`/
/// `tp_clear` hooks inside Rust allocations, so weak references are stored
/// whenever the target is weakrefable (while Python's `Logger._sink_configs`
/// holds the strong reference visible to the tracing GC).
enum SlotRef {
    Strong(Py<PyAny>),
    Weak(Py<PyAny>),
}

fn is_non_cpython(py: Python<'_>) -> bool {
    static NON_CPYTHON: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *NON_CPYTHON.get_or_init(|| {
        py.import("sys")
            .and_then(|s| s.getattr("implementation"))
            .and_then(|i| i.getattr("name"))
            .and_then(|n| n.extract::<String>())
            .is_ok_and(|name| name != "cpython")
    })
}

struct PySlot(Mutex<Option<SlotRef>>);

impl PySlot {
    fn new(obj: Py<PyAny>) -> Arc<Self> {
        let slot_ref = Python::attach(|py| {
            if !is_non_cpython(py) {
                return SlotRef::Strong(obj);
            }
            let weak = py
                .import("weakref")
                .ok()
                .and_then(|m| m.getattr("ref").ok())
                .and_then(|ref_fn| ref_fn.call1((obj.bind(py),)).ok())
                .map(pyo3::Bound::unbind);
            match weak {
                Some(w) => SlotRef::Weak(w),
                None => SlotRef::Strong(obj),
            }
        });
        Arc::new(Self(Mutex::new(Some(slot_ref))))
    }

    fn clone_ref(&self, py: Python<'_>) -> Option<Py<PyAny>> {
        self.0.lock().ok().and_then(|guard| match guard.as_ref()? {
            SlotRef::Strong(obj) => Some(obj.clone_ref(py)),
            SlotRef::Weak(wref) => wref
                .bind(py)
                .call0()
                .ok()
                .filter(|v| !v.is_none())
                .map(pyo3::Bound::unbind),
        })
    }

    fn visit(&self, visitor: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        if let Ok(guard) = self.0.try_lock()
            && let Some(ref slot_ref) = *guard
        {
            match slot_ref {
                SlotRef::Strong(obj) => visitor.call(obj)?,
                SlotRef::Weak(wref) => visitor.call(wref)?,
            }
        }
        Ok(())
    }

    fn take(&self) -> Option<Py<PyAny>> {
        self.0
            .lock()
            .ok()
            .and_then(|mut guard| guard.take())
            .map(|slot_ref| match slot_ref {
                SlotRef::Strong(obj) | SlotRef::Weak(obj) => obj,
            })
    }
}

struct PyObjectSink {
    sink: Arc<PySlot>,
    write_method: Option<Arc<PySlot>>,
    formatter: Box<dyn format::Formatter>,
    filter: Box<dyn filter::Filter>,
    colorize: bool,
    has_write_record: bool,
    is_callable: bool,
    plain_min_priority: Option<u16>,
}

impl PyObjectSink {
    fn try_handle_plain_with_py(
        &self,
        py: Python<'_>,
        priority: u16,
        message: &str,
    ) -> Option<Result<(), LoglyError>> {
        let min_prio = self.plain_min_priority?;
        if priority < min_prio {
            return Some(Ok(()));
        }
        thread_local! {
            static PLAIN_BUF: std::cell::RefCell<String> = const { std::cell::RefCell::new(String::new()) };
        }
        let py_line = if message.ends_with('\n') {
            pyo3::types::PyString::new(py, message)
        } else {
            PLAIN_BUF.with(|cell| {
                let mut buf = cell.borrow_mut();
                buf.clear();
                buf.reserve(message.len() + 1);
                buf.push_str(message);
                buf.push('\n');
                pyo3::types::PyString::new(py, buf.as_str())
            })
        };
        if self.is_callable {
            if let Some(py_sink_obj) = self.sink.clone_ref(py)
                && let Err(error) = py_sink_obj.bind(py).call1((py_line,))
            {
                eprintln!("logly: python sink raised {error}");
            }
        } else if let Some(ref write_slot) = self.write_method
            && let Some(write_obj) = write_slot.clone_ref(py)
            && let Err(error) = write_obj.bind(py).call1((py_line.clone(),))
        {
            eprintln!("logly: python sink raised {error}");
        } else if self.write_method.is_none()
            && let Some(py_sink_obj) = self.sink.clone_ref(py)
            && let Err(error) = py_sink_obj.bind(py).call_method1("write", (py_line,))
        {
            eprintln!("logly: python sink raised {error}");
        }
        Some(Ok(()))
    }

    fn handle_with_py(&self, py: Python<'_>, record: &record::LogRecord) -> Result<(), LoglyError> {
        if !self.filter.accept(record) {
            return Ok(());
        }
        let mut line = self.formatter.format_styled(record, self.colorize)?;
        if !line.ends_with('\n') {
            line.push('\n');
        }
        // Python sink failures are reported on stderr but never raised:
        // a logging call must not crash the application because one
        // custom sink misbehaved. The record is still considered
        // delivered so dispatch continues to the remaining sinks.
        if self.has_write_record {
            let Some(py_sink_obj) = self.sink.clone_ref(py) else {
                return Ok(());
            };
            let record_dict = record_to_py_dict(py, record);
            if let Err(error) = py_sink_obj
                .bind(py)
                .call_method1("write_record", (line, record_dict))
            {
                eprintln!("logly: python sink raised {error}");
            }
        } else if self.is_callable {
            let Some(py_sink_obj) = self.sink.clone_ref(py) else {
                return Ok(());
            };
            if let Err(error) = py_sink_obj.bind(py).call1((line,)) {
                eprintln!("logly: python sink raised {error}");
            }
        } else if let Some(ref write_slot) = self.write_method
            && let Some(write_obj) = write_slot.clone_ref(py)
            && let Err(error) = write_obj.bind(py).call1((line.as_str(),))
        {
            eprintln!("logly: python sink raised {error}");
        } else if self.write_method.is_none()
            && let Some(py_sink_obj) = self.sink.clone_ref(py)
            && let Err(error) = py_sink_obj.bind(py).call_method1("write", (line.as_str(),))
        {
            eprintln!("logly: python sink raised {error}");
        }
        Ok(())
    }
}

impl sink::Sink for PyObjectSink {
    fn handle(&self, record: &record::LogRecord) -> Result<(), LoglyError> {
        if !self.filter.accept(record) {
            return Ok(());
        }
        let mut line = self.formatter.format_styled(record, self.colorize)?;
        if !line.ends_with('\n') {
            line.push('\n');
        }
        Python::attach(|py| {
            if self.has_write_record {
                let Some(py_sink_obj) = self.sink.clone_ref(py) else {
                    return Ok(());
                };
                let record_dict = record_to_py_dict(py, record);
                if let Err(error) = py_sink_obj
                    .bind(py)
                    .call_method1("write_record", (line, record_dict))
                {
                    eprintln!("logly: python sink raised {error}");
                }
            } else if self.is_callable {
                let Some(py_sink_obj) = self.sink.clone_ref(py) else {
                    return Ok(());
                };
                if let Err(error) = py_sink_obj.bind(py).call1((line,)) {
                    eprintln!("logly: python sink raised {error}");
                }
            } else if let Some(ref write_slot) = self.write_method
                && let Some(write_obj) = write_slot.clone_ref(py)
                && let Err(error) = write_obj.bind(py).call1((line.as_str(),))
            {
                eprintln!("logly: python sink raised {error}");
            } else if self.write_method.is_none()
                && let Some(py_sink_obj) = self.sink.clone_ref(py)
                && let Err(error) = py_sink_obj.bind(py).call_method1("write", (line.as_str(),))
            {
                eprintln!("logly: python sink raised {error}");
            }
            Ok(())
        })
    }

    fn handle_batch(&self, records: &[record::LogRecord]) -> Result<(), LoglyError> {
        Python::attach(|py| {
            let write_obj = if !self.has_write_record && !self.is_callable {
                self.write_method
                    .as_ref()
                    .and_then(|slot| slot.clone_ref(py))
            } else {
                None
            };
            let sink_obj = if self.has_write_record || self.is_callable || write_obj.is_none() {
                self.sink.clone_ref(py)
            } else {
                None
            };
            for record in records {
                if !self.filter.accept(record) {
                    continue;
                }
                let mut line = self.formatter.format_styled(record, self.colorize)?;
                if !line.ends_with('\n') {
                    line.push('\n');
                }
                if self.has_write_record {
                    let Some(ref py_sink_obj) = sink_obj else {
                        return Ok(());
                    };
                    let record_dict = record_to_py_dict(py, record);
                    if let Err(error) = py_sink_obj
                        .bind(py)
                        .call_method1("write_record", (line, record_dict))
                    {
                        eprintln!("logly: python sink raised {error}");
                    }
                } else if self.is_callable {
                    let Some(ref py_sink_obj) = sink_obj else {
                        return Ok(());
                    };
                    if let Err(error) = py_sink_obj.bind(py).call1((line,)) {
                        eprintln!("logly: python sink raised {error}");
                    }
                } else if let Some(ref w) = write_obj
                    && let Err(error) = w.bind(py).call1((line.as_str(),))
                {
                    eprintln!("logly: python sink raised {error}");
                } else if write_obj.is_none()
                    && let Some(ref py_sink_obj) = sink_obj
                    && let Err(error) = py_sink_obj.bind(py).call_method1("write", (line.as_str(),))
                {
                    eprintln!("logly: python sink raised {error}");
                }
            }
            Ok(())
        })
    }

    fn flush(&self) -> Result<(), LoglyError> {
        Python::attach(|py| {
            let Some(py_sink_obj) = self.sink.clone_ref(py) else {
                return Ok(());
            };
            let py_sink = py_sink_obj.bind(py);
            if let Ok(flush_meth) = py_sink.getattr("flush")
                && let Err(error) = flush_meth.call0()
            {
                eprintln!("logly: python sink flush raised {error}");
            }
            Ok(())
        })
    }
}

struct PyObjectFormatter {
    callable: Arc<PySlot>,
}

impl format::Formatter for PyObjectFormatter {
    fn format(&self, record: &record::LogRecord) -> Result<String, error::LoglyError> {
        Python::attach(|py| {
            let Some(callable) = self.callable.clone_ref(py) else {
                return Err(error::LoglyError::Formatter(
                    "python custom formatter has been cleared".to_owned(),
                ));
            };
            let record_dict = record_to_py_dict(py, record);
            let res = callable.bind(py).call1((record_dict,)).map_err(|e| {
                error::LoglyError::Formatter(format!("python custom formatter error: {e}"))
            })?;
            let s: String = res.extract().map_err(|e| {
                error::LoglyError::Formatter(format!(
                    "python custom formatter return type error: {e}"
                ))
            })?;
            Ok(s)
        })
    }
}

struct PyObjectFilter {
    callable: Arc<PySlot>,
}

impl filter::Filter for PyObjectFilter {
    fn accept(&self, record: &record::LogRecord) -> bool {
        // Fail-closed by design (a broken filter must not flood sinks),
        // but never silent: report the failure on stderr like Python's
        // logging.Handler.handleError does.
        Python::attach(|py| {
            let Some(callable) = self.callable.clone_ref(py) else {
                return Ok::<bool, LoglyError>(false);
            };
            let record_dict = record_to_py_dict(py, record);
            match callable.bind(py).call1((record_dict,)) {
                Ok(res) => match res.extract::<bool>() {
                    Ok(accept) => Ok::<bool, LoglyError>(accept),
                    Err(error) => {
                        eprintln!("logly: filter returned non-bool value: {error}");
                        Ok::<bool, LoglyError>(false)
                    }
                },
                Err(error) => {
                    eprintln!("logly: filter raised {error}");
                    Ok::<bool, LoglyError>(false)
                }
            }
        })
        .unwrap_or(false)
    }
}

struct PatchedSink {
    inner: Arc<dyn sink::Sink>,
    patch: Arc<PySlot>,
}

impl sink::Sink for PatchedSink {
    fn handle(&self, record: &record::LogRecord) -> Result<(), LoglyError> {
        let mut patched_record = record.clone();
        Python::attach(|py| {
            let Some(patch) = self.patch.clone_ref(py) else {
                return Ok::<(), LoglyError>(());
            };
            let record_dict = record_to_py_dict(py, &patched_record);
            patch
                .bind(py)
                .call1((&record_dict,))
                .map_err(|e| LoglyError::Sink(format!("failed to call patch: {e}")))?;
            update_record_from_py_dict(&mut patched_record, &record_dict)
                .map_err(|e| LoglyError::Sink(format!("failed to update record from dict: {e}")))?;
            Ok::<(), LoglyError>(())
        })?;
        self.inner.handle(&patched_record)
    }

    fn flush(&self) -> Result<(), LoglyError> {
        self.inner.flush()
    }

    fn close(&self) -> Result<(), LoglyError> {
        self.inner.close()
    }
}

/// Converts a Python callable into a rotated-path namer.
///
/// The callable receives the default rotated path and must return a path
/// (a string or a path-like object). Failures fall back to the default
/// destination so a misbehaving namer cannot break logging or overwrite
/// existing files.
fn py_namer_to_resolver(namer: Arc<PySlot>) -> sink::RotatedPathNamer {
    Arc::new(move |default: &Path| {
        Python::attach(|py| {
            let Some(namer_obj) = namer.clone_ref(py) else {
                return default.to_path_buf();
            };
            let arg = default.to_string_lossy();
            let result = match namer_obj.bind(py).call1((arg.as_ref(),)) {
                Ok(value) => value,
                Err(error) => {
                    eprintln!("logly: namer raised {error}");
                    return default.to_path_buf();
                }
            };
            result
                .extract::<String>()
                .ok()
                .filter(|s| !s.trim().is_empty())
                .map(PathBuf::from)
                .or_else(|| {
                    result
                        .extract::<PathBuf>()
                        .ok()
                        .filter(|p| !p.as_os_str().to_string_lossy().trim().is_empty())
                })
                .unwrap_or_else(|| default.to_path_buf())
        })
    })
}

fn resolve_filter(
    py: Python<'_>,
    filter_obj: Option<Py<PyAny>>,
    slots: &mut Vec<Arc<PySlot>>,
) -> PyResult<Arc<dyn filter::Filter>> {
    if let Some(f_obj) = filter_obj {
        let f_bound = f_obj.bind(py);
        if f_bound.is_none() {
            Ok(Arc::new(filter::ConstFilter::new(true)))
        } else if let Ok(s) = f_bound.extract::<String>() {
            Ok(Arc::new(filter::PrefixFilter::new(s)))
        } else if let Ok(dict) = f_bound.clone().cast::<pyo3::types::PyDict>() {
            let mut map = std::collections::BTreeMap::new();
            for (k, v) in dict.iter() {
                let k_str = k.extract::<String>()?;
                let v_str = if let Ok(b) = v.extract::<bool>() {
                    if b {
                        "True".to_owned()
                    } else {
                        "False".to_owned()
                    }
                } else {
                    v.extract::<String>()?
                };
                map.insert(k_str, v_str);
            }
            Ok(Arc::new(filter::ExtraFilter::new(map)))
        } else if f_bound.is_callable() {
            let slot = PySlot::new(f_obj);
            slots.push(Arc::clone(&slot));
            Ok(Arc::new(PyObjectFilter { callable: slot }))
        } else {
            Err(PyValueError::new_err(
                "filter must be a string, dict, or callable",
            ))
        }
    } else {
        Ok(Arc::new(filter::ConstFilter::new(true)))
    }
}

/// Resolved rotation configuration: the native policy plus an optional
/// custom rotation condition.
///
/// The condition, when present, is consulted after every write to a file
/// sink whenever the policy itself does not trigger. It receives the sink
/// path and the current file size in bytes and must return a boolean.
type ResolvedRotation = (rotate::RotationPolicy, Option<Py<PyAny>>);

/// Parses a quantity-prefixed duration word into seconds.
///
/// Handles forms like `"12 hours"` or `"30 minutes"` given the already
/// lowercased input, the unit suffixes to match, and the multiplier.
fn parse_duration_word(
    cleaned: &str,
    singular: &str,
    plural: &str,
    multiplier: u64,
) -> Option<u64> {
    if cleaned.ends_with(singular) || cleaned.ends_with(plural) {
        let value = cleaned
            .split_whitespace()
            .next()
            .unwrap_or("0")
            .parse::<u64>()
            .unwrap_or(0);
        Some(value.saturating_mul(multiplier))
    } else {
        None
    }
}

/// Resolves an `interval` policy value into seconds.
fn resolve_interval_secs(value_obj: &Bound<'_, PyAny>) -> PyResult<u64> {
    if let Ok(secs) = value_obj.extract::<u64>() {
        return Ok(secs);
    }
    if let Ok(s) = value_obj.extract::<String>() {
        let cleaned = s.trim().to_lowercase();
        for (singular, plural, multiplier) in [
            (" second", " seconds", 1),
            (" minute", " minutes", 60),
            (" hour", " hours", 3600),
            (" day", " days", 86400),
        ] {
            if let Some(secs) = parse_duration_word(&cleaned, singular, plural, multiplier) {
                return Ok(secs);
            }
        }
        if let Ok(config::RotationPolicy::IntervalSeconds(secs)) =
            config::resolve_rotation_policy(&s)
        {
            return Ok(secs);
        }
    }
    Err(PyValueError::new_err(
        "interval rotation value must be seconds or a duration string",
    ))
}

/// Resolves a `clock` policy value into a validated `HH:MM` spec.
fn resolve_clock_spec(value_obj: &Bound<'_, PyAny>) -> PyResult<String> {
    if let Ok(s) = value_obj.extract::<String>() {
        let spec = s.trim().to_owned();
        if rotate::parse_clock_spec(&spec).is_some() {
            return Ok(spec);
        }
    }
    Err(PyValueError::new_err(
        "clock rotation value must use HH:MM 24-hour format",
    ))
}

/// Resolves a `weekday` policy value into a 0–6 weekday index.
fn resolve_weekday_index(value_obj: &Bound<'_, PyAny>) -> PyResult<u8> {
    if let Ok(day) = value_obj.extract::<u8>() {
        if day <= 6 {
            return Ok(day);
        }
        return Err(PyValueError::new_err(
            "weekday rotation value must be 0 (Monday) through 6 (Sunday)",
        ));
    }
    if let Ok(s) = value_obj.extract::<String>() {
        let weekdays = [
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ];
        if let Some(idx) = weekdays
            .iter()
            .position(|&day| day == s.trim().to_lowercase())
        {
            #[expect(
                clippy::cast_possible_truncation,
                reason = "weekday index is always 0..6"
            )]
            return Ok(idx as u8);
        }
    }
    Err(PyValueError::new_err(
        "weekday rotation value must be 0-6 or a weekday name",
    ))
}

/// Resolves a `kind`/`value` policy object into native configuration.
fn resolve_rotation_kind(kind: &str, value_obj: &Bound<'_, PyAny>) -> PyResult<ResolvedRotation> {
    match kind {
        "never" => Ok((rotate::RotationPolicy::Never, None)),
        "size" => {
            if let Ok(bytes) = value_obj.extract::<u64>() {
                Ok((rotate::RotationPolicy::SizeBytes(bytes), None))
            } else if let Ok(text) = value_obj.extract::<String>() {
                Ok((
                    rotate::RotationPolicy::SizeBytes(config::parse_size(&text)),
                    None,
                ))
            } else {
                Err(PyValueError::new_err(
                    "size rotation value must be a byte count or size string",
                ))
            }
        }
        "interval" => resolve_interval_secs(value_obj)
            .map(|secs| (rotate::RotationPolicy::IntervalSeconds(secs), None)),
        "clock" => resolve_clock_spec(value_obj)
            .map(|spec| (rotate::RotationPolicy::ClockRotation(spec), None)),
        "weekday" => resolve_weekday_index(value_obj)
            .map(|day| (rotate::RotationPolicy::WeekdayRotation(day), None)),
        "callable" => {
            if value_obj.is_callable() {
                Ok((
                    rotate::RotationPolicy::Never,
                    Some(value_obj.clone().unbind()),
                ))
            } else {
                Err(PyValueError::new_err(
                    "callable rotation value must be a callable accepting (path, size_bytes)",
                ))
            }
        }
        other => Err(PyValueError::new_err(format!(
            "unknown rotation policy kind: {other}"
        ))),
    }
}

fn resolve_rotation_policy_py(rot_obj: &Bound<'_, PyAny>) -> PyResult<ResolvedRotation> {
    if rot_obj.is_none() {
        return Ok((rotate::RotationPolicy::Never, None));
    }

    // Reject booleans explicitly: Python `bool` is an `int` subclass and
    // must never silently become a byte count.
    if rot_obj.is_instance_of::<pyo3::types::PyBool>() {
        return Err(PyValueError::new_err(
            "rotation must be a size, interval, clock/weekday spec, callable, or policy object",
        ));
    }

    if let Ok(text) = rot_obj.extract::<String>() {
        let canonical = config::parse_rotation_to_str(&text).map_err(to_py_error)?;
        return parse_canonical_rotation(&canonical).map(|policy| (policy, None));
    }

    if let Ok(bytes) = rot_obj.extract::<u64>() {
        return Ok((rotate::RotationPolicy::SizeBytes(bytes), None));
    }

    if rot_obj.is_callable() {
        return Ok((
            rotate::RotationPolicy::Never,
            Some(rot_obj.clone().unbind()),
        ));
    }

    if let (Ok(kind_obj), Ok(value_obj)) = (rot_obj.getattr("kind"), rot_obj.getattr("value")) {
        let kind = kind_obj.extract::<String>()?;
        return resolve_rotation_kind(kind.as_str(), &value_obj);
    }

    Err(PyValueError::new_err(
        "rotation must be a size, interval, clock/weekday spec, callable, or policy object",
    ))
}

#[allow(clippy::unnecessary_wraps)]
fn parse_canonical_rotation(canonical: &str) -> PyResult<rotate::RotationPolicy> {
    if canonical == "never" {
        return Ok(rotate::RotationPolicy::Never);
    }
    if let Some(rest) = canonical.strip_prefix("size:")
        && let Ok(bytes) = rest.parse::<u64>()
    {
        return Ok(rotate::RotationPolicy::SizeBytes(bytes));
    }
    if let Some(rest) = canonical.strip_prefix("interval:")
        && let Ok(secs) = rest.parse::<u64>()
    {
        return Ok(rotate::RotationPolicy::IntervalSeconds(secs));
    }
    if let Some(time) = canonical.strip_prefix("clock:") {
        return Ok(rotate::RotationPolicy::ClockRotation(time.to_owned()));
    }
    if let Some(rest) = canonical.strip_prefix("weekday:")
        && let Ok(day) = rest.parse::<u8>()
    {
        return Ok(rotate::RotationPolicy::WeekdayRotation(day));
    }
    if let Some(rest) = canonical.strip_prefix("weekday_clock:") {
        let parts: Vec<&str> = rest.splitn(2, ':').collect();
        if parts.len() == 2
            && let (Ok(day), time) = (parts[0].parse::<u8>(), parts[1].to_owned())
        {
            return Ok(rotate::RotationPolicy::WeekdayClockRotation(day, time));
        }
    }
    Ok(rotate::RotationPolicy::Never)
}

fn resolve_retention_policy_py(ret_obj: &Bound<'_, PyAny>) -> PyResult<config::RetentionPolicy> {
    if ret_obj.is_none() {
        return Ok(config::RetentionPolicy::default());
    }

    if let Ok(s) = ret_obj.extract::<String>() {
        return config::resolve_retention_policy(&s).map_err(to_py_error);
    }

    if ret_obj.is_instance_of::<pyo3::types::PyBool>() {
        return Err(PyValueError::new_err(
            "retention must be a file count, an age string, or a policy object",
        ));
    }

    if let Ok(count) = ret_obj.extract::<u32>() {
        return Ok(config::RetentionPolicy {
            count: Some(count),
            seconds: None,
        });
    }

    let has_count = ret_obj.hasattr("count").unwrap_or(false);
    let has_seconds = ret_obj.hasattr("seconds").unwrap_or(false);
    if !has_count && !has_seconds {
        return Err(PyValueError::new_err(
            "retention must be a file count, an age string, or a policy object",
        ));
    }

    let count = if let Ok(c_obj) = ret_obj.getattr("count") {
        if c_obj.is_none() {
            None
        } else {
            Some(c_obj.extract::<u32>()?)
        }
    } else {
        None
    };

    let seconds = if let Ok(s_obj) = ret_obj.getattr("seconds") {
        if s_obj.is_none() {
            None
        } else {
            Some(s_obj.extract::<u64>()?)
        }
    } else {
        None
    };

    Ok(config::RetentionPolicy { count, seconds })
}

fn resolve_compression_codec_py(
    comp_obj: &Bound<'_, PyAny>,
) -> PyResult<compress::CompressionCodec> {
    if comp_obj.is_none() {
        return Ok(compress::CompressionCodec::None);
    }

    let codec_str = if let Ok(s) = comp_obj.extract::<String>() {
        s
    } else if let Ok(codec_val) = comp_obj.getattr("codec") {
        codec_val.extract::<String>()?
    } else {
        return Err(PyValueError::new_err(
            "compression must be a codec name or a policy object",
        ));
    };

    match config::resolve_compression_codec(&codec_str).map_err(to_py_error)? {
        config::CompressionCodec::None => Ok(compress::CompressionCodec::None),
        config::CompressionCodec::Gzip => Ok(compress::CompressionCodec::Gzip),
        config::CompressionCodec::Zip => Ok(compress::CompressionCodec::Zip),
        config::CompressionCodec::Bz2 => Ok(compress::CompressionCodec::Bz2),
        config::CompressionCodec::Xz => Ok(compress::CompressionCodec::Xz),
        config::CompressionCodec::Zstd => Ok(compress::CompressionCodec::Zstd),
    }
}

fn is_in_running_asyncio_loop(py: Python<'_>) -> bool {
    py.import("asyncio")
        .and_then(|m| m.call_method0("get_running_loop"))
        .is_ok()
}

fn parse_enqueue_policy(policy: &str) -> PyResult<sink::Backpressure> {
    match policy.trim().to_ascii_lowercase().as_str() {
        "drop_newest" => Ok(sink::Backpressure::DropNewest),
        "drop_oldest" => Ok(sink::Backpressure::DropOldest),
        "block" => Ok(sink::Backpressure::Block),
        _ => Err(PyValueError::new_err(format!(
            "invalid enqueue_policy: {policy:?} (expected 'drop_newest', 'drop_oldest', or 'block')"
        ))),
    }
}

/// Python-facing logger wrapper around the Rust engine.
#[pyclass(name = "_Logger")]
struct PyLogger {
    engine: std::sync::RwLock<LoggerEngine>,
    single_py_sink: std::sync::RwLock<Option<Arc<PyObjectSink>>>,
    has_disabled: std::sync::atomic::AtomicBool,
    has_blocking_enqueue: std::sync::atomic::AtomicBool,
    removed_dropped: std::sync::atomic::AtomicU64,
    sink_levels: Mutex<HashMap<u64, i32>>,
    py_slots: Mutex<HashMap<u64, Vec<Arc<PySlot>>>>,
    min_level_cache: AtomicI64,
    name: String,
    started_epoch_secs: f64,
}

impl Drop for PyLogger {
    fn drop(&mut self) {
        let single = self.single_py_sink.get_mut().ok().and_then(Option::take);
        let sinks = self.engine.get_mut().ok().map(|engine| {
            let snapshot = engine.sink_snapshot();
            let _ = engine.remove_sink(None);
            snapshot
        });
        if single.is_some() || sinks.as_ref().is_some_and(|s| !s.is_empty()) {
            // Release the GIL while dropping sinks so background enqueue
            // workers executing Python callbacks can finish without deadlocking.
            Python::attach(|py| {
                py.detach(|| {
                    drop(single);
                    drop(sinks);
                });
            });
        }
    }
}

/// Returns Unix epoch time as fractional seconds from a `SystemTime`.
fn epoch_secs(time: std::time::SystemTime) -> f64 {
    let now = time
        .duration_since(std::time::SystemTime::UNIX_EPOCH)
        .unwrap_or_default();
    #[expect(clippy::cast_precision_loss)]
    let secs = now.as_secs() as f64 + f64::from(now.subsec_nanos()) / 1e9;
    secs
}

#[pymethods]
impl PyLogger {
    #[new]
    fn new() -> Self {
        Self {
            engine: std::sync::RwLock::new(LoggerEngine::new()),
            single_py_sink: std::sync::RwLock::new(None),
            has_disabled: std::sync::atomic::AtomicBool::new(false),
            has_blocking_enqueue: std::sync::atomic::AtomicBool::new(false),
            removed_dropped: std::sync::atomic::AtomicU64::new(0),
            sink_levels: Mutex::new(HashMap::new()),
            py_slots: Mutex::new(HashMap::new()),
            min_level_cache: AtomicI64::new(i64::MAX),
            name: String::from("logly"),
            started_epoch_secs: epoch_secs(std::time::SystemTime::now()),
        }
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        if let Ok(slots_map) = self.py_slots.try_lock() {
            for slots in slots_map.values() {
                for slot in slots {
                    slot.visit(&visit)?;
                }
            }
        }
        Ok(())
    }

    fn __clear__(&self) {
        let mut taken: Vec<Py<PyAny>> = Vec::new();
        let (removed, single) = {
            let removed = self
                .engine
                .write()
                .ok()
                .and_then(|mut engine| engine.take_sinks(None).ok());
            let single = self.single_py_sink.write().ok().and_then(|mut g| g.take());
            (removed, single)
        };
        if let Ok(mut slots_map) = self.py_slots.lock() {
            for (_, slots) in slots_map.drain() {
                for slot in slots {
                    if let Some(obj) = slot.take() {
                        taken.push(obj);
                    }
                }
            }
        }
        if single.is_some() || removed.is_some() {
            Python::attach(|py| {
                py.detach(|| {
                    drop(single);
                    drop(removed);
                });
            });
        }
        drop(taken);
    }

    #[pyo3(signature = (
        sink,
        *,
        level = "INFO",
        format = None,
        colorize = None,
        serialize = false,
        pretty_json = None,
        enqueue = false,
        enqueue_capacity = 1000,
        enqueue_policy = "drop_newest",
        rotation = None,
        retention = None,
        compression = None,
        namer = None,
        delay = false,
        watch = false,
        mode = "a",
        encoding = "utf-8",
        filter = None,
        patch = None
    ))]
    #[allow(clippy::too_many_arguments)]
    #[allow(clippy::fn_params_excessive_bools)]
    #[allow(clippy::needless_pass_by_value)]
    #[allow(clippy::too_many_lines)]
    #[expect(unused_variables)]
    fn add(
        &self,
        py: Python<'_>,
        sink: Py<PyAny>,
        level: &str,
        format: Option<Py<PyAny>>,
        colorize: Option<bool>,
        serialize: bool,
        pretty_json: Option<Py<PyAny>>,
        enqueue: bool,
        enqueue_capacity: usize,
        enqueue_policy: &str,
        rotation: Option<Py<PyAny>>,
        retention: Option<Py<PyAny>>,
        compression: Option<Py<PyAny>>,
        namer: Option<Py<PyAny>>,
        delay: bool,
        watch: bool,
        mode: &str,
        encoding: &str,
        filter: Option<Py<PyAny>>,
        patch: Option<Py<PyAny>>,
    ) -> PyResult<u64> {
        let level_obj = levels::level(level).map_err(to_py_error)?;
        let min_priority = level_obj.priority();
        let mut py_slots_for_sink: Vec<Arc<PySlot>> = Vec::new();
        let level_filter: Arc<dyn filter::Filter> = Arc::new(LevelFilter::new(level_obj));
        let has_custom_filter = filter.is_some();
        let custom_filter = resolve_filter(py, filter, &mut py_slots_for_sink)?;
        let filter_chain: Box<dyn filter::Filter> =
            Box::new(filter::FilterChain::all(vec![level_filter, custom_filter]));

        let formatter: Box<dyn format::Formatter> = if serialize {
            let pj_obj = pretty_json.as_ref().map(|p| p.bind(py));
            let (use_pretty, indent, sort_keys, ensure_ascii, separators) = match pj_obj {
                Some(obj) => {
                    if obj.is_none() {
                        (false, 4, false, false, None)
                    } else if let Ok(b) = obj.extract::<bool>() {
                        (b, 4, false, false, None)
                    } else if let Ok(indent_val) = obj.getattr("indent") {
                        let indent = indent_val.extract::<usize>().unwrap_or(4);
                        let sort_keys = obj
                            .getattr("sort_keys")
                            .and_then(|v| v.extract::<bool>())
                            .unwrap_or(false);
                        let ensure_ascii = obj
                            .getattr("ensure_ascii")
                            .and_then(|v| v.extract::<bool>())
                            .unwrap_or(false);
                        let separators = obj.getattr("separators").ok().and_then(|v| {
                            if v.is_none() {
                                None
                            } else if let Ok((a, b)) = v.extract::<(String, String)>() {
                                Some((a, b))
                            } else {
                                None
                            }
                        });
                        (true, indent, sort_keys, ensure_ascii, separators)
                    } else {
                        (false, 4, false, false, None)
                    }
                }
                None => (false, 4, false, false, None),
            };
            if use_pretty {
                let mut fmt = JsonFormatter::pretty();
                fmt = fmt
                    .with_indent(indent)
                    .with_sort_keys(sort_keys)
                    .with_ensure_ascii(ensure_ascii);
                if let Some((item_sep, key_sep)) = separators {
                    fmt = fmt.with_separators(item_sep, key_sep);
                }
                Box::new(fmt)
            } else {
                Box::new(JsonFormatter::new())
            }
        } else {
            let fmt_obj = format.unwrap_or_else(|| {
                let default_fmt = "{level} | {message}";
                default_fmt
                    .into_pyobject(py)
                    .unwrap_or_else(|e| match e {})
                    .unbind()
                    .into()
            });
            let fmt_bound = fmt_obj.bind(py);
            if let Ok(fmt_str) = fmt_bound.extract::<String>() {
                Box::new(TemplateFormatter::new(fmt_str))
            } else if fmt_bound.is_callable() {
                let slot = PySlot::new(fmt_obj);
                py_slots_for_sink.push(Arc::clone(&slot));
                Box::new(PyObjectFormatter { callable: slot })
            } else {
                return Err(PyValueError::new_err("format must be a string or callable"));
            }
        };

        if let Some(ref n) = namer
            && !n.bind(py).is_callable()
        {
            return Err(PyTypeError::new_err("namer must be a callable or None"));
        }
        if mode != "a" && mode != "w" {
            return Err(PyValueError::new_err(format!(
                "invalid file mode: {mode:?} (expected 'a' or 'w')"
            )));
        }

        let py_sink = sink.bind(py);
        let mut direct_py_sink: Option<Arc<PyObjectSink>> = None;
        let sink_obj: Arc<dyn sink::Sink> = if let Ok(sink_str) = py_sink.extract::<String>() {
            match sink_str.as_str() {
                "stdout" => {
                    if namer.is_some() {
                        return Err(PyValueError::new_err(
                            "namer requires a file path sink (it customizes rotated file names)",
                        ));
                    }
                    Arc::new(ConsoleSink::new(
                        Stream::Stdout,
                        formatter,
                        filter_chain,
                        colorize.unwrap_or(false),
                    ))
                }
                "stderr" => {
                    if namer.is_some() {
                        return Err(PyValueError::new_err(
                            "namer requires a file path sink (it customizes rotated file names)",
                        ));
                    }
                    Arc::new(ConsoleSink::new(
                        Stream::Stderr,
                        formatter,
                        filter_chain,
                        colorize.unwrap_or(false),
                    ))
                }
                sink_path => {
                    // A custom rotated-file naming callable receives the
                    // default rotated path and returns the destination.
                    // Non-callable or missing values keep the default
                    // naming behavior.
                    let namer_resolver: Option<sink::RotatedPathNamer> = namer.map(|n| {
                        let slot = PySlot::new(n);
                        py_slots_for_sink.push(Arc::clone(&slot));
                        py_namer_to_resolver(slot)
                    });
                    let (rotation_policy, rotation_callable) = if let Some(ref r) = rotation {
                        resolve_rotation_policy_py(r.bind(py))?
                    } else {
                        (rotate::RotationPolicy::Never, None)
                    };
                    let retention_policy = if let Some(ref r) = retention {
                        resolve_retention_policy_py(r.bind(py))?
                    } else {
                        config::RetentionPolicy::default()
                    };
                    let compression_codec = if let Some(ref c) = compression {
                        resolve_compression_codec_py(c.bind(py))?
                    } else {
                        compress::CompressionCodec::None
                    };
                    // A custom rotation condition calls back into Python with
                    // the sink path and current file size; it must return a
                    // boolean. Failures propagate as sink errors so a broken
                    // condition is observable instead of silently ignored.
                    let rotation_check: Option<sink::RotationCheck> =
                        rotation_callable.map(|callback| {
                            let slot = PySlot::new(callback);
                            py_slots_for_sink.push(Arc::clone(&slot));
                            Arc::new(move |path: &std::path::Path, size: u64| {
                                Python::attach(|py| {
                                    let Some(callback_obj) = slot.clone_ref(py) else {
                                        return Ok(false);
                                    };
                                    let path_str = path.to_string_lossy();
                                    let verdict = callback_obj
                                        .bind(py)
                                        .call1((path_str.as_ref(), size))
                                        .map_err(|e| {
                                            LoglyError::Sink(format!(
                                                "rotation condition raised: {e}"
                                            ))
                                        })?;
                                    verdict.extract::<bool>().map_err(|e| {
                                        LoglyError::Sink(format!(
                                            "rotation condition must return a bool: {e}"
                                        ))
                                    })
                                })
                            }) as sink::RotationCheck
                        });
                    let append = mode == "a";
                    let mut file_sink = FileSink::open(
                        sink_path,
                        formatter,
                        filter_chain,
                        append,
                        rotation_policy,
                        rotation_check,
                        retention_policy,
                        compression_codec,
                        delay,
                        watch,
                    )
                    .map_err(to_py_error)?;
                    if let Some(namer_resolver) = namer_resolver {
                        file_sink = file_sink.with_namer(namer_resolver);
                    }
                    Arc::new(file_sink)
                }
            }
        } else {
            if namer.is_some() {
                return Err(PyValueError::new_err(
                    "namer requires a file path sink (it customizes rotated file names)",
                ));
            }
            let sink_bound = sink.bind(py);
            let has_write_record = sink_bound
                .getattr("write_record")
                .is_ok_and(|attr| attr.is_callable());
            let is_callable = sink_bound.is_callable();
            let write_method = if is_non_cpython(py) || has_write_record || is_callable {
                None
            } else {
                sink_bound.getattr("write").ok().map(|m| {
                    let s = PySlot::new(m.unbind());
                    py_slots_for_sink.push(Arc::clone(&s));
                    s
                })
            };
            let slot = PySlot::new(sink);
            py_slots_for_sink.push(Arc::clone(&slot));
            let colorize_val = colorize.unwrap_or(false);
            let plain_min_priority = if !has_custom_filter
                && !colorize_val
                && !has_write_record
                && (write_method.is_some() || is_callable)
                && formatter.is_plain_message_only()
            {
                Some(min_priority)
            } else {
                None
            };
            let py_sink = Arc::new(PyObjectSink {
                sink: slot,
                write_method,
                formatter,
                filter: filter_chain,
                colorize: colorize_val,
                has_write_record,
                is_callable,
                plain_min_priority,
            });
            if !enqueue && patch.is_none() {
                direct_py_sink = Some(Arc::clone(&py_sink));
            }
            py_sink
        };

        let backpressure = if enqueue {
            if enqueue_capacity == 0 {
                return Err(PyValueError::new_err("enqueue_capacity must be at least 1"));
            }
            parse_enqueue_policy(enqueue_policy)?
        } else {
            sink::Backpressure::DropNewest
        };
        let mut final_sink: Arc<dyn sink::Sink> = if enqueue {
            if backpressure == sink::Backpressure::Block {
                self.has_blocking_enqueue.store(true, Ordering::Release);
            }
            Arc::new(EnqueueSink::with_options(
                sink_obj,
                enqueue_capacity,
                backpressure,
            ))
        } else {
            sink_obj
        };

        if let Some(p) = patch {
            let slot = PySlot::new(p);
            py_slots_for_sink.push(Arc::clone(&slot));
            final_sink = Arc::new(PatchedSink {
                inner: final_sink,
                patch: slot,
            });
        }

        let sink_id = {
            let mut engine = self
                .engine
                .write()
                .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?;
            let id = engine.add_sink(final_sink);
            let sole_count = engine.sink_count();
            if let Ok(mut single) = self.single_py_sink.write() {
                *single = if sole_count == 1 {
                    direct_py_sink
                } else {
                    None
                };
            }
            id
        };
        if !py_slots_for_sink.is_empty()
            && let Ok(mut slots_map) = self.py_slots.lock()
        {
            slots_map.insert(sink_id, py_slots_for_sink);
        }
        if let Ok(mut levels_map) = self.sink_levels.lock() {
            levels_map.insert(sink_id, i32::from(min_priority));
            let min_val = levels_map
                .values()
                .copied()
                .min()
                .map_or(i64::MAX, i64::from);
            self.min_level_cache.store(min_val, Ordering::Relaxed);
        }
        Ok(sink_id)
    }

    #[pyo3(signature = (sink_id = None))]
    fn remove(&self, py: Python<'_>, sink_id: Option<u64>) -> PyResult<()> {
        let (removed, old_single) = py.detach(|| -> PyResult<_> {
            let mut engine = self
                .engine
                .write()
                .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?;
            let removed = engine.take_sinks(sink_id).map_err(to_py_error)?;
            let old_single = self.single_py_sink.write().ok().and_then(|mut g| g.take());
            let still_blocking = engine
                .sink_snapshot()
                .iter()
                .any(|s| !sink::Sink::is_nonblocking(s.as_ref()));
            if !still_blocking {
                self.has_blocking_enqueue.store(false, Ordering::Release);
            }
            Ok((removed, old_single))
        })?;
        let dropped_delta: u64 = removed.0.iter().map(|s| s.dropped_count()).sum();
        if dropped_delta > 0 {
            self.removed_dropped
                .fetch_add(dropped_delta, Ordering::Relaxed);
        }
        // Drop removed sinks, superseded cache snapshot, and previous fast-path
        // reference outside all engine locks and without the GIL so a background
        // enqueue worker calling back into the logger cannot deadlock on join().
        py.detach(|| {
            drop(old_single);
            drop(removed);
        });
        let removed_slots = if let Ok(mut slots_map) = self.py_slots.lock() {
            if let Some(id) = sink_id {
                slots_map.remove(&id).unwrap_or_default()
            } else {
                slots_map.drain().flat_map(|(_, v)| v).collect()
            }
        } else {
            Vec::new()
        };
        drop(removed_slots);
        if let Ok(mut levels_map) = self.sink_levels.lock() {
            if let Some(id) = sink_id {
                levels_map.remove(&id);
            } else {
                levels_map.clear();
            }
            let min_val = levels_map
                .values()
                .copied()
                .min()
                .map_or(i64::MAX, i64::from);
            self.min_level_cache.store(min_val, Ordering::Relaxed);
        }
        Ok(())
    }

    #[pyo3(signature = (sink_id = None))]
    fn dropped_count(&self, sink_id: Option<u64>) -> PyResult<u64> {
        let active = self
            .engine
            .read()
            .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
            .dropped_count(sink_id);
        if sink_id.is_some() {
            Ok(active)
        } else {
            Ok(active.saturating_add(self.removed_dropped.load(Ordering::Relaxed)))
        }
    }

    fn min_level(&self) -> Option<i32> {
        let val = self.min_level_cache.load(Ordering::Relaxed);
        if val == i64::MAX {
            None
        } else {
            i32::try_from(val).ok()
        }
    }

    fn complete(&self, py: Python<'_>) -> PyResult<()> {
        // Snapshot under a short read lock, then flush outside it: sinks may
        // perform blocking file/network I/O that must not serialize all
        // logging behind the engine lock.
        let sinks = py.detach(|| {
            self.engine
                .read()
                .map(|engine| engine.sink_snapshot())
                .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))
        })?;
        py.detach(|| engine::LoggerEngine::flush_all(&sinks).map_err(to_py_error))
    }

    fn enable(&self, name: &str) -> PyResult<()> {
        self.engine
            .write()
            .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
            .enable(name);
        Ok(())
    }

    fn disable(&self, name: &str) -> PyResult<()> {
        self.engine
            .write()
            .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
            .disable(name);
        self.has_disabled.store(true, Ordering::Release);
        Ok(())
    }

    /// Fast positional path for plain messages (no caller/thread/extra/exception).
    fn log_plain(&self, py: Python<'_>, level: &str, message: &str, name: &str) -> PyResult<()> {
        if self.has_disabled.load(Ordering::Relaxed)
            && self
                .engine
                .read()
                .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
                .is_disabled(name)
        {
            return Ok(());
        }
        let fast_sink = self.single_py_sink.read().ok().and_then(|g| g.clone());
        if let Some(py_sink) = fast_sink {
            let lvl = levels::level(level).map_err(to_py_error)?;
            if let Some(res) = py_sink.try_handle_plain_with_py(py, lvl.priority(), message) {
                return res.map_err(to_py_error);
            }
            let mut record = record::LogRecord::builder(lvl, message).name(name).build();
            record.elapsed_secs =
                Some((epoch_secs(record.timestamp) - self.started_epoch_secs).max(0.0));
            return py_sink.handle_with_py(py, &record).map_err(to_py_error);
        }
        let sinks = self
            .engine
            .read()
            .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
            .sink_snapshot();
        if sinks.is_empty() {
            return Ok(());
        }
        let lvl = levels::level(level).map_err(to_py_error)?;
        let mut record = record::LogRecord::builder(lvl, message).name(name).build();
        record.elapsed_secs =
            Some((epoch_secs(record.timestamp) - self.started_epoch_secs).max(0.0));
        if self.has_blocking_enqueue.load(Ordering::Relaxed) && is_in_running_asyncio_loop(py) {
            return engine::LoggerEngine::deliver_nonblocking(&sinks, &record).map_err(to_py_error);
        }
        if sinks.iter().all(|s| sink::Sink::is_nonblocking(s.as_ref())) {
            return engine::LoggerEngine::deliver(&sinks, &record).map_err(to_py_error);
        }
        py.detach(|| engine::LoggerEngine::deliver(&sinks, &record).map_err(to_py_error))
    }

    /// Fast positional path for messages with bound string extra fields.
    fn log_ctx(
        &self,
        py: Python<'_>,
        level: &str,
        message: &str,
        name: &str,
        extra: std::collections::BTreeMap<String, String>,
    ) -> PyResult<()> {
        if self.has_disabled.load(Ordering::Relaxed)
            && self
                .engine
                .read()
                .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
                .is_disabled(name)
        {
            return Ok(());
        }
        let fast_sink = self.single_py_sink.read().ok().and_then(|g| g.clone());
        let lvl = levels::level(level).map_err(to_py_error)?;
        let mut record = record::LogRecord::builder(lvl, message).name(name).build();
        record.extra = extra;
        record.elapsed_secs =
            Some((epoch_secs(record.timestamp) - self.started_epoch_secs).max(0.0));
        if let Some(py_sink) = fast_sink {
            return py_sink.handle_with_py(py, &record).map_err(to_py_error);
        }
        let sinks = self
            .engine
            .read()
            .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
            .sink_snapshot();
        if sinks.is_empty() {
            return Ok(());
        }
        if self.has_blocking_enqueue.load(Ordering::Relaxed) && is_in_running_asyncio_loop(py) {
            return engine::LoggerEngine::deliver_nonblocking(&sinks, &record).map_err(to_py_error);
        }
        if sinks.iter().all(|s| sink::Sink::is_nonblocking(s.as_ref())) {
            return engine::LoggerEngine::deliver(&sinks, &record).map_err(to_py_error);
        }
        py.detach(|| engine::LoggerEngine::deliver(&sinks, &record).map_err(to_py_error))
    }

    #[pyo3(name = "log")]
    fn log_message(&self, py: Python<'_>, level: &str, message: &str) -> PyResult<()> {
        self.log_plain(py, level, message, &self.name)
    }

    #[pyo3(signature = (
        level,
        message,
        *,
        name = None,
        file = None,
        line = None,
        function = None,
        module = None,
        thread_name = None,
        process_id = None,
        extra = None,
        exception = None,
        colors = false
    ))]
    #[allow(clippy::too_many_arguments)]
    fn log_structured(
        &self,
        py: Python<'_>,
        level: &str,
        message: &str,
        name: Option<String>,
        file: Option<String>,
        line: Option<u32>,
        function: Option<String>,
        module: Option<String>,
        thread_name: Option<String>,
        process_id: Option<u32>,
        extra: Option<std::collections::BTreeMap<String, String>>,
        exception: Option<String>,
        colors: bool,
    ) -> PyResult<()> {
        // Check disabled state and snapshot cached sinks before resolving the
        // level, reading the clock, or building the LogRecord.
        let check_name = name.as_deref().unwrap_or(&self.name);
        if self.has_disabled.load(Ordering::Relaxed)
            && self
                .engine
                .read()
                .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
                .is_disabled(check_name)
        {
            return Ok(());
        }
        let fast_sink = self.single_py_sink.read().ok().and_then(|g| g.clone());
        let sinks = if fast_sink.is_none() {
            let snap = self
                .engine
                .read()
                .map_err(|_| PyRuntimeError::new_err("logger lock is unavailable"))?
                .sink_snapshot();
            if snap.is_empty() {
                return Ok(());
            }
            Some(snap)
        } else {
            None
        };
        let lvl = levels::level(level).map_err(to_py_error)?;
        let mut builder = record::LogRecord::builder(lvl, message).colors(colors);
        if let Some(n) = name {
            builder = builder.name(n);
        }
        builder = builder.location(file, line);

        let mut record = builder.build();
        if let Some(f) = function {
            record.function = Some(f);
        }
        if let Some(m) = module {
            record.module = Some(m);
        }
        if let Some(t) = thread_name {
            record.thread_name = Some(t);
        }
        if let Some(p) = process_id {
            record.process_id = p;
        }
        if let Some(e) = extra {
            record.extra = e;
        }
        if let Some(exc) = exception {
            record.exception = Some(exc);
        }
        record.elapsed_secs =
            Some((epoch_secs(record.timestamp) - self.started_epoch_secs).max(0.0));

        if let Some(py_sink) = fast_sink {
            return py_sink.handle_with_py(py, &record).map_err(to_py_error);
        }
        if let Some(sinks) = sinks {
            if self.has_blocking_enqueue.load(Ordering::Relaxed) && is_in_running_asyncio_loop(py) {
                return engine::LoggerEngine::deliver_nonblocking(&sinks, &record)
                    .map_err(to_py_error);
            }
            return py
                .detach(|| engine::LoggerEngine::deliver(&sinks, &record).map_err(to_py_error));
        }
        Ok(())
    }

    fn trace(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "TRACE", message)
    }

    fn debug(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "DEBUG", message)
    }

    fn info(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "INFO", message)
    }

    fn notice(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "NOTICE", message)
    }

    fn success(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "SUCCESS", message)
    }

    fn warning(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "WARNING", message)
    }

    fn warn(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "WARNING", message)
    }

    fn error(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "ERROR", message)
    }

    fn fail(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "FAIL", message)
    }

    fn critical(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "CRITICAL", message)
    }

    fn fatal(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "FATAL", message)
    }

    fn audit(&self, py: Python<'_>, message: &str) -> PyResult<()> {
        self.log_message(py, "AUDIT", message)
    }
}

/// Registers a custom logging level with optional icon.
#[pyfunction]
#[pyo3(signature = (name, priority, color = None, icon = None))]
fn register_custom_level(
    name: &str,
    priority: u16,
    color: Option<String>,
    icon: Option<String>,
) -> PyResult<String> {
    register_level_with_icon(name, priority, color, icon)
        .map(|level| level.name().to_owned())
        .map_err(to_py_error)
}

/// Inspects a level and returns `(name, priority, color, icon)`.
#[pyfunction]
fn inspect_level(name: &str) -> PyResult<(String, u16, Option<String>, Option<String>)> {
    let level = level(name).map_err(to_py_error)?;
    Ok((
        level.name().to_owned(),
        level.priority(),
        level.color().map(str::to_owned),
        level.icon().map(str::to_owned),
    ))
}

/// Returns all registered level names in severity order.
#[pyfunction]
fn list_levels() -> PyResult<Vec<String>> {
    levels()
        .map(|levels| {
            levels
                .into_iter()
                .map(|level| level.name().to_owned())
                .collect()
        })
        .map_err(to_py_error)
}

/// Raises a `KeyError` for unsupported native lookups.
#[pyfunction]
fn unsupported(name: &str) -> PyResult<()> {
    Err(PyKeyError::new_err(format!(
        "unsupported native item: {name}"
    )))
}

/// Parses a rotation string into its component type and value.
#[pyfunction]
fn parse_rotation_str(value: &str) -> PyResult<String> {
    config::parse_rotation_to_str(value).map_err(to_py_error)
}

/// Parses a retention string into counts and/or seconds.
#[pyfunction]
fn parse_retention_str(value: &str) -> PyResult<String> {
    config::parse_retention_to_str(value).map_err(to_py_error)
}

/// Parses a compression string to return the normalized codec name.
#[pyfunction]
fn parse_compression_str(value: &str) -> PyResult<String> {
    config::parse_compression_to_str(value).map_err(to_py_error)
}

/// Resolves a level name from a string that may be a name or numeric priority.
///
/// If the input is a number (e.g., `"20"`), returns the name of the level
/// with that priority (e.g., `"INFO"`). If the number doesn't match any
/// registered level, registers a new `LEVEL_N` and returns its name.
/// Otherwise looks up by name and returns the canonical uppercase name.
#[pyfunction]
fn resolve_level_name(value: &str) -> PyResult<String> {
    levels::resolve_level(value)
        .map(|lvl| lvl.name().to_owned())
        .map_err(to_py_error)
}

/// Formats exception text from a Python exception object.
///
/// Returns `None` if exc is `None` or `False`, or if exc is `True` with no
/// active exception being handled.
/// When exc is `True`, captures the currently handled exception
/// for `opt(exception=True)` via `sys.exc_info()`.
/// If `backtrace` is true, returns the full traceback string.
/// Otherwise returns `"TypeName: str(exc)"`.
#[pyfunction]
#[pyo3(signature = (exc, backtrace=false))]
fn format_exception_text(
    exc: Option<&Bound<'_, PyAny>>,
    backtrace: bool,
) -> PyResult<Option<String>> {
    match exc {
        None => Ok(None),
        Some(obj) => {
            if obj.is_none() {
                return Ok(None);
            }
            // Strict bool check: only an actual `bool` takes the flag path.
            // Truthy exception instances must fall through to traceback
            // formatting (a generic truthiness extract would misclassify
            // them as `True` and lose the traceback; see issue #135).
            if obj.is_instance_of::<pyo3::types::PyBool>() {
                let flag: bool = obj.extract()?;
                if !flag {
                    return Ok(None);
                }
                // `True` means "capture the current exception".
                let py = obj.py();
                let sys = PyModule::import(py, "sys")?;
                let exc_info: (Bound<'_, PyAny>, Bound<'_, PyAny>, Bound<'_, PyAny>) =
                    sys.getattr("exc_info")?.call0()?.extract()?;
                let current = exc_info.1;
                if current.is_none() {
                    return Ok(None);
                }
                if backtrace {
                    let tb_module = PyModule::import(py, "traceback")?;
                    let formatted: Vec<String> = tb_module
                        .getattr("format_exception")?
                        .call1((&current,))?
                        .extract()?;
                    return Ok(Some(formatted.join("")));
                }
                let type_name = current.get_type().name()?.to_string();
                let value = current.str()?.to_string();
                return Ok(Some(format!("{type_name}: {value}")));
            }
            if backtrace {
                let tb_module = PyModule::import(obj.py(), "traceback")?;
                let formatted: Vec<String> = tb_module
                    .getattr("format_exception")?
                    .call1((obj,))?
                    .extract()?;
                return Ok(Some(formatted.join("")));
            }
            let type_name = obj.get_type().name()?.to_string();
            let value = obj.str()?.to_string();
            Ok(Some(format!("{type_name}: {value}")))
        }
    }
}

/// Python-facing HTTP JSON sink wrapper.
#[pyclass(name = "HttpJsonSink")]
struct PyHttpJsonSink {
    inner: network::HttpJsonSink,
}

#[pymethods]
impl PyHttpJsonSink {
    #[new]
    #[pyo3(signature = (url, *, method = "POST", headers = None, timeout = 30))]
    fn new(
        url: &str,
        method: &str,
        headers: Option<Vec<(String, String)>>,
        timeout: u64,
    ) -> PyResult<Self> {
        let http_method = match method.to_uppercase().as_str() {
            "POST" => HttpMethod::Post,
            "PUT" => HttpMethod::Put,
            _ => return Err(PyValueError::new_err("method must be POST or PUT")),
        };
        let config = HttpJsonConfig {
            url: url.to_owned(),
            method: http_method,
            headers: headers.unwrap_or_default(),
            timeout_secs: timeout,
        };
        Ok(Self {
            inner: network::HttpJsonSink::new(config),
        })
    }

    fn write(&self, py: Python<'_>, line: &str) -> PyResult<()> {
        // Release the GIL around blocking HTTP I/O so one slow collector
        // cannot stall every other Python thread.
        py.detach(|| {
            self.inner
                .write(line)
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    fn flush(&self, py: Python<'_>) {
        py.detach(|| {
            self.inner.flush();
        });
    }
}

/// Python-facing batch HTTP JSON sink wrapper.
///
/// Collects log records and sends them in batches to reduce HTTP requests.
#[pyclass(name = "BatchHttpJsonSink")]
struct PyBatchHttpJsonSink {
    inner: network::BatchHttpJsonSink,
}

#[pymethods]
impl PyBatchHttpJsonSink {
    #[new]
    #[pyo3(signature = (url, *, method = "POST", headers = None, timeout = 30, batch_size = 100, flush_interval = 5))]
    fn new(
        url: &str,
        method: &str,
        headers: Option<Vec<(String, String)>>,
        timeout: u64,
        batch_size: usize,
        flush_interval: u64,
    ) -> PyResult<Self> {
        let http_method = match method.to_uppercase().as_str() {
            "POST" => HttpMethod::Post,
            "PUT" => HttpMethod::Put,
            _ => return Err(PyValueError::new_err("method must be POST or PUT")),
        };
        let config = network::BatchHttpJsonConfig {
            url: url.to_owned(),
            method: http_method,
            headers: headers.unwrap_or_default(),
            timeout_secs: timeout,
            batch_size,
            flush_interval_secs: flush_interval,
        };
        Ok(Self {
            inner: network::BatchHttpJsonSink::new(config),
        })
    }

    fn write(&self, py: Python<'_>, line: &str) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .write(line)
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    fn flush(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .flush()
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    fn buffer_len(&self) -> usize {
        self.inner.buffer_len()
    }
}

/// Python-facing TCP sink wrapper.
#[pyclass(name = "TcpSink")]
struct PyTcpSink {
    inner: network::TcpSink,
}

#[pymethods]
impl PyTcpSink {
    #[new]
    #[pyo3(signature = (host = "127.0.0.1", port = 514, delimiter = "\n"))]
    fn new(host: &str, port: u16, delimiter: &str) -> Self {
        let config = TcpConfig {
            host: host.to_owned(),
            port,
            delimiter: delimiter.to_owned(),
        };
        Self {
            inner: network::TcpSink::new(config),
        }
    }

    fn connect(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .connect()
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    fn write(&self, py: Python<'_>, line: &str) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .write(line)
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    fn flush(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .flush()
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }
}

/// Python-facing UDP sink wrapper.
#[pyclass(name = "UdpSink")]
struct PyUdpSink {
    inner: network::UdpSink,
}

#[pymethods]
impl PyUdpSink {
    #[new]
    #[pyo3(signature = (host = "127.0.0.1", port = 514))]
    fn new(host: &str, port: u16) -> Self {
        let config = UdpConfig {
            host: host.to_owned(),
            port,
        };
        Self {
            inner: network::UdpSink::new(config),
        }
    }

    fn write(&self, py: Python<'_>, line: &str) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .write(line)
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    fn flush(&self, py: Python<'_>) {
        // UDP delivery is fire-and-forget; the inner flush is a no-op.
        py.detach(|| {
            self.inner.flush();
        });
    }
}

/// Python-facing Syslog sink wrapper.
#[pyclass(name = "SyslogSink")]
struct PySyslogSink {
    inner: network::SyslogSink,
}

#[pymethods]
impl PySyslogSink {
    #[new]
    #[pyo3(signature = (host = "127.0.0.1", port = 514, facility = "USER", transport = "UDP", format = "RFC3164", process_name = "logly"))]
    fn new(
        host: &str,
        port: u16,
        facility: &str,
        transport: &str,
        format: &str,
        process_name: &str,
    ) -> PyResult<Self> {
        let syslog_facility = match facility.to_uppercase().as_str() {
            "KERN" => SyslogFacility::Kernel,
            "USER" => SyslogFacility::User,
            "MAIL" => SyslogFacility::Mail,
            "DAEMON" => SyslogFacility::Daemon,
            "AUTH" => SyslogFacility::Auth,
            "SYSLOG" => SyslogFacility::Syslog,
            "LPR" => SyslogFacility::Lpr,
            "NEWS" => SyslogFacility::News,
            "UUCP" => SyslogFacility::Uucp,
            "CRON" => SyslogFacility::Cron,
            "AUTHPRIV" => SyslogFacility::AuthPriv,
            "FTP" => SyslogFacility::Ftp,
            "LOCAL0" => SyslogFacility::Local0,
            "LOCAL1" => SyslogFacility::Local1,
            "LOCAL2" => SyslogFacility::Local2,
            "LOCAL3" => SyslogFacility::Local3,
            "LOCAL4" => SyslogFacility::Local4,
            "LOCAL5" => SyslogFacility::Local5,
            "LOCAL6" => SyslogFacility::Local6,
            "LOCAL7" => SyslogFacility::Local7,
            _ => return Err(PyValueError::new_err("invalid syslog facility")),
        };
        let syslog_transport = match transport.to_uppercase().as_str() {
            "UDP" => SyslogTransport::Udp,
            "TCP" => SyslogTransport::Tcp,
            _ => return Err(PyValueError::new_err("transport must be UDP or TCP")),
        };
        let syslog_format = match format.to_uppercase().as_str() {
            "RFC3164" => SyslogFormat::Rfc3164,
            "RFC5424" => SyslogFormat::Rfc5424,
            _ => return Err(PyValueError::new_err("format must be RFC3164 or RFC5424")),
        };
        let config = SyslogConfig {
            host: host.to_owned(),
            port,
            facility: syslog_facility,
            transport: syslog_transport,
            format: syslog_format,
            process_name: process_name.to_owned(),
        };
        Ok(Self {
            inner: network::SyslogSink::new(config),
        })
    }

    fn write(&self, py: Python<'_>, line: &str) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .write(line)
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }

    fn flush(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .flush()
                .map_err(|e| PyRuntimeError::new_err(e.to_string()))
        })
    }
}

/// Renders a format string with positional and keyword arguments.
///
/// Supports `{0}`, `{1}`, `"{name}"` style placeholders and lazy callable evaluation.
/// If `lazy` is true, callable args are invoked before substitution.
#[pyfunction]
#[pyo3(signature = (message, args=None, kwargs=None, lazy=false))]
fn render_message(
    message: &str,
    args: Option<Vec<Py<PyAny>>>,
    kwargs: Option<Bound<'_, pyo3::types::PyDict>>,
    lazy: bool,
) -> PyResult<String> {
    Python::attach(|py| {
        let py_args = args.unwrap_or_default();
        let py_kwargs = kwargs;

        // Resolve lazy args
        let mut final_args: Vec<Py<PyAny>> = Vec::new();
        for arg in &py_args {
            if lazy {
                let bound = arg.bind(py);
                if bound.is_callable() {
                    let result = bound.call0()?;
                    final_args.push(result.unbind());
                } else {
                    final_args.push(arg.clone_ref(py));
                }
            } else {
                final_args.push(arg.clone_ref(py));
            }
        }

        // Resolve lazy kwargs
        let resolved_kw = if let Some(kw) = py_kwargs {
            let dict = pyo3::types::PyDict::new(py);
            for (k, v) in kw.iter() {
                let key: String = k.extract()?;
                if lazy && v.is_callable() {
                    let result = v.call0()?;
                    dict.set_item(&key, result)?;
                } else {
                    dict.set_item(&key, v)?;
                }
            }
            Some(dict)
        } else {
            None
        };

        // Call message.format(*args, **kwargs) by building the call properly
        let msg_py: Py<PyAny> = message.into_pyobject(py)?.unbind().into();
        let format_fn = msg_py.bind(py).getattr("format")?;

        let result = match (&final_args, &resolved_kw) {
            (args, Some(kw)) if !args.is_empty() => {
                let args_bound: Vec<Bound<'_, PyAny>> =
                    final_args.iter().map(|a| a.bind(py).clone()).collect();
                let args_tuple = pyo3::types::PyTuple::new(py, &args_bound)?;
                format_fn.call(args_tuple, Some(kw))?
            }
            (args, None) if !args.is_empty() => {
                let args_bound: Vec<Bound<'_, PyAny>> =
                    final_args.iter().map(|a| a.bind(py).clone()).collect();
                let args_tuple = pyo3::types::PyTuple::new(py, &args_bound)?;
                format_fn.call1(args_tuple)?
            }
            (_, Some(kw)) => format_fn.call((), Some(kw))?,
            _ => format_fn.call0()?,
        };

        result.extract::<String>()
    })
}

/// Strips all Rich-style `<tag>` and `</tag>` markup from a string.
///
/// This removes HTML-like tags such as `<bold>`, `<red>`, `</green>`, etc.,
/// returning plain text without ANSI escape codes. Useful when you need
/// clean text for file output or external services.
///
/// # Arguments
///
/// * `text` - String that may contain Rich-style markup tags.
///
/// # Returns
///
/// The string with all `<tag>` and `</tag>` sequences removed.
///
/// # Examples
///
/// ```python
/// from logly import strip_rich_tags
///
/// strip_rich_tags("<bold>Hello</bold> <red>World</red>")
/// # Returns: "Hello World"
/// ```
#[pyfunction]
fn strip_rich_tags(text: &str) -> String {
    color::strip_rich_tags(text)
}

/// Apply theme-aware coloring that adapts to the current color scheme.
///
/// Maps a logical level name (e.g. `"success"`, `"error"`) to the
/// appropriate ANSI color based on the built-in theme.
///
/// # Arguments
///
/// * `text` - The text to colorize.
/// * `level_name` - Logical level name (e.g. `"success"`, `"error"`, `"warning"`).
/// * `colorize` - Whether to emit ANSI codes. If `False`, returns text unchanged.
///
/// # Returns
///
/// The text wrapped in ANSI color codes, or plain text if `colorize=False`.
///
/// # Examples
///
/// ```python
/// from logly import paint_themed
///
/// paint_themed("Done!", "success", colorize=True)
/// # Returns: "\033[32mDone!\033[0m" (green text)
/// ```
#[pyfunction]
#[pyo3(signature = (text, level_name, colorize=true))]
fn paint_themed(text: &str, level_name: &str, colorize: bool) -> String {
    let level = levels::LogLevel::new(level_name, 0, None);
    color::paint_themed(&level, text, colorize, &color::Theme::defaults())
}

/// Colorize text with a named ANSI color.
///
/// Wraps the given text in ANSI escape codes for the specified color.
/// If `colorize` is `False`, returns the text unchanged.
///
/// # Arguments
///
/// * `text` - The text to colorize.
/// * `color` - ANSI color name (e.g. `"red"`, `"bold_blue"`, `"green"`).
/// * `colorize` - Whether to emit ANSI codes.
///
/// # Returns
///
/// The text wrapped in ANSI color codes, or plain text if `colorize=False`.
///
/// # Examples
///
/// ```python
/// from logly import colorize
///
/// colorize("Error!", "red", colorize=True)
/// # Returns: "\033[31mError!\033[0m"
/// ```
#[pyfunction]
#[pyo3(signature = (text, color, colorize=true))]
fn colorize(text: &str, color: &str, colorize: bool) -> String {
    color::colorize(text, color, colorize)
}

/// Parse Rich-style markup tags and return ANSI-escaped text.
///
/// Supports both `<tag>` (angle-bracket) and `[tag]` (Rich-style) syntax.
/// For `<tag>` syntax, also supports comma-separated tokens like `<bold, cyan, white>`.
/// For `[tag]` syntax, supports Rich conventions like `[red]`, `[on red]`, `[bold red on white]`.
///
/// # Arguments
///
/// * `text` - Text containing markup tags.
/// * `colorize` - Whether to convert tags to ANSI escape codes. If `False`, tags are stripped.
///
/// # Returns
///
/// The text with markup tags converted to ANSI escape sequences, or plain text if `colorize=False`.
///
/// # Examples
///
/// ```python
/// from logly import parse_rich_markup
///
/// parse_rich_markup("<bold>hello</bold>", True)
/// # Returns: "\033[1mhello\033[0m"
///
/// parse_rich_markup("[red]error[/red]", True)
/// # Returns: "\033[31merror\033[0m"
///
/// parse_rich_markup("<bold, cyan>text</>", True)
/// # Returns: "\033[1;36mtext\033[0m"
/// ```
#[pyfunction]
fn parse_rich_markup(text: &str, colorize: bool) -> String {
    color::parse_rich_markup(text, colorize)
}

// The module is named `_logly` (matching the Python package layout), so the
// initializer itself must be underscore-prefixed; the lint's concern about
// calling underscore-named helpers does not apply to a PyO3 module symbol.
#[allow(clippy::used_underscore_items)]
#[pymodule(gil_used = false)]
fn _logly(_py: Python<'_>, module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<PyLogger>()?;
    module.add_class::<PyHttpJsonSink>()?;
    module.add_class::<PyBatchHttpJsonSink>()?;
    module.add_class::<PyTcpSink>()?;
    module.add_class::<PyUdpSink>()?;
    module.add_class::<PySyslogSink>()?;
    module.add_function(wrap_pyfunction!(register_custom_level, module)?)?;
    module.add_function(wrap_pyfunction!(inspect_level, module)?)?;
    module.add_function(wrap_pyfunction!(list_levels, module)?)?;
    module.add_function(wrap_pyfunction!(unsupported, module)?)?;
    module.add_function(wrap_pyfunction!(parse_rotation_str, module)?)?;
    module.add_function(wrap_pyfunction!(parse_retention_str, module)?)?;
    module.add_function(wrap_pyfunction!(parse_compression_str, module)?)?;
    module.add_function(wrap_pyfunction!(resolve_level_name, module)?)?;
    module.add_function(wrap_pyfunction!(format_exception_text, module)?)?;
    module.add_function(wrap_pyfunction!(render_message, module)?)?;
    module.add_function(wrap_pyfunction!(strip_rich_tags, module)?)?;
    module.add_function(wrap_pyfunction!(parse_rich_markup, module)?)?;
    module.add_function(wrap_pyfunction!(paint_themed, module)?)?;
    module.add_function(wrap_pyfunction!(colorize, module)?)?;
    module.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
