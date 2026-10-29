# AWS Bedrock configuration

Bedrock support is optional. Install it from an Agentrix checkout with:

```powershell
uv sync --locked --all-packages --extra bedrock
```

The adapter uses the official boto3 SDK and selectable authentication. Configure access with
AWS CLI profiles, IAM Identity Center, environment credentials, web identity,
or the runtime's IAM role. Never paste AWS credentials into scenario YAML,
Studio JSON, source code, logs, or recordings.

## Configure a model

### Local `.env` (explicit, local process only)

The repository-root `.env` is ignored by Git. `.env.example` contains names
and placeholders only. Keep existing credentials in `.env`; do not paste them
into chat, scenario files or model configuration JSON. For IAM environment
authentication fill `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`;
`AWS_SESSION_TOKEN` is required for temporary credentials and otherwise empty.
Set `AWS_DEFAULT_REGION` and **`AGENTRIX_BEDROCK_MODEL`**. There is no
`AGENTRIX_BEDROCK_MODEL_ID` contract.

The SDK does not automatically read files or search parent directories for
credentials. Use uv's existing opt-in environment-file loader when launching
the local Python runtime from the repository root:

```powershell
uv run --env-file .env agentrix studio serve
```

This passes file variables only to that local command and its descendants;
existing process environment wins over file entries. Plain SDK imports,
Rust services and Vite do not start loading `.env` because of this setup.
Never prefix these credentials with `VITE_` or copy the file into `web/`.
Studio defaults to loopback and live provider calls disabled. Do not add
`--allow-live-provider-calls` or invoke Test Connection until separately
authorized. Configuration presence is not connectivity/IAM/model acceptance.

Choose a region in which the selected model or inference profile is available
to your account. Copy the precise supported model ID or inference-profile
identifier from that region's Bedrock configuration. This setup does not
discover availability, select a model, check permissions, or call AWS.
`AGENTRIX_BEDROCK_REGION` overrides `AWS_REGION`, which overrides
`AWS_DEFAULT_REGION`; clear unused overrides if selecting via the default.
An existing AWS profile/SSO/role remains an alternative to pasted IAM keys.
Do not add literal template placeholder values to your real credential chain.

### Separate Bedrock API-key authentication

