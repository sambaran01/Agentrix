# Recorded replay design (M2)

## M2.1 recording and M2.2 replay
M2.1 adds opt-in recording and M2.2 adds strict offline replay. Neither feature
captures model-provider calls or automatically intercepts libraries.
`Agentrix.run(scenario, record=True)` captures calls made through
Agentrix-registered simulated tools; direct HTTP/LLM SDK calls and other
operations outside that boundary are not observed. `agentrix test <scenario>
--record` enables the same capture for the CLI.

The version-1 recording envelope contains `recording_schema_version`, recording
and source-run UUIDs, scenario/agent identifiers, a UTC creation timestamp,
canonicalization version, optional canonical agent input, ordered interactions,
explicit completeness counts/scope, and limited run status metadata. New M2.1
captures include agent input because the replay CLI has no separate scenario
argument. Older v1 recordings without it remain readable but are unavailable for
replay. Each interaction has a sequence and interaction ID, tool identifier,
invocation/event/attempt IDs, canonical request arguments, optional response or
structured error, outcome, timing, and effect IDs from the actual M1 effect ledger.
Effect IDs are never inferred from response success. Outcomes distinguish normal
responses, tool/service errors, before/after-execution timeouts, handler failures,
idempotent replay responses, cancellation, and tool-call-limit rejection.

### Canonical request representation
Canonical payloads use `agentrix-json-v1`, not RFC 8785. Only exact JSON values
are accepted; arbitrary Python objects are not stringified or coerced. Object
keys are sorted by Python Unicode code-point order, array order is preserved,
strings are UTF-8 JSON with no unnecessary ASCII escaping, and separators are
`,` and `:` without whitespace. Integers remain exact decimal integers; booleans
are distinct from integers, and integers are distinct from floats. Finite floats
use Python's shortest round-trip JSON spelling; `-0.0` remains distinct from
`0.0`. Python integer `-0` is already represented as `0`. Non-finite floats,
non-string object keys, cycles, values nested more than 64 levels, and
non-JSON Python objects are rejected. No Unicode normalization is applied.

Repeated values serialize identically under this algorithm and supported Python
runtime. Cross-language/canonical-number compatibility is not claimed. Replay
requires `agentrix-json-v1` and compares the canonical request strings exactly,
including strict JSON type distinctions and the separately captured idempotency
key. Unsupported versions and unavailable payloads fail closed.

### Completeness and unavailable payloads
`COMPLETE` means every interaction observed through the registered-tool boundary
has a terminal response/error record and none were omitted by capture limits. It
does not claim that arbitrary external operations were intercepted, that every
payload remains available, or that the recording is replayable. In particular,
redacted or size-limited payloads have no canonical JSON value and carry an
explicit `availability` marker, reason, and unavailable paths. Payload byte
limits are checked against canonical UTF-8 size before JSON serialization. A
cancelled tool still active at run finalization is recorded as unfinished and
makes the recording `INCOMPLETE`. Capture or persistence failure is `FAILED`. Scenario assertion
failure is independent: a failed scenario can have a `COMPLETE` recording.
Agent input is persisted as a separately redacted payload; a missing, redacted,
or size-limited input makes the recording unavailable for replay.

### Persistence and privacy
Recordings are stored at
`.agentrix/recordings/<recording-uuid>/recording.json`, with an 8 MiB serialized
artifact bound, UUID-only paths, duplicate-key/schema checks, symlink checks, and
same-directory temporary-file plus atomic replacement. Reader output is validated
and re-redacted. Sensitive field names (including idempotency keys) cause the
whole affected payload to be stored as unavailable, never as a fabricated JSON
placeholder. Raw canonical payloads exist only in the opt-in in-memory capture;
the persisted copy is separately redacted. Field-name detection is not complete
secret detection: values under ordinary names, free text, and tool identifiers
may still contain sensitive data. Local files are unsigned and filesystem race
protection is not complete.

