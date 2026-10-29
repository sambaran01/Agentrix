from __future__ import annotations

from typing import Any

import pytest
from benchmarks.performance import profile_database as profiler


class _Cursor:
    def __init__(self) -> None:
        self.executed: list[tuple[str, object]] = []
        self._row: tuple[Any, ...] = (None,)

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, query: str, parameters: object = None) -> None:
        self.executed.append((query, parameters))
        if query == profiler._SNAPSHOT_SQL:
            self._row = ({"coordinator_pool_max": parameters[0]},)
        elif query == profiler._TABLES_SQL:
            self._row = ([{"table_name": "workflow_runs"}],)
        elif query == profiler._INDEXES_SQL:
            self._row = ([{"index_name": "workflow_runs_pkey"}],)
        elif query.startswith("EXPLAIN"):
            self._row = ([{"Plan": {"Node Type": "Seq Scan"}}],)

    def fetchone(self) -> tuple[Any, ...]:
        return self._row


class _Connection:
    def __init__(self) -> None:
        self.cursor_value = _Cursor()
        self.rolled_back = False

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def cursor(self) -> _Cursor:
        return self.cursor_value

    def rollback(self) -> None:
        self.rolled_back = True


def test_profile_is_read_only_avoids_analyze_for_scheduler_and_returns_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection()
    connect_options: dict[str, object] = {}

    def fake_connect(dsn: str, **kwargs: object) -> _Connection:
        connect_options.update({"dsn": dsn, **kwargs})
        return connection

    monkeypatch.setattr(profiler.psycopg, "connect", fake_connect)

    profile = profiler.profile_database("postgres://sample", pool_max=12)

    assert profile["snapshot"] == {"coordinator_pool_max": 12}
    assert set(profile["plans"]) == {name for name, _query, _analyze in profiler._PLANS}
    assert connection.rolled_back
    assert connect_options["application_name"] == "agentrix_m10b_database_profile"
    statements = [query for query, _parameters in connection.cursor_value.executed]
    assert "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" in statements
    scheduler_sql = statements[
        statements.index(next(s for s in statements if s.startswith("EXPLAIN")))
    ]
    assert scheduler_sql.startswith("EXPLAIN (COSTS, VERBOSE, FORMAT JSON)")
    assert all("FOR UPDATE" not in query for query in statements)
    assert all(
        not query.startswith(("UPDATE", "DELETE", "INSERT")) for query in statements
    )
    assert all(
        "2500ms" not in query or query.startswith("SELECT set_config")
        for query in statements
    )


@pytest.mark.parametrize("pool_max", [0, 101])
def test_profile_rejects_invalid_pool_limit_without_connecting(
    monkeypatch: pytest.MonkeyPatch, pool_max: int
) -> None:
    monkeypatch.setattr(
        profiler.psycopg,
        "connect",
        lambda *_args, **_kwargs: pytest.fail("must reject before connecting"),
    )

    with pytest.raises(ValueError, match="pool_max"):
        profiler.profile_database("postgres://sample", pool_max=pool_max)
