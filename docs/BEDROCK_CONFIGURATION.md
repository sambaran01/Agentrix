# AWS Bedrock configuration

Bedrock support is optional. Install it from an Agentrix checkout with:

```powershell
uv sync --locked --all-packages --extra bedrock
```

The adapter uses boto3's normal AWS credential chain. Configure access with
AWS CLI profiles, IAM Identity Center, environment credentials, web identity,
or the runtime's IAM role. Never paste AWS credentials into scenario YAML,
Studio JSON, source code, logs, or recordings.

## Configure a model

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
