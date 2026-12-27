"""Zero-leakage SDK-side redaction engine and capture policy layer."""

from __future__ import annotations

import json
import math
import re
import threading
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import date, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentreplay.exceptions import ConfigurationError
from agentreplay_contracts.models import (
    AttributeValue,
    JsonScalar,
    JsonValue,
    RedactionSummary,
)

DEFAULT_REDACT_KEYS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "authorization",
    "auth_token",
    "access_token",
    "refresh_token",
    "private_key",
    "credit_card",
    "card_number",
    "cvv",
    "ssn",
    "cookie",
    "set-cookie",
)

DEFAULT_REDACT_PATTERNS: tuple[str, ...] = (
    "anthropic_key",
    "openai_key",
    "google_api_key",
    "bearer_token",
    "jwt",
    "credit_card",
    "email",
    "phone",
)

# Order matters: more specific token/key detectors run before broader ones.
_BUILTIN_PATTERN_SPECS: dict[str, tuple[re.Pattern[str], str]] = {
    "anthropic_key": (
        re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{12,}"),
        "",
    ),
    "openai_key": (
        re.compile(r"\bsk-(?:proj-|svcacct-|live-|test-)?[A-Za-z0-9_\-]{12,}"),
        "",
    ),
    "google_api_key": (
        re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"),
        "",
    ),
    "bearer_token": (
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{8,}"),
        "Bearer ",
    ),
    "jwt": (
        re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\b"),
        "",
    ),
    "credit_card": (
        re.compile(
            r"(?<!\d)(?:(?:\d{4}[ \-]){3}\d{4}|(?:4\d{12}(?:\d{3})?|5[1-5]\d{14}|3[47]\d{13}|6(?:011|5\d{2})\d{12}))(?!\d)"
        ),
        "",
    ),
    "email": (
        re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
        "",
    ),
    "phone": (
        re.compile(
            r"(?<![\w\-])(?:\+?\d{1,3}[\s.\-]?)?(?:\(\d{3}\)|\d{3})[\s.\-]\d{3}[\s.\-]\d{4}(?![\w\-])|"
            r"(?<![\w\-])\+\d{1,3}[\s.\-]?\d{7,12}(?![\w\-])"
        ),
        "",
    ),
}

_INLINE_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(api_key|apikey|x-api-key|authorization|auth_token|access_token|refresh_token|"
    r"client_secret|private_key|password|passwd|secret)\s*([=:])\s*([^\s,'\"&;]+)"
)
_URL_CREDENTIALS_RE = re.compile(r"://([^:/@\s]+):([^/@\s]+)@")

_TRUNCATION_OVERHEAD_BYTES = 128


def _normalize_key(key: str) -> str:
    return key.strip().lower().replace("-", "_")


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Safely truncate text to at most max_bytes UTF-8 bytes without splitting code points."""
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


class RedactionConfig(BaseModel):
    """Configuration controlling SDK-side redaction and capture minimization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = True
    redact_keys: list[str] = Field(default_factory=lambda: list(DEFAULT_REDACT_KEYS))
    redact_patterns: list[str] = Field(default_factory=lambda: list(DEFAULT_REDACT_PATTERNS))
    allowlist_keys: list[str] | None = None
    drop_payloads: bool = False
    max_payload_bytes: int = Field(default=262_144, ge=64)
    replacement: str = Field(default="[REDACTED]", min_length=1)

    @field_validator("redact_patterns")
    @classmethod
    def _validate_patterns(cls, patterns: list[str]) -> list[str]:
        for entry in patterns:
            if not entry:
                msg = "redact_patterns entries must be non-empty strings"
                raise ConfigurationError(msg)
            if entry not in _BUILTIN_PATTERN_SPECS:
                try:
                    re.compile(entry)
                except re.error as exc:
                    msg = f"Invalid custom regex in redact_patterns ({entry!r}): {exc}"
                    raise ConfigurationError(msg) from exc
        return patterns


