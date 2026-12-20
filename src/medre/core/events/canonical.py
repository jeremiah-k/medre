"""Core canonical event model and supporting value types.

This module defines the central data structures that every other subsystem
(storage, routing, planning, adapters) depends on:

* :class:`CanonicalEvent` – the universal, immutable event envelope.
* :class:`EventRelation` – typed links between events (reply, reaction …).
* :class:`NativeRef` – reference to a message in an adapter's native format.
* :class:`NativeMessageRef` – persisted mapping between canonical and native IDs.
* :class:`DeliveryReceipt` – per-adapter delivery status record.
* :class:`EventRecordKind` – discriminant for the kind of stored record.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Literal

import msgspec
from msgspec.structs import force_setattr

from medre.core.events.delivery import (
    DELIVERY_CONFIRMATION_LEVEL_VALUES,
    DELIVERY_OBSERVATION_STATE_VALUES,
    DeliveryConfirmationLevel,
    DeliveryObservationState,
    DeliverySource,
    normalize_delivery_provenance,
)
from medre.core.events.metadata import EventMetadata, FrozenDict

# Re-export canonical constants from schema to avoid circular imports.
# These are imported here for validation use only.
from medre.core.events.schema import VALID_RELATION_TYPES

# ---------------------------------------------------------------------------
# Enum
# ---------------------------------------------------------------------------


class EventRecordKind(Enum):
    """Discriminant describing what kind of stored record an entry represents.

    Attributes
    ----------
    SOURCE_EVENT:
        An event captured directly from an external source / adapter.
    DERIVED_EVENT:
        An event synthesised from one or more source events (e.g. a
        summarised telemetry event).
    DELIVERY_ARTIFACT:
        An artifact produced by the delivery planning pipeline.
    RECEIPT_EVENT:
        A delivery-receipt record tracking outbound delivery progress.
    """

    SOURCE_EVENT = "source_event"
    DERIVED_EVENT = "derived_event"
    DELIVERY_ARTIFACT = "delivery_artifact"
    RECEIPT_EVENT = "receipt_event"


# ---------------------------------------------------------------------------
# Value types
# ---------------------------------------------------------------------------


DeliveryReceiptKind = Literal["attempt", "lifecycle"]
"""Semantic role of a delivery receipt in the lifecycle evidence stream."""

_DELIVERY_ATTEMPT_RECEIPT_STATUSES = frozenset({"queued", "sent", "failed"})
_DELIVERY_LIFECYCLE_RECEIPT_STATUSES = frozenset(
    {"dead_lettered", "cancelled", "abandoned", "suppressed"}
)

#: Closed capability-decision and delivery-strategy vocabularies for
#: :class:`DeliveryReceipt`. These mirror the planning-layer
#: ``DeliveryStrategyMethod`` literal and are the single authority shared by
#: receipt validation, receipt-sanitation helpers, and the SQLite CHECKs.
DELIVERY_CAPABILITY_LEVELS = frozenset({"native", "fallback", "unsupported"})
DELIVERY_STRATEGY_METHODS = frozenset(
    {"direct", "fallback_text", "skip", "propagated", "opportunistic", "paper"}
)


class NativeRef(msgspec.Struct, frozen=True):
    """Reference to a message in an adapter's native ID space.

    Attributes
    ----------
    adapter:
        Name of the adapter that owns the native namespace.
    native_channel_id:
        Channel / conversation ID in the adapter's native format.
    native_message_id:
        Message ID in the adapter's native format.
    native_thread_id:
        Thread / parent message ID in the adapter's native format, if
        applicable.  Matrix ingress uses this field for the native thread-root
        event ID; adapters without native thread identity leave it ``None``.
    """

    adapter: str
    native_channel_id: str | None
    native_message_id: str
    native_thread_id: str | None = None


RelationTargetStatus = Literal[
    "bound",  # exactly one native target bound in this destination (referential ops)
    "bound_owned",  # mutation-eligible: proven authorship + exactly one OUTBOUND copy
    "unresolved_target",  # target canonical event unknown (no target_event_id or not stored)
    "out_of_scope",  # target stored, but zero native refs in this adapter+context
    "ambiguous",  # multiple DISTINCT native targets match (never guess)
    "not_authorized",  # mutation: identity/ownership proof failed (incl. inbound-only)
    "binding_unavailable",  # storage read failed — ALWAYS fail closed
]
"""Resolved destination-scoped binding status of one relation target.

