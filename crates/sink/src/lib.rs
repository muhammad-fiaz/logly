//! Sink trait and built-in sink implementations.
//!
//! Provides the core [`Sink`] trait, console sinks (stdout/stderr), file sinks,
//! background-worker sinks, callback sinks, and custom writer sinks.
//!
//! # Sink Types
//!
//! - [`ConsoleSink`]: Writes to stdout or stderr
//! - [`FileSink`]: Appends to a file with rotation and retention support
//! - [`EnqueueSink`]: Wraps any sink with a background worker thread
//! - [`CallbackSink`]: Invokes a closure for each record
//! - [`CustomSink`]: Delegates to a [`CustomWriter`] trait object
//!
//! # Lifecycle
//!
//! 1. Records arrive via [`Sink::handle`]
//! 2. The sink applies its filter; rejected records are silently dropped
//! 3. The sink formats the record using its formatter
//! 4. The formatted line is written to the destination
//! 5. Buffers are flushed via [`Sink::flush`]
//! 6. Resources are released via [`Sink::close`]

#![deny(missing_docs)]
#![forbid(unsafe_code)]
#![warn(clippy::all)]
#![warn(clippy::pedantic)]

pub use concurrency::Backpressure;
use error::{LoglyError, LoglyResult};
use filter::Filter;
use format::Formatter;
use record::LogRecord;
use std::fs::{File, OpenOptions};
use std::io::{Write, stderr, stdout};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

/// Lifecycle and record handling contract for all sinks.
///
/// Every sink must implement at least [`handle`](Sink::handle). The default
/// implementations of [`flush`](Sink::flush) and [`close`](Sink::close) are
/// no-ops; override them if the sink buffers data or holds resources.
///
/// # Implementors
///
/// - [`ConsoleSink`]
/// - [`FileSink`]
/// - [`EnqueueSink`]
/// - [`CallbackSink`]
/// - [`CustomSink`]
pub trait Sink: Send + Sync {
    /// Handles one accepted log record.
    ///
    /// The sink should apply its filter, format the record, and write the
    /// output to its destination.
    ///
    /// # Errors
    ///
    /// Returns an error when writing or formatting fails.
    fn handle(&self, record: &LogRecord) -> LoglyResult<()>;

    /// Handles a batch of accepted log records in order.
    ///
    /// Override this when acquiring a shared resource (such as the Python GIL)
    /// once per batch avoids per-record synchronization overhead.
    ///
    /// # Errors
    ///
    /// Returns an error when writing or formatting fails.
    fn handle_batch(&self, records: &[LogRecord]) -> LoglyResult<()> {
        for record in records {
            self.handle(record)?;
        }
        Ok(())
    }

    /// Returns `true` when [`handle`](Self::handle) never blocks on I/O,
    /// mutexes held by Python callbacks, or backpressure waits.
    fn is_nonblocking(&self) -> bool {
        false
    }

    /// Handles one record without blocking on backpressure waits (falling
    /// back to dropping newest when a blocking queue is full).
    ///
    /// # Errors
    ///
    /// Returns an error when writing, formatting, or enqueueing fails.
    fn handle_nonblocking(&self, record: &LogRecord) -> LoglyResult<()> {
        self.handle(record)
    }

    /// Returns the number of records dropped by this sink due to overflow.
    fn dropped_count(&self) -> u64 {
        0
    }

    /// Flushes buffered data.
    ///
    /// Override this if the sink buffers writes (e.g., file or network sinks).
    ///
    /// # Errors
    ///
    /// Returns an error when flushing fails.
    fn flush(&self) -> LoglyResult<()> {
        Ok(())
    }

    /// Closes the sink and releases resources.
    ///
    /// The default implementation calls [`flush`](Sink::flush). Override
    /// this to perform additional cleanup (e.g., closing file handles).
    ///
    /// # Errors
    ///
    /// Returns an error when closing fails.
    fn close(&self) -> LoglyResult<()> {
        self.flush()
    }
}

