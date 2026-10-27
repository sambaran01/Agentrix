# Opt-in OpenAI live evidence

The ordinary pytest suite excludes the `live` marker. Offline guard tests and
mocked provider tests do not prove that an authenticated request works.
`tests/live/test_openai_live.py` provides one separately gated live test.

Requirements for an intentional live run:

- Install the optional `agentrix[openai]` extra. The locked OpenAI 3.37 SDK
  uses `httpx2`; the harness uses its SDK-compatible client and transport from
  that extra, without requiring the separate Ollama/durable `httpx` extra.
- Have an existing `OPENAI_API_KEY` in the environment; do not put it in a
  scenario, source file, shell transcript, report, or test command.
- Set `AGENTRIX_OPENAI_MODEL` explicitly to a Chat Completions model that
  supports `max_tokens` and a 16-token output limit.
- Set `AGENTRIX_RUN_LIVE_OPENAI=1` explicitly. Any other value blocks the test.
- Obtain authorization before making a paid call when operating as an agent.

For PowerShell, with the credential already configured:

```powershell
$env:AGENTRIX_OPENAI_MODEL = '<explicit-compatible-model-id>'
$env:AGENTRIX_RUN_LIVE_OPENAI = '1'
uv run pytest tests/live/test_openai_live.py -m live -rs --junitxml=live-evidence.xml
Remove-Item Env:AGENTRIX_RUN_LIVE_OPENAI
```

The explicit `-m live` replaces the ordinary marker exclusion. Choose only this
test and avoid repeat/parallel test plugins: each independently launched test
process represents a separate authorized run and budget. No automatic scheduling
or recurring execution is configured.

The fixed prompt is `Reply with OK.`. The test requests at most 16 output tokens,
uses a 20-second request timeout, disables SDK and transport retries, and uses a
transport that rejects a second HTTP request. It targets the official OpenAI API
directly and ignores environment proxy/base URL overrides. It does not use
scenario content, retrieved documents or user data. A failed request is not retried
with a different model or mocked replacement. The call/output limits bound the
test, but do not represent a currency spending estimate; pricing and any billable
provider behavior are outside this harness.

With missing opt-in, credential, model, or optional dependencies, the selected
live test is **skipped with a `BLOCKED:` reason**, never passed. JUnit includes
the skip reason; guards also attach `evidence=BLOCKED` when prerequisites are
absent. Only a successful authenticated request and response validation produce
`evidence=live-success`. A provider error is a failed test. Ordinary-suite
deselection is not evidence of a blocked authenticated attempt or live success.

The harness does not print the key, prompt response, or raw exception payloads.
Avoid pytest `--showlocals`, verbose HTTP logging and third-party tracing plugins
when running with real credentials, since those can expose local variables or
HTTP headers outside Agentrix's control. The harness does not create a managed
recording and does not persist credentials or response text as evidence.

This implementation was verified with mocked providers and blocked guard runs.
An offline HTTPX2 mock transport also verifies construction and one mocked chat
request through the installed OpenAI SDK; that test is not live evidence.
**No authenticated OpenAI call was run, and live integration remains unverified.**
