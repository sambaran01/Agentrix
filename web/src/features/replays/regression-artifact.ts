export const MAX_REGRESSION_ARTIFACT_BYTES = 1024 * 1024;

const MAX_EVIDENCE_ITEMS = 16;
const MAX_DIFFERENCES = 100;
const MAX_DIAGNOSTICS = 100;
const MAX_UNAVAILABLE_ITEMS = 4;
const MAX_IDENTIFIER_LENGTH = 256;

const comparisonStatuses = [
  "MATCH",
  "REGRESSION",
  "DIVERGED",
  "UNAVAILABLE",
  "ERROR",
] as const;
const evidenceStatuses = ["MATCH", "DIFFERENT", "UNAVAILABLE", "NOT_REQUESTED"] as const;
const evidenceCategories = [
  "managed_interactions",
  "agent_output",
  "assertions",
  "final_state",
] as const;

export type ComparisonStatus = (typeof comparisonStatuses)[number];
export type EvidenceStatus = (typeof evidenceStatuses)[number];
export type EvidenceCategory = (typeof evidenceCategories)[number];

export interface EvidenceComparison {
  readonly category: EvidenceCategory;
  readonly status: EvidenceStatus;
  readonly required: boolean;
  readonly provenance: string;
}

export interface RegressionDifference {
  readonly category: EvidenceCategory;
  readonly code: string;
  readonly path: string | null;
  readonly message: string;
}

export interface RegressionDiagnostic {
  readonly code: string;
  readonly message: string;
}

export interface RegressionResult {
  readonly regression_id: string;
  readonly source_recording_id: string | null;
  readonly source_run_id: string | null;
  readonly replay_id: string | null;
  readonly agent_identifier: string | null;
  readonly status: ComparisonStatus;
  readonly evidence: readonly EvidenceComparison[];
  readonly differences: readonly RegressionDifference[];
  readonly unavailable_evidence: readonly EvidenceCategory[];
  readonly started_at: string;
  readonly ended_at: string;
  readonly diagnostics: readonly RegressionDiagnostic[];
}

export interface RegressionArtifact {
  readonly regression_schema_version: 1;
  readonly artifact_id: string;
  readonly result: RegressionResult;
}

export class RegressionArtifactParseError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "RegressionArtifactParseError";
  }
}

/** Parse a bounded SDK regression artifact without executing or retaining it. */
export function parseRegressionArtifact(text: string): RegressionArtifact {
  if (text.length > MAX_REGRESSION_ARTIFACT_BYTES) {
    throw new RegressionArtifactParseError("Regression artifact exceeds the 1 MiB limit.");
  }
  if (new TextEncoder().encode(text).byteLength > MAX_REGRESSION_ARTIFACT_BYTES) {
    throw new RegressionArtifactParseError("Regression artifact exceeds the 1 MiB limit.");
  }

  let input: unknown;
  try {
    input = JSON.parse(text) as unknown;
  } catch {
    throw new RegressionArtifactParseError("Regression artifact is not valid JSON.");
  }
  assertBoundedFiniteJson(input);

  const envelope = objectAt(input, "artifact");
  exactKeys(envelope, ["regression_schema_version", "artifact_id", "result"], "artifact");
  if (envelope.regression_schema_version !== 1) {
    throw new RegressionArtifactParseError("Unsupported regression artifact schema version.");
  }
  const artifactId = uuidAt(envelope.artifact_id, "artifact.artifact_id");
  const result = resultAt(envelope.result);
  if (artifactId !== result.regression_id) {
    throw new RegressionArtifactParseError("Artifact and result identifiers do not match.");
  }

  return {
    regression_schema_version: 1,
    artifact_id: artifactId,
    result,
  };
}

