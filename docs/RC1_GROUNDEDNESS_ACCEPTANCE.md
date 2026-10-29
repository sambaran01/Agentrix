# RC1 generation-groundedness acceptance

Date: 2026-10-28  
Status: harness and deterministic unit checks implemented; real generation is
blocked because no local generation model or runtime is installed. One real
BGE/pgvector retrieval-only acceptance run and a separate real-pgvector backend
contract test completed after coordinator authorization. The contract test used
deterministic fake embedding/generation components and is not quality evidence.
No model was downloaded and no cloud call was made.

## Scope and current evidence

The versioned dataset is
[`groundedness-rc1-v1.json`](../scenarios/rag/groundedness-rc1-v1.json). It has
six source documents and four questions: two answerable, one unanswerable and one
with conflicting equally dated policy evidence. It labels relevant passages,
distractors, reference answers, required facts, forbidden claims, expected source
citations and abstention.

The cancellation conflict uses two equally dated policy feeds, without an
explicit authority ranking. An earlier draft paired a current policy with an
archived FAQ; that could be resolved by authority/date and was corrected before
the final contract run. The separate archived refund policy remains a distractor.

The documents and questions were authored synthetically for this RC1 acceptance
task as fictional customer-support policies; they were not copied from or derived
from an external corpus. This records dataset-content provenance only and does
not establish a legal grant for any third-party runtime or model.

[`evaluate_rc1_groundedness.py`](../scripts/evaluate_rc1_groundedness.py) reuses
the existing semantic acceptance embedding adapter, `build_corpus`,
`PgVectorRetriever`, `OllamaProvider`, `evaluate_answer`, `evaluate_retrieval` and
optional `evaluate_with_judge`. It requires an explicitly selected model already
installed in a loopback Ollama instance. There is no download, remote endpoint,
provider fallback or cloud inference path. It builds an isolated temporary
pgvector schema and drops/verifies that schema after the run.

The safe report stores dataset identity/hash, requested model IDs, local Ollama
tag metadata when available, embedding weight hash when a unique cached ONNX file
is found, evaluator hash/version, fixed generation parameters, metric summaries,
query IDs, timings and check names. Model aliases without a verified Ollama
digest and embeddings without a unique artifact hash are marked unpinned. It does
not store questions, generated answers, retrieved evidence, raw generation
output, exception messages or raw judge output. Query-level retrieval/generation
failures preserve completed measurements and produce a `PARTIAL` artifact (or
`ERROR` when every query fails) with safe query IDs and counts by stage. Repeated trials report sample standard
deviation across per-trial metric means. Retrieval coverage includes Recall@k,
Precision@k, MRR and nDCG@k; answer metrics include citation validity/support,
unsupported-claim diagnostic, reference-fact correctness, abstention accuracy,
retrieval-plus-generation latency, and separate judge latency. Judge latency is
not included in retrieval-plus-generation timing. Metrics unavailable for
all-negative relevance sets remain unavailable. Both raised judge exceptions and
returned judge results with status `ERROR` are counted as safe judge-stage
failures; generated-answer observations remain in the report. Judge summaries
distinguish `AVAILABLE`, `PARTIAL`, `ERROR`, `UNAVAILABLE` and `NOT_REQUESTED`,
so failed judge observations cannot silently inflate the available-score mean.

## Real retrieval-only run

The existing semantic harness ran once using the preinstalled 67.4 MB BGE ONNX
model in `target/release-semantic-venv` against the coordinator's isolated
pgvector database. It indexed 11 documents into 12 chunks and retrieved for 12
queries at k=3. The dataset/model hashes, timings, source-version evidence and
schema cleanup result are preserved in
[`target/rc1-semantic-retrieval-only.json`](../target/rc1-semantic-retrieval-only.json).

