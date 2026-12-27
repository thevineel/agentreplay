"""Thread-safe and async-safe context propagation using contextvars."""

from __future__ import annotations

import hashlib
import os
import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime

_UUID_V4_V7_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[47][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$"
)


@dataclass(frozen=True)
class TraceContext:
    """Immutable snapshot of the active trace and span hierarchy."""

    trace_id: str
    root_span_id: str | None
    span_stack: tuple[str, ...]
    sampled: bool
    project_id: str
    session_id: str | None = None


@dataclass(frozen=True)
class ContextTokens:
    """Reset tokens acquired when entering a span context."""

    trace_id_token: Token[str | None] | None = None
    span_id_token: Token[str | None] | None = None
    stack_token: Token[tuple[str, ...]] | None = None
    trace_context_token: Token[TraceContext | None] | None = None
    active_span_token: Token[object | None] | None = None
    suppressed: bool = False


current_trace_id: ContextVar[str | None] = ContextVar("agentreplay_current_trace_id", default=None)
current_span_id: ContextVar[str | None] = ContextVar("agentreplay_current_span_id", default=None)
span_stack: ContextVar[tuple[str, ...]] = ContextVar("agentreplay_span_stack", default=())
current_trace_context: ContextVar[TraceContext | None] = ContextVar(
    "agentreplay_current_trace_context",
    default=None,
)
_current_active_span: ContextVar[object | None] = ContextVar(
    "agentreplay_current_active_span",
    default=None,
)
tracing_suppressed: ContextVar[bool] = ContextVar("agentreplay_tracing_suppressed", default=False)


def is_tracing_suppressed() -> bool:
    """Return True if SDK tracing is currently suppressed in this context."""
    return tracing_suppressed.get()


@contextmanager
def suppress_tracing() -> Iterator[None]:
    """Context manager suppressing span/trace recording (prevents exporter recursion)."""
    token = tracing_suppressed.set(True)
    try:
        yield
    finally:
        with suppress(ValueError):
            tracing_suppressed.reset(token)


def generate_uuid7() -> str:
    """Generate an RFC 9562 UUIDv7 string using UTC epoch milliseconds and OS randomness."""
    timestamp_ms = time.time_ns() // 1_000_000
    rand_bytes = bytearray(os.urandom(10))

    raw = bytearray(16)
    raw[0:6] = timestamp_ms.to_bytes(6, byteorder="big")
    raw[6:16] = rand_bytes

    # Set version 7 (0111) in byte 6 high nibble and RFC 4122 variant (10xx) in byte 8.
    raw[6] = (raw[6] & 0x0F) | 0x70
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def normalize_project_id(project: str | None) -> str:
    """Return a valid UUIDv4/UUIDv7 project identifier from an optional UUID or slug."""
    if project is not None:
        stripped = project.strip()
        if _UUID_V4_V7_RE.fullmatch(stripped):
            return stripped.lower()
        seed = stripped or "default"
    else:
        seed = "default"

    digest = bytearray(hashlib.sha256(f"agentreplay:project:{seed}".encode()).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def normalize_optional_uuid(value: str | None, *, namespace: str = "session") -> str | None:
    """Normalize an optional session/trace ID into a valid UUIDv4/UUIDv7 string."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if _UUID_V4_V7_RE.fullmatch(stripped):
        return stripped.lower()

    digest = bytearray(hashlib.sha256(f"agentreplay:{namespace}:{stripped}".encode()).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(digest)))


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted in ISO-8601 ending with Z."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def get_current_trace_id() -> str | None:
    """Return the active trace ID in the current thread/coroutine context."""
    return current_trace_id.get()


def get_current_span_id() -> str | None:
    """Return the active span ID in the current thread/coroutine context."""
    return current_span_id.get()


def get_span_stack() -> tuple[str, ...]:
    """Return the immutable tuple of nested span IDs in the current context."""
    return span_stack.get()


def get_trace_context() -> TraceContext | None:
    """Return the active TraceContext snapshot if inside a trace."""
    return current_trace_context.get()


def get_current_active_span_obj() -> object | None:
    """Return the active span instance stored in contextvars, if any."""
    return _current_active_span.get()


def enter_span_context(
    *,
    trace_id: str,
    span_id: str,
    sampled: bool,
    project_id: str,
    session_id: str | None,
    span_obj: object,
) -> ContextTokens:
    """Push a new span onto the current contextvars stack and return reset tokens."""
    existing_ctx = current_trace_context.get()
    existing_stack = span_stack.get()

    root_span_id = (
        existing_ctx.root_span_id
        if existing_ctx is not None and existing_ctx.trace_id == trace_id
        else span_id
    )
    resolved_session = (
        existing_ctx.session_id
        if session_id is None and existing_ctx is not None and existing_ctx.trace_id == trace_id
        else session_id
    )
    next_stack = (*existing_stack, span_id)
    next_ctx = TraceContext(
        trace_id=trace_id,
        root_span_id=root_span_id,
        span_stack=next_stack,
        sampled=sampled,
        project_id=project_id,
        session_id=resolved_session,
    )

    trace_id_token = current_trace_id.set(trace_id)
    span_id_token = current_span_id.set(span_id)
    stack_token = span_stack.set(next_stack)
    trace_context_token = current_trace_context.set(next_ctx)
    active_span_token = _current_active_span.set(span_obj)

    return ContextTokens(
        trace_id_token=trace_id_token,
        span_id_token=span_id_token,
        stack_token=stack_token,
        trace_context_token=trace_context_token,
        active_span_token=active_span_token,
        suppressed=False,
    )


def exit_span_context(tokens: ContextTokens) -> None:
    """Restore previous contextvars state safely without raising to host callers."""
    if tokens.suppressed:
        return
    for var, token in (
        (_current_active_span, tokens.active_span_token),
        (current_trace_context, tokens.trace_context_token),
        (span_stack, tokens.stack_token),
        (current_span_id, tokens.span_id_token),
        (current_trace_id, tokens.trace_id_token),
    ):
        if token is None:
            continue
        try:
            var.reset(token)  # type: ignore[arg-type]
        except ValueError:
            # Guard against cross-context generator cleanup edge cases.
            continue