## Three separate modes
M2 recording, replay, and regression remain in the Python SDK and agent-adapter layer; the Rust durable engine is not an M2 prerequisite.

1. **Recorded-output replay:** substitute captured model/tool responses in a controlled execution.
2. **Fresh re-execution:** invoke model/tools again; behavior can differ.
3. **Seeded simulation:** deterministic simulator handlers/fault rules where supported.

Only mode 1 is called strict replay.

## M2.2 strict replay contract
`await app.replay(recording_id)` safely reads the recording, requires `COMPLETE`
capture and replayable payloads, resolves the recorded agent identifier from the
application's explicit registry, and runs it with a replay-only implementation of
the managed tool interface. It does not construct a simulation session, consult
the tool registry, or invoke tool handlers. The CLI command
`agentrix replay <recording-id>` loads the matching trusted installed agent entry
point. Entry-point code remains ordinary trusted Python, not a sandbox.

The replay boundary uses one lock-protected cursor over contiguous interaction
sequences. Each call must match the next sequence, exact tool identifier,
`agentrix-json-v1` request arguments, and the separately captured idempotency key.
Successful and idempotent-replay outcomes return the recorded JSON object;
recorded timeouts and structured errors are raised as safe typed tool errors.
Extra, missing, reordered, or mismatched calls poison the cursor and produce a
divergence result. Diagnostic messages identify sequence and mismatch category
but omit tool identifiers, request values, and idempotency keys. Calls made
concurrently are ordered by which call reaches the managed boundary first;
replay preserves that observed order but
does not guarantee a scheduler order for agent-created concurrent tasks.

Replay preflight rejects non-`COMPLETE` recordings, unavailable/redacted agent
input, requests, idempotency keys, or successful responses, unsupported outcomes,
and unknown canonicalization versions. In particular, M2.1 always redacts
idempotency keys, so a recording containing one (including the safe refund demo)
cannot be replayed unless a future explicitly approved privacy contract makes an
exact value available. Redaction is not weakened for replay.

`ReplayResult.outcome == REPLAYED` means the agent returned valid JSON and
consumed the full captured managed-tool sequence; it does not mean the source
scenario passed its assertions. A changed sequence yields `DIVERGED`; an agent
exception after otherwise matching calls yields `AGENT_ERROR`. Cancellation of
the replay task propagates normally and does not leave replay tool calls running.
Recorded fault outcomes are returned as observed; handlers are never re-executed.

### Historical evidence and assertions
The result exposes effect IDs from the recording as `historical_effect_ids` and
always has an empty `newly_committed_effect_ids`. These are evidence identifiers,
not newly committed effects. Replay does not reconstruct final state because M2.1
does not store state transitions, does not mutate a simulator, and does not
re-evaluate scenario assertions because the recording does not contain their
definitions. Effect counts and final-state assertions must be evaluated against
the original run report or a future versioned evidence contract; they are not
replayed as new execution evidence.

Replay prevents live calls only through Agentrix's managed tool boundary. It does
not block direct HTTP calls or sandbox arbitrary agent code. Nondeterministic
local code, clocks, or call scheduling can cause explicit divergence. It does
not claim byte-identical outputs or universal deterministic execution.
Replay does not currently apply the source scenario's wall-clock timeout because
that limit is not part of the recording contract. Async replay can be cancelled
cooperatively by its caller; a synchronous agent that blocks the event loop cannot
be forcibly stopped safely.

## Limitations
Cannot replay calls that bypass adapters; nondeterministic local code, clocks, thread scheduling, and hidden network calls can diverge. Replay verifies behavior under captured inputs, not how a fresh model would respond. Capture must avoid storing unredacted PII, access tokens, and unnecessary raw prompts.