| Cohort | Queries | Recall@3 | Precision@3 | MRR | nDCG@3 | Hit rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| All, metrics with positive labels | 10 | 1.000 | — | — | 1.000 | — |
| Answerable | 9 | 1.000 | 0.333 | 1.000 | 1.000 | 1.000 |
| Ambiguous | 1 | 1.000 | 0.667 | 1.000 | 1.000 | 1.000 |
| Unanswerable | 2 | unavailable | 0.000 | 0.000 | unavailable | 0.000 |
| All, all 12 queries | 12 | — | 0.306 | 0.833 | — | 0.833 |

Mean retrieval latency was 120.5 ms; query embedding averaged 26.3 ms, document
batch embedding took 3,940 ms, and insertion took 36.7 ms. Retrieved source
version/corpus provenance was valid, embedding-dimension and index-profile
mismatches were rejected, and the temporary schema was dropped and verified.
These are single-run results on a small hand-authored corpus. No repeatability
variance or general performance claim is established. Retrieval returned
documents for both unanswerable questions; this measures ranking only and does
not show generation or abstention behavior.

The earlier non-elevated database attempt was denied loopback access by the
sandbox before a query reached PostgreSQL. A first invocation also used the
workspace venv, which lacks FastEmbed. The successful run used the existing
isolated semantic venv and coordinator-authorized local database access; no
database objects were left behind.

Unit tests validate labels and passages, reject unknown/mislabeled evidence,
exercise invalid citations and wrong answers, score abstention separately
(including explicitly labeled fabricated claims), check repeated-trial variance
and separate judge timing, and ensure safe report output excludes raw
question/answer/evidence. An isolated real-pgvector integration contract test
exercises the harness with deterministic fake embeddings and a deterministic fake
generator. It verifies fixture rows are committed before `PgVectorRetriever`
opens its separate read connection, verifies temporary schema cleanup, and
checks that generation errors preserve safe partial results. That test proves
database/harness plumbing only, not retrieval or generation quality.

## Limits

Citation validity means the source identifier appeared in retrieved evidence.
For answerable cases, deterministic citation support also requires the labeled
reference passages and required reference facts to appear literally in cited
retrieved text and the answer. Abstention cases have no citation-support score.
These checks do not prove that the cited text semantically entails every answer
claim. Answer correctness is a deterministic literal check of configured
reference facts and forbidden phrases, so paraphrases and nuanced contradictions
can be missed. Abstention correctness requires the expected abstention decision
and rejects only explicitly labeled forbidden claims; it is not a general
hallucination detector. The unsupported-claim rate is explicitly a
sentence/token-overlap heuristic, not a semantic classifier. An optional model judge uses Agentrix rubric
`agentrix-groundedness` version `1` and prompt `agentrix-rag-judge-v1`; it is
fallible, and using the same model as generator is not independent evidence.
Results over four hand-authored questions cannot generalize to arbitrary RAG
workloads.

## Local model inventory

Inspection was limited to filenames and model metadata in the repository's
semantic model cache and common Hugging Face, FastEmbed, Ollama and LM Studio
cache locations; no secret files or environment values were read. The only
weight file found was the already-approved 67.4 MB BGE small ONNX embedding
model. No generation weights/cache or `ollama`, `llama-cli`, `llama-server`,
`lmstudio`, `vllm` or `llamafile` executable was found in the checked locations
or PATH. Agentrix's `OllamaProvider` is an adapter library; it is not the Ollama
runtime executable.

At inspection, system RAM was 8,301,043,712 bytes total (about 7.73 GiB) and
989,585,408 bytes available (about 0.92 GiB); the workspace drive had
8,650,067,968 bytes free. Available RAM is a point-in-time reading and is low for
adding inference while the existing services are running.

The dataset text is authored for this repository and contains no external
dataset dependency. No generation runtime or weights were installed or tested.

## Reproduction after a local model is available

Use an isolated pgvector database and set its DSN only in the process
environment. Use the existing isolated semantic environment (FastEmbed/ONNX,
HTTPX and pgvector), not the main workspace environment which lacks FastEmbed.
For a fresh machine, first follow the separately approved setup in
[semantic retrieval acceptance](RELEASE_SEMANTIC_RAG.md). After an owner-selected
local runtime and model are installed, expose the runtime only on loopback,
then run from the repository root:

