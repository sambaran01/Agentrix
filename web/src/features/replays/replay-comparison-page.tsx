import { useRef, useState, type ChangeEvent } from "react";
import { EmptyState, ErrorState, LoadingState, UnavailableState } from "@/components/shared-states";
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
  managed_interactions: "Managed interactions",
  agent_output: "Agent output",
  assertions: "Assertions",
  final_state: "Final state",
};

function unavailableLabel(category: EvidenceCategory): string {
  return CATEGORY_LABELS[category];
}

function EvidenceTable({ evidence }: { evidence: readonly EvidenceComparison[] }) {
  if (evidence.length === 0) {
    return <UnavailableState title="No comparison evidence">This result contains no evidence categories.</UnavailableState>;
  }

  return (
    <div className="replay-table-wrap">
      <table className="replay-table" aria-label="Compared evidence">
        <thead>
          <tr><th scope="col">Category</th><th scope="col">Outcome</th><th scope="col">Required</th><th scope="col">Provenance</th></tr>
        </thead>
        <tbody>
          {evidence.map((item) => (
            <tr key={item.category}>
              <th scope="row">{CATEGORY_LABELS[item.category]}</th>
              <td><StatusLabel status={item.status} /></td>
              <td>{item.required ? "Yes" : "No"}</td>
              <td>{item.provenance}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DifferenceList({ differences }: { differences: readonly RegressionDifference[] }) {
  if (differences.length === 0) {
    return <p className="replay-copy">No differences were recorded in this comparison.</p>;
  }

  return (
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
  const unavailable = new Set(result.unavailable_evidence);
  const unavailableAssertion = unavailable.has("assertions") || result.evidence.some(
    (item) => item.category === "assertions" && item.status === "UNAVAILABLE",
  );
  const unavailableFinalState = unavailable.has("final_state") || result.evidence.some(
    (item) => item.category === "final_state" && item.status === "UNAVAILABLE",
  );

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
          <div><dt>Recorded replay duration</dt><dd>{formatDuration(duration)}</dd></div>
          <div><dt>Regression result ID</dt><dd className="replay-mono">{result.regression_id}</dd></div>
        </dl>
      </div>

      <div className="replay-panel">
        <div className="replay-panel__heading"><h3>Evidence comparison</h3><span>{result.evidence.length} categories</span></div>
        <EvidenceTable evidence={result.evidence} />
      </div>

      <div className="replay-panel">
        <div className="replay-panel__heading"><h3>Differences</h3><span>{result.differences.length} recorded</span></div>
        <DifferenceList differences={result.differences} />
      </div>

      <div className="replay-panel">
        <div className="replay-panel__heading"><h3>Diagnostics</h3><span>{result.diagnostics.length} recorded</span></div>
        <DiagnosticList diagnostics={result.diagnostics} />
      </div>

      {unavailable.size > 0 || unavailableAssertion || unavailableFinalState ? (
        <section className="replay-panel" aria-label="Unavailable evidence">
          <div className="replay-panel__heading"><h3>Unavailable evidence</h3></div>
          {unavailableAssertion ? <p>Assertions were not reevaluated during strict replay.</p> : null}
          {unavailableFinalState ? <p>Final workflow state was not reconstructed by strict replay.</p> : null}
          {[...unavailable]
            .filter((category) => category !== "assertions" && category !== "final_state")
            .map((category) => <p key={category}>{unavailableLabel(category)} evidence is unavailable.</p>)}
        </section>
      ) : null}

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
