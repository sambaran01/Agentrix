# M10B database performance profile

Status: profiling harness prepared; runtime measurements pending the root-owned
measurement window and disposable PostgreSQL DSN. This is not a performance
acceptance result, and no index or database configuration has been changed.

## Scope and safety

`benchmarks/performance/profile_database.py` captures aggregate PostgreSQL
session/wait/lock counts, table and index sizes, vacuum counters, and index
usage. It reports the coordinator pool maximum supplied with `--pool-max` (or
`AGENTRIX_DATABASE_POOL_SIZE`, default 16) beside PostgreSQL's
`max_connections`. PostgreSQL cannot report the SQLx client's configured pool
limit by itself.

The importable interface is `profile_database(dsn, *, pool_max=16)` and returns
a JSON-serializable dictionary. The CLI emits the same dictionary as JSON.

The profiler opens a `REPEATABLE READ READ ONLY` transaction, sets a 2.5-second
statement timeout and a 250-millisecond lock timeout, and rolls the transaction
back after capture. It does not read workflow payloads. The scheduler claim
candidate uses `EXPLAIN` only because the real claim uses `FOR UPDATE SKIP
LOCKED`; `EXPLAIN ANALYZE` would execute that locking query. Console SELECT
shapes run with bounded `EXPLAIN ANALYZE` and buffer statistics. Plan samples
are representative query shapes, not a substitute for the complete Rust query
or workload latency evidence.

Run only against the disposable DSN supplied for the measurement window:

```powershell
$env:AGENTRIX_PROFILE_DATABASE_URL = '<disposable DSN>'
$env:AGENTRIX_DATABASE_POOL_SIZE = '16'
uv run python benchmarks/performance/profile_database.py
```

The DSN is passed directly to the existing `psycopg` runtime dependency and is
never included in the profile output. The profiler makes no dependency
changes. Output includes database object names, aggregate counts, and query
plans; do not attach it to a public issue without checking the environment's
naming policy.

## Read-only code audit

- `create_pool` sets `PgPoolOptions::max_connections` from validated
  `AGENTRIX_DATABASE_POOL_SIZE` (default 16; allowed 1–100).
- Scheduler candidates use status/lease/dependency predicates and lock one
  workflow with `SKIP LOCKED`. Redis wake messages are best-effort hints with a
  one-slot in-process queue, stream `MAXLEN 1024`, and 500 ms command timeout;
  PostgreSQL polling and claims remain authoritative.
- Existing migrations already define scheduler, console, and metrics indexes,
  including migrations `0001`, `0003`, `0008`, and `0011`. Their usefulness
  cannot be inferred from definitions alone; inspect `idx_scan`, table growth,
  and measured plans before proposing an index change.
- No confirmed database bottleneck or product change is identified from source
  inspection alone. The campaign harness owns workload windows, service
  lifecycle, and load evidence.

## Measurement record

| Evidence | Result |
| --- | --- |
| Disposable DSN / run id | Pending root measurement window |
| Coordinator pool max | Pending runtime configuration |
| PostgreSQL sessions, waits, long transactions, locks | Not run |
| Table and index growth / index usage | Not run |
| Scheduler candidate plan | Not run |
| Console query plans | Not run |
| Confirmed bottleneck / narrow candidate | None confirmed |

Update this table only with output from the supplied disposable database and
root-owned bounded measurement window. Any product index/configuration change
requires a measured bottleneck and root approval first.