function resultAt(value: unknown): RegressionResult {
  const result = objectAt(value, "artifact.result");
  exactKeys(
    result,
    [
      "regression_id",
      "source_recording_id",
      "source_run_id",
      "replay_id",
      "agent_identifier",
      "status",
      "evidence",
      "differences",
      "unavailable_evidence",
      "started_at",
      "ended_at",
      "diagnostics",
    ],
    "artifact.result",
  );

  const regressionId = uuidAt(result.regression_id, "artifact.result.regression_id");
  if (result.status !== undefined && !isOneOf(result.status, comparisonStatuses)) {
    throw new RegressionArtifactParseError("Unknown regression comparison status.");
  }
  const status = requiredOneOf(result.status, comparisonStatuses, "artifact.result.status");
  const evidence = arrayAt(result.evidence, "artifact.result.evidence", MAX_EVIDENCE_ITEMS)
    .map(evidenceAt);
  if (new Set(evidence.map((item) => item.category)).size !== evidence.length) {
    throw new RegressionArtifactParseError("Evidence categories must be unique.");
  }
  const differences = arrayAt(result.differences, "artifact.result.differences", MAX_DIFFERENCES)
    .map(differenceAt);
  const unavailable = arrayAt(
    result.unavailable_evidence,
    "artifact.result.unavailable_evidence",
    MAX_UNAVAILABLE_ITEMS,
  ).map((item, index) => oneOfAt(item, evidenceCategories, `unavailable_evidence[${index}]`));
  if (new Set(unavailable).size !== unavailable.length) {
    throw new RegressionArtifactParseError("Unavailable evidence categories must be unique.");
  }
  const statusByCategory = new Map(evidence.map((item) => [item.category, item.status]));
  if (unavailable.some((category) => {
    const status = statusByCategory.get(category);
    return status !== undefined && status !== "UNAVAILABLE";
  })) {
    throw new RegressionArtifactParseError(
      "Unavailable evidence must have an UNAVAILABLE status in the evidence table.",
    );
  }
  const diagnostics = arrayAt(result.diagnostics, "artifact.result.diagnostics", MAX_DIAGNOSTICS)
    .map(diagnosticAt);
  const startedAt = timestampAt(result.started_at, "started_at");
  const endedAt = timestampAt(result.ended_at, "ended_at");
  if (Date.parse(endedAt) < Date.parse(startedAt)) {
    throw new RegressionArtifactParseError("ended_at cannot be before started_at.");
  }

  return {
    regression_id: regressionId,
    source_recording_id: nullableStringAt(result.source_recording_id, "source_recording_id"),
    source_run_id: nullableStringAt(result.source_run_id, "source_run_id"),
    replay_id: nullableStringAt(result.replay_id, "replay_id"),
    agent_identifier: nullableStringAt(result.agent_identifier, "agent_identifier"),
    status,
    evidence,
    differences,
    unavailable_evidence: unavailable,
    started_at: startedAt,
    ended_at: endedAt,
    diagnostics,
  };
}

function evidenceAt(value: unknown, index: number): EvidenceComparison {
  const path = `evidence[${index}]`;
  const evidence = objectAt(value, path);
  exactKeys(evidence, ["category", "status", "required", "provenance"], path);
  if (typeof evidence.required !== "boolean") {
    throw new RegressionArtifactParseError(`${path}.required must be a boolean.`);
  }
  return {
    category: oneOfAt(evidence.category, evidenceCategories, `${path}.category`),
    status: oneOfAt(evidence.status, evidenceStatuses, `${path}.status`),
    required: evidence.required,
    provenance: stringAt(evidence.provenance, `${path}.provenance`, 1, 512),
  };
}

function differenceAt(value: unknown, index: number): RegressionDifference {
  const path = `differences[${index}]`;
  const difference = objectAt(value, path);
  exactKeys(difference, ["category", "code", "path", "message"], path);
  return {
    category: oneOfAt(difference.category, evidenceCategories, `${path}.category`),
    code: stringAt(difference.code, `${path}.code`, 1, 64),
    path: nullableStringAt(difference.path, `${path}.path`, 512),
    message: stringAt(difference.message, `${path}.message`, 1, 512),
  };
}

function diagnosticAt(value: unknown, index: number): RegressionDiagnostic {
  const path = `diagnostics[${index}]`;
  const diagnostic = objectAt(value, path);
  exactKeys(diagnostic, ["code", "message"], path);
  return {
    code: stringAt(diagnostic.code, `${path}.code`, 1, 64),
    message: stringAt(diagnostic.message, `${path}.message`, 1, 512),
  };
}

