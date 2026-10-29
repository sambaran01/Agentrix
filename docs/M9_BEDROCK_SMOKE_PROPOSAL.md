# M9 bounded Bedrock smoke proposal

**Operator decision (2026-10-28):** Keep AWS testing pending. The prepared bundle
has not been authorized or executed; mock/dry-run verification grants no AWS
permission. Embedding calls remain outside this proposal.

**Prepared:** 2026-10-28. **Status:** Proposal only. No AWS SDK or CLI request,
credential resolution, model invocation, or billable operation was performed for
this document. Each network request below requires explicit approval of its
exact operation and scope before it is run.

## Local evidence and target

- The repository `.env` has no `AWS_*` or `AGENTRIX_BEDROCK_*` settings. The
  current process has no corresponding Bedrock model, region, profile, or AWS
  credential environment variable. A shared credentials file has a default
  section with access-key and secret-key **field names**; a shared config file
  supplies default region `ap-south-2`. This is configuration presence, not
  proof that credentials work or have Bedrock permission. No credential value,
  account identifier, or profile identifier was emitted or persisted.
- No Bedrock model is configured. The prepared dry-run harness chooses the adapter-supported
  `amazon.nova-micro-v1:0` through the Bedrock Runtime `Converse` API, with an
  explicit `us-east-1` override. AWS's [Nova Micro model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-micro.html)
  lists in-region `us-east-1` and does not list `ap-south-2` for that model.
  The override is a proposed target, not an assertion about this account's
  regional entitlement or data-residency suitability.
- The Bedrock adapter defaults to `max_retries=0` and sets botocore
  `total_max_attempts=1`; it supports `Converse` for the Nova Micro family and
  lazily creates the SDK client. The existing mocked recording test proves a
  managed `generate` is captured once and `app.replay` does not invoke its fake
  client a second time. A standalone harness is now prepared but has not been
  used with AWS.
- The current Studio test endpoint makes one fixed `Reply with OK.` request
  with `max_tokens=1` and returns duration and usage. It does **not** return
  the model text or request ID, nor create an Agentrix managed recording by
  itself. The prepared trusted wrapper records and replays the one Studio test
  request. A separate SDK generation is outside this proposal.

## Proposed requests, each independently approved

The prepared harness accepts only the local static default shared-credentials
entry and rejects process, SSO, role, and instance-metadata credential sources;
this matches the locally observed configuration. It does not echo keys,
identity ARNs, account numbers, or profile names. Disable SDK retries (`max_retries=0`,
`total_max_attempts=1`) and use `us-east-1` explicitly for every Bedrock call.
No page load, import, or metadata rendering initiates a request. The calls are
ordered; failure or unavailable permission stops the sequence without probing
another model or region.

| Gate | Exact AWS operation and arguments | Scope and handling |
| --- | --- | --- |
| R1, identity | `sts:GetCallerIdentity {}` | One read-only call. Report only success/failure; suppress returned account, user ID, and ARN. This proves identity resolution, not Bedrock access. Separate approval. |
| R2, availability | `bedrock:GetFoundationModelAvailability {"modelId":"amazon.nova-micro-v1:0"}` in `us-east-1` | One control-plane call. Report only region/entitlement/authorization/agreement statuses. This operation cannot prove that generation will succeed. Separate approval. |
| R4, input-budget preflight | `bedrock-runtime:CountTokens {"modelId":"amazon.nova-micro-v1:0","input":{"converse":{"messages":[{"role":"user","content":[{"text":"Reply with OK."}]}]}}}` in `us-east-1` | One read-only AWS call that sends the exact prompt. Continue only if `inputTokens <= 128`; if the model/API rejects token counting or the count is missing, stop before generation. AWS says CountTokens is unbilled. Separate approval. |
| G1, generation | `bedrock-runtime:Converse {"modelId":"amazon.nova-micro-v1:0","messages":[{"role":"user","content":[{"text":"Reply with OK."}]}],"inferenceConfig":{"maxTokens":1}}` in `us-east-1` | **One** generation request maximum, no stream, tools, embeddings, fallback, or retry. Approval must explicitly include this billable request. Record the normalized response once through Agentrix's managed boundary; obtain usage, elapsed time, finish reason, and safe request metadata from this response. |

