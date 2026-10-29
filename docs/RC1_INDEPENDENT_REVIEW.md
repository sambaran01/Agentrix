# RC1 independent acceptance review

Reviewed: 2026-10-28. Baseline HEAD:
`25d1b031e45238ebd5297d0273ac4ac907765809`, with the pre-existing dirty
worktree preserved. This review did not commit, publish, download a model,
invoke a generation service, mutate Cargo dependencies, or change application
code. Its only authored file is this report.

**Disposition:** no mandatory code findings remain in the reviewed groundedness
harness and acceptance-evidence scope after the corrections below. This is not
stable-v1 approval. Real generation acceptance, the unresolved Rust audit, and
owner licensing/security decisions remain open release gates.

## Scope and findings resolved

Parent post-review note: the cancellation fixture was subsequently corrected
from resolvable current-vs-archived text to two equally dated policy feeds with
no authority ranking. This is not represented as another independent review.
Its final dataset SHA-256 is
`38d206b0ee8dd2cf6b1a19713b5d2b05df25bd9062731a3538374583ddb7f1cd`.
The final 1,045-test integrated profile passed with that fixture and the real
PostgreSQL contract test enabled. Historical reviewed snapshots below remain
identified as snapshots; the final manifest records the complete current tree.

Read the RC1 task specification, release gates and relevant project/RAG
contracts; reviewed the versioned groundedness dataset, harness, tests,
groundedness acceptance, RSA disposition, and licensing/packaging report.
Inspected the raw retrieval-only, RSA audit/build-summary, partial-generation
contract-test, and Rust notice-bundle artifacts. The coordinator Host/Origin
implementation and full-stack regression belong to separate workstreams and
are not independently certified by this report.

| Finding | Correction reviewed | Evidence and boundary |
| --- | --- | --- |
| P1: schema/table/inserts were uncommitted when the independent retriever connection read them | Explicit setup `connection.commit()` before retrieval | Source reviewed; real-pgvector contract test now exercises separate connections and schema cleanup. Its embeddings and generator are deterministic fakes. |
| P2: malformed generation or timeout discarded completed observations and produced no measured-failure artifact | Query failures retain completed observations, safe query IDs, stage counts, and `PARTIAL`/`ERROR` status | Source and existing partial artifact reviewed: two completed queries, two generation failures, four requested queries, cleanup true, `CONTRACT_TEST_ONLY`. |
| P2: optional judge time contaminated retrieval-plus-generation latency | Generation completion is timed before judging; judge latency is separate | Source reviewed; focused unit test verifies distinct metric summaries. |
| P2: returned judge `ERROR` was silently omitted because the harness handled only raised exceptions | Non-available/missing-score results and exceptions now count as judge failures; score/error counts and `ERROR`/`PARTIAL` judge summaries are explicit | Source and new real-pgvector contract-test assertions reviewed. Four returned judge errors preserve four candidate observations, zero score observations, and a `PARTIAL` pipeline. |
| Citation support could be confused with valid formatting | Answerable support also checks labeled passages and literal required facts in cited evidence/answer; abstention support is unavailable | Source and negative unit cases reviewed. This remains a deterministic diagnostic, not semantic entailment proof. |
| Abstention tag could accompany a labeled fabricated answer | Labeled forbidden claims now invalidate abstention correctness | Source, dataset and focused unit case reviewed; arbitrary unlisted hallucinations remain outside this check. |
| Requested model aliases did not establish immutable provenance | Report records evaluator hash/version, generation parameters, available Ollama digest metadata and unique cached ONNX hash, with unavailable/unpinned statuses | Source and tag-parsing tests reviewed. Availability of metadata does not independently attest runtime behavior or weight identity throughout a run. |

## Independent verification

Executed from the repository root:

```powershell
.venv/Scripts/python.exe -m pytest tests/test_rc1_groundedness.py -q --basetemp=target/rc1-independent-review-final-tmp
```

Result: **14 passed, 1 skipped in 0.55 seconds**, exit 0. The skip explicitly
requires `AGENTRIX_RC1_PGVECTOR_DSN`; this reviewer did not supply it or rerun the
database-backed case. The coordinator separately reports that case passed
against the isolated real pgvector database. That reported run and its test
doubles establish backend contract behavior, not real model quality.

Additional independent artifact checks:

- The Rust candidate notice inventory contains 196 packages and 346 file
  entries; 346 text files exist and every entry's SHA-256 matches. This verifies
  bundle integrity, not license compatibility, legal authorization, or binary
  installation of notices.
- The raw Cargo audit contains exactly one vulnerability, `rsa 0.9.10` /
  `RUSTSEC-2023-0071`, with an empty patched-version list. The disposition
  accurately keeps the full audit red. The inspected release summary excludes
  RSA/MySQL from its compiler-artifact inventory; its binary hashes are explicitly
  a checkpoint before Host/Origin hardening and must not identify final RC1
  executables.
- The retrieval-only artifact's dataset SHA-256 matches the current semantic
  dataset. Reported group sizes and metrics match the raw summaries: 10 positive
  label observations for recall/nDCG, 12 for aggregate precision/MRR, and two
  unanswerable cases with recall/nDCG unavailable. Groundedness is explicitly
  `PENDING`; retrieval does not establish answer quality or abstention.

Reviewed harness SHA-256:
`72c9fd270a95ee4a5047541c3004efd922c570f76c5b9002fdd85faf89263e25`.
Reviewed test SHA-256:
`5ba77733dda0c8b4c7269141bf383f65faa497951bdbf6081110bee3adffbfd1`.
Reviewed groundedness dataset SHA-256:
`6429d7e8dcd4720700a95ca2b0602d5c0e07ab060e7c3b96c86213fa4714e99b`.

## Remaining limits and release determination

No approved local generation runtime/model is available. No real generated
answer, repeated generation trial, generation variance, live citation support,
or live abstention result is established. Mock/contract scores must never be
presented as generation-groundedness acceptance. Installing a runtime or
downloading weights requires the owner's explicit authorization and a fresh
memory-capacity check.

Four hand-authored queries cannot establish general RAG reliability. Literal
facts, forbidden phrases and lexical overlap miss paraphrases and semantic
contradictions; citation validity does not prove support. Same-model judging is
not independent ground truth. Missing immutable model metadata remains visible
as an evidence limitation.

Infrastructure/setup failures before query execution and database cleanup
exceptions still propagate to the CLI's safe `BLOCKED` response; they do not
produce a completed measurement artifact. Query failures are retained, and a
cleanup failure cannot produce a success result. This is a stated diagnostic
boundary, not evidence that infrastructure failure recovery was accepted.

The inactive RSA finding, rights-holder/dataset/model redistribution decisions,
security reporting/retention decisions, post-hardening release binary identities,
and consolidated current regression/installation/browser results must receive
their own final dispositions. The defensible recommendation remains a local RC1
baseline with explicit open gates; stable-v1 readiness is not granted.