/// Standard stream selection for console output.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Stream {
    /// Write records to standard output.
    Stdout,
    /// Write records to standard error.
    Stderr,
}

/// Console sink for standard output or error.
///
/// Renders records using the configured formatter and optionally applies
/// ANSI colorization.
///
/// # Examples
///
/// ```rust,no_run
/// use sink::{ConsoleSink, Stream};
/// use format::TemplateFormatter;
/// use filter::LevelFilter;
/// use levels::LogLevel;
///
/// let sink = ConsoleSink::new(
///     Stream::Stdout,
///     Box::new(TemplateFormatter::new("{level} | {message}")),
///     Box::new(LevelFilter::new(LogLevel::new("INFO", 20, None))),
///     true,
/// );
/// ```
pub struct ConsoleSink {
    stream: Stream,
    formatter: Box<dyn Formatter>,
    filter: Box<dyn Filter>,
    colorize: bool,
}

impl ConsoleSink {
    /// Creates a console sink.
    ///
    /// # Arguments
    ///
    /// * `stream` - Target stream (stdout or stderr)
    /// * `formatter` - Formatter for rendering records
    /// * `filter` - Filter for accepting/rejecting records
    /// * `colorize` - Whether to apply ANSI color codes
    #[must_use]
    pub fn new(
        stream: Stream,
        formatter: Box<dyn Formatter>,
        filter: Box<dyn Filter>,
        colorize: bool,
    ) -> Self {
        Self {
            stream,
            formatter,
            filter,
            colorize,
        }
    }
}

impl Sink for ConsoleSink {
    fn handle(&self, record: &LogRecord) -> LoglyResult<()> {
        if !self.filter.accept(record) {
            return Ok(());
        }
        let line = self.formatter.format_styled(record, self.colorize)?;
        match self.stream {
            Stream::Stdout => writeln!(stdout(), "{line}")?,
            Stream::Stderr => writeln!(stderr(), "{line}")?,
        }
        Ok(())
    }
}

/// Custom rotation condition for file sinks.
///
/// Receives the sink path and the current file size in bytes after a record
/// is written. Returning `true` triggers a rotation. Checked only when the
/// configured [`rotate::RotationPolicy`] does not already trigger.
pub type RotationCheck = Arc<dyn Fn(&Path, u64) -> LoglyResult<bool> + Send + Sync>;

/// Custom rotated-file naming function for file sinks.
///
/// Receives the default rotated path and returns the destination path for
/// the rotated file. Returning an invalid result (empty, not a path, or a
/// path that already exists) falls back to the default so a misbehaving
/// namer can never overwrite an existing file.
pub type RotatedPathNamer = Arc<dyn Fn(&Path) -> PathBuf + Send + Sync>;

/// File sink that appends formatted records to a path.
///
/// Supports file rotation (by size, time, schedule, or custom condition),
/// retention policies, compression of rotated files, and lazy file opening
/// (delay mode).
///
/// # Rotation
///
/// When rotation triggers, the current file is renamed and a new file is
/// opened. The rotated file may be compressed based on the configured codec.
/// A custom rotated-file naming function can be installed with
/// [`FileSink::with_namer`].
///
/// # Watch Mode
///
/// When `watch` is `true`, the sink detects if the log file has been deleted
/// (e.g., by an external log rotation tool) and re-opens it automatically.
pub struct FileSink {
    path: PathBuf,
    file: Mutex<Option<File>>,
    /// Tracked byte size of the currently open file, avoiding per-write
    /// `path.exists()` + `path.metadata()` syscalls under size rotation.
    written_bytes: std::sync::atomic::AtomicU64,
    formatter: Box<dyn Formatter>,
    filter: Box<dyn Filter>,
    append: bool,
    rotation: rotate::RotationPolicy,
    rotation_check: Option<RotationCheck>,
    retention: config::RetentionPolicy,
    compression: compress::CompressionCodec,
    namer: Option<RotatedPathNamer>,
    /// Rotated artifacts produced by this sink. Tracked so retention can
    /// prune files whose names a custom namer changed beyond recognition.
    managed: Mutex<Vec<PathBuf>>,
    #[expect(
        dead_code,
        reason = "delay is a user-facing config option stored for future use"
    )]
    delay: bool,
    watch: bool,
}

