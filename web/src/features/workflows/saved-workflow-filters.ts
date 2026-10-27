const STORAGE_KEY = "agentrix.saved-workflow-filters.v1";
const MAX_PRESETS = 10;
const MAX_NAME_LENGTH = 40;

export type SavedWorkflowFilterStatus =
  | "ALL"
  | "PENDING"
  | "RUNNING"
  | "NEEDS_ATTENTION"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED";

export type SavedWorkflowFilterRange = "all" | "1h" | "6h" | "24h" | "7d" | "30d";

export interface SavedWorkflowFilter {
  name: string;
  status: SavedWorkflowFilterStatus;
  range: SavedWorkflowFilterRange;
}

const STATUSES = new Set<SavedWorkflowFilterStatus>([
  "ALL", "PENDING", "RUNNING", "NEEDS_ATTENTION", "COMPLETED", "FAILED", "CANCELLED",
]);
const RANGES = new Set<SavedWorkflowFilterRange>(["all", "1h", "6h", "24h", "7d", "30d"]);

function validName(value: unknown): value is string {
  return typeof value === "string"
    && value.length <= MAX_NAME_LENGTH
    && value.trim().length > 0
    && value.trim().length <= MAX_NAME_LENGTH
    && !value.split("").some((character) => {
      const code = character.charCodeAt(0);
      return code < 32 || code === 127;
    });
}

function isFilter(value: unknown): value is SavedWorkflowFilter {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const candidate = value as Record<string, unknown>;
  return validName(candidate.name)
    && typeof candidate.status === "string"
    && STATUSES.has(candidate.status as SavedWorkflowFilterStatus)
    && typeof candidate.range === "string"
    && RANGES.has(candidate.range as SavedWorkflowFilterRange);
}

export function parseSavedWorkflowFilters(raw: string | null): SavedWorkflowFilter[] {
  if (!raw || raw.length > 8_192) return [];
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const result: SavedWorkflowFilter[] = [];
    for (const value of parsed.slice(0, MAX_PRESETS)) {
      if (!isFilter(value)) continue;
      const name = value.name.trim();
      if (result.some((item) => item.name.toLocaleLowerCase() === name.toLocaleLowerCase())) continue;
      result.push({ name, status: value.status, range: value.range });
    }
    return result;
  } catch {
    return [];
  }
}

export function saveWorkflowFilter(
  filters: readonly SavedWorkflowFilter[],
  name: string,
  status: SavedWorkflowFilterStatus,
  range: SavedWorkflowFilterRange,
): SavedWorkflowFilter[] | null {
  if (!validName(name) || !STATUSES.has(status) || !RANGES.has(range)) return null;
  const normalizedName = name.trim();
  const next = filters.filter((item) => item.name.toLocaleLowerCase() !== normalizedName.toLocaleLowerCase());
  if (next.length >= MAX_PRESETS) return null;
  return [...next, { name: normalizedName, status, range }];
}

export function removeWorkflowFilter(
  filters: readonly SavedWorkflowFilter[],
  name: string,
): SavedWorkflowFilter[] {
  return filters.filter((item) => item.name !== name);
}

export function readSavedWorkflowFilters(): SavedWorkflowFilter[] {
  if (typeof window === "undefined") return [];
  try {
    return parseSavedWorkflowFilters(window.localStorage.getItem(STORAGE_KEY));
  } catch {
    return [];
  }
}

export function writeSavedWorkflowFilters(filters: readonly SavedWorkflowFilter[]): boolean {
  if (typeof window === "undefined") return false;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(filters.slice(0, MAX_PRESETS)));
    return true;
  } catch {
    return false;
  }
}
