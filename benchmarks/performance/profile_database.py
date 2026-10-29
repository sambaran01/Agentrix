"""Read-only PostgreSQL snapshot and bounded query plans for M10B."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import psycopg

_SNAPSHOT_SQL = """
SELECT jsonb_build_object(
  'server_version', current_setting('server_version'),
  'max_connections', current_setting('max_connections')::integer,
  'coordinator_pool_max', %s::integer,
  'sessions_by_application_state', (
    SELECT COALESCE(
      jsonb_agg(to_jsonb(s) ORDER BY s.application_name, s.state), '[]'::jsonb
    )
    FROM (
      SELECT application_name, state, wait_event_type, wait_event, count(*) AS sessions
      FROM pg_stat_activity
      WHERE datname = current_database() AND pid <> pg_backend_pid()
      GROUP BY application_name, state, wait_event_type, wait_event
    ) AS s
  ),
  'long_transactions_over_1s', (
    SELECT count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND pid <> pg_backend_pid()
      AND xact_start < clock_timestamp() - interval '1 second'
  ),
  'blocked_sessions', (
    SELECT count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0
  ),
  'lock_counts', (
    SELECT COALESCE(jsonb_agg(to_jsonb(l) ORDER BY l.locktype, l.mode), '[]'::jsonb)
    FROM (
      SELECT locktype, mode, granted, count(*) AS locks
      FROM pg_locks
      WHERE database = (SELECT oid FROM pg_database WHERE datname = current_database())
      GROUP BY locktype, mode, granted
    ) AS l
  )
)
"""

_TABLES_SQL = """
SELECT COALESCE(jsonb_agg(to_jsonb(t) ORDER BY t.total_bytes DESC), '[]'::jsonb)
FROM (
  SELECT c.relname AS table_name,
         pg_relation_size(c.oid) AS table_bytes,
         pg_indexes_size(c.oid) AS index_bytes,
         pg_total_relation_size(c.oid) AS total_bytes,
         s.n_live_tup, s.n_dead_tup, s.seq_scan, s.seq_tup_read,
         s.idx_scan, s.idx_tup_fetch, s.n_tup_ins, s.n_tup_upd,
         s.n_tup_del, s.n_tup_hot_upd, s.last_autovacuum, s.last_autoanalyze
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
  WHERE n.nspname = current_schema() AND c.relkind = 'r'
) AS t
"""

_INDEXES_SQL = """
SELECT COALESCE(jsonb_agg(to_jsonb(i) ORDER BY i.table_name, i.index_name), '[]'::jsonb)
FROM (
  SELECT t.relname AS table_name, x.relname AS index_name,
         pg_relation_size(x.oid) AS index_bytes,
         s.idx_scan, s.idx_tup_read, s.idx_tup_fetch,
         pg_get_indexdef(x.oid) AS definition
  FROM pg_index ix
  JOIN pg_class t ON t.oid = ix.indrelid
  JOIN pg_class x ON x.oid = ix.indexrelid
  JOIN pg_namespace n ON n.oid = t.relnamespace
  LEFT JOIN pg_stat_user_indexes s ON s.indexrelid = x.oid
  WHERE n.nspname = current_schema()
) AS i
"""

_PLANS: tuple[tuple[str, str, bool], ...] = (
    (
        "scheduler_local_candidate_estimate",
        """
        SELECT w.id, w.status, w.policy
        FROM workflow_runs AS w
        WHERE w.execution_mode = 'LOCAL'
          AND w.status IN ('PENDING', 'RUNNING')
          AND EXISTS (
            SELECT 1 FROM workflow_steps AS s
            WHERE s.workflow_run_id = w.id
              AND (s.status = 'PENDING'
                OR (s.status = 'RETRY_WAIT' AND s.next_eligible_at <= clock_timestamp())
                OR (s.status = 'RUNNING' AND (
                  s.lease_expires_at IS NULL
                  OR s.lease_expires_at <= clock_timestamp()
                )))
              AND NOT EXISTS (
                SELECT 1 FROM workflow_step_dependencies AS d
                JOIN workflow_steps AS p
                  ON p.workflow_run_id = d.workflow_run_id
                 AND p.id = d.depends_on_step_id
                WHERE d.workflow_run_id = s.workflow_run_id
                  AND d.step_id = s.id
                  AND p.status <> 'COMPLETED'
              )
              AND NOT EXISTS (
                SELECT 1 FROM workflow_steps AS active
                WHERE active.workflow_run_id = w.id AND active.id <> s.id
                  AND active.status = 'RUNNING'
                  AND active.lease_expires_at > clock_timestamp()
              )
          )
        ORDER BY w.created_at, w.id
        LIMIT 1
        """,
        False,
    ),
    (
        "console_recent_workflow_page",
        """
        SELECT id, status, created_at, completed_at
        FROM workflow_runs
        ORDER BY created_at DESC, id DESC
        LIMIT 50
        """,
        True,
    ),
    (
        "console_terminal_window_60s",
        """
        WITH bounds AS MATERIALIZED (
          SELECT clock_timestamp() AS as_of,
                 clock_timestamp() - interval '60 seconds' AS window_start
        ), terminal_runs AS MATERIALIZED (
          SELECT w.id, w.status, w.completed_at
          FROM workflow_runs AS w CROSS JOIN bounds AS b
          WHERE w.status IN ('COMPLETED', 'FAILED', 'CANCELLED')
            AND w.completed_at >= b.window_start AND w.completed_at < b.as_of
        )
        SELECT status, count(*) AS workflows
        FROM terminal_runs
        GROUP BY status
        """,
        True,
    ),
    (
        "console_diagnostic_activity_60s",
        """
        SELECT event_id, recorded_at, operation, status
        FROM workflow_diagnostic_spans
        WHERE operation IN ('retrieval', 'evaluation')
          AND recorded_at >= clock_timestamp() - interval '60 seconds'
        ORDER BY recorded_at DESC, event_id DESC
        LIMIT 100
        """,
        True,
    ),
)


def profile_database(dsn: str, *, pool_max: int = 16) -> dict[str, Any]:
    """Return a JSON-serializable, read-only database profile.

    The scheduler candidate is planned without ANALYZE because the production
    query uses ``FOR UPDATE SKIP LOCKED``. The selected console SELECT shapes
    are executed under EXPLAIN ANALYZE inside a read-only transaction with a
    2.5-second per-statement timeout.
    """
    if not dsn.strip():
        raise ValueError("a PostgreSQL DSN is required")
    if not 1 <= pool_max <= 100:
        raise ValueError("pool_max must be between 1 and 100")

    try:
        with psycopg.connect(
            dsn,
            connect_timeout=3,
            application_name="agentrix_m10b_database_profile",
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
                )
                cursor.execute("SELECT set_config('statement_timeout', '2500ms', true)")
                cursor.execute("SELECT set_config('lock_timeout', '250ms', true)")
                cursor.execute(_SNAPSHOT_SQL, (pool_max,))
                snapshot = cursor.fetchone()[0]
                cursor.execute(_TABLES_SQL)
                tables = cursor.fetchone()[0]
                cursor.execute(_INDEXES_SQL)
                indexes = cursor.fetchone()[0]

                plans: dict[str, dict[str, Any]] = {}
                for name, query, analyze in _PLANS:
                    explain = (
                        "EXPLAIN (ANALYZE, BUFFERS, SETTINGS, FORMAT JSON) "
                        if analyze
                        else "EXPLAIN (COSTS, VERBOSE, FORMAT JSON) "
                    )
                    cursor.execute(explain + query)
                    plans[name] = cursor.fetchone()[0][0]

            connection.rollback()
    except psycopg.Error as error:
        message = str(error).replace(dsn, "[redacted DSN]").strip()
        raise RuntimeError(f"PostgreSQL profile failed: {message}") from error

    return {
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "profile_scope": "read-only snapshot and bounded plans; no workload generated",
        "snapshot": snapshot,
        "tables": tables,
        "indexes": indexes,
        "plans": plans,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dsn",
        default=os.environ.get("AGENTRIX_PROFILE_DATABASE_URL"),
        help="disposable PostgreSQL DSN; defaults to AGENTRIX_PROFILE_DATABASE_URL",
    )
    parser.add_argument(
        "--pool-max",
        type=int,
        default=int(os.environ.get("AGENTRIX_DATABASE_POOL_SIZE", "16")),
        help="coordinator AGENTRIX_DATABASE_POOL_SIZE (default 16)",
    )
    arguments = parser.parse_args(argv)
    if not arguments.dsn:
        parser.error("--dsn or AGENTRIX_PROFILE_DATABASE_URL is required")
    try:
        result = profile_database(arguments.dsn, pool_max=arguments.pool_max)
    except (RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