```powershell
$env:AGENTRIX_RC1_PGVECTOR_DSN = '<isolated-local-test-database-dsn>'
target/release-semantic-venv/Scripts/python.exe scripts/evaluate_rc1_groundedness.py --model '<installed-model-id>' --trials 3
```

An independent local judge can be selected only if one is also already
installed:

```powershell
target/release-semantic-venv/Scripts/python.exe scripts/evaluate_rc1_groundedness.py --model '<installed-generator-id>' --judge-model '<installed-judge-id>' --trials 3
```

The script writes its safe artifact under
`.agentrix/rc1-groundedness/acceptance.json`. Successful generation acceptance
requires `acceptance_status: MEASURED`, `pipeline_status: PASSED`, verified
schema cleanup, zero failed queries, pinned model provenance where available,
and a separate review of measured metrics and model limitations.
`CONTRACT_TEST_ONLY` results use test doubles and are not model-quality evidence.
No live generation result is recorded in this report.

## Owner installation decisions

The local runtime is missing. The Ollama adapter does not include its executable.
After the harness workstream, the parent audit fetched only official public
release metadata: Ollama **v0.40.12**, `ollama-windows-amd64.zip`,
**1,601,458,136 bytes**, SHA-256
`21814944f3e50d3f07b6bb3af75baddb96f59e91353c332ac9c5063b3bfd1041`.
The alternative Windows installer is 1,675,264,152 bytes. No executable was
downloaded. Extracted disk footprint was not verified. llama.cpp would require
another compatible adapter/transport path; no new provider or endpoint override
was added merely to run this acceptance.

An informational model candidate, conditional on choosing a compatible local
runtime, is Hugging Face **SmolLM2-360M-Instruct**. The official Ollama library
tag `smollm2:360m-instruct-q4_K_M` reports a 271 MB artifact, 8K context,
Apache-2.0 license and manifest ID `4ca41655e80e`. Public manifest metadata
identifies model layer SHA-256
`9ab1ce2cb2faca2f83ec775648ae5bb5493184469d1efd3efdd8191ff78b4d8e`,
270,590,592 bytes; all listed layers total 270,602,751 bytes. The exact manifest
response SHA-256 computed locally is
`4ca41655e80ee494d564982eb1480e01af4ca817575c149b54f4c2aa0d225cc8`.
Only metadata, not model weights, was fetched. This is only a model artifact
candidate; it requires an Ollama runtime that is not currently installed. A 360M
model may be weak at structured instruction following and evidence synthesis.
The upstream card also lists Apache-2.0. At inventory time only about 0.92 GiB
RAM was free; the 271 MB file size does not establish loaded-model, runtime or
context memory requirements, so safe inference headroom cannot be claimed.

Owner decisions required before generation acceptance: authorize the optional
Ollama archive plus pinned model (about **1.88 GB** compressed/downloaded total,
before extraction), or supply an already installed compatible local runtime/model.
Recheck extraction disk headroom and available RAM first. A later bounded trial
can use three repetitions of four queries, at most twelve local generation
requests with 256 output tokens each, serial execution and no separate judge.
The small model's actual quality/JSON compliance remains unknown; failures must
be measured rather than interpreted as a successful quality gate. No download
or generation call occurred. Metadata evidence is retained in
`target/rc1-local-generation-download-proposal.json`.
Sources: [official runtime release metadata](https://api.github.com/repos/ollama/ollama/releases/latest),
[pinned Ollama runtime release](https://github.com/ollama/ollama/releases/tag/v0.40.12),
[Ollama tag details](https://ollama.com/library/smollm2:360m-instruct-q4_K_M),
[Hugging Face model card and license](https://huggingface.co/HuggingFaceTB/SmolLM2-360M-Instruct),
[official llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases).
