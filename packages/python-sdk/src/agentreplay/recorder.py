"""Non-blocking bounded-queue batch recorder with daemon background worker."""

from __future__ import annotations

import atexit
import contextlib
import functools
import logging
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from agentreplay.context import suppress_tracing
from agentreplay.exceptions import ConfigurationError
from agentreplay.exporter import BaseExporter

_logger = logging.getLogger("agentreplay")

type OverflowPolicy = Literal["drop_newest", "drop_oldest"]


@dataclass(frozen=True)
class RecorderStats:
    """Point-in-time counters exposed by BatchRecorder."""

    enqueued: int
    exported: int
    dropped: int
    failed: int
    queued: int


class _RecorderCore:
    """Internal worker/queue state decoupled from BatchRecorder to allow GC of discarded clients."""

    def __init__(
        self,
        exporter: BaseExporter,
        *,
        batch_size: int,
        flush_interval_s: float,
        max_queue_size: int,
        overflow_policy: OverflowPolicy,
    ) -> None:
        self.exporter: BaseExporter = exporter
        self.batch_size: int = batch_size
        self.flush_interval_s: float = flush_interval_s
        self.max_queue_size: int = max_queue_size
        self.overflow_policy: OverflowPolicy = overflow_policy

        self.cond = threading.Condition()
        self.queue: deque[dict[str, object]] = deque()
        self.enqueued_count = 0
        self.exported_count = 0
        self.dropped_count = 0
        self.failed_count = 0

        self.enqueued_seq = 0
        self.processed_seq = 0
        self.flush_requested = False
        self.shutting_down = False
        self.closed = False
        self.atexit_hook: Callable[[], None] | None = None

        self.worker = threading.Thread(
            target=self._worker_loop,
            name="agentreplay-batch-recorder",
            daemon=True,
        )
        self.worker.start()

    def stats(self) -> RecorderStats:
        with self.cond:
            return RecorderStats(
                enqueued=self.enqueued_count,
                exported=self.exported_count,
                dropped=self.dropped_count,
                failed=self.failed_count,
                queued=len(self.queue),
            )

    def enqueue(self, record: dict[str, object]) -> bool:
        with self.cond:
            if self.shutting_down or self.closed:
                self.dropped_count += 1
                return False

            if len(self.queue) >= self.max_queue_size:
                if self.overflow_policy == "drop_newest":
                    self.dropped_count += 1
                    return False
                self.queue.popleft()
                self.dropped_count += 1
                # Advance processed_seq for the evicted item so flush() never stalls.
                self.processed_seq += 1

            self.queue.append(record)
            self.enqueued_count += 1
            self.enqueued_seq += 1

            if len(self.queue) >= self.batch_size:
                self.cond.notify_all()
            return True

    def flush(self, timeout_s: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self.cond:
            if self.closed:
                return True
            target_seq = self.enqueued_seq
            self.flush_requested = True
            self.cond.notify_all()

            while self.processed_seq < target_seq and not self.closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self.cond.wait(timeout=remaining)
            return self.processed_seq >= target_seq

    def shutdown(self, timeout_s: float = 5.0) -> None:
        with self.cond:
            if self.closed:
                return
            self.shutting_down = True
            self.flush_requested = True
            self.cond.notify_all()

        deadline = time.monotonic() + max(0.0, timeout_s)
        remaining = max(0.0, deadline - time.monotonic())
        if self.worker.is_alive() and threading.current_thread() is not self.worker:
            self.worker.join(timeout=remaining)

        with self.cond:
            self.closed = True
            self.cond.notify_all()

        if self.atexit_hook is not None:
            with contextlib.suppress(Exception):
                atexit.unregister(self.atexit_hook)
            self.atexit_hook = None

        with suppress_tracing():
            try:
                self.exporter.shutdown()
            except Exception:
                _logger.exception("Exporter shutdown failed inside BatchRecorder")

    def _worker_loop(self) -> None:
        with suppress_tracing():
            while True:
                batch: list[dict[str, object]] = []
                with self.cond:
                    while (
                        not self.shutting_down
                        and not self.flush_requested
                        and len(self.queue) < self.batch_size
                    ):
                        notified = self.cond.wait(timeout=self.flush_interval_s)
                        if not notified:
                            break

                    while self.queue and len(batch) < self.batch_size:
                        batch.append(self.queue.popleft())

                    if not self.queue:
                        self.flush_requested = False

                    should_exit = self.shutting_down and not self.queue and not batch

                if batch:
                    self._export_batch(batch)

                if should_exit:
                    with self.cond:
                        self.closed = True
                        self.cond.notify_all()
                    return

    def _export_batch(self, batch: list[dict[str, object]]) -> None:
        exported = 0
        failed = 0
        try:
            result = self.exporter.export(batch)
            if result.success:
                exported = result.exported_count or len(batch)
            else:
                exported = result.exported_count
                failed = result.failed_count or max(0, len(batch) - exported)
        except Exception:
            _logger.exception("Unhandled exception from exporter.export()")
            failed = len(batch)
        finally:
            with self.cond:
                self.exported_count += exported
                self.failed_count += failed
                self.processed_seq += len(batch)
                self.cond.notify_all()


def _atexit_shutdown_core(core_ref: weakref.ref[_RecorderCore]) -> None:
    core = core_ref()
    if core is not None:
        with contextlib.suppress(Exception):
            core.shutdown(timeout_s=2.0)


class BatchRecorder:
    """Non-blocking TraceSink backed by a bounded deque and daemon background worker."""

    def __init__(
        self,
        exporter: BaseExporter,
        *,
        batch_size: int = 50,
        flush_interval_s: float = 2.0,
        max_queue_size: int = 1000,
        overflow_policy: OverflowPolicy = "drop_newest",
        register_atexit: bool = True,
    ) -> None:
        if batch_size < 1:
            raise ConfigurationError("batch_size must be >= 1")
        if flush_interval_s <= 0.0:
            raise ConfigurationError("flush_interval_s must be > 0")
        if max_queue_size < 1:
            raise ConfigurationError("max_queue_size must be >= 1")
        raw_policy: object = overflow_policy
        if raw_policy not in ("drop_newest", "drop_oldest"):
            msg = f"overflow_policy must be 'drop_newest' or 'drop_oldest', got {overflow_policy!r}"
            raise ConfigurationError(msg)

        self.batch_size: int = int(batch_size)
        self.flush_interval_s: float = float(flush_interval_s)
        self.max_queue_size: int = int(max_queue_size)
        self.overflow_policy: OverflowPolicy = overflow_policy

        self._core = _RecorderCore(
            exporter,
            batch_size=self.batch_size,
            flush_interval_s=self.flush_interval_s,
            max_queue_size=self.max_queue_size,
            overflow_policy=self.overflow_policy,
        )

        # Ensure discarded test clients can be garbage collected and stop their worker thread.
        self._finalizer = weakref.finalize(self, self._core.shutdown, 1.0)
        self._finalizer.atexit = False

        if register_atexit:
            hook = functools.partial(_atexit_shutdown_core, weakref.ref(self._core))
            self._core.atexit_hook = hook
            atexit.register(hook)

    @property
    def stats(self) -> RecorderStats:
        return self._core.stats()

    def on_span_end(self, span_data: dict[str, object]) -> None:
        """TraceSink hook: BatchRecorder exports full traces on on_trace_end."""
        _ = span_data

    def on_trace_end(self, trace_data: dict[str, object]) -> None:
        """TraceSink hook: enqueue completed trace without blocking the caller."""
        self.enqueue(trace_data)

    def enqueue(self, record: dict[str, object]) -> bool:
        """Enqueue a trace record non-blockingly according to overflow_policy."""
        return self._core.enqueue(record)

    def flush(self, timeout_s: float = 5.0) -> bool:
        """Block up to timeout_s until all records queued before this call are processed."""
        return self._core.flush(timeout_s=timeout_s)

    def shutdown(self, timeout_s: float = 5.0) -> None:
        """Idempotently drain queued records, stop the worker thread, and shut down exporter."""
        self._core.shutdown(timeout_s=timeout_s)
        if self._finalizer.alive:
            self._finalizer.detach()
