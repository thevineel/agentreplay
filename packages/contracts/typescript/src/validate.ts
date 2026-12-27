import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { Ajv2020, type AnySchemaObject, type ValidateFunction } from "ajv/dist/2020.js";
import addFormatsModule from "ajv-formats";
import type { ZodTypeAny } from "zod";

import {
  EventSchema,
  ReplayArtifactSchema,
  ReplayConfigSchema,
  SpanSchema,
  TraceSchema,
} from "./schemas.js";

const addFormats = addFormatsModule as unknown as (ajv: Ajv2020) => Ajv2020;

const CURRENT_DIR = path.dirname(fileURLToPath(import.meta.url));
const CONTRACTS_ROOT = path.resolve(CURRENT_DIR, "../..");
const SCHEMAS_DIR = path.join(CONTRACTS_ROOT, "schemas");
const EXAMPLES_DIR = path.join(CONTRACTS_ROOT, "examples");

const SCHEMA_ZOD_MAP: Record<string, ZodTypeAny> = {
  "event.schema.json": EventSchema,
  "span.schema.json": SpanSchema,
  "trace.schema.json": TraceSchema,
  "replay-config.schema.json": ReplayConfigSchema,
  "replay-artifact.schema.json": ReplayArtifactSchema,
};

const FIXTURE_SCHEMA_MAP: Record<string, string> = {
  "valid/failed-support-trace.json": "trace.schema.json",
  "valid/recorded-replay-artifact.json": "replay-artifact.schema.json",
  "valid/hybrid-replay-config.json": "replay-config.schema.json",
  "invalid/bad-trace-missing-fields.json": "trace.schema.json",
  "invalid/unsafe-live-replay-config.json": "replay-config.schema.json",
};

function inferSchemaName(relativePath: string): string {
  const mapped = FIXTURE_SCHEMA_MAP[relativePath];
  if (mapped) {
    return mapped;
  }
  const base = path.basename(relativePath);
  if (base.includes("artifact")) return "replay-artifact.schema.json";
  if (base.includes("replay-config") || base.includes("config")) return "replay-config.schema.json";
  if (base.includes("trace")) return "trace.schema.json";
  if (base.includes("span")) return "span.schema.json";
  if (base.includes("event")) return "event.schema.json";
  throw new Error(`Cannot infer schema for fixture '${relativePath}'`);
}

function loadAjvAndValidators(): {
  validators: Map<string, ValidateFunction>;
} {
  const ajv = new Ajv2020({
    allErrors: true,
    strict: true,
    strictRequired: false,
    allowUnionTypes: true,
    validateSchema: true,
  });
  addFormats(ajv);

  const schemaFiles = readdirSync(SCHEMAS_DIR)
    .filter((file) => file.endsWith(".schema.json"))
    .sort();

  if (schemaFiles.length === 0) {
    throw new Error(`No schema files found in ${SCHEMAS_DIR}`);
  }

  const schemaIds = new Map<string, string>();
  for (const file of schemaFiles) {
    const raw = readFileSync(path.join(SCHEMAS_DIR, file), "utf-8");
    const schema = JSON.parse(raw) as AnySchemaObject;
    ajv.addSchema(schema);
    if (typeof schema.$id === "string") {
      schemaIds.set(file, schema.$id);
    }
  }

  const validators = new Map<string, ValidateFunction>();
  for (const [file, id] of schemaIds.entries()) {
    const validate = ajv.getSchema(id);
    if (!validate) {
      throw new Error(`Failed to compile schema '${file}' (${id})`);
    }
    validators.set(file, validate);
  }

  return { validators };
}

function run(): number {
  const { validators } = loadAjvAndValidators();
  const suites: Array<{ subdir: string; expectedValid: boolean }> = [
    { subdir: "valid", expectedValid: true },
    { subdir: "invalid", expectedValid: false },
  ];

  let totalChecked = 0;
  let allPassed = true;

  for (const { subdir, expectedValid } of suites) {
    const dirPath = path.join(EXAMPLES_DIR, subdir);
    const files = readdirSync(dirPath)
      .filter((file) => file.endsWith(".json"))
      .sort();

    for (const file of files) {
      totalChecked += 1;
      const relPath = `${subdir}/${file}`;
      const schemaName = inferSchemaName(relPath);
      const payload: unknown = JSON.parse(readFileSync(path.join(dirPath, file), "utf-8"));

      const ajvValidate = validators.get(schemaName);
      if (!ajvValidate) {
        throw new Error(`No Ajv validator registered for '${schemaName}'`);
      }
      const ajvValid = Boolean(ajvValidate(payload));
      const ajvErrors = ajvValid
        ? []
        : (ajvValidate.errors ?? []).map(
            (err) => `${err.instancePath || "<root>"}: ${err.message ?? "validation error"}`,
          );

      const zodSchema = SCHEMA_ZOD_MAP[schemaName];
      if (!zodSchema) {
        throw new Error(`No Zod schema registered for '${schemaName}'`);
      }
      const zodResult = zodSchema.safeParse(payload);
      const zodValid = zodResult.success;
      const zodErrors = zodResult.success
        ? []
        : zodResult.error.issues.map(
            (issue) => `${issue.path.join(".") || "<root>"}: ${issue.message}`,
          );

      const passed = expectedValid
        ? ajvValid && zodValid
        : !ajvValid && !zodValid;

      const label = passed ? "PASS" : "FAIL";
      const expectation = expectedValid ? "valid" : "invalid";
      console.log(
        `[${label}] ${relPath} (schema=${schemaName}, expected=${expectation}, ` +
          `ajv_errors=${ajvErrors.length}, zod_errors=${zodErrors.length})`,
      );

      if (!passed) {
        allPassed = false;
        for (const err of ajvErrors) {
          console.log(`    ajv: ${err}`);
        }
        for (const err of zodErrors) {
          console.log(`    zod: ${err}`);
        }
      }
    }
  }

  if (totalChecked === 0) {
    console.error("FAIL: No fixture files found to validate.");
    return 1;
  }

  if (!allPassed) {
    console.error("TypeScript contract validation FAILED.");
    return 1;
  }

  console.log(`TypeScript contract validation PASSED (${totalChecked} fixtures checked).`);
  return 0;
}

process.exitCode = run();
