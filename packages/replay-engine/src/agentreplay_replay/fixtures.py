"""Deterministic fixture indexing and mock/recorded/live resolution for replay."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import cast

from agentreplay_contracts.models import (
    DependencySource,
    ErrorDetail,
    JsonValue,
    PayloadValue,
    ReplayArtifact,
    ReplayConfig,
    Span,
    SpanKind,
    SpanOverride,
)
from agentreplay_replay.bundle import canonical_sha256, extract_artifact_ref
from agentreplay_replay.exceptions import ArtifactMissingError


@dataclass(frozen=True, slots=True)
class SpanFixture:
    """Resolved input/output/error fixture for a single span or replay override."""

    span_id: str | None
    span_name: str
    kind: SpanKind | None
    input_hash: str | None
    resolved_input: JsonValue
    resolved_output: JsonValue
    error: ErrorDetail | None
    dependency_source: DependencySource
    source_span_id: str | None
    override_reason: str | None = None


class FixtureStore:
    """Indexes verified bundle spans/inline_artifacts and resolves span replay fixtures."""

    def __init__(
        self,
        bundle: ReplayArtifact,
        config: ReplayConfig | None = None,
    ) -> None:
        self.bundle = bundle
        self.config = config
        self._overrides: dict[str, SpanOverride] = (
            dict(config.span_overrides) if config is not None else {}
        )

        self._by_span_id: dict[str, SpanFixture] = {}
        self._by_span_name: dict[str, list[SpanFixture]] = defaultdict(list)
        self._by_input_hash: dict[tuple[str, str], list[SpanFixture]] = defaultdict(list)

        for span in bundle.source_trace.spans:
            fixture = self._build_recorded_fixture(span)
            self._by_span_id[span.span_id] = fixture
            self._by_span_name[span.name].append(fixture)
            if fixture.input_hash is not None:
                self._by_input_hash[(span.name, fixture.input_hash)].append(fixture)

    def _dereference_payload(self, payload: PayloadValue) -> JsonValue:
        ref = extract_artifact_ref(payload)
        if ref is not None:
            entry = self.bundle.inline_artifacts.get(ref.artifact_id)
            if entry is None:
                msg = f"ArtifactRef {ref.artifact_id!r} missing from bundle.inline_artifacts."
                raise ArtifactMissingError(msg)
            return entry.payload
        return cast(JsonValue, payload)

    def _build_recorded_fixture(self, span: Span) -> SpanFixture:
        resolved_in = self._dereference_payload(span.input)
        resolved_out = self._dereference_payload(span.output)
        input_hash = canonical_sha256(resolved_in)
        return SpanFixture(
            span_id=span.span_id,
            span_name=span.name,
            kind=span.kind,
            input_hash=input_hash,
            resolved_input=resolved_in,
            resolved_output=resolved_out,
            error=span.error,
            dependency_source=DependencySource.RECORDED,
            source_span_id=span.span_id,
        )

    def get_override(
        self,
        *,
        span_id: str | None = None,
        span_name: str | None = None,
    ) -> SpanOverride | None:
        """Look up an explicit SpanOverride matching `span_id` first, then `span_name`."""
        if span_id and span_id in self._overrides:
            return self._overrides[span_id]
        if span_name and span_name in self._overrides:
            return self._overrides[span_name]
        return None

    def resolve_span(
        self,
        *,
        span_id: str | None = None,
        span_name: str | None = None,
        input_payload: object = None,
    ) -> SpanFixture | None:
        """Resolve fixture output/override with provenance tagging (`recorded`|`mocked`|`live`)."""
        base_fixture = self._find_recorded_fixture(
            span_id=span_id,
            span_name=span_name,
            input_payload=input_payload,
        )

        target_name = span_name or (base_fixture.span_name if base_fixture else None)
        target_id = span_id or (base_fixture.span_id if base_fixture else None)
        override = self.get_override(span_id=target_id, span_name=target_name)

        if override is not None:
            if override.dependency_source == DependencySource.MOCKED:
                mock_out = self._dereference_payload(override.mock_payload)
                return SpanFixture(
                    span_id=target_id,
                    span_name=target_name or "mocked_span",
                    kind=base_fixture.kind if base_fixture else None,
                    input_hash=base_fixture.input_hash if base_fixture else None,
                    resolved_input=base_fixture.resolved_input if base_fixture else None,
                    resolved_output=mock_out,
                    error=None,
                    dependency_source=DependencySource.MOCKED,
                    source_span_id=base_fixture.source_span_id if base_fixture else None,
                    override_reason=override.reason,
                )

            if override.dependency_source == DependencySource.LIVE:
                return SpanFixture(
                    span_id=target_id,
                    span_name=target_name or "live_span",
                    kind=base_fixture.kind if base_fixture else None,
                    input_hash=base_fixture.input_hash if base_fixture else None,
                    resolved_input=base_fixture.resolved_input if base_fixture else None,
                    resolved_output=None,
                    error=None,
                    dependency_source=DependencySource.LIVE,
                    source_span_id=base_fixture.source_span_id if base_fixture else None,
                    override_reason=override.reason,
                )

        return base_fixture

    def _find_recorded_fixture(
        self,
        *,
        span_id: str | None,
        span_name: str | None,
        input_payload: object,
    ) -> SpanFixture | None:
        if span_id and span_id in self._by_span_id:
            return self._by_span_id[span_id]
        if span_name and input_payload is not None:
            digest = canonical_sha256(input_payload)
            hashed_matches = self._by_input_hash.get((span_name, digest))
            if hashed_matches:
                return hashed_matches[0]
        if span_name and span_name in self._by_span_name:
            return self._by_span_name[span_name][0]
        return None
