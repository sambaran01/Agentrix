# Local model comparison

`agentrix.evaluation.comparison.compare_models(...)` runs one bounded dataset
against explicitly named models registered in a local
`ModelProviderRegistry`. Each trial uses the same messages, tools, generation
settings, and per-case seed across targets that declare seed support. Calls are
sequential, have a finite timeout, and are never retried by the comparison
engine.

```python
from agentrix.evaluation.comparison import (
    ComparisonConfig,
    ComparisonTarget,
    compare_models,
)
from agentrix.evaluation.datasets import ComparisonSample, ModelComparisonDataset
from agentrix.managed.models import ModelMessage, ModelResponse
from agentrix.managed.providers import DeterministicFakeProvider, ModelProviderRegistry

providers = ModelProviderRegistry()
providers.register(
    "offline",
    DeterministicFakeProvider(
        {
            "fixture-v1": ModelResponse(content='{"decision":"approve"}'),
            "fixture-v2": ModelResponse(content='{"decision":"review"}'),
        }
    ),
)
dataset = ModelComparisonDataset(
    dataset_id="refund-decisions",
    dataset_version="v1",
    samples=(
        ComparisonSample(
            sample_id="case-1",
            messages=(
                ModelMessage(role="user", content="Return the decision as JSON."),
            ),
            expect_json=True,
            expected_output={"decision": "approve"},
        ),
    ),
)
result = await compare_models(
    dataset=dataset,
    targets=(
        ComparisonTarget(provider_id="offline", model_id="fixture-v1"),
        ComparisonTarget(provider_id="offline", model_id="fixture-v2"),
    ),
    providers=providers,
    config=ComparisonConfig(trials=3, base_seed=17),
)
```

The dataset is limited to 50 cases, the comparison to eight targets and ten
trials, and the whole run to 1,000 provider calls. The default output limit is
256 tokens; comparisons require an explicit `max_tokens` value no greater than
8,192. Request timeouts are bounded to 0.1–120 seconds. Provider IDs must
already be registered; the engine does not discover credentials, install
providers, download models, or make a provider call during validation.

Each per-case result records only a SHA-256 sample ID, trial/seed, outcome,
latency, optional returned token usage/model label, output fingerprint, and
assertion summaries. Prompt text, expected outputs, tool arguments, generated
content, and provider exception text are omitted. Optional RAG evidence is
evaluated through the deterministic `agentrix.rag.evaluation` APIs; retrieval
metrics and citation/literal checks remain distinct from semantic groundedness.
The result records the comparison evaluator version and each RAG cutoff `k` so
the metrics' algorithms and retrieval horizon remain identifiable. The safe
configuration summary includes numeric generation controls and only whether
stop sequences were configured; it omits their values, and the configuration
fingerprint intentionally excludes them to prevent guessing sensitive text.
Keep any exact stop configuration in its protected source of record. No model
judge is invoked by this runner.

Task and structured-output rates use only explicitly configured output
expectations. Tool-call correctness is reported only when expected tool calls
are provided. Missing or failed observations remain unavailable in aggregate
counts. Latency percentiles are type-7 interpolation over measured calls.
Observed token usage is summed only when returned by the provider.

Cost is unavailable unless the caller supplies a versioned
`VersionedPricingTable` with explicit per-million input/output rates. Cost
estimates use provider-returned token counts and are labeled partial if some
calls have no usable usage. No model-name price inference or currency lookup is
performed.

Seeds are derived from `base_seed`, sample ID, and trial number. Targets marked
`supports_seed=True` receive the same seed for the same case/trial; this is a
caller assertion about provider support, not a guarantee that a model runtime
uses the seed deterministically. Results label one observation and small
samples explicitly. A bounded comparison is descriptive evidence, not proof of
model superiority.

Cancellation propagates as `ComparisonCancelledError`, a cancellation signal
that also carries a typed `partial_result`; completed cases and the in-flight
cancelled case remain inspectable. Provider failures are recorded with
sanitized categories and the remaining planned calls continue.

## Local artifact

`write_model_comparison_artifact(...)` writes a canonical version-1 JSON
artifact under a UUID-named directory using an atomic replacement. It includes
dataset/config fingerprints and a SHA-256 digest of the typed result. The
bounded reader verifies canonical form, schema, IDs, and the result digest
without executing or importing artifact content. The checksum detects edits;
it is not a signature and does not authenticate who created the file.

```python
from agentrix.evaluation.comparison_artifacts import (
    read_model_comparison_artifact,
    write_model_comparison_artifact,
)

artifact_path = write_model_comparison_artifact(result)
artifact = read_model_comparison_artifact(artifact_path)
```

## Provider boundary

The sample tests use deterministic fake providers only. To compare real
providers, the caller must explicitly register them and invoke the async
comparison API; that sends each case's prompt/tools to the selected provider
and may incur cost. Use non-sensitive evaluation inputs, a small call budget,
and an explicit output-token cap. No live OpenAI or Ollama call is made by the
default test suite or the checked-in example.
