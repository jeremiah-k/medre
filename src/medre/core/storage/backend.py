"""Storage backend protocol and supporting types.

This module defines the contract that every storage implementation must
satisfy, along with helper types used throughout the storage subsystem:

* :class:`StorageBackend` – runtime-checkable protocol.
* :class:`EventFilter` – criteria for event queries.
* :class:`StorageGuarantees` – behavioural guarantees descriptor.
* :class:`StorageError` hierarchy – structured exceptions.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import Any, AsyncGenerator, Protocol, runtime_checkable

from medre.core._errors import DuplicateEventError as DuplicateEventError
from medre.core._errors import StorageError as StorageError
from medre.core.delivery_authority import DeliveryIdentity, delivery_identity
from medre.core.events import (
    CanonicalEvent,
    DeliveryAttemptProvenance,
    DeliveryObservation,
    DeliveryReceipt,
    DeliverySource,
    EventRelation,
    NativeMessageRef,
    normalize_delivery_provenance,
    normalize_replay_run_id,
)
from medre.core.ingress import (
    AdapterCheckpoint,
    AdmissionResult,
    AttachmentLimits,
    InboundAttachmentContent,
    IngressProvenance,
    IngressWorkItem,
    StoredAttachmentContent,
)
from medre.core.rendering.radio_text import RadioTextPlan
from medre.core.storage.dispatch_bound import EffectiveDispatchBound
from medre.core.storage.radio import RadioAttemptMetadata, StoredRadioAttempt
from medre.core.storage.read_contracts import AuthorizedEventRead, ReplyContextRead

# ---------------------------------------------------------------------------
# Lazy cached helpers for circular-import-safe access to delivery_state
# ---------------------------------------------------------------------------
# backend -> delivery_state -> engine package init -> pipeline init
# -> delivery_lifecycle -> backend creates a circular import.  The
# module-level helpers below defer the import until first call and
# memoise the result via functools.cache so subsequent calls are
# a single dict/attribute lookup.


@cache
def _get_is_terminal_outbox_status() -> Callable[[str], bool]:
    from medre.core.engine.pipeline.delivery_state import (
        is_terminal_outbox_status,
    )

    return is_terminal_outbox_status


@cache
def _get_is_claimable_outbox_status() -> Callable[[str], bool]:
    from medre.core.engine.pipeline.delivery_state import (
        is_claimable_outbox_status,
    )

    return is_claimable_outbox_status


# ---------------------------------------------------------------------------
# Shared defaults
# ---------------------------------------------------------------------------

#: Maximum number of events returned by a single query when the caller
#: does not specify an explicit limit.  Used by both :class:`EventFilter`
#: (low-level storage queries) and :class:`ReplayRequest` (high-level
#: replay operations).  Callers that need different paging behaviour
#: should pass an explicit ``limit`` value.
DEFAULT_QUERY_LIMIT: int = 1000


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class OutboxSnapshotReadError(StorageError):
    """A snapshot read failed before integrity could be assessed; retry is safe."""


class OutboxSnapshotIntegrityError(StorageError):
    """A persisted snapshot exists but has invalid version, kind or document."""


class ContentCollectionEpochChanged(StorageError):
    """The selected retention epoch is no longer current or owns no such event.

    A worker must restart candidate discovery under the latest activation
    boundary; it must never classify this as content corruption.
    """


class ContentCollectionTransientError(StorageError):
    """A retention storage operation failed on a transient SQLite condition.

    Raised when collection, epoch observation/activation, or candidate
    paging fails on an operational SQLite condition that may clear. Semantic
    integrity refusals — inconsistent admission identity, unexpectedly
    recreated content, missing events — remain plain :class:`StorageError`
    and stay fail-closed: they are never retried by a caller that treats
    this subclass as defer-only.
    """


class EventNotFoundError(StorageError):
    """Raised when an event cannot be found by its identifier."""


class StorageInitializationError(StorageError):
    """Raised when the storage backend fails to initialise or is used
    before ``initialize()`` has been called."""


class PreReleaseSchemaMismatchError(StorageInitializationError):
    """Raised when a database differs from the declared shape. (Legacy type name.)

    Attributes
    ----------
    path:
        Path to the SQLite database file.
    table:
        Name of the table with missing columns.
    missing_columns:
        Sorted list of column names that are absent.
    unexpected_columns:
        Column names present outside the declared shape.
    detail:
        Structural mismatch such as an unstamped database or unexpected table.
    """

    def __init__(
        self,
        path: str | None,
        table: str,
        missing_columns: list[str] | None = None,
        *,
        unexpected_columns: list[str] | None = None,
        detail: str | None = None,
    ) -> None:
        self.path = path
        self.table = table
        self.missing_columns = sorted(missing_columns or [])
        self.unexpected_columns = sorted(unexpected_columns or [])
        self.detail = detail
        differences = []
        if self.missing_columns:
            differences.append(f"missing required columns {self.missing_columns}")
        if self.unexpected_columns:
            differences.append(f"unexpected columns {self.unexpected_columns}")
        if detail:
            differences.append(detail)
        reason = "; ".join(differences) or "incompatible definition"
        path_hint = f" (database: {path})" if path else ""
        super().__init__(
            f"Storage schema shape mismatch: table '{table}': "
            f"{reason}.{path_hint} "
            f"The database does not match the supported catalog. "
            f"MEDRE automatically applies known additive layout "
            f"migrations; a database requiring changes outside that policy "
            f"requires an explicit recovery or reset decision."
        )


class PreReleaseSchemaConstraintMismatchError(StorageInitializationError):
    """Raised when a table lacks required structural constraints. (Legacy type name.)"""

    def __init__(
        self,
        path: str | None,
        table: str,
        missing_constraints: list[str],
    ) -> None:
        self.path = path
        self.table = table
        self.missing_constraints = missing_constraints
        path_hint = f" (database: {path})" if path else ""
        super().__init__(
            f"Storage schema constraint mismatch: table '{table}' is "
            f"missing required constraints {sorted(missing_constraints)}.{path_hint} "
            "The database does not match the supported catalog. "
            "MEDRE automatically applies known additive layout "
            "migrations; a database requiring changes outside that policy "
            "requires an explicit recovery or reset decision."
        )


class StorageDowngradeRefusedError(StorageInitializationError):
    """Refusal to open a database that declares an unknown, likely newer catalog.

    The stored SQLite catalog contains objects this build does not declare.
    The database may hold a **newer** catalog written by a newer build of
    medre, so opening it with the declared catalog would require a schema
    downgrade. Automatic downgrades are never planned or executed: the
    refusal names both catalog states and preserves the database untouched.
    """

    def __init__(
        self,
        path: str | None,
        unexpected: list[str],
        *,
        stored_count: int,
        expected_count: int,
        expected_version: int,
    ) -> None:
        self.path = path
        self.unexpected = sorted(unexpected)
        self.stored_count = stored_count
        self.expected_count = expected_count
        self.expected_version = expected_version
        preview = ", ".join(self.unexpected[:6])
        if len(self.unexpected) > 6:
            preview += ", ..."
        path_hint = f" (database: {path})" if path else ""
        super().__init__(
            f"Storage catalog downgrade refused{path_hint}: the database "
            f"declares {stored_count} catalog object(s), including "
            f"{len(self.unexpected)} this build does not declare: "
            f"[{preview}]. This build declares {expected_count} catalog "
            f"object(s) at schema version {expected_version}. The database "
            "may hold a newer catalog written by a newer build of medre; "
            "no automatic schema downgrade is performed. Preserve the "
            "database, verify a backup, and use a compatible build that "
            "declares this catalog, or make an explicit recovery or reset "
            "decision."
        )

    @property
    def summary(self) -> str:
        """Compact single-line operator diagnostic for assessment output."""
        preview = ", ".join(self.unexpected[:4])
        if len(self.unexpected) > 4:
            preview += ", ..."
        return (
            f"automatic downgrade refused: {len(self.unexpected)} undeclared "
            f"catalog object(s) [{preview}]; this build declares schema "
            f"version {self.expected_version}"
        )


class SchemaValidationError(StorageError):
    """Raised when stored data does not conform to the expected schema."""


class ContentCeilingMismatchError(StorageError):
    """Raised when an admission deadline disagrees with the immutable ceiling.

    One content limit is represented consistently by the
    ``event_content_access_policies.hard_ceiling`` row and the mandatory
    ``event_content_dependencies.deadline``. An admission that would write a
    deadline other than the event's installed ceiling fails closed, and the
    whole admission transaction rolls back.
    """


# ---------------------------------------------------------------------------
# Event filter
# ---------------------------------------------------------------------------


CONVERSATION_MEMBERSHIP_STATES: frozenset[str] = frozenset(
    {"root", "resolved", "unresolved", "cycle"}
)
CONVERSATION_PROJECTION_STATUSES: frozenset[str] = frozenset(
    {"clean", "dirty", "rebuilding"}
)


@dataclass(frozen=True)
class ConversationMembership:
    """Derived conversation membership for one canonical event.

    Canonical events remain immutable ingress evidence.  This projection is
    the mutable, rebuildable view of the relation graph after late parents or
    native-reference mappings become available.

    ``resolution_state`` is one of ``root``, ``resolved``, ``unresolved``, or
    ``cycle``.  ``resolved_target_event_id`` records the relation target chosen
    by the deterministic first-resolvable-relation rule.
    """

    event_id: str
    root_event_id: str
    conversation_id: str
    resolved_target_event_id: str | None
    relation_type: str | None
    depth: int
    resolution_state: str

    def __post_init__(self) -> None:
        if self.resolution_state not in CONVERSATION_MEMBERSHIP_STATES:
            raise ValueError(
                f"invalid conversation resolution state: {self.resolution_state!r}"
            )
        if self.depth < 0:
            raise ValueError("conversation membership depth must be non-negative")
        if self.conversation_id != self.root_event_id:
            raise ValueError(
                "conversation_id must equal root_event_id in the current projection"
            )
        if self.resolution_state == "root":
            if self.root_event_id != self.event_id:
                raise ValueError("root membership must self-root")
            if self.resolved_target_event_id is not None:
                raise ValueError("root membership cannot have a resolved target")
            if self.relation_type is not None:
                raise ValueError("root membership cannot have a relation type")
            if self.depth != 0:
                raise ValueError("root membership depth must be zero")
        if self.resolution_state == "unresolved" and self.relation_type is None:
            raise ValueError("unresolved membership requires a relation type")
        if self.resolution_state in {"resolved", "cycle"}:
            if self.resolved_target_event_id is None:
                raise ValueError(
                    f"{self.resolution_state} membership requires a resolved target"
                )
            if self.relation_type is None:
                raise ValueError(
                    f"{self.resolution_state} membership requires a relation type"
                )
        if self.resolution_state == "resolved" and self.depth == 0:
            raise ValueError("resolved membership depth must be positive")
        if self.resolution_state == "cycle" and self.depth != 0:
            raise ValueError("cycle membership depth must be zero")


@dataclass(frozen=True)
class ConversationProjectionState:
    """Persisted startup-rebuild state for the derived projection."""

    projection_revision: int
    status: str
    last_event_id: str | None = None

    def __post_init__(self) -> None:
        if self.projection_revision < 1:
            raise ValueError("conversation projection revision must be positive")
        if self.status not in CONVERSATION_PROJECTION_STATUSES:
            raise ValueError(f"invalid conversation projection status: {self.status!r}")
        if self.status != "rebuilding" and self.last_event_id is not None:
            raise ValueError(
                "only rebuilding conversation projection state may carry progress"
            )


@dataclass
class EventFilter:
    """Criteria for querying events from the storage backend.

    All fields are optional; a value of ``None`` means *no restriction*
    for that dimension.

    Attributes
    ----------
    event_kinds:
        Restrict results to these event kind strings.
    source_adapters:
        Restrict results to events produced by these adapters.
    time_start:
        Earliest event timestamp (inclusive).
    time_end:
        Latest event timestamp (inclusive).
    limit:
        Maximum number of events to return.  Defaults to
        :data:`DEFAULT_QUERY_LIMIT` (``1000``).
    """

    event_kinds: list[str] | None = None
    source_adapters: list[str] | None = None
    time_start: datetime | None = None
    time_end: datetime | None = None
    limit: int = DEFAULT_QUERY_LIMIT


# ---------------------------------------------------------------------------
# Recovery paging surface (unresolved current delivery outcomes)
# ---------------------------------------------------------------------------

#: Default page size for :meth:`StorageBackend.query_unresolved_deliveries`.
DEFAULT_RECOVERY_PAGE_LIMIT: int = 50

#: Maximum accepted page size for unresolved-delivery recovery scans.
#: Limits above this are rejected rather than silently clamped so callers
#: notice when their paging assumption is wrong.
MAX_RECOVERY_PAGE_LIMIT: int = 500

#: Opaque page-cursor format version.  Bumping it invalidates old cursors.
_PAGE_CURSOR_VERSION: int = 1

#: Receipt statuses that represent an unresolved *failure* outcome for a
#: delivery lineage when they are its lifecycle-authoritative receipt.
#: ``queued`` means a new attempt is in flight (not a current failure);
#: ``sent`` and ``suppressed`` are resolved outcomes.
UNRESOLVED_RECEIPT_STATUSES: frozenset[str] = frozenset({"failed", "dead_lettered"})


@dataclass(frozen=True)
class UnresolvedDelivery:
    """One currently-unresolved delivery outcome.

    A row is produced only for the **lifecycle-authoritative receipt of a
    logical delivery** — one ``(event_id, delivery_plan_id, target_adapter,
    target_channel)`` identity — whose status is ``failed`` or
    ``dead_lettered``.  Outbox-backed delivery follows the outbox
    ``receipt_id`` pointer; outbox-less delivery follows append order.
    Retry and executed-replay receipts continue the same delivery, so a
    committed later success supersedes the earlier failure while a rejected
    stale-worker append does not.  ``replay_run_id`` partitions nothing; it
    is per-receipt provenance.

    Timestamps are ISO-8601 strings exactly as stored (UTC, ``+00:00``
    suffix); they are evidence fields, not parsed datetimes.
    """

    event_id: str
    event_kind: str
    source_adapter: str
    event_timestamp: str
    delivery_plan_id: str
    target_adapter: str
    target_channel: str | None
    route_id: str
    #: Source of the current receipt: ``"live"``, ``"retry"``, or
    #: ``"replay:<replay_run_id>"`` (provenance of the latest attempt,
    #: not a partition — executed replays continue the same delivery).
    attempt_source: str
    replay_run_id: str | None
    receipt_id: str
    receipt_sequence: int
    status: str
    failure_kind: str | None
    error: str | None
    attempt_number: int
    next_retry_at: str | None
    receipt_created_at: str
    outbox_id: str | None
    #: Outbox enrichment only — never acceptance evidence.
    outbox_status: str | None = None
    outbox_next_attempt_at: str | None = None


@dataclass(frozen=True)
class UnresolvedDeliveriesPage:
    """One bounded page of unresolved deliveries plus continuation state."""

    items: list[UnresolvedDelivery]
    limit: int
    has_more: bool
    #: Continuation token for the next page, or ``None`` when this page is
    #: the last.  Pass to :meth:`StorageBackend.query_unresolved_deliveries`
    #: as the ``cursor`` argument.
    next_cursor: str | None
    order: str = "receipt_sequence_asc"
    #: Pages are a live view of append-only evidence, not a snapshot:
    #: receipts appended between pages can change lineage outcomes.
    live_view: bool = True


def encode_page_cursor(after_sequence: int) -> str:
    """Encode a keyset position as an opaque continuation token."""
    import base64
    import json as _json

    payload = _json.dumps(
        {"v": _PAGE_CURSOR_VERSION, "after_sequence": int(after_sequence)},
        sort_keys=True,
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def decode_page_cursor(cursor: str) -> int:
    """Decode a continuation token produced by :func:`encode_page_cursor`.

    Returns
    -------
    int
        The ``after_sequence`` keyset position.

    Raises
    ------
    ValueError
        With an actionable message when the token is malformed, from an
        incompatible cursor version, or not a valid position.
    """
    import base64
    import json as _json

    try:
        payload = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        decoded = _json.loads(payload)
    except (ValueError, UnicodeError):
        raise ValueError(
            f"Malformed page cursor: {cursor!r}. Re-run the scan without "
            "--cursor and take the cursor printed with the previous page."
        ) from None
    if not isinstance(decoded, dict) or "v" not in decoded:
        raise ValueError(
            f"Malformed page cursor: {cursor!r}. Re-run the scan without "
            "--cursor and take the cursor printed with the previous page."
        )
    if decoded["v"] != _PAGE_CURSOR_VERSION:
        raise ValueError(
            f"Incompatible page cursor (version {decoded['v']!r}, expected "
            f"{_PAGE_CURSOR_VERSION}): {cursor!r}. Re-run the scan without "
            "--cursor to start from the first page."
        )
    after = decoded.get("after_sequence")
    if not isinstance(after, int) or isinstance(after, bool) or after < 0:
        raise ValueError(
            f"Malformed page cursor position: {after!r}. Re-run the scan "
            "without --cursor and take the cursor printed with the previous "
            "page."
        )
    return after


def attempt_source_label(source: str | None, replay_run_id: str | None) -> str:
    """Return a receipt's source with its replay run when applicable.

    ``source`` is the dispatch mechanism.  When a replay-origin run ID is
    present on either the initial replay attempt or a later retry, append it
    as provenance (for example ``"replay:<run_id>"`` or
    ``"retry:<run_id>"``). Live work never carries a replay run ID.
    """
    src, run_id = normalize_delivery_provenance(source or "live", replay_run_id)
    if run_id:
        return f"{src}:{run_id}"
    return src


# ---------------------------------------------------------------------------
# DeliveryOutboxItem
# ---------------------------------------------------------------------------


@dataclass
class DeliveryOutboxItem:
    """A single item in the local durable delivery outbox.

    Each item represents one delivery attempt for one target.  The outbox
    is operational work state — distinct from the evidence/audit log
    (:class:`DeliveryReceipt`).  Items are created after route/policy/loop/
    capacity acceptance and updated on each delivery attempt.

    Outbox statuses are:
    * ``pending`` — work exists but has not started.
    * ``in_progress`` — claimed by a worker for processing.
    * ``queued`` — handed to adapter-local queue (e.g. Meshtastic).
    * ``sent`` — local SDK/client send returned success (terminal).
    * ``retry_wait`` — transient failure, awaiting next attempt.
    * ``dead_lettered`` — retries exhausted or terminal failure (terminal).
    * ``cancelled`` — operator or shutdown cancelled (terminal).
    * ``abandoned`` — drain timeout or ambiguous loss (terminal).

    Attributes
    ----------
    outbox_id:
        Unique identifier (UUID).
    event_id:
        Canonical event ID to deliver.
    route_id:
        Route that triggered this delivery.
    delivery_plan_id:
        Delivery plan identifier.
    target_adapter:
        Target adapter name.
    target_channel:
        Target channel, if applicable.
    target_address:
        Hash of the route target's destination (``target.destination.destination_hash``)
        as set by the outbox manager during creation.  Stored as a stable
        identifier rather than a full address — the full address is reconstructed
        from the route + plan context when needed.
    attempt_number:
        Last finalized attempt, or zero for staged work never dispatched.
        While ``active_attempt`` is set the in-flight attempt is
        ``active_attempt``; receipt and native-packet attempts remain positive.
    active_attempt:
        The durably reserved in-flight attempt for this row, or ``None``.
        Retry dispatch reserves ``attempt_number + 1`` before invoking the
        transport; adapter callbacks carrying this number are admissible
        for the whole handoff, while callbacks for earlier attempts are
        stale.  Finalization commits the outcome at this number
        (advancing ``attempt_number`` and clearing the reservation) in one
        guarded storage transition.
    status:
        Current outbox status.
    failure_kind:
        Failure classification from the most recent attempt, if any.
    failure_kind_detail:
        More specific failure detail, if any.
    next_attempt_at:
        ISO-8601 timestamp for next scheduled attempt (``retry_wait`` only).
    created_at:
        ISO-8601 timestamp of creation.
    updated_at:
        ISO-8601 timestamp of last update.
    last_attempt_at:
        ISO-8601 timestamp of most recent delivery attempt.
    locked_at:
        ISO-8601 timestamp when the item was claimed/locked.
    lease_until:
        ISO-8601 timestamp when the current lease expires.
    worker_id:
        Identifier of the worker holding the lease.
    payload_hash:
        Hash of render inputs, for change detection after restart.
    receipt_id:
        Most recent persisted delivery receipt linked to this outbox row.  If an
        attempt fails before producing a receipt, the prior receipt remains as
        the lineage anchor while ``attempt_number`` advances.
    parent_receipt_id:
        Previous receipt ID in retry lineage.
    error_summary:
        Sanitised, capped error string from the most recent attempt.
    dispatch_source:
        Durable dispatch origin of the row's current/effective attempt
        (``"live"``, ``"replay"``, or ``"retry"``).  Initial admission stores
        live versus replay independently of ``replay_run_id`` so unnamed replay
        remains attributable before its first receipt exists.  Reserving an
        attempt records ``"live"`` for the first reservation from zero and
        ``"retry"`` for later live-origin reservations, atomically with
        ``active_attempt``; a replay-origin row keeps ``"replay"`` so its
        content authority (the still-live source admission hold) survives the
        retry lane, and the value survives queue handoff after the reservation
        is consumed.  ``None`` is permitted only on transient
        pre-storage construction; storage canonicalizes it at admission.
    replay_run_id:
        Non-empty replay execution identifier that durably owns this delivery
        generation.  It is provenance/idempotency metadata, not part of
        :class:`DeliveryIdentity`.  ``None`` for live work and replays without
        an explicit run ID.
    metadata:
        JSON-safe dict for non-secret transport-neutral details.
    """

    outbox_id: str
    event_id: str
    route_id: str
    delivery_plan_id: str
    target_adapter: str
    target_channel: str | None = None
    target_address: str | None = None
    attempt_number: int = 1
    active_attempt: int | None = None
    status: str = "pending"
    failure_kind: str | None = None
    failure_kind_detail: str | None = None
    next_attempt_at: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    last_attempt_at: str | None = None
    locked_at: str | None = None
    lease_until: str | None = None
    worker_id: str | None = None
    payload_hash: str | None = None
    receipt_id: str | None = None
    parent_receipt_id: str | None = None
    error_summary: str | None = None
    dispatch_source: DeliverySource | None = None
    replay_run_id: str | None = None
    metadata: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        """Normalize durable replay provenance at the value boundary."""
        self.replay_run_id = normalize_replay_run_id(self.replay_run_id)
        if self.dispatch_source is not None:
            source, run_id = normalize_delivery_provenance(
                self.dispatch_source, self.replay_run_id
            )
            self.dispatch_source = source
            self.replay_run_id = run_id

    @property
    def is_terminal(self) -> bool:
        """Return ``True`` if the status is a terminal (non-recoverable) state."""
        return _get_is_terminal_outbox_status()(self.status)

    @property
    def is_claimable(self) -> bool:
        """Return ``True`` if this item is in a *directly*-claimable status.

        This property reflects **direct** claimability only: items whose
        ``status`` is ``pending`` or ``retry_wait`` can be claimed
        immediately by any worker via :meth:`claim_due_outbox_items`.

        Items in ``in_progress`` or ``queued`` are **not** directly
        claimable, but *may* become reclaimable through storage-level
        queries that check for lease expiry (``in_progress`` whose
        ``lease_until`` has passed) or staleness (``queued`` whose
        ``updated_at`` is older than a grace threshold).  Those reclaim
        paths are entirely storage-query-dependent and are **not**
        reflected by this property.

        Returns
        -------
        bool
        """
        return _get_is_claimable_outbox_status()(self.status)


#: Snapshot shape version of the frozen outbox dispatch context document in
#: ``delivery_outbox_snapshots``.  The writer stamps this value; readers fail
#: closed on any other version instead of guessing the document's shape.
OUTBOX_DISPATCH_SNAPSHOT_VERSION: int = 1

#: Closed vocabulary of frozen snapshot shapes.  ``staged`` documents hold the
#: serialized ``OutboxDispatchContext`` members (route, plan, routing);
#: ``direct`` documents hold the reduced route-decision/destination context.
OUTBOX_DISPATCH_SNAPSHOT_KINDS: frozenset[str] = frozenset({"staged", "direct"})


@dataclass(frozen=True, slots=True)
class OutboxDispatchSnapshotWrite:
    """Frozen dispatch context to persist atomically with one outbox row.

    *kind* selects the document shape (``staged`` or ``direct``); *context*
    is the JSON-safe frozen document.  The storage layer writes the snapshot
    row inside the outbox-creation transaction, keyed by the exact outbox
    identity with the row's committed creation generation.
    """

    kind: str
    context: dict[str, Any]

    def __post_init__(self) -> None:
        if self.kind not in OUTBOX_DISPATCH_SNAPSHOT_KINDS:
            raise ValueError(
                f"unknown outbox snapshot kind {self.kind!r}; "
                f"expected one of {sorted(OUTBOX_DISPATCH_SNAPSHOT_KINDS)}"
            )
        if not isinstance(self.context, dict):
            raise ValueError("outbox snapshot context must be a JSON-safe mapping")


@dataclass(frozen=True, slots=True)
class OutboxDispatchSnapshot:
    """Composed frozen dispatch context read under the exact outbox identity.

    Metadata-only outbox projections never return snapshot bytes; this typed
    read is the only access path.  *attempt_number* is the creation generation
    recorded at write time, *kind* selects the document shape, and *context*
    is the decoded frozen document.  Absent snapshots return ``None`` from the
    storage read; malformed or unknown-version snapshots fail closed.
    """

    outbox_id: str
    attempt_number: int
    snapshot_version: int
    kind: str
    context: dict[str, Any]


@dataclass(frozen=True, slots=True)
class OutboxRouteRetryBoundsWrite:
    """Content-free retry bounds to persist atomically with one outbox row.

    Captured at admission from the accepted route's resolved retry policy.
    The values are policy arithmetic facts only: they never carry message
    content or content-derived bytes and they never authorize a transport
    dispatch.  Zero ``backoff_base`` or ``max_delay_seconds`` is a legitimate
    resolved shape (radio routes schedule from transport retry hints instead
    of exponential backoff), so the real values persist and only negative
    arithmetic or a sub-one attempt budget is refused.
    """

    max_attempts: int
    backoff_base: float
    max_delay_seconds: float
    jitter: bool

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("route retry bounds require max_attempts >= 1")
        if self.backoff_base < 0:
            raise ValueError("route retry bounds require backoff_base >= 0")
        if self.max_delay_seconds < 0:
            raise ValueError("route retry bounds require max_delay_seconds >= 0")


@dataclass(frozen=True, slots=True)
class OutboxRouteRetryBounds:
    """Persisted admission-time retry bounds for one exact outbox generation.

    Read back after ceiling enforcement has retired the frozen dispatch
    context so post-erasure reconciliation uses the route's own historic
    limits instead of any current configuration. Absence (``None`` from the
    storage read) is the standing fact that the generation was admitted
    without resolved route bounds; such rows reconcile without bounds and
    never reconstruct policy from current configuration.
    """

    outbox_id: str
    max_attempts: int
    backoff_base: float
    max_delay_seconds: float
    jitter: bool


@dataclass(frozen=True, slots=True)
class DeferredHandoffFinalization:
    """Validated command for one atomic deferred-hand-off completion.

    The sent receipt is the source of truth for delivery identity and outbox
    generation. A native reference is committed in the same transaction when
    the transport supplies a native message ID; transports that prove hand-off
    without assigning one may leave ``native_ref`` as ``None``.
    """

    receipt: DeliveryReceipt
    native_ref: NativeMessageRef | None = None

    def __post_init__(self) -> None:
        """Reject evidence that cannot identify the same outbound sent attempt.

        Raise ``ValueError`` for an invalid sent receipt, an incomplete delivery
        identity or generation, or a native reference that disagrees with the
        receipt's event, adapter, or message ID. The native channel is transport
        evidence and may differ from route-level ``target_channel`` when the
        adapter resolves a default channel or translates a route alias.
        """
        receipt = self.receipt
        native_ref = self.native_ref
        if native_ref is not None and native_ref.direction != "outbound":
            raise ValueError(
                "deferred hand-off finalization requires an outbound native ref"
            )
        if receipt.receipt_kind != "attempt" or receipt.status != "sent":
            raise ValueError(
                "deferred hand-off finalization requires sent attempt evidence"
            )
        if not receipt.receipt_id:
            raise ValueError("deferred sent receipt requires receipt_id")
        if not receipt.outbox_id:
            raise ValueError("deferred sent receipt requires outbox_id")
        if not delivery_identity(receipt).complete:
            raise ValueError(
                "deferred sent receipt requires complete delivery identity"
            )
        if receipt.attempt_number < 1:
            raise ValueError("deferred sent receipt attempt_number must be >= 1")
        if native_ref is None:
            if receipt.adapter_message_id is not None:
                raise ValueError(
                    "sent receipt with adapter_message_id requires a native_ref"
                )
        else:
            if receipt.adapter_message_id is None:
                raise ValueError(
                    "native_ref requires adapter_message_id on the sent receipt"
                )
            if native_ref.event_id != receipt.event_id:
                raise ValueError("native_ref.event_id must match receipt.event_id")
            if native_ref.adapter != receipt.target_adapter:
                raise ValueError("native_ref.adapter must match receipt.target_adapter")
            if native_ref.native_message_id != receipt.adapter_message_id:
                raise ValueError(
                    "native_ref.native_message_id must match receipt.adapter_message_id"
                )

    @property
    def identity(self) -> DeliveryIdentity:
        """Full event-scoped identity derived from sent evidence."""
        return delivery_identity(self.receipt)

    @property
    def outbox_id(self) -> str:
        """Outbox row guarded by this command."""
        assert self.receipt.outbox_id is not None
        return self.receipt.outbox_id

    @property
    def attempt_number(self) -> int:
        """Exact outbox generation guarded by this command."""
        return self.receipt.attempt_number


@dataclass(frozen=True, slots=True)
class TerminalOutboxFinalization:
    """Validated command for one atomic terminal outbox commit.

    The lifecycle receipt is the source of truth for delivery identity,
    terminal status, outbox generation, failure classification, and immutable
    evidence.  Callers therefore cannot provide parallel scalar identity fields
    that disagree with the evidence being committed.  ``attempt_receipt`` is
    present only when this transaction is also introducing the causative failed
    dispatch attempt. Enabling ``require_unsubmitted_replay`` limits the
    transition to an owned replay generation without attempt evidence.

    The optional ``expected_*`` evidence guards fence the terminal transition
    to the exact-attempt evidence revision the caller read: observation count,
    receipt count, checkpoint revision, and observation-scope revision. When
    any guard is set, the transition commits only if the stored attempt still
    shows exactly the observed evidence.
    """

    lifecycle_receipt: DeliveryReceipt
    attempt_receipt: DeliveryReceipt | None = None
    expected_worker_id: str | None = None
    require_unsubmitted_replay: bool = False
    expected_observation_count: int | None = None
    expected_receipt_count: int | None = None
    expected_checkpoint_revision: int | None = None
    expected_observation_scope_revision: int | None = None

    def __post_init__(self) -> None:
        """Reject terminal evidence without a valid delivery and attempt link.

        Raise ``ValueError`` unless the lifecycle receipt identifies a complete,
        positive-numbered terminal outbox attempt. A supplied failed-attempt
        receipt must identify that same attempt, and the lifecycle receipt must
        name it as its direct parent.
        """
        receipt = self.lifecycle_receipt
        if receipt.receipt_kind != "lifecycle":
            raise ValueError("terminal outbox finalization requires lifecycle evidence")
        if receipt.status not in {"dead_lettered", "cancelled", "abandoned"}:
            raise ValueError(
                "terminal outbox finalization requires an error-terminal lifecycle "
                f"status, got {receipt.status!r}"
            )
        if not receipt.outbox_id:
            raise ValueError("terminal lifecycle receipt requires outbox_id")
        if not receipt.receipt_id:
            raise ValueError("terminal lifecycle receipt requires receipt_id")
        if not delivery_identity(receipt).complete:
            raise ValueError(
                "terminal lifecycle receipt requires complete delivery identity"
            )
        if receipt.attempt_number < 1:
            raise ValueError("terminal lifecycle receipt attempt_number must be >= 1")

        for guard_field in (
            "expected_observation_count",
            "expected_receipt_count",
            "expected_observation_scope_revision",
        ):
            guard_value = getattr(self, guard_field)
            if guard_value is not None and guard_value < 0:
                raise ValueError(f"{guard_field} must be non-negative when set")
        if (
            self.expected_checkpoint_revision is not None
            and self.expected_checkpoint_revision < -1
        ):
            raise ValueError(
                "expected_checkpoint_revision must be -1 or greater when set"
            )

        attempt = self.attempt_receipt
        if self.require_unsubmitted_replay and (
            receipt.source != "replay"
            or receipt.status != "cancelled"
            or attempt is not None
            or not self.expected_worker_id
        ):
            raise ValueError(
                "unsubmitted replay finalization requires an owned cancelled replay"
            )
        if attempt is None:
            return
        if attempt.receipt_kind != "attempt":
            raise ValueError("attempt_receipt must be attempt evidence")
        if not attempt.receipt_id:
            raise ValueError("terminal attempt_receipt requires receipt_id")
        if attempt.status != "failed":
            raise ValueError("terminal attempt_receipt must have status='failed'")
        if (
            delivery_identity(attempt) != delivery_identity(receipt)
            or attempt.outbox_id != receipt.outbox_id
            or attempt.attempt_number != receipt.attempt_number
            or receipt.parent_receipt_id != attempt.receipt_id
        ):
            raise ValueError(
                "terminal lifecycle receipt must be linked to the same delivery "
                "attempt as attempt_receipt"
            )

    @property
    def identity(self) -> DeliveryIdentity:
        """Full event-scoped identity derived from lifecycle evidence."""
        return delivery_identity(self.lifecycle_receipt)

    @property
    def outbox_id(self) -> str:
        """Outbox row guarded by this command."""
        assert self.lifecycle_receipt.outbox_id is not None
        return self.lifecycle_receipt.outbox_id

    @property
    def attempt_number(self) -> int:
        """Exact outbox generation guarded by this command."""
        return self.lifecycle_receipt.attempt_number

    @property
    def terminal_status(self) -> str:
        """Terminal outbox status derived from lifecycle evidence."""
        return self.lifecycle_receipt.status

    @property
    def failure_kind(self) -> str | None:
        """Failure classification derived from lifecycle evidence."""
        return self.lifecycle_receipt.failure_kind

    @property
    def error_summary(self) -> str | None:
        """Return up to 512 error characters for the outbox, or ``None``."""
        error = self.lifecycle_receipt.error
        return error[:512] if error else None


# ---------------------------------------------------------------------------
# Guarantees
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StorageGuarantees:
    """Behavioural guarantees advertised by a storage backend.

    Callers may inspect these at runtime to decide whether a particular
    backend satisfies their consistency requirements.

    Attributes
    ----------
    durable:
        Written data survives process restarts.
    ordered:
        Events can be read back in append order.
    transactional:
        Multiple writes can be grouped atomically.
    concurrent_reads:
        The backend supports concurrent read operations.
    concurrent_writes:
        The backend supports concurrent write operations.
    """

    durable: bool = True
    ordered: bool = False
    transactional: bool = True
    concurrent_reads: bool = True
    concurrent_writes: bool = False


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@runtime_checkable
class StorageBackend(Protocol):
    """Protocol defining the interface all storage backends must implement.

    Every method is async to allow implementations that perform I/O
    (network databases, remote APIs, …) without blocking the event loop.

    Contractual guarantees
    ----------------------
    Events are append-only.  Delivery receipts are append-only.
    Native refs are idempotent.  Relations queryable by event_id.
    Query results ordered by timestamp ascending.
    """

    # -- Event CRUD ---------------------------------------------------------
    # Authority: create (append-only).  Canonical events are ingress facts;
    # once appended they are never updated or deleted by runtime code.

    async def append(self, event: CanonicalEvent) -> None:
        """Persist a canonical event together with its inline relations.

        Authority: **create** (append-only).  Raises
        :class:`DuplicateEventError` when *event.event_id* already exists
        in the store. A supplied ``message.file`` descriptor must be
        unavailable because this method does not admit bytes.
        """
        ...

    async def get(self, event_id: str) -> CanonicalEvent | None:
        """Retrieve a content-free identity projection, never retained bytes.

        Authority: **list/get** (metadata-only). Returns ``None`` for absent
        identities. Full-event reads require a scoped ingress/outbox owner.
        """
        ...

    async def get_metadata(self, event_id: str) -> CanonicalEvent | None:
        """Return metadata identity without body, excerpt or opaque payload bytes."""
        ...

    def query_metadata(
        self, event_filter: EventFilter
    ) -> AsyncGenerator[CanonicalEvent, None]:
        """Return bounded metadata-only event projections."""
        ...

    async def list_event_ids_page(
        self, *, after_event_id: str | None, limit: int
    ) -> list[str]:
        """Return a bounded lexicographic page of canonical event IDs."""
        ...

    def query(self, event_filter: EventFilter) -> AsyncGenerator[CanonicalEvent, None]:
        """Yield metadata-only events matching *event_filter*.

        Authority: **list/get** (metadata-only).  Implementations use
        ``async def`` with ``yield`` (async generator).  The protocol
        declares this as a regular ``def`` returning
        :class:`AsyncGenerator` because calling an async generator function
        returns an ``AsyncGenerator`` directly, not a ``Coroutine`` wrapping
        one.
        """
        ...

    async def read_reply_context(
        self, event_id: str, *, now: datetime | None = None
    ) -> ReplyContextRead:
        """Borrow canonical quote text; sender metadata requires live source authority."""
        ...

    async def read_event_for_replay(
        self, event_id: str, *, now: datetime | None = None
    ) -> AuthorizedEventRead:
        """Owner-checked full replay read, without acquiring retention."""
        ...

    async def read_event_for_ingress(
        self, event_id: str, *, now: datetime | None = None
    ) -> AuthorizedEventRead:
        """Authorized full-event read for a live durable ingress owner."""
        ...

    async def read_event_for_outbox(
        self, event_id: str, outbox_id: str, *, now: datetime | None = None
    ) -> AuthorizedEventRead:
        """Authorized full-event read for one durable delivery generation."""
        ...

    async def authorize_native_submission(
        self,
        event_id: str,
        outbox_id: str,
        *,
        worker_id: str,
        attempt_number: int,
        now: datetime | None = None,
    ) -> bool:
        """Fence native start by the exact live worker, attempt and lease."""
        ...

    async def observe_effective_dispatch_bound(
        self, event_id: str, outbox_id: str
    ) -> EffectiveDispatchBound | None:
        """Return the earliest applicable dispatch-start bound, or ``None``.

        Read-only metadata observation of the same authoritative rows the
        native-submission fence checks: the immutable event ceiling, the
        frozen plan deadline riding the row's dispatch snapshot, and the
        adopted target dependency deadline. ``None`` means no bound is
        installed and the dispatch-start fence stays dormant. A present but
        malformed bound raises rather than being treated as an absent bound.
        This is not an authorization; native starts still fence through
        :meth:`authorize_native_submission`.
        """
        ...

    # -- Content lifecycle --------------------------------------------------

    async def collect_event_content(
        self,
        event_id: str,
        *,
        dry_run: bool = True,
        retention_epoch: int | None = None,
    ) -> dict[str, Any]:
        """Preview or atomically collect a classified, owner-free core subset.

        This never deletes immutable delivery facts, native state or external
        copies. A dry-run is a snapshot, not permission for a later mutation.
        When invoked by the automatic worker, ``retention_epoch`` fences
        the write to the newest activation and its admission boundary.
        """
        ...

    # -- Durable ingress -----------------------------------------------------

    async def admit_ingress(
        self,
        event: CanonicalEvent,
        inbound_ref: NativeMessageRef | None,
        provenance: IngressProvenance,
        *,
        suppress_routing: bool = False,
        attachment: InboundAttachmentContent | None = None,
        attachment_limits: AttachmentLimits | None = None,
        content_deadline: datetime | None = None,
    ) -> AdmissionResult:
        """Atomically persist event, native identity, and pending work.

        When *attachment* bytes are supplied, the event's content blob,
        event/content association, and payload descriptor rewrite commit in
        the same transaction, bounded by *attachment_limits*. For a new
        event without bytes, a supplied ``message.file`` descriptor must be
        unavailable. A duplicate returns the original admission.

        When *content_deadline* is supplied, the mandatory content
        dependency deadline and the immutable event ceiling row commit in
        the same transaction, and a mismatched installed ceiling refuses
        the admission.

        Authority: **create** (atomic).
        """
        ...

    async def load_attachment_content(
        self, event_id: str, content_ref: str
    ) -> StoredAttachmentContent:
        """Return verified retained attachment bytes for one event.

        Authority: **list/get** (read-only, association-scoped, integrity
        verified).  Raises
        :class:`~medre.core.ingress.content.AttachmentContentUnavailableError`
        with a stable reason; never refetches or substitutes.
        """
        ...

    async def attachment_retained_bytes(self) -> int:
        """Return the total size of unique retained attachment bytes.

        Authority: **list/get** (read-only diagnostics).
        """
        ...

    async def put_adapter_checkpoint(
        self,
        adapter_id: str,
        stream: str,
        cursor: str,
        *,
        metadata_json: str = "{}",
    ) -> None:
        """Persist an application-owned adapter stream cursor.

        Authority: **create/update**.
        """
        ...

    async def get_adapter_checkpoint(
        self, adapter_id: str, stream: str
    ) -> AdapterCheckpoint | None:
        """Return the last committed cursor for an adapter stream.

        Authority: **list/get** (read-only).
        """
        ...

    async def claim_ingress_work(
        self,
        *,
        worker_id: str,
        limit: int = 25,
        lease_seconds: float = 30.0,
    ) -> list[IngressWorkItem]:
        """Atomically claim pending or lease-expired ingress work.

        Authority: **claim** (atomic).
        """
        ...

    async def complete_ingress_work(self, event_id: str, *, worker_id: str) -> bool:
        """Mark owned durable ingress work complete.

        Authority: **mark** (status transition). Returns whether ownership
        still matched and the transition applied.
        """
        ...

    async def release_ingress_work(
        self, event_id: str, *, worker_id: str, error: str
    ) -> bool:
        """Release failed durable ingress work for a later retry.

        Authority: **mark** (status transition).
        """
        ...

    async def defer_ingress_work(
        self, event_id: str, *, worker_id: str, error: str
    ) -> bool:
        """Return operationally deferred ingress work to pending.

        Unlike :meth:`release_ingress_work`, this transition MUST undo the
        current claim's attempt increment so capacity/shutdown deferrals do not
        consume the poison-work processing-failure budget.

        Authority: **mark** (status transition).
        """
        ...

    async def fail_ingress_work(
        self, event_id: str, *, worker_id: str, error: str
    ) -> bool:
        """Mark owned durable ingress work terminally failed.

        Authority: **mark** (status transition).
        """
        ...

    async def renew_ingress_work_lease(
        self, event_id: str, *, worker_id: str, lease_seconds: float
    ) -> bool:
        """Renew an owned processing lease.

        Authority: **claim** (atomic lease maintenance).
        """
        ...

    async def count_ingress_work_by_status(self) -> dict[str, int]:
        """Return durable ingress work counts grouped by status.

        Authority: **list/get** (read-only).
        """
        ...

    # -- Native ref correlation ---------------------------------------------
    # Authority: create (idempotent).  Native refs are transport correlation
    # facts — they record which native message maps to which canonical event.
    # Same native identity must not silently remap to a different canonical
    # event (first-writer-wins).

    async def store_native_ref(self, ref: NativeMessageRef) -> None:
        """Persist a native-to-canonical message mapping.

        Authority: **create** (idempotent).  Duplicate triples are silently
        ignored.
        """
        ...

    async def resolve_native_ref(
        self,
        adapter: str,
        native_channel_id: str | None,
        native_message_id: str,
    ) -> str | None:
        """Look up the canonical event ID for a native message reference.

        Authority: **list/get** (read-only).  Returns ``None`` when no
        mapping exists for the given triple.
        """
        ...

    async def get_native_ref(
        self,
        adapter: str,
        native_channel_id: str | None,
        native_message_id: str,
        *,
        metadata_only: bool = False,
    ) -> NativeMessageRef | None:
        """Return the stored NativeMessageRef for the given triple.

        Authority: **list/get** (read-only).  Returns ``None`` when no
        mapping exists for the given triple.

        Parameters
        ----------
        adapter:
            Transport adapter name.
        native_channel_id:
            Channel identifier within the adapter.  ``None`` for
            channelless transports (e.g. Meshtastic, LXMF).
        native_message_id:
            Adapter-native message identifier.
        """
        ...

    async def list_native_refs_for_event(
        self,
        event_id: str,
        *,
        metadata_only: bool = False,
    ) -> list[NativeMessageRef]:
        """Return all native message refs for a specific event.

        Authority: **list/get** (read-only).  Native refs are ordered by
        ``created_at`` ascending.
        """
        ...

    # -- Relations ----------------------------------------------------------
    # Authority: create.  Relations are appended alongside events and never
    # updated or deleted.

    async def store_relation(self, event_id: str, relation: EventRelation) -> None:
        """Persist a single relation for an existing event.

        Authority: **create**.
        """
        ...

    async def list_relations(self, event_id: str) -> list[EventRelation]:
        """Return all relations belonging to *event_id*.

        Authority: **list/get** (read-only).
        """
        ...

    async def list_relation_sources(self, target_event_id: str) -> list[str]:
        """Return event IDs whose relations target *target_event_id*.

        Authority: **list/get** (read-only).  Each source event ID appears
        once, ordered by the first matching relation row.
        """
        ...

    async def list_relation_sources_for_native_ref(
        self,
        adapter: str,
        native_channel_id: str | None,
        native_message_id: str,
    ) -> list[str]:
        """Return relation-source events targeting one native identity.

        Authority: **list/get** (read-only).  This reverse lookup lets a
        derived conversation projection repair children when a previously
        unresolved native target later becomes known.
        """
        ...

    # -- Conversation projection -------------------------------------------

    async def put_conversation_membership(
        self, membership: ConversationMembership
    ) -> bool:
        """Create or replace one derived conversation-membership row.

        Authority: **derived update**.  Returns ``True`` only when the
        projection content changed.  Canonical event rows are never updated.
        """
        ...

    async def get_conversation_membership(
        self, event_id: str
    ) -> ConversationMembership | None:
        """Return current derived conversation membership for *event_id*."""
        ...

    async def get_conversation_projection_state(
        self,
    ) -> ConversationProjectionState | None:
        """Return the persisted projection startup/rebuild state."""
        ...

    async def put_conversation_projection_state(
        self, state: ConversationProjectionState
    ) -> None:
        """Persist the singleton projection startup/rebuild state."""
        ...

    # -- Post-handoff delivery observations --------------------------------
    # Authority: append/list.  Observations are immutable transport evidence
    # tied to an exact durable delivery attempt.  They never mutate receipt
    # or outbox lifecycle state.

    async def append_delivery_observation(
        self, observation: DeliveryObservation
    ) -> bool:
        """Append one observation, idempotent by ``observation_id``.

        Returns ``True`` when a new row was created and ``False`` when the
        observation ID already exists or the outbox attempt is no longer
        admissible.
        """
        ...

    async def append_radio_packet_observation(
        self, observation: DeliveryObservation
    ) -> bool:
        """Append a packet-scoped native observation at its original attempt.

        This storage-owned path validates the original accepted packet and
        immutable parent identity atomically. Later retry generations do not
        invalidate genuine delayed radio observations. It never promotes the
        parent or authenticates the adapter's native observation source.
        """
        ...

    async def list_delivery_observations_for_event(
        self, event_id: str, *, metadata_only: bool = False
    ) -> list[DeliveryObservation]:
        """Return post-handoff observations for an event in append order."""
        ...

    async def list_delivery_observations_for_outbox(
        self, outbox_id: str, *, metadata_only: bool = False
    ) -> list[DeliveryObservation]:
        """Return observations for an exact outbox item in append order."""
        ...

    # -- Receipts -----------------------------------------------------------
    # Authority: append (append-only).  Delivery receipts are historical
    # delivery evidence — once appended they are never updated or deleted
    # by runtime code.  The sequence column provides strict chronological
    # ordering.

    async def append_receipt(self, receipt: DeliveryReceipt) -> None:
        """Append a delivery receipt record.

        Authority: **append** (append-only).  Every call creates a new row.
        Existing receipt rows are never updated or deleted.

        The receipt's ``source`` field records the dispatch mechanism
        (``"live"``, ``"replay"``, or ``"retry"``). ``replay_run_id`` is
        orthogonal origin provenance: an initial named replay carries it and
        later RetryWorker attempts preserve it. The ``target_channel`` field
        records the channel the event was delivered to, enabling retry
        reconstruction.
        """
        ...

    async def finalize_deferred_handoff(
        self,
        command: DeferredHandoffFinalization,
    ) -> bool:
        """Atomically finalize one deferred delivery attempt.

        Implementations MUST commit the optional outbound native ref, sent
        receipt, and exact full-identity outbox ``queued|in_progress -> sent``
        transition in one transaction. Return ``False`` when the guarded
        outbox attempt is no longer finalizable; in that case no writes commit.
        """
        ...

    async def finalize_outbox_terminal(
        self,
        command: TerminalOutboxFinalization,
    ) -> bool:
        """Atomically finalize one terminal queue outcome.

        Implementations MUST commit an immutable lifecycle receipt whose
        status determines the guarded outbox ``queued|in_progress -> terminal``
        transition in one transaction. When ``command.attempt_receipt`` is
        supplied (for a
        queue callback that newly proves the dispatch failed), that attempt
        receipt MUST commit in the same transaction before the lifecycle
        receipt. Implementations re-check the exact attempt at write time
        (row identity, ``attempt_number``, eligible status).  Return
        ``False`` when the guarded attempt no longer qualifies — stale
        callback, duplicate notification, or a competing attempt/state
        change won — in which case neither write may commit. When the command
        carries ``expected_worker_id``, implementations MUST additionally fence
        the transition to that current owner.
        """
        ...

    async def delivery_status(
        self,
        identity: DeliveryIdentity,
    ) -> DeliveryReceipt | None:
        """Return the lifecycle-authoritative receipt for one delivery identity.

        Authority: **list/get** (read-only). ``DeliveryIdentity`` is the same
        complete event-scoped key used by historical reads and resolved
        snapshots. For outbox-backed delivery, exact ``(outbox_id, receipt_id)``
        pointer equality selects eligible evidence and mutable outbox generation
        ranks committed attempts. Outbox-less lineages retain durable append
        order as their projection rule.
        """
        ...

    async def list_receipts_for_delivery(
        self,
        identity: DeliveryIdentity,
    ) -> list[DeliveryReceipt]:
        """Return one delivery identity's immutable receipt history.

        Authority: **list/get** (read-only). ``DeliveryIdentity`` is the
        complete lifecycle key, including normalized channel scope, so
        historical reads cannot merge sibling channels, adapters, plans, or
        canonical events. Receipts are ordered by attempt then append sequence.
        """
        ...

    async def list_receipts_for_outbox(
        self,
        outbox_id: str,
    ) -> list[DeliveryReceipt]:
        """Return immutable receipt history for one exact outbox ID.

        Authority: **list/get** (read-only). This query is intentionally scoped
        only by ``outbox_id`` so provenance validation can observe contradictory
        event/plan/adapter/channel fields instead of losing malformed evidence
        to a wider identity predicate. Receipts are ordered by attempt then
        append sequence. Raise ``ValueError`` for an empty outbox ID.
        """
        ...

    async def list_receipts_by_replay_run(
        self,
        run_id: str,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryReceipt]:
        """Return all receipts produced by a specific replay run.

        Authority: **list/get** (read-only). Receipts are ordered by
        ``sequence`` ascending. All receipts carrying the given
        ``replay_run_id`` are returned, including later ``source='retry'``
        attempts that preserve replay-origin provenance. Returns an empty list
        when no receipts match.
        """
        ...

    async def list_receipts_for_event(
        self,
        event_id: str,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryReceipt]:
        """Return all delivery receipts for a specific event.

        Authority: **list/get** (read-only).  Receipts are ordered by
        ``sequence`` ascending, which reflects the chronological append
        order across all delivery plans and adapters for this event.
        """
        ...

    async def query_unresolved_deliveries(
        self,
        *,
        cursor: str | None = None,
        since_event_time: str | None = None,
        limit: int = DEFAULT_RECOVERY_PAGE_LIMIT,
        metadata_only: bool = False,
    ) -> UnresolvedDeliveriesPage:
        """Return one bounded page of currently-unresolved deliveries.

        Authority: **list/get** (read-only).  A delivery is included when
        its **lifecycle-authoritative receipt** has status ``failed`` or
        ``dead_lettered``.  A logical delivery is one ``(event_id,
        delivery_plan_id, target_adapter, target_channel)`` identity (NULL and
        ``''`` channels grouped together); retry and executed-replay receipts
        continue that same delivery.  Outbox-backed delivery uses the outbox
        ``receipt_id`` pointer as current-state authority, while outbox-less
        delivery uses durable append order, so:

        * a committed later ``sent``/``queued`` receipt from live, retry, or an
          executed replay **supersedes** the delivery's earlier failure,
        * a stale-worker receipt whose guarded outbox transition was rejected
          remains historical and does **not** become current by append order,
        * successes of a different target, channel, plan, or event never
          hide a failure; ``replay_run_id`` is provenance, not a
          partition,
        * a historical failed receipt is never by itself a current
          failure, and dry-run replays (which append no receipts) can
          fabricate neither success nor failure.

        Ordering is by the authoritative unresolved receipt's ``sequence``
        ascending (oldest unresolved evidence first), keyset-paginated via
        *cursor*.
        No OFFSET scan and no unconditional global COUNT are performed;
        ``has_more``/``next_cursor`` come from a ``limit + 1`` probe.
        Pages are a live view of append-only evidence, not a snapshot.

        Parameters
        ----------
        cursor:
            Opaque continuation token from a previous page's
            ``next_cursor`` (see :func:`decode_page_cursor`).
        since_event_time:
            Inclusive lower bound on the **canonical event timestamp**
            (``canonical_events.timestamp``, UTC ISO-8601 with ``+00:00``
            offset) — distinct from receipt creation time.
        limit:
            Page size; must satisfy
            ``1 <= limit <= MAX_RECOVERY_PAGE_LIMIT``.

        Raises
        ------
        ValueError
            If *limit* is out of range or *cursor* is malformed or
            incompatible.
        """
        ...

    async def list_all_receipts(
        self,
        limit: int = 10_000,
        offset: int = 0,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryReceipt]:
        """Return all delivery receipts in sequence order for global analysis.

        Authority: **list/get** (read-only).  Derived/read-only view used
        for operator inspection and diagnostic analysis.

        Used for global convergence and diagnostic analysis across all
        events and delivery plans.  Results are ordered by ``sequence``
        ascending for deterministic output.

        The default limit (10,000) is higher than the standard query
        limit (1,000) to accommodate typical operational databases.
        Callers working with larger databases should use explicit
        pagination via ``limit`` and ``offset``.
        """
        ...

    # -- Counts -------------------------------------------------------------
    # Authority: list/get (read-only).  All count methods are pure queries.

    async def count_events(self) -> int:
        """Return the total number of persisted canonical events."""
        ...

    async def count_delivery_observations(self) -> int:
        """Return the total number of post-handoff delivery observations."""
        ...

    async def count_receipts(self) -> int:
        """Return the total number of delivery receipt rows."""
        ...

    async def count_native_refs(self) -> int:
        """Return the total number of native message ref records."""
        ...

    async def count_receipts_by_source(self, source: str) -> int:
        """Return the number of delivery receipts matching *source*."""
        ...

    async def count_replay_runs(self) -> int:
        """Return the number of distinct durable replay run IDs.

        Implementations count the union of run IDs represented by immutable
        receipts and durable outbox claims.
        """
        ...

    # -- Retry --------------------------------------------------------------
    # Authority: list/get (read-only).  These methods query receipts to find
    # retry candidates but do not mutate storage.

    async def list_due_retry_receipts(
        self, now: datetime, limit: int = 50, max_attempts: int = 3
    ) -> list[Any]:
        """Return transient-failure receipts whose next_retry_at <= now.

        Ordered by next_retry_at ASC, sequence ASC, limited to *limit*.
        Excludes receipts that have reached *max_attempts* or are dead_lettered.
        """
        ...

    async def count_pending_retry(self, now: datetime, max_attempts: int = 3) -> int:
        """Count transient-failure receipts due for retry."""
        ...

    # -- Outbox -------------------------------------------------------------
    # Authority: create, claim, mark, update.  The outbox is mutable
    # operational state until terminal, then immutable operational history.
    # Pending/in_progress creation restriction enforced by create_outbox_item.
    # Terminal rows are never deleted or replaced — new delivery after
    # terminal state must use new attempt identity.

    async def create_outbox_item(
        self,
        item: DeliveryOutboxItem,
        *,
        allocate_new_generation: bool = False,
        dispatch_snapshot: OutboxDispatchSnapshotWrite | None = None,
        route_retry_bounds: OutboxRouteRetryBoundsWrite | None = None,
    ) -> DeliveryOutboxItem:
        """Create a new outbox item or return an existing generation unchanged.

        Authority: **create** (preserve existing work).

        When *allocate_new_generation* is true, storage atomically ignores the
        candidate attempt number and inserts a new row at one greater than the
        maximum effective attempt for the same event-scoped delivery identity.
        A non-empty ``item.replay_run_id`` additionally makes
        ``DeliveryIdentity + replay_run_id`` an atomic idempotency key: an
        existing claim is returned instead of allocating a sibling generation.
        Named replay provenance is only valid in this allocation mode. Empty
        run IDs remain repeatable.

        When *dispatch_snapshot* is provided, its frozen dispatch context is
        written to ``delivery_outbox_snapshots`` inside the same creation
        transaction, keyed by the exact outbox identity and the row's committed
        creation generation.  Adopted existing rows never gain a snapshot from
        a later creator.

        When *route_retry_bounds* is provided, the accepted route's resolved
        content-free retry bounds are written to ``delivery_route_retry_bounds``
        inside the same creation transaction, keyed by the exact outbox
        identity.  Adopted existing rows never gain bounds from a later
        creator: bounds are admission facts, not retrofit state.

        Production lifecycle policy:
          - Initial status MUST be ``pending`` (default) or ``in_progress``
            (pipeline claim path).  All other statuses must be reached
            through ``mark_outbox_*`` transition methods.
          - The effective generation is represented by finalized
            ``attempt_number`` or, while reserved, ``active_attempt``. If an
            existing row represents the requested or a newer generation, the
            newest row is returned unchanged instead of inserting an older one.
          - Existing rows are never claimed or modified by creation, including
            ``pending`` and ``retry_wait`` rows. Recovery uses
            ``claim_due_outbox_items`` to respect scheduling, leases and attempt
            reservation. Explicit replay uses fresh-generation allocation.

        Raises ``ValueError`` if ``item.status`` is not ``pending`` or
        ``in_progress``.
        """
        ...

    async def get_outbox_item(
        self, outbox_id: str, *, metadata_only: bool = False
    ) -> DeliveryOutboxItem | None:
        """Retrieve a single outbox item by its ID.

        Authority: **list/get** (read-only).  Returns ``None`` when no
        item with *outbox_id* exists.
        """
        ...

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
        resolved through its outbox identity binding, so a mismatched event,
        plan, adapter, or channel yields ``None`` rather than another
        generation's context.  A present snapshot with a malformed document or
        an unknown snapshot shape version raises
        :class:`OutboxSnapshotIntegrityError`; an unsuccessful database read
        raises :class:`OutboxSnapshotReadError`. Reconstruction never falls back
        to current router configuration.
        Metadata-only projections never return snapshot bytes; this typed read
        is the only access path.
        """
        ...

    async def get_outbox_route_retry_bounds(
        self,
        outbox_id: str,
    ) -> OutboxRouteRetryBounds | None:
        """Read the persisted admission-time retry bounds for one generation.

        Authority: **list/get** (read-only, content-free).  Returns ``None``
        when the generation was admitted without resolved route bounds
        (historical/predecessor rows and routes without a resolved retry
        policy).  The bounds survive ceiling enforcement: they are
        content-free policy facts, not send authority, and post-erasure
        reconciliation consumes them instead of any current configuration.
        """
        ...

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
        """Return the event that landed a newer mutation of the same native
        target message after *outbox_id* was scheduled.

        Authority: **list/get** (read-only).  The sibling is another event
        with a mutation relation on the same native target — matched by
        the relation's own native ref triple, its resolved target event,
        or, for a relation stored before its target resolved, its raw
        reference among the target event's stored native references —
        whose delivery to the same destination produced a ``sent`` receipt
        (a receipt naming a route-level channel must name this target's
        native channel together with the adapter-confirmed native message
        id, a receipt stored without a route-level channel attributes by
        the confirmed id, and otherwise the destination channel
        attributes) and whose durable obligation was created after
        *outbox_id*.
        Returns the sibling event id, or ``None`` when no newer sibling
        landed.  Delivery-ordering evidence only: the read never
        authorizes, schedules, or transitions anything.
        """
        ...

    async def list_outbox_items_for_delivery(
        self,
        identity: DeliveryIdentity,
    ) -> list[DeliveryOutboxItem]:
        """Return all mutable/terminal generations for one delivery identity.

        Authority: **list/get** (read-only). Rows are ordered by effective
        attempt generation, then creation identity, so callers receive the full
        operational history without reconstructing the lifecycle key.
        """
        ...

    async def list_outbox_items(
        self,
        status_filter: list[str] | None = None,
        due_before: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[DeliveryOutboxItem]:
        """List outbox items matching optional status and due filters.

        Authority: **list/get** (read-only).

        Ordered by ``next_attempt_at ASC, created_at ASC`` so that
        due items appear first.
        """
        ...

    async def list_all_outbox_items(
        self,
        limit: int = 10_000,
        offset: int = 0,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryOutboxItem]:
        """Return all delivery outbox items in creation order for global analysis.

        Authority: **list/get** (read-only).  Used for global convergence
        and diagnostic analysis across all events and delivery plans.  Results are ordered by
        ``created_at ASC, outbox_id ASC`` for deterministic output.

        The default limit (10,000) is higher than the standard query
        limit (100) to accommodate typical operational databases.
        Callers working with larger databases should use explicit
        pagination via ``limit`` and ``offset``.
        """
        ...

    async def list_outbox_items_for_event(
        self,
        event_id: str,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryOutboxItem]:
        """Return all outbox items for a specific event.

        Authority: **list/get** (read-only).

        Ordered by ``created_at ASC, outbox_id ASC`` for deterministic
        output.  Read-only — does not mutate storage.
        """
        ...

    async def list_outbox_items_by_replay_run(
        self,
        replay_run_id: str,
        *,
        metadata_only: bool = False,
    ) -> list[DeliveryOutboxItem]:
        """Return durable outbox generations owned by one named replay run.

        Authority: **list/get** (read-only). A named replay becomes durable at
        outbox admission, before its first receipt exists, so this query is the
        read-side counterpart to replay-run idempotency. The lookup key must
        normalize to a non-empty run ID. Rows are ordered by ``created_at ASC,
        outbox_id ASC``.
        """
        ...

    async def health_backlog_adapters(
        self, candidates: tuple[str, ...]
    ) -> tuple[str, ...]:
        """Return lanes with dispatchable nonterminal work.

        ``queued`` rows are the durable confirmation-pending disposition and
        never make a lane a wake candidate.
        """
        ...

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

        Authority: **claim** (atomic).  Uses a transaction to SELECT
        candidates and UPDATE in one step.
        Claims items matching **any** of these status conditions:

        - ``status IN ('pending', 'retry_wait')`` — directly
          claimable;
        - ``status = 'in_progress' AND (lease_until IS NULL OR
          lease_until <= now)`` — missing or expired leases (worker
          crashed or stalled).

        ``queued`` rows are never claimed: a queued receipt records only
        adapter-local queue acceptance, so the row rests in the durable
        confirmation-pending disposition until evidence settles it or the
        operator resolves it.

        Additional guards applied to every candidate:

        - ``(next_attempt_at IS NULL OR next_attempt_at <= now)``
        - ``(lease_until IS NULL OR lease_until <= now)``
        - no sibling row for the same event-scoped delivery identity already
          represents the same or a newer effective attempt generation.

        Each claimed item is set to ``status='in_progress'`` with
        ``locked_at=now``, ``lease_until=now+lease_seconds``,
        ``worker_id=worker_id``, and ``next_attempt_at=NULL``.
        Returns the claimed items.

        The operation is atomic: two concurrent calls with the same
        criteria receive disjoint sets of items.
        """
        ...

    # Evidence guards are atomic transition conditions, not preflight reads.
    # All supplied counts/revisions require a positive exact attempt_number;
    # count zero is meaningful. On mismatch, return False without writing.
    # checkpoint_revision=-1 means no checkpoint exists for that attempt.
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

        Authority: **mark** (terminal transition).

        Only transitions from ``in_progress`` or ``queued``.  No-op if
        already terminal.  ``clear_receipt_id`` removes any stale receipt
        pointer on the row in the same transaction as the settlement; it is
        used by settlements that commit without a receipt. Such a settlement
        also commits its receipt append watermark for historical recovery
        ordering. Return ``True``
        only when this call committed the transition.
        ``expected_observation_count`` (including zero) requires an explicit
        ``attempt_number``. The exact outbox/attempt observation count MUST
        match in the same guarded write; mismatch returns ``False`` without
        committing any part of the transition.
        ``expected_observation_scope_revision`` (including zero) requires an
        explicit ``attempt_number``. The exact outbox/attempt observation
        scope revision MUST match in the same guarded write; mismatch returns
        ``False`` without committing any part of the transition.
        """
        ...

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

        Authority: **mark** (non-terminal transition).

        Only transitions from ``in_progress``.  No-op if already terminal.
        Return ``True`` only when this call committed the transition.
        A non-None ``expected_receipt_count`` (including zero) requires an
        exact match of the receipts observable for the committed attempt.
        """
        ...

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

        Authority: **mark** (non-terminal transition).

        Sets ``next_attempt_at`` for the next scheduled attempt.
        Only transitions from ``in_progress``.  Return ``True`` only when
        this call committed the transition.
        ``expected_observation_count`` (including zero) requires an explicit
        ``attempt_number``. The exact outbox/attempt observation count MUST
        match in the same guarded write; mismatch returns ``False`` without
        committing any part of the transition.
        ``expected_observation_scope_revision`` (including zero) requires an
        explicit ``attempt_number``. The exact outbox/attempt observation
        scope revision MUST match in the same guarded write; mismatch returns
        ``False`` without committing any part of the transition.
        """
        ...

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

        Authority: **mark** (terminal transition).

        Only transitions from ``in_progress`` or ``retry_wait``.
        No-op if already terminal.

        When *attempt_number* is provided, it is persisted on the outbox
        row so that the terminal state records the final attempt count.
        Return ``True`` only when this call committed the transition.
        ``expected_observation_count`` (including zero) requires an explicit
        ``attempt_number``. The exact outbox/attempt observation count MUST
        match in the same guarded write; mismatch returns ``False`` without
        committing any part of the transition.
        ``expected_observation_scope_revision`` (including zero) requires an
        explicit ``attempt_number``. The exact outbox/attempt observation
        scope revision MUST match in the same guarded write; mismatch returns
        ``False`` without committing any part of the transition.
        """
        ...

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

        Authority: **mark** (terminal transition).

        May be called from any non-terminal status.  No-op if already
        terminal.  Return ``True`` only when this call committed the
        transition.
        """
        ...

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

        Authority: **mark** (terminal transition).

        Used for in-flight items lost at drain timeout.  No-op if already
        terminal.  Return ``True`` only when this call committed the
        transition.
        ``expected_observation_scope_revision`` (including zero) requires an
        explicit ``attempt_number``. The exact outbox/attempt observation
        scope revision MUST match in the same guarded write; mismatch returns
        ``False`` without committing any part of the transition.
        """
        ...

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
        ...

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
        """Durably reserve the next delivery attempt on a claimed row.

        Authority: **claim** (atomic attempt-identity reservation).  The
        conditional ``UPDATE`` sets ``active_attempt = from_attempt + 1`` and
        preserves ``replay`` for replay-origin rows, records ``live`` for a
        first reservation from zero, otherwise ``retry``, only when the row
        is ``in_progress``,
        owned by *worker_id*, has no
        existing reservation, still stores ``attempt_number ==
        from_attempt``, and no sibling row for the same event-scoped delivery
        identity already represents ``from_attempt + 1`` or a newer effective
        generation. Returns the reserved attempt number, or ``None`` when the
        guard failed (lost claim, lease theft, replay/sibling supersession, or
        a competing reservation) — the caller must not invoke the transport.
        A supplied observation count (including zero) MUST match the
        append-only observations for this outbox and ``from_attempt`` in
        the same reservation write; a mismatch returns ``None`` without
        reserving or consuming an attempt. A supplied observation scope
        revision is a durable revision token, not a row count: it MUST
        equal the attempt's stored scope revision (including zero when no
        scope mutation has been recorded) under the same guarded write.
        """
        ...

    async def bind_radio_attempt(
        self,
        provenance: DeliveryAttemptProvenance,
        worker_id: str | None,
        plan: RadioTextPlan,
    ) -> StoredRadioAttempt | None:
        """Atomically bind the current owned attempt's immutable radio wire plan."""
        ...

    async def resume_radio_attempt(
        self,
        provenance: DeliveryAttemptProvenance,
        worker_id: str | None,
        plan: RadioTextPlan,
        predecessor: StoredRadioAttempt,
    ) -> StoredRadioAttempt | None:
        """Explicitly inherit a verified accepted prefix into a newer owned claim."""
        ...

    async def get_radio_attempt(
        self, outbox_id: str, attempt_number: int
    ) -> StoredRadioAttempt | None:
        """Read typed attempt facts without recovery, mutation or submission authority."""
        ...

    async def get_latest_radio_attempt(
        self, outbox_id: str, *, before_attempt: int
    ) -> StoredRadioAttempt | None:
        """Read the latest earlier checkpoint for one outbox without granting a send."""
        ...

    async def begin_radio_part(
        self,
        expected: StoredRadioAttempt,
        worker_id: str | None,
        ordinal: int,
        *,
        deadline: datetime | None = None,
    ) -> StoredRadioAttempt | None:
        """Atomically fence content, claim and deadline before a CAS submission grant."""
        ...

    async def observe_radio_part(
        self,
        expected: StoredRadioAttempt,
        worker_id: str | None,
        ordinal: int,
        *,
        handoff_id: str | None = None,
    ) -> StoredRadioAttempt | None:
        """Commit exact part-local handoff evidence; never finalize the parent."""
        ...

    async def recover_radio_attempt(
        self,
        provenance: DeliveryAttemptProvenance,
        worker_id: str | None,
    ) -> StoredRadioAttempt | None:
        """Persist interrupted native submissions as unknown before returning."""
        ...

    async def inspect_radio_attempt(
        self, outbox_id: str, attempt_number: int
    ) -> RadioAttemptMetadata | None:
        """Read radio progress and provenance while withholding wire text."""
        ...

    async def get_radio_attempt_snapshot(
        self,
        outbox_id: str,
        attempt_number: int,
    ) -> dict[str, object] | None:
        """Read stored progress without mutating it or granting native submission."""
        ...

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
        ...

    async def release_outbox_claim(
        self,
        outbox_id: str,
        worker_id: str,
        *,
        release_status: str = "pending",
    ) -> None:
        """Release an unreserved claim on an outbox item.

        Authority: **update** (release claim, restore to claimable status).

        Clears ``locked_at``, ``lease_until``, and ``worker_id`` and sets
        ``status`` to *release_status* (default ``"pending"``).
        Only succeeds when the current ``worker_id`` matches **and** the
        row status is ``in_progress`` and ``active_attempt`` is NULL.
        Reserved attempts must be reconciled through lifecycle authority,
        never released as unsent work.
        """
        ...

    async def count_outbox_by_status(self) -> dict[str, int]:
        """Return counts of outbox items grouped by status.

        Authority: **list/get** (read-only).

        Returns a dict mapping status strings to counts, e.g.
        ``{"pending": 3, "retry_wait": 2, "sent": 5, ...}``.
        Includes all statuses present in the table.
        """
        ...

    # -- Lifecycle ----------------------------------------------------------
    # Authority: infrastructure (not domain data).  These methods manage
    # connection lifecycle, not domain entity lifecycle.

    async def initialize(self) -> None:
        """Prepare the backend for use (open connections, create schema)."""
        ...

    async def close(self) -> None:
        """Release all resources held by the backend."""
        ...
