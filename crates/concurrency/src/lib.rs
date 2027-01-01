//! Background worker thread pool and channel-based dispatch.
//!
//! This module provides a bounded, backpressure-aware message queue for
//! asynchronous log dispatch. It is designed for sinks configured with
//! `enqueue=True`, ensuring that logging calls never block the calling thread.
//!
//! # Key Types
//!
//! - [`Backpressure`] — Controls behavior when the queue is full.
//! - [`BackgroundWorker`] — A single worker thread that processes messages
//!   from an `mpsc` channel.
//! - [`WorkerPool`] — A pool of [`BackgroundWorker`]s that distributes tasks
//!   across multiple threads.
//!
//! # Backpressure Policies
//!
//! | Policy         | Behavior                                        |
//! |----------------|------------------------------------------------|
//! | `Block`        | Producer blocks until capacity is available.     |
//! | `DropNewest`   | New messages are silently dropped when full.     |
//! | `Grow`         | Queue grows without bound (memory risk).         |
//!
//! # Examples
//!
//! ```rust,no_run
//! use concurrency::{BackgroundWorker, Backpressure};
//!
//! let worker = BackgroundWorker::new(100, Backpressure::Block, |msg: String| {
//!     println!("received: {msg}");
//! });
//! worker.send("hello".to_owned()).unwrap();
//! worker.shutdown().unwrap();
//! ```

#![deny(missing_docs)]
#![forbid(unsafe_code)]
#![warn(clippy::all)]
#![warn(clippy::pedantic)]

use error::{LoglyError, LoglyResult};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::thread::{self, JoinHandle};

/// Controls how the message queue behaves when it reaches capacity.
///
/// This determines what happens to messages sent to a [`BackgroundWorker`]
/// when the underlying queue is full.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub enum Backpressure {
    /// Block producers until capacity is available.
    Block,
    /// Drop new records when the queue is full.
    #[default]
    DropNewest,
    /// Drop the oldest queued record to make room for the new record.
    DropOldest,
    /// Grow the queue without a fixed bound.
    Grow,
}

struct QueueState<T> {
    buf: VecDeque<T>,
    closed: bool,
}

/// A background worker that processes messages on a dedicated thread.
///
/// Messages are sent through a synchronized queue and processed sequentially
/// by the worker thread. The worker supports four backpressure policies
/// via [`Backpressure`].
///
/// # Thread Safety
///
/// `BackgroundWorker` is `Send` and `Sync` when `T: Send`. Multiple producers
/// can send messages concurrently.
///
/// # Lifecycle
///
/// 1. Call [`BackgroundWorker::new`] or [`BackgroundWorker::new_batched`].
/// 2. Send messages via [`BackgroundWorker::send`].
/// 3. Call [`BackgroundWorker::shutdown`] to drain and stop.
///
/// If dropped without calling [`shutdown`], the worker will still drain
/// pending messages.
pub struct BackgroundWorker<T: Send + 'static> {
    queue: Arc<(Mutex<QueueState<T>>, Condvar, Condvar)>,
    capacity: usize,
    backpressure: Backpressure,
    handle: Option<JoinHandle<()>>,
    pending: Arc<AtomicUsize>,
    wait_mu: Arc<Mutex<()>>,
    pending_changed: Arc<Condvar>,
    dropped: Arc<AtomicU64>,
    worker_thread_id: Arc<OnceLock<thread::ThreadId>>,
    owner_pid: u32,
}