## M2.4 LangGraph compatibility
LangGraph agents use the same replay boundary as other async agents. Graph nodes
must issue calls through `ExecutionContext.tools` or tools created by
`make_agentrix_tools`; those calls consume the existing sequential recording
cursor. Replay never executes simulator handlers, effects are historical only,
and scheduler-order divergence is not corrected. Graph code that calls an
unmanaged HTTP client, provider, or external tool is outside capture and can
still make live calls; replay is not network isolation. Safe refund recordings
whose idempotency keys are redacted remain unavailable, without weakening the
existing redaction policy.

## CLI exit codes
- `0`: exact managed interaction sequence consumed and agent returned valid JSON.
- `1`: replay divergence (extra, missing, reordered, or mismatched call).
- `2`: invalid/missing/unsupported/incomplete/unavailable recording, unavailable
  agent plugin, or agent execution error.

## M2.3 regression comparison
`await app.regress(recording_id)` uses the same strict replay engine and its
ordered cursor; it does not implement a second interaction matcher. The default
required evidence is managed-interaction equivalence plus agent-output
equivalence. Managed interactions are always required. Callers may provide
`required_categories` to replace the optional required set; selecting assertions
or final state makes the result unavailable because replay does not reevaluate
assertions or reconstruct state.

Every category is reported independently as `MATCH`, `DIFFERENT`,
`UNAVAILABLE`, or `NOT_REQUESTED`. This version always checks managed
interactions and checks agent output when source and replay outputs are
available; assertions and final state are explicitly `UNAVAILABLE`. Historical
assertion results and state in a linked run report remain source-run evidence,
not current replay evidence. No historical effect is recommitted or counted as
a new effect. Replay cannot synthesize state transitions from responses.
`NOT_REQUESTED` is reserved for a future comparison policy that explicitly
omits a category; current M2.3 always reports all four categories.

Agent output is read from the strictly validated, redacted source run report
linked by `source_run_id`; schema-v1 recording payloads do not contain source
agent output. The linked report must match the recording's run, scenario, schema
version, and agent. Replay output is kept in memory for comparison only and is
not included in regression results. Comparison uses `agentrix-json-v1`, keeps
JSON types distinct, recurses through objects and arrays, and reports bounded
JSON Pointer paths without values. A redaction marker, missing report/output,
or output above the comparison size/depth/node/difference limits makes output
evidence unavailable. The literal string `[REDACTED]` is conservatively treated
as a marker, even if an agent intentionally returned that exact string.

Status precedence is: `ERROR` for replay execution/engine errors; `DIVERGED` for
strict managed-interaction mismatch; `UNAVAILABLE` when a required evidence
category is unavailable; `REGRESSION` for any compared difference; otherwise
`MATCH`. A difference in optional evidence still reports `REGRESSION`; optional
unavailable evidence is visible but does not block `MATCH`. `MATCH` means only
that required, available evidence matched—it is not proof of scenario assertion
or final-state equivalence. The CLI `agentrix regress <recording-id>` exits 0
for `MATCH`, 1 for `REGRESSION`/`DIVERGED`, and 2 for unavailable evidence,
invalid artifacts, or execution errors.

Concurrent calls follow the M2.2 single cursor: sequence is determined by which
call reaches the managed boundary first. Regression does not reorder calls or
promise scheduler determinism. Run reports and recordings are unsigned local
files; schema validation does not make edited artifacts cryptographic proof.

## M2.2 acceptance
Tests replay a timeout-after-commit recording with no handler invocation, reject
missing or changed interactions and unavailable payloads, preserve historical
effect IDs without recommitting them, and verify the replay CLI result/exit codes.

## M2.5 model/retrieval extension
Recording schema v2 adds typed managed-boundary tags and operation names while
the reader continues to accept schema v1 tool recordings. A model record stores
provider identifier, canonical `ModelRequest`, and typed response or safe
structured error. A retrieval record stores retriever identifier, canonical
query/top-k request, and ordered document payload/IDs or error. Payloads use the
existing `agentrix-json-v1` canonicalizer and size limits; the writer/reader
reapply field-name redaction and explicit unavailable markers.