impl FileSink {
    /// Opens a file sink.
    ///
    /// Creates the parent directory if it doesn't exist. When `delay` is `true`,
    /// the file is not opened until the first record is written.
    ///
    /// # Arguments
    ///
    /// * `path` - Path to the log file
    /// * `formatter` - Formatter for rendering records
    /// * `filter` - Filter for accepting/rejecting records
    /// * `append` - Whether to append to existing files
    /// * `rotation` - Rotation policy
    /// * `rotation_check` - Optional custom rotation condition, consulted
    ///   when `rotation` does not trigger
    /// * `retention` - Retention policy for rotated files
    /// * `compression` - Compression codec for rotated files
    /// * `delay` - Defer file opening until first write
    /// * `watch` - Re-open file if deleted externally
    ///
    /// # Errors
    ///
    /// Returns an error when the file cannot be opened or the directory
    /// cannot be created.
    #[allow(clippy::too_many_arguments)]
    pub fn open(
        path: impl AsRef<Path>,
        formatter: Box<dyn Formatter>,
        filter: Box<dyn Filter>,
        append: bool,
        rotation: rotate::RotationPolicy,
        rotation_check: Option<RotationCheck>,
        retention: config::RetentionPolicy,
        compression: compress::CompressionCodec,
        delay: bool,
        watch: bool,
    ) -> LoglyResult<Self> {
        let path = path.as_ref().to_path_buf();
        let (file, initial_size) = if delay {
            (None, 0)
        } else {
            if let Some(parent) = path.parent()
                && !parent.as_os_str().is_empty()
            {
                std::fs::create_dir_all(parent)?;
            }
            let f = OpenOptions::new()
                .create(true)
                .write(true)
                .append(append)
                .truncate(!append)
                .open(&path)?;
            let sz = f.metadata().map_or(0, |m| m.len());
            (Some(f), sz)
        };
        Ok(Self {
            path,
            file: Mutex::new(file),
            written_bytes: std::sync::atomic::AtomicU64::new(initial_size),
            formatter,
            filter,
            append,
            rotation,
            rotation_check,
            retention,
            compression,
            namer: None,
            managed: Mutex::new(Vec::new()),
            delay,
            watch,
        })
    }

    /// Sets a custom rotated-file naming function.
    ///
    /// The namer receives the default rotated path and returns the
    /// destination path for the rotated file. If the namer is set, it
    /// replaces the default naming when a rotation occurs.
    #[must_use]
    pub fn with_namer(mut self, namer: RotatedPathNamer) -> Self {
        self.namer = Some(namer);
        self
    }

    /// Evaluates whether the sink should rotate after writing `line_bytes`.
    fn should_rotate(&self, current_size: u64, line_bytes: usize) -> LoglyResult<bool> {
        let mut rotate = match &self.rotation {
            rotate::RotationPolicy::Never => false,
            rotate::RotationPolicy::SizeBytes(max_bytes) => {
                current_size.saturating_add(line_bytes as u64) > *max_bytes
            }
            policy => matches!(
                rotate::check_rotation(&self.path, policy, line_bytes)?,
                rotate::RotationAction::RotateTo(_)
            ),
        };
        if !rotate && let Some(check) = &self.rotation_check {
            rotate = check(&self.path, current_size)?;
        }
        Ok(rotate)
    }