@dataclass
class RedactionStats:
    """Counters and rule tags collected by Redactor across redaction operations."""

    redacted_fields_count: int = 0
    redacted_patterns_count: int = 0
    payloads_dropped: int = 0
    truncated: bool = False
    truncated_count: int = 0
    rules_applied: set[str] = field(default_factory=set)

    @property
    def total_redactions(self) -> int:
        return (
            self.redacted_fields_count
            + self.redacted_patterns_count
            + self.payloads_dropped
            + self.truncated_count
        )

    def merge_from(self, other: RedactionStats) -> None:
        self.redacted_fields_count += other.redacted_fields_count
        self.redacted_patterns_count += other.redacted_patterns_count
        self.payloads_dropped += other.payloads_dropped
        if other.truncated:
            self.truncated = True
        self.truncated_count += other.truncated_count
        self.rules_applied.update(other.rules_applied)

    def snapshot(self) -> RedactionStats:
        return RedactionStats(
            redacted_fields_count=self.redacted_fields_count,
            redacted_patterns_count=self.redacted_patterns_count,
            payloads_dropped=self.payloads_dropped,
            truncated=self.truncated,
            truncated_count=self.truncated_count,
            rules_applied=set(self.rules_applied),
        )

    def to_redaction_summary(self, *, enabled: bool, strategy: str) -> RedactionSummary:
        return RedactionSummary(
            redacted=enabled,
            fields_redacted=self.total_redactions,
            rules_applied=tuple(sorted(self.rules_applied)),
            strategy=strategy,
        )


@dataclass(frozen=True)
class _CompiledRule:
    name: str
    pattern: re.Pattern[str]
    prefix: str


