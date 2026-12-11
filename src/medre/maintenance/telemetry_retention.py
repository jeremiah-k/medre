"""Bounded retention sweeps for append-only telemetry tables.

Two tables grow under normal operation and hold operational telemetry
rather than delivery evidence:

- ``inbound_pressure_observations`` aggregates one row per (60 s window,
  source, outcome).  The storage write path already sweeps windows older
  than its documented retention (``PRESSURE_RETENTION_SECONDS``); this
  module applies the same bound to stores that receive no new pressure
  writes.
- ``delivery_route_retry_bounds`` stores one content-free admission-time
  retry-policy fact per outbox generation.  The one production reader of
  those bounds is post-erasure reconciliation, which runs on rows the
  retry worker has claimed, and replay allocates fresh bounds for new
  generations, so rows whose generation reached a terminal status are
  never read again once their admission is older than
  ``ROUTE_RETRY_BOUNDS_RETENTION_SECONDS``; those rows are removed here.

Nothing else is deleted.  Receipts, delivery observations, outbox rows,
native references, canonical events, and the bounds of non-terminal
generations are delivery evidence or live policy facts and are never
touched by a sweep.

The sweep classifies the catalog before deleting and sweeps only a current
catalog or a recognized additive predecessor: a database without a MEDRE
schema stamp, without MEDRE's recognizable authority tables, or carrying an
otherwise unsupported catalog is refused without changing any row.  Storage
reset keeps the broader ownership gate because it is an explicit destructive
recovery; the sweep's narrower gate keeps an unsupported catalog's
unexpected objects out of this transaction.

Every sweep statement runs inside one ``BEGIN IMMEDIATE`` transaction, so
it serializes with any running MEDRE writer exactly the way runtime writes
do; running the sweep against a live store is safe.  SQLite failures
surface as :class:`TelemetrySweepError`: lock contention keeps its retry
hint and every other failure reports the underlying error.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from medre.core.storage.sqlite._pressure import (
    PRESSURE_RETENTION_SECONDS,
    pressure_window_start,
)
from medre.core.storage.sqlite.catalog_assessment import (
    assess_catalog,
    maintenance_mutation_refusal,
)

__all__ = [
    "ROUTE_RETRY_BOUNDS_RETENTION_SECONDS",
    "TELEMETRY_SWEEP_FORMAT",
    "TelemetrySweepError",
    "sweep_telemetry",
]

#: Retention window for terminal-generation route retry bounds, in
#: seconds.  Bounds of non-terminal generations are live policy facts for
#: reconciliation and are never swept regardless of age.
ROUTE_RETRY_BOUNDS_RETENTION_SECONDS: int = 30 * 24 * 3600

#: Report format token emitted by :func:`sweep_telemetry`.
TELEMETRY_SWEEP_FORMAT = "medre-telemetry-sweep"


class TelemetrySweepError(RuntimeError):
    """Raised when a retention sweep cannot run against the store."""


def _sweep_failure(exc: sqlite3.Error) -> TelemetrySweepError:
    """Translate a SQLite failure into the sweep's operator-facing error.

    Lock contention is the expected online failure and keeps its retry
    hint.  Every other SQLite failure — a read-only file, a permission
    error, corrupt pages — reports the original error instead of a
    misleading busy hint.  The primary result code is compared, so an
    extended code such as ``SQLITE_BUSY_RECOVERY`` still classifies as
    busy.
    """
    code = getattr(exc, "sqlite_errorcode", None)
    primary = None if code is None else code & 0xFF
    if primary in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
        return TelemetrySweepError(
            "telemetry sweep could not complete because the database is"
            " busy: retry when the writer is idle"
        )
    return TelemetrySweepError(f"telemetry sweep failed: {exc}")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _sweep_inbound_pressure(
    conn: sqlite3.Connection, *, cutoff_window_start: int
) -> int:
    """Remove pressure windows older than the aligned cutoff; return count.

    Predecessor catalogs without the table report zero rows.
    """
    if not _table_exists(conn, "inbound_pressure_observations"):
        return 0
    cursor = conn.execute(
        "DELETE FROM inbound_pressure_observations WHERE window_start < ?",
        (cutoff_window_start,),
    )
    return cursor.rowcount


def _sweep_route_retry_bounds(
    conn: sqlite3.Connection, *, cutoff_created_at: str
) -> int:
    """Remove bounds of terminal generations admitted before the cutoff.

    Predecessor catalogs without the table report zero rows.  The inner
    select scans the outbox by status and admission time; the sweep is an
    operator maintenance action, not a hot path.  The statement is a
    literal: the terminal-status vocabulary is the DDL's own CHECK
    vocabulary, and only the cutoff is bound.

    ``datetime()`` on both sides compares instants rather than text, so an
    admission timestamp written with another offset or without fractional
    seconds cannot shift the window.  It truncates to whole seconds, which
    keeps a row admitted inside the cutoff's own second, and an unparsable
    timestamp compares as NULL and is kept.
    """
    if not _table_exists(conn, "delivery_route_retry_bounds"):
        return 0
    cursor = conn.execute(
        "DELETE FROM delivery_route_retry_bounds WHERE outbox_id IN ("
        "SELECT outbox_id FROM delivery_outbox "
        "WHERE status IN ('sent', 'dead_lettered', 'cancelled', 'abandoned') "
        "AND datetime(created_at) < datetime(?))",
        (cutoff_created_at,),
    )
    return cursor.rowcount


def sweep_telemetry(db_path: str, *, now: datetime) -> dict[str, Any]:
    """Run both telemetry retention sweeps and return a content-free report.

    Both tables' removals commit in one ``BEGIN IMMEDIATE`` transaction,
    serializing with any concurrent MEDRE writer the same way runtime
    writes do; the whole sweep is atomic.  The catalog ownership check
    runs on the same locked snapshot before the first delete, and only
    current and recognized-upgrade catalogs qualify: a foreign, unstamped,
    unrecognized or otherwise unsupported database is refused with its rows
    unchanged, so an unsupported catalog's unexpected objects can never
    delete delivery evidence inside this transaction.  The report carries
    only counters, the retention window, and the cutoffs — never
    identifiers or content.
    """
    # Cutoffs are UTC instants; a naive *now* is read as local time, the
    # way ``datetime.timestamp()`` reads it.
    now_utc = now.astimezone(timezone.utc)
    bounds_cutoff = now_utc - timedelta(seconds=ROUTE_RETRY_BOUNDS_RETENTION_SECONDS)
    pressure_cutoff_window = pressure_window_start(
        int((now_utc - timedelta(seconds=PRESSURE_RETENTION_SECONDS)).timestamp())
    )
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    except sqlite3.Error as exc:
        raise _sweep_failure(exc) from exc
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise _sweep_failure(exc) from exc
        try:
            assessment = assess_catalog(conn, path=str(db_path))
            refusal = maintenance_mutation_refusal(
                assessment, conn, allow_unsupported=False
            )
            if refusal == "unavailable":
                raise TelemetrySweepError(
                    "telemetry sweep could not assess the catalog:"
                    f" {assessment.detail}"
                )
            if refusal == "unstamped":
                raise TelemetrySweepError(
                    "database carries no MEDRE schema stamp; refusing the"
                    " telemetry sweep"
                )
            if refusal == "unrecognized":
                raise TelemetrySweepError(
                    "unrecognized MEDRE catalog; refusing the telemetry sweep"
                )
            if refusal == "unsupported":
                raise TelemetrySweepError(
                    "catalog is not a current or recognized-upgrade MEDRE"
                    f" catalog ({assessment.classification}); refusing the"
                    " telemetry sweep"
                )
            pressure_removed = _sweep_inbound_pressure(
                conn, cutoff_window_start=pressure_cutoff_window
            )
            bounds_removed = _sweep_route_retry_bounds(
                conn, cutoff_created_at=bounds_cutoff.isoformat()
            )
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    except sqlite3.Error as exc:
        raise _sweep_failure(exc) from exc
    finally:
        conn.close()
    return {
        "format": TELEMETRY_SWEEP_FORMAT,
        "version": 1,
        "retention_seconds": {
            "inbound_pressure_observations": PRESSURE_RETENTION_SECONDS,
            "delivery_route_retry_bounds": ROUTE_RETRY_BOUNDS_RETENTION_SECONDS,
        },
        "pressure_cutoff_window_start": pressure_cutoff_window,
        "bounds_cutoff": bounds_cutoff.isoformat(),
        "pressure_rows_removed": pressure_removed,
        "route_retry_bounds_removed": bounds_removed,
    }
