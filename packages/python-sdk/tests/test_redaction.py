"""Comprehensive tests for SDK-side zero-leakage redaction engine and policies."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from pydantic import BaseModel

from agentreplay import (
    AgentReplay,
    ConfigurationError,
    InMemoryTraceSink,
    RedactionConfig,
    Redactor,
    SpanKind,
)
from agentreplay_contracts.validator import validate_document


@dataclass
class _TicketData:
    ticket_id: str
    password: str


class _CustomerModel(BaseModel):
    customer_id: str
    email: str


class _BrokenRepr:
    def __repr__(self) -> str:
        raise RuntimeError("broken repr")


def _join(*parts: str) -> str:
    return "".join(parts)


def test_nested_keys_and_stringified_json_redaction() -> None:
    redactor = Redactor()
    secret_val = _join("sk-", "live-", "abcdef1234567890")
    tool_args = json.dumps(
        {
            "customer": {"email": "alice@example.com", "Authorization": "Bearer tok_xyz_123456"},
            "api_key": secret_val,
            "order_id": "ORD-12345",
        }
    )

    payload: dict[str, object] = {
        "PASSWORD": "my-password-123",
        "Set-Cookie": "session=abc",
        "x-api-key": "raw-header",
        "nested": [
            {"private_key": "pem-data", "credit_card": "4111-1111-1111-1111"},
            ("cvv", {"SSN": "123-45-6789", "max_tokens": 512}),
        ],
        "tool_arguments": tool_args,
        "safe_count": 42,
    }

    redacted = cast(dict[str, object], redactor.redact(payload))
    assert redacted["PASSWORD"] == "[REDACTED]"
    assert redacted["Set-Cookie"] == "[REDACTED]"
    assert redacted["x-api-key"] == "raw-header"  # not in default redact_keys unless configured
    assert redacted["safe_count"] == 42

    nested = cast(list[object], redacted["nested"])
    first_item = cast(dict[str, object], nested[0])
    assert first_item["private_key"] == "[REDACTED]"
    assert first_item["credit_card"] == "[REDACTED]"

    second_item = cast(list[object], nested[1])
    inner_map = cast(dict[str, object], second_item[1])
    assert inner_map["SSN"] == "[REDACTED]"
    assert inner_map["max_tokens"] == 512

    reparsed_args = cast(dict[str, object], json.loads(cast(str, redacted["tool_arguments"])))
    assert reparsed_args["api_key"] == "[REDACTED]"
    assert reparsed_args["order_id"] == "ORD-12345"
    customer = cast(dict[str, object], reparsed_args["customer"])
    assert customer["email"] == "[REDACTED]"
    assert customer["Authorization"] == "[REDACTED]"

    assert redactor.stats.redacted_fields_count >= 5
    assert "key:password" in redactor.stats.rules_applied
    assert "key:set_cookie" in redactor.stats.rules_applied


def test_all_builtin_and_custom_patterns() -> None:
    openai_val = _join("sk-", "proj-", "OpenAITestKey12345678")
    anthropic_val = _join("sk-", "ant-", "api03-AnthropicTest99999")
    google_val = _join("AIza", "SyDummyGoogleApiKey1234567890abcd")
    jwt_val = _join("eyJhbGciOiJIUzI1NiJ9", ".", "eyJzdWIiOiJ1c3JfMSJ9", ".", "sigAbCdEf123456")
    bearer_val = _join("Bearer ", "my_secret_bearer_token_999")
    card_val = _join("4532", "-", "0151", "-", "1283", "-", "0366")
    phone_val = "+1 (415) 555-0199"
    email_val = "support.user+vip@example.org"
    custom_val = "EMP-998877"

    config = RedactionConfig(
        redact_patterns=[
            "email",
            "phone",
            "bearer_token",
            "jwt",
            "credit_card",
            "openai_key",
            "anthropic_key",
            "google_api_key",
            r"\bEMP-\d{6}\b",
        ]
    )
    redactor = Redactor(config)

    text = (
        f"email={email_val} phone={phone_val} auth={bearer_val} "
        f"jwt={jwt_val} cc={card_val} oai={openai_val} "
        f"ant={anthropic_val} goog={google_val} emp={custom_val} "
        "db=postgresql://admin:dbpass123@db.local:5432/app"
    )
    cleaned = cast(str, redactor.redact(text))

    for raw_secret in (
        email_val,
        phone_val,
        "my_secret_bearer_token_999",
        jwt_val,
        card_val,
        openai_val,
        anthropic_val,
        google_val,
        custom_val,
        "dbpass123",
    ):
        assert raw_secret not in cleaned

    assert "Bearer [REDACTED]" in cleaned
    assert "postgresql://admin:[REDACTED]@db.local:5432/app" in cleaned
    assert redactor.stats.redacted_patterns_count >= 9
    for rule_name in (
        "pattern:email",
        "pattern:phone",
        "pattern:bearer_token",
        "pattern:jwt",
        "pattern:credit_card",
        "pattern:openai_key",
        "pattern:anthropic_key",
        "pattern:google_api_key",
        "pattern:url_credentials",
    ):
        assert rule_name in redactor.stats.rules_applied

    with pytest.raises(ConfigurationError):
        RedactionConfig(redact_patterns=["[invalid-regex"])

    with pytest.raises(ConfigurationError):
        RedactionConfig(redact_patterns=[""])


def test_exception_and_stream_chunk_redaction() -> None:
    redactor = Redactor()
    leaked_key = _join("sk-", "ant-", "secret999999999999")
    bearer = _join("Bearer ", "stream_secret_token_42")

    (exc_type, clean_msg, clean_tb), stats = redactor.redact_error(
        "HTTPError",
        f"Failed calling https://user:pw123@api.local with {bearer}",
        f"Traceback:\n  File 'x.py', line 1\nKeyError: {leaked_key}",
    )
    assert exc_type == "HTTPError"
    assert "pw123" not in clean_msg
    assert "stream_secret_token_42" not in clean_msg
    assert leaked_key not in (clean_tb or "")
    assert stats.redacted_patterns_count >= 3

    scrubbed_chunk = redactor.redact_stream_chunk(f"Token is {bearer} for user@test.io")
    assert "stream_secret_token_42" not in scrubbed_chunk
    assert "user@test.io" not in scrubbed_chunk
    assert redactor.redact_stream_chunk("") == ""

    small_redactor = Redactor(RedactionConfig(max_payload_bytes=64))
    truncated_chunk = small_redactor.redact_stream_chunk("a" * 200)
    assert len(truncated_chunk.encode("utf-8")) <= 64
    assert small_redactor.stats.truncated is True


def test_allowlist_keys_mode() -> None:
    config = RedactionConfig(allowlist_keys=["ticket_id", "status", "metadata", "tags"])
    redactor = Redactor(config)
    assert redactor.strategy_name == "allowlist_v1"

    payload: dict[str, object] = {
        "ticket_id": "TKT-777",
        "status": "open",
        "customer_email": "hidden@example.com",
        "metadata": {
            "status": "triaged",
            "internal_secret": "do-not-leak",
        },
    }
    redacted = cast(dict[str, object], redactor.redact(payload))
    assert redacted["ticket_id"] == "TKT-777"
    assert redacted["status"] == "open"
    assert redacted["customer_email"] == "[REDACTED]"

    metadata = cast(dict[str, object], redacted["metadata"])
    assert metadata["status"] == "triaged"
    assert metadata["internal_secret"] == "[REDACTED]"

    attr_blocked, _ = redactor.redact_attribute("user_secret", "abc")
    assert attr_blocked == "[REDACTED]"
    attr_list, _ = redactor.redact_attribute("tags", ["a", {"nested": "b"}])
    assert isinstance(attr_list, list)
    assert attr_list[0] == "a"
    assert isinstance(attr_list[1], str)
    assert "allowlist_keys" in redactor.stats.rules_applied


def test_inline_assignment_and_disabled_edge_cases() -> None:
    redactor = Redactor()
    inline = cast(str, redactor.redact("Connecting with api_key=rawInlineSecret123"))
    assert "rawInlineSecret123" not in inline
    assert "pattern:inline_assignment" in redactor.stats.rules_applied

    disabled = Redactor(RedactionConfig(enabled=False))
    attr_val, attr_stats = disabled.redact_attribute("password", "keep-attr")
    assert attr_val == "keep-attr"
    assert attr_stats.total_redactions == 0
    err_tuple, err_stats = disabled.redact_error("Err", "secret=raw", "tb")
    assert err_tuple == ("Err", "secret=raw", "tb")
    assert err_stats.total_redactions == 0


def test_drop_payloads_metadata_only_mode() -> None:
    sink = InMemoryTraceSink()
    client = AgentReplay(
        project="meta-only",
        sink=sink,
        redaction=RedactionConfig(drop_payloads=True),
    )

    with client.start_as_current_span(
        "agent_step",
        kind=SpanKind.LLM,
        provider="openai",
        model="gpt-4.1-mini",
        input_data={"prompt": "Secret user prompt"},
    ) as span:
        span.set_usage(100, 50, cost_usd=0.001)
        span.set_attribute("custom.stage", "prod")
        span.add_event("tool.call", {"secret_arg": "123"}, attributes={"tool": "search"})
        span.set_output({"answer": "Secret assistant answer"})

    assert len(sink.spans) == 1
    assert len(sink.traces) == 1

    span_dict = sink.spans[0]
    assert span_dict["input"] is None
    assert span_dict["output"] is None
    events = cast(list[dict[str, object]], span_dict["events"])
    assert events[0]["payload"] is None
    assert cast(dict[str, object], events[0]["attributes"])["tool"] == "search"

    # Hierarchy, timing, usage, and safe attributes remain intact.
    assert span_dict["status"] == "ok"
    assert cast(float, span_dict["duration_ms"]) >= 0.0
    assert cast(dict[str, object], span_dict["usage"])["total_tokens"] == 150
    assert cast(dict[str, object], span_dict["attributes"])["custom.stage"] == "prod"

    trace_dict = sink.traces[0]
    summary = cast(dict[str, object], trace_dict["redaction_summary"])
    assert summary["redacted"] is True
    assert cast(int, summary["fields_redacted"]) >= 3
    assert "drop_payloads" in cast(list[str], summary["rules_applied"])
    assert summary["strategy"] == "drop_payloads_v1"

    js_errors, py_errors = validate_document("trace.schema.json", trace_dict)
    assert js_errors == ()
    assert py_errors == ()


def test_max_payload_bytes_truncation_and_non_json_types() -> None:
    redactor = Redactor(RedactionConfig(max_payload_bytes=128))

    big_str = "é" * 200
    trunc_str = cast(dict[str, object], redactor.redact(big_str))
    assert trunc_str["_truncated"] is True
    assert trunc_str["_original_bytes"] == len(big_str.encode("utf-8"))
    assert isinstance(trunc_str["preview"], str)

    big_dict = {"items": ["value-" + str(i) for i in range(40)]}
    trunc_dict = cast(dict[str, object], redactor.redact(big_dict))
    assert trunc_dict["_truncated"] is True
    assert cast(int, trunc_dict["_original_bytes"]) > 128
    assert "max_payload_bytes" in redactor.stats.rules_applied

    # Non-JSON Python values and deep recursion coerce safely without crashing.
    rich_redactor = Redactor()
    now = datetime(2026, 12, 27, 7, 0, tzinfo=UTC)
    uid = UUID("01940f2a-1111-7000-8000-000000000001")
    rich_payload: dict[str, object] = {
        "uuid": uid,
        "path": Path("artifacts/trace.json"),
        "timestamp": now,
        "raw_bytes": b"\x00\x01\x02",
        "nan_val": math.nan,
        "dataclass": _TicketData(ticket_id="T-1", password="secret-password"),
        "pydantic": _CustomerModel(customer_id="C-1", email="bob@example.com"),
        "broken": _BrokenRepr(),
        "bad_json_str": "{not valid json but has alice@example.com}",
        "tags": {"alpha", "beta"},
    }
    coerced = cast(dict[str, object], rich_redactor.redact(rich_payload))
    assert coerced["uuid"] == str(uid)
    assert coerced["path"] == "artifacts/trace.json"
    assert coerced["timestamp"] == now.isoformat()
    assert coerced["raw_bytes"] == "<bytes len=3>"
    assert coerced["nan_val"] == "nan"
    assert cast(dict[str, object], coerced["dataclass"])["password"] == "[REDACTED]"
    assert cast(dict[str, object], coerced["pydantic"])["email"] == "[REDACTED]"
    assert "unrepresentable _BrokenRepr" in cast(str, coerced["broken"])
    assert "alice@example.com" not in cast(str, coerced["bad_json_str"])


def test_circular_references_and_disabled_mode() -> None:
    redactor = Redactor()

    cyclic_dict: dict[str, object] = {"name": "root"}
    cyclic_dict["self"] = cyclic_dict

    cyclic_list: list[object] = [1, 2]
    cyclic_list.append(cyclic_list)

    shared = {"token_label": "ok"}
    container: dict[str, object] = {
        "d": cyclic_dict,
        "l": cyclic_list,
        "a": shared,
        "b": shared,
    }

    res = cast(dict[str, object], redactor.redact(container))
    assert cast(dict[str, object], res["d"])["self"] == "[CIRCULAR_REF]"
    assert cast(list[object], res["l"])[2] == "[CIRCULAR_REF]"
    # Shared non-cyclic sibling objects must NOT be marked circular.
    assert res["a"] == {"token_label": "ok"}
    assert res["b"] == {"token_label": "ok"}
    assert "circular_ref_guard" in redactor.stats.rules_applied

    # Deep nesting past depth limit truncates cleanly.
    deep: dict[str, object] = {"leaf": "ok"}
    for _ in range(40):
        deep = {"next": deep}
    assert "MAX_DEPTH_TRUNCATED" in str(redactor.redact(deep))

    # Disabled mode preserves data without redacting while remaining JSON/cycle safe.
    disabled = Redactor(RedactionConfig(enabled=False))
    raw_secret = _join("sk-", "live-", "keep_when_disabled_123456")
    disabled_out = cast(
        dict[str, object],
        disabled.redact(
            {
                "password": "keep",
                "text": raw_secret,
                "cyc": cyclic_dict,
                "broken": _BrokenRepr(),
            }
        ),
    )
    assert disabled_out["password"] == "keep"
    assert disabled_out["text"] == raw_secret
    assert cast(dict[str, object], disabled_out["cyc"])["self"] == "[CIRCULAR_REF]"
    assert "unrepresentable _BrokenRepr" in cast(str, disabled_out["broken"])
    assert disabled.strategy_name == "disabled"
    assert disabled.redact_stream_chunk(raw_secret) == raw_secret


def test_agentreplay_end_to_end_redacted_trace_validates_contracts() -> None:
    sink = InMemoryTraceSink()
    openai_secret = _join("sk-", "proj-", "LeakInInput987654321")
    anthropic_secret = _join("sk-", "ant-", "LeakInException123456")
    client = AgentReplay(
        api_key=openai_secret,
        project="redacted-support-agent",
        sink=sink,
        resource_attributes={"authorization": "Bearer resource_secret_999"},
    )

    assert client.redactor.strategy_name == "sdk_redaction_v1"

    class _LeakError(RuntimeError):
        pass

    with (
        pytest.raises(_LeakError),
        client.start_as_current_span(
            "support_run",
            kind=SpanKind.AGENT,
            input_data={
                "user_email": "customer@example.com",
                "password": "user-pw",
                "api_key": openai_secret,
            },
            attributes={"cookie": "sid=secret", "stage": "local"},
        ) as span,
    ):
        span.add_event(
            "tool.request",
            {"headers": {"Authorization": f"Bearer {openai_secret}"}},
            attributes={"password": "ev-pw"},
        )
        span.set_output({"note": f"contact user@example.com key {openai_secret}"})
        raise _LeakError(f"Upstream rejected {anthropic_secret} for user@example.com")

    assert len(sink.traces) == 1
    trace_dict = sink.traces[0]
    dumped = json.dumps(trace_dict)
    for leaked in (
        openai_secret,
        anthropic_secret,
        "customer@example.com",
        "user@example.com",
        "user-pw",
        "sid=secret",
        "ev-pw",
        "resource_secret_999",
    ):
        assert leaked not in dumped

    summary = cast(dict[str, object], trace_dict["redaction_summary"])
    assert summary["redacted"] is True
    assert cast(int, summary["fields_redacted"]) >= 6
    assert len(cast(list[str], summary["rules_applied"])) >= 3
    assert summary["strategy"] == "sdk_redaction_v1"

    js_errors, py_errors = validate_document("trace.schema.json", trace_dict)
    assert js_errors == ()
    assert py_errors == ()