Computed by core relation binding (see
:class:`~medre.core.planning.relation_binding.RelationBindingAuthority`).
The ``not_authorized`` family is distinct from the inability-to-bind family:
``unresolved_target`` / ``out_of_scope`` / ``ambiguous`` /
``binding_unavailable`` mean core could not identify a unique native target,
while ``not_authorized`` means a target was identified but the mutation
authorship proof failed.
"""


class RelationTargetFact(msgspec.Struct, frozen=True):
    """Core-computed destination-scoped binding + mutation-eligibility fact.

    Built exclusively by core relation binding from STORED canonical events and
    NativeMessageRef records.  Codecs MUST NOT populate it; user/wire-supplied
    relation metadata is never an input.  Renderers/adapters treat it as the
    sole authority for native mutation authorization.

    Facts live only on in-flight enriched event copies.  They are never
    persisted into ``canonical_events`` (stored relations keep ``target_fact``
    unset) and stored canonical evidence is never mutated to carry one.
    """

    status: RelationTargetStatus
    adapter: str | None = None
    native_channel_id: str | None = None
    native_message_id: str | None = None
    native_thread_id: str | None = None
    direction: str | None = (
        None  # "inbound" | "outbound" | None; "outbound" when bound_owned
    )
    reason: str | None = (
        None  # stable machine-readable snake_case reason code + context
    )
    target_event_kind: str | None = (
        None  # stored canonical EventKind of the target, when it was read
    )


#: ``EventRelation.metadata`` key under which per-target enrichment preserves
#: a relation's own (source-attested) ``target_native_ref`` when it must be
#: destination-scoped for native rendering.  Bridge-context hint export reads
#: this key so a cross-adapter relation hint keeps naming the target in the
#: platform where the relation was minted (e.g. the Meshtastic packet a reply
#: addresses) instead of the destination's replaced ref.  The stored value is
#: a plain ``NativeRef``-shaped dict; core never synthesizes a ref into it.
RELATION_SOURCE_TARGET_REF_KEY = "source_target_native_ref"


class EventRelation(msgspec.Struct, frozen=True):
    """A typed link from one event to another.

    Relations model replies, reactions, edits, deletes, and threads.

    Attributes
    ----------
    relation_type:
        The kind of relationship (``"reply"``, ``"reaction"``,
        ``"edit"``, ``"delete"``, ``"thread"``).
    target_event_id:
        The canonical event ID of the target event, if known.
    target_native_ref:
        A native-space reference to the target, used when the canonical
        ID has not been resolved yet.
    key:
        Optional discriminator (e.g. the emoji for a reaction relation).
    fallback_text:
        Human-readable text describing the relation's semantic meaning,
        used by fallback rendering strategies when the target adapter
        cannot represent the relation natively.  Typically a short
        summary of the target event (e.g. the first few words of the
        original message for a reply, or the emoji for a reaction).
    metadata:
        Arbitrary key-value metadata attached to this relation.
    target_fact:
        Optional core-computed destination-scoped binding and
        mutation-eligibility fact (:class:`RelationTargetFact`).  Computed
        at delivery-planning time from stored canonical events and
        ``NativeMessageRef`` records only — never from wire/user-supplied
        relation metadata.  It exists only on in-flight enriched copies and
        is never persisted into ``canonical_events``.
    """

    relation_type: Literal["reply", "reaction", "edit", "delete", "thread"]
    target_event_id: str | None
    target_native_ref: NativeRef | None
    key: str | None
    fallback_text: str | None
    metadata: dict[str, object] = msgspec.field(default_factory=dict)
    target_fact: RelationTargetFact | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.metadata, FrozenDict):
            force_setattr(self, "metadata", FrozenDict(self.metadata))
        if self.relation_type not in VALID_RELATION_TYPES:
            raise ValueError(
                f"relation_type must be one of {sorted(VALID_RELATION_TYPES)}, "
                f"got {self.relation_type!r}"
            )


class NativeMessageRef(msgspec.Struct, frozen=True):
    """Persisted mapping between a canonical event and a native message.

    Instances are created by adapters when an event is materialised into
    a native message or when an inbound native message is ingested.

    Attributes
    ----------
    id:
        Unique identifier for this mapping record.
    event_id:
        The canonical event ID this mapping refers to.
    adapter:
        Name of the adapter that owns the native namespace.
    native_channel_id:
        Channel / conversation ID in the adapter's native format.
    native_message_id:
        Message ID in the adapter's native format.
    native_thread_id:
        Thread ID in the adapter's native format, if applicable.  Matrix
        inbound mappings persist the native thread-root event ID here.
    native_relation_id:
        ID of the related native entity (e.g. the message being replied
        to) in the adapter's native format.  **Reserved** — no adapter
        currently populates this field.
    direction:
        Whether the message was ``"inbound"`` or ``"outbound"``.
    metadata:
        Adapter-specific metadata about this mapping.
    created_at:
        Timestamp when this mapping was created.
    """

    id: str
    event_id: str
    adapter: str
    native_channel_id: str | None
    native_message_id: str
    native_thread_id: str | None
    native_relation_id: str | None
    direction: Literal["inbound", "outbound"]
    metadata: dict[str, object] = msgspec.field(default_factory=dict)
    created_at: datetime = msgspec.field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    def __post_init__(self) -> None:
        if not isinstance(self.metadata, FrozenDict):
            force_setattr(self, "metadata", FrozenDict(self.metadata))


class DeliveryReceipt(msgspec.Struct, frozen=True):
    """Per-adapter delivery status record for an outbound event.

    Delivery receipts track the lifecycle of an event as it travels
    through the delivery pipeline toward a target adapter.

    Attributes
    ----------
    sequence:
        Storage-assigned monotonically increasing append sequence. It orders
        immutable history within an authority class. Outbox-less evidence keeps
        append-order authority. Among committed outbox-backed generations,
        mutable outbox ``attempt_number`` selects the newest dispatch generation
        before receipt append sequence breaks ties; receipt claims never rank
        generations. This prevents a late older callback from regressing current
        lifecycle authority.
    receipt_id:
        Unique identifier for this receipt record.
    event_id:
        The canonical event being delivered.
    delivery_plan_id:
        Identifier of the delivery plan this receipt belongs to.
    target_adapter:
        Name of the adapter the event is being delivered to.
    route_id:
        Identifier of the route that triggered this delivery.
    status:
        Delivery evidence status. Attempt receipts use ``queued``, ``sent``,
        or ``failed``. Lifecycle receipts use ``dead_lettered``, ``cancelled``,
        ``abandoned``, or ``suppressed``.
    receipt_kind:
        Semantic evidence role. ``"attempt"`` records one delivery execution
        generation; ``"lifecycle"`` records a state transition that does not
        create a new dispatch attempt. When omitted, the kind is derived from
        ``status`` and then frozen onto the instance.
    error:
        Error message if the delivery failed.
    capability_level:
        Structured capability decision level copied from the delivery plan.
    capability_field:
        Adapter capability field that determined the decision, when applicable.
    capability_reason:
        Human-readable decision reason. Reporting treats this as display text,
        not as a machine-readable encoding.
    delivery_strategy:
        Structured delivery strategy selected by the plan.
    adapter_message_id:
        Native message ID assigned by the target adapter after
        adapter-reported handoff, when available.
    next_retry_at:
        Scheduled time for the next retry attempt, if applicable.
    attempt_number:
        1-indexed attempt number for this receipt.  The first delivery
        attempt is ``1``, a retry is ``2``, and so on.  Enables receipt
        lineage ordering without relying on timestamps.
    parent_receipt_id:
        Receipt ID of the preceding attempt in this delivery chain.
        ``None`` for the first attempt.  Together with
        ``attempt_number`` this provides an explicit receipt lineage.
    source:
        Dispatch mechanism that produced this receipt: ``"live"``, ``"retry"``,
        or ``"replay"``. Replay origin is carried independently by
        ``replay_run_id``.
    replay_run_id:
        Durable replay execution provenance when this delivery lineage began
        from a named replay run.  It is populated on the initial
        ``source="replay"`` attempt and preserved on later ``source="retry"``
        attempts from the same outbox generation. ``None`` for live work and
        replay executions without a non-empty run ID.
    outbox_id:
        Internal correlation key linking this receipt to the durable
        outbox item tracking this delivery attempt.  ``None`` when not
        applicable (e.g., synchronous adapters, suppressed receipts).
    confirmation_level:
        Strongest transport delivery fact proven by this receipt.  One of
        ``"unknown"``, ``"local_queue"``, ``"local_transport"``,
        ``"remote_service"``, or ``"end_to_end"``.
        This is evidence strength, not lifecycle state.
    created_at:
        Timestamp when this receipt was created.
    """

    sequence: int = 0
    receipt_id: str = ""
    event_id: str = ""
    delivery_plan_id: str = ""
    target_adapter: str = ""
    target_channel: str | None = None
    route_id: str = ""
    status: Literal[
        "queued",
        "sent",
        "failed",
        "dead_lettered",
        "cancelled",
        "abandoned",
        "suppressed",
    ] = "queued"
    receipt_kind: DeliveryReceiptKind | None = None
    error: str | None = None
    failure_kind: str | None = None
    capability_level: str | None = None
    capability_field: str | None = None
    capability_reason: str | None = None
    delivery_strategy: str | None = None
    adapter_message_id: str | None = None
    next_retry_at: datetime | None = None
    attempt_number: int = 1
    parent_receipt_id: str | None = None
    source: DeliverySource = "live"
    replay_run_id: str | None = None
    retry_max_attempts: int | None = None
    retry_backoff_base: float | None = None
    retry_max_delay: float | None = None
    retry_jitter: bool | None = None
    rendering_evidence: str | None = None
    outbox_id: str | None = None
    confirmation_level: DeliveryConfirmationLevel = "unknown"
    created_at: datetime = msgspec.field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    def __post_init__(self) -> None:
        if (
            self.capability_level is not None
            and self.capability_level not in DELIVERY_CAPABILITY_LEVELS
        ):
            raise ValueError(
                f"invalid delivery capability_level: {self.capability_level!r}"
            )
        if (
            self.delivery_strategy is not None
            and self.delivery_strategy not in DELIVERY_STRATEGY_METHODS
        ):
            raise ValueError(f"invalid delivery strategy: {self.delivery_strategy!r}")
        for field_name, value in (
            ("capability_field", self.capability_field),
            ("capability_reason", self.capability_reason),
        ):
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{field_name} must be a string or None")

        if self.status in _DELIVERY_ATTEMPT_RECEIPT_STATUSES:
            expected_kind: DeliveryReceiptKind = "attempt"
        elif self.status in _DELIVERY_LIFECYCLE_RECEIPT_STATUSES:
            expected_kind = "lifecycle"
        else:  # Defensive: the Literal is a static contract, not runtime validation.
            raise ValueError(f"Unknown delivery receipt status: {self.status!r}")

        if self.receipt_kind is None:
            force_setattr(self, "receipt_kind", expected_kind)
        elif self.receipt_kind != expected_kind:
            raise ValueError(
                f"receipt_kind={self.receipt_kind!r} is incompatible with "
                f"status={self.status!r}; expected {expected_kind!r}"
            )

        normalized_source, normalized_run_id = normalize_delivery_provenance(
            self.source,
            self.replay_run_id,
        )
        if normalized_source != self.source:
            force_setattr(self, "source", normalized_source)
        if normalized_run_id != self.replay_run_id:
            force_setattr(self, "replay_run_id", normalized_run_id)


class DeliveryObservation(msgspec.Struct, frozen=True):
    """Append-only post-handoff transport evidence for one delivery attempt.

    Observations are deliberately separate from :class:`DeliveryReceipt`.
    Receipts record MEDRE lifecycle facts (queued/sent/failed); observations
    record later facts emitted by a transport after a successful hand-off.
    They never mutate receipt or outbox lifecycle state.
    """

    sequence: int = 0
    observation_id: str = ""
    event_id: str = ""
    delivery_plan_id: str = ""
    target_adapter: str = ""
    target_channel: str | None = None
    native_channel_id: str | None = None
    outbox_id: str = ""
    attempt_number: int = 1
    adapter_message_id: str | None = None
    state: DeliveryObservationState = "delivered"
    confirmation_level: DeliveryConfirmationLevel = "unknown"
    error: str | None = None
    metadata: dict[str, object] = msgspec.field(default_factory=dict)
    observed_at: datetime = msgspec.field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    def __post_init__(self) -> None:
        """Require valid observation fields and freeze the metadata mapping.

        Raises ``ValueError`` for an invalid state or confirmation level,
        missing required identity, or nonpositive attempt number.
        """
        if self.state not in DELIVERY_OBSERVATION_STATE_VALUES:
            raise ValueError(f"invalid delivery observation state: {self.state!r}")
        if self.confirmation_level not in DELIVERY_CONFIRMATION_LEVEL_VALUES:
            raise ValueError(
                f"invalid delivery confirmation level: {self.confirmation_level!r}"
            )
        if self.attempt_number < 1:
            raise ValueError("delivery observation attempt_number must be >= 1")
        if not self.observation_id:
            raise ValueError("delivery observation observation_id must be non-empty")
        if not self.event_id or not self.delivery_plan_id or not self.target_adapter:
            raise ValueError(
                "delivery observation requires event_id, delivery_plan_id, and "
                "target_adapter"
            )
        if not self.outbox_id:
            raise ValueError("delivery observation outbox_id must be non-empty")
        if not isinstance(self.metadata, FrozenDict):
            force_setattr(self, "metadata", FrozenDict(self.metadata))


# ---------------------------------------------------------------------------
# Canonical event
# ---------------------------------------------------------------------------


class CanonicalEvent(msgspec.Struct, frozen=True):
    """The universal, immutable event envelope for the medre.

    Every event – whether sourced from an external adapter, synthesised
    by the framework, or produced as a delivery artifact – is represented
    as a ``CanonicalEvent``.  All fields are immutable (``frozen=True``).

    Attributes
    ----------
    event_id:
        Globally unique, non-empty opaque event identifier. No UUID version
        or chronological ordering is enforced.
    event_kind:
        Event kind string from the :mod:`~medre.core.events.kinds`
        registry.
    schema_version:
        Schema version number for the payload structure.
    timestamp:
        The moment the event occurred (UTC).
    source_adapter:
        Name of the adapter that produced the event.
    source_transport_id:
        Identifier of the transport that carried the event.
    source_channel_id:
        Channel / conversation ID at the source, if applicable.
    parent_event_id:
        ID of the parent event in a derivation chain, if this event was
        derived from another event.
    lineage:
        Ordered list of event IDs forming the derivation ancestry.
    relations:
        Typed links to other events (replies, reactions, edits …).
    payload:
        The event-specific data payload.
    metadata:
        Structured metadata namespaces.
    depth:
        Depth in the derivation tree (0 for source events).
    trace_id:
        Distributed tracing correlation ID.
    root_event_id:
        Ingress-time root snapshot assigned by
        :class:`~medre.core.planning.conversation_graph.ConversationGraphAuthority`
        after relation resolution and before canonical persistence.  The stored
        value is immutable evidence of what ancestry was resolvable at admission
        time; an out-of-order relation may therefore self-root historically.

        Runtime consumers that need *current* ancestry use the rebuildable
        ``conversation_membership`` projection.  The pipeline overlays that
        projection on an in-memory event copy without rewriting this field in
        ``canonical_events``.
    conversation_id:
        Ingress-time conversation snapshot.  It currently always equals the
        ingress-time ``root_event_id``.  The rebuildable conversation projection
        also currently keeps ``conversation_id == root_event_id`` while allowing
        late relation facts to change current membership independently of the
        immutable canonical row.
    """

    event_id: str
    event_kind: str
    schema_version: int
    timestamp: datetime
    source_adapter: str
    source_transport_id: str
    source_channel_id: str | None
    parent_event_id: str | None
    lineage: tuple[str, ...]
    relations: tuple[EventRelation, ...]
    payload: dict[str, object]
    metadata: EventMetadata
    source_native_ref: NativeRef | None = None
    depth: int = 0
    trace_id: str | None = None
    root_event_id: str | None = None
    conversation_id: str | None = None

    def __post_init__(self) -> None:
        """Validate invariants and enforce deep immutability after construction.

        Converts mutable list/dict constructor inputs to immutable storage
        (tuples and :class:`FrozenDict`) so that downstream code cannot
        mutate canonical event internals in place.

        Raises :class:`ValueError` if any invariant is violated.
        """
        # -- Normalise mutable containers to immutable storage ---------------
        if isinstance(self.lineage, list):
            force_setattr(self, "lineage", tuple(self.lineage))
        if isinstance(self.relations, list):
            force_setattr(self, "relations", tuple(self.relations))
        if not isinstance(self.payload, FrozenDict):
            force_setattr(self, "payload", FrozenDict(self.payload))

        # -- Invariant checks -----------------------------------------------
        if not isinstance(self.event_id, str) or not self.event_id:
            raise ValueError("event_id must be a non-empty string")
        if not isinstance(self.event_kind, str) or not self.event_kind:
            raise ValueError("event_kind must be a non-empty string")
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version < 1
        ):
            raise ValueError("schema_version must be a positive integer")
        if self.timestamp.tzinfo is None:
            raise ValueError("timestamp must be timezone-aware (UTC)")
        if self.depth < 0:
            raise ValueError("depth must be >= 0")
        if self.root_event_id is not None and (
            not isinstance(self.root_event_id, str) or not self.root_event_id
        ):
            raise ValueError("root_event_id must be a non-empty string when set")
        if self.conversation_id is not None and (
            not isinstance(self.conversation_id, str) or not self.conversation_id
        ):
            raise ValueError("conversation_id must be a non-empty string when set")
        if self.lineage is None:
            raise ValueError("lineage must not be None")
        if self.relations is None:
            raise ValueError("relations must not be None")
        for _i, eid in enumerate(self.lineage):
            if not isinstance(eid, str) or not eid:
                raise ValueError(
                    f"lineage[{_i}] must be a non-empty string, got {eid!r}"
                )
