"""Delivery outbox mixins for SQLiteStorage.

Authority surface:
  - create_outbox_item:         **create** (preserve existing work).
  - get_outbox_item:            **list/get** (read-only).
  - list_outbox_items_for_delivery: **list/get** (read-only).
  - list_outbox_items:          **list/get** (read-only).
  - list_all_outbox_items:      **list/get** (read-only).
  - list_outbox_items_for_event: **list/get** (read-only).
  - list_outbox_items_by_replay_run: **list/get** (read-only).
  - claim_due_outbox_items:     **claim** (atomic). Queued rows are never
                                claimable: a queued receipt records only
                                adapter-local acceptance, so the row rests in
                                the durable confirmation-pending disposition
                                until evidence settles it or the operator
                                resolves it.
  - reserve_outbox_attempt:     **claim** (atomic attempt-identity reservation).
  - mark_outbox_sent:           **mark** (terminal transition, in_progress|queued -> sent).
  - mark_outbox_queued:         **mark** (non-terminal, in_progress -> queued; the
                                durable confirmation-pending disposition — never
                                claimable, never reclaimed for redispatch).
  - mark_outbox_retry_wait:     **mark** (non-terminal, in_progress -> retry_wait).
  - mark_outbox_dead_lettered:  **mark** (terminal, in_progress|retry_wait -> dead_lettered).
  - mark_outbox_cancelled:      **mark** (terminal, any non-terminal -> cancelled).
  - mark_outbox_abandoned:      **mark** (terminal, any non-terminal -> abandoned).
  - renew_outbox_lease:         **update** (lease extension only, no status change).
  - release_outbox_claim:       **update** (release claim, restore to claimable status).
  - count_outbox_by_status:     **list/get** (read-only).

Key invariants:
  - Outbox is mutable operational state until terminal, then immutable
    operational history.  Terminal rows are never deleted or replaced.
  - Pending/in_progress are the only valid initial statuses for new rows.
  - Active (in_progress/queued) rows are never stolen by concurrent callers.
  - The ``allowed_from`` parameter on each ``mark_*`` method enforces
    valid transition guardrails.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from medre.core.delivery_authority import DeliveryIdentity
from medre.core.engine.pipeline.delivery_state import (
    CLAIMABLE_OUTBOX_STATUSES,
    OUTBOX_STATUSES,
    TERMINAL_OUTBOX_STATUSES,
)
from medre.core.events import normalize_replay_run_id
from medre.core.planning.relation_binding import MUTATION_RELATION_TYPES
from medre.core.storage.backend import (
    OUTBOX_DISPATCH_SNAPSHOT_KINDS,
    OUTBOX_DISPATCH_SNAPSHOT_VERSION,
    DeliveryOutboxItem,
    OutboxDispatchSnapshot,
    OutboxDispatchSnapshotWrite,
    OutboxRouteRetryBounds,
    OutboxRouteRetryBoundsWrite,
    OutboxSnapshotIntegrityError,
    OutboxSnapshotReadError,
    StorageError,
)
from medre.core.storage.sqlite._content_identity import (
    frozen_plan_deadline,
    insert_outbox_dependency,
)
from medre.core.storage.sqlite._evidence_diagnostics import (
    _EvidenceDiagnosticsReadMixin,
    outbox_diagnostic_ops,
)
from medre.core.storage.sqlite._projections import inspection_sql
from medre.core.storage.sqlite.connection import sync_transition_outbox_and_settle
from medre.core.storage.sqlite.serde import (
    _add_seconds_iso,
    _decode_json,
    _encode_json,
    _ensure_iso,
    _now_iso,
    _row_to_outbox_item,
)
from medre.core.storage.sqlite.statements import (
    _INSERT_OUTBOX_ROUTE_RETRY_BOUNDS,
    _INSERT_OUTBOX_SNAPSHOT,
    _RETIRE_OUTBOX_SNAPSHOT,
)

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable
    from typing import ParamSpec, TypeVar

    _P = ParamSpec("_P")
    _T = TypeVar("_T")

# The mutation relation types that order a superseded retry, serialized once
# as a JSON array for the sibling-lookup query's json_each bind parameter.
_MUTATION_RELATION_JSON = json.dumps(sorted(MUTATION_RELATION_TYPES))


def _append_evidence_guard_clauses(
    where_clauses: list[str],
    params: list[Any],
    *,
    outbox_id: str,
    attempt_number: int | None,
    expected_observation_count: int | None = None,
    expected_receipt_count: int | None = None,
    expected_checkpoint_revision: int | None = None,
    expected_observation_scope_revision: int | None = None,
) -> None:
    """Append exact-attempt evidence guard WHERE clauses for a transition.

    Shared by the dynamic status transitions and the terminal finalization
    statement so both fence the row's effective attempt against the same
    stored evidence. Appends each armed guard's clause and its bound
    parameters, in field order, to *where_clauses* and *params*. Every
    clause is a static module-owned SQL fragment; caller values bind only
    through parameters.
    """
    if any(
        value is not None
        for value in (
            expected_observation_count,
            expected_receipt_count,
            expected_checkpoint_revision,
            expected_observation_scope_revision,
        )
    ):
        if attempt_number is None or attempt_number < 0:
            raise ValueError("An evidence guard requires an exact attempt")
        where_clauses.append("COALESCE(active_attempt, attempt_number) = ?")
        params.append(attempt_number)
    if expected_observation_count is not None:
        if expected_observation_count < 0 or (
            attempt_number == 0 and expected_observation_count
        ):
            raise ValueError("An observation guard requires a valid count")
        # A concurrent callback can append evidence without changing the
        # claim. Fence the exact attempt's append-only set in this write.
        where_clauses.append(
            "(SELECT COUNT(*) FROM delivery_observations "
            "WHERE outbox_id = ? AND attempt_number = ?) = ?"
        )
        params.extend((outbox_id, attempt_number, expected_observation_count))
    if expected_receipt_count is not None:
        if expected_receipt_count < 0 or (
            attempt_number == 0 and expected_receipt_count
        ):
            raise ValueError("A receipt guard requires a valid count")
        where_clauses.append(
            "(SELECT COUNT(*) FROM delivery_receipts "
            "WHERE outbox_id = ? AND attempt_number = ?) = ?"
        )
        params.extend((outbox_id, attempt_number, expected_receipt_count))
    if expected_observation_scope_revision is not None:
        if expected_observation_scope_revision < 0 or (
            attempt_number == 0 and expected_observation_scope_revision
        ):
            raise ValueError("A scope guard requires a valid count")
        # The ceiling sweep can restore packet correlation for a legacy
        # acknowledgement without changing the observation count. Fence
        # the exact attempt's scope revision so a terminal write captured
        # before that repair cannot commit after it.
        where_clauses.append(
            "COALESCE((SELECT revision FROM delivery_observation_scope_versions "
            "WHERE outbox_id = ? AND attempt_number = ?), 0) = ?"
        )
        params.extend((outbox_id, attempt_number, expected_observation_scope_revision))
    if expected_checkpoint_revision is not None:
        if (
            attempt_number is None
            or attempt_number < 1
            or expected_checkpoint_revision < -1
        ):
            raise ValueError(
                "A checkpoint guard requires an exact attempt and revision"
            )
        where_clauses.append(
            "COALESCE((SELECT revision FROM radio_attempt_progress "
            "WHERE outbox_id=? AND attempt_number=?), "
            "(SELECT revision FROM radio_attempt_evidence_summaries "
            "WHERE outbox_id=? AND attempt_number=?), -1)=?"
        )
        params.extend(
            (
                outbox_id,
                attempt_number,
                outbox_id,
                attempt_number,
                expected_checkpoint_revision,
            )
        )


class _OutboxMixin(_EvidenceDiagnosticsReadMixin):
    """Delivery outbox methods for SQLiteStorage.

    Accesses ``self._read_one``, ``self._read_all``, ``self._write``,
    ``self._run_in_thread``, ``self._require_db``, and ``self._lock`` from the
    base class via MRO.
    """

    if TYPE_CHECKING:

        _lock: threading.Lock

        async def _run_in_thread(
            self, func: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs
        ) -> _T: ...

        def _require_db(self) -> sqlite3.Connection: ...

        async def _write(self, sql: str, params: tuple[Any, ...] = ()) -> None: ...

        async def _write_rowcount(
            self, sql: str, params: tuple[Any, ...] = ()
        ) -> int: ...

        async def _write_rowcount_with_followups(
            self,
            sql: str,
            params: tuple[Any, ...],
            follow_ups: list[tuple[str, tuple[Any, ...]]],
        ) -> int: ...

        async def _read_one(
            self, sql: str, params: tuple[Any, ...] = ()
        ) -> dict[str, Any] | None: ...

        async def _read_all(
            self, sql: str, params: tuple[Any, ...] = ()
        ) -> list[dict[str, Any]]: ...

    async def create_outbox_item(
        self,
        item: DeliveryOutboxItem,
        *,
        allocate_new_generation: bool = False,
        dispatch_snapshot: OutboxDispatchSnapshotWrite | None = None,
        route_retry_bounds: OutboxRouteRetryBoundsWrite | None = None,
    ) -> DeliveryOutboxItem:
        """Create a new outbox item, or return an existing generation unchanged.

        Authority: **create** (preserve existing work).

        When *allocate_new_generation* is true, this method allocates and
        inserts a fresh generation in one ``BEGIN IMMEDIATE`` transaction using
        ``max(COALESCE(active_attempt, attempt_number)) + 1`` for the same
        event-scoped delivery identity. For a non-empty ``replay_run_id``, the
        same transaction first checks for an existing row owned by that replay
        run and returns it instead of allocating a sibling generation.  The run
        ID is therefore a durable idempotency key for one replay target while
        remaining provenance rather than part of :class:`DeliveryIdentity`.

        When *dispatch_snapshot* is provided, its frozen dispatch context is
        inserted into ``delivery_outbox_snapshots`` inside the same creation
        transaction, keyed by the exact outbox identity with the row's
        committed creation generation (read from the just-inserted row, so a
        replay allocation's rewritten attempt is the one recorded).  Adopted
        existing rows never gain a snapshot from a later creator; their own
        creation-time snapshot (or their historical inline metadata bytes)
        remains their frozen context. The snapshot's frozen plan deadline
        rides the same transaction as the content adoption fence, which
        enforces the earlier of the event ceiling and that deadline.

        When *route_retry_bounds* is provided, the accepted route's resolved
        content-free retry bounds are inserted into
        ``delivery_route_retry_bounds`` inside the same creation transaction,
        keyed by the exact outbox identity.  Adopted existing rows never gain
        bounds from a later creator: bounds are admission facts, not retrofit
        state.  The bounds survive ceiling enforcement — they carry no
        content-potential value — and post-erasure reconciliation reads them
        instead of any current configuration.

        Production lifecycle policy:
          - New rows may be created only as ``pending`` (default) or
            ``in_progress`` (pipeline claim path).
          - Existing rows at or above the requested effective attempt are
            returned unchanged, regardless of status. Creation never claims
            pending work or clears a retry schedule.
          - Recovery claims belong to ``claim_due_outbox_items``. Explicit
            replay uses the atomic fresh-generation allocator.

        The entire SELECT + INSERT runs inside a single
        ``BEGIN IMMEDIATE`` transaction so that two concurrent callers
        cannot both pass the existence check and race on INSERT.  If the
        INSERT still fails with a UNIQUE constraint violation
        (extreme edge case), plain-create conflicts re-read and return the
        existing row; named replay-generation allocation re-raises so the
        caller fails closed instead of adopting a foreign claim.
        """
        effective_status = item.status if item.status is not None else "pending"
        dispatch_source = item.dispatch_source or (
            "replay" if allocate_new_generation else "live"
        )
        if dispatch_source not in {"live", "replay"}:
            raise ValueError(f"invalid dispatch_source {dispatch_source!r}")
        if item.replay_run_id and not allocate_new_generation:
            raise ValueError(
                "named replay provenance requires allocate_new_generation=True"
            )
        if dispatch_source == "live" and item.replay_run_id:
            raise ValueError("live dispatch_source cannot carry replay_run_id")
        if dispatch_source == "replay" and not allocate_new_generation:
            raise ValueError(
                "replay dispatch_source requires allocate_new_generation=True"
            )
        # Production lifecycle authority: only pending (default durable
        # work) and in_progress (pipeline claim path) may be the initial
        # status.  All other statuses must be reached through explicit
        # transition methods (mark_outbox_queued, mark_outbox_sent,
        # mark_outbox_retry_wait, mark_outbox_dead_lettered,
        # mark_outbox_cancelled, mark_outbox_abandoned).  This guard
        # prevents tests and evidence-bundle seeding from creating
        # terminal or in-flight rows directly through the production
        # storage API.
        if effective_status not in {"pending", "in_progress"}:
            raise ValueError(
                f"create_outbox_item does not permit initial status {effective_status!r}; "
                f"expected one of ['pending', 'in_progress']"
            )
        if item.replay_run_id and not allocate_new_generation:
            raise ValueError(
                "replay_run_id requires allocate_new_generation=True; "
                "named replay execution provenance may only enter through the replay allocator"
            )
        if dispatch_snapshot is not None and item.metadata:
            raise ValueError(
                "outbox dispatch context must have one owner: frozen snapshot "
                "or historical inline metadata, not both"
            )
        now = _now_iso()
        meta_json = _encode_json(item.metadata or {})

        # Adopt equal or newer work atomically with creation. A live creator
        # requests attempt 1 even when recovery has advanced the original row;
        # neither finalized attempts nor active reservations may be rewound.
        select_sql = (
            "SELECT outbox_id FROM delivery_outbox"
            " WHERE event_id = ? AND delivery_plan_id = ? AND target_adapter = ?"
            " AND target_channel IS ?"
            " AND (attempt_number >= ? OR active_attempt >= ?)"
            " ORDER BY COALESCE(active_attempt, attempt_number) DESC, outbox_id DESC LIMIT 1"
        )
        select_params = (
            item.event_id,
            item.delivery_plan_id,
            item.target_adapter,
            item.target_channel or None,
            item.attempt_number,
            item.attempt_number,
        )
        insert_sql = (
            "INSERT INTO delivery_outbox"
            " (outbox_id, event_id, route_id, delivery_plan_id,"
            "  target_adapter, target_channel, target_address,"
            "  attempt_number, active_attempt, status, failure_kind,"
            "  next_attempt_at, created_at, updated_at,"
            "  last_attempt_at, locked_at, lease_until, worker_id,"
            "  payload_hash, receipt_id, parent_receipt_id,"
            "  dispatch_source, replay_run_id, metadata)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        insert_params = (
            item.outbox_id,
            item.event_id,
            item.route_id,
            item.delivery_plan_id,
            item.target_adapter,
            item.target_channel or None,
            item.target_address,
            item.attempt_number,
            item.active_attempt,
            effective_status,
            item.failure_kind,
            _ensure_iso(item.next_attempt_at),
            _ensure_iso(item.created_at) or now,
            _ensure_iso(item.updated_at) or now,
            _ensure_iso(item.last_attempt_at),
            _ensure_iso(item.locked_at),
            _ensure_iso(item.lease_until),
            item.worker_id,
            item.payload_hash,
            item.receipt_id,
            item.parent_receipt_id,
            dispatch_source,
            item.replay_run_id or None,
            meta_json,
        )
        # Free-form diagnostic text is separated at write time: it lands only
        # in the append-only side table inside the creation transaction,
        # keyed by the committed attempt.
        diagnostic_ops = outbox_diagnostic_ops(
            {
                "failure_kind_detail": item.failure_kind_detail,
                "error_summary": item.error_summary,
            },
            now,
            item.outbox_id,
        )
        # The frozen dispatch context joins the creation transaction. Its
        # op reads the row's committed creation generation from the
        # just-inserted row, so the snapshot is keyed by the exact outbox
        # identity the replay allocator committed. An adopted existing row
        # returns before any op runs and never gains a snapshot here.
        snapshot_ops: list[tuple[str, tuple[Any, ...]]] = []
        if dispatch_snapshot is not None:
            if dispatch_snapshot.kind not in OUTBOX_DISPATCH_SNAPSHOT_KINDS:
                raise ValueError(
                    f"invalid dispatch snapshot kind {dispatch_snapshot.kind!r}"
                )
            snapshot_ops.append(
                (
                    _INSERT_OUTBOX_SNAPSHOT,
                    (
                        OUTBOX_DISPATCH_SNAPSHOT_VERSION,
                        dispatch_snapshot.kind,
                        _encode_json(dispatch_snapshot.context),
                        now,
                        item.outbox_id,
                    ),
                )
            )
        # The accepted route's content-free retry bounds join the same
        # creation transaction.  The ops run only for a freshly inserted row:
        # adopted existing rows return before any op executes and never gain
        # bounds from a later creator, matching the snapshot ownership rule.
        bounds_ops: list[tuple[str, tuple[Any, ...]]] = []
        if route_retry_bounds is not None:
            bounds_ops.append(
                (
                    _INSERT_OUTBOX_ROUTE_RETRY_BOUNDS,
                    (
                        route_retry_bounds.max_attempts,
                        route_retry_bounds.backoff_base,
                        route_retry_bounds.max_delay_seconds,
                        1 if route_retry_bounds.jitter else 0,
                        item.outbox_id,
                    ),
                )
            )
        post_insert_ops = [*diagnostic_ops, *snapshot_ops, *bounds_ops]

        generation_select_sql = (
            "SELECT MAX(COALESCE(active_attempt, attempt_number)) AS max_attempt"
            " FROM delivery_outbox"
            " WHERE event_id = ? AND delivery_plan_id = ? AND target_adapter = ?"
            " AND COALESCE(target_channel, '') = COALESCE(?, '')"
        )
        generation_select_params = (
            item.event_id,
            item.delivery_plan_id,
            item.target_adapter,
            item.target_channel or None,
        )
        replay_run_select_sql = (
            "SELECT outbox_id FROM delivery_outbox"
            " WHERE event_id = ? AND delivery_plan_id = ? AND target_adapter = ?"
            " AND COALESCE(target_channel, '') = COALESCE(?, '')"
            " AND replay_run_id = ? LIMIT 1"
        )
        replay_run_select_params = (
            item.event_id,
            item.delivery_plan_id,
            item.target_adapter,
            item.target_channel or None,
            item.replay_run_id,
        )
        # The frozen plan deadline rides the same transaction as the content
        # adoption fence, which enforces the earlier of the event ceiling and
        # this deadline. Snapshots without a deadline key contribute no bound.
        plan_deadline = (
            frozen_plan_deadline(dispatch_snapshot.context)
            if dispatch_snapshot is not None
            else None
        )

        try:
            if allocate_new_generation:
                if item.active_attempt is not None:
                    raise ValueError(
                        "allocate_new_generation requires active_attempt=None"
                    )
                existing_id = await self._run_in_thread(
                    self._sync_atomic_create_outbox_generation,
                    self._require_db(),
                    generation_select_sql,
                    generation_select_params,
                    insert_sql,
                    insert_params,
                    now,
                    replay_run_select_sql if item.replay_run_id else None,
                    replay_run_select_params if item.replay_run_id else None,
                    post_insert_ops,
                    plan_deadline,
                )
                if existing_id is not None:
                    existing = await self.get_outbox_item(existing_id)
                    if existing is None:
                        raise StorageError(
                            "Atomic replay-run claim found an outbox row that could not be re-read"
                        )
                    return existing
                created = await self.get_outbox_item(item.outbox_id)
                if created is None:
                    raise StorageError(
                        "Atomic outbox generation insert committed but row could not be re-read"
                    )
                return created
            existing_id = await self._run_in_thread(
                self._sync_atomic_create_outbox,
                self._require_db(),
                select_sql,
                select_params,
                insert_sql,
                insert_params,
                now,
                post_insert_ops,
                plan_deadline,
            )
            if existing_id is not None:
                existing = await self.get_outbox_item(existing_id)
                if existing is None:
                    raise StorageError("Existing outbox row could not be re-read")
                return existing
        except sqlite3.IntegrityError as exc:
            msg = str(exc)
            if "FOREIGN KEY" in msg:
                raise StorageError(f"Outbox create failed: {exc}") from exc
            if allocate_new_generation:
                raise
            existing_row = await self._read_one(select_sql, select_params)
            if existing_row is not None:
                adopted = await self.get_outbox_item(existing_row["outbox_id"])
                if adopted is None:
                    raise StorageError(
                        "Existing outbox row could not be re-read"
                    ) from exc
                return adopted
            raise

        created = await self.get_outbox_item(item.outbox_id)
        if created is None:
            raise StorageError("Inserted outbox row could not be re-read")
        return created

    def _sync_atomic_create_outbox_generation(
        self,
        db: sqlite3.Connection,
        generation_select_sql: str,
        generation_select_params: tuple[Any, ...],
        insert_sql: str,
        insert_params: tuple[Any, ...],
        observed_at: str,
        replay_run_select_sql: str | None = None,
        replay_run_select_params: tuple[Any, ...] | None = None,
        post_insert_ops: list[tuple[str, tuple[Any, ...]]] | None = None,
        plan_deadline: str | None = None,
    ) -> str | None:
        """Atomically allocate and insert a fresh outbox generation.

        ``BEGIN IMMEDIATE`` serializes this allocator against retry reservation,
        retry finalization, and other replay creators.  The stored attempt is
        one greater than the maximum *effective* generation, where a live
        ``active_attempt`` outranks its row's finalized ``attempt_number``.
        When replay-run lookup SQL is supplied, an existing row for that
        event-scoped delivery + run ID wins and its ``outbox_id`` is returned
        without inserting another generation.  *post_insert_ops* run inside the
        same transaction after the outbox INSERT.
        """
        with self._lock:
            db.execute("BEGIN IMMEDIATE")
            try:
                if replay_run_select_sql is not None:
                    if replay_run_select_params is None:
                        raise ValueError(
                            "replay_run_select_params are required with replay lookup SQL"
                        )
                    existing = db.execute(
                        replay_run_select_sql,
                        replay_run_select_params,
                    ).fetchone()
                    if existing is not None:
                        db.execute("COMMIT")
                        return str(existing["outbox_id"])
                row = db.execute(
                    generation_select_sql, generation_select_params
                ).fetchone()
                max_attempt = None if row is None else row["max_attempt"]
                next_attempt = int(max_attempt or 0) + 1
                params = list(insert_params)
                # ``attempt_number`` is the eighth column/parameter in the
                # canonical delivery_outbox INSERT assembled above.
                params[7] = next_attempt
                db.execute(insert_sql, tuple(params))
                # Replay may reuse historical identity, not silently acquire
                # a fresh body-retention or native-send grant.
                if params[21] != "replay":
                    insert_outbox_dependency(
                        db,
                        str(params[0]),
                        str(params[1]),
                        observed_at,
                        plan_deadline=plan_deadline,
                    )
                for op_sql, op_params in post_insert_ops or []:
                    db.execute(op_sql, op_params)
                db.execute("COMMIT")
                return None
            except BaseException:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

    def _sync_atomic_create_outbox(
        self,
        db: sqlite3.Connection,
        select_sql: str,
        select_params: tuple[Any, ...],
        insert_sql: str,
        insert_params: tuple[Any, ...],
        observed_at: str,
        post_insert_ops: list[tuple[str, tuple[Any, ...]]] | None = None,
        plan_deadline: str | None = None,
    ) -> str | None:
        """Atomically adopt existing work or insert a row without reclaiming."""
        with self._lock:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(select_sql, select_params).fetchone()
                if row is not None:
                    db.execute("COMMIT")
                    return str(row["outbox_id"])
                db.execute(insert_sql, insert_params)
                insert_outbox_dependency(
                    db,
                    str(insert_params[0]),
                    str(insert_params[1]),
                    observed_at,
                    plan_deadline=plan_deadline,
                )
                for op_sql, op_params in post_insert_ops or []:
                    db.execute(op_sql, op_params)
                db.execute("COMMIT")
                return None
            except BaseException:
                try:
                    db.execute("ROLLBACK")
                except Exception:
                    pass
                raise

    async def get_outbox_item(
        self, outbox_id: str, *, metadata_only: bool = False
    ) -> DeliveryOutboxItem | None:
        """Retrieve a single outbox item by its ID.

        Authority: **list/get** (read-only).
        """
        row = await self._read_one(
            inspection_sql(
                "SELECT * FROM delivery_outbox WHERE outbox_id = ?",
                "delivery_outbox",
                metadata_only,
            ),
            (outbox_id,),
        )
        if row is None:
            return None
        if not metadata_only:
            await self._resolve_evidence_diagnostics(
                "outbox", [row], identity_column="outbox_id"
            )
        return _row_to_outbox_item(row)

    async def get_outbox_dispatch_context(
        self,
        outbox_id: str,
        *,
        event_id: str,
        delivery_plan_id: str,
        target_adapter: str,
        target_channel: str | None,
    ) -> OutboxDispatchSnapshot | None:
        """Read the frozen dispatch context under the exact outbox identity.

        Authority: **list/get** (read-only, owner-scoped).  The snapshot row is
        resolved through a join on its outbox row, so a mismatched event, plan,
        adapter, or channel yields ``None`` rather than another generation's
        context.  A present snapshot with a malformed document or an unknown
        snapshot shape version raises :class:`OutboxSnapshotIntegrityError`; a failed database
        read raises :class:`OutboxSnapshotReadError` instead so a temporary
        failure cannot terminally abandon valid work. Recovery never
        falls back to current router configuration.  Absence returns ``None``:
        callers distinguish historical inline-metadata rows from post-change
        rows, whose non-terminal work MUST always carry a snapshot.
        """
        try:
            row = await self._read_one(
                "SELECT s.attempt_number, s.snapshot_version, s.snapshot_kind,"
                " s.context_json"
                " FROM delivery_outbox_snapshots s"
                " JOIN delivery_outbox o ON o.outbox_id = s.outbox_id"
                " WHERE s.outbox_id = ?"
                " AND o.event_id = ?"
                " AND o.delivery_plan_id = ?"
                " AND o.target_adapter = ?"
                " AND o.target_channel IS ?"
                " AND o.status IN ('pending','in_progress','retry_wait','queued')",
                (
                    outbox_id,
                    event_id,
                    delivery_plan_id,
                    target_adapter,
                    target_channel or None,
                ),
            )
        except StorageError as exc:
            # An I/O failure has not proved this frozen context invalid. It
            # must not turn an otherwise valid work item into a terminal loss.
            raise OutboxSnapshotReadError(
                f"Could not read dispatch snapshot for outbox {outbox_id}"
            ) from exc
        if row is None:
            return None
        outbox_id_bound = outbox_id
        attempt_number = int(row["attempt_number"])
        snapshot_version = int(row["snapshot_version"])
        kind = str(row["snapshot_kind"])
        if snapshot_version != OUTBOX_DISPATCH_SNAPSHOT_VERSION:
            raise OutboxSnapshotIntegrityError(
                f"Outbox dispatch snapshot {outbox_id_bound} has unknown shape "
                f"version {snapshot_version}; expected "
                f"{OUTBOX_DISPATCH_SNAPSHOT_VERSION}"
            )
        if kind not in OUTBOX_DISPATCH_SNAPSHOT_KINDS:
            raise OutboxSnapshotIntegrityError(
                f"Outbox dispatch snapshot {outbox_id_bound} has unknown "
                f"snapshot kind {kind!r}"
            )
        try:
            context = _decode_json(str(row["context_json"]))
        except Exception as exc:
            raise OutboxSnapshotIntegrityError(
                f"Outbox dispatch snapshot {outbox_id_bound} is malformed"
            ) from exc
        if not isinstance(context, dict):
            raise OutboxSnapshotIntegrityError(
                f"Outbox dispatch snapshot {outbox_id_bound} is malformed"
            )
        return OutboxDispatchSnapshot(
            outbox_id=outbox_id_bound,
            attempt_number=attempt_number,
            snapshot_version=snapshot_version,
            kind=kind,
            context=context,
        )

    async def get_outbox_route_retry_bounds(
        self,
        outbox_id: str,
    ) -> OutboxRouteRetryBounds | None:
        """Read the persisted admission-time retry bounds for one generation.

        Authority: **list/get** (read-only, content-free).  Returns ``None``
        when the generation carries no bounds row: historical/predecessor
        rows and routes admitted without a resolved retry policy.  The row
        is written once at admission and never rewritten, so the read needs
        no identity binding beyond the generation key.  A failed database
        read raises :class:`StorageError` so callers keep the claim for
        lease-based reclaim instead of making a terminal decision on a
        transient I/O failure.
        """
        row = await self._read_one(
            "SELECT max_attempts, backoff_base, max_delay_seconds, jitter"
            " FROM delivery_route_retry_bounds WHERE outbox_id = ?",
            (outbox_id,),
        )
        if row is None:
            return None
        return OutboxRouteRetryBounds(
            outbox_id=outbox_id,
            max_attempts=int(row["max_attempts"]),
            backoff_base=float(row["backoff_base"]),
            max_delay_seconds=float(row["max_delay_seconds"]),
            jitter=bool(row["jitter"]),
        )

    async def list_outbox_items_for_delivery(
        self,
        identity: DeliveryIdentity,
    ) -> list[DeliveryOutboxItem]:
        """Return all outbox generations for a complete delivery identity.

        Rows are ordered by effective attempt, creation time, and outbox ID.
        Raise ``ValueError`` for an incomplete identity.
        """
        if not identity.complete:
            raise ValueError("outbox history requires a complete DeliveryIdentity")
        rows = await self._read_all(
            "SELECT * FROM delivery_outbox "
            "WHERE event_id = ? AND delivery_plan_id = ? AND target_adapter = ? "
            "AND target_channel IS ? "
            "ORDER BY COALESCE(active_attempt, attempt_number) ASC, "
            "created_at ASC, outbox_id ASC",
            (
                identity.event_id,
                identity.delivery_plan_id,
                identity.target_adapter,
                identity.target_channel or None,
            ),
        )
        rows = await self._resolve_evidence_diagnostics(
            "outbox", rows, identity_column="outbox_id"
        )
        return [_row_to_outbox_item(row) for row in rows]

    async def list_outbox_items(
        self,
        status_filter: list[str] | None = None,
        due_before: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[DeliveryOutboxItem]:
        """List outbox items matching optional status and due filters.

        Authority: **list/get** (read-only).
        """
        clauses: list[str] = []
        params: list[Any] = []

        if status_filter:
            holders = ",".join("?" for _ in status_filter)
            clauses.append(f"status IN ({holders})")
            params.extend(status_filter)

        if due_before is not None:
            clauses.append("(next_attempt_at IS NOT NULL AND next_attempt_at <= ?)")
            params.append(due_before)

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM delivery_outbox{where} ORDER BY next_attempt_at ASC, created_at ASC LIMIT ? OFFSET ?"  # nosec
        params.append(limit)
        params.append(offset)

        rows = await self._read_all(sql, tuple(params))
        rows = await self._resolve_evidence_diagnostics(
            "outbox", rows, identity_column="outbox_id"
        )
        return [_row_to_outbox_item(r) for r in rows]

    async def list_all_outbox_items(
        self,
        limit: int = 10_000,
        offset: int = 0,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryOutboxItem]:
        """Return all delivery outbox items in creation order.

        Authority: **list/get** (read-only).  Ordered by ``created_at ASC,
        outbox_id ASC`` for deterministic output.  Useful for global convergence analysis across all events.
        """
        rows = await self._read_all(
            inspection_sql(
                "SELECT * FROM delivery_outbox ORDER BY created_at ASC, outbox_id ASC LIMIT ? OFFSET ?",
                "delivery_outbox",
                metadata_only,
            ),
            (limit, offset),
        )
        if not metadata_only:
            rows = await self._resolve_evidence_diagnostics(
                "outbox", rows, identity_column="outbox_id"
            )
        return [_row_to_outbox_item(r) for r in rows]

    async def list_outbox_items_for_event(
        self,
        event_id: str,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryOutboxItem]:
        """Return all outbox items for a specific event.

        Authority: **list/get** (read-only).  Ordered by ``created_at ASC,
        outbox_id ASC`` for deterministic output.
        """
        rows = await self._read_all(
            inspection_sql(
                "SELECT * FROM delivery_outbox WHERE event_id = ? "
                "ORDER BY created_at ASC, outbox_id ASC",
                "delivery_outbox",
                metadata_only,
            ),
            (event_id,),
        )
        if not metadata_only:
            rows = await self._resolve_evidence_diagnostics(
                "outbox", rows, identity_column="outbox_id"
            )
        return [_row_to_outbox_item(r) for r in rows]

    async def list_outbox_items_by_replay_run(
        self,
        replay_run_id: str,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryOutboxItem]:
        """Return durable outbox generations owned by one named replay run."""
        run_id = normalize_replay_run_id(replay_run_id)
        if run_id is None:
            raise ValueError("replay-run outbox lookup requires a non-empty run ID")
        rows = await self._read_all(
            inspection_sql(
                "SELECT * FROM delivery_outbox WHERE replay_run_id = ? "
                "ORDER BY created_at ASC, outbox_id ASC",
                "delivery_outbox",
                metadata_only,
            ),
            (run_id,),
        )
        if not metadata_only:
            rows = await self._resolve_evidence_diagnostics(
                "outbox", rows, identity_column="outbox_id"
            )
        return [_row_to_outbox_item(r) for r in rows]

    async def get_newer_landed_mutation_sibling(
        self,
        *,
        outbox_id: str,
        event_id: str,
        target_adapter: str,
        native_channel_id: str | None,
        native_message_id: str,
        target_event_id: str | None,
    ) -> str | None:
        """Return the event that landed a newer mutation of the same target.

        Authority: **list/get** (read-only).  A sibling is another event
        carrying a mutation relation on the same native target message —
        matched by the relation's own native ref triple, by a resolved
        target event, or, for a relation stored before its target
        resolved (raw origin-side reference, NULL target event id), by
        that raw reference naming one of the target event's stored
        native references — whose delivery to THIS destination produced
        a ``sent`` receipt belonging to that same qualifying obligation
        and whose durable obligation was scheduled after *outbox_id* was
        created.  A landing is attributed to this destination by the
        sibling receipt's stored evidence: a receipt naming a route
        channel orders this target only when that channel names this
        target's native channel — the complete native identity, since
        native message ids are not unique per adapter — together with
        the adapter-confirmed native message id of the target, a
        receipt stored without a route channel (default-channel
        obligation) orders by the confirmed id alone, and a receipt
        landing in the obligation's own destination channel orders by
        that channel whatever id the adapter confirmed for the newer
        mutation.  The ordering fact is the
        sibling's durable admission order — ``(created_at, outbox_id)``,
        a total order that never
        reads the receipt clock — so sibling events admitted earlier never
        match, whatever their landing time, and a sent receipt from an
        earlier generation of the sibling event cannot suppress through a
        later unlanded obligation.

        Returns the sibling event id, or ``None`` when no newer sibling
        landed.  Callers use the result as delivery-ordering evidence: a
        retry of an older mutation must not apply over a newer delivered
        state.  The read never authorizes, schedules, or transitions
        anything.
        """
        # The relation-type set derives from the shared planning constant so
        # this SQL and the delivery-side gate cannot disagree about which
        # relations order a mutation target. The set travels as one JSON
        # array bind parameter, unpacked by json_each inside the query.
        row = await self._read_one(
            """SELECT r.event_id AS sibling_event_id
                 FROM event_relations r
                 JOIN delivery_outbox cur ON cur.outbox_id = ?
                WHERE r.relation_type IN (SELECT value FROM json_each(?))
                  AND r.event_id <> ?
                  AND (
                        (
                            r.target_native_adapter = ?
                            AND COALESCE(r.target_native_channel_id, '') =
                                COALESCE(?, '')
                            AND r.target_native_message_id = ?
                        )
                        OR (
                            r.target_event_id IS NOT NULL
                            AND r.target_event_id = ?
                        )
                        OR (
                            r.target_event_id IS NULL
                            AND EXISTS (
                                  SELECT 1
                                    FROM native_message_refs nr
                                   WHERE nr.event_id = ?
                                     AND nr.adapter = r.target_native_adapter
                                     AND COALESCE(nr.native_channel_id, '') =
                                         COALESCE(r.target_native_channel_id, '')
                                     AND nr.native_message_id =
                                         r.target_native_message_id
                            )
                        )
                      )
                  AND EXISTS (
                        SELECT 1
                          FROM delivery_outbox sib
                         WHERE sib.event_id = r.event_id
                           AND sib.target_adapter = cur.target_adapter
                           AND (
                                 sib.created_at > cur.created_at
                                 OR (
                                      sib.created_at = cur.created_at
                                      AND sib.outbox_id > cur.outbox_id
                                    )
                               )
                           AND EXISTS (
                                 SELECT 1
                                   FROM delivery_receipts rc
                                  WHERE rc.outbox_id = sib.outbox_id
                                    AND rc.status = 'sent'
                                    AND rc.target_adapter = cur.target_adapter
                                    AND (
                                          (
                                            rc.adapter_message_id = ?
                                            AND (
                                                  COALESCE(rc.target_channel, '') =
                                                      ''
                                                  OR rc.target_channel IS ?
                                                )
                                          )
                                          OR COALESCE(rc.target_channel, '') =
                                              COALESCE(cur.target_channel, '')
                                        )
                               )
                  )
                LIMIT 1""",
            (
                outbox_id,
                _MUTATION_RELATION_JSON,
                event_id,
                target_adapter,
                native_channel_id,
                native_message_id,
                target_event_id,
                target_event_id,
                native_message_id,
                native_channel_id,
            ),
        )
        if row is None:
            return None
        return str(row["sibling_event_id"])

    async def claim_due_outbox_items(
        self,
        now: str,
        worker_id: str,
        lease_seconds: int = 30,
        limit: int = 20,
        *,
        excluded_adapters: tuple[str, ...] = (),
        initial_only: bool = False,
        one_per_adapter: bool = False,
    ) -> list[DeliveryOutboxItem]:
        """Atomically claim due outbox items for processing.

        Authority: **claim** (atomic).  Uses a transaction to SELECT FOR
        UPDATE equivalent (rowid-based) and updates in one step.  Claims items that are:

        - ``status IN ('pending', 'retry_wait')`` — directly claimable;
        - ``status = 'in_progress' AND (lease_until IS NULL OR lease_until <= now)`` — missing or expired leases.

        Rows in ``queued`` status are the durable confirmation-pending
        disposition: a queued receipt records only adapter-local queue
        acceptance, so the row is never claimable and never reclaimed for
        redispatch. It leaves ``queued`` only through evidence-driven
        settlement (deferred completion, a provenance-matched ``sent``
        receipt, or terminal lifecycle evidence) or the explicit operator
        confirmation-pending resolution.

        ``one_per_adapter`` selects the oldest eligible row for each adapter
        before applying the global limit, and excludes adapters with an
        unexpired owner. ``excluded_adapters`` fences process-local active lanes.
        ``initial_only`` restricts claims to never-dispatched attempt-zero work,
        including startup/capacity deferrals, without admitting retries. These
        filters are rechecked by the conditional UPDATE.

        Additional guards:

        - ``(next_attempt_at IS NULL OR next_attempt_at <= now)``
        - ``(lease_until IS NULL OR lease_until <= now)``
        - no sibling row for the same event-scoped delivery identity represents
          the same or a newer effective attempt generation. Older generations
          remain durable history but are not re-dispatched after replay or
          another generation supersedes them.

        When moving a row to ``in_progress``, ``next_attempt_at`` is
        cleared (set to ``NULL``) since the item is no longer waiting
        for a scheduled retry.

        Concurrent-call guarantee: the conditional ``UPDATE`` uses the
        same status/lease/queue predicate as the ``SELECT`` so that two
        workers executing simultaneously receive disjoint sets of items
        — a worker's ``UPDATE`` only succeeds for rows whose predicates
        still match at write time.  When contention occurs, the loser's
        ``UPDATE`` no-ops on contested rows (those are already owned by
        the winner) and the trailing worker-scoped re-read returns only
        the rows that the worker actually owns.  No double-claim or
        loss is possible, but a contested worker may legitimately
        observe fewer rows than its initial ``SELECT`` saw.
        """
        lease_until = _add_seconds_iso(now, lease_seconds)
        claimable_ph = ",".join("?" for _ in CLAIMABLE_OUTBOX_STATUSES)
        claimable_params = tuple(CLAIMABLE_OUTBOX_STATUSES)
        # Use a two-step approach: SELECT candidates, then UPDATE matching.
        # SQLite doesn't support RETURNING with ORIGIN in all configurations,
        # so we select first, then update by outbox_id.
        _no_newer_generation = """NOT EXISTS (
            SELECT 1
              FROM delivery_outbox AS sibling
             WHERE sibling.outbox_id <> delivery_outbox.outbox_id
               AND sibling.event_id = delivery_outbox.event_id
               AND sibling.delivery_plan_id = delivery_outbox.delivery_plan_id
               AND sibling.target_adapter = delivery_outbox.target_adapter
               AND COALESCE(sibling.target_channel, '') =
                   COALESCE(delivery_outbox.target_channel, '')
               AND COALESCE(sibling.active_attempt, sibling.attempt_number) >=
                   COALESCE(delivery_outbox.active_attempt, delivery_outbox.attempt_number)
        )"""
        filters = ""
        filter_params: tuple[object, ...] = ()
        if excluded_adapters:
            filters += f" AND target_adapter NOT IN ({','.join('?' for _ in excluded_adapters)})"
            filter_params += excluded_adapters
        if one_per_adapter:
            filters += """ AND NOT EXISTS (
                SELECT 1 FROM delivery_outbox AS active
                WHERE active.outbox_id <> delivery_outbox.outbox_id
                  AND active.target_adapter = delivery_outbox.target_adapter
                  AND active.status = 'in_progress' AND active.lease_until > ?
            )"""
            filter_params += (now,)
        if initial_only:
            # The common lease predicate fences in-progress rows. An expired
            # claim without a reservation has never authorized a native send.
            filters += (
                " AND attempt_number = 0 AND active_attempt IS NULL"
                " AND status IN ('pending', 'retry_wait', 'in_progress')"
            )
        # Rank eligible work before applying LIMIT: a backlog for one adapter
        # cannot hide another adapter's earliest due obligation.
        _claim_sql = f"""WITH eligible AS (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY target_adapter
                ORDER BY COALESCE(next_attempt_at, created_at) ASC,
                         created_at ASC, rowid ASC
            ) AS adapter_rank
            FROM delivery_outbox
            WHERE (status IN ({claimable_ph})
                   OR (status = 'in_progress' AND (lease_until IS NULL OR lease_until <= ?)))
              AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
              AND (lease_until IS NULL OR lease_until <= ?)
              AND {_no_newer_generation} {filters}
        ) SELECT * FROM eligible
          WHERE (? = 0 OR adapter_rank = 1)
          ORDER BY COALESCE(next_attempt_at, created_at) ASC,
                   created_at ASC, outbox_id ASC LIMIT ?"""  # nosec B608 - static SQL and parameter placeholders only
        rows = await self._read_all(
            _claim_sql,
            (
                *claimable_params,
                now,
                now,
                now,
                *filter_params,
                int(one_per_adapter),
                limit,
            ),
        )
        if not rows:
            return []

        outbox_ids = [r["outbox_id"] for r in rows]
        placeholders = ",".join("?" for _ in outbox_ids)
        await self._write(
            f"""UPDATE delivery_outbox
                SET status = 'in_progress',
                    locked_at = ?,
                    lease_until = ?,
                    worker_id = ?,
                    updated_at = ?,
                    next_attempt_at = NULL
                WHERE outbox_id IN ({placeholders})
                  AND (status IN ({claimable_ph})
                       OR (status = 'in_progress' AND (lease_until IS NULL OR lease_until <= ?)))
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                  AND (lease_until IS NULL OR lease_until <= ?)
                  AND {_no_newer_generation} {filters}""",  # nosec: interpolated fragments are static SQL or ? placeholders
            (
                now,
                lease_until,
                worker_id,
                now,
                *outbox_ids,
                *claimable_params,
                now,
                now,
                now,
                *filter_params,
            ),
        )

        # Re-read to get the updated rows (some may have been claimed by
        # another worker if the SELECT/UPDATE window was contested).
        final_rows = await self._read_all(
            f"SELECT * FROM delivery_outbox WHERE outbox_id IN ({','.join('?' for _ in outbox_ids)}) AND worker_id = ? AND status = 'in_progress' AND {_no_newer_generation}",  # nosec: interpolated fragments are static SQL or ? placeholders
            (*outbox_ids, worker_id),
        )
        final_rows = await self._resolve_evidence_diagnostics(
            "outbox", final_rows, identity_column="outbox_id"
        )
        return [_row_to_outbox_item(r) for r in final_rows]

    async def defer_unsubmitted_outbox_attempt(
        self,
        outbox_id: str,
        *,
        worker_id: str,
        attempt_number: int,
        next_attempt_at: str,
    ) -> bool:
        """Release a reservation that the live owner has not exposed to a provider.

        The caller MUST know that no native submission or provider callback has
        been authorized for this attempt. Never use this for crash recovery.
        A mismatched owner, generation or existing attempt evidence refuses
        release. Prior finalized attempt and receipt evidence are unchanged.
        """
        if not worker_id or attempt_number < 1:
            return False
        return (
            await self._write_rowcount(
                """UPDATE delivery_outbox
               SET status='retry_wait', active_attempt=NULL, worker_id=NULL,
                   locked_at=NULL, lease_until=NULL, next_attempt_at=?, updated_at=?
               WHERE outbox_id=? AND status='in_progress' AND worker_id=?
                 AND active_attempt=? AND active_attempt=attempt_number+1
                 AND NOT EXISTS (
                     SELECT 1 FROM delivery_receipts r
                     WHERE r.outbox_id=delivery_outbox.outbox_id
                       AND r.attempt_number=delivery_outbox.active_attempt)
                 AND NOT EXISTS (
                     SELECT 1 FROM delivery_observations o
                     WHERE o.outbox_id=delivery_outbox.outbox_id
                       AND o.attempt_number=delivery_outbox.active_attempt)
                 AND NOT EXISTS (
                     SELECT 1 FROM radio_attempt_progress p
                     WHERE p.outbox_id=delivery_outbox.outbox_id
                       AND p.attempt_number=delivery_outbox.active_attempt)
                 AND NOT EXISTS (
                     SELECT 1 FROM delivery_outbox sibling
                     WHERE sibling.outbox_id<>delivery_outbox.outbox_id
                       AND sibling.event_id=delivery_outbox.event_id
                       AND sibling.delivery_plan_id=delivery_outbox.delivery_plan_id
                       AND sibling.target_adapter=delivery_outbox.target_adapter
                       AND COALESCE(sibling.target_channel,'')=COALESCE(delivery_outbox.target_channel,'')
                       AND COALESCE(sibling.active_attempt,sibling.attempt_number)>=delivery_outbox.active_attempt)""",
                (next_attempt_at, _now_iso(), outbox_id, worker_id, attempt_number),
            )
            == 1
        )

    async def health_backlog_adapters(
        self, candidates: tuple[str, ...]
    ) -> tuple[str, ...]:
        """Probe each unhealthy lane for dispatchable nonterminal work.

        A ``queued`` row is the durable confirmation-pending disposition: it
        never dispatches again, so it never makes a lane a wake candidate.
        """
        if not candidates:
            return ()
        values = ",".join("(?)" for _ in candidates)
        rows = await self._read_all(
            f"""WITH candidates(target_adapter) AS (VALUES {values})
               SELECT DISTINCT candidates.target_adapter FROM candidates
               WHERE EXISTS (
                 SELECT 1 FROM delivery_outbox
                 WHERE delivery_outbox.target_adapter=candidates.target_adapter
                   AND status IN ('pending','retry_wait','in_progress')
                   AND NOT EXISTS (
                       SELECT 1 FROM delivery_outbox sibling
                       WHERE sibling.outbox_id<>delivery_outbox.outbox_id
                         AND sibling.event_id=delivery_outbox.event_id
                         AND sibling.delivery_plan_id=delivery_outbox.delivery_plan_id
                         AND sibling.target_adapter=delivery_outbox.target_adapter
                         AND COALESCE(sibling.target_channel,'')=COALESCE(delivery_outbox.target_channel,'')
                         AND COALESCE(sibling.active_attempt,sibling.attempt_number)>=
                             COALESCE(delivery_outbox.active_attempt,delivery_outbox.attempt_number))
               )""",  # nosec B608 - values contains only parameter placeholders
            candidates,
        )
        return tuple(sorted(row["target_adapter"] for row in rows))

    async def reserve_outbox_attempt(
        self,
        outbox_id: str,
        worker_id: str,
        from_attempt: int,
        *,
        expected_observation_count: int | None = None,
        expected_receipt_count: int | None = None,
        expected_checkpoint_revision: int | None = None,
        expected_observation_scope_revision: int | None = None,
    ) -> int | None:
        """Durably reserve the next attempt on a row this worker claimed.

        Authority: **claim** (atomic attempt-identity reservation).  The
        conditional ``UPDATE`` commits ``active_attempt = from_attempt + 1``
        and records the dispatch provenance for the reserved attempt: a
        replay-origin row keeps ``replay`` (its content authority is the
        still-live source admission hold, so the origin marker must survive
        the retry lane), the first reservation from zero records ``live``,
        and any other reservation records ``retry``.  This commits only when
        the row is ``in_progress``,
        owned by *worker_id*, carries
        no reservation yet, still stores ``attempt_number == from_attempt``,
        and no sibling row for the same event-scoped delivery identity already
        represents that generation (or a newer one).  Any concurrent replay
        generation, reclaim, lease theft, or competing reservation makes the
        guard fail and nothing is written.

        A supplied observation count is checked in the same UPDATE for
        the exact finalized ``from_attempt``. Returns the reserved attempt
        number, or ``None`` when any guard failed — the caller must not
        invoke the transport in that case.
        """
        if expected_observation_count is not None and (
            from_attempt < 1 or expected_observation_count < 0
        ):
            raise ValueError(
                "An observation guard requires a finalized attempt and count"
            )
        if expected_observation_scope_revision is not None and (
            from_attempt < 1 or expected_observation_scope_revision < 0
        ):
            raise ValueError("A scope guard requires a finalized attempt and count")
        if (
            expected_receipt_count is not None
            or expected_checkpoint_revision is not None
        ) and from_attempt < 1:
            raise ValueError("Evidence guards require a finalized attempt")
        if expected_receipt_count is not None and expected_receipt_count < 0:
            raise ValueError("Receipt count must be non-negative")
        if (
            expected_checkpoint_revision is not None
            and expected_checkpoint_revision < -1
        ):
            raise ValueError("Invalid radio checkpoint revision")
        now = _now_iso()
        rowcount = await self._write_rowcount(
            """UPDATE delivery_outbox
               SET active_attempt = attempt_number + 1,
                   dispatch_source = CASE
                       WHEN dispatch_source = 'replay' THEN 'replay'
                       WHEN attempt_number = 0 THEN 'live'
                       ELSE 'retry'
                   END,
                   last_attempt_at = ?,
                   updated_at = ?
               WHERE outbox_id = ?
                 AND worker_id = ?
                 AND status = 'in_progress'
                 AND active_attempt IS NULL
                 AND attempt_number = ?
                 AND (? IS NULL OR (
                     SELECT COUNT(*) FROM delivery_observations
                     WHERE outbox_id = delivery_outbox.outbox_id
                       AND attempt_number = delivery_outbox.attempt_number
                 ) = ?)
                 AND (? IS NULL OR (
                     SELECT COALESCE((SELECT revision FROM
                         delivery_observation_scope_versions v
                         WHERE v.outbox_id=delivery_outbox.outbox_id
                           AND v.attempt_number=delivery_outbox.attempt_number), 0)
                 ) = ?)
                 AND (? IS NULL OR (
                     SELECT COUNT(*) FROM delivery_receipts
                     WHERE outbox_id = delivery_outbox.outbox_id
                       AND attempt_number = delivery_outbox.attempt_number
                 ) = ?)
                 AND (? IS NULL OR
                     (? = -1 AND NOT EXISTS (
                         SELECT 1 FROM radio_attempt_progress
                         WHERE outbox_id = delivery_outbox.outbox_id
                           AND attempt_number = delivery_outbox.attempt_number
                     )) OR EXISTS (
                         SELECT 1 FROM radio_attempt_progress
                         WHERE outbox_id = delivery_outbox.outbox_id
                           AND attempt_number = delivery_outbox.attempt_number
                           AND revision = ?
                     ))
                 AND NOT EXISTS (
                     SELECT 1
                       FROM delivery_outbox AS sibling
                      WHERE sibling.outbox_id <> delivery_outbox.outbox_id
                        AND sibling.event_id = delivery_outbox.event_id
                        AND sibling.delivery_plan_id = delivery_outbox.delivery_plan_id
                        AND sibling.target_adapter = delivery_outbox.target_adapter
                        AND COALESCE(sibling.target_channel, '') =
                            COALESCE(delivery_outbox.target_channel, '')
                        AND COALESCE(sibling.active_attempt, sibling.attempt_number) >=
                            delivery_outbox.attempt_number + 1
                 )""",
            (
                now,
                now,
                outbox_id,
                worker_id,
                from_attempt,
                expected_observation_count,
                expected_observation_count,
                expected_observation_scope_revision,
                expected_observation_scope_revision,
                expected_receipt_count,
                expected_receipt_count,
                expected_checkpoint_revision,
                expected_checkpoint_revision,
                expected_checkpoint_revision,
            ),
        )
        if rowcount == 1:
            return from_attempt + 1
        return None

    async def _update_outbox_status(
        self,
        outbox_id: str,
        new_status: str,
        *,
        allowed_from: tuple[str, ...] | None = None,
        receipt_id: str | None = None,
        attempt_number: int | None = None,
        failure_kind: str | None = None,
        failure_kind_detail: str | None = None,
        error_summary: str | None = None,
        next_attempt_at: str | None = None,
        expected_worker_id: str | None = None,
        clear_receipt_id: bool = False,
        expected_observation_count: int | None = None,
        expected_receipt_count: int | None = None,
        expected_checkpoint_revision: int | None = None,
        expected_observation_scope_revision: int | None = None,
    ) -> bool:
        """Shared helper for status transitions.

        Authority: **mark** (internal transition helper).  Only updates
        non-terminal items.  The ``WHERE status NOT IN`` clause prevents
        regression once a terminal status is set.  If *allowed_from* is
        provided, an additional ``AND status IN (...)`` guard is added so
        the transition is only valid from the listed source statuses.

        Explicit attempt commits are monotonic: a live reservation must
        match exactly, while an unreserved row may only preserve or advance
        the finalized attempt number.  *expected_worker_id* optionally
        fences a transition to the current claim owner.

        Free-form diagnostic text (*failure_kind_detail*, *error_summary*)
        is separated at write time: the text lands only in
        ``delivery_evidence_diagnostics`` inside the transition's
        transaction, keyed by the finalized attempt.

        Returns ``True`` only if the transition committed. Returns ``False``
        for a terminal row, a disallowed source status, or a mismatched
        attempt or owner. A terminal transition without an explicit attempt
        consumes any active reservation.

        Raises :class:`ValueError` if *new_status* is not a known
        outbox status (not in ``OUTBOX_STATUSES``), or if ``retry_wait``
        has no ``next_attempt_at``.
        """
        if new_status not in OUTBOX_STATUSES:
            raise ValueError(
                f"Unknown outbox status {new_status!r}; "
                f"expected one of {sorted(OUTBOX_STATUSES)}"
            )
        now = _now_iso()
        sets = ["status = ?", "updated_at = ?"]
        params: list[Any] = [new_status, now]
        diagnostics: dict[str, str | None] = {}

        if receipt_id is not None:
            sets.append("receipt_id = ?")
            params.append(receipt_id)
        elif clear_receipt_id:
            # Evidence-only settlement: drop any stale receipt pointer in the
            # same transaction as the transition write.
            sets.append("receipt_id = NULL")
        if attempt_number is not None:
            # Committing an outcome at an explicit attempt number is the
            # finalization of a reserved (or directly stamped) attempt:
            # the reservation is consumed by the same transition.
            sets.append("attempt_number = ?")
            params.append(attempt_number)
            sets.append("active_attempt = NULL")
        elif new_status != "in_progress":
            # Any transition out of in_progress ends the dispatch reservation.
            # Preserve the reserved generation as the finalized attempt and
            # clear active_attempt atomically so the SQLite CHECK remains true.
            sets.append("attempt_number = COALESCE(active_attempt, attempt_number)")
            sets.append("active_attempt = NULL")
        if failure_kind is not None:
            sets.append("failure_kind = ?")
            params.append(failure_kind)
        if failure_kind_detail is not None:
            diagnostics["failure_kind_detail"] = failure_kind_detail
        if error_summary is not None:
            diagnostics["error_summary"] = error_summary
        if next_attempt_at is not None:
            sets.append("next_attempt_at = ?")
            params.append(next_attempt_at)
        elif new_status == "retry_wait":
            # retry_wait MUST have next_attempt_at — defensive guard.
            raise ValueError(
                "next_attempt_at is required when transitioning to retry_wait"
            )
        else:
            sets.append("next_attempt_at = NULL")

        if new_status in ("queued", "sent"):
            sets.append("failure_kind = NULL")
            # The read projection hides earlier failures while queued/sent.
            # Persist the same clear in the attempt's append-only history so
            # a later cancellation cannot resurrect the hidden text.
            diagnostics["failure_kind_detail"] = ""
            diagnostics["error_summary"] = ""
        elif new_status in (TERMINAL_OUTBOX_STATUSES - {"sent"}):
            # "sent" is terminal but happy-path; record the failure-detail
            # clear only for error terminals (dead_lettered, cancelled,
            # abandoned).
            diagnostics.setdefault("failure_kind_detail", "")
        if new_status in ("queued", "sent", "retry_wait"):
            sets.append("last_attempt_at = ?")
            params.append(now)
        if new_status in (TERMINAL_OUTBOX_STATUSES | {"queued", "retry_wait"}):
            sets.append("locked_at = NULL")
            sets.append("lease_until = NULL")
            sets.append("worker_id = NULL")

        terminal_holders = ",".join("?" for _ in TERMINAL_OUTBOX_STATUSES)
        where_clauses = [
            "outbox_id = ?",
            f"status NOT IN ({terminal_holders})",
        ]
        params.append(outbox_id)
        params.extend(TERMINAL_OUTBOX_STATUSES)
        if attempt_number is not None:
            # Fence explicit attempt identity in both reservation states.
            # A live reservation must match exactly; once no reservation is
            # live, a stale older attempt must not regress finalized lineage.
            where_clauses.append(
                "((active_attempt IS NULL AND attempt_number <= ?) "
                "OR active_attempt = ?)"
            )
            params.extend((attempt_number, attempt_number))
        _append_evidence_guard_clauses(
            where_clauses,
            params,
            outbox_id=outbox_id,
            attempt_number=attempt_number,
            expected_observation_count=expected_observation_count,
            expected_receipt_count=expected_receipt_count,
            expected_checkpoint_revision=expected_checkpoint_revision,
            expected_observation_scope_revision=expected_observation_scope_revision,
        )
        if new_status == "abandoned":
            # A second receipt read after reconciliation is not evidence
            # authority: it can see an acceptance that reconciliation did
            # not. Refuse a fresh abandonment even when the supplied count
            # matches, and only when the write finalizes the row's current
            # effective attempt: an earlier generation's acceptance receipt
            # must stop a caller stamping a newer attempt over it.
            # Recording an explicit terminal receipt is exempt:
            # that abandonment decision is already durable evidence on
            # this outbox, and committing it cannot discard acceptance.
            where_clauses.append(
                "((? IS NOT NULL AND EXISTS ("
                "SELECT 1 FROM delivery_receipts terminal "
                "WHERE terminal.receipt_id=? "
                "AND terminal.outbox_id=delivery_outbox.outbox_id "
                "AND terminal.attempt_number = COALESCE(?, "
                "delivery_outbox.active_attempt, delivery_outbox.attempt_number) "
                "AND terminal.status='abandoned')) "
                "OR ("
                "COALESCE(delivery_outbox.active_attempt, "
                "delivery_outbox.attempt_number) "
                "= COALESCE(?, delivery_outbox.active_attempt, "
                "delivery_outbox.attempt_number) "
                "AND NOT EXISTS (SELECT 1 FROM delivery_receipts accepted "
                "WHERE accepted.outbox_id=delivery_outbox.outbox_id "
                "AND accepted.attempt_number = COALESCE("
                "delivery_outbox.active_attempt, delivery_outbox.attempt_number) "
                "AND accepted.status IN ('sent', 'queued'))))"
            )
            params.extend((receipt_id, receipt_id, attempt_number, attempt_number))
        if expected_worker_id is not None:
            where_clauses.append("worker_id = ?")
            params.append(expected_worker_id)
        if allowed_from is not None:
            holders = ",".join("?" for _ in allowed_from)
            where_clauses.append(f"status IN ({holders})")
            params.extend(allowed_from)

        set_clause = ", ".join(sets)
        where_sql = " AND ".join(where_clauses)
        sql = f"UPDATE delivery_outbox SET {set_clause} WHERE {where_sql}"  # nosec B608
        # The side-table key reads the row's committed attempt inside the
        # transition's transaction, so the diagnostic lands on the exact
        # generation the failure text describes.
        follow_ups = outbox_diagnostic_ops(diagnostics, now, outbox_id)
        if (
            failure_kind_detail == "uncertain_native_handoff"
            and new_status == "retry_wait"
        ):
            follow_ups.append(
                (
                    "INSERT INTO delivery_handoff_uncertainty "
                    "(outbox_id, attempt_number, state) "
                    "SELECT outbox_id, attempt_number, 'uncertain_native_handoff' "
                    "FROM delivery_outbox WHERE outbox_id=? AND attempt_number >= 1 "
                    "ON CONFLICT(outbox_id) DO UPDATE SET "
                    "attempt_number=excluded.attempt_number, state=excluded.state",
                    (outbox_id,),
                )
            )
        # An explicitly changed failure detail supersedes an older typed
        # uncertainty fact. Record that supersession in the content-free
        # ledger, not only in the free-form diagnostic: the ceiling purge
        # deletes diagnostic text, and a stale ``uncertain`` state would
        # otherwise become the only surviving (and wrongly reviving) fact.
        # Terminal settlement retains historical attempt facts; they cannot
        # reopen the terminal row. A newer reservation changes the attempt
        # identity and cannot consume an older fact.
        failure_detail = diagnostics.get("failure_kind_detail")
        if isinstance(failure_detail, str) and not (
            failure_detail == "uncertain_native_handoff" and new_status == "retry_wait"
        ):
            follow_ups.append(
                (
                    "UPDATE delivery_handoff_uncertainty "
                    "SET state='superseded_native_handoff' "
                    "WHERE outbox_id=? AND attempt_number="
                    "(SELECT attempt_number FROM delivery_outbox "
                    "WHERE outbox_id=?)",
                    (outbox_id, outbox_id),
                )
            )
        if new_status == "sent" and clear_receipt_id and receipt_id is None:
            # Capture receipt append order under the same write lock as the
            # successful evidence settlement. An outbox-less receipt's
            # attempt counter is not an outbox generation.
            follow_ups.append(
                (
                    "INSERT INTO delivery_handoff_settlements "
                    "(outbox_id, attempt_number, receipt_watermark) "
                    "SELECT outbox_id, attempt_number, "
                    "(SELECT COALESCE(MAX(sequence), 0) FROM delivery_receipts) "
                    "FROM delivery_outbox WHERE outbox_id=?",
                    (outbox_id,),
                )
            )
        if new_status in TERMINAL_OUTBOX_STATUSES:
            # Retirement of the frozen dispatch context is part of the
            # guarded terminal settlement: the delete runs inside the same
            # transaction and only when the guarded UPDATE matched exactly
            # one row, so a stale callback, superseded worker/generation, or
            # rolled-back transition preserves the snapshot. Non-terminal
            # transitions never retire it.
            follow_ups.append((_RETIRE_OUTBOX_SNAPSHOT, (outbox_id,)))
            try:
                rowcount = await self._run_in_thread(
                    sync_transition_outbox_and_settle,
                    self._require_db(),
                    self._lock,
                    sql,
                    tuple(params),
                    outbox_id,
                    now,
                    follow_ups,
                )
            except sqlite3.Error as exc:
                raise StorageError(f"Database write failed: {exc}") from exc
        else:
            rowcount = await self._write_rowcount_with_followups(
                sql, tuple(params), follow_ups
            )
        return rowcount == 1

    async def mark_outbox_sent(
        self,
        outbox_id: str,
        receipt_id: str | None = None,
        attempt_number: int | None = None,
        expected_worker_id: str | None = None,
        *,
        clear_receipt_id: bool = False,
        expected_observation_count: int | None = None,
        expected_receipt_count: int | None = None,
        expected_checkpoint_revision: int | None = None,
        expected_observation_scope_revision: int | None = None,
    ) -> bool:
        """Mark an outbox item as ``sent`` (terminal).

        Authority: **mark** (terminal transition).  Only transitions from
        ``in_progress`` or ``queued``.  ``clear_receipt_id`` removes any
        stale receipt pointer in the settlement's transaction.
        """
        return await self._update_outbox_status(
            outbox_id,
            "sent",
            allowed_from=(
                "in_progress",
                "queued",
            ),  # transition guard — intentionally literal
            receipt_id=receipt_id,
            attempt_number=attempt_number,
            expected_worker_id=expected_worker_id,
            clear_receipt_id=clear_receipt_id,
            expected_observation_count=expected_observation_count,
            expected_receipt_count=expected_receipt_count,
            expected_checkpoint_revision=expected_checkpoint_revision,
            expected_observation_scope_revision=expected_observation_scope_revision,
        )

    async def mark_outbox_queued(
        self,
        outbox_id: str,
        receipt_id: str | None = None,
        attempt_number: int | None = None,
        expected_worker_id: str | None = None,
        *,
        expected_receipt_count: int | None = None,
    ) -> bool:
        """Mark an outbox item as ``queued`` (adapter-local queue acceptance).

        Authority: **mark** (non-terminal transition).  Only transitions
        from ``in_progress``.
        """
        return await self._update_outbox_status(
            outbox_id,
            "queued",
            allowed_from=("in_progress",),  # transition guard — intentionally literal
            receipt_id=receipt_id,
            attempt_number=attempt_number,
            expected_worker_id=expected_worker_id,
            expected_receipt_count=expected_receipt_count,
        )

    async def mark_outbox_retry_wait(
        self,
        outbox_id: str,
        next_attempt_at: str,
        receipt_id: str | None = None,
        failure_kind: str | None = None,
        failure_kind_detail: str | None = None,
        error_summary: str | None = None,
        attempt_number: int | None = None,
        expected_worker_id: str | None = None,
        *,
        expected_observation_count: int | None = None,
        expected_receipt_count: int | None = None,
        expected_checkpoint_revision: int | None = None,
        expected_observation_scope_revision: int | None = None,
    ) -> bool:
        """Mark an outbox item as ``retry_wait`` (transient failure).

        Authority: **mark** (non-terminal transition).  Sets
        ``next_attempt_at`` for the next scheduled attempt.  Only
        transitions from ``in_progress``.
        """
        return await self._update_outbox_status(
            outbox_id,
            "retry_wait",
            allowed_from=("in_progress",),  # transition guard — intentionally literal
            receipt_id=receipt_id,
            attempt_number=attempt_number,
            failure_kind=failure_kind,
            failure_kind_detail=failure_kind_detail,
            error_summary=error_summary,
            next_attempt_at=next_attempt_at,
            expected_worker_id=expected_worker_id,
            expected_observation_count=expected_observation_count,
            expected_receipt_count=expected_receipt_count,
            expected_checkpoint_revision=expected_checkpoint_revision,
            expected_observation_scope_revision=expected_observation_scope_revision,
        )

    async def mark_outbox_dead_lettered(
        self,
        outbox_id: str,
        receipt_id: str | None = None,
        failure_kind: str | None = None,
        failure_kind_detail: str | None = None,
        error_summary: str | None = None,
        attempt_number: int | None = None,
        expected_worker_id: str | None = None,
        *,
        expected_observation_count: int | None = None,
        expected_receipt_count: int | None = None,
        expected_checkpoint_revision: int | None = None,
        expected_observation_scope_revision: int | None = None,
    ) -> bool:
        """Mark an outbox item as ``dead_lettered`` (terminal failure).

        Authority: **mark** (terminal transition).  Only transitions from
        ``in_progress`` or ``retry_wait``.  When *attempt_number* is
        provided, it is persisted on the outbox row so the terminal state
        records the final attempt count.
        """
        return await self._update_outbox_status(
            outbox_id,
            "dead_lettered",
            allowed_from=(
                "in_progress",
                "retry_wait",
            ),  # transition guard — intentionally literal
            receipt_id=receipt_id,
            attempt_number=attempt_number,
            failure_kind=failure_kind,
            failure_kind_detail=failure_kind_detail,
            error_summary=error_summary,
            expected_worker_id=expected_worker_id,
            expected_observation_count=expected_observation_count,
            expected_receipt_count=expected_receipt_count,
            expected_checkpoint_revision=expected_checkpoint_revision,
            expected_observation_scope_revision=expected_observation_scope_revision,
        )

    async def mark_outbox_cancelled(
        self,
        outbox_id: str,
        error_summary: str | None = None,
        receipt_id: str | None = None,
        failure_kind: str | None = None,
        attempt_number: int | None = None,
        expected_worker_id: str | None = None,
    ) -> bool:
        """Mark an outbox item as ``cancelled`` (terminal).

        Authority: **mark** (terminal transition).  May be called from
        ``pending``, ``in_progress``, ``retry_wait``, or ``queued``.
        """
        return await self._update_outbox_status(
            outbox_id,
            "cancelled",
            allowed_from=(
                "pending",
                "in_progress",
                "retry_wait",
                "queued",
            ),  # transition guard — intentionally literal
            receipt_id=receipt_id,
            attempt_number=attempt_number,
            failure_kind=failure_kind,
            error_summary=error_summary,
            expected_worker_id=expected_worker_id,
        )

    async def mark_outbox_abandoned(
        self,
        outbox_id: str,
        error_summary: str | None = None,
        receipt_id: str | None = None,
        failure_kind: str | None = None,
        attempt_number: int | None = None,
        expected_worker_id: str | None = None,
        *,
        expected_observation_count: int | None = None,
        expected_receipt_count: int | None = None,
        expected_checkpoint_revision: int | None = None,
        expected_observation_scope_revision: int | None = None,
    ) -> bool:
        """Mark an outbox item as ``abandoned`` (terminal).

        Authority: **mark** (terminal transition).  May be called from
        ``pending``, ``in_progress``, ``retry_wait``, or ``queued``. A
        ``sent`` or ``queued`` receipt for the effective attempt refuses the
        transition: a queued handoff is settled through deferred feedback,
        never overwritten as abandoned.
        """
        return await self._update_outbox_status(
            outbox_id,
            "abandoned",
            allowed_from=(
                "pending",
                "in_progress",
                "retry_wait",
                "queued",
            ),  # transition guard — intentionally literal
            receipt_id=receipt_id,
            attempt_number=attempt_number,
            failure_kind=failure_kind,
            error_summary=error_summary,
            expected_worker_id=expected_worker_id,
            expected_observation_count=expected_observation_count,
            expected_receipt_count=expected_receipt_count,
            expected_checkpoint_revision=expected_checkpoint_revision,
            expected_observation_scope_revision=expected_observation_scope_revision,
        )

    async def renew_outbox_lease(
        self,
        outbox_id: str,
        worker_id: str,
        lease_until: str,
    ) -> bool:
        """Renew the lease on an in_progress outbox item.

        Authority: **update** (lease extension only, no status change).
        Returns True if the lease was renewed, False if the item is no
        longer owned by this worker or is not in_progress.
        """
        now = _now_iso()
        await self._write(
            """UPDATE delivery_outbox
               SET lease_until = ?, updated_at = ?
               WHERE outbox_id = ?
                 AND worker_id = ?
                 AND status = 'in_progress'""",
            (lease_until, now, outbox_id, worker_id),
        )
        # Verify the update matched a row.
        row = await self._read_one(
            "SELECT outbox_id FROM delivery_outbox WHERE outbox_id = ? AND worker_id = ? AND status = 'in_progress'",
            (outbox_id, worker_id),
        )
        return row is not None

    async def release_outbox_claim(
        self,
        outbox_id: str,
        worker_id: str,
        *,
        release_status: str = "pending",  # default must match CLAIMABLE_OUTBOX_STATUSES
    ) -> None:
        """Release an unreserved claim, restoring the caller-specified status.

        Authority: **update** (release claim, restore to claimable status).
        Clears locked_at, lease_until, worker_id and sets status to
        *release_status*.  Only succeeds when the current worker_id matches
        **and** the row is ``in_progress``.  Rows in any other status are
        left unchanged — only an actively-claimed item can be released.
        An active attempt reservation can represent an uncertain native send.
        The atomic SQL guard refuses its release even if the reservation was
        added after the caller inspected the claim. Only lifecycle finalization
        may consume a reserved attempt.
        """
        if release_status not in CLAIMABLE_OUTBOX_STATUSES:
            raise ValueError(f"Invalid release_status: {release_status!r}")

        _release_sql = (
            "UPDATE delivery_outbox SET locked_at = NULL, lease_until = NULL, "
            "worker_id = NULL, status = ?, updated_at = ? "
            "WHERE outbox_id = ? AND worker_id = ? "
            "AND status = 'in_progress' AND active_attempt IS NULL"
        )
        await self._write(
            _release_sql,
            (
                release_status,
                _now_iso(),
                outbox_id,
                worker_id,
            ),
        )

    async def count_outbox_by_status(self) -> dict[str, int]:
        """Return counts of outbox items grouped by status.

        Authority: **list/get** (read-only).
        """
        rows = await self._read_all(
            "SELECT status, COUNT(*) AS cnt FROM delivery_outbox GROUP BY status"
        )
        return {r["status"]: r["cnt"] for r in rows}
