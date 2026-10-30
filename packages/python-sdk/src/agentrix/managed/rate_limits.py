"""Persistent, process-shared admission for provider requests."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import sqlite3
import time
import uuid
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RateLimitPolicy:
    requests_per_minute: int
    requests_per_day: int
    tokens_per_minute: int
    tokens_per_day: int
    max_concurrent_requests: int = 1
    request_window_seconds: int = 60
    day_window_seconds: int = 86_400
    lease_seconds: int = 300

    def __post_init__(self) -> None:
        values = (
            self.requests_per_minute,
            self.requests_per_day,
            self.tokens_per_minute,
            self.tokens_per_day,
            self.max_concurrent_requests,
        )
        if any(type(value) is not int or value <= 0 for value in values):
            raise ValueError("Rate limits must be positive integers.")


class DailyQuotaExhaustedError(TimeoutError):
    """A provider or local daily request/token budget is exhausted."""


GROQ_GPT_OSS_ACCOUNT_LIMITS = RateLimitPolicy(30, 1_000, 8_000, 200_000)
CAMPAIGN_C_GROQ_LIMITS = RateLimitPolicy(10, 100, 4_000, 40_000)


@dataclass(frozen=True, slots=True)
class RateLimitReservation:
    key: str
    reservation_id: str
    created_at: float
    reserved_tokens: int
    estimated_input_tokens: int
    reserved_output_tokens: int


@dataclass(frozen=True, slots=True)
class RateLimitSnapshot:
    requests_minute: int
    requests_day: int
    tokens_reserved_minute: int
    tokens_reserved_day: int
    cooldown_until: float | None
    concurrent_requests: int
    account_quota_is_estimate: bool = True
    attempted: int = 0
    completed: int = 0
    failed: int = 0
    throttled: int = 0
    estimated_tokens_day: int = 0
    estimated_input_tokens_day: int = 0
    reserved_output_tokens_day: int = 0
    observed_input_tokens_day: int | None = None
    observed_output_tokens_day: int | None = None
    observed_reasoning_tokens_day: int | None = None
    mean_latency_ms: float | None = None
    daily_quota_exhausted_until: float | None = None
    provider_requests_remaining: int | None = None
    provider_tokens_remaining: int | None = None
    provider_requests_limit: int | None = None
    provider_tokens_limit: int | None = None


@dataclass(frozen=True, slots=True)
class RateLimitHeaders:
    limit_requests: int | None = None
    limit_tokens: int | None = None
    retry_after_seconds: float | None = None
    remaining_requests: int | None = None
    remaining_tokens: int | None = None
    reset_requests_seconds: float | None = None
    reset_tokens_seconds: float | None = None
    cooldown_seconds: float | None = None


class SQLiteRateLimitStore:
    """Atomic SQLite budget shared by local processes and retained across restarts.

    A local SQLite file is the safe default when Redis is absent. Deployments
    that span hosts must point all workers at a shared transactional store.
    """

    def __init__(self, path: str | Path = ".agentrix/groq-rate-limits.sqlite3") -> None:
        self.path = Path(path)

    def reserve(
        self,
        key: str,
        policy: RateLimitPolicy,
        *,
        estimated_input_tokens: int,
        reserved_output_tokens: int,
        now: float | None = None,
        wait: bool = True,
    ) -> RateLimitReservation:
        if min(estimated_input_tokens, reserved_output_tokens) < 0:
            raise ValueError("Token estimates must be nonnegative.")
        token_reservation = estimated_input_tokens + reserved_output_tokens
        token_window = min(policy.tokens_per_minute, policy.tokens_per_day)
        if token_reservation > token_window:
            raise TimeoutError(
                "campaign rate limit: request token reservation exceeds "
                "the configured window"
            )
        current = time.time() if now is None else now
        while True:
            delay, reservation = self._try_reserve(
                key,
                policy,
                token_reservation,
                estimated_input_tokens,
                reserved_output_tokens,
                current,
            )
            if reservation is not None:
                return reservation
            if not wait:
                raise TimeoutError(
                    f"campaign rate limit cooldown/admission blocked: {delay:.3f}s"
                )
            time.sleep(max(0.001, delay))
            current = time.time() if now is None else now + delay

    async def acquire(
        self,
        key: str,
        policy: RateLimitPolicy,
        input_tokens: int,
        output_tokens: int,
    ) -> RateLimitReservation:
        if input_tokens + output_tokens > min(
            policy.tokens_per_minute, policy.tokens_per_day
        ):
            raise TimeoutError(
                "campaign rate limit: request token reservation exceeds "
                "the configured window"
            )
        while True:
            delay, reservation = self._try_reserve(
                key,
                policy,
                input_tokens + output_tokens,
                input_tokens,
                output_tokens,
                time.time(),
            )
            if reservation is not None:
                return reservation
            await asyncio.sleep(max(0.01, delay))

    def _try_reserve(
        self,
        key: str,
        policy: RateLimitPolicy,
        tokens: int,
        input_tokens: int,
        output_tokens: int,
        now: float,
    ) -> tuple[float, RateLimitReservation | None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(
            sqlite3.connect(self.path, timeout=30, isolation_level=None)
        ) as db:
            db.execute("PRAGMA busy_timeout=30000")
            db.execute("BEGIN IMMEDIATE")
            _ensure_tables(db)
            db.execute(
                "DELETE FROM rate_events WHERE key=? AND created <= ?",
                (key, now - policy.day_window_seconds),
            )
            db.execute(
                "DELETE FROM rate_active WHERE key=? AND expires <= ?", (key, now)
            )
            events = db.execute(
                "SELECT created, tokens FROM rate_events WHERE key=?", (key,)
            ).fetchall()
            minute = [
                (created, count)
                for created, count in events
                if created > now - policy.request_window_seconds
            ]
            day_requests, day_tokens = len(events), sum(count for _, count in events)
            minute_tokens = sum(count for _, count in minute)
            active = db.execute(
                "SELECT COUNT(*) FROM rate_active WHERE key=?", (key,)
            ).fetchone()[0]
            state = db.execute(
                "SELECT cooldown_until,daily_exhausted_until,"
                "provider_requests_remaining,provider_tokens_remaining,"
                "provider_requests_reset_at,provider_tokens_reset_at,"
                "provider_requests_limit,provider_tokens_limit "
                "FROM rate_state WHERE key=?",
                (key,),
            ).fetchone()
            if state and state[1] is not None and state[1] > now:
                raise DailyQuotaExhaustedError(
                    "Groq reported zero remaining daily requests; "
                    "local admission is stopped."
                )
            if state and state[1] is not None:
                db.execute(
                    "UPDATE rate_state SET daily_exhausted_until=NULL WHERE key=?",
                    (key,),
                )
            provider_requests = state[2] if state else None
            provider_tokens = state[3] if state else None
            request_reset = state[4] if state else None
            token_reset = state[5] if state else None
            provider_request_limit = state[6] if state else None
            provider_token_limit = state[7] if state else None
            effective_requests_per_day = min(
                policy.requests_per_day,
                (
                    policy.requests_per_day
                    if provider_request_limit is None
                    else provider_request_limit
                ),
            )
            effective_tokens_per_minute = min(
                policy.tokens_per_minute,
                (
                    policy.tokens_per_minute
                    if provider_token_limit is None
                    else provider_token_limit
                ),
            )
            if request_reset is not None and request_reset <= now:
                provider_requests = provider_request_limit
                db.execute(
                    "UPDATE rate_state SET provider_requests_remaining=?, "
                    "provider_requests_reset_at=NULL WHERE key=?",
                    (provider_requests, key),
                )
            if token_reset is not None and token_reset <= now:
                provider_tokens = provider_token_limit
                db.execute(
                    "UPDATE rate_state SET provider_tokens_remaining=?, "
                    "provider_tokens_reset_at=NULL WHERE key=?",
                    (provider_tokens, key),
                )
            if provider_requests is not None and provider_requests <= 0:
                raise DailyQuotaExhaustedError(
                    "Groq's last response reported no remaining daily requests."
                )
            if tokens > effective_tokens_per_minute:
                raise TimeoutError(
                    "provider-reported token limit is below this request's reservation"
                )
            blocked_until = max(
                now, state[0] if state and state[0] is not None else now
            )
            if blocked_until > now:
                delay = blocked_until - now
            elif provider_tokens is not None and provider_tokens < tokens:
                delay = max(
                    0.05,
                    (token_reset - now)
                    if token_reset is not None and token_reset > now
                    else policy.request_window_seconds,
                )
            elif (
                day_requests >= policy.requests_per_day
                or day_requests >= effective_requests_per_day
                or day_tokens + tokens > policy.tokens_per_day
            ):
                raise TimeoutError(
                    "campaign daily quota exhausted; local budget is not provider quota"
                )
            elif (
                len(minute) >= policy.requests_per_minute
                or minute_tokens + tokens > effective_tokens_per_minute
                or active >= policy.max_concurrent_requests
            ):
                oldest = min((created for created, _ in minute), default=now)
                delay = max(0.05, oldest + policy.request_window_seconds - now)
                if active >= policy.max_concurrent_requests:
                    delay = max(delay, 0.1)
            else:
                reservation_id = str(uuid.uuid4())
                db.execute(
                    """INSERT INTO rate_events
                    (key,id,created,tokens,estimated_input,reserved_output,outcome)
                    VALUES(?,?,?,?,?,?,?)""",
                    (
                        key,
                        reservation_id,
                        now,
                        tokens,
                        input_tokens,
                        output_tokens,
                        "attempted",
                    ),
                )
                db.execute(
                    "INSERT INTO rate_active(key,id,expires) VALUES(?,?,?)",
                    (key, reservation_id, now + policy.lease_seconds),
                )
                if provider_requests is not None:
                    db.execute(
                        "UPDATE rate_state SET provider_requests_remaining=? "
                        "WHERE key=?",
                        (max(0, provider_requests - 1), key),
                    )
                if provider_tokens is not None:
                    db.execute(
                        "UPDATE rate_state SET provider_tokens_remaining=? WHERE key=?",
                        (max(0, provider_tokens - tokens), key),
                    )
                db.execute("COMMIT")
                return 0.0, RateLimitReservation(
                    key, reservation_id, now, tokens, input_tokens, output_tokens
                )
            db.execute("ROLLBACK")
            return delay, None

    def reconcile(
        self,
        reservation: RateLimitReservation,
        *,
        actual_input_tokens: int | None,
        actual_output_tokens: int | None,
        actual_reasoning_tokens: int | None = None,
        latency_ms: float | None = None,
        now: float | None = None,
    ) -> None:
        if actual_input_tokens is None or actual_output_tokens is None:
            self.finish(
                reservation, outcome="completed", latency_ms=latency_ms, now=now
            )
            return
        if min(actual_input_tokens, actual_output_tokens) < 0:
            raise ValueError("Actual token usage must be nonnegative.")
        if actual_reasoning_tokens is not None and not (
            0 <= actual_reasoning_tokens <= actual_output_tokens
        ):
            raise ValueError("Reasoning usage must be a subset of output token usage.")
        current = time.time() if now is None else now
        with self._transaction() as db:
            db.execute(
                """UPDATE rate_events SET tokens=?,observed_input=?,
                observed_output=?,observed_reasoning=?,outcome='completed',latency_ms=?
                WHERE id=? AND key=?""",
                (
                    actual_input_tokens + actual_output_tokens,
                    actual_input_tokens,
                    actual_output_tokens,
                    actual_reasoning_tokens,
                    latency_ms,
                    reservation.reservation_id,
                    reservation.key,
                ),
            )
            db.execute(
                "DELETE FROM rate_active WHERE id=? AND key=?",
                (reservation.reservation_id, reservation.key),
            )
            db.execute(
                """UPDATE rate_state SET cooldown_until=CASE
                WHEN cooldown_until<=? THEN NULL ELSE cooldown_until END
                WHERE key=?""",
                (current, reservation.key),
            )

    def release(
        self, reservation: RateLimitReservation, *, now: float | None = None
    ) -> None:
        # Unknown provider consumption keeps its conservative token reservation.
        with self._transaction() as db:
            db.execute(
                "DELETE FROM rate_active WHERE id=? AND key=?",
                (reservation.reservation_id, reservation.key),
            )

    def finish(
        self,
        reservation: RateLimitReservation,
        *,
        outcome: str,
        latency_ms: float | None = None,
        now: float | None = None,
    ) -> None:
        if outcome not in {"completed", "failed", "throttled"}:
            raise ValueError("unsupported rate-limit request outcome")
        with self._transaction() as db:
            db.execute(
                "UPDATE rate_events SET outcome=?,latency_ms=? WHERE id=? AND key=?",
                (outcome, latency_ms, reservation.reservation_id, reservation.key),
            )
            db.execute(
                "DELETE FROM rate_active WHERE id=? AND key=?",
                (reservation.reservation_id, reservation.key),
            )

    def set_cooldown(self, key: str, *, until: float, now: float | None = None) -> None:
        current = time.time() if now is None else now
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction() as db:
            db.execute(
                """INSERT INTO rate_state(key,cooldown_until) VALUES(?,?)
                ON CONFLICT(key) DO UPDATE SET cooldown_until=MAX(
                COALESCE(cooldown_until,0),excluded.cooldown_until)""",
                (key, max(current, until)),
            )

    def set_daily_exhaustion(
        self, key: str, *, until: float, now: float | None = None
    ) -> None:
        current = time.time() if now is None else now
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction() as db:
            db.execute(
                """INSERT INTO rate_state(key,cooldown_until,daily_exhausted_until)
                VALUES(?,NULL,?) ON CONFLICT(key) DO UPDATE SET
                daily_exhausted_until=MAX(
                    COALESCE(daily_exhausted_until,0),excluded.daily_exhausted_until)""",
                (key, max(current, until)),
            )

    def set_provider_quota(
        self,
        key: str,
        *,
        remaining_requests: int | None,
        remaining_tokens: int | None,
        requests_reset_at: float | None,
        tokens_reset_at: float | None,
        requests_limit: int | None = None,
        tokens_limit: int | None = None,
    ) -> None:
        for value in (
            remaining_requests,
            remaining_tokens,
            requests_limit,
            tokens_limit,
        ):
            if value is not None and value < 0:
                raise ValueError("provider-reported remaining quota cannot be negative")
        with self._transaction() as db:
            db.execute(
                """INSERT INTO rate_state(
                    key,provider_requests_remaining,provider_tokens_remaining,
                    provider_requests_reset_at,provider_tokens_reset_at,
                    provider_requests_limit,provider_tokens_limit)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET
                    provider_requests_remaining=COALESCE(
                        excluded.provider_requests_remaining,
                        rate_state.provider_requests_remaining),
                    provider_tokens_remaining=COALESCE(
                        excluded.provider_tokens_remaining,
                        rate_state.provider_tokens_remaining),
                    provider_requests_reset_at=COALESCE(
                        excluded.provider_requests_reset_at,
                        rate_state.provider_requests_reset_at),
                    provider_tokens_reset_at=COALESCE(
                        excluded.provider_tokens_reset_at,
                        rate_state.provider_tokens_reset_at),
                    provider_requests_limit=COALESCE(
                        excluded.provider_requests_limit,
                        rate_state.provider_requests_limit),
                    provider_tokens_limit=COALESCE(
                        excluded.provider_tokens_limit,
                        rate_state.provider_tokens_limit)""",
                (
                    key,
                    remaining_requests,
                    remaining_tokens,
                    requests_reset_at,
                    tokens_reset_at,
                    requests_limit,
                    tokens_limit,
                ),
            )

    def snapshot(
        self, key: str, policy: RateLimitPolicy, *, now: float | None = None
    ) -> RateLimitSnapshot:
        current = time.time() if now is None else now
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            db.execute("PRAGMA busy_timeout=30000")
            _ensure_tables(db)
            db.commit()
            rows = (
                db.execute(
                    """SELECT created,tokens,estimated_input,reserved_output,
                    observed_input,observed_output,observed_reasoning,outcome,latency_ms
                    FROM rate_events WHERE key=? AND created>?""",
                    (key, current - policy.day_window_seconds),
                ).fetchall()
                if self._has_table(db, "rate_events")
                else []
            )
            active = (
                db.execute(
                    "SELECT COUNT(*) FROM rate_active WHERE key=? AND expires>?",
                    (key, current),
                ).fetchone()[0]
                if self._has_table(db, "rate_active")
                else 0
            )
            state = (
                db.execute(
                    "SELECT cooldown_until,daily_exhausted_until,"
                    "provider_requests_remaining,provider_tokens_remaining,"
                    "provider_requests_limit,provider_tokens_limit "
                    "FROM rate_state WHERE key=?",
                    (key,),
                ).fetchone()
                if self._has_table(db, "rate_state")
                else None
            )
        minute = [
            row for row in rows if row[0] > current - policy.request_window_seconds
        ]
        observed_input = [row[4] for row in rows if row[4] is not None]
        observed_output = [row[5] for row in rows if row[5] is not None]
        observed_reasoning = [row[6] for row in rows if row[6] is not None]
        latencies = [row[8] for row in rows if row[8] is not None]
        return RateLimitSnapshot(
            len(minute),
            len(rows),
            sum(row[1] for row in minute),
            sum(row[1] for row in rows),
            state[0] if state else None,
            active,
            attempted=len(rows),
            completed=sum(row[7] == "completed" for row in rows),
            failed=sum(row[7] == "failed" for row in rows),
            throttled=sum(row[7] == "throttled" for row in rows),
            estimated_tokens_day=sum(row[2] + row[3] for row in rows),
            estimated_input_tokens_day=sum(row[2] for row in rows),
            reserved_output_tokens_day=sum(row[3] for row in rows),
            observed_input_tokens_day=sum(observed_input) if observed_input else None,
            observed_output_tokens_day=sum(observed_output)
            if observed_output
            else None,
            observed_reasoning_tokens_day=(
                sum(observed_reasoning) if observed_reasoning else None
            ),
            mean_latency_ms=sum(latencies) / len(latencies) if latencies else None,
            daily_quota_exhausted_until=state[1] if state else None,
            provider_requests_remaining=state[2] if state else None,
            provider_tokens_remaining=state[3] if state else None,
            provider_requests_limit=state[4] if state else None,
            provider_tokens_limit=state[5] if state else None,
        )

    def _transaction(self) -> _SQLiteTransaction:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("BEGIN IMMEDIATE")
        _ensure_tables(db)
        return _SQLiteTransaction(db)

    @staticmethod
    def _has_table(db: sqlite3.Connection, name: str) -> bool:
        return (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
            is not None
        )


class _SQLiteTransaction:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def __enter__(self) -> sqlite3.Connection:
        return self.db

    def __exit__(self, exc_type: object, *_: object) -> None:
        try:
            self.db.execute("ROLLBACK" if exc_type is not None else "COMMIT")
        finally:
            self.db.close()


def _ensure_tables(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS rate_events (
        key TEXT NOT NULL, id TEXT PRIMARY KEY, created REAL NOT NULL,
        tokens INTEGER NOT NULL, estimated_input INTEGER NOT NULL DEFAULT 0,
        reserved_output INTEGER NOT NULL DEFAULT 0, observed_input INTEGER,
        observed_output INTEGER, observed_reasoning INTEGER,
        outcome TEXT NOT NULL DEFAULT 'attempted',
        latency_ms REAL)"""
    )
    existing = {
        row[1] for row in db.execute("PRAGMA table_info(rate_events)").fetchall()
    }
    for name, definition in (
        ("estimated_input", "INTEGER NOT NULL DEFAULT 0"),
        ("reserved_output", "INTEGER NOT NULL DEFAULT 0"),
        ("observed_input", "INTEGER"),
        ("observed_output", "INTEGER"),
        ("observed_reasoning", "INTEGER"),
        ("outcome", "TEXT NOT NULL DEFAULT 'attempted'"),
        ("latency_ms", "REAL"),
    ):
        if name not in existing:
            db.execute(f"ALTER TABLE rate_events ADD COLUMN {name} {definition}")
    db.execute(
        """CREATE TABLE IF NOT EXISTS rate_state (
        key TEXT PRIMARY KEY, cooldown_until REAL, daily_exhausted_until REAL,
        provider_requests_remaining INTEGER, provider_tokens_remaining INTEGER,
        provider_requests_reset_at REAL, provider_tokens_reset_at REAL,
        provider_requests_limit INTEGER, provider_tokens_limit INTEGER)"""
    )
    state_columns = {
        row[1] for row in db.execute("PRAGMA table_info(rate_state)").fetchall()
    }
    if "daily_exhausted_until" not in state_columns:
        db.execute("ALTER TABLE rate_state ADD COLUMN daily_exhausted_until REAL")
    for name, definition in (
        ("provider_requests_remaining", "INTEGER"),
        ("provider_tokens_remaining", "INTEGER"),
        ("provider_requests_reset_at", "REAL"),
        ("provider_tokens_reset_at", "REAL"),
        ("provider_requests_limit", "INTEGER"),
        ("provider_tokens_limit", "INTEGER"),
    ):
        if name not in state_columns:
            db.execute(f"ALTER TABLE rate_state ADD COLUMN {name} {definition}")
    db.execute(
        """CREATE TABLE IF NOT EXISTS rate_active (
        key TEXT NOT NULL, id TEXT PRIMARY KEY, expires REAL NOT NULL)"""
    )