Strict replay consumes these records with the same single sequential cursor as
tool calls. It validates model/retrieval request and response contracts during
preflight, then matches boundary kind, operation, provider/retriever identifier,
and exact canonical request before returning the captured typed value or
re-raising the captured safe error. Provider/retriever registries are never
consulted. A changed order/request, unsupported outcome/version, malformed
captured contract, or unavailable redacted payload fails closed. Historical
effects remain historical IDs; model/retrieval calls have no newly committed
business effects, and no state is synthesized from retrieved documents.

Managed-call-limit outcomes preserve their typed limit and 1-based invocation
metadata in schema v2. Replay reconstructs `ManagedCallLimitError` from this
metadata so an agent's explicit limit-error handling remains observable. Older
or malformed limit records without the required details fail replay preflight
as unavailable rather than substituting a generic provider error.

`COMPLETE` means all observed managed calls have terminal captured outcomes
within capture bounds; it says nothing about direct calls outside Agentrix or
whether redacted data can replay. Strict replay is not a network sandbox: trusted
agent code can still make direct external calls. Concurrent interactions use
capture-entry ordering and may diverge if a rerun enters boundaries in a
different order.
## M4.4 retrieval adapter and fault capture
M4.4 keeps vector-store access behind the existing managed retriever boundary.
Recording schema v3 adds bounded fault metadata to the observed retrieval
interaction; v1 and v2 readers remain supported. The recorded response is the
post-fault response actually observed by the agent. A fault does not turn a
missing/unavailable capture into a fabricated response. Strict replay validates
the canonical request and returns that captured response without opening
Chroma, Qdrant, pgvector, or any retriever.

Recording schema v4 adds the provider-selected model ID to successful managed
model responses and a provider request ID to typed failed model interactions
when the provider supplies those values. The reader continues to accept v1–v4;
v4 metadata in a v1–v3 envelope is rejected as a schema mismatch. Replay returns
the captured model metadata or reconstructs the safe typed error with its
request ID, and it still does not contact the provider.

Recording schema v5 adds explicit provenance tags for injected provider
unavailability, partial responses, retry exhaustion, context overflow, and
invalid tool calls or arguments. New fault tags are rejected in v1–v4
envelopes, so existing v1–v4 artifacts retain their prior validation rules;
v5 readers continue to accept those earlier versions. Provider metadata added
in v4 remains valid in v5. Replay reconstructs these recorded failures without
calling a provider, retriever, or tool handler.

Redacted prompt, query, document, metadata or response fields continue to make
the relevant interaction unavailable for exact replay. Local M2 records are
not automatically attached to M4.3 distributed worker attempts. No distributed
recording or replay guarantee is added.

## M4.5 diagnostic traces are not recordings

M4.5 diagnostic spans correlate to distributed workflow attempts but do not
contain managed interaction requests/responses or enough evidence for strict
replay. They must never be passed to the M2 reader or described as a replay
artifact. Existing M2 recording IDs may be linked by application code, but no
durable distributed correlation manifest or attempt-merging guarantee is
implemented. Missing distributed recording evidence remains unavailable.

The distributed trace ID is a correlation value derived from the workflow ID;
each attempt has its own attempt-root span and diagnostic batch. A local M2
recording ID is a separate identity and is not inferred from a trace ID,
workflow ID, or attempt ID. Diagnostic spans may be removed by their retention
policy, while M2 recordings remain governed by their own storage lifecycle.
Trace completeness does not upgrade diagnostic data into replay evidence.

## M4.6 distributed reliability evidence

Distributed stress and recovery reports are separate from M2 replay artifacts.
The local M4.6 harness records workflow outputs, attempt/fence and diagnostic
correlation, latency samples, and PostgreSQL growth; it does not create
replayable recordings or establish deterministic behavior for new external
LLM/provider calls. See `docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md` for the
measured local scope and untested fault boundaries.
