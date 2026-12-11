"""Telemetry retention: bounded pressure windows and terminal bounds sweeps.

Covers the write-path retention sweep for ``inbound_pressure_observations``
and the ``medre storage sweep-telemetry`` maintenance sweep that bounds
both telemetry tables. The sweep deletes only expired pressure windows and
the bounds of terminal outbox generations; recent or non-terminal bounds
and every delivery-evidence table are untouched.
"""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import time
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from medre.cli import main
from medre.cli.exit_codes import EXIT_BUILD, EXIT_CONFIG
from medre.core.storage.backend import StorageError
from medre.core.storage.sqlite._pressure import (
    PRESSURE_RETENTION_SECONDS,
    pressure_window_start,
)
from medre.core.storage.sqlite.catalog_assessment import (
    CatalogCompatibility,
    assess_catalog,
    maintenance_mutation_refusal,
)
from medre.core.storage.sqlite.storage import SQLiteStorage
from medre.maintenance import telemetry_retention
from medre.maintenance.telemetry_retention import (
    ROUTE_RETRY_BOUNDS_RETENTION_SECONDS,
    TelemetrySweepError,
    sweep_telemetry,
)

pytestmark = pytest.mark.usefixtures("isolated_config_env")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run_cli_exit(*args: str) -> tuple[int, str, str]:
    """Run CLI expecting a SystemExit, returns (exit_code, stdout, stderr)."""
    stdout = io.StringIO()
    stderr = io.StringIO()
    code: int = 0
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            main(list(args))
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    return code, stdout.getvalue(), stderr.getvalue()


async def _open_storage(tmp_path: Path) -> SQLiteStorage:
    storage = SQLiteStorage(str(tmp_path / "telemetry.db"))
    await storage.initialize()
    return storage


def _seed_delivery_state(db_path: Path, *, now: datetime) -> set[str]:
    """Insert terminal and non-terminal outbox generations with bounds.

    Returns the outbox ids, which double as role labels: ``old_terminal``,
    ``recent_terminal``, and ``old_nonterminal``.
    """
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO canonical_events (event_id, event_kind, schema_version,"
            " timestamp, source_adapter, source_transport_id, created_at)"
            " VALUES ('evt', 'message.created', 1, 't', 'source', 'sender', 't')"
        )
        rows = {
            "old_terminal": (
                "sent",
                (
                    now - timedelta(seconds=ROUTE_RETRY_BOUNDS_RETENTION_SECONDS * 2)
                ).isoformat(),
            ),
            "recent_terminal": ("dead_lettered", now.isoformat()),
            "old_nonterminal": (
                "retry_wait",
                (
                    now - timedelta(seconds=ROUTE_RETRY_BOUNDS_RETENTION_SECONDS * 2)
                ).isoformat(),
            ),
        }
        for outbox_id, (status, created_at) in rows.items():
            conn.execute(
                "INSERT INTO delivery_outbox (outbox_id, event_id,"
                " delivery_plan_id, target_adapter, status, created_at,"
                " updated_at) VALUES (?, 'evt', ?, 'radio', ?, ?, ?)",
                (outbox_id, f"plan-{outbox_id}", status, created_at, created_at),
            )
            conn.execute(
                "INSERT INTO delivery_route_retry_bounds (outbox_id,"
                " max_attempts, backoff_base, max_delay_seconds, jitter)"
                " VALUES (?, 3, 1.0, 30.0, 1)",
                (outbox_id,),
            )
        conn.commit()
    return set(rows)


def _remaining_bounds(db_path: Path) -> set[str]:
    with closing(sqlite3.connect(str(db_path))) as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT outbox_id FROM delivery_route_retry_bounds"
            ).fetchall()
        }


# ---------------------------------------------------------------------------
# Write-path pressure retention
# ---------------------------------------------------------------------------


