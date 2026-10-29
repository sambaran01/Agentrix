# M10-B local SDK and provider microbench

This harness measures three bounded, local probes: Python SDK simulation plus
recording/strict replay, pgvector index creation and retrieval using synthetic
documents and deterministic fake embeddings, and the Agentrix Ollama HTTP
adapter against a synthetic loopback responder. It makes no external provider
calls and does not use an installed language model. Fake embedding results are
not semantic retrieval evidence.

Run it only in the dedicated microbench window after the endurance soaks and
while no other measured workload is active. The PostgreSQL target must be the
Campaign B owned loopback test database with pgvector installed. The runner
rejects non-loopback hosts and database names without `test` or `m10b`; it
creates a unique schema, temporary tables and HNSW indexes, then drops that
schema in cleanup. Do not point it at a shared or production database. The
report records whether cleanup completed. If a process is forcibly terminated,
inspect PostgreSQL for a schema named `agentrix_m10b_micro_*` and remove only
that run's schema after confirming ownership.

From the repository root in PowerShell, provide the owned DSN explicitly:

```powershell
uv run python -m benchmarks.performance.microbench `
  --dsn "host=127.0.0.1 port=33559 dbname=agentrix_test_m10b user=postgres password=<owned-test-password>" `
  --samples 20 --warmups 3 `
  --output target/benchmark-results/m10b/microbench.json
```

Use the actual database credentials provisioned for the owned test service.
The example does not authorize creating, starting, or connecting to a service
outside the scheduled window. `--samples` is bounded to 20–30 measured
observations and `--warmups` to 0–10. The report path is exclusive: an existing
file is never overwritten; choose a new path for another run.

Latency is end-to-end at the stated boundary. SDK and retrieval timings include
creation of the short-lived asyncio loop; SDK timing also includes local report
and recording I/O, while retrieval timing includes the adapter's connection,
query and result mapping. These probes do not establish coordinator throughput,
semantic retrieval quality, or model generation quality. The synthetic HTTP
probe includes an intentional 50 ms responder delay and separately checks
throttle and timeout error mapping with retries disabled.

Offline unit coverage lives in `tests/test_m10b_microbench.py`. It validates
sample bounds and DSN rejection without opening a database connection. During
the measurement window, do not run pytest, builds, browser probes or other
resource-consuming verification alongside this harness.
