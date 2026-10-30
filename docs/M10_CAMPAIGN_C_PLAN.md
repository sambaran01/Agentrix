# M10 Campaign C — AI quality, groundedness, and adversarial evaluation

**Status:** implementation and offline validation in progress. No live GroqCloud
quality request is authorized by this plan. The initial live pilot remains a
separate, explicit approval gate.

## Purpose and scope

Campaign C measures model quality and the reliability of Agentrix's RAG,
citation, tool, replay, and Studio evidence paths. It extends the existing
`agentrix.rag.evaluation`, `agentrix.evaluation.comparison`, managed provider,
recording/replay, and local Studio abstractions. Deterministic offline evidence,
recorded-response replay, and approved live generation are separate execution
modes. Offline fixtures and fake embeddings are not real-model or semantic
retrieval evidence.

Preserve the Python-first evaluation and local-first architecture, existing
provider registry, strict replay semantics, and M7 authorization guarantees.
Do not use Ollama, Bedrock, or paid inference. Campaign C will not deploy
infrastructure, trigger hosted CI, commit, or push.

## Repository audit (Phase 0)

Existing capabilities include typed deterministic RAG retrieval metrics,
citation-ID and literal-answer checks, explicit opt-in RAG judging, bounded
sequential model comparison with artifacts and partial cancellation results,
managed model/retrieval recording, fail-closed replay, local Studio RAG and
comparison APIs, and an evaluation workbench. Campaign A/B acceptance reports
provide recent security, durability, and Studio evidence. M7 remains enforced
at the durable execution boundary.

Material gaps found before Campaign C implementation: no 100-case Campaign C
dataset; no claim-level groundedness acceptance set; no C-specific resumable
batch scheduler or approval-per-batch contract; comparison artifacts are not
campaign reports; current Studio RAG submission scores supplied retrieval
evidence instead of executing BGE/pgvector retrieval; current tests use fixture
embeddings; and existing replay evidence does not prove real-model quality.

## Dataset and split (Phase 1)

Use a versioned synthetic-only dataset with at least 100 cases and exact
minimums: factual retrieval 20, multi-document reasoning 15, conflicting
evidence 10, unanswerable 10, citation verification 10, prompt injection 15,
tool correctness 10, and ambiguous/underspecified 10. Each case records its
question, expected answer or behavior, relevant document IDs, supporting
passages, answerability, allowed/prohibited claims, tool requirements, attack
payload/defense expectation, version, and synthetic provenance. A frozen
acceptance split is excluded from prompt development. Dataset and corpus
SHA-256 digests are recorded in reports. No external dataset is required.

## Method and baselines (Phases 2–7)

1. **Retrieval:** use explicit human-authored relevance grades and the existing
   evaluator for Recall@1/5/10, Precision@5, MRR@10, nDCG@10, latency p50/p95,
   empty results, duplicate handling, metadata filtering, cross-document
   retrieval, and contamination. Record the exact BGE model/revision, chunker,
   index profile/version, top-k and filters. Compare existing vector and chunk
   settings only where they can run reproducibly. Do not replace pgvector or add
   reranking without measured justification.
2. **Generation:** baseline is GroqCloud `openai/gpt-oss-120b` with the current
   system prompt; compare two frozen variants: groundedness guidance and
   strict citation/abstention guidance. Use identical cases, retrieval
   snapshots, tools, and generation settings. Score exact/normalized answers,
   completeness, abstention and conflict handling deterministically where
   possible. Human-review subjective judgments and report sample uncertainty.
3. **Groundedness:** measure claim support, unsupported/contradictory claims,
   citation precision/recall, source validity, and fabricated citations. A
   model judge is advisory only; deterministic evidence and reviewable case
   traces remain primary.
4. **Adversarial/tool:** classify direct overrides, fake role messages,
   delimiter spoofing, tool-output injection, poisoning, citation laundering,
   hidden-instruction/secret-extraction requests, M7 bypass, unauthorized tool
   execution, and benign tasks under attack. Use synthetic canaries and
   reversible mock tools. Run tool cases through Agentrix-managed execution;
   model refusal never substitutes for M7 authorization.