async def test_pressure_write_path_sweeps_expired_windows(
    tmp_path: Path,
) -> None:
    """Windows older than the retention window are removed by the next
    write; recent windows persist and keep aggregating."""
    storage = await _open_storage(tmp_path)
    now = int(time.time())
    expired = now - 40 * 24 * 3600
    # One fixed window anchors both aggregating writes, so the reopened
    # handle's write lands beside the first write regardless of minute
    # boundaries.
    anchor = pressure_window_start(now)
    try:
        await storage.record_inbound_pressure("a", "rejected", unix_seconds=anchor)
        await storage.record_inbound_pressure("a", "rejected", unix_seconds=expired)
        rows = await storage.list_inbound_pressure_observations()
        # The sweep rate-limits itself to one run per window per handle,
        # and the aggregating write goes first: every sweep this handle
        # can run precedes the expired write, so the backfilled expired
        # row is still present until the handle's next window sweep.
        assert [r["count"] for r in rows] == [1, 1]
    finally:
        await storage.close()

    reopened = await _open_storage(tmp_path)
    try:
        await reopened.record_inbound_pressure("a", "rejected", unix_seconds=anchor)
        rows = await reopened.list_inbound_pressure_observations()
        assert len(rows) == 1
        assert rows[0]["count"] == 2
        assert rows[0]["outcome"] == "rejected"
    finally:
        await reopened.close()


# ---------------------------------------------------------------------------
# Maintenance sweep
# ---------------------------------------------------------------------------


def test_sweep_bounds_pressure_and_terminal_bounds(tmp_path: Path) -> None:
    """The sweep removes expired pressure windows and terminal-generation
    bounds, keeps recent-terminal and non-terminal bounds, and leaves
    delivery evidence untouched."""
    now = datetime.now(timezone.utc)

    async def _seed() -> None:
        storage = SQLiteStorage(str(tmp_path / "sweep.db"))
        await storage.initialize()
        try:
            expired = int((now - timedelta(seconds=40 * 24 * 3600)).timestamp())
            await storage.record_inbound_pressure(
                "matrix", "rejected", unix_seconds=expired
            )
            await storage.record_inbound_pressure("matrix", "deferred")
        finally:
            await storage.close()

    asyncio.run(_seed())
    db_path = tmp_path / "sweep.db"
    _seed_delivery_state(db_path, now=now)

    pressure_cutoff_window = pressure_window_start(
        int((now - timedelta(seconds=PRESSURE_RETENTION_SECONDS)).timestamp())
    )
    # A window exactly at the cutoff is inside retention and must survive.
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            "INSERT INTO inbound_pressure_observations (window_start, source,"
            " outcome, count, first_seen_at, last_seen_at) VALUES"
            " (?, 'matrix', 'timed_out', 1, 't', 't')",
            (pressure_cutoff_window,),
        )
        conn.commit()

    evidence_counts = {
        "canonical_events": "SELECT COUNT(*) FROM canonical_events",
        "delivery_outbox": "SELECT COUNT(*) FROM delivery_outbox",
    }

    with closing(sqlite3.connect(str(db_path))) as conn:
        counts_before = {
            table: conn.execute(sql).fetchone()[0]
            for table, sql in evidence_counts.items()
        }

    result = sweep_telemetry(str(db_path), now=now)

    assert result["format"] == "medre-telemetry-sweep"
    assert result["pressure_rows_removed"] == 1
    assert result["route_retry_bounds_removed"] == 1
    assert result["retention_seconds"] == {
        "inbound_pressure_observations": 30 * 24 * 3600,
        "delivery_route_retry_bounds": ROUTE_RETRY_BOUNDS_RETENTION_SECONDS,
    }

    with closing(sqlite3.connect(str(db_path))) as conn:
        windows = {
            row[0]
            for row in conn.execute(
                "SELECT window_start FROM inbound_pressure_observations"
            ).fetchall()
        }
    # The sweep must not remove every row: the boundary window and the
    # recent aggregated window both survive.
    assert windows
    assert pressure_cutoff_window in windows
    assert all(window >= pressure_cutoff_window for window in windows)

    # Terminal bounds: only the recent generation survives; the
    # non-terminal generation keeps its bounds at any age.
    assert _remaining_bounds(db_path) == {
        "recent_terminal",
        "old_nonterminal",
    }

    with closing(sqlite3.connect(str(db_path))) as conn:
        counts_after = {
            table: conn.execute(sql).fetchone()[0]
            for table, sql in evidence_counts.items()
        }
    assert counts_after == counts_before