    fn resolve_rotated_path(&self, default_rotated: PathBuf) -> PathBuf {
        let Some(namer) = &self.namer else {
            return default_rotated;
        };
        let is_valid_dest = |candidate: &Path| {
            if candidate.as_os_str().is_empty() || candidate.exists() {
                return false;
            }
            let compressed_collision = compress::CompressionCodec::extension(&self.compression)
                .is_some_and(|ext| {
                    let sibling = if let Some(cur) = candidate.extension().filter(|e| !e.is_empty())
                    {
                        candidate.with_extension(format!("{}.{}", cur.to_string_lossy(), ext))
                    } else {
                        let mut os = candidate.as_os_str().to_owned();
                        os.push(".");
                        os.push(ext);
                        PathBuf::from(os)
                    };
                    sibling.exists()
                });
            !compressed_collision
        };

        let first = namer(&default_rotated);
        if is_valid_dest(&first) {
            return first;
        }
        for idx in 1..=64_u32 {
            let mut os = default_rotated.as_os_str().to_owned();
            os.push(format!(".{idx}"));
            let next = namer(&PathBuf::from(os));
            if next == first {
                // Constant/non-varying namer: fall back immediately.
                break;
            }
            if is_valid_dest(&next) {
                return next;
            }
        }
        default_rotated
    }

    /// Renames the current file, reopens the sink, and applies compression
    /// and retention to the rotated artifact.
    ///
    /// The caller must have dropped the previously open file handle and
    /// hold the sink's file lock for the whole operation so concurrent
    /// rotations cannot interleave.
    fn rotate(&self, guard: &mut std::sync::MutexGuard<'_, Option<File>>) -> LoglyResult<()> {
        if let Some(f) = guard.take() {
            drop(f);
        }
        // Reserve the compressed sibling name so rapid successive
        // rotations sharing one timestamp cannot overwrite each
        // other's archives once the rotated file is compressed and
        // removed. Compress the path rotation actually created rather
        // than the separately generated guess from `check_rotation`.
        let reserved: Vec<&str> = compress::CompressionCodec::extension(&self.compression)
            .map_or_else(Vec::new, |ext| vec![ext]);
        // Default destination, then let a custom namer override it.
        // A namer that returns an invalid or already-existing path
        // falls back to the default so existing files are never
        // overwritten.
        let default_rotated = rotate::generate_rotated_path_reserving(&self.path, &reserved);
        let rotated = self.resolve_rotated_path(default_rotated);
        if self.path.exists() {
            if let Some(parent) = rotated.parent()
                && !parent.as_os_str().is_empty()
            {
                std::fs::create_dir_all(parent)?;
            }
            std::fs::rename(&self.path, &rotated)?;
        }
        let f = OpenOptions::new()
            .create(true)
            .write(true)
            .append(self.append)
            .truncate(!self.append)
            .open(&self.path)?;
        self.written_bytes.store(
            f.metadata().map_or(0, |m| m.len()),
            std::sync::atomic::Ordering::Relaxed,
        );
        **guard = Some(f);

        let mut artifact = rotated;
        if self.compression != compress::CompressionCodec::None {
            match compress::compress_file(&artifact, &self.compression) {
                Ok(compressed) if compressed != artifact => {
                    let _ = std::fs::remove_file(&artifact);
                    artifact = compressed;
                }
                Ok(_) => {}
                Err(error) => {
                    eprintln!(
                        "logly: failed to compress rotated file {}: {error}",
                        artifact.display()
                    );
                }
            }
        }

        let keep_count = self.retention.count;
        let max_age_secs = self.retention.seconds;
        if keep_count.is_some() || max_age_secs.is_some() {
            // Remember the artifact so retention can prune it even when
            // a custom namer produced a name the directory scan does
            // not recognize. Entries for files already deleted are
            // dropped to keep the list bounded.
            let managed = {
                let mut managed = self.managed.lock().map_err(|_| {
                    LoglyError::Sink("managed files lock is unavailable".to_owned())
                })?;
                managed.retain(|path| path.exists());
                managed.push(artifact);
                managed.clone()
            };
            let dir = self.path.parent().unwrap_or_else(|| Path::new("."));
            let base_name = self.path.file_name().and_then(|n| n.to_str()).unwrap_or("");
            let _ = compress::cleanup_old_archives_with(
                dir,
                base_name,
                &managed,
                keep_count,
                max_age_secs,
            );
        }
        Ok(())
    }
}

