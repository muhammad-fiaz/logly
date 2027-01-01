//! Pure Rust logger engine.
//!
//! The central dispatch engine that owns the sink registry, dispatches
//! [`LogRecord`] instances to every registered sink, and manages
//! enable/disable state per logger name.
//!
//! # Architecture
//!
//! ```text
//!  User code → log() → LoggerEngine → [Sink₁, Sink₂, …]
//! ```
//!
//! - **Sink registration**: Sinks are added via [`LoggerEngine::add_sink`]
//!   and returned a unique [`SinkId`] for later removal.
//! - **Dispatch**: Each record is sent to *every* registered sink. Sinks
//!   are responsible for their own level filtering.
//! - **Enable/disable**: Logger names can be disabled to suppress all
//!   output without removing sinks.
//!
//! # Examples
//!
//! ```rust,no_run
//! use core::LoggerEngine;
//!
//! let mut engine = LoggerEngine::new();
//! // engine.add_sink(sink);
//! engine.log("myapp", "INFO", "application started").unwrap();
//! ```

#![deny(missing_docs)]
#![forbid(unsafe_code)]
#![warn(clippy::all)]
#![warn(clippy::pedantic)]

use error::{LoglyError, LoglyResult};
use levels::{LogLevel, level};
use record::LogRecord;
use sink::Sink;
use std::collections::{BTreeSet, HashMap};
use std::sync::Arc;

/// Unique identifier for a registered sink.
///
/// Returned by [`LoggerEngine::add_sink`] and used to remove sinks via
/// [`LoggerEngine::remove_sink`].
pub type SinkId = u64;

/// Removed sinks paired with the superseded snapshot cache.
///
/// Returned by [`LoggerEngine::take_sinks`] so callers can drop both outside
/// any engine lock.
pub type RemovedSinks = (Vec<Arc<dyn Sink>>, Arc<[Arc<dyn Sink>]>);

/// The central dispatch engine for the logging system.
///
/// `LoggerEngine` owns a registry of sinks and dispatches every log record
/// to all of them. It also tracks which logger names are disabled, allowing
/// fine-grained control over output.
///
/// # Thread Safety
///
/// `LoggerEngine` is not `Sync` — it is designed to be used from a single
/// thread or wrapped in a `Mutex` for multi-threaded access.
pub struct LoggerEngine {
    sinks: HashMap<SinkId, Arc<dyn Sink>>,
    cached_sinks: Arc<[Arc<dyn Sink>]>,
    next_sink_id: SinkId,
    disabled: BTreeSet<String>,
}

impl Default for LoggerEngine {
    fn default() -> Self {
        Self::new()
    }
}

impl LoggerEngine {
    /// Creates a new, empty logger engine with no registered sinks.
    #[must_use]
    pub fn new() -> Self {
        Self {
            sinks: HashMap::new(),
            cached_sinks: Arc::from([]),
            next_sink_id: 1,
            disabled: BTreeSet::new(),
        }
    }

    fn rebuild_sink_cache(&mut self) {
        self.cached_sinks = self.sinks.values().cloned().collect::<Vec<_>>().into();
    }

    /// Registers a sink and returns its unique identifier.
    ///
    /// The sink receives every log record dispatched through this engine.
    ///
    /// # Arguments
    ///
    /// * `sink` — The sink to register, wrapped in an `Arc`.
    ///
    /// # Returns
    ///
    /// A [`SinkId`] that can be used to remove the sink later.
    pub fn add_sink(&mut self, sink: Arc<dyn Sink>) -> SinkId {
        let sink_id = self.next_sink_id;
        self.next_sink_id = self.next_sink_id.saturating_add(1);
        self.sinks.insert(sink_id, sink);
        self.rebuild_sink_cache();
        sink_id
    }