impl<T: Send + 'static> BackgroundWorker<T> {
    /// Creates a new background worker with the given capacity and callback.
    ///
    /// Spawns a dedicated thread that processes messages from the queue.
    /// The `callback` is invoked for each message received.
    ///
    /// # Panics
    ///
    /// Panics if the background thread cannot be spawned.
    pub fn new<F>(capacity: usize, backpressure: Backpressure, callback: F) -> Self
    where
        F: Fn(T) + Send + 'static,
    {
        Self::new_batched(capacity, backpressure, 1, move |batch| {
            for item in batch.drain(..) {
                callback(item);
            }
        })
    }

    /// Creates a background worker that drains up to `max_batch` ready
    /// messages at a time before invoking `callback`.
    ///
    /// # Panics
    ///
    /// Panics if the background thread cannot be spawned.
    pub fn new_batched<F>(
        capacity: usize,
        backpressure: Backpressure,
        max_batch: usize,
        callback: F,
    ) -> Self
    where
        F: Fn(&mut Vec<T>) + Send + 'static,
    {
        let capacity = capacity.max(1);
        let max_batch = max_batch.max(1);
        let queue = Arc::new((
            Mutex::new(QueueState {
                buf: VecDeque::new(),
                closed: false,
            }),
            Condvar::new(),
            Condvar::new(),
        ));
        let pending = Arc::new(AtomicUsize::new(0));
        let wait_mu = Arc::new(Mutex::new(()));
        let pending_changed = Arc::new(Condvar::new());
        let dropped = Arc::new(AtomicU64::new(0));
        let worker_thread_id = Arc::new(OnceLock::new());

        let queue_clone = Arc::clone(&queue);
        let pending_clone = Arc::clone(&pending);
        let wait_mu_clone = Arc::clone(&wait_mu);
        let pending_changed_clone = Arc::clone(&pending_changed);
        let worker_id_clone = Arc::clone(&worker_thread_id);

        let handle = thread::spawn(move || {
            let _ = worker_id_clone.set(thread::current().id());
            Self::worker_loop(
                queue_clone,
                max_batch,
                backpressure,
                callback,
                pending_clone,
                wait_mu_clone,
                pending_changed_clone,
            );
        });

        Self {
            queue,
            capacity,
            backpressure,
            handle: Some(handle),
            pending,
            wait_mu,
            pending_changed,
            dropped,
            worker_thread_id,
            owner_pid: std::process::id(),
        }
    }

    fn is_forked_child(&self) -> bool {
        std::process::id() != self.owner_pid
    }

    fn enqueue_inner(&self, message: T, allow_block: bool) -> LoglyResult<()> {
        let (lock, not_empty, not_full) = &*self.queue;
        let Ok(mut state) = lock.lock() else {
            return Err(LoglyError::Concurrency(
                "background worker queue lock is unavailable".to_owned(),
            ));
        };
        if state.closed {
            return Err(LoglyError::Concurrency(
                "background worker is not running".to_owned(),
            ));
        }
        let effective = if self.backpressure == Backpressure::Block
            && (!allow_block || self.worker_thread_id.get() == Some(&thread::current().id()))
        {
            Backpressure::DropNewest
        } else {
            self.backpressure
        };
        match effective {
            Backpressure::DropNewest => {
                if state.buf.len() >= self.capacity {
                    self.dropped.fetch_add(1, Ordering::Relaxed);
                    return Err(LoglyError::Concurrency(
                        "background worker queue is full (message dropped)".to_owned(),
                    ));
                }
                self.pending.fetch_add(1, Ordering::AcqRel);
                state.buf.push_back(message);
            }
            Backpressure::DropOldest => {
                if state.buf.len() >= self.capacity {
                    let _ = state.buf.pop_front();
                    self.dropped.fetch_add(1, Ordering::Relaxed);
                } else {
                    self.pending.fetch_add(1, Ordering::AcqRel);
                }
                state.buf.push_back(message);
            }
            Backpressure::Block => {
                while state.buf.len() >= self.capacity && !state.closed {
                    state = match not_full.wait(state) {
                        Ok(next) => next,
                        Err(_) => {
                            return Err(LoglyError::Concurrency(
                                "background worker queue lock is unavailable".to_owned(),
                            ));
                        }
                    };
                }
                if state.closed {
                    return Err(LoglyError::Concurrency(
                        "background worker is not running".to_owned(),
                    ));
                }
                self.pending.fetch_add(1, Ordering::AcqRel);
                state.buf.push_back(message);
            }
            Backpressure::Grow => {
                self.pending.fetch_add(1, Ordering::AcqRel);
                state.buf.push_back(message);
            }
        }
        not_empty.notify_one();
        Ok(())
    }

    /// Sends a message to the worker, respecting the backpressure policy.
    ///
    /// When `Backpressure::Block` is called from the worker thread itself, it
    /// falls back to `DropNewest` to prevent self-deadlock.
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Concurrency`] if the queue is full
    /// (`DropNewest` policy) or the worker has shut down.
    pub fn send(&self, message: T) -> LoglyResult<()> {
        self.enqueue_inner(message, true)
    }

    /// Sends a message without blocking even when configured with
    /// `Backpressure::Block` (falls back to `DropNewest` if full).
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Concurrency`] if the queue is full or the
    /// worker has shut down.
    pub fn send_nonblocking(&self, message: T) -> LoglyResult<()> {
        self.enqueue_inner(message, false)
    }

    /// Returns the total number of messages dropped due to queue overflow.
    #[must_use]
    pub fn dropped_count(&self) -> u64 {
        self.dropped.load(Ordering::Relaxed)
    }

    /// Returns the number of messages waiting to be processed.
    #[must_use]
    pub fn pending_count(&self) -> usize {
        self.pending.load(Ordering::Acquire)
    }

    /// Waits until all accepted messages have been processed.
    ///
    /// Returns immediately when called from the worker thread itself to avoid
    /// a self-deadlock (e.g. a sink invoking `logger.complete()`).
    pub fn wait_empty(&self) {
        if self.is_forked_child() {
            return;
        }
        if self.worker_thread_id.get() == Some(&thread::current().id()) {
            return;
        }
        if self.pending.load(Ordering::Acquire) == 0 {
            return;
        }
        let Ok(mut guard) = self.wait_mu.lock() else {
            return;
        };
        while self.pending.load(Ordering::Acquire) != 0 {
            guard = match self.pending_changed.wait(guard) {
                Ok(next) => next,
                Err(_) => return,
            };
        }
    }

    fn close_queue(&self) {
        if self.is_forked_child() {
            return;
        }
        let (lock, not_empty, not_full) = &*self.queue;
        if let Ok(mut state) = lock.lock() {
            state.closed = true;
            not_empty.notify_all();
            not_full.notify_all();
        }
    }

    /// Drains all pending messages and stops the worker thread.
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Concurrency`] if the worker thread panics.
    pub fn shutdown(mut self) -> LoglyResult<()> {
        if self.is_forked_child() {
            // The worker thread does not exist in a forked child; detach
            // without calling pthread_join (UB/deadlock) or locking queue.
            let _ = self.handle.take();
            return Ok(());
        }
        self.close_queue();
        if let Some(handle) = self.handle.take()
            && self.worker_thread_id.get() != Some(&thread::current().id())
        {
            handle
                .join()
                .map_err(|_| LoglyError::Concurrency("background worker panicked".to_owned()))?;
        }
        Ok(())
    }

    #[allow(clippy::needless_pass_by_value)]
    fn worker_loop<F>(
        queue: Arc<(Mutex<QueueState<T>>, Condvar, Condvar)>,
        max_batch: usize,
        backpressure: Backpressure,
        callback: F,
        pending: Arc<AtomicUsize>,
        wait_mu: Arc<Mutex<()>>,
        pending_changed: Arc<Condvar>,
    ) where
        F: Fn(&mut Vec<T>),
    {
        struct BatchPendingGuard<'a> {
            count: usize,
            pending: &'a AtomicUsize,
            wait_mu: &'a Mutex<()>,
            pending_changed: &'a Condvar,
        }

        impl Drop for BatchPendingGuard<'_> {
            fn drop(&mut self) {
                if self.pending.fetch_sub(self.count, Ordering::AcqRel) == self.count
                    && let Ok(_guard) = self.wait_mu.lock()
                {
                    self.pending_changed.notify_all();
                }
            }
        }

        let (lock, not_empty, not_full) = &*queue;
        let mut batch = Vec::with_capacity(max_batch);
        loop {
            {
                let Ok(mut state) = lock.lock() else {
                    break;
                };
                while state.buf.is_empty() && !state.closed {
                    state = match not_empty.wait(state) {
                        Ok(next) => next,
                        Err(_) => return,
                    };
                }
                if state.buf.is_empty() && state.closed {
                    break;
                }
                while batch.len() < max_batch {
                    if let Some(item) = state.buf.pop_front() {
                        batch.push(item);
                    } else {
                        break;
                    }
                }
                if backpressure == Backpressure::Block {
                    not_full.notify_all();
                }
            }
            let guard = BatchPendingGuard {
                count: batch.len(),
                pending: &pending,
                wait_mu: &wait_mu,
                pending_changed: &pending_changed,
            };
            callback(&mut batch);
            batch.clear();
            drop(guard);
        }
    }
}

impl<T: Send + 'static> Drop for BackgroundWorker<T> {
    fn drop(&mut self) {
        if self.is_forked_child() {
            // The worker thread does not exist in a forked child; detach
            // without calling pthread_join (UB/deadlock) or locking queue.
            let _ = self.handle.take();
            return;
        }
        if self.handle.is_some() {
            self.close_queue();
            if let Some(handle) = self.handle.take()
                && self.worker_thread_id.get() != Some(&thread::current().id())
            {
                let _ = handle.join();
            }
        }
    }
}

/// A thread pool that distributes tasks across multiple background workers.
///
/// Tasks are submitted via [`WorkerPool::submit`] and dispatched to the
/// least-loaded worker. All workers use `Backpressure::Block` to ensure
/// no tasks are lost.
///
/// # Examples
///
/// ```rust,no_run
/// use concurrency::WorkerPool;
///
/// let pool = WorkerPool::new(4, 256);
/// pool.submit(|| println!("task 1")).unwrap();
/// pool.submit(|| println!("task 2")).unwrap();
/// pool.shutdown().unwrap();
/// ```
pub struct WorkerPool {
    workers: Vec<BackgroundWorker<Box<dyn Fn() + Send>>>,
}