function timestampAt(value: unknown, path: string): string {
  const timestamp = stringAt(value, path, 1, 64);
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$/.exec(timestamp);
  if (!match) {
    throw new RegressionArtifactParseError(`${path} must be a timezone-qualified ISO timestamp.`);
  }

  const [, yearText, monthText, dayText, hourText, minuteText, secondText, , offset] = match;
  if (!yearText || !monthText || !dayText || !hourText || !minuteText || !secondText || !offset) {
    throw new RegressionArtifactParseError(`${path} is not a valid timestamp.`);
  }
  const year = Number(yearText);
  const month = Number(monthText);
  const day = Number(dayText);
  const hour = Number(hourText);
  const minute = Number(minuteText);
  const second = Number(secondText);
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  if (
    year < 1 || month < 1 || month > 12 || day < 1 || day > daysInMonth ||
    hour > 23 || minute > 59 || second > 59 || !Number.isFinite(Date.parse(timestamp))
  ) {
    throw new RegressionArtifactParseError(`${path} is not a valid timestamp.`);
  }
  if (offset !== "Z") {
    const offsetHours = Number(offset.slice(1, 3));
    const offsetMinutes = Number(offset.slice(4, 6));
    if (offsetHours > 23 || offsetMinutes > 59) {
      throw new RegressionArtifactParseError(`${path} has an invalid timezone offset.`);
    }
  }
  return timestamp;
}

function uuidAt(value: unknown, path: string): string {
  const uuid = stringAt(value, path, 36, 36);
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(uuid)) {
    throw new RegressionArtifactParseError(`${path} must be a canonical lowercase UUID.`);
  }
  return uuid;
}

function objectAt(value: unknown, path: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new RegressionArtifactParseError(`${path} must be an object.`);
  }
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, expected: readonly string[], path: string): void {
  const allowed = new Set(expected);
  for (const key of Object.keys(value)) {
    if (!allowed.has(key)) {
      throw new RegressionArtifactParseError(`${path} contains an unknown field.`);
    }
  }
  for (const key of expected) {
    if (!Object.prototype.hasOwnProperty.call(value, key)) {
      throw new RegressionArtifactParseError(`${path} is missing a required field.`);
    }
  }
}

function arrayAt(value: unknown, path: string, maximumLength: number): readonly unknown[] {
  if (!Array.isArray(value) || value.length > maximumLength) {
    throw new RegressionArtifactParseError(`${path} must be a bounded array.`);
  }
  return value;
}

function stringAt(value: unknown, path: string, minimum: number, maximum: number): string {
  if (typeof value !== "string") {
    throw new RegressionArtifactParseError(`${path} must be a string within its size limit.`);
  }
  const codePointLength = Array.from(value).length;
  if (codePointLength < minimum || codePointLength > maximum) {
    throw new RegressionArtifactParseError(`${path} must be a string within its size limit.`);
  }
  return value;
}

function nullableStringAt(value: unknown, path: string, maximum = MAX_IDENTIFIER_LENGTH): string | null {
  return value === null ? null : stringAt(value, path, 0, maximum);
}

function requiredOneOf<const T extends readonly string[]>(
  value: unknown,
  allowed: T,
  path: string,
): T[number] {
  return oneOfAt(value, allowed, path);
}

function oneOfAt<const T extends readonly string[]>(
  value: unknown,
  allowed: T,
  path: string,
): T[number] {
  if (!isOneOf(value, allowed)) {
    throw new RegressionArtifactParseError(`${path} has an unsupported value.`);
  }
  return value;
}

function isOneOf<const T extends readonly string[]>(value: unknown, allowed: T): value is T[number] {
  return typeof value === "string" && (allowed as readonly string[]).includes(value);
}

function assertBoundedFiniteJson(input: unknown): void {
  const pending: Array<{ value: unknown; depth: number }> = [{ value: input, depth: 0 }];
  while (pending.length > 0) {
    const current = pending.pop();
    if (!current) continue;
    if (current.depth > 8) {
      throw new RegressionArtifactParseError("Regression artifact JSON is too deeply nested.");
    }
    if (typeof current.value === "number" && !Number.isFinite(current.value)) {
      throw new RegressionArtifactParseError("Regression artifact numbers must be finite.");
    }
    if (Array.isArray(current.value)) {
      for (const item of current.value) pending.push({ value: item, depth: current.depth + 1 });
    } else if (typeof current.value === "object" && current.value !== null) {
      for (const item of Object.values(current.value)) {
        pending.push({ value: item, depth: current.depth + 1 });
      }
    }
  }
}
