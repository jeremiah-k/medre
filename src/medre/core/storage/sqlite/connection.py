"""Standalone synchronous I/O functions for SQLite storage.

These functions are dispatched through
:class:`~medre.core.storage.sqlite.storage.SQLiteStorage`'s private
``ThreadPoolExecutor`` via ``loop.run_in_executor``.  Each function is
pure with respect to the connection — no instance state is accessed.

Internal authority:
  - sync_open / sync_open_readonly / sync_close: connection lifecycle.
  - sync_create_indexes: infrastructure (DDL).
  - sync_write / sync_write_batch: **internal write primitives** — all
    domain authority is enforced by the calling mixin methods, not here.
  - sync_finalize_deferred_handoff: guarded cross-table transaction primitive.
  - sync_read_one / sync_read_all: **internal read primitives**.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from medre.core.ingress.types import AttachmentAdmissionFact
from medre.core.storage.backend import (
    ContentCeilingMismatchError,
    DuplicateEventError,
    PreReleaseSchemaMismatchError,
    StorageInitializationError,
)
from medre.core.storage.sqlite._content_identity import (
    CEILING_CLOCK_AT_EXECUTION,
    ceiling_read_time,
)
from medre.core.storage.sqlite.ingress_sql import (
    CLAIM_INGRESS_SELECT,
    CLAIM_INGRESS_UPDATE,
    INSERT_INGRESS_WORK,
    SELECT_CANONICAL_EVENT_ID,
    SELECT_NATIVE_EVENT_ID,
    claimed_ingress_row,
)
from medre.core.storage.sqlite.schema import _EXPECTED_SCHEMA_VERSION, _INDEXES, _SCHEMA
from medre.core.storage.sqlite.schema_validation import (
    apply_safe_additions,
    downgrade_refusal,
    execute_ddl,
    safe_additive_state,
    validate_schema_definition,
)


class AttachmentAdmissionPlan:
    """Prepared binary-content retention inputs for one admission.

    All values are computed by the caller **outside** the write
    transaction (hashing, measured length, per-attachment size cap); the
    quota/dedup decision itself is resolved inside the transaction by
    :func:`sync_admit_ingress`.  Both event-op variants are fully built so
    the transaction only picks one — no JSON work happens under the lock.
    """

    __slots__ = (
        "content_ref",
        "size_bytes",
        "max_retained_bytes",
        "retained_event_ops",
        "unavailable_event_ops",
        "retain_ops",
        "media_kind",
        "mime_type",
        "forced_unavailable_reason",
    )

    def __init__(
        self,
        *,
        content_ref: str,
        size_bytes: int,
        max_retained_bytes: int,
        retained_event_ops: list[tuple[str, tuple[Any, ...]]],
        unavailable_event_ops: list[tuple[str, tuple[Any, ...]]],
        retain_ops: list[tuple[str, tuple[Any, ...]]],
        media_kind: str | None = None,
        mime_type: str | None = None,
        forced_unavailable_reason: str | None = None,
    ) -> None:
        self.content_ref = content_ref
        self.size_bytes = size_bytes
        self.max_retained_bytes = max_retained_bytes
        self.retained_event_ops = retained_event_ops
        self.unavailable_event_ops = unavailable_event_ops
        self.retain_ops = retain_ops
        self.media_kind = media_kind
        self.mime_type = mime_type
        self.forced_unavailable_reason = forced_unavailable_reason

    def make_fact(self, retained: bool, reason: str | None) -> AttachmentAdmissionFact:
        """Build the admission fact for the committed retention decision."""
        return AttachmentAdmissionFact(
            retained=retained,
            content_ref=self.content_ref if retained else None,
            size_bytes=self.size_bytes,
            reason=None if retained else reason,
        )


def _existing_attachment_fact(
    db: sqlite3.Connection, event_id: str
) -> AttachmentAdmissionFact | None:
    """Return the stored attachment fact for an already-admitted event."""
    row = db.execute(
        """
        SELECT a.content_ref, b.size_bytes
        FROM event_attachment_associations a
        JOIN attachment_blobs b ON b.content_ref = a.content_ref
        WHERE a.event_id = ?
        """,
        (event_id,),
    ).fetchone()
    if row is None:
        return None
    return AttachmentAdmissionFact(
        retained=True,
        content_ref=str(row[0]),
        size_bytes=int(row[1]),
        reason=None,
    )


def _install_ceiling_read_clock(db: sqlite3.Connection) -> None:
    """Evaluate expiry at SQL execution, not only before a SQLite lock wait."""
    db.create_function("medre_ceiling_now", 1, lambda _bound: ceiling_read_time())


def sync_open(db_path: str) -> sqlite3.Connection:
    """Open a writable SQLite connection with WAL mode and full schema."""
    db = sqlite3.connect(db_path, check_same_thread=False)
    try:
        db.row_factory = sqlite3.Row
        _install_ceiling_read_clock(db)
        # The busy timeout precedes schema initialization so a second
        # opener waits out a live writer like any later write would.
        # BEGIN IMMEDIATE pins the write lock for the whole script: the
        # DDL reads the existing schema before writing, and a deferred
        # transaction that writes after a concurrent commit is refused
        # immediately with SQLITE_BUSY_SNAPSHOT, which no busy timeout
        # retries. Single transaction: per-statement autocommit would
        # force one journal cycle per CREATE, and a failed init must
        # leave no partial schema behind.
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("BEGIN IMMEDIATE")
        if safe_additive_state(db):
            apply_safe_additions(db)
            validate_schema_definition(db, db_path)
        elif not validate_schema_definition(db, db_path):
            execute_ddl(db, _SCHEMA)
            execute_ddl(db, _INDEXES)
            db.execute(
                "INSERT INTO _medre_schema_meta VALUES ('schema_version', ?)",
                (str(_EXPECTED_SCHEMA_VERSION),),
            )
        db.commit()
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.commit()
    except BaseException:
        db.close()
        raise
    return db


def sync_close(db: sqlite3.Connection, lock: threading.Lock) -> None:
    """Close one SQLite connection under the storage lock."""
    with lock:
        db.close()


def sync_open_readonly(db_path: str) -> sqlite3.Connection:
    """Open a read-only SQLite connection."""
    db = sqlite3.connect(
        Path(db_path).absolute().as_uri() + "?mode=ro",
        uri=True,
        check_same_thread=False,
    )
    try:
        db.row_factory = sqlite3.Row
        _install_ceiling_read_clock(db)
        db.execute("PRAGMA busy_timeout=5000")
    except BaseException:
        db.close()
        raise
    return db


def sync_create_indexes(db: sqlite3.Connection) -> None:
    """Execute index DDL."""
    # BEGIN IMMEDIATE pins the write lock for the same reason as
    # sync_open: deferred read-then-write DDL is refused outright when a
    # concurrent commit lands mid-transaction. Single transaction:
    # per-statement autocommit would force one journal cycle per CREATE
    # INDEX, and a failure must leave no partial indexes.
    db.executescript("BEGIN IMMEDIATE;\n" + _INDEXES + "\nCOMMIT;")
    db.commit()


def sync_write(
    db: sqlite3.Connection,
    lock: threading.Lock,
    sql: str,
    params: tuple[Any, ...] = (),
) -> None:
    """Execute a write, thread-safe via lock.

    The ceiling clock is sampled under this Python lock but before SQLite
    acquires the writer reservation. A write that waits behind another
    connection can therefore land after the ceiling. Read mediation masks
    that value and the residual sweep re-purges it; authorization decisions
    that must be exact use the in-transaction SQL guards instead.
    """
    with lock:
        try:
            db.execute(sql, _bind_execution_clock(params))
            db.commit()
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise


def sync_write_rowcount(
    db: sqlite3.Connection,
    lock: threading.Lock,
    sql: str,
    params: tuple[Any, ...] = (),
) -> int:
    """Execute a write and return the number of rows affected."""
    with lock:
        try:
            cursor = db.execute(sql, params)
            db.commit()
            return int(cursor.rowcount)
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise


def sync_write_with_followups(
    db: sqlite3.Connection,
    lock: threading.Lock,
    sql: str,
    params: tuple[Any, ...],
    follow_ups: list[tuple[str, tuple[Any, ...]]],
) -> int:
    """Run a primary write plus conditional follow-ups in one transaction.

    The follow-up statements execute only when the primary statement matched
    at least one row, inside the same ``BEGIN IMMEDIATE`` transaction: the
    whole batch commits or rolls back together.  Returns the primary
    statement's rowcount.
    """
    with lock:
        try:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(sql, params)
            rowcount = int(cursor.rowcount)
            if rowcount > 0:
                for follow_sql, follow_params in follow_ups:
                    db.execute(follow_sql, follow_params)
            db.commit()
            return rowcount
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise


def sync_find_schema_shape_mismatch(
    db_path: str, required_columns: dict[str, frozenset[str]]
) -> StorageInitializationError | None:
    """Reject unsupported catalogs before any DDL.

    A version-1 stamp authorizes only verified, allowlisted additive DDL.
    Unstamped, nonempty databases cannot be silently adopted as fresh state.
    A catalog declaring tables this build does not declare may be newer
    catalog state, so the refusal names both catalog states and no downgrade
    is planned. All structural comparisons use a read-only handle, so
    mismatch does not create schema artifacts or rewrite an operator's
    database.
    """
    if db_path == ":memory:" or not os.path.exists(db_path):
        return None
    db = sqlite3.connect(Path(db_path).absolute().as_uri() + "?mode=ro", uri=True)
    try:
        names = {
            str(row[0])
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT GLOB 'sqlite_*'"
            )
        }
        if (
            not names
            and not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name NOT GLOB 'sqlite_*' LIMIT 1"
            ).fetchone()
        ):
            return None
        if "_medre_schema_meta" not in names:
            return PreReleaseSchemaMismatchError(
                db_path,
                "_medre_schema_meta",
                detail="unstamped database; missing schema_version metadata",
            )
        meta_columns = {
            str(row[1]) for row in db.execute("PRAGMA table_info(_medre_schema_meta)")
        }
        if not {"key", "value"} <= meta_columns:
            return PreReleaseSchemaMismatchError(
                db_path, "_medre_schema_meta", sorted({"key", "value"} - meta_columns)
            )
        version = db.execute(
            "SELECT value FROM _medre_schema_meta WHERE key='schema_version'"
        ).fetchone()
        if version is None:
            return PreReleaseSchemaMismatchError(
                db_path, "_medre_schema_meta", detail="schema_version stamp is missing"
            )
        # Don't relabel an explicit version mismatch as an old-shape error.
        # validate_schema_definition provides its dedicated diagnostic.
        if str(version[0]) != str(_EXPECTED_SCHEMA_VERSION):
            return None
        if safe_additive_state(db):
            return None
        for table, required in required_columns.items():
            rows = db.execute(f"PRAGMA table_info({table})").fetchall()
            existing = {str(row[1]) for row in rows}
            missing = sorted(required - existing)
            extra = sorted(existing - required)
            if missing or extra:
                return PreReleaseSchemaMismatchError(
                    db_path, table, missing, unexpected_columns=extra
                )
        # Reject tables this build does not declare rather than quietly
        # accepting an otherwise compatible subset of the schema. Such a
        # catalog may be NEWER catalog state written by a newer build, so
        # the refusal names both catalog states and no downgrade is planned.
        extra_tables = sorted(names - required_columns.keys())
        if extra_tables:
            return downgrade_refusal(db, db_path, [f"table {t}" for t in extra_tables])
        validate_schema_definition(db, db_path)
        return None
    finally:
        db.close()


def sync_write_batch(
    db: sqlite3.Connection,
    lock: threading.Lock,
    ops: list[tuple[str, tuple[Any, ...]]],
    preflight: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    """Execute multiple writes in a single transaction.

    Atomicity is explicit: ``BEGIN IMMEDIATE`` is issued before the
    loop and the final ``COMMIT`` happens at the end.  This guards
    against future changes to the connection's
    :attr:`sqlite3.Connection.isolation_level` (autocommit / deferred /
    exclusive modes) silently breaking batch atomicity.
    """
    with lock:
        try:
            db.execute("BEGIN IMMEDIATE")
            if preflight is not None:
                preflight(db)
            for sql, params in ops:
                db.execute(sql, params)
            db.commit()
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise


def _settle_outbox_content_dependency(
    db: sqlite3.Connection, outbox_id: str, event_id: str, at: str
) -> None:
    """Retire only the exact target owner after its terminal CAS succeeds.

    Never remove evidence, native references, attempts, or message bytes here.
    A replay generation has no target dependency and is deliberately a no-op.
    """
    db.execute(
        "UPDATE event_content_dependencies SET released_at=? "
        "WHERE event_id=? AND owner_kind='outbox' AND owner_id=? "
        "AND released_at IS NULL",
        (at, event_id, outbox_id),
    )


def sync_transition_outbox_and_settle(
    db: sqlite3.Connection,
    lock: threading.Lock,
    sql: str,
    params: tuple[Any, ...],
    outbox_id: str,
    settled_at: str,
    follow_ups: list[tuple[str, tuple[Any, ...]]] | None = None,
) -> int:
    """Commit a guarded terminal status and its hold release in one transaction."""
    with lock:
        try:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(sql, params)
            if cursor.rowcount == 1:
                for follow_sql, follow_params in follow_ups or []:
                    db.execute(follow_sql, follow_params)
                row = db.execute(
                    "SELECT event_id FROM delivery_outbox WHERE outbox_id=?",
                    (outbox_id,),
                ).fetchone()
                if row is None:
                    raise sqlite3.IntegrityError("Terminal outbox disappeared")
                _settle_outbox_content_dependency(
                    db, outbox_id, str(row[0]), settled_at
                )
            db.commit()
            return int(cursor.rowcount)
        except BaseException:
            db.rollback()
            raise


def sync_complete_ingress_and_settle(
    db: sqlite3.Connection,
    lock: threading.Lock,
    event_id: str,
    worker_id: str,
    at: str,
) -> bool:
    """Atomic source completion after the caller's durable fanout planning.

    A stale claimant cannot settle someone else's source. Every adopted outbox
    already owns a separate target dependency before this CAS is possible.
    """
    with lock:
        try:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE durable_ingress_work SET status='completed', updated_at=?, "
                "locked_at=NULL, lease_until=NULL, worker_id=NULL "
                "WHERE event_id=? AND status='processing' AND worker_id=?",
                (at, event_id, worker_id),
            )
            if cursor.rowcount == 1:
                db.execute(
                    "UPDATE event_content_dependencies SET released_at=? "
                    "WHERE event_id=? AND owner_kind='ingress' AND owner_id=? "
                    "AND released_at IS NULL",
                    (at, event_id, event_id),
                )
            db.commit()
            return cursor.rowcount == 1
        except BaseException:
            db.rollback()
            raise


def sync_finalize_deferred_handoff(
    db: sqlite3.Connection,
    lock: threading.Lock,
    *,
    settle_outbox_id: str,
    settle_event_id: str,
    settled_at: str,
    native_identity: tuple[str, str | None, str] | None,
    native_event_id: str | None,
    native_insert_params: tuple[object, ...] | None,
    receipt_insert_params: tuple[object, ...],
    receipt_diagnostic_ops: list[tuple[str, tuple[Any, ...]]] | None = None,
    outbox_update_params: tuple[object, ...],
) -> tuple[bool, str | None]:
    """Atomically finalize one queue-backed delivery attempt.

    Returns ``(committed, conflicting_event_id)``.  A false commit with no
    conflict means the guarded outbox attempt was no longer finalizable.
    """
    from medre.core.storage.sqlite.statements import (
        _FINALIZE_QUEUED_OUTBOX_SENT,
        _INSERT_NATIVE_REF_STRICT,
        _INSERT_RECEIPT,
        _RESOLVE_NATIVE_REF,
        _RETIRE_OUTBOX_SNAPSHOT,
    )

    with lock:
        try:
            db.execute("BEGIN IMMEDIATE")
            existing_event_id: str | None = None
            if native_identity is not None:
                row = db.execute(_RESOLVE_NATIVE_REF, native_identity).fetchone()
                existing_event_id = str(row[0]) if row is not None else None
                if (
                    existing_event_id is not None
                    and existing_event_id != native_event_id
                ):
                    db.rollback()
                    return False, existing_event_id

            cursor = db.execute(_FINALIZE_QUEUED_OUTBOX_SENT, outbox_update_params)
            if int(cursor.rowcount) != 1:
                db.rollback()
                return False, None

            if native_identity is not None and existing_event_id is None:
                assert native_insert_params is not None
                cursor = db.execute(
                    _INSERT_NATIVE_REF_STRICT,
                    _bind_execution_clock(native_insert_params),
                )
                # The strict finalizer must prove it owns the native identity.
                # A zero-row INSERT means another writer claimed the tuple
                # between the preflight resolve and this statement; committing
                # would report a settled handoff with no mapping.
                if int(cursor.rowcount) != 1:
                    db.rollback()
                    return False, None
            db.execute(_INSERT_RECEIPT, receipt_insert_params)
            for diagnostic_sql, diagnostic_params in receipt_diagnostic_ops or []:
                db.execute(diagnostic_sql, diagnostic_params)
            _settle_outbox_content_dependency(
                db, settle_outbox_id, settle_event_id, settled_at
            )
            # Guarded terminal settlement retires the frozen dispatch context
            # in the same transaction; a rollback (for example the native
            # identity conflict above) preserves it.
            db.execute(_RETIRE_OUTBOX_SNAPSHOT, (settle_outbox_id,))
            db.commit()
            return True, None
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise


def sync_finalize_outbox_terminal(
    db: sqlite3.Connection,
    lock: threading.Lock,
    *,
    settle_outbox_id: str,
    settle_event_id: str,
    settled_at: str,
    receipt_insert_params: tuple[object, ...],
    receipt_diagnostic_ops: list[tuple[str, tuple[Any, ...]]] | None = None,
    attempt_receipt_insert_params: tuple[object, ...] | None = None,
    attempt_receipt_diagnostic_ops: list[tuple[str, tuple[Any, ...]]] | None = None,
    outbox_diagnostic_ops: list[tuple[str, tuple[Any, ...]]] | None = None,
    outbox_update_params: tuple[object, ...],
    evidence_guard_clauses: tuple[str, ...] = (),
    evidence_guard_params: tuple[object, ...] = (),
) -> bool:
    """Atomically commit one terminal delivery outcome.

    Returns ``True`` only when the guarded outbox attempt still allowed the
    terminal transition and the receipt committed in the same transaction.
    ``False`` means the guarded ``UPDATE`` matched no row (stale callback,
    duplicate notification, or a competing attempt/state change won) and
    nothing was written.

    When *evidence_guard_clauses* is non-empty, each static clause is appended
    to the statement's WHERE with its bound parameters following the base
    update parameters, fencing the transition to the exact-attempt evidence
    revision the caller read. The clauses come from the shared storage guard
    builder; caller values bind only through *evidence_guard_params*.
    """
    from medre.core.storage.sqlite.statements import (
        _FINALIZE_OUTBOX_TERMINAL,
        _INSERT_RECEIPT,
        _RETIRE_OUTBOX_SNAPSHOT,
    )

    statement = _FINALIZE_OUTBOX_TERMINAL
    update_params = outbox_update_params
    if evidence_guard_clauses:
        statement = (
            _FINALIZE_OUTBOX_TERMINAL.rstrip()
            + " AND "
            + " AND ".join(evidence_guard_clauses)
        )  # nosec B608
        update_params = outbox_update_params + evidence_guard_params

    with lock:
        try:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(statement, update_params)
            if int(cursor.rowcount) != 1:
                db.rollback()
                return False
            for diagnostic_sql, diagnostic_params in outbox_diagnostic_ops or []:
                db.execute(diagnostic_sql, diagnostic_params)
            if attempt_receipt_insert_params is not None:
                db.execute(_INSERT_RECEIPT, attempt_receipt_insert_params)
                for diagnostic_sql, diagnostic_params in (
                    attempt_receipt_diagnostic_ops or []
                ):
                    db.execute(diagnostic_sql, diagnostic_params)
            db.execute(_INSERT_RECEIPT, receipt_insert_params)
            for diagnostic_sql, diagnostic_params in receipt_diagnostic_ops or []:
                db.execute(diagnostic_sql, diagnostic_params)
            _settle_outbox_content_dependency(
                db, settle_outbox_id, settle_event_id, settled_at
            )
            # Guarded terminal settlement retires the frozen dispatch context
            # in the same transaction as the receipt-backed status change; a
            # failed receipt insert or lost guard rolls the retirement back.
            db.execute(_RETIRE_OUTBOX_SNAPSHOT, (settle_outbox_id,))
            db.commit()
            return True
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise


def _bind_execution_clock(params: tuple[Any, ...]) -> tuple[Any, ...]:
    """Resolve each deferred ceiling clock after the executor owns the DB lock."""
    if not any(value is CEILING_CLOCK_AT_EXECUTION for value in params):
        return params
    observed = ceiling_read_time()
    return tuple(
        observed if value is CEILING_CLOCK_AT_EXECUTION else value for value in params
    )


def sync_read_one(
    db: sqlite3.Connection,
    lock: threading.Lock,
    sql: str,
    params: tuple[Any, ...] = (),
) -> dict[str, Any] | None:
    """Read one row, return dict or None."""
    with lock:
        row = db.execute(sql, _bind_execution_clock(params)).fetchone()
    return dict(row) if row else None


def sync_read_all(
    db: sqlite3.Connection,
    lock: threading.Lock,
    sql: str,
    params: tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    """Read all rows as dicts."""
    with lock:
        return [
            dict(r) for r in db.execute(sql, _bind_execution_clock(params)).fetchall()
        ]


ReadStatements = list[tuple[str, tuple[Any, ...] | dict[str, Any]]]
ReadBatch = ReadStatements | Callable[[sqlite3.Connection], ReadStatements]


def sync_read_batch(
    db: sqlite3.Connection,
    lock: threading.Lock,
    statements: ReadBatch,
) -> list[list[dict[str, Any]]]:
    """Execute read-only statements inside one deferred read transaction.

    The first read after deferred ``BEGIN`` pins the WAL snapshot. A
    statement factory, when supplied, runs after that pin, allowing a
    comparison clock and connection-local functions to be prepared for
    the same batch. Refuse an existing transaction without touching it.
    Only this function's own transaction is rolled back at exit. The
    caller must provide read-only statements.
    """
    with lock:
        if db.in_transaction:
            raise sqlite3.OperationalError("read batch requires an idle connection")
        db.execute("BEGIN")
        try:
            if callable(statements):
                db.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
                statements = statements(db)
            results = [
                [dict(row) for row in db.execute(sql, params).fetchall()]
                for sql, params in statements
            ]
        except BaseException:
            try:
                if db.in_transaction:
                    db.execute("ROLLBACK")
            except Exception:
                pass
            raise
        db.execute("ROLLBACK")
    return results


def sync_admit_ingress(
    db: sqlite3.Connection,
    lock: threading.Lock,
    *,
    event_ops: list[tuple[str, tuple[Any, ...]]],
    native_identity: tuple[str, str | None, str] | None,
    native_insert: tuple[str, tuple[Any, ...]] | None,
    event_id: str,
    provenance: str,
    work_status: str,
    now_iso: str,
    attachment_plan: "AttachmentAdmissionPlan | None" = None,
    content_ceiling: "tuple[str, int] | None" = None,
    validate_new_event: Callable[[], None] | None = None,
) -> tuple[str, bool, "AttachmentAdmissionFact | None"]:
    """Atomically admit an event/native ref/work marker plus attachment bytes.

    Existing native identities are repaired with a missing work row in the
    same transaction so an incomplete prior admission cannot silently mark an
    event complete without ever routing it.

    When *attachment_plan* is supplied the retention decision is made inside
    the same ``BEGIN IMMEDIATE`` transaction: content that already exists is
    deduplicated (quota consumed once), new content is admitted only under
    the retained-bytes quota, and a quota rejection still commits the event
    with an honest unavailable descriptor.  The returned third element is the
    :class:`~medre.core.ingress.types.AttachmentAdmissionFact` for the
    committed admission (``None`` when no bytes were supplied or the event
    was a duplicate without a stored association).

    When *content_ceiling* is supplied it carries the admitted
    ``(hard_ceiling ISO instant, optional-hold bound in microseconds)``. The
    same ceiling is validated against — or installed into — the immutable
    ``event_content_access_policies`` row inside this transaction, so one
    content limit is represented consistently by both the ceiling row and
    the mandatory dependency deadline. A mismatched existing policy raises
    :class:`~medre.core.storage.backend.ContentCeilingMismatchError` and
    rolls the whole admission back. The installed row allowlists exactly one
    optional consumer — ``reply_quotes`` — and the same transaction issues
    one exact bounded body grant for it, expiring with the ceiling. This is
    the producer-side issuance the reply-context read borrows after ingress
    completion; it is bounded by the operator-declared ceiling, grants no
    other consumer, and no grant is issued without a configured ceiling.
    """
    with lock:
        try:
            db.execute("BEGIN IMMEDIATE")
            installed_ceiling: tuple[str, int] | None = None
            existing_event_id: str | None = None
            if native_identity is not None:
                row = db.execute(SELECT_NATIVE_EVENT_ID, native_identity).fetchone()
                if row is not None:
                    existing_event_id = str(row[0])
            else:
                row = db.execute(SELECT_CANONICAL_EVENT_ID, (event_id,)).fetchone()
                if row is not None:
                    existing_event_id = event_id
            if existing_event_id is not None:
                work_row = db.execute(
                    "SELECT 1 FROM durable_ingress_work WHERE event_id = ?",
                    (existing_event_id,),
                ).fetchone()
                if work_row is None:
                    db.execute(
                        INSERT_INGRESS_WORK,
                        (existing_event_id, provenance, work_status, now_iso, now_iso),
                    )
                db.commit()
                return (
                    existing_event_id,
                    False,
                    _existing_attachment_fact(db, existing_event_id),
                )

            if validate_new_event is not None:
                if (
                    native_identity is not None
                    and db.execute(SELECT_CANONICAL_EVENT_ID, (event_id,)).fetchone()
                    is not None
                ):
                    raise DuplicateEventError(f"Duplicate event: {event_id}")
                validate_new_event()
            chosen_event_ops = event_ops
            attachment_fact = None
            if content_ceiling is not None:
                # One content limit, two consumers: validate the admitted
                # ceiling against an already-installed policy row before any
                # event op runs, and remember to install the row once the
                # canonical event exists. Duplicate admissions never reach
                # this point; they observe the installed ceiling unchanged.
                existing_policy = db.execute(
                    "SELECT hard_ceiling FROM event_content_access_policies "
                    "WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if existing_policy is not None:
                    if str(existing_policy["hard_ceiling"]) != content_ceiling[0]:
                        raise ContentCeilingMismatchError(
                            "Admission refused: the installed content ceiling "
                            f"{existing_policy['hard_ceiling']!r} does not match "
                            f"the admitted deadline {content_ceiling[0]!r} for "
                            f"event {event_id}"
                        )
                else:
                    installed_ceiling = content_ceiling
            if attachment_plan is not None:
                retained = True
                reason: str | None = attachment_plan.forced_unavailable_reason
                if reason is None:
                    existing_blob = db.execute(
                        "SELECT 1 FROM attachment_blobs WHERE content_ref = ?",
                        (attachment_plan.content_ref,),
                    ).fetchone()
                    if existing_blob is None:
                        total_row = db.execute(
                            "SELECT COALESCE(SUM(size_bytes), 0) FROM attachment_blobs"
                        ).fetchone()
                        retained_bytes = int(total_row[0]) if total_row else 0
                        if (
                            retained_bytes + attachment_plan.size_bytes
                            > attachment_plan.max_retained_bytes
                        ):
                            retained = False
                            reason = "quota_exceeded"
                else:
                    retained = False
                if retained:
                    chosen_event_ops = attachment_plan.retained_event_ops
                else:
                    chosen_event_ops = attachment_plan.unavailable_event_ops
                attachment_fact = attachment_plan.make_fact(retained, reason)

            for sql, params in chosen_event_ops:
                db.execute(sql, params)
            if installed_ceiling is not None:
                # One bounded optional consumer is allowlisted at admission:
                # reply-context quote reads (described reaction previews and
                # reply fallbacks) borrow this grant after the source hold
                # settles. The grant expires with the ceiling, so a lapsed
                # ceiling degrades quoting honestly instead of extending
                # retention. No other consumer is allowlisted and no grant
                # is issued without a configured ceiling.
                db.execute(
                    "INSERT INTO event_content_access_policies "
                    "(event_id, version, hard_ceiling, allowed_consumers, "
                    "max_optional_hold_microseconds, created_at) "
                    "VALUES (?, 1, ?, '[\"reply_quotes\"]', ?, ?)",
                    (
                        event_id,
                        installed_ceiling[0],
                        installed_ceiling[1],
                        now_iso,
                    ),
                )
                db.execute(
                    "INSERT INTO event_content_access_grants "
                    "(event_id, scope, consumer, issued_at, expires_at) "
                    "VALUES (?, 'body', 'reply_quotes', ?, ?)",
                    (event_id, now_iso, installed_ceiling[0]),
                )
            if (
                attachment_plan is not None
                and attachment_fact is not None
                and attachment_fact.retained
            ):
                # Content and association follow the canonical event insert
                # in the same transaction (foreign keys are immediate).  A
                # quota/size rejection commits only the unavailable event
                # descriptor; rejected bytes never enter durable storage.
                for sql, params in attachment_plan.retain_ops:
                    db.execute(sql, params)
            if native_insert is not None:
                db.execute(native_insert[0], _bind_execution_clock(native_insert[1]))
            db.execute(
                INSERT_INGRESS_WORK,
                (event_id, provenance, work_status, now_iso, now_iso),
            )
            db.commit()
            return event_id, True, attachment_fact
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise


def sync_upsert_checkpoint(
    db: sqlite3.Connection,
    lock: threading.Lock,
    params: tuple[Any, ...],
) -> None:
    """Persist one application-owned adapter checkpoint."""
    with lock:
        try:
            db.execute(
                """
                INSERT INTO adapter_checkpoints
                    (adapter_id, stream, cursor, metadata, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(adapter_id, stream) DO UPDATE SET
                    cursor=excluded.cursor,
                    metadata=excluded.metadata,
                    updated_at=excluded.updated_at
                """,
                params,
            )
            db.commit()
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise


def sync_claim_ingress_work(
    db: sqlite3.Connection,
    lock: threading.Lock,
    *,
    now_iso: str,
    lease_until: str,
    worker_id: str,
    limit: int,
) -> list[dict[str, Any]]:
    """Atomically claim pending or stale durable-ingress work."""
    with lock:
        try:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(CLAIM_INGRESS_SELECT, (now_iso, limit)).fetchall()
            claimed: list[dict[str, Any]] = []
            for row in rows:
                event_id = str(row[0])
                db.execute(
                    CLAIM_INGRESS_UPDATE,
                    (now_iso, lease_until, worker_id, now_iso, event_id),
                )
                claimed.append(
                    claimed_ingress_row(
                        row,
                        now_iso=now_iso,
                        lease_until=lease_until,
                        worker_id=worker_id,
                    )
                )
            db.commit()
            return claimed
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise
