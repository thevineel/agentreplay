"""Pluggable trace exporters for local JSONL persistence and resilient HTTP batch export."""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx

from agentreplay.context import suppress_tracing
from agentreplay.exceptions import ConfigurationError

_logger = logging.getLogger("agentreplay")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SYSTEM_RANDOM = random.SystemRandom()


@dataclass(frozen=True)
class ExportResult:
    """Outcome summary returned by BaseExporter.export()."""

    success: bool
    exported_count: int
    failed_count: int = 0
    status_code: int | None = None
    error: str | None = None
    retryable: bool = False
    fallback_used: bool = False


class BaseExporter(ABC):
    """Abstract base interface for AgentReplay trace batch exporters."""

    @abstractmethod
    def export(self, batch: list[dict[str, object]]) -> ExportResult:
        """Export a batch of trace records and return an ExportResult."""

    def shutdown(self) -> None:  # noqa: B027
        """Release any open file handles, pools, or network clients."""


def _sanitize_trace_filename(raw_trace_id: object) -> str:
    candidate = Path(str(raw_trace_id or "unknown")).name
    cleaned = _SAFE_FILENAME_RE.sub("_", candidate).strip("._")
    return cleaned or "unknown"


class LocalJSONLExporter(BaseExporter):
    """Append-safe UTF-8 JSONL exporter writing traces to `<output_dir>/<trace_id>.jsonl`."""

    def __init__(self, output_dir: str | Path = ".agentreplay/traces") -> None:
        self.output_dir: Path = Path(output_dir)
        self._lock = threading.RLock()
        self._closed = False

    def export(self, batch: list[dict[str, object]]) -> ExportResult:
        if not batch:
            return ExportResult(success=True, exported_count=0)

        with suppress_tracing(), self._lock:
            if self._closed:
                return ExportResult(
                    success=False,
                    exported_count=0,
                    failed_count=len(batch),
                    error="LocalJSONLExporter is shut down",
                )

            try:
                self.output_dir.mkdir(parents=True, exist_ok=True)
                grouped_lines: dict[str, list[str]] = defaultdict(list)
                for record in batch:
                    trace_key = _sanitize_trace_filename(record.get("trace_id"))
                    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
                    grouped_lines[trace_key].append(line + "\n")

                for trace_key, lines in grouped_lines.items():
                    target = self.output_dir / f"{trace_key}.jsonl"
                    payload = "".join(lines)
                    with target.open("a", encoding="utf-8") as fh:
                        fh.write(payload)
                        fh.flush()

                return ExportResult(success=True, exported_count=len(batch))
            except Exception as exc:
                _logger.exception("LocalJSONLExporter failed writing batch")
                return ExportResult(
                    success=False,
                    exported_count=0,
                    failed_count=len(batch),
                    error=f"{type(exc).__name__}: {exc}",
                    retryable=True,
                )

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True


class HTTPBatchExporter(BaseExporter):
    """Resilient HTTP batch exporter with retries, idempotency keys, and circuit breaker."""

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        timeout_s: float = 10.0,
        max_retries: int = 3,
        base_delay_s: float = 0.25,
        max_delay_s: float = 8.0,
        circuit_failure_threshold: int = 5,
        circuit_cooldown_s: float = 30.0,
        fallback_to_local: bool = False,
        fallback_dir: str | Path = ".agentreplay/traces",
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        cleaned_endpoint = endpoint.strip().rstrip("/")
        if not cleaned_endpoint:
            raise ConfigurationError("HTTPBatchExporter requires a non-empty endpoint URL")
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise ConfigurationError("HTTPBatchExporter requires a non-empty api_key")
        if max_retries < 0:
            raise ConfigurationError("max_retries must be >= 0")
        if circuit_failure_threshold < 1:
            raise ConfigurationError("circuit_failure_threshold must be >= 1")

        self.endpoint: str = cleaned_endpoint
        self.batch_url: str = f"{cleaned_endpoint}/api/v1/traces/batch"
        self._api_key: str = cleaned_key
        self.timeout_s: float = float(timeout_s)
        self.max_retries: int = int(max_retries)
        self.base_delay_s: float = float(base_delay_s)
        self.max_delay_s: float = float(max_delay_s)
        self.circuit_failure_threshold: int = int(circuit_failure_threshold)
        self.circuit_cooldown_s: float = float(circuit_cooldown_s)
        self.fallback_to_local: bool = bool(fallback_to_local)
        self._sleep: Callable[[float], None] = sleep_fn or time.sleep

        self._client = httpx.Client(timeout=self.timeout_s, transport=transport)
        self._fallback_exporter: LocalJSONLExporter | None = (
            LocalJSONLExporter(fallback_dir) if self.fallback_to_local else None
        )

        self._lock = threading.RLock()
        self._closed = False
        self._consecutive_failures = 0
        self._open_until = 0.0
        self._circuit_open_logged = False

    @property
    def circuit_open(self) -> bool:
        """Return True if the circuit breaker is currently open (before cooldown expiry)."""
        with self._lock:
            return self._open_until > 0.0 and time.monotonic() < self._open_until

    def _compute_backoff_s(self, retry_index: int) -> float:
        raw = min(self.max_delay_s, self.base_delay_s * (2**retry_index))
        jitter = _SYSTEM_RANDOM.uniform(0.5, 1.0)
        return float(raw * jitter)

    def _record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._open_until = 0.0
            self._circuit_open_logged = False

    def _record_transient_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.circuit_failure_threshold:
                self._open_until = time.monotonic() + self.circuit_cooldown_s
                if not self._circuit_open_logged:
                    self._circuit_open_logged = True
                    _logger.warning(
                        "AgentReplay HTTPBatchExporter circuit breaker opened for %.1fs after %d consecutive failures",
                        self.circuit_cooldown_s,
                        self._consecutive_failures,
                    )

    def _maybe_fallback(
        self,
        batch: list[dict[str, object]],
        result: ExportResult,
    ) -> ExportResult:
        if self._fallback_exporter is None or result.success:
            return result
        fb_result = self._fallback_exporter.export(batch)
        if fb_result.success:
            return ExportResult(
                success=False,
                exported_count=0,
                failed_count=len(batch),
                status_code=result.status_code,
                error=result.error,
                retryable=result.retryable,
                fallback_used=True,
            )
        return result

    def export(self, batch: list[dict[str, object]]) -> ExportResult:
        if not batch:
            return ExportResult(success=True, exported_count=0)

        with self._lock:
            if self._closed:
                return ExportResult(
                    success=False,
                    exported_count=0,
                    failed_count=len(batch),
                    error="HTTPBatchExporter is shut down",
                )
            now = time.monotonic()
            if self._open_until > 0.0 and now < self._open_until:
                open_result = ExportResult(
                    success=False,
                    exported_count=0,
                    failed_count=len(batch),
                    error="Circuit breaker open; skipping HTTP export",
                    retryable=True,
                )
                return self._maybe_fallback(batch, open_result)

        idempotency_key = str(uuid.uuid4())
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key,
        }
        payload: dict[str, object] = {
            "schema_version": "1.0",
            "traces": batch,
        }

        last_result = ExportResult(
            success=False,
            exported_count=0,
            failed_count=len(batch),
            error="Unknown export error",
            retryable=True,
        )

        with suppress_tracing():
            for attempt in range(self.max_retries + 1):
                try:
                    response = self._client.post(
                        self.batch_url,
                        json=payload,
                        headers=headers,
                    )
                    code = response.status_code

                    if 200 <= code < 300:
                        self._record_success()
                        return ExportResult(
                            success=True,
                            exported_count=len(batch),
                            status_code=code,
                        )

                    if code == 429 or 500 <= code < 600:
                        last_result = ExportResult(
                            success=False,
                            exported_count=0,
                            failed_count=len(batch),
                            status_code=code,
                            error=f"Transient HTTP {code} from {self.batch_url}",
                            retryable=True,
                        )
                    else:
                        # Non-429 4xx client error: do not retry and do not trip circuit breaker.
                        non_retryable = ExportResult(
                            success=False,
                            exported_count=0,
                            failed_count=len(batch),
                            status_code=code,
                            error=f"Client HTTP {code} from {self.batch_url}",
                            retryable=False,
                        )
                        return self._maybe_fallback(batch, non_retryable)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_result = ExportResult(
                        success=False,
                        exported_count=0,
                        failed_count=len(batch),
                        error=f"{type(exc).__name__}: {exc}",
                        retryable=True,
                    )
                except Exception as exc:
                    _logger.exception("Unexpected error in HTTPBatchExporter")
                    unexpected = ExportResult(
                        success=False,
                        exported_count=0,
                        failed_count=len(batch),
                        error=f"{type(exc).__name__}: {exc}",
                        retryable=False,
                    )
                    return self._maybe_fallback(batch, unexpected)

                if attempt < self.max_retries:
                    delay = self._compute_backoff_s(attempt)
                    if delay > 0.0:
                        self._sleep(delay)

        self._record_transient_failure()
        return self._maybe_fallback(batch, last_result)

    def shutdown(self) -> None:
        with suppress_tracing(), self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._client.close()
            except Exception:
                _logger.exception("Failed closing httpx.Client during shutdown")
            if self._fallback_exporter is not None:
                self._fallback_exporter.shutdown()


class CompositeExporter(BaseExporter):
    """Fans out trace batches to multiple exporters concurrently/sequentially."""

    def __init__(self, exporters: Sequence[BaseExporter]) -> None:
        if not exporters:
            raise ConfigurationError("CompositeExporter requires at least one exporter")
        self.exporters: tuple[BaseExporter, ...] = tuple(exporters)

    def export(self, batch: list[dict[str, object]]) -> ExportResult:
        if not batch:
            return ExportResult(success=True, exported_count=0)

        results: list[ExportResult] = []
        errors: list[str] = []
        with suppress_tracing():
            for exporter in self.exporters:
                try:
                    res = exporter.export(batch)
                    results.append(res)
                    if not res.success and res.error:
                        errors.append(res.error)
                except Exception as exc:
                    _logger.exception("CompositeExporter child failed")
                    err_msg = f"{type(exc).__name__}: {exc}"
                    errors.append(err_msg)
                    results.append(
                        ExportResult(
                            success=False,
                            exported_count=0,
                            failed_count=len(batch),
                            error=err_msg,
                        )
                    )

        all_ok = all(r.success for r in results)
        max_exported = max((r.exported_count for r in results), default=0)
        return ExportResult(
            success=all_ok,
            exported_count=max_exported if all_ok else 0,
            failed_count=0 if all_ok else len(batch),
            error="; ".join(errors) if errors else None,
            retryable=any(r.retryable for r in results),
        )

    def shutdown(self) -> None:
        with suppress_tracing():
            for exporter in self.exporters:
                try:
                    exporter.shutdown()
                except Exception:
                    _logger.exception("CompositeExporter child shutdown failed")
