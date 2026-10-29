# M10B deterministic workload catalog

`benchmarks.performance.workloads` exposes the fixed `WORKLOADS` tuple and
`make_steps(name, sample_index)` / `make_workflow(name, sample_index)` fixture
builders. They reuse the distributed benchmark's registered handler IDs and the
durable API's existing step and approval-policy contracts. Inputs are seeded by
`SEED + sample_index`; repeated inputs for one index are identical.

| Workload | Existing path / contract | Scope note |
| --- | --- | --- |
| `noop` | Rust `json.identity`, empty JSON object | Minimum handler-dispatch baseline; it still performs a handler invocation. |
| `single` | One Python `python.agent.echo` step | One-step workflow overhead. |
| `sequential` | Three Python echo steps in legacy ordered workflow mode | Measures serial step overhead. |
| `parallel_dag` | Three explicit independent DAG roots with deterministic IDs | Coordinator currently executes one step at a time; this measures DAG persistence/readiness, not parallel execution. |
| `python` | One Python `python.agent.echo` step | Python worker path. |
| `rust` | One Rust `json.identity` step | Rust handler path. |
| `mixed` | Ordered Rust identity then Python echo | Cross-language workflow path. |
| `retry` | Existing `python.agent.retry_after_timeout` with at most two timeout attempts | Uses the existing pure-handler timeout/retry contract. |
| `approval` | Rust `json.identity` gated by the existing `REQUIRE_APPROVAL` policy | Requires a local operator/coordinator approval setup; do not count pending time as handler latency. |
| `record_replay` | Python SDK simulation with recording followed by strict offline replay | Not a durable workflow fixture; `make_steps` rejects it. Replay must remain strict and provider-free. |
| `retrieval` | Existing pgvector adapter with an explicitly configured disposable database | Standalone microbenchmark; it is not a durable handler fixture. |
| `local_fake_provider` | Existing deterministic fake-provider path in the Python SDK | Standalone microbenchmark; it is not a durable handler fixture and makes no network call. |

The local pgvector retrieval microbenchmark is a separate measured path using
the existing pgvector adapter and a disposable, explicitly configured test
database. It must report corpus/model identity, warmup count, sample count, and
latency distribution; it must not silently substitute the fixture retriever.
SDK simulation, recording/replay, RAG, and pgvector runs are outside the Rust
durable workflow latency denominator and should be reported separately.

The `record_replay`, `retrieval`, and `local_fake_provider` cases are named in
the catalog but deliberately rejected by durable fixture builders. The campaign
runner must execute their existing SDK/pgvector APIs as separate microbenchmarks.

These builders only construct inputs. They do not start services, create
databases, approve work, execute providers, or provide concurrency semantics.
