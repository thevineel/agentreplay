"""Decorators for tracing synchronous functions and asynchronous coroutines."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Protocol, cast, overload

from agentreplay_contracts.models import SpanKind

if TYPE_CHECKING:
    from agentreplay.tracer import Tracer


class _TracerProvider(Protocol):
    @property
    def tracer(self) -> Tracer: ...


class TraceDecorator(Protocol):
    """Callable decorator preserving wrapped sync or async function signatures."""

    def __call__[**P, R](self, fn: Callable[P, R]) -> Callable[P, R]: ...


def _bind_arguments[R, **P](
    fn: Callable[P, R],
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> dict[str, object]:
    """Bind call arguments into a dictionary without failing on unusual signatures."""
    try:
        sig = inspect.signature(fn)
        bound = sig.bind_partial(*args, **kwargs)
        bound.apply_defaults()
        return dict(bound.arguments)
    except Exception:
        return {"args": list(args), "kwargs": dict(kwargs)}


def _build_decorator(
    *,
    tracer_provider: _TracerProvider | Callable[[], _TracerProvider],
    name: str | None = None,
    kind: SpanKind | str = SpanKind.CHAIN,
    attributes: Mapping[str, object] | None = None,
    capture_input: bool = True,
    capture_output: bool = True,
) -> TraceDecorator:
    def decorator[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
        span_name = name or fn.__name__

        def _resolve_tracer() -> Tracer:
            provider = tracer_provider() if callable(tracer_provider) else tracer_provider
            return provider.tracer

        if inspect.iscoroutinefunction(fn):
            coro_fn = cast(Callable[P, Awaitable[object]], fn)

            @functools.wraps(fn)
            async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> object:
                input_payload: object = _bind_arguments(fn, args, kwargs) if capture_input else None
                tracer = _resolve_tracer()
                async with tracer.start_as_current_span(
                    span_name,
                    kind=kind,
                    attributes=attributes,
                    input_data=input_payload,
                ) as span:
                    result = await coro_fn(*args, **kwargs)
                    if capture_output:
                        span.set_output(result)
                    return result

            return cast(Callable[P, R], async_wrapper)

        @functools.wraps(fn)
        def sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            input_payload: object = _bind_arguments(fn, args, kwargs) if capture_input else None
            tracer = _resolve_tracer()
            with tracer.start_as_current_span(
                span_name,
                kind=kind,
                attributes=attributes,
                input_data=input_payload,
            ) as span:
                result = fn(*args, **kwargs)
                if capture_output:
                    span.set_output(result)
                return result

        return sync_wrapper

    return decorator


@overload
def trace[**P, R](fn: Callable[P, R]) -> Callable[P, R]: ...


@overload
def trace(
    fn: None = None,
    *,
    name: str | None = None,
    kind: SpanKind | str = SpanKind.CHAIN,
    attributes: Mapping[str, object] | None = None,
    capture_input: bool = True,
    capture_output: bool = True,
    client: _TracerProvider | None = None,
) -> TraceDecorator: ...


def trace[**P, R](
    fn: Callable[P, R] | None = None,
    *,
    name: str | None = None,
    kind: SpanKind | str = SpanKind.CHAIN,
    attributes: Mapping[str, object] | None = None,
    capture_input: bool = True,
    capture_output: bool = True,
    client: _TracerProvider | None = None,
) -> Callable[P, R] | TraceDecorator:
    """Trace a sync function or async coroutine using the active or specified AgentReplay client."""
    from agentreplay.client import get_default_client

    provider: _TracerProvider | Callable[[], _TracerProvider] = (
        client if client is not None else get_default_client
    )
    decorator = _build_decorator(
        tracer_provider=provider,
        name=name,
        kind=kind,
        attributes=attributes,
        capture_input=capture_input,
        capture_output=capture_output,
    )
    if fn is not None:
        return decorator(fn)
    return decorator
