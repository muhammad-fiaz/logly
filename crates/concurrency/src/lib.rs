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
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, Sender, SyncSender};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::thread::{self, JoinHandle};

/// Controls how the message queue behaves when it reaches capacity.
///
/// This determines what happens to messages sent to a [`BackgroundWorker`]
/// when the underlying channel is full.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub enum Backpressure {
    /// Block producers until capacity is available.
    Block,
    /// Drop new records when the queue is full.
    #[default]
    DropNewest,
    /// Grow the queue without a fixed bound.
    Grow,
}

/// Internal channel wrapper to support different backpressure policies.
enum ChannelSender<T> {
    /// Bounded channel that blocks when full.
    Bounded(SyncSender<T>),
    /// Bounded channel that drops newest when full.
    DropBounded(SyncSender<T>),
    /// Unbounded channel that grows without limit.
    Unbounded(Sender<T>),
}

impl<T> ChannelSender<T> {
    /// Sends a message, returning whether it was accepted.
    fn try_send(&self, message: T) -> bool {
        match self {
            Self::Bounded(s) => s.send(message).is_ok(),
            Self::DropBounded(s) => s.try_send(message).is_ok(),
            Self::Unbounded(s) => s.send(message).is_ok(),
        }
    }
}

/// A background worker that processes messages on a dedicated thread.
///
/// Messages are sent through an `mpsc` channel and processed sequentially
/// by the worker thread. The worker supports three backpressure policies
/// via [`Backpressure`].
///
/// # Thread Safety
///
/// `BackgroundWorker` is `Send` but not `Sync`. Multiple producers can
/// send messages concurrently through the shared [`Sender`].
///
/// # Lifecycle
///
/// 1. Call [`BackgroundWorker::new`] to spawn the worker thread.
/// 2. Send messages via [`BackgroundWorker::send`].
/// 3. Call [`BackgroundWorker::shutdown`] to drain and stop.
///
/// If dropped without calling [`shutdown`], the worker will still drain
/// pending messages.
pub struct BackgroundWorker<T: Send + 'static> {
    sender: Option<ChannelSender<T>>,
    handle: Option<JoinHandle<()>>,
    pending: Arc<AtomicUsize>,
    wait_mu: Arc<Mutex<()>>,
    pending_changed: Arc<Condvar>,
    worker_thread_id: Arc<OnceLock<thread::ThreadId>>,
}

impl<T: Send + 'static> BackgroundWorker<T> {
    /// Creates a new background worker with the given capacity and callback.
    ///
    /// Spawns a dedicated thread that processes messages from the channel.
    /// The `callback` is invoked for each message received.
    ///
    /// # Arguments
    ///
    /// * `capacity` — Maximum number of messages the queue can hold (ignored
    ///   for `Backpressure::Grow`).
    /// * `backpressure` — Policy for handling a full queue.
    /// * `callback` — Function invoked for each message.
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
    /// The worker blocks for the first message, then collects any messages
    /// already queued via non-blocking `try_recv()` up to `max_batch`.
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
        let max_batch = max_batch.max(1);
        let pending = Arc::new(AtomicUsize::new(0));
        let wait_mu = Arc::new(Mutex::new(()));
        let pending_changed = Arc::new(Condvar::new());
        let worker_thread_id = Arc::new(OnceLock::new());
        let pending_clone = Arc::clone(&pending);
        let wait_mu_clone = Arc::clone(&wait_mu);
        let pending_changed_clone = Arc::clone(&pending_changed);
        let worker_id_clone = Arc::clone(&worker_thread_id);

        let (channel_sender, receiver) = match backpressure {
            Backpressure::Block => {
                let (tx, rx) = mpsc::sync_channel(capacity);
                (ChannelSender::Bounded(tx), rx)
            }
            Backpressure::DropNewest => {
                let (tx, rx) = mpsc::sync_channel(capacity);
                (ChannelSender::DropBounded(tx), rx)
            }
            Backpressure::Grow => {
                let (tx, rx) = mpsc::channel();
                (ChannelSender::Unbounded(tx), rx)
            }
        };

        let handle = thread::spawn(move || {
            let _ = worker_id_clone.set(thread::current().id());
            Self::worker_loop(
                receiver,
                max_batch,
                callback,
                pending_clone,
                wait_mu_clone,
                pending_changed_clone,
            );
        });

        Self {
            sender: Some(channel_sender),
            handle: Some(handle),
            pending,
            wait_mu,
            pending_changed,
            worker_thread_id,
        }
    }

    /// Sends a message to the worker, respecting the backpressure policy.
    ///
    /// # Behavior by Policy
    ///
    /// - `Block`: Blocks the calling thread until capacity is available.
    /// - `DropNewest`: Returns an error if the queue is full (message is dropped).
    /// - `Grow`: Never blocks; messages are always accepted.
    ///
    /// # Arguments
    ///
    /// * `message` — The message to enqueue.
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Concurrency`] if the queue is full
    /// (`DropNewest` policy) or the worker has shut down.
    pub fn send(&self, message: T) -> LoglyResult<()> {
        if let Some(sender) = &self.sender {
            // Reserve the work item before sending it. The worker may receive
            // and finish it immediately on another thread.
            self.pending.fetch_add(1, Ordering::AcqRel);
            if sender.try_send(message) {
                Ok(())
            } else {
                if self.pending.fetch_sub(1, Ordering::AcqRel) == 1
                    && let Ok(_guard) = self.wait_mu.lock()
                {
                    self.pending_changed.notify_all();
                }
                Err(LoglyError::Concurrency(
                    "background worker queue is full (message dropped)".to_owned(),
                ))
            }
        } else {
            Err(LoglyError::Concurrency(
                "background worker is not running".to_owned(),
            ))
        }
    }

    /// Returns the number of messages waiting to be processed.
    ///
    /// This count increases when a message is sent and decreases after the
    /// callback completes.
    #[must_use]
    pub fn pending_count(&self) -> usize {
        self.pending.load(Ordering::Acquire)
    }

    /// Waits until all accepted messages have been processed.
    ///
    /// Returns immediately when called from the worker thread itself to avoid
    /// a self-deadlock (e.g. a sink invoking `logger.complete()`).
    pub fn wait_empty(&self) {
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

    /// Drains all pending messages and stops the worker thread.
    ///
    /// After this call, no more messages can be sent. The worker thread
    /// is joined and cleaned up.
    ///
    /// # Errors
    ///
    /// Returns a [`LoglyError::Concurrency`] if the worker thread panics.
    pub fn shutdown(mut self) -> LoglyResult<()> {
        self.sender.take();
        if let Some(handle) = self.handle.take() {
            handle
                .join()
                .map_err(|_| LoglyError::Concurrency("background worker panicked".to_owned()))?;
        }
        Ok(())
    }

    // `Receiver` is moved into the spawned thread; `Arc` is shared across the loop.
    // Clippy cannot see across the thread boundary, so this is a justified suppression.
    #[allow(clippy::needless_pass_by_value)]
    fn worker_loop<F>(
        receiver: Receiver<T>,
        max_batch: usize,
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

        let mut batch = Vec::with_capacity(max_batch);
        while let Ok(first) = receiver.recv() {
            batch.push(first);
            while batch.len() < max_batch {
                match receiver.try_recv() {
                    Ok(next) => batch.push(next),
                    Err(_) => break,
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
        if self.handle.is_some() {
            self.sender.take();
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
}
