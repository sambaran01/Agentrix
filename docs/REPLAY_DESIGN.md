# Recorded replay design (M2)

## Three separate modes
M2 recording, replay, and regression remain in the Python SDK and agent-adapter layer; the Rust durable engine is not an M2 prerequisite.

1. **Recorded-output replay:** substitute captured model/tool responses in a controlled execution.
2. **Fresh re-execution:** invoke model/tools again; behavior can differ.
3. **Seeded simulation:** deterministic simulator handlers/fault rules where supported.

Only mode 1 is called strict replay.

## Capture contract
Record run/scenario version, adapter version, model configuration metadata (without credentials), ordered invocation identifiers, normalized request fingerprints, captured response/error, fault decisions, and effect metadata. Redact secrets before persistence. Include hashes to detect tampering or mismatched inputs; hashes are not proof of privacy.

## Replay algorithm
1. Load recording, validate schema and completeness.
2. Disable all live provider/tool transports; fail startup if a required interception boundary cannot be enforced.
3. Invoke agent with a replay adapter; match each observed call by ordered invocation and normalized request fingerprint.
4. Return recorded response/error; apply recorded simulator effects only under documented replay state rules.
5. On missing/mismatched call, emit `REPLAY_DIVERGENCE` and stop or follow an explicit configured diagnostic mode; never silently call live services.
6. Compare observed sequence, final state, and assertions with recording.

## Limitations
Cannot replay calls that bypass adapters; nondeterministic local code, clocks, thread scheduling, and hidden network calls can diverge. Replay verifies behavior under captured inputs, not how a fresh model would respond. Capture must avoid storing unredacted PII, access tokens, and unnecessary raw prompts.

## Acceptance
Replay a known failure with networking blocked and zero live tool/LLM calls. Deliberately omit a capture and verify fail-closed behavior. Change agent call order and verify divergence report.
