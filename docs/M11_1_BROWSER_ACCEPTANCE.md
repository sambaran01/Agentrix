# M11.1 Browser Acceptance

**Status: BLOCKED — the coordinator, workers, and Studio are not running, and the executable LLM node path is absent.**

The existing M11 authoring/browser evidence is in `M11_BROWSER_ACCEPTANCE.md` and covers a deterministic non-LLM coordinator DAG only. The M11.1 code changes in this revision were not built into the running coordinator, and Studio was not used to submit a four-node model workflow.

## Required journey results

| Journey | Result | Evidence |
|---|---|---|
| Input → Prompt → LLM → Output | BLOCKED | No executable LLM handler in coordinator/worker runtime |
| Saved-provider selection | BLOCKED | Existing provider metadata UI does not connect to worker attempt resolution |
| Persisted owner in PostgreSQL | VERIFIED LOCAL INTEGRATION | API owner binding and owner immutability covered by the isolated 32-test PostgreSQL suite; not verified through browser |
| Actual fixture response in Studio | NOT TESTED | No coordinator-backed fixture submission |
| Trace and refresh persistence | NOT TESTED | No M11.1 workflow run |
| Strict replay with zero provider calls | NOT TESTED | Durable LLM replay adapter absent |

The existing authoring regression suite was run with:

```powershell
cd web
npm test -- --run src/features/authoring/graph-model.test.ts src/features/authoring/workflow-editor-page.test.tsx
```

Result: **2 files passed, 35 tests passed**. This is frontend regression evidence only and does not count as browser or coordinator acceptance.

Observed existing containers: PostgreSQL (`127.0.0.1:55439`) and Redis (`127.0.0.1:56379`) are running. `docker ps` showed no coordinator, Python/Rust worker, Studio API, or frontend containers. No screenshots, traces, LLM run IDs, or browser results are claimed. The running containers were left untouched.
