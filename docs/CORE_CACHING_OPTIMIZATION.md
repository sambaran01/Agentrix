# Core caching optimization — 2026-10-28

Implemented with three GPT-6 Luna subagents, preserving the existing dirty
Bedrock worktree. No live provider calls were made.

## Boundaries

- Bedrock family capability lookup uses a 256-entry LRU of immutable descriptors.
  Model IDs are validated before admission. Exact instance overrides take priority.
- Deterministic fake embeddings use an instance-local, locked LRU of immutable
  vectors keyed by SHA-256 input digests. Capacity derives from a 256 KiB estimated
  vector-storage budget; dictionary/key overhead is additional. Oversized vectors
  bypass caching. Real embedding adapters retain their existing request behavior.
- Model comparisons prepare expected JSON and tool-call evidence once per sample
  per invocation. Observed responses are independently checked each time. A later
  comparison rebuilds expectations, including changes to mutable input dictionaries.

Credentials, authorization, authoritative workflow state, live model responses,
recording payloads, and strict replay are not added to these caches.

## Measurements

Agent microbenchmarks measured repeated work, excluding network and report costs:

| Operation | Before | After | Workload |
|---|---:|---:|---|
| Bedrock capability lookup | 40.3 ms | 14.4 ms | 10,000 same-process lookups |
| Deterministic embedding | 160.27 us/call | 1.53 us/call | repeated text, dimension 256; median of 7 x 5,000 calls |
| Expected-evidence canonicalization | 368.6 ms | 18.4 ms | 50 samples, 1,000 responses, approximately 3.2 KiB output expectations |

These measurements do not establish end-to-end application speedups. Unique-input
workloads have less reuse and still pay cache lookup/hash overhead. No persistent
cache or cross-process cache was introduced.

## Reproduction checks

Integrated verification: 844 Python tests passed, 56 skipped for unavailable
optional dependencies/services, and 9 live tests deselected by repository defaults
(22.75 seconds). The full suite ran outside the restricted Windows sandbox because
its loopback restriction blocks asyncio socketpair initialization. Ruff check,
format check (287 files), targeted mypy (3 modules), and git diff validation passed.

```powershell
.\.venv\Scripts\pytest.exe -q tests/test_bedrock_provider.py tests/test_embedding_cache_optimization.py tests/test_model_comparison.py tests/test_comparison_cache_optimization.py
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe packages/python-sdk/src/agentrix/managed/bedrock.py packages/python-sdk/src/agentrix/rag/embeddings.py packages/python-sdk/src/agentrix/evaluation/comparison.py
```

Recording parse reuse remains deferred. Validation/redaction and freshness
guarantees must be retained before optimizing that path. Startup catalog sorting
was subsequently measured and optimized; see [full-system acceptance](FULL_SYSTEM_ACCEPTANCE.md).
