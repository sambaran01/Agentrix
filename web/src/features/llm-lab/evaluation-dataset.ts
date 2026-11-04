import type { EvaluationCase } from "@/lib/evaluation-lab-api";

const MAX_IMPORT_BYTES = 900_000;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function validateCases(value: unknown): EvaluationCase[] {
  if (!Array.isArray(value) || value.length < 1 || value.length > 500) {
    throw new Error("Import between 1 and 500 cases.");
  }
  const seen = new Set<string>();
  return value.map((item, index) => {
    if (!isRecord(item) || typeof item.case_id !== "string" || !/^[A-Za-z0-9_.-]{1,128}$/.test(item.case_id) || !isRecord(item.input)) {
      throw new Error(`Case ${index + 1} needs a unique case_id and a JSON object input.`);
    }
    if (seen.has(item.case_id)) throw new Error(`Case ID “${item.case_id}” is repeated.`);
    seen.add(item.case_id);
    if (item.metadata !== undefined && !isRecord(item.metadata)) {
      throw new Error(`Case ${index + 1} metadata must be a JSON object.`);
    }
    return {
      case_id: item.case_id,
      input: item.input,
      ...(item.expected_output === undefined ? {} : { expected_output: item.expected_output }),
      ...(item.metadata === undefined ? {} : { metadata: item.metadata }),
    };
  });
}

function parseCsv(source: string): EvaluationCase[] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  for (let i = 0; i < source.length; i += 1) {
    const char = source[i]!;
    if (quoted) {
      if (char === '"' && source[i + 1] === '"') { cell += '"'; i += 1; }
      else if (char === '"') quoted = false;
      else cell += char;
    } else if (char === '"') {
      if (cell.length) throw new Error("CSV quotes must begin at the start of a field.");
      quoted = true;
    } else if (char === ",") { row.push(cell); cell = ""; }
    else if (char === "\n" || char === "\r") {
      if (char === "\r" && source[i + 1] === "\n") i += 1;
      row.push(cell); cell = "";
      if (row.some((field) => field.trim())) rows.push(row);
      row = [];
    } else cell += char;
  }
  if (quoted) throw new Error("CSV contains an unclosed quoted field.");
  row.push(cell);
  if (row.some((field) => field.trim())) rows.push(row);
  const headers = rows.shift()?.map((header) => header.trim()) ?? [];
  if (!headers.includes("input")) throw new Error("CSV needs an “input” column; case_id and expected_output are optional.");
  const records = rows.map((fields, index) => {
    if (fields.length !== headers.length) throw new Error(`CSV row ${index + 2} has ${fields.length} fields; expected ${headers.length}.`);
    const record = Object.fromEntries(headers.map((header, i) => [header, fields[i] ?? ""]));
    const parseJson = (text: string) => { try { return JSON.parse(text); } catch { return text; } };
    return {
      case_id: record.case_id || `case-${index + 1}`,
      input: parseJson(record.input ?? ""),
      ...(record.expected_output ? { expected_output: parseJson(record.expected_output) } : {}),
    };
  });
  return validateCases(records);
}

export function parseEvaluationDataset(source: string, filename: string): EvaluationCase[] {
  if (new TextEncoder().encode(source).length > MAX_IMPORT_BYTES) throw new Error("Dataset import must be 900 KiB or smaller.");
  const extension = filename.toLowerCase().split(".").pop();
  if (extension === "csv") return parseCsv(source);
  if (extension === "jsonl" || extension === "ndjson") {
    const records = source.split(/\r?\n/).filter((line) => line.trim()).map((line, index) => {
      try { return JSON.parse(line) as unknown; }
      catch { throw new Error(`Line ${index + 1} is not valid JSON.`); }
    });
    return validateCases(records);
  }
  try { return validateCases(JSON.parse(source) as unknown); }
  catch (error) {
    if (error instanceof SyntaxError) throw new Error("Dataset file must contain a JSON array, JSONL records, or CSV rows.", { cause: error });
    throw error;
  }
}

export function formatEvaluationDataset(cases: EvaluationCase[]): string {
  return `${JSON.stringify(cases, null, 2)}\n`;
}
