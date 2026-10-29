# M10 replay and artifact security evidence

**Scope:** Python recording, local artifact reads/writes, and strict managed-boundary replay.
**Environment:** Windows, Python 3.12.10, project `uv` environment. Focused pytest required the approved local execution environment because sandboxed pytest temp setup and Windows asyncio loopback setup were blocked.

## Trust model

Recordings and replay artifacts are local, unsigned JSON files. The reader rejects malformed or unsupported structures, checks UUID paths and symlink components, enforces a byte bound, and reapplies configured field-name redaction. This validates shape and known sensitive names; it does not authenticate an artifact or find every secret in free text.

Strict replay validates a complete recording and consumes its ordered managed interaction list. It returns stored tool/model/retrieval responses or recorded errors. It does not call registered managed handlers or recommit prior effects. The selected Python agent remains trusted code with the current user's privileges. Agentrix does not sandbox agent code, stop direct network/file access outside managed boundaries, or claim prompt-injection immunity.

Prompt, retrieved-document, tool-response, role-spoof, encoded-instruction, data-exfiltration, logging-disable, and policy-override strings are represented in the adversarial test corpus as untrusted data. The test checks persistence and replay behavior only; it does not claim that a model will refuse malicious instructions. Unknown tool names and invalid arguments are rejected at the explicit simulation registry boundary, but arbitrary installed Python can bypass that boundary by making unmanaged calls.

## Test evidence

Command:

```powershell
uv --cache-dir .uv-cache run pytest --basetemp .m10-pytest-final -q -rs tests/test_m10_replay_security.py tests/test_recording.py tests/test_replay.py
```

Result: **74 passed, 1 skipped**. Ruff lint and format checks on the new test module also passed.

| Case | Result | Evidence and limit |
|---|---|---|
| Injection corpus in recorded agent input and managed response | PASS | Prompt and retrieved text remain data; replay uses the capture. This is not a prompt-injection defense test. |
| Strict replay network denial | PASS | Test denies `socket.create_connection`, raw `socket.connect`/`connect_ex`, `HTTPConnection.connect`, and `urllib.request.urlopen`. A sentinel request to a documentation-only IP is rejected by the hook before networking. Two strict replays then complete with zero denied connection attempts and zero registered-handler calls. Other runtimes or native networking paths are outside this test guard. |
| Repeated replay consistency | PASS | Both replays return `REPLAYED` and consume the same one captured interaction. Existing [replay tests](../tests/test_replay.py) also cover extra, missing, mismatched, and corrupt recordings. |
| Synthetic credential redaction | PASS | A synthetic `authorization` value is absent from the artifact; agent input, request, and response are redacted and replay fails closed because the exact input is unavailable. This does not detect credentials in ordinary free-text fields. |
| Malformed artifact parsing | PASS | Invalid UTF-8, malformed JSON, duplicate JSON keys, and non-finite numbers fail closed. Existing reader coverage also rejects invalid IDs/path traversal and unsupported schema versions. |
| Size bound | PASS | A one-byte read limit rejects a normal artifact; existing tests cover writer bounds and canonical payload bounds. |
| Symlink path guard | PASS (mocked) | A mocked symlink at the target path causes the writer to reject the write and preserves the existing content. |
| Real filesystem symlink target | BLOCKED | Windows symlink creation raised `OSError` in the test environment; the test is skipped rather than counted as a pass. |
| Same-UUID trusted writer replacement | PASS by existing contract | `RecordingWriter` writes atomically with same-directory temporary files and `os.replace`; the API is a trusted local writer, not an artifact-import endpoint. Symlink checks reject the target before replacement when observed. Concurrent filesystem replacement remains a documented race. |
| Registered-tool authorization | PASS | Requests for unregistered filesystem/network tool names and invalid arguments are rejected without invoking the registered handler or committing effects. This is an allowlist at the managed tool boundary, not an OS permission system. |

Existing focused reader and replay regressions can be run with:

```powershell
uv --cache-dir .uv-cache run pytest --basetemp .m10-pytest-tmp -q tests/test_recording.py tests/test_replay.py
```

The root M10 coordinator owns full-suite verification. No live provider, external target, real credential, `.env`, `.aws`, or `.agentrix` data was accessed for this work.

## Findings

No replay or recording defect requiring a production-code change was confirmed in this scope. The residual risks are the documented trust boundary: recordings are unsigned and editable, field-name redaction cannot find every secret, path checks are not race-free, and trusted Python agent code can bypass managed replay with unmanaged effects or network calls.