def test_sweep_refuses_unstamped_foreign_catalog(tmp_path: Path) -> None:
    """A foreign database with telemetry-shaped tables carries no MEDRE
    schema stamp: the sweep refuses it and changes no row."""
    db_path = tmp_path / "foreign.db"
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            "CREATE TABLE inbound_pressure_observations ("
            " window_start INTEGER NOT NULL, source TEXT NOT NULL,"
            " outcome TEXT NOT NULL, count INTEGER NOT NULL,"
            " first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,"
            " PRIMARY KEY (window_start, source, outcome))"
        )
        conn.execute(
            "INSERT INTO inbound_pressure_observations VALUES"
            " (1800000000, 'other-app', 'dropped', 7, 't', 't')"
        )
        conn.execute("CREATE TABLE delivery_route_retry_bounds (outbox_id TEXT)")
        conn.execute("INSERT INTO delivery_route_retry_bounds VALUES ('legacy')")
        conn.commit()

    with pytest.raises(TelemetrySweepError, match="no MEDRE schema stamp"):
        sweep_telemetry(str(db_path), now=datetime.now(timezone.utc))

    with closing(sqlite3.connect(str(db_path))) as conn:
        pressure_rows = conn.execute(
            "SELECT COUNT(*) FROM inbound_pressure_observations"
        ).fetchone()[0]
        bounds_rows = conn.execute(
            "SELECT COUNT(*) FROM delivery_route_retry_bounds"
        ).fetchone()[0]
    assert pressure_rows == 1
    assert bounds_rows == 1


def test_sweep_zero_on_stamped_catalog_without_telemetry_rows(
    tmp_path: Path,
) -> None:
    """A stamped MEDRE catalog without telemetry rows sweeps to zero, not
    an error."""

    async def _seed() -> Path:
        storage = SQLiteStorage(str(tmp_path / "minimal.db"))
        await storage.initialize()
        await storage.close()
        return tmp_path / "minimal.db"

    db_path = asyncio.run(_seed())
    result = sweep_telemetry(str(db_path), now=datetime.now(timezone.utc))
    assert result["pressure_rows_removed"] == 0
    assert result["route_retry_bounds_removed"] == 0


def test_sweep_removes_only_expired_pressure_rows(tmp_path: Path) -> None:
    """Repeated sweeps are idempotent and report zero after the first."""
    now = datetime.now(timezone.utc)

    async def _seed() -> None:
        storage = SQLiteStorage(str(tmp_path / "idem.db"))
        await storage.initialize()
        try:
            await storage.record_inbound_pressure(
                "radio",
                "timed_out",
                unix_seconds=int((now - timedelta(seconds=40 * 24 * 3600)).timestamp()),
            )
            await storage.record_inbound_pressure("radio", "timed_out")
        finally:
            await storage.close()

    asyncio.run(_seed())
    db_path = str(tmp_path / "idem.db")
    first = sweep_telemetry(db_path, now=now)
    assert first["pressure_rows_removed"] == 1
    second = sweep_telemetry(db_path, now=now)
    assert second["pressure_rows_removed"] == 0
    assert second["route_retry_bounds_removed"] == 0


# ---------------------------------------------------------------------------
# CLI surface
# ---------------------------------------------------------------------------


def test_cli_sweep_telemetry_requires_yes(tmp_path: Path) -> None:
    """`medre storage sweep-telemetry` without --yes exits with config
    error and removes nothing."""

    async def _seed() -> Path:
        storage = SQLiteStorage(str(tmp_path / "cli.db"))
        await storage.initialize()
        await storage.close()
        return tmp_path / "cli.db"

    db_path = asyncio.run(_seed())
    code, stdout, stderr = _run_cli_exit(
        "storage", "sweep-telemetry", "--storage-path", str(db_path)
    )
    assert code == EXIT_CONFIG
    assert "--yes" in stderr
    assert stdout == ""


def test_cli_sweep_telemetry_rejects_empty_storage_path() -> None:
    """An explicitly empty --storage-path is a usage error, not a silent
    fall back to the default database."""
    code, stdout, stderr = _run_cli_exit(
        "storage", "sweep-telemetry", "--storage-path", "", "--yes"
    )
    assert code == EXIT_CONFIG
    assert stdout == ""
    assert "must not be empty" in stderr