impl Sink for FileSink {
    fn handle(&self, record: &LogRecord) -> LoglyResult<()> {
        if !self.filter.accept(record) {
            return Ok(());
        }
        let line = self.formatter.format_styled(record, false)?;
        let line_bytes = line.len() + 1; // plus newline

        let mut guard = self
            .file
            .lock()
            .map_err(|_| LoglyError::Sink("file sink lock is unavailable".to_owned()))?;

        if self.watch
            && !self.path.exists()
            && let Some(f) = guard.take()
        {
            drop(f);
        }

        if guard.is_none() {
            if let Some(parent) = self.path.parent()
                && !parent.as_os_str().is_empty()
            {
                std::fs::create_dir_all(parent)?;
            }
            let f = OpenOptions::new()
                .create(true)
                .write(true)
                .append(self.append)
                .truncate(!self.append)
                .open(&self.path)?;
            self.written_bytes.store(
                f.metadata().map_or(0, |m| m.len()),
                std::sync::atomic::Ordering::Relaxed,
            );
            *guard = Some(f);
        }

        // Write the line first so rotation archives contain the triggering data.
        // Flush errors are propagated: a failed flush means the record may
        // not reach disk, and the caller must be able to observe that.
        let mut current_size = self
            .written_bytes
            .load(std::sync::atomic::Ordering::Relaxed);
        if let Some(ref mut f) = *guard {
            writeln!(f, "{line}")?;
            f.flush()?;
            current_size = current_size.saturating_add(line_bytes as u64);
            self.written_bytes
                .store(current_size, std::sync::atomic::Ordering::Relaxed);
        }

        // Check rotation after writing. Size-based rotation compares the
        // tracked file size directly to avoid path-lookup syscalls and a
        // discarded path allocation on every write.
        if self.should_rotate(current_size, line_bytes)? {
            self.rotate(&mut guard)?;
        }

        Ok(())
    }

    fn flush(&self) -> LoglyResult<()> {
        let mut guard = self
            .file
            .lock()
            .map_err(|_| LoglyError::Sink("file sink lock is unavailable".to_owned()))?;
        if let Some(ref mut f) = *guard {
            f.flush()?;
        }
        Ok(())
    }
}

/// Sink wrapper that processes logs on a background worker thread.
///
/// Wraps any [`Sink`] and dispatches records via a bounded channel. The
/// worker thread processes records asynchronously, reducing latency for
/// the calling thread.
///
/// # Backpressure
///
/// Uses drop-newest backpressure: when the queue is full, new records
/// are dropped rather than blocking the caller. The drop is reported to
/// the caller as a [`LoglyError::Concurrency`] error; other sinks still
/// receive the record because dispatch continues past sink errors.
pub struct EnqueueSink {
    inner: Arc<dyn Sink>,
    backpressure: concurrency::Backpressure,
    worker: concurrency::BackgroundWorker<LogRecord>,
}

impl EnqueueSink {
    /// Wraps a sink in an enqueue background worker with default capacity
    /// (1000) and `DropNewest` backpressure.
    #[must_use]
    pub fn new(inner: Arc<dyn Sink>) -> Self {
        Self::with_options(inner, 1000, concurrency::Backpressure::DropNewest)
    }

    /// Wraps a sink in an enqueue background worker with explicit capacity
    /// and overflow policy.
    #[must_use]
    pub fn with_options(
        inner: Arc<dyn Sink>,
        capacity: usize,
        backpressure: concurrency::Backpressure,
    ) -> Self {
        let inner_clone = Arc::clone(&inner);
        let worker = concurrency::BackgroundWorker::new_batched(
            capacity.max(1),
            backpressure,
            64,
            move |batch: &mut Vec<LogRecord>| {
                let _ = inner_clone.handle_batch(batch);
            },
        );
        Self {
            inner,
            backpressure,
            worker,
        }
    }
}

