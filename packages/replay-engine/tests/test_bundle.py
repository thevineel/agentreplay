"""Tests for canonical JSON hashing, replay bundle export, redaction, and tamper verification."""

from __future__ import annotations

import json
import uuid
from enum import StrEnum
from pathlib import Path

import pytest

from agentreplay import AgentReplay, SpanKind
from agentreplay.redaction import RedactionConfig
from agentreplay_contracts.models import (
    ArtifactRef,
    DependencySource,
    ErrorDetail,
    Event,
    ExecutionStatus,
    RedactionSummary,
    ReplayProvenance,
    Span,
    TokenUsage,
    Trace,
)
from agentreplay_contracts.validator import validate_document
from agentreplay_replay import (
    ArtifactChecksumError,
    ArtifactMissingError,
    BundleChecksumError,
    BundleSchemaError,
    ReplayBundleExporter,
    ReplayBundleLoader,
    build_dependency_manifest_only,
    canonical_json_bytes,
    canonical_sha256,
)

TRACE_ID = "01940f2a-3333-7000-8000-000000000003"
PROJECT_ID = "01940f2a-1111-7000-8000-000000000001"
SESSION_ID = "01940f2a-2222-7000-8000-000000000002"
ROOT_SPAN_ID = "01940f2a-4444-7000-8000-000000000010"
LLM_SPAN_ID = "01940f2a-4444-7000-8000-000000000020"
TOOL_SPAN_ID = "01940f2a-4444-7000-8000-000000000030"
ARTIFACT_ID = "550e8400-e29b-41d4-a716-446655440001"
EVENT_ID = "01940f2a-5555-7000-8000-000000000101"


class _SampleEnum(StrEnum):
    FAST = "fast"


def _make_trace_with_secrets() -> tuple[Trace, dict[str, object]]:
    raw_artifact_payload = {
        "messages": [
            {"role": "system", "content": "Help customer."},
            {
                "role": "user",
                "content": "My key is sk-proj-secretkey1234567890 and email alice@example.com",
            },
        ],
        "api_key": "raw-secret-api-key",
    }
    placeholder_sha = "0" * 64
    artifact_ref = ArtifactRef(
        artifact_id=ARTIFACT_ID,
        object_key=f"tenants/{PROJECT_ID}/{ARTIFACT_ID}.json",
        content_type="application/json",
        sha256_checksum=placeholder_sha,
        size_bytes=128,
        redacted=False,
    )

    trace = Trace(
        trace_id=TRACE_ID,
        project_id=PROJECT_ID,
        session_id=SESSION_ID,
        status=ExecutionStatus.ERROR,
        started_at="2026-12-28T10:00:00.000Z",
        ended_at="2026-12-28T10:00:01.250Z",
        root_span_id=ROOT_SPAN_ID,
        resource_attributes={
            "service.name": "support-agent",
            "authorization": "Bearer leaked-resource-token-9999",
        },
        redaction_summary=RedactionSummary(
            redacted=False,
            fields_redacted=0,
            rules_applied=(),
            strategy=None,
        ),
        spans=(
            Span(
                span_id=ROOT_SPAN_ID,
                trace_id=TRACE_ID,
                parent_span_id=None,
                kind=SpanKind.AGENT,
                name="customer_support_agent",
                status=ExecutionStatus.ERROR,
                started_at="2026-12-28T10:00:00.000Z",
                ended_at="2026-12-28T10:00:01.250Z",
                duration_ms=1250.0,
                attributes={"openinference.span.kind": "AGENT"},
                provider=None,
                model=None,
                usage=None,
                input={"email": "bob@example.com", "query": "check order"},
                output=None,
                error=ErrorDetail(
                    type="RuntimeError",
                    message="Tool refund_order failed",
                    stacktrace=None,
                    retryable=False,
                ),
                events=(),
                replay_provenance=ReplayProvenance(
                    dependency_source=DependencySource.RECORDED,
                    source_span_id=None,
                ),
            ),
            Span(
                span_id=LLM_SPAN_ID,
                trace_id=TRACE_ID,
                parent_span_id=ROOT_SPAN_ID,
                kind=SpanKind.LLM,
                name="generate_response",
                status=ExecutionStatus.OK,
                started_at="2026-12-28T10:00:00.050Z",
                ended_at="2026-12-28T10:00:00.550Z",
                duration_ms=500.0,
                attributes={"openinference.span.kind": "LLM"},
                provider="openai",
                model="gpt-4o-mini",
                usage=TokenUsage(
                    input_tokens=200,
                    output_tokens=60,
                    total_tokens=260,
                    estimated_cost_usd=0.00018,
                ),
                input=artifact_ref,
                output={"tool": "refund_order", "order_id": "ORD-42"},
                error=None,
                events=(),
                replay_provenance=ReplayProvenance(
                    dependency_source=DependencySource.RECORDED,
                    source_span_id=None,
                ),
            ),
            Span(
                span_id=TOOL_SPAN_ID,
                trace_id=TRACE_ID,
                parent_span_id=ROOT_SPAN_ID,
                kind=SpanKind.TOOL,
                name="refund_order",
                status=ExecutionStatus.ERROR,
                started_at="2026-12-28T10:00:00.600Z",
                ended_at="2026-12-28T10:00:01.200Z",
                duration_ms=600.0,
                attributes={
                    "openinference.span.kind": "TOOL",
                    "agentreplay.external_target": "https://payments.internal.example/refund",
                    "agentreplay.side_effect_tags": ["payment", "write_external"],
                    "api_key": "sk-ant-toolsecret1234567890",
                },
                provider="stripe",
                model=None,
                usage=None,
                input={"order_id": "ORD-42", "bearer": "Bearer tool-secret-token-1234"},
                output=None,
                error=ErrorDetail(
                    type="RuntimeError",
                    message="Failed with Bearer secret-error-token-56789 for bob@example.com",
                    stacktrace="Traceback: https://user:pw123@db.internal/app",
                    retryable=False,
                ),
                events=(
                    Event(
                        event_id=EVENT_ID,
                        span_id=TOOL_SPAN_ID,
                        event_type="tool.failed",
                        timestamp="2026-12-28T10:00:01.190Z",
                        payload={"token": "sk-proj-eventsecret1234567890"},
                        attributes={"secret": "evt-secret"},
                    ),
                ),
                replay_provenance=ReplayProvenance(
                    dependency_source=DependencySource.RECORDED,
                    source_span_id=None,
                ),
            ),
        ),
    )
    return trace, {ARTIFACT_ID: raw_artifact_payload}