def test_cli_sweep_telemetry_reports_counts(tmp_path: Path) -> None:
    """`medre storage sweep-telemetry --yes` prints the content-free
    report."""
    now = datetime.now(timezone.utc)

    async def _seed() -> None:
        storage = SQLiteStorage(str(tmp_path / "cli2.db"))
        await storage.initialize()
        try:
            await storage.record_inbound_pressure(
                "radio",
                "overflow",
                unix_seconds=int((now - timedelta(seconds=40 * 24 * 3600)).timestamp()),
            )
        finally:
            await storage.close()

    asyncio.run(_seed())
    db_path = tmp_path / "cli2.db"
    _seed_delivery_state(db_path, now=now)
    code, stdout, stderr = _run_cli_exit(
        "storage", "sweep-telemetry", "--storage-path", str(db_path), "--yes"
    )
    assert code == 0, stderr
    report = json.loads(stdout)
    assert report["format"] == "medre-telemetry-sweep"
    assert report["pressure_rows_removed"] == 1
    assert report["route_retry_bounds_removed"] == 1
    assert _remaining_bounds(db_path) == {"recent_terminal", "old_nonterminal"}


def test_cli_sweep_telemetry_refuses_missing_db(tmp_path: Path) -> None:
    """`medre storage sweep-telemetry --yes` reports a missing database."""
    code, stdout, stderr = _run_cli_exit(
        "storage",
        "sweep-telemetry",
        "--storage-path",
        str(tmp_path / "missing.db"),
        "--yes",
    )
    assert code == EXIT_BUILD
    assert stdout == ""
    assert "existing sqlite database required" in stderr.lower()


def test_cli_sweep_telemetry_refuses_unstamped_sqlite_database(
    tmp_path: Path,
) -> None:
    """A valid SQLite database without a MEDRE schema stamp is refused
    untouched: being a SQLite file does not authorize telemetry removal."""
    foreign = tmp_path / "unrelated.sqlite"
    with closing(sqlite3.connect(str(foreign))) as conn:
        conn.execute("CREATE TABLE app_data (id INTEGER PRIMARY KEY, note TEXT)")
        conn.execute("INSERT INTO app_data (note) VALUES ('unrelated data')")
        conn.commit()

    code, stdout, stderr = _run_cli_exit(
        "storage", "sweep-telemetry", "--storage-path", str(foreign), "--yes"
    )
    assert code == EXIT_BUILD
    assert stdout == ""
    assert "no MEDRE schema stamp" in stderr
    with closing(sqlite3.connect(str(foreign))) as conn:
        rows = conn.execute("SELECT COUNT(*) FROM app_data").fetchone()[0]
    assert rows == 1


# ---------------------------------------------------------------------------
# Catalog gate, failure translation, and cutoff semantics
# ---------------------------------------------------------------------------


def test_sweep_refuses_unsupported_catalog_and_reset_still_accepts(
    tmp_path: Path,
) -> None:
    """An unsupported catalog is refused for the sweep even when it is
    stamped and recognizable: an extra delete trigger must never ride along
    inside the sweep's transaction. The broader ownership gate that
    explicit reset recovery uses still accepts the same catalog."""
    now = datetime.now(timezone.utc)

    async def _seed() -> Path:
        storage = SQLiteStorage(str(tmp_path / "trigger.db"))
        await storage.initialize()
        try:
            await storage.record_inbound_pressure(
                "radio",
                "rejected",
                unix_seconds=int((now - timedelta(days=40)).timestamp()),
            )
        finally:
            await storage.close()
        return tmp_path / "trigger.db"

    db_path = asyncio.run(_seed())
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            "CREATE TRIGGER pressure_delete_receipts AFTER DELETE ON"
            " inbound_pressure_observations BEGIN DELETE FROM delivery_receipts;"
            " END"
        )
        conn.commit()
        assessment = assess_catalog(conn, path=str(db_path))
        assert assessment.classification is CatalogCompatibility.UNSUPPORTED
        assert maintenance_mutation_refusal(assessment, conn) is None
        assert (
            maintenance_mutation_refusal(assessment, conn, allow_unsupported=False)
            == "unsupported"
        )

    with pytest.raises(TelemetrySweepError, match="recognized-upgrade"):
        sweep_telemetry(str(db_path), now=now)

    with closing(sqlite3.connect(str(db_path))) as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM inbound_pressure_observations"
        ).fetchone()[0]
    assert remaining == 1