    /// Removes a specific sink or all sinks and returns both the removed sinks
    /// and the superseded cache snapshot so callers can drop them outside any
    /// engine lock (avoiding deadlocks if a dropped background worker calls back
    /// into the logger during shutdown).
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Sink`] if `sink_id` does not match any
    /// registered sink.
    pub fn take_sinks(&mut self, sink_id: Option<SinkId>) -> LoglyResult<RemovedSinks> {
        let removed = if let Some(sink_id) = sink_id {
            let sink = self
                .sinks
                .remove(&sink_id)
                .ok_or_else(|| LoglyError::Sink(format!("unknown sink id: {sink_id}")))?;
            vec![sink]
        } else {
            self.sinks.drain().map(|(_, sink)| sink).collect()
        };
        let next_cache: Arc<[Arc<dyn Sink>]> =
            self.sinks.values().cloned().collect::<Vec<_>>().into();
        let old_cache = std::mem::replace(&mut self.cached_sinks, next_cache);
        Ok((removed, old_cache))
    }

    /// Removes a specific sink or all sinks.
    ///
    /// # Arguments
    ///
    /// * `sink_id` — The sink to remove, or `None` to remove all sinks.
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Sink`] if `sink_id` does not match any
    /// registered sink.
    pub fn remove_sink(&mut self, sink_id: Option<SinkId>) -> LoglyResult<()> {
        let _ = self.take_sinks(sink_id)?;
        Ok(())
    }

    /// Enables log emission for the given logger name.
    ///
    /// If the name was previously disabled via [`disable`](Self::disable),
    /// it is re-enabled.
    ///
    /// # Arguments
    ///
    /// * `name` — The logger name to enable.
    pub fn enable(&mut self, name: &str) {
        self.disabled.remove(name);
    }

    /// Disables log emission for the given logger name.
    ///
    /// When disabled, [`log`](Self::log) calls for this name are silently
    /// ignored (no sinks are invoked).
    ///
    /// # Arguments
    ///
    /// * `name` — The logger name to disable.
    pub fn disable(&mut self, name: &str) {
        self.disabled.insert(name.to_owned());
    }

    /// Returns `true` if the given logger name is disabled.
    #[must_use]
    pub fn is_disabled(&self, name: &str) -> bool {
        self.disabled.contains(name)
    }

    /// Returns the number of currently registered sinks.
    #[must_use]
    pub fn sink_count(&self) -> usize {
        self.sinks.len()
    }

    /// Returns dropped-record count for one sink or summed across all sinks.
    #[must_use]
    pub fn dropped_count(&self, sink_id: Option<SinkId>) -> u64 {
        if let Some(id) = sink_id {
            self.sinks.get(&id).map_or(0, |s| s.dropped_count())
        } else {
            self.sinks.values().map(|s| s.dropped_count()).sum()
        }
    }

    /// Delivers one record to an explicit sink snapshot without blocking on
    /// backpressure waits.
    ///
    /// # Errors
    ///
    /// Returns the first [`LoglyError`] reported by any sink, if any.
    pub fn deliver_nonblocking(sinks: &[Arc<dyn Sink>], record: &LogRecord) -> LoglyResult<()> {
        let mut first_error: Option<LoglyError> = None;
        for sink in sinks {
            if let Err(error) = sink.handle_nonblocking(record) {
                first_error.get_or_insert(error);
            }
        }
        if let Some(error) = first_error {
            return Err(error);
        }
        Ok(())
    }

    /// Logs a message at the specified level for the given logger name.
    ///
    /// If the logger name is disabled, this is a no-op. Otherwise, a
    /// [`LogRecord`] is built and dispatched to all registered sinks.
    ///
    /// # Arguments
    ///
    /// * `name` — The logger name (e.g., `"myapp"`).
    /// * `level_name` — The level string (e.g., `"INFO"`, `"ERROR"`).
    /// * `message` — The log message.
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError`] if the level name is unknown or a sink
    /// fails to handle the record.
    pub fn log(&self, name: &str, level_name: &str, message: &str) -> LoglyResult<()> {
        if self.disabled.contains(name) {
            return Ok(());
        }
        let record = LogRecord::builder(level(level_name)?, message)
            .name(name)
            .build();
        self.dispatch(&record)
    }

    /// Returns a snapshot of the currently registered sinks.
    ///
    /// Each entry holds an `Arc`, so a sink removed concurrently stays alive
    /// until the in-flight dispatch or flush finishes. Snapshot first, then
    /// call [`deliver`](Self::deliver)/[`flush_all`](Self::flush_all) without
    /// holding any engine lock across slow sink I/O.
    #[must_use]
    pub fn sink_snapshot(&self) -> Arc<[Arc<dyn Sink>]> {
        Arc::clone(&self.cached_sinks)
    }

    /// Dispatches a pre-built [`LogRecord`] to all registered sinks.
    ///
    /// Each sink's [`Sink::handle`] method is called with the record.
    /// Sinks are responsible for their own level filtering.
    ///
    /// Every sink is attempted even if an earlier sink fails, so one broken
    /// destination (e.g. a full disk) cannot silently suppress the remaining
    /// sinks. If several sinks fail, the first error is returned.
    ///
    /// # Arguments
    ///
    /// * `record` — The log record to dispatch.
    ///
    /// # Errors
    ///
    /// Returns the first [`LoglyError`] reported by any sink, if any.
    pub fn dispatch(&self, record: &LogRecord) -> LoglyResult<()> {
        Self::deliver(&self.sink_snapshot(), record)
    }

    /// Delivers one record to an explicit sink snapshot.
    ///
    /// Same attempt-all/first-error policy as [`dispatch`](Self::dispatch),
    /// but operates on a caller-provided snapshot so no engine lock is held
    /// while sinks perform blocking I/O or invoke callbacks.
    ///
    /// # Arguments
    ///
    /// * `sinks` — Snapshot previously taken via
    ///   [`sink_snapshot`](Self::sink_snapshot).
    /// * `record` — The log record to dispatch.
    ///
    /// # Errors
    ///
    /// Returns the first [`LoglyError`] reported by any sink, if any.
    pub fn deliver(sinks: &[Arc<dyn Sink>], record: &LogRecord) -> LoglyResult<()> {
        let mut first_error: Option<LoglyError> = None;
        for sink in sinks {
            if let Err(error) = sink.handle(record) {
                first_error.get_or_insert(error);
            }
        }
        if let Some(error) = first_error {
            return Err(error);
        }
        Ok(())
    }

    /// Flushes all registered sinks.
    ///
    /// Ensures any buffered data is written to the underlying destination.
    /// Every sink is flushed even if an earlier sink fails; the first error
    /// is returned.
    ///
    /// # Errors
    ///
    /// Returns the first [`LoglyError`] reported by any sink, if any.
    pub fn complete(&self) -> LoglyResult<()> {
        Self::flush_all(&self.sink_snapshot())
    }

    /// Flushes an explicit sink snapshot.
    ///
    /// Same attempt-all/first-error policy as [`complete`](Self::complete),
    /// but operates on a caller-provided snapshot so no engine lock is held
    /// while sinks flush blocking destinations.
    ///
    /// # Arguments
    ///
    /// * `sinks` — Snapshot previously taken via
    ///   [`sink_snapshot`](Self::sink_snapshot).
    ///
    /// # Errors
    ///
    /// Returns the first [`LoglyError`] reported by any sink, if any.
    pub fn flush_all(sinks: &[Arc<dyn Sink>]) -> LoglyResult<()> {
        let mut first_error: Option<LoglyError> = None;
        for sink in sinks {
            if let Err(error) = sink.flush() {
                first_error.get_or_insert(error);
            }
        }
        if let Some(error) = first_error {
            return Err(error);
        }
        Ok(())
    }

    /// Resolves a level name to its numeric [`LogLevel`].
    ///
    /// # Arguments
    ///
    /// * `level_name` — The level string (e.g., `"INFO"`, `"DEBUG"`).
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError`] if the level name is not recognized.
    pub fn resolve_level(&self, level_name: &str) -> LoglyResult<LogLevel> {
        level(level_name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use filter::LevelFilter;
    use format::TemplateFormatter;
    use sink::ConsoleSink;
    use sink::Stream;

    #[test]
    fn empty_logger_accepts_messages() {
        let logger = LoggerEngine::new();
        logger.log("tests", "INFO", "hello").unwrap();
    }

    #[test]
    fn add_and_remove_sink() {
        let mut logger = LoggerEngine::new();
        let sink = Arc::new(ConsoleSink::new(
            Stream::Stderr,
            Box::new(TemplateFormatter::default()),
            Box::new(LevelFilter::new(LogLevel::new("INFO", 20, None))),
            false,
        ));
        let id = logger.add_sink(sink);
        assert_eq!(logger.sink_count(), 1);
        logger.remove_sink(Some(id)).unwrap();
        assert_eq!(logger.sink_count(), 0);
    }

    #[test]
    fn remove_all_sinks() {
        let mut logger = LoggerEngine::new();
        let sink1 = Arc::new(ConsoleSink::new(
            Stream::Stderr,
            Box::new(TemplateFormatter::default()),
            Box::new(LevelFilter::new(LogLevel::new("INFO", 20, None))),
            false,
        ));
        let sink2 = Arc::new(ConsoleSink::new(
            Stream::Stdout,
            Box::new(TemplateFormatter::default()),
            Box::new(LevelFilter::new(LogLevel::new("INFO", 20, None))),
            false,
        ));
        logger.add_sink(sink1);
        logger.add_sink(sink2);
        assert_eq!(logger.sink_count(), 2);
        logger.remove_sink(None).unwrap();
        assert_eq!(logger.sink_count(), 0);
    }

    #[test]
    fn disable_and_enable() {
        let mut logger = LoggerEngine::new();
        logger.disable("myapp");
        assert!(logger.is_disabled("myapp"));
        logger.enable("myapp");
        assert!(!logger.is_disabled("myapp"));
    }

    #[test]
    fn disabled_logger_skips_dispatch() {
        let mut logger = LoggerEngine::new();
        logger.disable("myapp");
        // Should succeed without error, just skip
        logger.log("myapp", "INFO", "skipped").unwrap();
    }

    #[test]
    fn resolve_level_works() {
        let logger = LoggerEngine::new();
        let info = logger.resolve_level("INFO").unwrap();
        assert_eq!(info.priority(), 20);
    }

    #[test]
    fn remove_nonexistent_sink_errors() {
        let mut logger = LoggerEngine::new();
        assert!(logger.remove_sink(Some(999)).is_err());
    }

    #[test]
    fn dispatch_continues_past_failing_sink() {
        use error::LoglyError;
        use std::sync::atomic::{AtomicUsize, Ordering};

        struct FailSink;
        impl sink::Sink for FailSink {
            fn handle(&self, _record: &record::LogRecord) -> error::LoglyResult<()> {
                Err(LoglyError::Sink("boom".to_owned()))
            }
        }

        struct CountSink {
            count: Arc<AtomicUsize>,
        }
        impl sink::Sink for CountSink {
            fn handle(&self, _record: &record::LogRecord) -> error::LoglyResult<()> {
                self.count.fetch_add(1, Ordering::SeqCst);
                Ok(())
            }
        }

        let mut engine = LoggerEngine::new();
        engine.add_sink(Arc::new(FailSink));
        let count = Arc::new(AtomicUsize::new(0));
        engine.add_sink(Arc::new(CountSink {
            count: Arc::clone(&count),
        }));
        let result = engine.log("tests", "INFO", "hello");
        assert!(result.is_err());
        assert_eq!(count.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn complete_flushes_all() {
        let mut logger = LoggerEngine::new();
        let sink = Arc::new(ConsoleSink::new(
            Stream::Stderr,
            Box::new(TemplateFormatter::default()),
            Box::new(LevelFilter::new(LogLevel::new("INFO", 20, None))),
            false,
        ));
        logger.add_sink(sink);
        logger.complete().unwrap();
    }
}