class Redactor:
    """Thread-safe SDK-side redaction engine with circular-ref and size guardrails."""

    def __init__(self, config: RedactionConfig | None = None) -> None:
        self.config: RedactionConfig = config or RedactionConfig()
        self._lock = threading.RLock()
        self.stats = RedactionStats()

        self._redact_key_set: frozenset[str] = frozenset(
            _normalize_key(k) for k in self.config.redact_keys if k.strip()
        )
        self._allowlist_key_set: frozenset[str] | None = (
            frozenset(_normalize_key(k) for k in self.config.allowlist_keys if k.strip())
            if self.config.allowlist_keys is not None
            else None
        )
        self._compiled_rules: tuple[_CompiledRule, ...] = self._compile_rules(
            self.config.redact_patterns
        )

    @staticmethod
    def _compile_rules(patterns: list[str]) -> tuple[_CompiledRule, ...]:
        # Ensure specific key prefixes (e.g. anthropic_key) run before openai_key,
        # and credit_card runs before phone.
        priority = {
            "anthropic_key": 0,
            "openai_key": 1,
            "google_api_key": 2,
            "bearer_token": 3,
            "jwt": 4,
            "credit_card": 5,
            "email": 6,
            "phone": 7,
        }
        ordered = sorted(patterns, key=lambda p: (priority.get(p, 100), p))
        compiled: list[_CompiledRule] = []
        for idx, entry in enumerate(ordered):
            if entry in _BUILTIN_PATTERN_SPECS:
                pattern, prefix = _BUILTIN_PATTERN_SPECS[entry]
                compiled.append(
                    _CompiledRule(name=f"pattern:{entry}", pattern=pattern, prefix=prefix)
                )
            else:
                compiled.append(
                    _CompiledRule(
                        name=f"pattern:custom_{idx}",
                        pattern=re.compile(entry),
                        prefix="",
                    )
                )
        return tuple(compiled)

    @property
    def strategy_name(self) -> str:
        if not self.config.enabled:
            return "disabled"
        if self.config.drop_payloads:
            return "drop_payloads_v1"
        if self._allowlist_key_set is not None:
            return "allowlist_v1"
        return "sdk_redaction_v1"

    def redact(self, value: object) -> JsonValue:
        """Redact an arbitrary payload into a JSON-safe value, updating self.stats."""
        redacted, _ = self.redact_with_stats(value, is_payload=True)
        return redacted

    def redact_with_stats(
        self,
        value: object,
        *,
        is_payload: bool = True,
        apply_truncation: bool = True,
    ) -> tuple[JsonValue, RedactionStats]:
        """Redact an arbitrary payload and return both the value and local RedactionStats."""
        local_stats = RedactionStats()

        if not self.config.enabled:
            coerced = self._traverse_node(
                value,
                local_stats=local_stats,
                active_ids=set(),
                depth=0,
                apply_redaction=False,
            )
            return coerced, local_stats

        if is_payload and self.config.drop_payloads:
            if value is not None:
                local_stats.payloads_dropped += 1
                local_stats.rules_applied.add("drop_payloads")
                self._record_stats(local_stats)
            return None, local_stats

        redacted = self._traverse_node(
            value,
            local_stats=local_stats,
            active_ids=set(),
            depth=0,
            apply_redaction=True,
        )

        if apply_truncation:
            redacted = self._enforce_max_bytes(redacted, local_stats=local_stats)

        self._record_stats(local_stats)
        return redacted, local_stats

    def redact_attribute(self, key: str, value: object) -> tuple[AttributeValue, RedactionStats]:
        """Redact a single key/value span attribute into an AttributeValue."""
        local_stats = RedactionStats()
        if not self.config.enabled:
            coerced = self._traverse_node(
                value,
                local_stats=local_stats,
                active_ids=set(),
                depth=0,
                apply_redaction=False,
            )
            return self._to_attribute_value(coerced), local_stats

        norm_key = _normalize_key(key)
        if self._allowlist_key_set is not None and norm_key not in self._allowlist_key_set:
            local_stats.redacted_fields_count += 1
            local_stats.rules_applied.add("allowlist_keys")
            self._record_stats(local_stats)
            return self.config.replacement, local_stats

        if norm_key in self._redact_key_set:
            local_stats.redacted_fields_count += 1
            local_stats.rules_applied.add(f"key:{norm_key}")
            self._record_stats(local_stats)
            return self.config.replacement, local_stats

        redacted, nested_stats = self.redact_with_stats(value, is_payload=False)
        return self._to_attribute_value(redacted), nested_stats

    def redact_error(
        self,
        exc_type: str,
        message: str,
        stacktrace: str | None = None,
    ) -> tuple[tuple[str, str, str | None], RedactionStats]:
        """Scrub embedded tokens, API keys, and credentials from exception metadata."""
        local_stats = RedactionStats()
        if not self.config.enabled:
            return (exc_type, message, stacktrace), local_stats

        clean_message = self._scrub_string(
            message,
            local_stats=local_stats,
            parse_json=False,
        )
        clean_tb: str | None = None
        if stacktrace is not None:
            clean_tb = self._scrub_string(
                stacktrace,
                local_stats=local_stats,
                parse_json=False,
            )

        self._record_stats(local_stats)
        return (exc_type, clean_message, clean_tb), local_stats

    def redact_stream_chunk(self, chunk: str) -> str:
        """Redact secrets and PII from a streaming text chunk without failing."""
        if not self.config.enabled or not chunk:
            return chunk

        local_stats = RedactionStats()
        cleaned = self._scrub_string(chunk, local_stats=local_stats, parse_json=False)
        if len(cleaned.encode("utf-8")) > self.config.max_payload_bytes:
            cleaned = _truncate_utf8(cleaned, self.config.max_payload_bytes)
            local_stats.truncated = True
            local_stats.truncated_count += 1
            local_stats.rules_applied.add("max_payload_bytes")
        self._record_stats(local_stats)
        return cleaned

    def _record_stats(self, local_stats: RedactionStats) -> None:
        if local_stats.total_redactions == 0 and not local_stats.rules_applied:
            return
        with self._lock:
            self.stats.merge_from(local_stats)

    @staticmethod
    def _to_attribute_value(coerced: JsonValue) -> AttributeValue:
        if isinstance(coerced, list):
            scalar_list: list[JsonScalar] = [
                item if isinstance(item, str | int | float | bool) or item is None else str(item)
                for item in coerced
            ]
            return scalar_list
        return coerced

    def _enforce_max_bytes(
        self,
        value: JsonValue,
        *,
        local_stats: RedactionStats,
    ) -> JsonValue:
        max_bytes = self.config.max_payload_bytes
        if isinstance(value, str):
            raw_bytes = len(value.encode("utf-8"))
            if raw_bytes <= max_bytes:
                return value
            preview_budget = max(16, max_bytes - _TRUNCATION_OVERHEAD_BYTES)
            local_stats.truncated = True
            local_stats.truncated_count += 1
            local_stats.rules_applied.add("max_payload_bytes")
            return {
                "_truncated": True,
                "_original_bytes": raw_bytes,
                "preview": _truncate_utf8(value, preview_budget),
            }

        if isinstance(value, dict | list):
            encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
            raw_bytes = len(encoded.encode("utf-8"))
            if raw_bytes <= max_bytes:
                return value
            preview_budget = max(16, max_bytes - _TRUNCATION_OVERHEAD_BYTES)
            local_stats.truncated = True
            local_stats.truncated_count += 1
            local_stats.rules_applied.add("max_payload_bytes")
            return {
                "_truncated": True,
                "_original_bytes": raw_bytes,
                "preview": _truncate_utf8(encoded, preview_budget),
            }

        return value

    def _traverse_node(
        self,
        value: object,
        *,
        local_stats: RedactionStats,
        active_ids: set[int],
        depth: int,
        apply_redaction: bool,
    ) -> JsonValue:
        if depth >= 32:
            return "[MAX_DEPTH_TRUNCATED]"

        if value is None or isinstance(value, bool | int):
            return value

        if isinstance(value, float):
            return value if math.isfinite(value) else str(value)

        if isinstance(value, str):
            if not apply_redaction:
                return value
            return self._scrub_string(value, local_stats=local_stats, parse_json=True)

        if isinstance(value, UUID | Path):
            return str(value)

        if isinstance(value, datetime | date):
            return value.isoformat()

        if isinstance(value, bytes):
            return f"<bytes len={len(value)}>"

        obj_id = id(value)
        if obj_id in active_ids:
            if apply_redaction:
                local_stats.rules_applied.add("circular_ref_guard")
            return "[CIRCULAR_REF]"

        active_ids.add(obj_id)
        try:
            if isinstance(value, BaseModel):
                return self._traverse_node(
                    value.model_dump(mode="python"),
                    local_stats=local_stats,
                    active_ids=active_ids,
                    depth=depth + 1,
                    apply_redaction=apply_redaction,
                )

            if is_dataclass(value) and not isinstance(value, type):
                return self._traverse_node(
                    asdict(value),
                    local_stats=local_stats,
                    active_ids=active_ids,
                    depth=depth + 1,
                    apply_redaction=apply_redaction,
                )

            if isinstance(value, Mapping):
                result: dict[str, JsonValue] = {}
                for raw_key, raw_val in value.items():
                    key_str = str(raw_key)
                    if apply_redaction:
                        norm_key = _normalize_key(key_str)
                        if (
                            self._allowlist_key_set is not None
                            and norm_key not in self._allowlist_key_set
                        ):
                            result[key_str] = self.config.replacement
                            local_stats.redacted_fields_count += 1
                            local_stats.rules_applied.add("allowlist_keys")
                            continue
                        if norm_key in self._redact_key_set:
                            result[key_str] = self.config.replacement
                            local_stats.redacted_fields_count += 1
                            local_stats.rules_applied.add(f"key:{norm_key}")
                            continue

                    result[key_str] = self._traverse_node(
                        raw_val,
                        local_stats=local_stats,
                        active_ids=active_ids,
                        depth=depth + 1,
                        apply_redaction=apply_redaction,
                    )
                return result

            if isinstance(value, list | tuple | set | frozenset):
                return [
                    self._traverse_node(
                        item,
                        local_stats=local_stats,
                        active_ids=active_ids,
                        depth=depth + 1,
                        apply_redaction=apply_redaction,
                    )
                    for item in value
                ]

            try:
                text_repr = repr(value)
            except Exception:
                return f"<unrepresentable {type(value).__name__}>"
            if not apply_redaction:
                return text_repr
            return self._scrub_string(text_repr, local_stats=local_stats, parse_json=False)
        finally:
            active_ids.discard(obj_id)

    def _scrub_string(
        self,
        text: str,
        *,
        local_stats: RedactionStats,
        parse_json: bool,
    ) -> str:
        if parse_json:
            stripped = text.strip()
            if (stripped.startswith("{") and stripped.endswith("}")) or (
                stripped.startswith("[") and stripped.endswith("]")
            ):
                try:
                    parsed: object = json.loads(stripped)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict | list):
                    redacted_obj = self._traverse_node(
                        parsed,
                        local_stats=local_stats,
                        active_ids=set(),
                        depth=0,
                        apply_redaction=True,
                    )
                    return json.dumps(redacted_obj, separators=(",", ":"), ensure_ascii=False)

        current = text

        # 1. URL embedded credentials (e.g. postgresql://user:pass@host)
        current, url_count = _URL_CREDENTIALS_RE.subn(
            rf"://\1:{self.config.replacement}@",
            current,
        )
        if url_count > 0:
            local_stats.redacted_patterns_count += url_count
            local_stats.rules_applied.add("pattern:url_credentials")

        # 2. Inline key=value / key:value credential assignments
        current, kv_count = _INLINE_ASSIGNMENT_RE.subn(
            rf"\1\2{self.config.replacement}",
            current,
        )
        if kv_count > 0:
            local_stats.redacted_patterns_count += kv_count
            local_stats.rules_applied.add("pattern:inline_assignment")

        # 3. Configured built-in and custom regex detectors
        for rule in self._compiled_rules:
            repl = f"{rule.prefix}{self.config.replacement}"
            current, count = rule.pattern.subn(repl, current)
            if count > 0:
                local_stats.redacted_patterns_count += count
                local_stats.rules_applied.add(rule.name)

        return current