impl Sink for EnqueueSink {
    fn handle(&self, record: &LogRecord) -> LoglyResult<()> {
        self.worker.send(record.clone())
    }

    fn handle_nonblocking(&self, record: &LogRecord) -> LoglyResult<()> {
        self.worker.send_nonblocking(record.clone())
    }

    fn dropped_count(&self) -> u64 {
        self.worker.dropped_count()
    }

    fn is_nonblocking(&self) -> bool {
        self.backpressure != concurrency::Backpressure::Block
    }

    fn flush(&self) -> LoglyResult<()> {
        self.worker.wait_empty();
        self.inner.flush()
    }

    fn close(&self) -> LoglyResult<()> {
        self.flush()?;
        self.inner.close()
    }
}

/// A generic callback sink that invokes a function for each record.
///
/// The callback receives the formatted string (after filtering). This is
/// useful for integrating with external logging systems or custom output
/// destinations.
///
/// # Examples
///
/// ```rust
/// use sink::CallbackSink;
/// use format::TemplateFormatter;
/// use filter::LevelFilter;
/// use levels::LogLevel;
/// use std::sync::Arc;
/// use std::sync::atomic::{AtomicUsize, Ordering};
///
/// let counter = Arc::new(AtomicUsize::new(0));
/// let counter_clone = Arc::clone(&counter);
///
/// let sink = CallbackSink::new(
///     Box::new(move |_line: &str| {
///         counter_clone.fetch_add(1, Ordering::SeqCst);
///     }),
///     Box::new(TemplateFormatter::new("{level} | {message}")),
///     Box::new(LevelFilter::new(LogLevel::new("INFO", 20, None))),
/// );
/// ```
pub struct CallbackSink {
    callback: Box<dyn Fn(&str) + Send + Sync>,
    formatter: Box<dyn Formatter>,
    filter: Box<dyn Filter>,
}

impl CallbackSink {
    /// Creates a callback sink.
    ///
    /// # Arguments
    ///
    /// * `callback` - Function called with each formatted log line
    /// * `formatter` - Formatter for rendering records
    /// * `filter` - Filter for accepting/rejecting records
    #[must_use]
    pub fn new(
        callback: Box<dyn Fn(&str) + Send + Sync>,
        formatter: Box<dyn Formatter>,
        filter: Box<dyn Filter>,
    ) -> Self {
        Self {
            callback,
            formatter,
            filter,
        }
    }
}

impl Sink for CallbackSink {
    fn handle(&self, record: &LogRecord) -> LoglyResult<()> {
        if !self.filter.accept(record) {
            return Ok(());
        }
        let line = self.formatter.format(record)?;
        (self.callback)(&line);
        Ok(())
    }
}

/// A custom sink that wraps a Rust trait object implementing [`CustomWriter`].
///
/// Delegates formatting and filtering to the standard pipeline, then passes
/// the formatted line to the writer. This is the primary extension point
/// for adding new output destinations.
pub struct CustomSink {
    writer: Arc<dyn CustomWriter>,
    formatter: Box<dyn Formatter>,
    filter: Box<dyn Filter>,
}

/// Trait for custom sink writers.
///
/// Implement this trait to create a custom output destination. The
/// [`CustomSink`] handles filtering and formatting; the writer only
/// needs to handle the final output.
///
/// # Implementors
///
/// Any struct that implements `write_line` and optionally `flush`.
pub trait CustomWriter: Send + Sync {
    /// Writes a formatted log line.
    ///
    /// # Errors
    /// Returns an error if writing fails.
    fn write_line(&self, line: &str) -> LoglyResult<()>;

    /// Flushes the writer.
    ///
    /// # Errors
    /// Returns an error if flushing fails.
    fn flush(&self) -> LoglyResult<()> {
        Ok(())
    }
}