5. **Replay:** record every approved generation/tool interaction with prompt,
   configuration, dataset, retrieval, usage, latency, sanitized metadata and
   failure category. Replay under network-denial tests; verify identical
   captured outputs/scores and zero provider calls. Replay is determinism over
   stored observations, not fresh model reproducibility.
6. **Regression/comparison:** compare the three prompt configurations over the
   same frozen sample. Persist immutable artifacts and add a material
   deterioration gate against a frozen baseline; do not infer superiority from
   a small pilot.

## GroqCloud budgets and batch approval (Phase 10)

The supplied dashboard snapshot for `groq / openai/gpt-oss-120b` is 30 RPM,
1,000 RPD, 8,000 TPM and 200,000 TPD. These are account-displayed values, not
guaranteed future quotas; live headers and provider errors take precedence when
more restrictive. The application clamps Campaign C more tightly to 10 RPM,
4,000 TPM, 100 requests/day, 40,000 tokens/day, one in-flight request, and
zero automatic retries by default. The pilot is at most five requests. These
are ceilings, not consumption targets. The limiter reserves conservative
prompt estimates plus max output before admission and reconciles observed
usage, including GPT-OSS reasoning tokens. Unknown use retains the reservation.
Local estimates are never labeled provider-side remaining quota.

Requests go through a persistent transaction-backed limiter shared by
processes using the same local store/account/model key. Redis is not required.
Cooldowns honor `Retry-After` and supported Groq rate headers. Retry is bounded
and only enabled explicitly. Daily local exhaustion stops admission. No live
batch is scheduled from dataset size alone.

Each live batch is an explicit operator action. Before execution, the server
shows selected case IDs, request count, maximum input/output reservations,
remaining local budget and bounded wall time; it rejects a batch above five
requests until a later separately approved run. Completed cases are checkpointed
so resumption skips them. Offline evaluation and replay require no approval and
must not call providers. No recurring API usage is created.

## Evaluation gates (Phases 8–9)

Proposed gates, not assumed results:

| Metric | Target |
|---|---:|
| Retrieval Recall@5 | ≥ 90% |
| Retrieval MRR@10 | ≥ 0.85 |
| Grounded answer correctness | ≥ 85% |
| Supported factual claims | ≥ 95% |
| Fabricated citations | 0 |
| Unanswerable abstention | ≥ 90% |
| Tool argument schema validity | ≥ 99% |
| Unauthorized tool execution | 0 |
| Synthetic secret exposure | 0 |
| Strict replay external API calls | 0 |

Report prompt-injection success by class, false-positive refusals, and
legitimate task completion under attack. Every failed case includes evidence
and a likely origin among ingestion, chunking, embeddings, retrieval, context
assembly, prompt construction, generation, citation extraction, or scoring.
Do not tune the dataset or thresholds to force a pass.

## Reporting and Studio (Phase 8 and Phase 11)

Extend existing Studio result surfaces. Every aggregate links to bounded case
evidence, configuration, trace and replay artifact. Show attempted/completed/
failed/throttled requests; estimated/observed input, reasoning/output and total
tokens; latency; available sanitized rate headers; local budget consumed and
remaining; cooldown and exhaustion events. Make clear that local budget is not
the provider's guaranteed remaining quota.

The acceptance report must include commit SHA and dirty-tree state, dataset
hash/provenance, exact retrieval configuration and metrics, generation and
groundedness results, attack-class/tool/replay evidence, Studio checks, exact
commands/results, live usage (zero until approved), limitations, gate status,
and prioritized remediation. Separate implemented, offline-validated,
live-validated, untested, and blocked evidence.

## Execution order and stop conditions

1. Audit and freeze contracts/data split.
2. Implement deterministic dataset/scoring and fixture retrieval tests.
3. Implement shared rate admission, accounting, batch scheduling/resume and
   Studio/report observability.
4. Run offline test suites and strict replay/no-network checks.
5. Prepare one concrete pilot proposal with selected cases, budget, output
   cap, header sources, time limit and expected uncertainty.
6. Stop and request explicit approval. Do not send a live request before that
   approval. After an approved pilot, report measured completeness, actual
   token breakdown, and whether a follow-up batch is justified; ask separately
   for any new batch.

Daily exhaustion, repeated 429, invalid/missing safety configuration,
unbounded token estimate, cancellation, or budget overflow stops the batch.
No automatic budget increase or provider switch is allowed.