impl WorkerPool {
    /// Creates a worker pool with the specified number of workers.
    ///
    /// Each worker gets its own bounded channel with the given `capacity`.
    /// Workers use `Backpressure::Block` so tasks are never silently dropped.
    ///
    /// # Arguments
    ///
    /// * `workers` — Number of worker threads to spawn.
    /// * `capacity` — Per-worker channel capacity.
    #[must_use]
    pub fn new(workers: usize, capacity: usize) -> Self {
        let pool_workers = (0..workers)
            .map(|_| {
                BackgroundWorker::new(
                    capacity,
                    Backpressure::Block,
                    |task: Box<dyn Fn() + Send>| {
                        task();
                    },
                )
            })
            .collect();
        Self {
            workers: pool_workers,
        }
    }

    /// Submits a task to the least-loaded worker.
    ///
    /// The task is dispatched to the worker with the fewest pending messages.
    /// If multiple workers have the same load, one is chosen arbitrarily.
    ///
    /// # Arguments
    ///
    /// * `task` — A closure to execute on a worker thread.
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Concurrency`] if no workers are available.
    pub fn submit(&self, task: impl Fn() + Send + 'static) -> LoglyResult<()> {
        let least_loaded = self
            .workers
            .iter()
            .min_by_key(|w| w.pending_count())
            .ok_or_else(|| LoglyError::Concurrency("no workers available".to_owned()))?;
        least_loaded.send(Box::new(task))
    }

    /// Shuts down all workers in the pool.
    ///
    /// Each worker drains its pending messages before stopping. Workers
    /// are shut down sequentially.
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Concurrency`] if any worker thread panics.
    pub fn shutdown(self) -> LoglyResult<()> {
        for worker in self.workers {
            worker.shutdown()?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn background_worker_processes_messages() {
        let counter = Arc::new(AtomicUsize::new(0));
        let counter_clone = Arc::clone(&counter);

        let worker = BackgroundWorker::new(100, Backpressure::Block, move |_msg: String| {
            counter_clone.fetch_add(1, Ordering::SeqCst);
        });

        for i in 0..10 {
            worker.send(format!("msg {i}")).unwrap();
        }

        thread::sleep(std::time::Duration::from_millis(50));
        let worker = worker.shutdown();
        assert!(worker.is_ok());
        assert!(counter.load(Ordering::SeqCst) >= 10);
    }

    #[test]
    fn backpressure_drop_newest_does_not_block() {
        let worker = BackgroundWorker::new(2, Backpressure::DropNewest, |_msg: String| {
            thread::sleep(std::time::Duration::from_millis(10));
        });

        // With DropNewest, send() should never block even if queue is full.
        // Some sends will fail (return Err) when queue is at capacity.
        let mut accepted = 0;
        let mut dropped = 0;
        for i in 0..100 {
            if worker.send(format!("msg {i}")).is_ok() {
                accepted += 1;
            } else {
                dropped += 1;
            }
        }
        assert!(accepted > 0, "at least some messages should be accepted");
        assert!(
            dropped > 0,
            "some messages should be dropped when queue is full"
        );

        let _ = worker.shutdown();
    }

    #[test]
    fn pending_count_tracks_messages() {
        let counter = Arc::new(AtomicUsize::new(0));
        let counter_clone = Arc::clone(&counter);

        let worker = BackgroundWorker::new(10, Backpressure::Block, move |_msg: String| {
            counter_clone.fetch_add(1, Ordering::SeqCst);
        });

        worker.send("msg1".to_owned()).unwrap();
        worker.send("msg2".to_owned()).unwrap();

        thread::sleep(std::time::Duration::from_millis(50));
        let count = worker.pending_count();
        assert!(count < 100);

        let _ = worker.shutdown();
    }

    #[test]
    fn wait_empty_returns_after_processing() {
        let counter = Arc::new(AtomicUsize::new(0));
        let counter_clone = Arc::clone(&counter);
        let worker = BackgroundWorker::new(16, Backpressure::Block, move |_msg: String| {
            counter_clone.fetch_add(1, Ordering::SeqCst);
        });
        for i in 0..8 {
            worker.send(format!("msg {i}")).unwrap();
        }
        worker.wait_empty();
        assert_eq!(counter.load(Ordering::SeqCst), 8);
        worker.shutdown().unwrap();
    }

    #[test]
    fn worker_pool_submit_works() {
        let counter = Arc::new(AtomicUsize::new(0));
        let pool = WorkerPool::new(2, 100);

        for _ in 0..10 {
            let c = Arc::clone(&counter);
            pool.submit(move || {
                c.fetch_add(1, Ordering::SeqCst);
            })
            .unwrap();
        }

        thread::sleep(std::time::Duration::from_millis(100));
        let _ = pool.shutdown();
        assert!(counter.load(Ordering::SeqCst) >= 10);
    }

    #[test]
    fn backpressure_default_is_drop_newest() {
        assert_eq!(Backpressure::default(), Backpressure::DropNewest);
    }

    #[test]
    fn wait_empty_returns_when_called_from_worker_thread() {
        let holder: Arc<Mutex<Option<Arc<BackgroundWorker<()>>>>> = Arc::new(Mutex::new(None));
        let holder_clone = Arc::clone(&holder);
        let done = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let done_clone = Arc::clone(&done);
        let worker = Arc::new(BackgroundWorker::new(4, Backpressure::Block, move |()| {
            if let Ok(guard) = holder_clone.lock()
                && let Some(ref w) = *guard
            {
                w.wait_empty();
            }
            done_clone.store(true, Ordering::SeqCst);
        }));
        *holder.lock().unwrap() = Some(Arc::clone(&worker));
        worker.send(()).unwrap();
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
        while !done.load(Ordering::SeqCst) && std::time::Instant::now() < deadline {
            thread::sleep(std::time::Duration::from_millis(5));
        }
        assert!(done.load(Ordering::SeqCst), "wait_empty deadlocked worker");
        worker.wait_empty();
        // Break the test cycle cleanly before asserting exit.
        *holder.lock().unwrap() = None;
    }

    #[test]
    fn wait_empty_does_not_hang_if_callback_panics() {
        let worker = BackgroundWorker::new(4, Backpressure::Block, |should_panic: bool| {
            assert!(!should_panic, "intentional panic");
        });
        worker.send(true).unwrap();
        worker.wait_empty();
        let _ = worker.shutdown();
    }

    #[test]
    fn batched_worker_preserves_order_and_drains_completely() {
        let seen = Arc::new(Mutex::new(Vec::new()));
        let seen_clone = Arc::clone(&seen);
        let worker = BackgroundWorker::new_batched(
            128,
            Backpressure::Block,
            16,
            move |batch: &mut Vec<usize>| {
                seen_clone.lock().unwrap().extend(batch.iter().copied());
            },
        );
        for i in 0..100 {
            worker.send(i).unwrap();
        }
        worker.wait_empty();
        assert_eq!(worker.pending_count(), 0);
        assert_eq!(*seen.lock().unwrap(), (0..100).collect::<Vec<_>>());
        worker.shutdown().unwrap();
    }

    #[test]
    fn forked_child_skips_join_and_queue_lock() {
        let mut worker = BackgroundWorker::new(4, Backpressure::Block, |()| {});
        // Simulate a forked child process where owner_pid differs.
        worker.owner_pid = worker.owner_pid.wrapping_add(1);
        assert!(worker.is_forked_child());
        worker.pending.store(1, Ordering::Release);
        // Must return immediately without waiting on pending or locking queue.
        worker.wait_empty();
        worker.close_queue();
        let queue = Arc::clone(&worker.queue);
        worker.shutdown().unwrap();
        // Queue must still be open because close_queue was skipped.
        assert!(!queue.0.lock().unwrap().closed);
    }
}
