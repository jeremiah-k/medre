"""Storage CLI commands: inspection, retention control, collection, and reset.

``medre storage status``              — read-only catalog compatibility assessment.
``medre storage backup DESTINATION``  — verified online SQLite snapshot.
``medre storage sweep-telemetry``     — bounded retention sweep for telemetry tables.
``medre storage retention status``    — read-only retention policy status.
``medre storage retention activate``  — open a new relay-only activation epoch.
``medre storage reset``               — destructive reset with optional backup.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from medre.core.storage.content_retention import (
    RETENTION_DEFAULT_INTERVAL,
    retention_epoch_grace_seconds,
    retention_epoch_observation_age_seconds,
)
from medre.core.storage.sqlite.catalog_assessment import (
    CatalogAssessment,
    CatalogCompatibility,
    assess_catalog,
    assess_storage_catalog,
)

from .exit_codes import EXIT_BUILD, EXIT_CONFIG

if TYPE_CHECKING:
    from medre.core.storage.content_retention import RetentionEpoch

_SQLITE_MAGIC = b"SQLite format 3\x00"

# Path-free refusal for the retention status output boundary. It never leaks
# the storage path and it states that the command changed no files.
_RETENTION_REFUSAL = (
    "Retention status unavailable: storage is incomplete or unreadable; "
    "no files changed."
)

# The configured retention interval is not stored in the database, so the
# heartbeat freshness observation assumes the policy's default interval
# and applies the worker's
# documented freshness rule max(3600, 10 * interval_seconds) seconds. The
# assumption is reported alongside the observation instead of being hidden.
_HEARTBEAT_ASSUMED_INTERVAL_SECONDS = RETENTION_DEFAULT_INTERVAL

_PREVIEW_ROLLUP_KEYS = (
    "epoch",
    "status",
    "events_examined",
    "eligible",
    "blocked",
    "empty",
    "already_collected",
    "inconsistent",
    "has_more",
    "retention_authorized",
    "deletion_authorized",
    "physical_erasure_claimed",
    "unmeasured",
)


def _has_sqlite_header(storage_path: str) -> bool:
    """Require an existing SQLite header before a command may open writable."""
    try:
        with open(storage_path, "rb") as source:
            return source.read(16) == _SQLITE_MAGIC
    except OSError:
        return False


def _heartbeat_observation(
    epoch: RetentionEpoch | None,
) -> tuple[str, bool | None, int]:
    """Compute the honest heartbeat freshness observation for one epoch.

    Returns ``(observation, stale, grace_seconds)``. ``stale`` is ``None``
    exactly when the observation is ``unknown``: no epoch is active (no
    worker heartbeat is expected), or the durable timestamps cannot be
    parsed, or the heartbeat timestamp is not timezone aware. Freshness is
    measured against the documented grace window computed from the stated
    default-interval assumption — never fabricated from a configured value
    the storage layer does not hold.
    """
    grace_seconds = retention_epoch_grace_seconds(_HEARTBEAT_ASSUMED_INTERVAL_SECONDS)
    if epoch is None:
        return "unknown", None, grace_seconds
    age_seconds = retention_epoch_observation_age_seconds(
        epoch, datetime.now(timezone.utc)
    )
    if age_seconds is None:
        return "unknown", None, grace_seconds
    if age_seconds <= grace_seconds:
        return "fresh", False, grace_seconds
    return "stale", True, grace_seconds


#: Operator-facing verdict token per classification. ``HEALTHY`` is printed
#: only for an exact current catalog: a database the startup openers would
#: refuse can never receive an unqualified healthy verdict.
_STATUS_TOKENS = {
    CatalogCompatibility.CURRENT: "HEALTHY",
    CatalogCompatibility.SUPPORTED_UPGRADE: "SUPPORTED UPGRADE",
    CatalogCompatibility.UNSUPPORTED: "UNSUPPORTED",
    CatalogCompatibility.EMPTY_NEW: "EMPTY",
    CatalogCompatibility.UNAVAILABLE: "UNAVAILABLE",
}

#: Operator guidance per classification, printed after the verdict token.
_STATUS_GUIDANCE = {
    CatalogCompatibility.CURRENT: "",
    CatalogCompatibility.SUPPORTED_UPGRADE: (
        " — recognized additive predecessor; a guarded writable migration"
        " is available. Stop other database users and perform one normal"
        " writable MEDRE startup; read-only inspection cannot apply it."
    ),
    CatalogCompatibility.UNSUPPORTED: (
        " — the catalog matches neither the current schema nor a recognized"
        " predecessor; preserve the database and make an explicit recovery"
        " or reset decision."
    ),
    CatalogCompatibility.EMPTY_NEW: (
        " — no schema objects present; a writable MEDRE startup creates the"
        " current schema as new state."
    ),
    CatalogCompatibility.UNAVAILABLE: (
        " — the assessment could not read the database; no compatibility"
        " conclusion was reached."
    ),
}


def _print_catalog_assessment(
    resolved: Path, assessment: CatalogAssessment, expected_version: int
) -> None:
    """Print one completed catalog assessment as the status report."""
    print(f"Storage: {resolved}")
    print(
        f"Schema version: {assessment.stored_version} "
        f"(expected: {expected_version})"
    )
    print(f"Catalog: {assessment.classification.value}")
    if assessment.detail:
        print(f"Diagnostic: {assessment.detail}")
    print()
    print(
        f"Status: {_STATUS_TOKENS[assessment.classification]}"
        f"{_STATUS_GUIDANCE[assessment.classification]}"
    )


async def _storage_status(storage_path: str) -> None:
    """Report the exact storage catalog compatibility assessment.

    Runs the shared read-only assessment — the same exact catalog validator
    and predecessor authority the writable and read-only startup openers
    apply — over one consistent read snapshot, and reports one verdict:
    current, supported upgrade, unsupported, empty/new, or unavailable.

    A completed assessment describes catalog compatibility only. It does
    not prove writable access, database integrity, remote availability, or
    any behavior under concurrent changes; ``unavailable`` means the
    assessment itself could not read the database. No schema or application
    data is written; SQLite may create or update WAL bookkeeping sidecars.
    """
    from medre.core.storage.sqlite.schema import _EXPECTED_SCHEMA_VERSION

    resolved = Path(storage_path).resolve()
    if not resolved.exists():
        print(f"Error: file not found: {resolved}", file=sys.stderr)
        sys.exit(EXIT_BUILD)

    try:
        assessment = assess_storage_catalog(str(resolved))
    except Exception as exc:
        print(f"Storage error: {exc}", file=sys.stderr)
        sys.exit(EXIT_BUILD)

    _print_catalog_assessment(resolved, assessment, _EXPECTED_SCHEMA_VERSION)
    if assessment.classification is CatalogCompatibility.UNAVAILABLE:
        sys.exit(EXIT_BUILD)


def _storage_backup(storage_path: str, destination: str) -> None:
    """Create a verified SQLite backup of the core database at *destination*.

    The maintenance module's copy runs through SQLite's backup API: the
    result contains committed WAL content at a consistent point in the
    copy, is a standalone rollback-journal database, and passes integrity
    checks before publication. An existing destination is never
    overwritten. This is a database-consistent backup of the core database
    only — not a stopped-installation snapshot; native identities,
    credentials, and transport-owned stores need the stopped-state capture
    workflow. Reading a WAL-mode source can create its `-shm` and `-wal`
    sidecars next to the source; the command never deletes source sidecars.
    """
    from medre.maintenance.online_backup import OnlineBackupError, create_online_backup

    resolved = Path(storage_path).resolve()
    if not resolved.exists():
        print(f"Error: file not found: {resolved}", file=sys.stderr)
        sys.exit(EXIT_BUILD)
    try:
        backup_path = create_online_backup(resolved, destination)
    except OnlineBackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(EXIT_BUILD)
    print(f"Backup: {backup_path}")
    print("Integrity: ok")


async def _storage_reset(
    storage_path: str, *, backup: bool, stopped: bool, yes: bool
) -> None:
    """Delete the storage database file, optionally creating a backup first.

    Refuses to proceed without the ``--yes`` confirmation flag and without
    the ``--stopped`` operator assertion — the operator's exclusion premise
    that MEDRE and every other database user are stopped. The command
    cannot verify that premise: the write reservation it takes before
    touching any file catches a writer that holds the lock at that moment,
    and on POSIX is held across deletion of the original file set. It
    cannot establish that idle or read-only users have stopped, and on Windows it is released immediately before the unlink
    because that host cannot delete open files. Validates the SQLite
    header and the catalog assessment before deletion: an unrelated SQLite
    database without a MEDRE schema stamp or recognizable MEDRE catalog
    is refused; an incompatible but identifiable MEDRE catalog remains
    the reset's recovery target. With
    ``--backup`` the pre-deletion copy is a verified online SQLite snapshot
    containing committed WAL content — a database-consistent backup, not a
    stopped-installation snapshot — not a raw file copy.
    """
    import sqlite3

    if not yes:
        print(
            "Error: destructive operation requires --yes to confirm.",
            file=sys.stderr,
        )
        sys.exit(EXIT_CONFIG)
    if not stopped:
        print(
            "Error: storage reset requires --stopped to assert that MEDRE and"
            " every other database user are stopped. Stop the runtime first,"
            " then run the reset again; run `medre storage backup` first if"
            " you want to preserve state.",
            file=sys.stderr,
        )
        sys.exit(EXIT_CONFIG)

    resolved = Path(storage_path).resolve()
    if not resolved.exists():
        print(f"Error: file not found: {resolved}", file=sys.stderr)
        sys.exit(EXIT_BUILD)

    # Validate SQLite magic bytes before touching the file.
    try:
        with open(resolved, "rb") as f:
            header = f.read(16)
    except OSError as exc:
        print(f"Error: cannot read {resolved}: {exc}", file=sys.stderr)
        sys.exit(EXIT_BUILD)

    if header[:16] != _SQLITE_MAGIC:
        print(
            f"Error: {resolved} does not appear to contain SQLite magic bytes. "
            f"Refusing to delete a non-database file.",
            file=sys.stderr,
        )
        sys.exit(EXIT_BUILD)

    # Reserve the writer lock without waiting, the way the stopped-state
    # snapshot capture does. Failure means a concurrent writer holds the
    # write reservation: deleting the files underneath it would send its
    # committed writes into unlinked inodes.
    try:
        guard = sqlite3.connect(
            f"{resolved.as_uri()}?mode=rw", uri=True, timeout=0, isolation_level=None
        )
    except sqlite3.Error as exc:
        print(f"Storage error: {exc}", file=sys.stderr)
        sys.exit(EXIT_BUILD)
    try:
        guard.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        guard.close()
        print(
            f"Error: database is in use by another writer: {resolved}. Stop"
            " MEDRE and every other process using this database, then run the"
            " reset again. To preserve state, run `medre storage backup`"
            " first.",
            file=sys.stderr,
        )
        sys.exit(EXIT_BUILD)
    except sqlite3.Error as exc:
        guard.close()
        print(f"Storage error: {exc}", file=sys.stderr)
        sys.exit(EXIT_BUILD)

    # Backup (if requested), then delete the original database file set
    # while the reservation is held. This does not prevent another process
    # creating a new database pathname. Windows cannot unlink a file another handle
    # keeps open, so there the reservation is released immediately before
    # deletion; the --stopped assertion and the refusal check above carry
    # the safety contract on that host.
    release_guard_before_deletion = os.name == "nt"
    guard_released = False

    def _release_guard() -> None:
        nonlocal guard_released
        if guard_released:
            return
        guard_released = True
        try:
            guard.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        guard.close()

    try:
        try:
            # Inspect the same catalog snapshot protected by the writer
            # reservation, not a separate connection that could go stale.
            assessment = assess_catalog(guard, path=str(resolved))
            if assessment.classification is CatalogCompatibility.UNAVAILABLE:
                raise OSError("storage assessment unavailable; refusing deletion")
            if assessment.classification not in {
                CatalogCompatibility.CURRENT,
                CatalogCompatibility.SUPPORTED_UPGRADE,
            }:
                if assessment.stored_version is None:
                    raise OSError(
                        "database carries no MEDRE schema stamp; refusing deletion"
                    )

                # A stamp by itself is not sufficient for an unknown catalog.
                # Recognize the canonical and delivery authority tables before
                # permitting an explicit destructive recovery operation.
                def columns(table: str) -> set[str]:
                    return {
                        str(row[1])
                        for row in guard.execute(f"PRAGMA table_info({table})")
                    }

                if not {"event_id", "event_kind", "source_adapter"} <= columns(
                    "canonical_events"
                ) or not any(
                    {"event_id", "target_adapter"} <= columns(table)
                    for table in ("delivery_receipts", "delivery_outbox")
                ):
                    raise OSError(
                        "unrecognized MEDRE catalog; preserve the database and inspect it before manual recovery"
                    )
            if backup:
                from medre.maintenance.online_backup import (
                    OnlineBackupError,
                    create_online_backup,
                )

                ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
                backup_path = resolved.with_suffix(f".bak-{ts}.db")
                try:
                    create_online_backup(resolved, backup_path)
                except OnlineBackupError as exc:
                    print(f"Error: {exc}", file=sys.stderr)
                    sys.exit(EXIT_BUILD)
                print(f"Backup: {backup_path}")
                print("Integrity: ok")

            if release_guard_before_deletion:
                _release_guard()
            os.remove(resolved)
            print(f"Deleted: {resolved}")
            sidecar_failures: list[str] = []
            for suffix in ("-wal", "-shm", "-journal"):
                sidecar = resolved.with_name(resolved.name + suffix)
                if sidecar.exists() or sidecar.is_symlink():
                    try:
                        sidecar.unlink()
                        print(f"Deleted: {sidecar}")
                    except OSError as exc:
                        sidecar_failures.append(f"{sidecar.name}: {exc}")
            if sidecar_failures:
                # The database file is already gone: report the partial
                # outcome and where the recovery copy is instead of letting
                # a generic error imply nothing happened.
                print(
                    "Storage reset incomplete: the database was deleted but"
                    " sidecar deletion failed; the stale sidecars remain on"
                    " disk and can be removed once their holders exit.",
                    file=sys.stderr,
                )
                for failure in sidecar_failures:
                    print(f"Error: {failure}", file=sys.stderr)
                if backup:
                    print(f"Recovery copy: {backup_path}", file=sys.stderr)
                sys.exit(EXIT_BUILD)
            print("Storage reset complete.")
        except PermissionError:
            print(
                f"Error: permission denied accessing {resolved}. "
                "Another process may still hold the database open, or the "
                "filesystem permissions deny access.",
                file=sys.stderr,
            )
            if backup:
                print(f"Recovery copy: {backup_path}", file=sys.stderr)
            sys.exit(EXIT_BUILD)
        except OSError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(EXIT_BUILD)
    finally:
        _release_guard()


def _storage_sweep_telemetry(storage_path: str, *, yes: bool) -> None:
    """Remove telemetry rows older than the documented retention window.

    The maintenance sweep deletes expired pressure windows and the retry
    bounds of terminal outbox generations in transactions that serialize
    with any running writer. Delivery evidence is never a sweep target.
    """
    from medre.maintenance.telemetry_retention import (
        TelemetrySweepError,
        sweep_telemetry,
    )

    from .json import to_json

    if not yes:
        print(
            "Error: telemetry removal requires --yes to confirm.",
            file=sys.stderr,
        )
        sys.exit(EXIT_CONFIG)
    if not Path(storage_path).is_file():
        print("Error: existing SQLite database required", file=sys.stderr)
        sys.exit(EXIT_BUILD)
    if not _has_sqlite_header(storage_path):
        print("Error: existing SQLite database required", file=sys.stderr)
        sys.exit(EXIT_BUILD)
    try:
        result = sweep_telemetry(storage_path, now=datetime.now(timezone.utc))
    except TelemetrySweepError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(EXIT_BUILD)
    print(to_json(result))


async def _storage_collect(
    storage_path: str,
    *,
    mode: str = "retain",
    limit: int = 25,
    after: str | None = None,
    apply: bool = False,
    yes: bool = False,
) -> None:
    """Run an explicit, bounded content policy batch without a scheduler.

    Dry runs use a strict read-only SQLite handle. Apply requires two
    independent declarations and rechecks each event inside its mutation
    transaction, never authorizing from preview output.
    """
    from medre.core.storage.backend import StorageError
    from medre.core.storage.content import (
        UNMEASURED_CONTENT_SCOPES as COLLECTION_UNMEASURED_SCOPES,
    )
    from medre.core.storage.sqlite.storage import SQLiteStorage

    from .json import to_json
    from .storage_helpers import _open_readonly_storage

    if mode not in {"retain", "relay-only"} or not 1 <= limit <= 100:
        print("Error: choose a valid mode and limit 1–100", file=sys.stderr)
        raise SystemExit(EXIT_CONFIG)
    if after is not None and not after:
        print("Error: --after needs a nonempty event ID", file=sys.stderr)
        raise SystemExit(EXIT_CONFIG)
    if apply and (mode != "relay-only" or not yes):
        print(
            "Error: --apply requires --mode relay-only and --yes; "
            "stop running bridges before applying collection",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CONFIG)
    if yes and not apply:
        print("Error: --yes requires --apply", file=sys.stderr)
        raise SystemExit(EXIT_CONFIG)
    if not Path(storage_path).is_file():
        print("Error: existing SQLite database required", file=sys.stderr)
        raise SystemExit(EXIT_BUILD)
    if apply:
        if not _has_sqlite_header(storage_path):
            print("Error: existing SQLite database required", file=sys.stderr)
            raise SystemExit(EXIT_BUILD)
        storage = SQLiteStorage(storage_path)
        try:
            await storage.initialize()
        except Exception as exc:
            print(f"Storage error: {exc}", file=sys.stderr)
            raise SystemExit(EXIT_BUILD) from None
    else:
        storage = await _open_readonly_storage(storage_path)
    try:
        event_ids = await storage.list_event_ids_page(after_event_id=after, limit=limit)
        reports: list[dict[str, Any]] = []
        for event_id in event_ids:
            if mode == "retain":
                reports.append({"event_id": event_id, "status": "retained_by_policy"})
            else:
                try:
                    reports.append(
                        await storage.collect_event_content(event_id, dry_run=not apply)
                    )
                except (StorageError, ValueError):
                    # Previous events may already be committed. Report the
                    # failure without exposing storage errors or losing progress.
                    reports.append({"event_id": event_id, "status": "refused"})
        result = {
            "format": "medre-content-collection-batch",
            "version": 1,
            "mode": mode,
            "dry_run": not apply,
            "events_examined": len(event_ids),
            "events_refused": sum(r["status"] == "refused" for r in reports),
            "limit": limit,
            "next_after": event_ids[-1] if event_ids else None,
            "rows_removed": sum(r.get("rows_removed", 0) for r in reports),
            "logical_bytes_removed": sum(
                r.get("logical_bytes_removed", 0) for r in reports
            ),
            "physical_erasure_claimed": False,
            "unmeasured": list(COLLECTION_UNMEASURED_SCOPES),
            "results": reports,
        }
        print(to_json(result))
    except (StorageError, ValueError):
        print(
            "Collection refused: storage state is not safe to assess", file=sys.stderr
        )
        raise SystemExit(EXIT_BUILD) from None
    finally:
        await storage.close()


async def _storage_retention_status(storage_path: str) -> None:
    """Report aggregate retention policy status through a read-only store.

    Emits metadata only: the latest activation epoch (or an explicit
    ``no_active_epoch`` status), the heartbeat freshness observation with
    its stated default-interval assumption, the collected-receipt count,
    and the bounded preview's outcome counts. No message text, no event
    identifiers, and no native identifiers ever appear in the report.
    Unreadable or incomplete storage fails closed without naming a path.
    """
    from medre.core.storage.backend import StorageError
    from medre.core.storage.content_retention import COLLECTION_UNMEASURED_SCOPES

    from .json import to_json
    from .storage_helpers import _open_readonly_storage

    if not Path(storage_path).is_file():
        print("Error: existing SQLite database required", file=sys.stderr)
        raise SystemExit(EXIT_BUILD)
    storage = await _open_readonly_storage(
        storage_path, refusal=(_RETENTION_REFUSAL, EXIT_CONFIG)
    )
    try:
        epoch, collected_events, preview = await storage.read_content_retention_status()
    except (StorageError, ValueError):
        print(_RETENTION_REFUSAL, file=sys.stderr)
        raise SystemExit(EXIT_CONFIG) from None
    finally:
        await storage.close()

    observation, stale, grace_seconds = _heartbeat_observation(epoch)
    if epoch is None:
        policy: dict[str, Any] = {"status": "no_active_epoch"}
    else:
        policy = {
            "epoch": epoch.epoch,
            "mode": epoch.mode,
            "activated_at": epoch.activated_at,
            "admission_watermark": epoch.admission_watermark,
            "last_observed_active_at": epoch.last_observed_active_at,
            "activated_by": epoch.activated_by,
        }
    # The embedded preview rollup drops the preview's ``next_after``
    # continuation cursor: this report carries no event identifiers.
    preview_rollup = {
        key: preview[key] for key in _PREVIEW_ROLLUP_KEYS if key in preview
    }
    result: dict[str, Any] = {
        "format": "medre-content-retention-status",
        "version": 1,
        "scope": "core_sqlite",
        "policy": policy,
        "heartbeat_observation": observation,
        "heartbeat_stale": stale,
        "heartbeat_grace_seconds": grace_seconds,
        "heartbeat_assumed_interval_seconds": _HEARTBEAT_ASSUMED_INTERVAL_SECONDS,
        "collected_events": collected_events,
        "preview": preview_rollup,
        "retention_authorized": False,
        "deletion_authorized": False,
        "physical_erasure_claimed": False,
        "unmeasured": list(COLLECTION_UNMEASURED_SCOPES),
    }
    print(to_json(result))


async def _storage_retention_activate(storage_path: str, *, yes: bool) -> None:
    """Open a new operator retention epoch; the explicit re/activation path.

    Records one immutable ``content_retention_epochs`` row whose admission
    watermark is the current admission high-water observed inside a single
    ``BEGIN IMMEDIATE`` transaction, so pre-activation history is never
    swept and a live database is safe: a running worker observes the new
    epoch on its next sweep. ``medre storage collect --apply`` remains the
    stopped-storage maintenance path.
    """
    from medre.core.storage.backend import StorageError
    from medre.core.storage.sqlite.storage import SQLiteStorage

    from .json import to_json

    if not yes:
        print("Error: retention activation requires --yes to confirm.", file=sys.stderr)
        raise SystemExit(EXIT_CONFIG)
    if not Path(storage_path).is_file():
        print("Error: existing SQLite database required", file=sys.stderr)
        raise SystemExit(EXIT_BUILD)
    if not _has_sqlite_header(storage_path):
        print("Error: existing SQLite database required", file=sys.stderr)
        raise SystemExit(EXIT_BUILD)
    storage = SQLiteStorage(storage_path)
    try:
        await storage.initialize()
    except Exception as exc:
        print(f"Storage error: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_BUILD) from None
    try:
        epoch = await storage.open_retention_epoch(
            activated_by="operator", now=datetime.now(timezone.utc)
        )
    except (StorageError, ValueError):
        print(
            "Retention activation refused: storage state is not safe to activate",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_BUILD) from None
    finally:
        await storage.close()
    result = {
        "format": "medre-content-retention-activation",
        "version": 1,
        "epoch": epoch.epoch,
        "mode": epoch.mode,
        "activated_at": epoch.activated_at,
        "admission_watermark": epoch.admission_watermark,
        "activated_by": epoch.activated_by,
        "physical_erasure_claimed": False,
    }
    print(to_json(result))