AWS also documents a bearer-token path using `AWS_BEARER_TOKEN_BEDROCK`:
[Bedrock API keys](https://docs.aws.amazon.com/bedrock/latest/userguide/api-keys.html).
It is distinct from an IAM access-key ID/secret/session-token tuple. Do not
paste a Bedrock API key into either IAM credential field or assume it can
authenticate STS or other AWS services. Use the applicable region for the key.

The installed boto3/botocore 1.43.119 supports that SDK environment-token
mechanism; Agentrix's optional dependency requires boto3 >=1.40. Select
`AGENTRIX_BEDROCK_AUTH_MODE=api_key`. Studio then reports token presence only,
never token contents, expiry, AWS validity, or short/long subtype. Short-term
keys expire automatically; long-term keys need careful storage, rotation and
revocation and may also have an AWS-configured expiration date. Agentrix
neither infers lifetime from format nor refreshes keys itself. Replace an
expired key locally and restart the runtime. No live authentication is verified
by this configuration or the mocked acceptance tests.

### Deterministic authentication modes

Both `BedrockProvider(auth_mode=...)` and `BedrockEmbeddings(auth_mode=...)`
accept the same optional mode. A constructor choice overrides the environment;
otherwise `AGENTRIX_BEDROCK_AUTH_MODE` selects it. The mode is fixed per adapter
instance; restart after changing it. Secrets resolve only when an SDK client
is needed. Injected clients remain caller-owned, including their authentication.

| Mode | Configuration | Selection and limits |
|---|---|---|
| `api_key` | `AWS_BEARER_TOKEN_BEDROCK` | Same SDK bearer signer for either key lifetime. Unrelated IAM keys/profiles/roles are not resolved for this adapter session. Runtime and supported availability operations use bearer auth; no IAM fallback. |
| `iam` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional `AWS_SESSION_TOKEN` | Explicit SDK IAM credentials and SigV4. Include the session token for temporary credentials. Does not use a bearer token or profile in place of missing IAM keys. |
| `aws_profile` | Optional `AWS_PROFILE`/`AGENTRIX_BEDROCK_PROFILE` | Standard AWS chain with SigV4: profiles, SSO, roles and other compatible sources. No profile is required for an attached role. SDK precedence within this chain remains unchanged. |
| omitted/empty (`legacy`) | Existing AWS configuration | Backward-compatible unmodified SDK authentication selection. New setups should explicitly choose one of the three modes. |

All modes still require an appropriate region and model/inference profile.
Select one of these blocks in the ignored repository `.env` (placeholders
must be replaced, and unused alternative lines should be commented):

```dotenv
# API key: either short-term OR long-term, using the same mode.
AGENTRIX_BEDROCK_AUTH_MODE=api_key
AWS_BEARER_TOKEN_BEDROCK=YOUR_BEDROCK_API_KEY
AWS_DEFAULT_REGION=YOUR_REGION
AGENTRIX_BEDROCK_MODEL=YOUR_MODEL_OR_INFERENCE_PROFILE
```

```dotenv
# Explicit IAM credentials.
AGENTRIX_BEDROCK_AUTH_MODE=iam
AWS_ACCESS_KEY_ID=YOUR_ACCESS_KEY_ID
AWS_SECRET_ACCESS_KEY=YOUR_SECRET_ACCESS_KEY
AWS_SESSION_TOKEN=
AWS_DEFAULT_REGION=YOUR_REGION
AGENTRIX_BEDROCK_MODEL=YOUR_MODEL_OR_INFERENCE_PROFILE
```

```dotenv
# Standard chain; uncomment AWS_PROFILE only when selecting an existing profile.
AGENTRIX_BEDROCK_AUTH_MODE=aws_profile
# AWS_PROFILE=YOUR_EXISTING_PROFILE
AWS_DEFAULT_REGION=YOUR_REGION
AGENTRIX_BEDROCK_MODEL=YOUR_MODEL_OR_INFERENCE_PROFILE
```

Conflicting credential *sources* do not silently change the selected signer:
bearer mode uses only bearer authentication, IAM mode uses the explicit IAM
pair, and profile/role mode follows standard chain precedence with SigV4.
Unused environment values are not erased or mutated. Unknown modes fail with
a sanitized configuration error. Missing IAM/API-key fields fail before SDK
credential lookup; chain mode defers dynamic availability to AWS. Invalid or
expired credentials fail as authentication errors without auth-method fallback
or authentication retry. No mode implements custom signing or HTTP headers.

Studio's authentication configuration is read-only. Choose through `.env` and
restart the backend/worker that invokes Bedrock; no browser credential form,
localStorage secret or Vite credential variable is introduced. Start each
Python worker separately with the same explicit `uv run --env-file .env`
prefix only when it needs these credentials. Do not forward them to the Rust
coordinator or Vite. Test Connection uses the selected mode for availability
metadata only and still requires the server's existing explicit live opt-in.
Runtime invocation stays unverified until a separately authorized test.
The existing per-invocation opt-in remains enforced for every mode.

SDK-advertised bearer support is checked at the service and operation boundary.
The tested SDK advertises it for Bedrock Runtime and Bedrock availability APIs;
this does not establish your key's IAM permissions, region/account access or
operation entitlement. An SDK/operation without bearer support fails explicitly
before sending a request, rather than selecting IAM automatically. A 401/403 or
expired key likewise never triggers an authentication-mode switch.

PowerShell example using a named profile:

```powershell
$env:AWS_PROFILE = "agentrix-dev"
$env:AGENTRIX_BEDROCK_REGION = "us-east-1"
$env:AGENTRIX_BEDROCK_MODEL = "amazon.nova-micro-v1:0"
```

`AWS_PROFILE` and `AGENTRIX_BEDROCK_PROFILE` can select a profile;
`AGENTRIX_BEDROCK_REGION`, `AWS_REGION`, `AWS_DEFAULT_REGION`, or the selected
profile can supply the region. Agentrix does not assume a model ID or account
access. The example is a configuration shape only; verify current API support,
region availability, inference-profile requirements, account entitlements,
permissions, and pricing in AWS before use.

Agentrix ignores custom AWS endpoint URLs supplied through environment or AWS
profile configuration for its SDK-created Bedrock clients. There is no remote
endpoint override setting. Tests and local protocol simulations should inject a
fake boto3-compatible client rather than redirecting production credentials.

The built-in capability registry resolves only model-family/API combinations
it knows. For other model IDs, provide an explicit
`BedrockModelCapabilities` entry to `BedrockProvider(model_capabilities=...)`
or choose a tested InvokeModel family. The adapter rejects unknown model IDs
and unsupported features; it does not attempt one API and silently fall back
to another.

An inference-profile ID or ARN can be configured in
`AGENTRIX_BEDROCK_MODEL` when the selected model/API accepts it. Keep profile
identifiers server-side. Studio returns only a boolean indicating whether the
configured target appears to be an inference profile; it does not expose an
ARN, account ID, or profile name.

## Start the local acceptance stack

The existing M8 runner owns disposable PostgreSQL/pgvector and optional Redis
containers. It verifies that the selected Docker context is local, binds
published ports to loopback, uses unique task-owned container names, and cleans
up containers it starts. Ports are allocated dynamically and printed by the
runner. Docker Engine must be available before running it.

Run the coordinator and PostgreSQL execution integration profile:

```powershell
.\scripts\run_m8_local_acceptance.ps1 -OnlyExecutionIntegration
```

To hold the task-owned database and coordinator for a browser session, first
build the coordinator, then start the runner. If the Rust worker should also be
launched by that runner, build it before adding `-WithRustWorker`:

```powershell
cargo build --locked -p agentrix-coordinator
.\scripts\run_m8_local_acceptance.ps1 -KeepServicesForBrowser
# Optional authenticated Rust worker:
cargo build --locked -p agentrix-worker
.\scripts\run_m8_local_acceptance.ps1 -KeepServicesForBrowser -WithRustWorker
```

The runner prints its dynamic coordinator URL. In a separate PowerShell window,
use that URL while starting the loopback frontend. Vite uses port 5173 in the
repository's browser workflow. The optional Python Studio API uses port 8765 and
is separate from the Rust coordinator:

```powershell
$env:AGENTRIX_CONSOLE_COORDINATOR_URL = "<coordinator URL printed by the runner>"
Set-Location web
npm run dev -- --host 127.0.0.1 --port 5173
```

In another shell, start Studio without enabling live model calls:

```powershell
uv run agentrix studio serve
```

The runner does not install Python optional dependencies or expose services on
non-loopback interfaces. To exercise optional local Redis, use
`scripts/run_m8_local_acceptance.ps1 -WithRedis`; its execution-only profile
cannot be combined with `-WithRedis`. No command above starts AWS resources or
invokes a model. See [the M8 local runner](../scripts/run_m8_local_acceptance.ps1)
for its cleanup and readiness checks.

## Configure Bedrock embeddings

Select the provider explicitly and pin its model and vector dimension:

```powershell
$env:AGENTRIX_EMBEDDING_PROVIDER = "bedrock"
$env:AGENTRIX_EMBEDDING_MODEL = "amazon.titan-embed-text-v2:0"
$env:AGENTRIX_EMBEDDING_DIMENSION = "1024"
```

Titan Text Embeddings V2 supports 256, 512, and 1,024 dimensions. Use the same
provider/model/dimension profile for indexing and query embeddings. Create a
separate vector collection/table when changing the model or dimension.

## Studio

Configure `AGENTRIX_BEDROCK_MODEL` and the AWS region/profile in the local
Studio server process. The Models & Providers page reports safe metadata and
does not call AWS automatically. An explicit connection check queries model
availability metadata. A separate one-token **Test connection** invocation
requires the server's `--allow-live-provider-calls` opt-in and the operator's
explicit confirmation in the browser. It can incur AWS charges.

Start Studio locally:

```powershell
uv run agentrix studio serve --allow-live-provider-calls
```

Only use this flag when an operator intends to permit explicit live provider
operations. Leaving it unset keeps live tests disabled.

## Check and limit calls

All routine Bedrock tests use injected fake clients. No model downloads are
needed. To inspect AWS CLI profile configuration yourself, run `aws configure
list --profile agentrix-dev`; that command displays credential source names
and may mask key values, but do not copy its output into issues or artifacts.
An AWS identity check and model-availability query contact AWS and require
explicit operator authorization. A model invocation can be billable; obtain
approval for its request count, model, token cap, region, and expected charges
before running it.