def key_for_account_model(
    api_key: str, model: str, *, account_id: str | None = None
) -> str:
    identity = (
        account_id.strip()
        if account_id and account_id.strip()
        else hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    )
    return hashlib.sha256(f"groq:{identity}:{model}".encode()).hexdigest()


def estimate_request_tokens(texts: tuple[str, ...]) -> int:
    # Byte-based reservation intentionally overestimates common English prompts.
    return sum(max(len(text), len(text.encode("utf-8"))) for text in texts)


def parse_rate_limit_headers(headers: Mapping[str, object]) -> RateLimitHeaders:
    values = {str(k).lower(): str(v).strip() for k, v in headers.items()}
    limit_requests = _integer(values.get("x-ratelimit-limit-requests"))
    limit_tokens = _integer(values.get("x-ratelimit-limit-tokens"))
    retry = _number(values.get("retry-after"))
    remaining_requests = _integer(values.get("x-ratelimit-remaining-requests"))
    remaining_tokens = _integer(values.get("x-ratelimit-remaining-tokens"))
    reset_requests = _duration(values.get("x-ratelimit-reset-requests"))
    reset_tokens = _duration(values.get("x-ratelimit-reset-tokens"))
    cooldown_candidates = [retry]
    if remaining_requests == 0:
        cooldown_candidates.append(reset_requests)
    if remaining_tokens == 0:
        cooldown_candidates.append(reset_tokens)
    concrete = [value for value in cooldown_candidates if value is not None]
    cooldown = max(concrete) if concrete else None
    return RateLimitHeaders(
        limit_requests=limit_requests,
        limit_tokens=limit_tokens,
        retry_after_seconds=retry,
        remaining_requests=remaining_requests,
        remaining_tokens=remaining_tokens,
        reset_requests_seconds=reset_requests,
        reset_tokens_seconds=reset_tokens,
        cooldown_seconds=cooldown,
    )


