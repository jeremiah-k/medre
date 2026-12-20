"""Destination-scoped enrichment preserves the source-attested relation ref.

When :meth:`RelationEnricher.enrich_for_target` replaces a relation's
foreign ``target_native_ref`` with the destination adapter's ref (native
rendering and mutation binding read destination-scoped identity), the
original source-attested ref is preserved under
``RELATION_SOURCE_TARGET_REF_KEY`` so the bridge-context hint keeps
naming the target in the platform where the relation was minted.

Complements the behavioural tests in ``test_relation_enricher.py`` and
the hint-export pins in ``test_bridge_context.py``.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from medre.core.events.canonical import (
    RELATION_SOURCE_TARGET_REF_KEY,
    CanonicalEvent,
    EventRelation,
    NativeMessageRef,
    NativeRef,
)
from medre.core.events.metadata import EventMetadata
from medre.core.planning.relation_enricher import RelationEnricher
from tests.helpers.content_reads import CannedContentReads, inspection_rows
from tests.helpers.relation_events import (
    make_native_message_ref as _make_native_message_ref,
)
from tests.helpers.relation_events import make_native_ref as _make_nref
from tests.helpers.relation_events import make_relation as _rel
from tests.helpers.relation_events import make_source_event as _make_event
from tests.helpers.relation_events import make_target_event as _make_target_event

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class PreservedRefStorage(CannedContentReads):
    """Duck-typed fake storage with canned events and native refs."""

    def __init__(
        self,
        events: dict[str, CanonicalEvent] | None = None,
        native_refs: dict[str, list[NativeMessageRef]] | None = None,
    ) -> None:
        self._events = events or {}
        self._native_refs = native_refs or {}

    async def list_native_refs_for_event(
        self, event_id: str, *, metadata_only: bool = False
    ) -> list[NativeMessageRef]:
        return inspection_rows(
            list(self._native_refs.get(event_id, [])),
            "native_message_refs",
            metadata_only,
        )


def _storage_with_radio_and_destination_target() -> PreservedRefStorage:
    """Target event holding both the radio packet ref and a destination ref."""
    return PreservedRefStorage(
        events={"target-001": _make_target_event(event_id="target-001")},
        native_refs={
            "target-001": [
                _make_native_message_ref(
                    event_id="target-001",
                    adapter="mesh-1",
                    channel="0",
                    msg_id="dst-1",
                ),
                _make_native_message_ref(
                    event_id="target-001",
                    adapter="radio",
                    channel="0",
                    msg_id="pkt-42",
                ),
            ]
        },
    )


async def _enriched(
    storage: Any, relation: EventRelation
) -> CanonicalEvent:
    enricher = RelationEnricher(
        storage=storage, logger=logging.getLogger("test.preserved_ref")
    )
    event = _make_event(event_id="src-hint", relations=(relation,))
    return await enricher.enrich_for_target(
        event, target_adapter="mesh-1", target_channel="0"
    )


# ---------------------------------------------------------------------------
# Preservation behaviour
# ---------------------------------------------------------------------------


class TestReplacementPreservesSourceTargetRef:
    """A replaced foreign ref is preserved; nothing is ever synthesized."""

    async def test_replacement_preserves_foreign_ref_in_metadata(self) -> None:
        """A radio-native ref replaced by the destination ref is preserved."""
        radio_ref = _make_nref(adapter="radio", channel="0", msg_id="pkt-42")
        result = await _enriched(
            _storage_with_radio_and_destination_target(),
            _rel(
                target_event_id="target-001",
                target_native_ref=radio_ref,
            ),
        )
        rel = result.relations[0]
        # Destination rendering keeps the destination-scoped ref.
        assert (
            rel.target_native_ref.adapter,
            rel.target_native_ref.native_message_id,
        ) == (
            "mesh-1",
            "dst-1",
        )
        preserved = rel.metadata[RELATION_SOURCE_TARGET_REF_KEY]
        assert preserved == {
            "adapter": "radio",
            "native_channel_id": "0",
            "native_message_id": "pkt-42",
            "native_thread_id": None,
        }

    async def test_first_preserved_ref_wins_across_re_enrichment(self) -> None:
        """A second enrichment must not clobber the first preserved ref."""
        radio_ref = _make_nref(adapter="radio", channel="0", msg_id="pkt-42")
        storage = _storage_with_radio_and_destination_target()
        enricher = RelationEnricher(
            storage=storage, logger=logging.getLogger("test.preserved_ref")
        )
        event = _make_event(
            event_id="src-hint-2",
            relations=(
                _rel(
                    target_event_id="target-001",
                    target_native_ref=radio_ref,
                ),
            ),
        )
        once = await enricher.enrich_for_target(
            event, target_adapter="mesh-1", target_channel="0"
        )
        # Re-enrich for the same destination: the ref already matches, so no
        # second preservation pass may rewrite the stored original.
        twice = await enricher.enrich_for_target(
            once, target_adapter="mesh-1", target_channel="0"
        )
        assert (
            twice.relations[0].metadata[RELATION_SOURCE_TARGET_REF_KEY][
                "native_message_id"
            ]
            == "pkt-42"
        )

    async def test_attachment_without_prior_ref_records_no_preserved_ref(
        self,
    ) -> None:
        """Attaching a destination ref to a ref-less relation synthesizes
        nothing: no preserved ref is recorded."""
        storage = PreservedRefStorage(
            events={"target-001": _make_target_event(event_id="target-001")},
            native_refs={
                "target-001": [
                    _make_native_message_ref(
                        event_id="target-001",
                        adapter="mesh-1",
                        channel="0",
                        msg_id="dst-1",
                    ),
                ]
            },
        )
        result = await _enriched(
            storage,
            _rel(target_event_id="target-001", target_native_ref=None),
        )
        rel = result.relations[0]
        assert (
            rel.target_native_ref.adapter,
            rel.target_native_ref.native_message_id,
        ) == (
            "mesh-1",
            "dst-1",
        )
        assert RELATION_SOURCE_TARGET_REF_KEY not in rel.metadata

    async def test_identical_replacement_records_no_preserved_ref(self) -> None:
        """Replacing a ref with an identical tuple records no preservation."""
        same_ref = _make_nref(adapter="mesh-1", channel="0", msg_id="dst-1")
        storage = PreservedRefStorage(
            events={"target-001": _make_target_event(event_id="target-001")},
            native_refs={
                "target-001": [
                    _make_native_message_ref(
                        event_id="target-001",
                        adapter="mesh-1",
                        channel="0",
                        msg_id="dst-1",
                    ),
                ]
            },
        )
        result = await _enriched(
            storage,
            _rel(
                target_event_id="target-001",
                target_native_ref=same_ref,
            ),
        )
        assert RELATION_SOURCE_TARGET_REF_KEY not in result.relations[0].metadata


@pytest.mark.parametrize(
    ("relation_type", "expected_relation"),
    [("reply", "reply"), ("reaction", "reaction")],
)
async def test_reply_and_reaction_relations_preserve_the_packet_ref(
    relation_type: str, expected_relation: str
) -> None:
    """Both replied and reacted relations keep the addressed packet ref."""
    radio_ref = _make_nref(adapter="radio", channel="0", msg_id="pkt-42")
    result = await _enriched(
        _storage_with_radio_and_destination_target(),
        _rel(
            relation_type=relation_type,
            target_event_id="target-001",
            target_native_ref=radio_ref,
        ),
    )
    rel = result.relations[0]
    assert rel.relation_type == expected_relation
    assert rel.target_native_ref.native_message_id == "dst-1"
    assert (
        rel.metadata[RELATION_SOURCE_TARGET_REF_KEY]["native_message_id"]
        == "pkt-42"
    )
