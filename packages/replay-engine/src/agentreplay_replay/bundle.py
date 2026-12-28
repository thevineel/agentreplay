"""Canonical JSON hashing and sanitized `.agentreplay.json` bundle export & verification."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from agentreplay.context import generate_uuid7
from agentreplay.reader import load_trace_jsonl
from agentreplay.redaction import RedactionConfig, Redactor
from agentreplay_contracts.models import (
    SCHEMA_VERSION,
    ArtifactRef,
    DependencyManifestItem,
    DependencySource,
    ErrorDetail,
    Event,
    InlineArtifactEntry,
    JsonValue,
    PayloadValue,
    RedactionSummary,
    ReplayArtifact,
    Span,
    SpanKind,
    Trace,
)
from agentreplay_contracts.validator import SCHEMAS_DIR, validate_document
from agentreplay_replay.exceptions import (
    ArtifactChecksumError,
    ArtifactMissingError,
    BundleChecksumError,
    BundleSchemaError,
)

_MANIFEST_SPAN_KINDS: frozenset[SpanKind] = frozenset(
    {
        SpanKind.LLM,
        SpanKind.TOOL,
        SpanKind.RETRIEVER,
        SpanKind.EMBEDDING,
    }
)


def _to_canonical_value(value: object) -> JsonValue:
    """Recursively normalize Python/Pydantic/Mapping values into JSON-sortable primitives."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Enum):
        enum_val: object = value.value
        if isinstance(enum_val, bool | int | float | str) or enum_val is None:
            return enum_val
        return str(enum_val)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, BaseModel):
        return _to_canonical_value(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        normalized_dict: dict[str, JsonValue] = {}
        for k in sorted(value.keys(), key=lambda item: str(item)):
            normalized_dict[str(k)] = _to_canonical_value(value[k])
        return normalized_dict
    if isinstance(value, list | tuple):
        return [_to_canonical_value(item) for item in value]
    if isinstance(value, set | frozenset):
        sorted_items = sorted(value, key=lambda item: str(item))
        return [_to_canonical_value(item) for item in sorted_items]
    return str(value)


def canonical_json_bytes(value: object) -> bytes:
    """Serialize any JSON-compatible value into deterministic, sorted-key UTF-8 JSON bytes."""
    normalized = _to_canonical_value(value)
    encoded = json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return encoded.encode("utf-8")


def canonical_sha256(value: object) -> str:
    """Compute lowercase 64-character hex SHA-256 over canonical UTF-8 JSON bytes."""
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _compute_bundle_sha256(bundle_dict: Mapping[str, object]) -> str:
    payload_without_digest = {k: v for k, v in bundle_dict.items() if k != "bundle_sha256"}
    return canonical_sha256(payload_without_digest)


def _decode_raw_artifact(raw_value: object) -> object:
    if isinstance(raw_value, bytes | bytearray):
        text = bytes(raw_value).decode("utf-8")
        try:
            return json.loads(text)
        except ValueError:
            return text
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if (stripped.startswith("{") and stripped.endswith("}")) or (
            stripped.startswith("[") and stripped.endswith("]")
        ):
            try:
                return json.loads(stripped)
            except ValueError:
                return raw_value
    return raw_value


_ARTIFACT_REF_KEYS: frozenset[str] = frozenset(
    {
        "artifact_id",
        "object_key",
        "content_type",
        "sha256_checksum",
        "size_bytes",
        "redacted",
    }
)


def extract_artifact_ref(value: object) -> ArtifactRef | None:
    """Return an ArtifactRef if `value` is an ArtifactRef model or matching dict, else None."""
    if isinstance(value, ArtifactRef):
        return value
    if isinstance(value, Mapping) and set(value.keys()) == _ARTIFACT_REF_KEYS:
        try:
            return ArtifactRef.model_validate(value)
        except ValidationError:
            return None
    return None


def _collect_artifact_refs(trace: Trace) -> list[ArtifactRef]:
    refs: list[ArtifactRef] = []
    for span in trace.spans:
        in_ref = extract_artifact_ref(span.input)
        if in_ref is not None:
            refs.append(in_ref)
        out_ref = extract_artifact_ref(span.output)
        if out_ref is not None:
            refs.append(out_ref)
        for evt in span.events:
            evt_ref = extract_artifact_ref(evt.payload)
            if evt_ref is not None:
                refs.append(evt_ref)
    return refs


def _extract_side_effect_tags(attributes: Mapping[str, object]) -> tuple[str, ...]:
    raw_tags = attributes.get("agentreplay.side_effect_tags")
    if raw_tags is None:
        raw_tags = attributes.get("side_effect_tags")
    if not isinstance(raw_tags, list | tuple):
        return ()
    cleaned = {str(tag).strip().lower() for tag in raw_tags if tag is not None and str(tag).strip()}
    return tuple(sorted(cleaned))


def _extract_external_target(span: Span) -> str | None:
    for attr_key in ("agentreplay.external_target", "http.url", "url.full"):
        val = span.attributes.get(attr_key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    if span.provider and span.model:
        return f"{span.provider}:{span.model}"
    if span.provider:
        return span.provider
    if span.model:
        return span.model
    return None


class ReplayBundleExporter:
    """Exports a sanitized, checksummed `.agentreplay.json` bundle from a Trace + artifacts."""

    def __init__(self, redaction_config: RedactionConfig | None = None) -> None:
        cfg = redaction_config or RedactionConfig()
        if not cfg.enabled:
            cfg = cfg.model_copy(update={"enabled": True})
        self.redaction_config = cfg

    def export(
        self,
        trace: Trace | Mapping[str, Any],
        *,
        raw_artifacts: Mapping[str, object] | None = None,
        bundle_id: str | None = None,
        exported_at: str | None = None,
    ) -> ReplayArtifact:
        """Sanitize all spans/events/artifacts, build dependency manifest, and sign SHA-256."""
        try:
            source_trace = trace if isinstance(trace, Trace) else Trace.model_validate(trace)
        except ValidationError as exc:
            msg = f"Invalid source trace for replay bundle export: {exc}"
            raise BundleSchemaError(msg) from exc

        redactor = Redactor(
            self.redaction_config.model_copy(
                update={
                    "enabled": True,
                    "max_payload_bytes": max(self.redaction_config.max_payload_bytes, 64),
                }
            )
        )
        artifacts_input = dict(raw_artifacts or {})

        # Ensure every ArtifactRef in spans/events has a corresponding payload to bundle.
        referenced_refs = _collect_artifact_refs(source_trace)
        for ref in referenced_refs:
            if ref.artifact_id not in artifacts_input:
                msg = (
                    f"Referenced artifact {ref.artifact_id!r} ({ref.object_key}) was not "
                    "supplied for inline replay bundling."
                )
                raise ArtifactMissingError(msg)

        # Redact all inline artifacts first (without truncation so full fixtures survive)
        # and update checksums + sizes to match sanitized canonical bytes.
        inline_artifacts: dict[str, InlineArtifactEntry] = {}
        updated_ref_meta: dict[str, tuple[str, int]] = {}
        for art_id in sorted(artifacts_input.keys()):
            decoded = _decode_raw_artifact(artifacts_input[art_id])
            sanitized_payload, _ = redactor.redact_with_stats(
                decoded,
                is_payload=True,
                apply_truncation=False,
            )
            canonical_bytes = canonical_json_bytes(sanitized_payload)
            digest = hashlib.sha256(canonical_bytes).hexdigest()
            size_bytes = len(canonical_bytes)
            inline_artifacts[art_id] = InlineArtifactEntry(
                content_type="application/json",
                sha256_checksum=digest,
                size_bytes=size_bytes,
                redacted=True,
                payload=sanitized_payload,
            )
            updated_ref_meta[art_id] = (digest, size_bytes)

        def sanitize_payload(payload: PayloadValue) -> PayloadValue:
            ref = extract_artifact_ref(payload)
            if ref is not None:
                digest, size_bytes = updated_ref_meta[ref.artifact_id]
                return ref.model_copy(
                    update={
                        "sha256_checksum": digest,
                        "size_bytes": size_bytes,
                        "redacted": True,
                    }
                )
            sanitized_val, _ = redactor.redact_with_stats(
                payload,
                is_payload=True,
                apply_truncation=True,
            )
            return sanitized_val

        def sanitize_attributes(attrs: Mapping[str, object]) -> dict[str, Any]:
            clean_attrs: dict[str, Any] = {}
            for k, v in attrs.items():
                attr_val, _ = redactor.redact_attribute(str(k), v)
                clean_attrs[str(k)] = attr_val
            return clean_attrs

        redacted_spans: list[Span] = []
        dependency_manifest: list[DependencyManifestItem] = []

        for span in source_trace.spans:
            clean_input = sanitize_payload(span.input)
            clean_output = sanitize_payload(span.output)
            clean_attrs = sanitize_attributes(span.attributes)

            clean_error: ErrorDetail | None = None
            if span.error is not None:
                (_, clean_msg, clean_tb), _ = redactor.redact_error(
                    span.error.type,
                    span.error.message,
                    span.error.stacktrace,
                )
                clean_error = span.error.model_copy(
                    update={"message": clean_msg, "stacktrace": clean_tb}
                )

            clean_events: list[Event] = []
            for evt in span.events:
                clean_evt_payload = sanitize_payload(evt.payload)
                clean_evt_attrs = sanitize_attributes(evt.attributes)
                clean_events.append(
                    evt.model_copy(
                        update={
                            "payload": clean_evt_payload,
                            "attributes": clean_evt_attrs,
                        }
                    )
                )

            clean_span = span.model_copy(
                update={
                    "attributes": clean_attrs,
                    "input": clean_input,
                    "output": clean_output,
                    "error": clean_error,
                    "events": tuple(clean_events),
                }
            )
            redacted_spans.append(clean_span)

            if clean_span.kind in _MANIFEST_SPAN_KINDS or clean_span.provider is not None:
                manifest_artifact_id: str | None = None
                out_ref = extract_artifact_ref(clean_span.output)
                in_ref = extract_artifact_ref(clean_span.input)
                if out_ref is not None:
                    manifest_artifact_id = out_ref.artifact_id
                elif in_ref is not None:
                    manifest_artifact_id = in_ref.artifact_id

                external_target = _extract_external_target(clean_span)
                side_effect_tags = _extract_side_effect_tags(clean_span.attributes)
                input_digest = canonical_sha256(clean_span.input)[:16]
                target_part = external_target or clean_span.name
                cache_key = f"{clean_span.kind.value}:{target_part}:{input_digest}"

                dependency_manifest.append(
                    DependencyManifestItem(
                        span_id=clean_span.span_id,
                        span_name=clean_span.name,
                        kind=clean_span.kind,
                        dependency_source=DependencySource.RECORDED,
                        artifact_id=manifest_artifact_id,
                        external_target=external_target,
                        side_effect_tags=side_effect_tags,
                        cache_key=cache_key,
                    )
                )

        clean_resource_attrs = sanitize_attributes(source_trace.resource_attributes)

        prev_summary = source_trace.redaction_summary
        merged_rules = sorted(
            {
                *(r for r in prev_summary.rules_applied if r),
                *(r for r in redactor.stats.rules_applied if r),
            }
        )
        merged_summary = RedactionSummary(
            redacted=True,
            fields_redacted=prev_summary.fields_redacted + redactor.stats.total_redactions,
            rules_applied=tuple(merged_rules),
            strategy=prev_summary.strategy or redactor.strategy_name,
        )

        sanitized_trace = source_trace.model_copy(
            update={
                "spans": tuple(redacted_spans),
                "resource_attributes": clean_resource_attrs,
                "redaction_summary": merged_summary,
            }
        )

        resolved_bundle_id = bundle_id or generate_uuid7()
        resolved_exported_at = exported_at or datetime.now(UTC).isoformat().replace("+00:00", "Z")

        unsigned_payload: dict[str, object] = {
            "schema_version": SCHEMA_VERSION,
            "bundle_id": resolved_bundle_id,
            "exported_at": resolved_exported_at,
            "redacted": True,
            "source_trace": sanitized_trace.model_dump(mode="json"),
            "inline_artifacts": {
                k: entry.model_dump(mode="json") for k, entry in inline_artifacts.items()
            },
            "dependency_manifest": [item.model_dump(mode="json") for item in dependency_manifest],
        }
        bundle_sha256 = _compute_bundle_sha256(unsigned_payload)
        unsigned_payload["bundle_sha256"] = bundle_sha256

        return ReplayArtifact.model_validate(unsigned_payload)

    def export_from_jsonl(
        self,
        jsonl_path: str | Path,
        *,
        line_index: int = -1,
        raw_artifacts: Mapping[str, object] | None = None,
    ) -> ReplayArtifact:
        """Load a recorded JSONL trace file and export a sanitized `.agentreplay.json` bundle."""
        trace = load_trace_jsonl(jsonl_path, line_index=line_index)
        return self.export(trace, raw_artifacts=raw_artifacts)

    def export_to_file(
        self,
        trace: Trace | Mapping[str, Any],
        output_path: str | Path,
        *,
        raw_artifacts: Mapping[str, object] | None = None,
        bundle_id: str | None = None,
        exported_at: str | None = None,
    ) -> ReplayArtifact:
        """Export bundle and write formatted JSON to `output_path`."""
        bundle = self.export(
            trace,
            raw_artifacts=raw_artifacts,
            bundle_id=bundle_id,
            exported_at=exported_at,
        )
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(bundle.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return bundle


class ReplayBundleLoader:
    """Loads `.agentreplay.json` bundles and strictly verifies schema & SHA-256 integrity."""

    def load_dict(
        self,
        raw_bundle: object,
        *,
        verify_checksums: bool = True,
    ) -> ReplayArtifact:
        """Validate schema v1.0, bundle digest, and inline artifact checksums/references."""
        if not isinstance(raw_bundle, Mapping):
            raise BundleSchemaError("Replay bundle must be a JSON object.")

        if raw_bundle.get("schema_version") != SCHEMA_VERSION:
            msg = (
                f"Unsupported replay bundle schema_version={raw_bundle.get('schema_version')!r}; "
                f"expected {SCHEMA_VERSION!r}."
            )
            raise BundleSchemaError(msg)

        raw_dict = dict(raw_bundle)

        if SCHEMAS_DIR.is_dir():
            js_errors, _ = validate_document("replay-artifact.schema.json", raw_dict)
            if js_errors:
                raise BundleSchemaError(
                    "Replay bundle failed JSON Schema validation: " + "; ".join(js_errors)
                )

        try:
            bundle = ReplayArtifact.model_validate(raw_dict)
        except ValidationError as exc:
            msg = f"Replay bundle failed contract model validation: {exc}"
            raise BundleSchemaError(msg) from exc

        if not verify_checksums:
            return bundle

        expected_bundle_sha = _compute_bundle_sha256(raw_dict)
        if bundle.bundle_sha256 != expected_bundle_sha:
            msg = (
                f"Bundle SHA-256 verification failed: expected {expected_bundle_sha}, "
                f"got {bundle.bundle_sha256}."
            )
            raise BundleChecksumError(msg)

        for artifact_id, entry in bundle.inline_artifacts.items():
            raw_bytes = canonical_json_bytes(entry.payload)
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            actual_size = len(raw_bytes)
            if actual_sha != entry.sha256_checksum or actual_size != entry.size_bytes:
                msg = (
                    f"Inline artifact {artifact_id!r} failed integrity check "
                    f"(expected sha={entry.sha256_checksum}, size={entry.size_bytes}; "
                    f"actual sha={actual_sha}, size={actual_size})."
                )
                raise ArtifactChecksumError(msg)

        for ref in _collect_artifact_refs(bundle.source_trace):
            if ref.artifact_id not in bundle.inline_artifacts:
                msg = (
                    f"Referenced ArtifactRef {ref.artifact_id!r} ({ref.object_key}) "
                    "is missing from bundle.inline_artifacts."
                )
                raise ArtifactMissingError(msg)
            entry = bundle.inline_artifacts[ref.artifact_id]
            if ref.sha256_checksum != entry.sha256_checksum:
                msg = (
                    f"ArtifactRef {ref.artifact_id!r} checksum {ref.sha256_checksum} "
                    f"does not match inline entry {entry.sha256_checksum}."
                )
                raise ArtifactChecksumError(msg)

        return bundle

    def load_file(
        self,
        path: str | Path,
        *,
        verify_checksums: bool = True,
    ) -> ReplayArtifact:
        """Read `.agentreplay.json` file from disk and validate schema & checksums."""
        target = Path(path)
        if not target.is_file():
            msg = f"Replay bundle file not found: {target}"
            raise FileNotFoundError(msg)
        try:
            parsed: object = json.loads(target.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            msg = f"Malformed JSON in replay bundle {target}: {exc}"
            raise BundleSchemaError(msg) from exc
        return self.load_dict(parsed, verify_checksums=verify_checksums)


def build_dependency_manifest_only(spans: Sequence[Span]) -> tuple[DependencyManifestItem, ...]:
    """Utility constructing manifest metadata for a sequence of contract spans."""
    manifest: list[DependencyManifestItem] = []
    for span in spans:
        if span.kind not in _MANIFEST_SPAN_KINDS and span.provider is None:
            continue
        manifest_art_id: str | None = None
        out_ref = extract_artifact_ref(span.output)
        in_ref = extract_artifact_ref(span.input)
        if out_ref is not None:
            manifest_art_id = out_ref.artifact_id
        elif in_ref is not None:
            manifest_art_id = in_ref.artifact_id
        external_target = _extract_external_target(span)
        input_digest = canonical_sha256(span.input)[:16]
        manifest.append(
            DependencyManifestItem(
                span_id=span.span_id,
                span_name=span.name,
                kind=span.kind,
                dependency_source=span.replay_provenance.dependency_source,
                artifact_id=manifest_art_id,
                external_target=external_target,
                side_effect_tags=_extract_side_effect_tags(span.attributes),
                cache_key=f"{span.kind.value}:{external_target or span.name}:{input_digest}",
            )
        )
    return tuple(manifest)