impl CustomSink {
    /// Creates a custom sink.
    ///
    /// # Arguments
    ///
    /// * `writer` - The custom writer implementation
    /// * `formatter` - Formatter for rendering records
    /// * `filter` - Filter for accepting/rejecting records
    #[must_use]
    pub fn new(
        writer: Arc<dyn CustomWriter>,
        formatter: Box<dyn Formatter>,
        filter: Box<dyn Filter>,
    ) -> Self {
        Self {
            writer,
            formatter,
            filter,
        }
    }
}

impl Sink for CustomSink {
    fn handle(&self, record: &LogRecord) -> LoglyResult<()> {
        if !self.filter.accept(record) {
            return Ok(());
        }
        let line = self.formatter.format(record)?;
        self.writer.write_line(&line)
    }

    fn flush(&self) -> LoglyResult<()> {
        self.writer.flush()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use format::TemplateFormatter;
    use levels::LogLevel;

    fn info_filter() -> Box<dyn Filter> {
        Box::new(filter::LevelFilter::new(LogLevel::new("INFO", 20, None)))
    }

    fn info_formatter() -> Box<dyn Formatter> {
        Box::new(TemplateFormatter::new("{level} | {message}"))
    }

    #[test]
    fn console_sink_writes_to_stderr() {
        let sink = ConsoleSink::new(Stream::Stderr, info_formatter(), info_filter(), false);
        let record = LogRecord::builder(LogLevel::new("INFO", 20, None), "test msg").build();
        sink.handle(&record).unwrap();
    }

    #[test]
    fn console_sink_filters_below_level() {
        let sink = ConsoleSink::new(Stream::Stderr, info_formatter(), info_filter(), false);
        let record = LogRecord::builder(LogLevel::new("DEBUG", 10, None), "debug msg").build();
        // Should not error — just filtered out
        sink.handle(&record).unwrap();
    }

    #[test]
    fn callback_sink_invokes() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        let counter = Arc::new(AtomicUsize::new(0));
        let counter_clone = Arc::clone(&counter);

        let sink = CallbackSink::new(
            Box::new(move |_line: &str| {
                counter_clone.fetch_add(1, Ordering::SeqCst);
            }),
            info_formatter(),
            info_filter(),
        );

        let record = LogRecord::builder(LogLevel::new("INFO", 20, None), "test").build();
        sink.handle(&record).unwrap();
        assert_eq!(counter.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn file_sink_writes() {
        let dir = std::env::temp_dir().join("logly_sink_test");
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("test.log");

        let sink = FileSink::open(
            &path,
            info_formatter(),
            info_filter(),
            true,
            rotate::RotationPolicy::Never,
            None,
            config::RetentionPolicy::default(),
            compress::CompressionCodec::None,
            false,
            false,
        )
        .unwrap();
        let record = LogRecord::builder(LogLevel::new("INFO", 20, None), "hello").build();
        sink.handle(&record).unwrap();
        sink.flush().unwrap();

        let content = std::fs::read_to_string(&path).unwrap();
        assert!(content.contains("hello"));

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn custom_writer_sink() {
        use std::sync::atomic::{AtomicUsize, Ordering};

        struct TestWriter(Arc<AtomicUsize>);
        impl CustomWriter for TestWriter {
            fn write_line(&self, _line: &str) -> LoglyResult<()> {
                self.0.fetch_add(1, Ordering::SeqCst);
                Ok(())
            }
        }

        let written = Arc::new(AtomicUsize::new(0));
        let written_clone = Arc::clone(&written);

        let sink = CustomSink::new(
            Arc::new(TestWriter(written_clone)),
            info_formatter(),
            info_filter(),
        );

        let record = LogRecord::builder(LogLevel::new("INFO", 20, None), "test").build();
        sink.handle(&record).unwrap();
        assert_eq!(written.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn rapid_rotations_keep_distinct_compressed_archives() {
        // Successive size-triggered rotations within one timestamp second
        // must not overwrite each other's compressed archives.
        let dir = std::env::temp_dir().join("logly_sink_rapid_rotation");
        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("rapid.log");

        let sink = FileSink::open(
            &path,
            info_formatter(),
            info_filter(),
            true,
            rotate::RotationPolicy::SizeBytes(64),
            None,
            config::RetentionPolicy::default(),
            compress::CompressionCodec::Gzip,
            false,
            false,
        )
        .unwrap();
        for i in 0..40 {
            let record =
                LogRecord::builder(LogLevel::new("INFO", 20, None), format!("record-{i:04}"))
                    .build();
            sink.handle(&record).unwrap();
        }
        sink.flush().unwrap();

        let archives: Vec<_> = std::fs::read_dir(&dir)
            .unwrap()
            .filter_map(Result::ok)
            .map(|entry| entry.path())
            .filter(|path| {
                path.extension()
                    .is_some_and(|ext| ext.eq_ignore_ascii_case("gz"))
            })
            .collect();
        assert!(
            archives.len() >= 2,
            "expected distinct archives for rapid rotations, found {archives:?}"
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rotation_check_condition_triggers_rotation() {
        use std::sync::atomic::{AtomicUsize, Ordering};

        let dir = std::env::temp_dir().join("logly_sink_rotation_check");
        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("checked.log");

        let calls = Arc::new(AtomicUsize::new(0));
        let calls_clone = Arc::clone(&calls);
        let check: RotationCheck = Arc::new(move |_path: &Path, size: u64| {
            calls_clone.fetch_add(1, Ordering::SeqCst);
            Ok(size >= 20)
        });

        let sink = FileSink::open(
            &path,
            info_formatter(),
            info_filter(),
            true,
            rotate::RotationPolicy::Never,
            Some(check),
            config::RetentionPolicy::default(),
            compress::CompressionCodec::None,
            false,
            false,
        )
        .unwrap();
        for i in 0..10 {
            let record =
                LogRecord::builder(LogLevel::new("INFO", 20, None), format!("message-{i}")).build();
            sink.handle(&record).unwrap();
        }
        sink.flush().unwrap();

        assert!(
            calls.load(Ordering::SeqCst) >= 10,
            "custom condition must be consulted for every record"
        );
        let rotated: Vec<_> = std::fs::read_dir(&dir)
            .unwrap()
            .filter_map(Result::ok)
            .map(|entry| entry.path())
            .filter(|path| {
                path.extension()
                    .is_some_and(|ext| ext != std::ffi::OsStr::new("log"))
            })
            .collect();
        assert!(
            !rotated.is_empty(),
            "custom condition must have triggered rotation"
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn custom_namer_overrides_rotated_path() {
        let dir = std::env::temp_dir().join("logly_sink_namer");
        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::create_dir_all(&dir);
        let path = dir.join("named.log");

        let sink = FileSink::open(
            &path,
            info_formatter(),
            info_filter(),
            true,
            rotate::RotationPolicy::SizeBytes(10),
            None,
            config::RetentionPolicy::default(),
            compress::CompressionCodec::None,
            false,
            false,
        )
        .unwrap()
        .with_namer(Arc::new(|default: &Path| {
            let mut name = default.as_os_str().to_os_string();
            name.push(".custom");
            PathBuf::from(name)
        }));

        for i in 0..5 {
            let record = LogRecord::builder(
                LogLevel::new("INFO", 20, None),
                format!("message-{i} padding padding padding"),
            )
            .build();
            sink.handle(&record).unwrap();
        }
        sink.flush().unwrap();

        let mut custom = 0;
        for entry in std::fs::read_dir(&dir).unwrap() {
            let entry = entry.unwrap();
            let rotated = entry.path();
            if rotated.extension().is_some_and(|ext| ext == "custom") {
                custom += 1;
            }
        }
        assert!(
            custom >= 1,
            "expected at least one custom-named rotated file"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }
}
