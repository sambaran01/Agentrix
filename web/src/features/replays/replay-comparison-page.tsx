import { useRef, useState, type ChangeEvent } from "react";
import { EmptyState, ErrorState, LoadingState } from "@/components/shared-states";
import { PageHeader } from "@/components/page-header";
import { StatusLabel } from "@/components/status-label";
import { durationBetween, formatDuration, formatTimestamp } from "@/lib/format";
import {
  MAX_REGRESSION_ARTIFACT_BYTES,
  parseRegressionArtifact,
  type EvidenceCategory,
  type EvidenceComparison,
  type RegressionArtifact,
  type RegressionDifference,
  type RegressionDiagnostic,
} from "./regression-artifact";
import "./replays.css";

const CATEGORY_LABELS: Record<EvidenceCategory, string> = {
  managed_interactions: "Managed tool, model, and retrieval calls",
  agent_output: "Structured agent output",
  assertions: "Assertion outcomes",
  final_state: "Final state",
};

function unavailableLabel(category: EvidenceCategory): string {
  return CATEGORY_LABELS[category];
}

const EVIDENCE_CATEGORIES: readonly EvidenceCategory[] = [
  "managed_interactions",
  "agent_output",
  "assertions",
  "final_state",
];

function EvidenceTable({
  evidence,
  unavailableEvidence,
}: {
  evidence: readonly EvidenceComparison[];
  unavailableEvidence: readonly EvidenceCategory[];
}) {
  const byCategory = new Map(evidence.map((item) => [item.category, item]));
  const unavailable = new Set(unavailableEvidence);

  return (
    <>
      {evidence.length === 0 ? <p className="replay-copy">No comparison evidence was recorded in this artifact.</p> : null}
      <div className="replay-table-wrap">
        <table className="replay-table" aria-label="Compared evidence">
          <thead>
            <tr><th scope="col">Boundary</th><th scope="col">Outcome</th><th scope="col">Required</th><th scope="col">Provenance</th></tr>
          </thead>
          <tbody>
            {EVIDENCE_CATEGORIES.map((category) => {
              const item = byCategory.get(category);
              const status = item?.status ?? (unavailable.has(category) ? "UNAVAILABLE" : "NOT RECORDED");
              const provenance = item?.provenance ?? (unavailable.has(category)
                ? "The artifact marks this boundary unavailable but has no per-boundary provenance."
                : "No evidence category for this boundary was included in the artifact.");
              return (
                <tr key={category}>
                  <th scope="row">{CATEGORY_LABELS[category]}</th>
                  <td><StatusLabel status={status} /></td>
                  <td>{item ? (item.required ? "Yes" : "No") : "Unknown"}</td>
                  <td>{provenance}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}

function DifferenceList({ differences }: { differences: readonly RegressionDifference[] }) {
  if (differences.length === 0) {
    return <p className="replay-copy">No differences were recorded in this comparison.</p>;
  }

  return (
    <>
      <p className="replay-copy">The artifact stores comparison codes and redacted JSON paths; raw before and after values are not stored.</p>
      <ul className="replay-evidence-list">
        {differences.map((item, index) => (
          <li key={`${item.category}:${item.code}:${index}`}>
            <div className="replay-evidence-list__heading">
              <strong>{CATEGORY_LABELS[item.category]}</strong>
              <code>{item.code}</code>
            </div>
            {item.path ? <p className="replay-mono">Path: {item.path}</p> : null}
            <p>{item.message}</p>
          </li>
        ))}
      </ul>
    </>
  );
}

function DiagnosticList({ diagnostics }: { diagnostics: readonly RegressionDiagnostic[] }) {
  if (diagnostics.length === 0) {
    return <p className="replay-copy">No diagnostics were recorded.</p>;
  }

  return (
    <ul className="replay-evidence-list">
      {diagnostics.map((item, index) => (
        <li key={`${item.code}:${index}`}>
          <div className="replay-evidence-list__heading"><code>{item.code}</code></div>
          <p>{item.message}</p>
        </li>
      ))}
    </ul>
  );
}

function RegressionResultView({ artifact }: { artifact: RegressionArtifact }) {
  const result = artifact.result;
  const duration = durationBetween(result.started_at, result.ended_at);
  const evidenceByCategory = new Map(result.evidence.map((item) => [item.category, item]));
  const unavailable = new Set(result.unavailable_evidence);
  for (const item of result.evidence) {
    if (item.status === "UNAVAILABLE") unavailable.add(item.category);
  }
  const unavailableCategories = EVIDENCE_CATEGORIES.filter((category) => unavailable.has(category));
  const hasUnavailableEvidence = unavailableCategories.length > 0;

  return (
    <section className="replay-result" aria-label="Regression result">
      <div className="replay-result__summary">
        <div>
          <p className="replay-eyebrow">Local M2 comparison</p>
          <div className="replay-result__title">
            <h2>Replay outcome</h2>
            <div role="status" aria-label={result.status}>
              <StatusLabel status={result.status} />
            </div>
          </div>
        </div>
        <dl className="replay-facts">
          <div><dt>Source recording</dt><dd>{result.source_recording_id ?? "Unavailable"}</dd></div>
          <div><dt>Source run</dt><dd>{result.source_run_id ?? "Unavailable"}</dd></div>
          <div><dt>Replay ID</dt><dd>{result.replay_id ?? "Unavailable"}</dd></div>
          <div><dt>Trusted agent identifier</dt><dd>{result.agent_identifier ?? "Unavailable"}</dd></div>
          <div><dt>Started</dt><dd>{formatTimestamp(result.started_at)}</dd></div>
          <div><dt>Ended</dt><dd>{formatTimestamp(result.ended_at)}</dd></div>
          <div><dt>Recorded comparison elapsed</dt><dd>{formatDuration(duration)}</dd></div>
          <div><dt>Regression result ID</dt><dd className="replay-mono">{result.regression_id}</dd></div>
        </dl>
      </div>

      <div className="replay-panel">
        <div className="replay-panel__heading"><h3>Evidence comparison</h3><span>{result.evidence.length} categories</span></div>
        <EvidenceTable evidence={result.evidence} unavailableEvidence={result.unavailable_evidence} />
      </div>

      <div className="replay-panel">
        <div className="replay-panel__heading"><h3>Differences</h3><span>{result.differences.length} recorded</span></div>
        <DifferenceList differences={result.differences} />
      </div>

      <div className="replay-panel">
        <div className="replay-panel__heading"><h3>Diagnostics</h3><span>{result.diagnostics.length} recorded</span></div>
        <DiagnosticList diagnostics={result.diagnostics} />
      </div>

      {hasUnavailableEvidence ? (
        <section className="replay-panel" aria-label="Unavailable or missing evidence">
          <div className="replay-panel__heading"><h3>Unavailable or missing evidence</h3></div>
          <ul className="replay-evidence-list">
            {unavailableCategories.map((category) => (
              <li key={`unavailable:${category}`}>
                <div className="replay-evidence-list__heading">
                  <strong>{unavailableLabel(category)}</strong>
                  <StatusLabel status="UNAVAILABLE" />
                </div>
                <p>{category === "assertions"
                  ? "Strict replay does not reevaluate assertion outcomes."
                  : category === "final_state"
                    ? "Strict replay does not reconstruct final workflow state."
                    : evidenceByCategory.get(category)?.provenance ?? "The artifact marks this boundary unavailable."}</p>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className="replay-panel" aria-label="Regression trend">
        <div className="replay-panel__heading"><h3>Regression trend</h3><span>Unavailable</span></div>
        <p className="replay-copy">Historical regression trend is unavailable: one imported artifact does not provide a historical series. This comparison has no baseline/replay duration pair.</p>
      </section>

      <aside className="replay-caveat" aria-label="Replay limitations">
        <strong>Replay boundary</strong>
        <p>Strict replay covers Agentrix-managed interactions only. Direct network calls by trusted agent code are not sandboxed. This M2 comparison is separate from durable workflow events and distributed trace spans.</p>
      </aside>
    </section>
  );
}

export function ReplayComparisonPage() {
  const [artifact, setArtifact] = useState<RegressionArtifact | null>(null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const requestSequence = useRef(0);

  async function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = "";
    const sequence = ++requestSequence.current;
    setArtifact(null);
    setFileName(null);
    setError(null);
    setLoading(false);
    if (!file) return;

    if (file.size > MAX_REGRESSION_ARTIFACT_BYTES) {
      setError("Regression artifact exceeds the 1 MiB limit.");
      return;
    }

    setLoading(true);
    try {
      const text = await file.text();
      const parsed = parseRegressionArtifact(text);
      if (sequence === requestSequence.current) {
        setArtifact(parsed);
        setFileName(file.name);
      }
    } catch (cause) {
      if (sequence === requestSequence.current) {
        setError(cause instanceof Error ? cause.message : "Regression artifact could not be read.");
      }
    } finally {
      if (sequence === requestSequence.current) setLoading(false);
    }
  }

  return (
    <main className="replay-page" id="main-content">
      <PageHeader
        eyebrow="M2 replay evidence"
        title="Replay comparison"
        description="Import a local, versioned regression artifact to inspect strict replay evidence. The browser reads evidence only; it never executes an agent."
      />

      <section className="replay-import" aria-label="Local artifact import">
        <div>
          <h2>Choose a regression artifact</h2>
          <p>Import the JSON file produced by <code>agentrix regress --save-artifact</code>. Maximum file size: 1 MiB.</p>
        </div>
        <label className="replay-file-picker">
          <span>Regression artifact JSON file</span>
          <input
            aria-label="Regression artifact JSON file"
            type="file"
            accept=".json,application/json"
            onChange={(event) => void handleFileChange(event)}
          />
        </label>
      </section>

      <p className="replay-local-note">Imported files stay in this page’s memory and are not uploaded or stored in browser storage.</p>
      <p className="replay-stream-note">This is a local M2 regression artifact. It does not merge with durable workflow traces or PostgreSQL events.</p>
      {fileName ? <p className="replay-file-name">Selected file: <strong>{fileName}</strong>. Unverified local file; the console cannot verify who created or edited it.</p> : null}

      {loading ? <LoadingState title="Reading regression artifact">Validating the bounded versioned report locally.</LoadingState> : null}
      {error ? <ErrorState title="Regression artifact was not imported">{error}</ErrorState> : null}
      {!loading && !error && !artifact ? (
        <EmptyState title="Choose a regression artifact">The report will be validated locally before any evidence is shown.</EmptyState>
      ) : null}
      {artifact ? <RegressionResultView artifact={artifact} /> : null}
    </main>
  );
}
