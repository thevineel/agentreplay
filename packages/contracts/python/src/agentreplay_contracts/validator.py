"""Offline JSON Schema Draft 2020-12 and Pydantic v2 validator for AgentReplay contracts."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from pydantic import BaseModel, ValidationError
from referencing import Registry, Resource

from agentreplay_contracts.models import ReplayArtifact, ReplayConfig, Trace

CONTRACTS_ROOT: Path = Path(__file__).resolve().parents[3]
SCHEMAS_DIR: Path = CONTRACTS_ROOT / "schemas"
EXAMPLES_DIR: Path = CONTRACTS_ROOT / "examples"

SCHEMA_MODEL_MAP: dict[str, type[BaseModel]] = {
    "trace.schema.json": Trace,
    "replay-config.schema.json": ReplayConfig,
    "replay-artifact.schema.json": ReplayArtifact,
}

FIXTURE_SCHEMA_MAP: dict[str, str] = {
    "valid/failed-support-trace.json": "trace.schema.json",
    "valid/recorded-replay-artifact.json": "replay-artifact.schema.json",
    "valid/hybrid-replay-config.json": "replay-config.schema.json",
    "invalid/bad-trace-missing-fields.json": "trace.schema.json",
    "invalid/unsafe-live-replay-config.json": "replay-config.schema.json",
}


@dataclass(frozen=True)
class ValidationReport:
    """Result of validating a single fixture against JSON Schema and Pydantic."""

    fixture: str
    schema_name: str
    expected_valid: bool
    json_schema_errors: tuple[str, ...]
    pydantic_errors: tuple[str, ...]

    @property
    def json_schema_ok(self) -> bool:
        return len(self.json_schema_errors) == 0

    @property
    def pydantic_ok(self) -> bool:
        return len(self.pydantic_errors) == 0

    @property
    def passed(self) -> bool:
        if self.expected_valid:
            return self.json_schema_ok and self.pydantic_ok
        return (not self.json_schema_ok) and (not self.pydantic_ok)


def load_schemas(schemas_dir: Path = SCHEMAS_DIR) -> dict[str, dict[str, Any]]:
    """Load every *.schema.json file from disk without performing network access."""
    schemas: dict[str, dict[str, Any]] = {}
    for schema_path in sorted(schemas_dir.glob("*.schema.json")):
        raw_data: Any = json.loads(schema_path.read_text(encoding="utf-8"))
        if not isinstance(raw_data, dict):
            msg = f"Schema file {schema_path} must contain a JSON object"
            raise ValueError(msg)
        schemas[schema_path.name] = raw_data
    if not schemas:
        msg = f"No schema files found in {schemas_dir}"
        raise FileNotFoundError(msg)
    return schemas


def build_registry(schemas: dict[str, dict[str, Any]]) -> Registry[Any]:
    """Build an offline referencing.Registry resolving all local $ref targets."""
    resources: list[tuple[str, Resource[Any]]] = []
    for filename, schema in schemas.items():
        resource: Resource[Any] = Resource.from_contents(schema)
        schema_id = schema.get("$id")
        if isinstance(schema_id, str) and schema_id:
            resources.append((schema_id, resource))
        resources.append((filename, resource))
    return Registry().with_resources(resources)


def _format_json_schema_errors(
    validator: Draft202012Validator,
    payload: object,
) -> tuple[str, ...]:
    errors = sorted(
        validator.iter_errors(payload),
        key=lambda err: ([str(p) for p in err.path], err.message),
    )
    formatted: list[str] = []
    for err in errors:
        path = ".".join(str(part) for part in err.absolute_path) or "<root>"
        formatted.append(f"{path}: {err.message}")
    return tuple(formatted)


def validate_document(
    schema_name: str,
    payload: object,
    *,
    schemas: dict[str, dict[str, Any]] | None = None,
    registry: Registry[Any] | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Validate an arbitrary JSON document with both JSON Schema Draft 2020-12 and Pydantic v2."""
    loaded = schemas if schemas is not None else load_schemas()
    if schema_name not in loaded:
        msg = f"Unknown schema name: {schema_name!r}"
        raise KeyError(msg)
    active_registry = registry if registry is not None else build_registry(loaded)
    schema = loaded[schema_name]

    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(
        schema=schema,
        registry=active_registry,
        format_checker=FormatChecker(),
    )
    json_schema_errors = _format_json_schema_errors(validator, payload)

    pydantic_errors: tuple[str, ...] = ()
    model_cls = SCHEMA_MODEL_MAP.get(schema_name)
    if model_cls is not None:
        try:
            model_cls.model_validate(payload)
        except ValidationError as exc:
            pydantic_errors = tuple(
                f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
                for e in exc.errors()
            )
    return json_schema_errors, pydantic_errors


def _infer_schema_name(relative_path: str) -> str:
    if relative_path in FIXTURE_SCHEMA_MAP:
        return FIXTURE_SCHEMA_MAP[relative_path]
    name = Path(relative_path).name
    if "artifact" in name:
        return "replay-artifact.schema.json"
    if "replay-config" in name or "config" in name:
        return "replay-config.schema.json"
    if "trace" in name:
        return "trace.schema.json"
    if "span" in name:
        return "span.schema.json"
    if "event" in name:
        return "event.schema.json"
    msg = f"Cannot infer schema for fixture {relative_path!r}"
    raise ValueError(msg)


def validate_all_fixtures(
    schemas_dir: Path = SCHEMAS_DIR,
    examples_dir: Path = EXAMPLES_DIR,
) -> list[ValidationReport]:
    """Validate all canonical valid and invalid fixtures offline."""
    schemas = load_schemas(schemas_dir)
    registry = build_registry(schemas)

    for schema_name, schema in schemas.items():
        Draft202012Validator.check_schema(schema)
        _ = schema_name

    reports: list[ValidationReport] = []
    for subdir, expected_valid in (("valid", True), ("invalid", False)):
        folder = examples_dir / subdir
        if not folder.is_dir():
            continue
        for fixture_path in sorted(folder.glob("*.json")):
            rel_path = f"{subdir}/{fixture_path.name}"
            schema_name = _infer_schema_name(rel_path)
            payload: Any = json.loads(fixture_path.read_text(encoding="utf-8"))
            js_errors, py_errors = validate_document(
                schema_name,
                payload,
                schemas=schemas,
                registry=registry,
            )
            reports.append(
                ValidationReport(
                    fixture=rel_path,
                    schema_name=schema_name,
                    expected_valid=expected_valid,
                    json_schema_errors=js_errors,
                    pydantic_errors=py_errors,
                )
            )
    return reports


def main(printer: Callable[[str], None] = print) -> int:
    """CLI entry point returning 0 when all fixtures match expectations."""
    reports = validate_all_fixtures()
    if not reports:
        printer("FAIL: No fixture files found to validate.")
        return 1

    all_passed = True
    for report in reports:
        status = "PASS" if report.passed else "FAIL"
        expectation = "valid" if report.expected_valid else "invalid"
        printer(
            f"[{status}] {report.fixture} (schema={report.schema_name}, expected={expectation}, "
            f"json_schema_errors={len(report.json_schema_errors)}, "
            f"pydantic_errors={len(report.pydantic_errors)})"
        )
        if not report.passed:
            all_passed = False
            for err in report.json_schema_errors:
                printer(f"    jsonschema: {err}")
            for err in report.pydantic_errors:
                printer(f"    pydantic:   {err}")

    if not all_passed:
        printer("Python contract validation FAILED.")
        return 1

    printer(f"Python contract validation PASSED ({len(reports)} fixtures checked).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
