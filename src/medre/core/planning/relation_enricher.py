"""Internal relation/provenance enrichment for per-target delivery.

This module provides :class:`RelationEnricher`, an internal helper that
enriches event relations with target-adapter native refs, fallback text,
and sender metadata so that the rendering pipeline and downstream adapters
receive native IDs for structured replies and reactions.

This class is **not** part of the public API.

Sender-identity projection contract
-----------------------------------
Core planning never interprets transport-native identity keys (such as
``displayname``, ``meshtastic.longname``, or bare ``longname``).  Sender
labels are produced by adapter-local projection helpers and reach this
module as a JSON-safe dict of generic fields keyed by their
``RelayAttribution`` canonical names: ``source_sender_label``,
``source_sender_short_label``, ``source_sender_id``, and
``source_sender_handle``.

Callers (typically :class:`~medre.core.engine.pipeline.runner.PipelineRunner`,
wired by the runtime builder) pass a :data:`SenderProjectionFn` that maps
a target :class:`CanonicalEvent` to that generic dict.  When no callback
is wired, only the generic :attr:`CanonicalEvent.source_transport_id`
field is used as a terminal fallback for ``original_sender`` (it is
adapter-neutral and not an identity key); ``original_sender_displayname``
stays unset rather than reading native identity keys.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Awaitable, Callable, Mapping, Protocol, cast

import msgspec

from medre.core.events.canonical import (
    RELATION_SOURCE_TARGET_REF_KEY,
    CanonicalEvent,
    EventRelation,
    NativeMessageRef,
    NativeRef,
)
from medre.core.events.text import select_message_body
from medre.core.planning.relation_binding import (
    MUTATION_RELATION_TYPES,
    RelationBindingAuthority,
)
from medre.core.storage.read_contracts import ReplyContextRead

_logger = logging.getLogger(__name__)

#: JSON-safe projection of a target event's sender identity into generic
#: ``RelayAttribution``-shaped fields.  Returned dict values must be
#: ``str`` or ``None``; keys are the canonical generic field names
#: (``source_sender_label``, ``source_sender_short_label``,
#: ``source_sender_id``, ``source_sender_handle``).  Implementations live
#: in the adapter layer (e.g. ``medre.adapters._attribution_dispatch``)
#: and are injected into core by the runtime to preserve layering.
SenderProjectionFn = Callable[[CanonicalEvent], Mapping[str, str | None]]


class _ReplyStorage(Protocol):
    async def get_metadata(self, event_id: str) -> CanonicalEvent | None: ...
    async def read_reply_context(
        self, event_id: str, *, now: datetime | None = None
    ) -> ReplyContextRead: ...


class RelationEnricher:
    """Enriches event relations with target-adapter native refs and metadata.

    For each relation that has a ``target_event_id`` but whose
    ``target_native_ref`` is either missing or not for the target adapter,
    this class looks up stored native refs for the target event and attaches
    one only when the destination resolves to exactly one distinct native
    target tuple.  When *target_channel* is provided, only exact channel
    matches are considered.  This enables
    structured replies / reactions in target-adapter native ID space.

    Additionally extracts original text and projected sender metadata
    from the target event to populate ``fallback_text`` and relation
    metadata so renderers can produce meaningful fallback content.
    Sender labels are sourced exclusively from generic projected fields
    (see :data:`SenderProjectionFn`); native identity keys such as
    ``displayname`` or ``meshtastic.longname`` are never read here.

    For every relation carrying a ``target_event_id`` — and for every
    ``edit``/``delete`` mutation relation, even an unresolved one — a
    core-computed :class:`~medre.core.events.canonical.RelationTargetFact`
    is attached as ``target_fact``.  The fact is computed by
    :class:`~medre.core.planning.relation_binding.RelationBindingAuthority`
    from stored canonical events and ``NativeMessageRef`` records only
    (never wire/user relation metadata), is scoped to the exact
    destination (adapter instance + destination context when known), and
    is the sole authority for native mutation authorization.  Facts live
    only on the in-flight enriched copy returned by this method; stored
    canonical events are never mutated.

    Parameters
    ----------
    storage:
        The storage backend (duck-typed).  Must support
        ``list_native_refs_for_event(event_id)`` and ``get(event_id)`` when
        available.
    logger:
        Optional logger override; defaults to the module logger.
    """

    def __init__(
        self,
        storage: _ReplyStorage | None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._storage = storage
        self._log: logging.Logger = logger or _logger
        self._binding_authority = RelationBindingAuthority(
            storage,
            logger=self._log,
        )

    async def enrich_for_target(
        self,
        event: CanonicalEvent,
        *,
        target_adapter: str,
        target_channel: str | None = None,
        cached_get_fn: Callable[[str], Awaitable[CanonicalEvent | None]] | None = None,
        cached_list_fn: (
            Callable[[str], Awaitable[list[NativeMessageRef]]] | None
        ) = None,
        project_sender_fn: SenderProjectionFn | None = None,
    ) -> CanonicalEvent:
        """Enrich relations with target-adapter native refs for rendering.

        For each relation that has a ``target_event_id`` but whose
        ``target_native_ref`` is either missing or not for *target_adapter*,
        look up stored native refs for the target event and attach one only
        when the destination resolves to exactly one distinct native target
        tuple.  When *target_channel* is provided, only exact channel matches
        are considered.  This
        enables structured replies / reactions in target-adapter native ID
        space.

        Args:
            event: The canonical event whose relations may be enriched.
            target_adapter: Adapter ID to match native refs against.
            target_channel: Optional native channel ID — when given, prefer
                refs whose ``native_channel_id`` equals this value.
            cached_get_fn: Optional memoized authorized reply-context lookup.
                Callers must use ``read_reply_context`` and return metadata
                only on denial. This shares scoped lookups across targets
                within one ingress without granting unrestricted event reads.
            cached_list_fn: Optional pre-wired/cached
                ``storage.list_native_refs_for_event`` callable.  When
                provided, used instead of ``getattr(storage,
                "list_native_refs_for_event")`` for the same memoization
                purpose.
            project_sender_fn: Optional callback that projects a target
                event into a JSON-safe dict of generic sender fields
                (``source_sender_label``, ``source_sender_short_label``,
                ``source_sender_id``, ``source_sender_handle``).  When
                provided, the projected label populates relation
                metadata ``original_sender_displayname`` and the projected
                identifier populates ``original_sender``.  When omitted,
                ``original_sender`` falls back only to the generic
                :attr:`CanonicalEvent.source_transport_id` field;
                ``original_sender_displayname`` is left unset.  Native
                identity keys are never read regardless of this argument.

        A ``target_fact`` (see
        :class:`~medre.core.events.canonical.RelationTargetFact`) is
        attached to every relation with a ``target_event_id`` and to every
        ``edit``/``delete`` relation even when unresolved; the fact records
        the destination-scoped binding status and, for mutations, the
        ``bound_owned`` eligibility decision with a stable reason code.

        Returns a new event when any relation is enriched; returns the
        original event unchanged otherwise.  **Never mutates** the stored
        original event.
        """
        if not event.relations:
            return event

        storage = self._storage

        # When the caller does not provide ingress-scoped caches, keep one
        # call-local snapshot for the whole enrichment decision.  Phase 1
        # native-ref enrichment, Phase 2 target metadata enrichment, and
        # Phase 3 binding must not re-read the same target independently: a
        # changing storage view could otherwise attach a ref from one
        # snapshot and a binding fact from another.  Cache failures as well
        # as successful reads so a failed proof cannot become authorized by
        # a later read within the same decision.
        if cached_get_fn is not None:
            get_fn = cached_get_fn
        else:
            if storage is not None:
                get_cache: dict[str, CanonicalEvent | None] = {}
                get_errors: dict[str, Exception] = {}

                async def _memoized_get(event_id: str) -> CanonicalEvent | None:
                    if event_id in get_errors:
                        raise get_errors[event_id]
                    if event_id not in get_cache:
                        try:
                            result: CanonicalEvent | None = None
                            # Quote text only while the target's admission or
                            # append hold is live; once it lapses fall back to
                            # the metadata projection so enrichment renders an
                            # honest missing-quote fallback instead of stale
                            # bytes.
                            read = await storage.read_reply_context(event_id)
                            result = (
                                read.event
                                if read.status != "denied"
                                else await storage.get_metadata(event_id)
                            )
                            get_cache[event_id] = result
                        except Exception as exc:
                            get_errors[event_id] = exc
                            raise
                    return get_cache[event_id]

                get_fn = _memoized_get
            else:
                get_fn = None

        if cached_list_fn is not None:
            list_fn = cached_list_fn
        else:
            raw_list_fn = getattr(storage, "list_native_refs_for_event", None)
            if callable(raw_list_fn):
                list_cache: dict[str, list[NativeMessageRef]] = {}
                list_errors: dict[str, Exception] = {}

                async def _memoized_list(event_id: str) -> list[NativeMessageRef]:
                    if event_id in list_errors:
                        raise list_errors[event_id]
                    if event_id not in list_cache:
                        try:
                            list_cache[event_id] = await cast(
                                Callable[..., Awaitable[list[NativeMessageRef]]],
                                raw_list_fn,
                            )(event_id, metadata_only=True)
                        except Exception as exc:
                            list_errors[event_id] = exc
                            raise
                    return list_cache[event_id]

                list_fn = _memoized_list
            else:
                list_fn = None

        changed = False
        new_relations: list[EventRelation] = []

        for rel in event.relations:
            if not rel.target_event_id:
                # Mutation relations (edit/delete) ALWAYS get a target fact,
                # even when the target cannot be resolved — the fact records
                # WHY binding failed so the delivery gate can fail closed.
                # Referential relations without a target ID are unchanged.
                if rel.relation_type not in MUTATION_RELATION_TYPES:
                    new_relations.append(rel)
                    continue
                fact = await self._binding_authority.bind(
                    rel,
                    event=event,
                    target_adapter=target_adapter,
                    target_channel=target_channel,
                    cached_get_fn=get_fn if callable(get_fn) else None,
                    cached_list_fn=list_fn if callable(list_fn) else None,
                )
                new_relations.append(msgspec.structs.replace(rel, target_fact=fact))
                changed = True
                continue

            current_rel = rel
            target_event_id = rel.target_event_id

            # -- Phase 1: Native-ref enrichment --------------------------------
            # Only when list_fn is available; otherwise skip native-ref lookup.
            native_ref_changed = False
            if callable(list_fn):
                # Check if already has a native ref for the target adapter.
                skip_native = False
                if (
                    current_rel.target_native_ref is not None
                    and current_rel.target_native_ref.adapter == target_adapter
                ):
                    existing_channel = current_rel.target_native_ref.native_channel_id
                    if target_channel is None:
                        # No target channel specified — adapter match + any
                        # channel (including None) is fine.
                        skip_native = True
                    elif existing_channel == target_channel:
                        # Exact channel match — compatible.
                        skip_native = True
                    # else: existing_channel is None or differs from
                    # target_channel — fall through to lookup.

                if not skip_native:
                    # Look up stored native refs for the target event.
                    try:
                        list_native_refs = list_fn
                        refs = await list_native_refs(target_event_id)
                    except Exception:
                        self._log.debug(
                            "Failed to enrich relation native ref for "
                            "target_event_id=%s target_adapter=%s "
                            "relation_type=%s",
                            current_rel.target_event_id,
                            target_adapter,
                            current_rel.relation_type,
                            exc_info=True,
                        )
                        refs = []

                    # Select a stored ref only when the destination has
                    # exactly one distinct native target tuple.  Multiple
                    # records for the SAME tuple are harmless duplicates;
                    # multiple distinct tuples are ambiguous and core never
                    # guesses between them.  This keeps synthesized
                    # ``target_native_ref`` evidence consistent with the
                    # binding authority's Phase 3 decision.
                    if target_channel is not None:
                        candidates = [
                            nref
                            for nref in refs
                            if nref.adapter == target_adapter
                            and nref.native_channel_id == target_channel
                        ]
                    else:
                        candidates = [
                            nref for nref in refs if nref.adapter == target_adapter
                        ]

                    distinct: dict[tuple[str | None, str], NativeMessageRef] = {}
                    for nref in candidates:
                        key = (nref.native_channel_id, nref.native_message_id)
                        distinct.setdefault(key, nref)
                    matching = (
                        next(iter(distinct.values())) if len(distinct) == 1 else None
                    )

                    if matching is not None:
                        enriched_native_ref = NativeRef(
                            adapter=matching.adapter,
                            native_channel_id=matching.native_channel_id,
                            native_message_id=matching.native_message_id,
                            native_thread_id=matching.native_thread_id,
                        )
                        new_meta = (
                            dict(current_rel.metadata) if current_rel.metadata else {}
                        )
                        # Preserve the relation's own source-attested ref before
                        # it is destination-scoped away.  Native rendering and
                        # binding must read the destination ref, but the
                        # bridge-context hint surface must keep naming the
                        # target in the platform where the relation was minted
                        # (e.g. the radio packet a reply addresses).  The first
                        # preserved ref wins across repeated enrichments.
                        prior_ref = current_rel.target_native_ref
                        if (
                            prior_ref is not None
                            and RELATION_SOURCE_TARGET_REF_KEY not in new_meta
                            and (
                                prior_ref.adapter != enriched_native_ref.adapter
                                or prior_ref.native_channel_id
                                != enriched_native_ref.native_channel_id
                                or prior_ref.native_message_id
                                != enriched_native_ref.native_message_id
                                or prior_ref.native_thread_id
                                != enriched_native_ref.native_thread_id
                            )
                        ):
                            new_meta[RELATION_SOURCE_TARGET_REF_KEY] = (
                                msgspec.to_builtins(prior_ref)
                            )
                        current_rel = EventRelation(
                            relation_type=current_rel.relation_type,
                            target_event_id=target_event_id,
                            target_native_ref=enriched_native_ref,
                            key=current_rel.key,
                            fallback_text=current_rel.fallback_text,
                            metadata=new_meta,
                        )
                        native_ref_changed = True

                    # No exact match found — strip incompatible ref if it
                    # belongs to the right adapter but wrong/unknown channel.
                    if matching is None and target_channel is not None:
                        existing_ref = current_rel.target_native_ref
                        if (
                            existing_ref is not None
                            and existing_ref.adapter == target_adapter
                            and existing_ref.native_channel_id != target_channel
                        ):
                            current_rel = EventRelation(
                                relation_type=current_rel.relation_type,
                                target_event_id=target_event_id,
                                target_native_ref=None,
                                key=current_rel.key,
                                fallback_text=current_rel.fallback_text,
                                metadata=(
                                    dict(current_rel.metadata)
                                    if current_rel.metadata
                                    else {}
                                ),
                            )
                            native_ref_changed = True

            # -- Phase 2: Text enrichment --------------------------------------
            # Extract original text from the target event to populate
            # fallback_text and metadata["original_text"] when missing.
            # This runs regardless of whether native-ref enrichment succeeded.
            text_changed = False
            _cur_meta = current_rel.metadata or {}
            if callable(get_fn) and (
                not current_rel.fallback_text
                or not _cur_meta.get("original_text")
                or not _cur_meta.get("original_sender_displayname")
                or not _cur_meta.get("original_sender")
            ):
                try:
                    target_event = await get_fn(target_event_id)
                    if target_event is not None:
                        target_payload = getattr(target_event, "payload", None)
                        extracted_text: str | None = None
                        if isinstance(target_payload, dict):
                            extracted_text = select_message_body(
                                target_payload, strict=False
                            )
                        if extracted_text:
                            new_fallback = (
                                current_rel.fallback_text
                                if current_rel.fallback_text
                                else extracted_text
                            )
                            new_meta = (
                                dict(current_rel.metadata)
                                if current_rel.metadata
                                else {}
                            )
                            if "original_text" not in new_meta:
                                new_meta["original_text"] = extracted_text
                            current_rel = EventRelation(
                                relation_type=current_rel.relation_type,
                                target_event_id=target_event_id,
                                target_native_ref=current_rel.target_native_ref,
                                key=current_rel.key,
                                fallback_text=new_fallback,
                                metadata=new_meta,
                            )
                            text_changed = True

                        # -- Sender info enrichment ---------------------------------
                        # Sender labels come exclusively from generic
                        # projected fields (``source_sender_label``,
                        # ``source_sender_short_label``, ``source_sender_id``,
                        # ``source_sender_handle``).  Native identity keys
                        # such as ``displayname``, ``meshtastic.longname``,
                        # ``longname``, or bare ``sender`` are NEVER read
                        # here — core planning does not interpret
                        # transport-native identity.  When no projection
                        # callback is wired, ``original_sender`` falls back
                        # only to the generic ``source_transport_id`` field
                        # (adapter-neutral, not an identity key);
                        # ``original_sender_displayname`` stays unset.
                        sender_meta = (
                            dict(current_rel.metadata) if current_rel.metadata else {}
                        )
                        sender_changed = False

                        projected: Mapping[str, str | None] = {}
                        if project_sender_fn is not None:
                            try:
                                projected = project_sender_fn(target_event) or {}
                            except Exception:
                                self._log.debug(
                                    "project_sender_fn failed for "
                                    "target_event_id=%s; falling back to "
                                    "source_transport_id only",
                                    target_event_id,
                                    exc_info=True,
                                )
                                projected = {}

                        if "original_sender_displayname" not in sender_meta:
                            _dn = projected.get("source_sender_label") or projected.get(
                                "source_sender_short_label"
                            )
                            if _dn:
                                sender_meta["original_sender_displayname"] = str(_dn)
                                sender_changed = True

                        if "original_sender" not in sender_meta:
                            _snd = projected.get("source_sender_id") or projected.get(
                                "source_sender_handle"
                            )
                            if not _snd:
                                # Generic terminal fallback only — not a
                                # native identity key.  Preserved so the
                                # renderer can still attribute the reply
                                # when no projection callback is wired.
                                _snd = getattr(
                                    target_event,
                                    "source_transport_id",
                                    None,
                                )
                            if _snd:
                                sender_meta["original_sender"] = str(_snd)
                                sender_changed = True

                        if sender_changed:
                            current_rel = EventRelation(
                                relation_type=current_rel.relation_type,
                                target_event_id=target_event_id,
                                target_native_ref=current_rel.target_native_ref,
                                key=current_rel.key,
                                fallback_text=current_rel.fallback_text,
                                metadata=sender_meta,
                            )
                            text_changed = True
                except Exception:
                    self._log.debug(
                        "Failed to enrich relation text for "
                        "target_event_id=%s target_adapter=%s "
                        "relation_type=%s",
                        current_rel.target_event_id,
                        target_adapter,
                        current_rel.relation_type,
                        exc_info=True,
                    )

            # -- Phase 3: Destination-scoped target fact -----------------------
            # Every relation carrying a target_event_id gets a
            # core-computed RelationTargetFact for THIS destination (exact
            # adapter instance + exact destination context when known).
            # For mutation relations the fact additionally carries the
            # bound_owned eligibility decision.  Binding reads stored
            # canonical events and NativeMessageRef records only; it never
            # mutates them and never consumes wire/user relation metadata.
            fact = await self._binding_authority.bind(
                current_rel,
                event=event,
                target_adapter=target_adapter,
                target_channel=target_channel,
                cached_get_fn=get_fn if callable(get_fn) else None,
                cached_list_fn=list_fn if callable(list_fn) else None,
            )
            current_rel = msgspec.structs.replace(
                current_rel,
                target_fact=fact,
            )
            fact_changed = True

            new_relations.append(current_rel)
            if native_ref_changed or text_changed or fact_changed:
                changed = True

        if not changed:
            return event

        return msgspec.structs.replace(event, relations=tuple(new_relations))