The approval bundle for the prepared harness is exactly **R1, R2, R4, G1**:
one STS identity lookup, one availability lookup, one token count, and one
generation. IAM policy inspection is **deferred and excluded** from this bundle
because the IAM principal ARN is not yet known. An eventual
`iam:SimulatePrincipalPolicy` call would need separate approval and an exact
policy source ARN; AWS cautions that its result can differ from live enforcement.
R1 and R2 do
not establish `bedrock:InvokeModel` permission. R4 is the explicit input-token
gate for G1; its AWS request also needs approval. The fixed one-token output limit matches the
current Studio test, but cannot guarantee nonempty text; an empty answer is a
failed smoke result and must not trigger another generation.
AWS documents [CountTokens and its no-charge status](https://docs.aws.amazon.com/bedrock/latest/userguide/count-tokens.html),
[GetFoundationModelAvailability response fields](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_GetFoundationModelAvailability.html),
and [Converse's `bedrock:InvokeModel` permission](https://docs.aws.amazon.com/bedrock/latest/userguide/conversation-inference.html).
See the [IAM simulator limitations](https://docs.aws.amazon.com/IAM/latest/APIReference/API_SimulatePrincipalPolicy.html)
for the deferred inspection.

## Generation budget and evidence

The input-token ceiling is **128**, enforced by successful R4 against the same
model and prompt. The output-token ceiling is **1**, enforced by `maxTokens`.
The interactive Amazon Nova table on the [AWS Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/),
checked 2026-10-28, lists `us-east-1` Standard Geo/in-region Nova Micro at
USD $0.035 per million input tokens and $0.14 per million output tokens. At
those rates,
the upper-bound token estimate is `(128 × 0.035 + 1 × 0.14) / 1,000,000 =
$0.00000462` for G1. Recheck the current **us-east-1 Standard on-demand**
rate before G1 and proceed only if the same token-cap calculation is below
**USD $0.001**. This is a preflight spend threshold, not an AWS-enforced dollar
limit or a final bill; taxes, pricing changes, or other account activity are
outside it. R1, R2, and R4 involve no model generation; this proposal does not assign
them an unverified dollar price, except AWS's explicit no-charge statement
for CountTokens.

For G1, use the prepared `scripts/run_m9_bedrock_smoke.py` harness, whose
default mode prints the plan without importing boto3 or contacting AWS. Its
`--execute` mode requires operator-supplied, freshly checked regional input
and output rates and then makes the four approved requests. It creates a new
evidence directory under `target/`, refuses to overwrite an existing path, and
writes a sanitized `summary.json` with model, region, call counts, usage,
finish reason, request-ID presence, cost estimate, and artifact paths. A new
path under `target/` can be selected with `--output-dir`. It binds one
trusted in-process Studio test provider to an Agentrix
`app.run(..., record=True)` path with a
Bedrock provider constructed for `us-east-1`, `max_retries=0`, and
`timeout_seconds=30`. The agent invokes one `context.models.generate` with the
fixed request above and returns the actual response text. Check the recording
contains exactly one `generate` interaction and a real returned response. Then
run strict `app.replay(recording_id)` offline with a one-generation client
guard and confirm it yields the recorded output with **zero additional AWS
requests**. Missing recording data must fail closed. The local recording
contains the fixed prompt and actual response; inspect it before sharing.
Never publish identity results or raw request IDs.

After explicit approval of R1, R2, R4, and G1, the reviewed invocation is:

```powershell
.\.venv\Scripts\python.exe scripts\run_m9_bedrock_smoke.py --execute --input-rate-usd-per-million 0.035 --output-rate-usd-per-million 0.14
```

Recheck those two rates against AWS immediately before execution. Without
`--execute`, the script prints the plan and makes no AWS request.

For a real browser check of the same successful Studio state, append
`--serve-evidence` to that approved invocation. After the four-call smoke
succeeds, the harness serves its **same in-memory Studio app** on
`127.0.0.1:8765`. Start the existing loopback Vite UI separately, open Models
& Providers, and read the Bedrock row's `last_success_at`; loading the row is
read-only. The wrapper rejects another Test connection POST before it can
reach AWS. Stop the evidence server with Ctrl+C after inspection. The CLI
flag is off by default, and a browser check remains pending until actually
observed; the offline ASGI tests alone do not satisfy that gate.

For dashboard evidence without a second generation, the harness's trusted
Studio binding delegates the fixed test request through that recording path
and returns the captured `ModelResponse`. The Studio API reports actual
duration/usage from the same response. A read-only Studio provider GET checks
that `last_success_at` changed without another model call. This in-process API test is not a
browser-rendering check; a browser claim still requires observing the real UI
against the result without posting another test request. The provider
metadata page can be read without an AWS call. No fake or cached result counts
as live dashboard success.

## Stop conditions and exclusions

- Stop on absent credentials, authorization/availability failure, unsupported
  CountTokens, input count over 128, price recheck above $0.001, timeout,
  throttling, malformed response, or recording failure. Do not retry or change
  region/model automatically. A client-side timeout does not prove that AWS
  did not process a request, so it must not trigger another generation.
- No `ConverseStream`, `InvokeModel`, embedding, RAG, model comparison, paid
  evaluation, resource provisioning, AWS policy change, or profile activation.
- Local configuration cannot establish IAM permissions, account entitlement,
  credential validity, or actual AWS billing. R1, R2, and a successful G1 would
  provide different levels of evidence, only after their exact calls are
  approved and executed.
