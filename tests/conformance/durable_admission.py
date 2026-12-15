"""Shared SDK-free admission and restart contract for decoded provider facts."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import msgspec
import pytest

from medre.core.engine.pipeline import PipelineRunner
from medre.core.events import CanonicalEvent
from medre.core.ingress import IngressProvenance
from medre.core.routing import Router
from medre.core.storage.sqlite.storage import SQLiteStorage
from tests.helpers.pipeline import make_pipeline_config_for_pipeline


async def assert_durable_admission(
    event: CanonicalEvent, path: Path, provenance: IngressProvenance
) -> None:
    """Preserve first admission across reopen and a duplicate native fact.

    The source has already decoded the fixture. A new canonical ID models
    a decoder allocating a fresh ID for the same native identity. This
    exercises the core boundary, not the provider's cursor or SDK.
    """
    native = event.source_native_ref
    assert native is not None
    identity = (native.adapter, native.native_channel_id, native.native_message_id)
    status = "suppressed_history" if provenance == "history" else "pending"
    storage = SQLiteStorage(str(path))
    await storage.initialize()
    try:
        runner = PipelineRunner(make_pipeline_config_for_pipeline(storage, Router([])))
        admitted = await runner.admit_ingress(event, provenance)
        assert admitted.created and admitted.event_id == event.event_id
        assert admitted.work_status == status
        original = await storage.get(event.event_id)
        assert original is not None
        assert original.source_native_ref == native
        # Unscoped reads carry identity only, even while ingress owns content.
        assert original.payload == {}
        owned = await storage.read_event_for_ingress(event.event_id)
        if provenance == "history":
            assert owned.status == "denied"
        else:
            assert owned.status == "retained" and owned.event is not None
            assert owned.event.payload == event.payload
        assert len(original.relations) == len(event.relations)
        for expected, stored in zip(event.relations, original.relations, strict=True):
            assert stored.relation_type == expected.relation_type
            assert stored.target_native_ref == expected.target_native_ref
            # Relation keys are retained content, not identity metadata.
            assert stored.key is None
        if owned.event is not None:
            for expected, stored in zip(
                event.relations, owned.event.relations, strict=True
            ):
                assert stored.key == expected.key
        assert await storage.count_ingress_work_by_status() == {status: 1}
    finally:
        await storage.close()

    reopened = SQLiteStorage(str(path))
    await reopened.initialize()
    try:
        runner = PipelineRunner(make_pipeline_config_for_pipeline(reopened, Router([])))
        regenerated = msgspec.structs.replace(
            event,
            event_id=str(uuid4()),
            payload={**event.payload, "body": "different duplicate content"},
        )
        for repeated in (event, regenerated):
            duplicate = await runner.admit_ingress(repeated, "recovered")
            assert duplicate.duplicate and not duplicate.created
            assert duplicate.event_id == event.event_id
            assert duplicate.work_status == status
            assert duplicate.provenance == provenance
            if repeated.event_id != event.event_id:
                assert await reopened.get(repeated.event_id) is None
        assert await reopened.resolve_native_ref(*identity) == event.event_id
        refs = await reopened.list_native_refs_for_event(event.event_id)
        assert len(refs) == 1
        assert refs[0].event_id == event.event_id
        assert (
            refs[0].adapter,
            refs[0].native_channel_id,
            refs[0].native_message_id,
        ) == identity
        assert refs[0].direction == "inbound"
        assert refs[0].native_thread_id == native.native_thread_id
        assert await reopened.get(event.event_id) == original
        restored = await reopened.read_event_for_ingress(event.event_id)
        assert restored == owned
        assert await reopened.count_ingress_work_by_status() == {status: 1}
        claimed = await reopened.claim_ingress_work(
            worker_id="fixture-owner", limit=2, lease_seconds=60
        )
        if provenance == "history":
            assert claimed == []
        else:
            assert len(claimed) == 1 and claimed[0].event_id == event.event_id
            assert await reopened.complete_ingress_work(
                event.event_id, worker_id="fixture-owner"
            )
            assert await reopened.count_ingress_work_by_status() == {"completed": 1}
            assert (
                await reopened.read_event_for_ingress(event.event_id)
            ).status == "denied"
    finally:
        await reopened.close()


class DurableAdmissionContract:
    """Use each provider's existing real SDK-free decoded_event fixture."""

    @pytest.mark.parametrize("provenance", ["live", "history"])
    async def test_durable_admission_survives_restart(
        self,
        decoded_event: CanonicalEvent,
        tmp_path: Path,
        provenance: IngressProvenance,
    ) -> None:
        await assert_durable_admission(
            decoded_event, tmp_path / "ingress.db", provenance
        )