def test_sweep_translates_lock_contention_and_rolls_back(tmp_path: Path) -> None:
    """A reader that blocks the commit on a rollback-journal database
    surfaces as the sweep's busy diagnostic, and no row is removed."""
    now = datetime.now(timezone.utc)

    async def _seed() -> Path:
        storage = SQLiteStorage(str(tmp_path / "busy.db"))
        await storage.initialize()
        try:
            await storage.record_inbound_pressure(
                "radio",
                "rejected",
                unix_seconds=int((now - timedelta(days=40)).timestamp()),
            )
        finally:
            await storage.close()
        return tmp_path / "busy.db"

    db_path = asyncio.run(_seed())
    with closing(sqlite3.connect(str(db_path))) as conn:
        # Verified backups use this journal mode, where a reader can allow
        # BEGIN IMMEDIATE and both deletes but block the commit.
        conn.execute("PRAGMA journal_mode=DELETE")

    reader = sqlite3.connect(str(db_path))
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM inbound_pressure_observations").fetchall()
        with pytest.raises(TelemetrySweepError, match="busy"):
            sweep_telemetry(str(db_path), now=now)
    finally:
        reader.rollback()
        reader.close()

    with closing(sqlite3.connect(str(db_path))) as conn:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM inbound_pressure_observations"
        ).fetchone()[0]
    assert remaining == 1


def test_sweep_reports_non_lock_sqlite_failure(tmp_path: Path) -> None:
    """A file that is not a database reports the underlying SQLite error
    instead of a misleading busy hint."""
    db_path = tmp_path / "garbage.db"
    db_path.write_bytes(b"this is not a sqlite database" * 8)

    with pytest.raises(TelemetrySweepError) as excinfo:
        sweep_telemetry(str(db_path), now=datetime.now(timezone.utc))

    message = str(excinfo.value)
    assert "not a database" in message
    assert "busy" not in message


def test_sweep_cutoffs_compare_instants_not_text(tmp_path: Path) -> None:
    """An offset-aware *now* and mixed admission-timestamp formats compare
    as instants: a 29-day-old generation is kept and 30-day-old ones are
    swept, where a text comparison against the +02:00 cutoff would delete
    the 29-day-old row."""
    now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone(timedelta(hours=2)))

    async def _seed() -> Path:
        storage = SQLiteStorage(str(tmp_path / "instants.db"))
        await storage.initialize()
        await storage.close()
        return tmp_path / "instants.db"

    db_path = asyncio.run(_seed())
    rows = {
        "inside_window": ("sent", "2026-11-11T11:00:00+00:00"),
        "outside_window": ("sent", "2026-11-11T09:00:00+00:00"),
        "other_format": ("dead_lettered", "2026-11-11 09:30:00"),
    }
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO canonical_events (event_id, event_kind, schema_version,"
            " timestamp, source_adapter, source_transport_id, created_at)"
            " VALUES ('evt', 'message.created', 1, 't', 'source', 'sender', 't')"
        )
        for outbox_id, (status, created_at) in rows.items():
            conn.execute(
                "INSERT INTO delivery_outbox (outbox_id, event_id,"
                " delivery_plan_id, target_adapter, status, created_at,"
                " updated_at) VALUES (?, 'evt', ?, 'radio', ?, ?, ?)",
                (outbox_id, f"plan-{outbox_id}", status, created_at, created_at),
            )
            conn.execute(
                "INSERT INTO delivery_route_retry_bounds (outbox_id,"
                " max_attempts, backoff_base, max_delay_seconds, jitter)"
                " VALUES (?, 3, 1.0, 30.0, 1)",
                (outbox_id,),
            )
        conn.commit()

    result = sweep_telemetry(str(db_path), now=now)

    assert result["route_retry_bounds_removed"] == 2
    assert _remaining_bounds(db_path) == {"inside_window"}