def _number(value: str | None) -> float | None:
    try:
        number = float(value) if value is not None else None
        return (
            number
            if number is not None and math.isfinite(number) and 0 <= number <= 86_400
            else None
        )
    except ValueError:
        if value is None:
            return None
        try:
            reset = parsedate_to_datetime(value)
            if reset.tzinfo is None:
                reset = reset.replace(tzinfo=UTC)
            return min(
                86_400.0,
                max(0.0, (reset - datetime.now(UTC)).total_seconds()),
            )
        except (TypeError, ValueError, OverflowError):
            return None


def _integer(value: str | None) -> int | None:
    try:
        result = int(value) if value is not None else None
        return result if result is not None and result >= 0 else None
    except ValueError:
        return None


def _duration(value: str | None) -> float | None:
    if value is None:
        return None
    normalized = value.casefold()
    matches = tuple(re.finditer(r"(\d+(?:\.\d+)?)(ms|s|m|h)?", normalized))
    if not matches or "".join(match.group(0) for match in matches) != normalized:
        return None
    multipliers = {None: 1, "ms": 0.001, "s": 1, "m": 60, "h": 3600}
    duration = sum(
        float(match.group(1)) * multipliers[match.group(2)] for match in matches
    )
    return duration if math.isfinite(duration) and duration <= 86_400 else None