def test_canonical_json_determinism_across_key_order_and_types() -> None:
    """Canonical serialization sorts dict keys recursively and handles UUID/Enum/sets/objects."""

    class _CustomObj:
        def __str__(self) -> str:
            return "custom-obj"

    uid = uuid.UUID(TRACE_ID)
    a = {
        "z": 1,
        "a": {"d": _SampleEnum.FAST, "b": uid, "tags": {"beta", "alpha"}, "obj": _CustomObj()},
    }
    b = {
        "a": {"b": str(uid), "tags": {"alpha", "beta"}, "d": "fast", "obj": "custom-obj"},
        "z": 1,
    }
    assert canonical_json_bytes(a) == canonical_json_bytes(b)
    assert canonical_sha256(a) == canonical_sha256(b)


def test_export_and_load_roundtrip_redacts_secrets_and_validates_contracts(tmp_path: Path) -> None:
    """Export scrubs all secrets, matches ReplayArtifact schema, and verifies checksums on load."""
    trace, raw_artifacts = _make_trace_with_secrets()
    exporter = ReplayBundleExporter(
        RedactionConfig(enabled=False)
    )  # Must still force enabled=True!
    bundle_1 = exporter.export(
        trace,
        raw_artifacts=raw_artifacts,
        bundle_id="01940f2a-9999-7000-8000-000000000999",
        exported_at="2026-12-28T10:05:00.000Z",
    )
    bundle_2 = exporter.export(
        trace,
        raw_artifacts=raw_artifacts,
        bundle_id="01940f2a-9999-7000-8000-000000000999",
        exported_at="2026-12-28T10:05:00.000Z",
    )

    assert bundle_1.bundle_sha256 == bundle_2.bundle_sha256
    assert bundle_1.redacted is True
    assert bundle_1.source_trace.redaction_summary.redacted is True
    assert bundle_1.source_trace.redaction_summary.fields_redacted >= 6

    serialized = json.dumps(bundle_1.model_dump(mode="json"))
    for leaked in (
        "sk-proj-secretkey1234567890",
        "raw-secret-api-key",
        "alice@example.com",
        "bob@example.com",
        "leaked-resource-token-9999",
        "sk-ant-toolsecret1234567890",
        "tool-secret-token-1234",
        "secret-error-token-56789",
        "pw123",
        "sk-proj-eventsecret1234567890",
        "evt-secret",
    ):
        assert leaked not in serialized

    # Verify JSON Schema + Pydantic v2 validation via packages/contracts
    js_errors, py_errors = validate_document(
        "replay-artifact.schema.json",
        bundle_1.model_dump(mode="json"),
    )
    assert not js_errors
    assert not py_errors

    # Verify ArtifactRef metadata updated cleanly to match redacted inline_artifacts entry
    inline_entry = bundle_1.inline_artifacts[ARTIFACT_ID]
    llm_input = bundle_1.source_trace.spans[1].input
    assert isinstance(llm_input, ArtifactRef | dict)
    llm_ref = ArtifactRef.model_validate(llm_input)
    assert llm_ref.sha256_checksum == inline_entry.sha256_checksum
    assert llm_ref.size_bytes == inline_entry.size_bytes
    assert llm_ref.redacted is True

    # Verify dependency manifest contents
    assert len(bundle_1.dependency_manifest) == 2
    assert bundle_1.dependency_manifest[0].external_target == "openai:gpt-4o-mini"
    assert bundle_1.dependency_manifest[0].artifact_id == ARTIFACT_ID
    assert bundle_1.dependency_manifest[1].side_effect_tags == ("payment", "write_external")

    # Round-trip file export & load verification
    bundle_file = tmp_path / "out" / "trace.agentreplay.json"
    exporter.export_to_file(
        trace,
        bundle_file,
        raw_artifacts=raw_artifacts,
        bundle_id="01940f2a-9999-7000-8000-000000000999",
        exported_at="2026-12-28T10:05:00.000Z",
    )
    loader = ReplayBundleLoader()
    loaded = loader.load_file(bundle_file)
    assert loaded.bundle_sha256 == bundle_1.bundle_sha256

    # verify_checksums=False skips digest verification
    loaded_unverified = loader.load_file(bundle_file, verify_checksums=False)
    assert loaded_unverified.bundle_id == bundle_1.bundle_id

    # build_dependency_manifest_only utility returns matching span entries (including no-target span)
    bare_tool = loaded.source_trace.spans[2].model_copy(
        update={
            "attributes": {},
            "provider": None,
            "model": None,
            "input": {"bare": True},
            "output": None,
        }
    )
    manifest_only = build_dependency_manifest_only([*loaded.source_trace.spans, bare_tool])
    assert len(manifest_only) == 3
    assert manifest_only[-1].external_target is None


