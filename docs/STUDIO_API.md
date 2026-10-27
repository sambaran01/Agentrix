# Local Python Studio API

The optional Studio API lets the browser console call the Python SDK's registered
scenario runner, deterministic RAG evaluator, and model comparison API. Python remains
the executor and stores bounded, versioned results under the configured local artifact
directory. The API does not proxy arbitrary SDK methods.

## Install and start

Install the optional server dependencies from the repository root:

```powershell
uv sync --all-packages
```

Or install the SDK extra in an environment that already has Agentrix:

```powershell
uv pip install -e "packages/python-sdk[studio]"
```

Start the server from the project root so the trusted `scenarios/` directory and
`.agentrix/` artifact paths resolve as expected:

```powershell
uv run agentrix studio serve
```

The default listener is `127.0.0.1:8765`. Only IP literal loopback bind addresses
(`127.0.0.1` or `::1`) are accepted; hostnames and non-loopback addresses fail before
Uvicorn starts. `--scenarios-dir` selects a trusted server-side directory at startup;
the browser cannot supply or change it. The API has no interactive docs or OpenAPI
route.

## API v1

Every request and response uses strict Pydantic contracts. Mutations require one exact
local `Origin` from the server allowlist. The default list covers localhost/127.0.0.1
on ports 5173, 4173, and 8765. Configure a different explicit local origin in
`StudioSettings.allowed_origins` when embedding the API; wildcard origins are rejected.

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/health` | Bounded counts and API version; does not probe providers. |
| `GET /api/v1/agents?limit=&offset=` | Registered, installed server-side agent identifiers. |
| `GET /api/v1/scenarios?limit=&offset=` | Valid scenario summaries; no scenario prompts or state are returned. |
| `GET /api/v1/scenarios/{scenario_id}` | Safe validated scenario detail: registered ID, reconstructable fault recipes, assertion types, and limits. |
| `POST /api/v1/scenarios/validate` | Validate a registered scenario identifier. |
| `POST /api/v1/runs` | Execute a registered scenario with optional typed fault controls. |
| `GET /api/v1/runs/{run_id}` | Read a bounded, redacted run summary by canonical run ID. |
| `GET /api/v1/providers` | Safe provider/model/capability metadata and secret-presence booleans. |
| `POST /api/v1/providers/{provider_id}/health` | Explicit, bounded model-list check for adapters that support listing; no generation or download. |
| `POST /api/v1/providers/{provider_id}/test` | Explicit fixed-prompt one-token provider test; opt-in gated and response-redacted. |
| `POST /api/v1/evaluations/rag` | Evaluate supplied bounded retrieval evidence using the SDK evaluator. |
| `GET /api/v1/evaluations/rag/{artifact_id}` | Read a local schema-v1 RAG evaluation artifact. |
| `POST /api/v1/evaluations/groundedness` | Explicit model-judged groundedness check over bounded supplied query/answer/evidence. |
| `GET /api/v1/evaluations/groundedness/{artifact_id}` | Read a local schema-v1 groundedness result. |
| `POST /api/v1/comparisons` | Compare bounded samples against server-registered provider/model pairs. |
| `GET /api/v1/comparisons/{artifact_id}` | Read a local versioned model comparison artifact. |

Scenario, agent, provider, and model selections are identifiers checked against
server-side registries. The browser cannot send file paths, Python source, shell
commands, import names, arbitrary URLs, or provider credentials. Scenario fixtures are
loaded from the trusted directory at server startup; invalid, linked, duplicate, or
over-limit files are not exposed. Run endpoints return summaries rather than prompts,
input state, tool output, or effects.

RAG evaluation accepts at most 100 samples and computes from the provided ranked
document identifiers and relevance labels; it makes no provider call. Model comparison
accepts at most eight registered targets and at most 100 total sample/trial/target
calls. A groundedness judge makes one model call per explicit request, bounds its
query/answer/evidence payload to 48 KiB and 16 documents, and stores only the score,
label, evaluator/provider/model/dataset/corpus provenance, and provider-returned token
usage. It does not store the query, candidate answer, evidence text, or raw judge
response. The judge is fallible model evidence, not objective ground truth. Live
provider calls are disabled by default. The explicit
`--allow-live-provider-calls` flag permits configured OpenAI/Ollama (or other
server-registered) bindings to make real calls, which may incur charges or contact a
local service. Never enable it for a browser origin or network you do not trust.

The provider health route performs model listing only for adapters that advertise
that capability (currently Ollama); it does not generate text or download a model.
The provider test route uses the fixed prompt `Reply with OK.` and a one-token output
limit. For model-list adapters it checks that the selected model is already installed
before generation, so a missing Ollama model is rejected without a pull. The response
returns only status, elapsed time, and provider-returned token usage; it omits response
content. The browser requires a separate confirmation before sending this request.

## Local storage

The default paths are `.agentrix/runs`, `.agentrix/recordings`, and `.agentrix/studio`.
RAG and groundedness evaluation artifacts use canonical JSON envelopes with schema
version 1, UUID identifiers, and result digests. Model comparison uses the SDK's
existing versioned comparison artifact. Reads accept only canonical identifiers and
validate the artifact before returning it. Groundedness artifacts omit the source
query, answer, evidence content, and raw model response. Keep these local directories
private because comparison artifacts can contain hashes and measured provider output
metadata.

For the threat model and bounds, see [STUDIO_SECURITY.md](STUDIO_SECURITY.md).