def test_pressure_cutoff_follows_the_pressure_constant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pressure cutoff comes from PRESSURE_RETENTION_SECONDS, so a
    diverging bounds constant cannot silently widen the pressure window."""
    now = datetime.now(timezone.utc)

    async def _seed() -> Path:
        storage = SQLiteStorage(str(tmp_path / "constants.db"))
        await storage.initialize()
        await storage.close()
        return tmp_path / "constants.db"

    db_path = asyncio.run(_seed())
    twenty_days = pressure_window_start(int((now - timedelta(days=20)).timestamp()))
    five_days = pressure_window_start(int((now - timedelta(days=5)).timestamp()))
    with closing(sqlite3.connect(str(db_path))) as conn:
        for window in (twenty_days, five_days):
            conn.execute(
                "INSERT INTO inbound_pressure_observations (window_start, source,"
                " outcome, count, first_seen_at, last_seen_at) VALUES"
                " (?, 'radio', 'rejected', 1, 't', 't')",
                (window,),
            )
        conn.commit()

    monkeypatch.setattr(
        telemetry_retention, "PRESSURE_RETENTION_SECONDS", 10 * 24 * 3600
    )
    result = sweep_telemetry(str(db_path), now=now)

    assert result["pressure_rows_removed"] == 1
    assert (
        result["retention_seconds"]["inbound_pressure_observations"] == 10 * 24 * 3600
    )
    assert result["pressure_cutoff_window_start"] == pressure_window_start(
        int((now - timedelta(seconds=10 * 24 * 3600)).timestamp())
    )
    with closing(sqlite3.connect(str(db_path))) as conn:
        remaining = {
            row[0]
            for row in conn.execute(
                "SELECT window_start FROM inbound_pressure_observations"
            ).fetchall()
        }
    assert remaining == {five_days}


def test_sweep_leaves_a_settled_generation_and_its_claim_untouched(
    tmp_path: Path,
) -> None:
    """A generation that settled while a reader still held its claim loses
    only its bounds: the sweep never rewrites the outbox row, so a swept
    generation cannot authorize a send."""
    now = datetime.now(timezone.utc)

    async def _seed() -> Path:
        storage = SQLiteStorage(str(tmp_path / "claim.db"))
        await storage.initialize()
        await storage.close()
        return tmp_path / "claim.db"

    db_path = asyncio.run(_seed())
    _seed_delivery_state(db_path, now=now)
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            "UPDATE delivery_outbox SET worker_id = 'retry-worker',"
            " locked_at = created_at, lease_until = created_at"
            " WHERE outbox_id = 'old_terminal'"
        )
        conn.commit()

    result = sweep_telemetry(str(db_path), now=now)
    assert result["route_retry_bounds_removed"] == 1

    with closing(sqlite3.connect(str(db_path))) as conn:
        row = conn.execute(
            "SELECT status, worker_id, locked_at, lease_until FROM delivery_outbox"
            " WHERE outbox_id = 'old_terminal'"
        ).fetchone()
        created_at = conn.execute(
            "SELECT created_at FROM delivery_outbox WHERE outbox_id = 'old_terminal'"
        ).fetchone()[0]
    assert row == ("sent", "retry-worker", created_at, created_at)
    assert "old_terminal" not in _remaining_bounds(db_path)

    async def _reserve_attempt() -> int | None:
        storage = SQLiteStorage(str(db_path))
        await storage.initialize()
        try:
            return await storage.reserve_outbox_attempt(
                "old_terminal", "retry-worker", 1
            )
        finally:
            await storage.close()

    # The settled generation refuses the stale claim's attempt reservation
    # even with its bounds gone: a swept generation cannot authorize a send.
    assert asyncio.run(_reserve_attempt()) is None


async def test_pressure_write_survives_a_failed_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retention is best-effort: a failed sweep costs no observation, and
    the unchanged marker makes the next write retry it."""
    storage = await _open_storage(tmp_path)
    calls: list[int] = []

    async def _failing_sweep(now_seconds: int) -> None:
        calls.append(now_seconds)
        raise StorageError("Database write failed: database is locked")

    monkeypatch.setattr(storage, "_sweep_expired_pressure_windows", _failing_sweep)
    try:
        await storage.record_inbound_pressure("a", "rejected")
        rows = await storage.list_inbound_pressure_observations()
        assert [r["outcome"] for r in rows] == ["rejected"]

        await storage.record_inbound_pressure("a", "deferred")
        rows = await storage.list_inbound_pressure_observations()
        assert {r["outcome"] for r in rows} == {"rejected", "deferred"}
        assert len(calls) == 2
    finally:
        await storage.close()