def test_export_from_sdk_jsonl_file(tmp_path: Path) -> None:
    """Export directly from a local Python SDK JSONL file via export_from_jsonl."""
    trace_dir = tmp_path / "traces"
    with (
        AgentReplay(project="support-agent", local_mode=True, output_dir=trace_dir) as client,
        client.start_as_current_span("root_agent", kind=SpanKind.AGENT) as span,
    ):
        trace_id = span.trace_id
        with client.start_as_current_span(
            "lookup_tool",
            kind=SpanKind.TOOL,
            provider="crm",
        ) as child:
            child.set_input({"id": "123"})
            child.set_output({"ok": True})

    jsonl_path = trace_dir / f"{trace_id}.jsonl"
    bundle = ReplayBundleExporter().export_from_jsonl(jsonl_path)
    loaded = ReplayBundleLoader().load_dict(bundle.model_dump(mode="json"))
    assert loaded.source_trace.trace_id == trace_id
    assert len(loaded.dependency_manifest) == 1


def test_bundle_exporter_and_loader_reject_tampering_and_missing_artifacts(tmp_path: Path) -> None:
    """Tampered bundle, tampered artifact, missing artifact, and bad schema fail with explicit errors."""
    trace, raw_artifacts = _make_trace_with_secrets()
    exporter = ReplayBundleExporter()
    loader = ReplayBundleLoader()

    # Missing raw artifact referenced by ArtifactRef -> ArtifactMissingError
    with pytest.raises(ArtifactMissingError):
        exporter.export(trace, raw_artifacts={})

    # Invalid source trace dict -> BundleSchemaError
    with pytest.raises(BundleSchemaError):
        exporter.export({"schema_version": "1.0", "bad": True})

    # Exercise string/bytes non-JSON raw artifacts + model-only external target + output/event ArtifactRefs
    second_art_id = "550e8400-e29b-41d4-a716-446655440002"
    third_art_id = "550e8400-e29b-41d4-a716-446655440003"
    second_ref = ArtifactRef(
        artifact_id=second_art_id,
        object_key=f"tenants/{PROJECT_ID}/{second_art_id}.json",
        content_type="application/json",
        sha256_checksum="1" * 64,
        size_bytes=16,
        redacted=False,
    )
    third_ref = ArtifactRef(
        artifact_id=third_art_id,
        object_key=f"tenants/{PROJECT_ID}/{third_art_id}.json",
        content_type="application/json",
        sha256_checksum="2" * 64,
        size_bytes=16,
        redacted=False,
    )
    extra_spans = (
        trace.spans[0],
        trace.spans[1],
        trace.spans[2].model_copy(
            update={
                "attributes": {"agentreplay.side_effect_tags": ["email"]},
                "provider": None,
                "model": "custom-tool-model",
                "output": second_ref,
                "events": (trace.spans[2].events[0].model_copy(update={"payload": third_ref}),),
            }
        ),
    )
    enriched_trace = trace.model_copy(update={"spans": extra_spans})
    enriched_bundle = exporter.export(
        enriched_trace,
        raw_artifacts={
            ARTIFACT_ID: json.dumps(raw_artifacts[ARTIFACT_ID]).encode("utf-8"),
            second_art_id: b"plain raw artifact text",
            third_art_id: "{not-json-string",
        },
    )
    assert canonical_sha256(enriched_bundle) == canonical_sha256(
        enriched_bundle.model_dump(mode="json")
    )

    bundle = exporter.export(
        trace,
        raw_artifacts={ARTIFACT_ID: json.dumps(raw_artifacts[ARTIFACT_ID]).encode("utf-8")},
    )
    bundle_dict = bundle.model_dump(mode="json")

    # Non-dict bundle, wrong schema_version, and missing required field -> BundleSchemaError
    with pytest.raises(BundleSchemaError):
        loader.load_dict(["not", "an", "object"])

    bad_version = dict(bundle_dict, schema_version="2.0")
    with pytest.raises(BundleSchemaError):
        loader.load_dict(bad_version)

    missing_field = dict(bundle_dict)
    missing_field.pop("dependency_manifest")
    with pytest.raises(BundleSchemaError):
        loader.load_dict(missing_field)

    # Corrupt file JSON -> BundleSchemaError
    corrupt_path = tmp_path / "corrupt.agentreplay.json"
    corrupt_path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(BundleSchemaError):
        loader.load_file(corrupt_path)

    with pytest.raises(FileNotFoundError):
        loader.load_file(tmp_path / "does_not_exist.agentreplay.json")

    # Tamper source trace without updating bundle_sha256 -> BundleChecksumError
    tampered_bundle = json.loads(json.dumps(bundle_dict))
    tampered_bundle["source_trace"]["status"] = "ok"
    with pytest.raises(BundleChecksumError):
        loader.load_dict(tampered_bundle)

    # Tamper inline artifact payload (even if bundle_sha256 is recomputed) -> ArtifactChecksumError
    tampered_art = json.loads(json.dumps(bundle_dict))
    tampered_art["inline_artifacts"][ARTIFACT_ID]["payload"] = {"tampered": True}
    tampered_art["bundle_sha256"] = canonical_sha256(
        {k: v for k, v in tampered_art.items() if k != "bundle_sha256"}
    )
    with pytest.raises(ArtifactChecksumError):
        loader.load_dict(tampered_art)

    # Mismatched ArtifactRef checksum pointing to valid inline artifact -> ArtifactChecksumError
    mismatched_ref_bundle = json.loads(json.dumps(bundle_dict))
    mismatched_ref_bundle["source_trace"]["spans"][1]["input"]["sha256_checksum"] = "f" * 64
    mismatched_ref_bundle["bundle_sha256"] = canonical_sha256(
        {k: v for k, v in mismatched_ref_bundle.items() if k != "bundle_sha256"}
    )
    with pytest.raises(ArtifactChecksumError, match="does not match"):
        loader.load_dict(mismatched_ref_bundle)

    # Missing ArtifactRef entry in inline_artifacts -> ArtifactMissingError
    missing_ref_bundle = json.loads(json.dumps(bundle_dict))
    missing_ref_bundle["inline_artifacts"] = {}
    missing_ref_bundle["bundle_sha256"] = canonical_sha256(
        {k: v for k, v in missing_ref_bundle.items() if k != "bundle_sha256"}
    )
    with pytest.raises(ArtifactMissingError):
        loader.load_dict(missing_ref_bundle)
