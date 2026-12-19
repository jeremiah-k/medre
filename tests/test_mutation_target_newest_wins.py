"""Focused tests for newest-delivered-wins ordering of native mutation targets.

A durable retry of an older ``message.edited`` / ``message.deleted`` event
must never apply after a newer mutation of the same native target message
has landed: the outbox orders retries by due time globally, so without a
per-target ordering check the stale retry overwrites the newer delivered
state. These tests prove the delivery-point gate:

* a retry whose native mutation target already received a newer landed
  mutation is SUPPRESSED with evidence before rendering and adapter
  dispatch, and the newer delivered state stays;
* the retry of the newest mutation still delivers;
* retries of unrelated native targets in the same destination are
  unaffected;
* the sibling match keys on the durable relation evidence (resolved
  target event and the relation's own native ref triple).

All adapters are the generic synthetic presentation fake — no SDK imports,
no platform conditionals.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from medre.adapters.fakes.presentation import FakePresentationAdapter
from medre.core.contracts.adapter import AdapterCapabilities, AdapterSendError
from medre.core.engine.pipeline import PipelineRunner
from medre.core.events import CanonicalEvent
from medre.core.events.canonical import DeliveryReceipt, NativeMessageRef, NativeRef
from medre.core.planning.delivery_plan import (
    DeliveryPlan,
    DeliveryStrategy,
    RetryPolicy,
)
from medre.core.routing import Route, Router, RouteSource, RouteTarget
from medre.core.storage.sqlite.storage import SQLiteStorage
from medre.runtime.retry import RetryWorker
from tests.helpers.pipeline import make_event, make_pipeline_config_for_pipeline
from tests.helpers.storage_outbox import make_outbox_item

# ---------------------------------------------------------------------------
# Synthetic world (generic; no platform specifics)
# ---------------------------------------------------------------------------

DEST_ADAPTER = "presentation-dest"
DEST_CHANNEL = "dest-room-1"

#: Identity facts of the original author.  ``ORIGIN_ACTOR`` matches the
#: ``source_transport_id`` default of :func:`make_event` so the mutation
#: event built through that helper carries pairwise-equal identity facts.
ORIGIN_ADAPTER = "origin-feed"
ORIGIN_ACTOR = "node-1"

ORIGINAL_A_ID = "orig-evt-a"
ORIGINAL_B_ID = "orig-evt-b"

#: Controlled clock step that clears the largest backoff (60s cap) between
#: worker cycles.
_CYCLE_STEP_SECONDS = 120.0


def _original_event(event_id: str, text: str) -> CanonicalEvent:
    """A stored original message authored by ORIGIN_* in DEST_CHANNEL."""
    return make_event(
        event_id=event_id,
        event_kind="message.text",
        source_adapter=ORIGIN_ADAPTER,
        source_channel_id=DEST_CHANNEL,
        payload={"text": text},
    )


def _native_ref(
    msg_id: str,
    *,
    event_id: str,
) -> NativeMessageRef:
    return NativeMessageRef(
        id=f"nref-{event_id}-{msg_id}",
        event_id=event_id,
        adapter=DEST_ADAPTER,
        native_channel_id=DEST_CHANNEL,
        native_message_id=msg_id,
        native_thread_id=None,
        native_relation_id=None,
        direction="outbound",
        metadata={},
    )


def _edit_event(
    event_id: str,
    text: str,
    *,
    target_event_id: str | None,
    target_native_ref: NativeRef | None = None,
) -> CanonicalEvent:
    """A mutation event carrying the same identity facts as the original."""
    relation = _edit_relation(
        target_event_id=target_event_id, target_native_ref=target_native_ref
    )
    return make_event(
        event_id=event_id,
        event_kind="message.edited",
        source_adapter=ORIGIN_ADAPTER,
        source_channel_id=DEST_CHANNEL,
        payload={"text": text},
        relations=(relation,),
    )


def _edit_relation(
    *,
    target_event_id: str | None,
    target_native_ref: NativeRef | None,
):
    from medre.core.events.canonical import EventRelation

    return EventRelation(
        relation_type="edit",
        target_event_id=target_event_id,
        target_native_ref=target_native_ref,
        key=None,
        fallback_text=None,
    )


def _route() -> Route:
    return Route(
        id="mutation-order-route",
        source=RouteSource(
            adapter=ORIGIN_ADAPTER,
            event_kinds=("message.edited", "message.deleted"),
            channel=None,
        ),
        targets=[RouteTarget(adapter=DEST_ADAPTER, channel=DEST_CHANNEL)],
    )


def _plan(event: CanonicalEvent) -> DeliveryPlan:
    return DeliveryPlan(
        plan_id="plan:mutation-order",
        event_id=event.event_id,
        target=RouteTarget(adapter=DEST_ADAPTER, channel=DEST_CHANNEL),
        primary_strategy=DeliveryStrategy(method="direct"),
    )


class _RecordingEditAdapter(FakePresentationAdapter):
    """Presentation fake recording delivery order.

    Events named in ``fail_once`` fail their next delivery with a transient
    adapter error — exactly one failed attempt — and deliver normally after
    that, so the retry cycle reaches the adapter and its content is
    observable.
    """

    def __init__(self, adapter_id: str) -> None:
        super().__init__(adapter_id=adapter_id)
        self._capabilities = AdapterCapabilities(
            text=True,
            edits="native",
            deletes="native",
        )
        self.fail_once: set[str] = set()

    async def deliver(self, result):
        if result.event_id in self.fail_once:
            self.fail_once.discard(result.event_id)
            raise AdapterSendError("simulated transient edit failure", transient=True)
        return await super().deliver(result)


#: Transient failures must produce retryable rows, matching a runtime
#: route with automatic retries configured.
_ROUTE_RETRY_POLICY = RetryPolicy(max_attempts=3, backoff_base=1.0, jitter=False)


def _make_runner(
    storage: SQLiteStorage,
    adapter: _RecordingEditAdapter,
) -> PipelineRunner:
    config = make_pipeline_config_for_pipeline(
        storage=storage,
        router=Router(routes=[_route()]),
        adapters={DEST_ADAPTER: adapter},
    )
    config.route_retry_policies = {_route().id: _ROUTE_RETRY_POLICY}
    return PipelineRunner(config)


async def _seed_original(
    storage: SQLiteStorage,
    event_id: str,
    native_message_id: str,
) -> None:
    await storage.append(_original_event(event_id, "original body"))
    await storage.store_native_ref(_native_ref(native_message_id, event_id=event_id))


async def _run_retry_cycles(
    storage: SQLiteStorage,
    runner: PipelineRunner,
    *,
    cycles: int,
) -> None:
    """Drive controlled RetryWorker cycles with an advancing clock."""
    worker = RetryWorker(
        storage,
        runner,
        None,
        enabled=True,
        interval_seconds=0.05,
    )
    now = datetime.now(timezone.utc)
    for _ in range(cycles):
        await worker._process_due(now)
        now = now + timedelta(seconds=_CYCLE_STEP_SECONDS)


def _delivered_event_ids(adapter: _RecordingEditAdapter) -> list[str]:
    return [result.event_id for result in adapter.delivered_payloads]


# ---------------------------------------------------------------------------
# Newest-delivered-wins ordering gate
# ---------------------------------------------------------------------------


class TestStaleRetryDroppedWithEvidence:
    async def test_retry_of_older_edit_after_newer_edit_landed_is_dropped(
        self,
        temp_storage: SQLiteStorage,
    ) -> None:
        """A retry whose native target already received a newer landed edit
        is suppressed with evidence; the newer delivered state stays."""
        await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")

        adapter = _RecordingEditAdapter(DEST_ADAPTER)
        runner = _make_runner(temp_storage, adapter)
        await runner.start()
        try:
            older = _edit_event(
                "edit-evt-older", "older body", target_event_id=ORIGINAL_A_ID
            )
            newer = _edit_event(
                "edit-evt-newer", "newer body", target_event_id=ORIGINAL_A_ID
            )

            # The older edit's first attempt fails transiently; the newer
            # edit lands. The older row sits in retry_wait.
            adapter.fail_once.add(older.event_id)
            await runner.handle_ingress(older)
            await runner.handle_ingress(newer)

            landed = await temp_storage.list_receipts_for_event(newer.event_id)
            assert [r.status for r in landed] == ["sent"]

            # The retry cycle: without per-target ordering the stale retry
            # applies after the newer edit landed.
            await _run_retry_cycles(temp_storage, runner, cycles=3)

            # The stale retry never reached the adapter: the delivered
            # state stays the newer edit.
            assert _delivered_event_ids(adapter) == [newer.event_id]

            receipts = await temp_storage.list_receipts_for_event(older.event_id)
            statuses = [r.status for r in receipts]
            assert "failed" in statuses
            assert "suppressed" in statuses
            suppressed = next(r for r in receipts if r.status == "suppressed")
            assert suppressed.receipt_kind == "lifecycle"
            assert suppressed.failure_kind == "capability_suppressed"
            assert suppressed.error is not None
            assert suppressed.error.startswith("mutation_target_superseded:")
            assert newer.event_id in suppressed.error

            items = await temp_storage.list_outbox_items_for_event(older.event_id)
            assert [item.status for item in items] == ["abandoned"]
        finally:
            await runner.stop()

    async def test_retry_dropped_by_sibling_native_ref_without_resolved_target(
        self,
        temp_storage: SQLiteStorage,
    ) -> None:
        """A sibling whose stored relation carries only its native ref
        (target event resolved only on the in-flight copy) still orders the
        retry: the relation's own native ref triple is durable evidence."""
        await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")

        adapter = _RecordingEditAdapter(DEST_ADAPTER)
        runner = _make_runner(temp_storage, adapter)
        await runner.start()
        try:
            older = _edit_event(
                "edit-evt-older", "older body", target_event_id=ORIGINAL_A_ID
            )
            # The newer sibling is stored exactly as an adapter emits it:
            # the relation carries the native ref of the edited message and
            # no resolved target event id, so only the relation's own
            # native ref triple can identify its target.
            newer = _edit_event(
                "edit-evt-newer",
                "newer body",
                target_event_id=None,
                target_native_ref=NativeRef(DEST_ADAPTER, DEST_CHANNEL, "out-msg-1"),
            )

            adapter.fail_once.add(older.event_id)
            await runner.handle_ingress(older)
            await temp_storage.append(newer)

            # The sibling landed: its durable obligation for this
            # destination was scheduled after the older row and its
            # delivery produced a sent receipt.
            sibling_row = make_outbox_item(
                delivery_plan_id="plan:mutation-order",
                target_adapter=DEST_ADAPTER,
                target_channel=DEST_CHANNEL,
                event_id=newer.event_id,
            )
            await temp_storage.create_outbox_item(sibling_row)
            landing = DeliveryReceipt(
                receipt_id="rcpt-sibling-landing",
                event_id=newer.event_id,
                delivery_plan_id=sibling_row.delivery_plan_id,
                target_adapter=DEST_ADAPTER,
                target_channel=DEST_CHANNEL,
                route_id=sibling_row.route_id,
                status="sent",
                attempt_number=1,
                outbox_id=sibling_row.outbox_id,
                created_at=datetime.now(timezone.utc),
            )
            await temp_storage.append_receipt(landing)
            await temp_storage.mark_outbox_sent(
                sibling_row.outbox_id,
                receipt_id=landing.receipt_id,
                attempt_number=1,
            )

            await _run_retry_cycles(temp_storage, runner, cycles=3)

            # The stale retry never reached the adapter; the newer sibling
            # in this scenario is durable landing evidence only.
            assert _delivered_event_ids(adapter) == []
            receipts = await temp_storage.list_receipts_for_event(older.event_id)
            assert any(r.status == "suppressed" for r in receipts)
            items = await temp_storage.list_outbox_items_for_event(older.event_id)
            assert [item.status for item in items] == ["abandoned"]
        finally:
            await runner.stop()


class TestNewestEditRetryStillWorks:
    async def test_retry_of_newest_edit_delivers(
        self,
        temp_storage: SQLiteStorage,
    ) -> None:
        """A retry of the newest edit delivers: only an older landed
        sibling, never blocks the newest mutation's own retry."""
        await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")

        adapter = _RecordingEditAdapter(DEST_ADAPTER)
        runner = _make_runner(temp_storage, adapter)
        await runner.start()
        try:
            older = _edit_event(
                "edit-evt-older", "older body", target_event_id=ORIGINAL_A_ID
            )
            newer = _edit_event(
                "edit-evt-newer", "newer body", target_event_id=ORIGINAL_A_ID
            )

            # The older edit lands; the newest edit fails its first attempt.
            await runner.handle_ingress(older)
            adapter.fail_once.add(newer.event_id)
            await runner.handle_ingress(newer)

            await _run_retry_cycles(temp_storage, runner, cycles=3)

            # The newest edit's retry reached the adapter and delivered.
            assert _delivered_event_ids(adapter) == [
                older.event_id,
                newer.event_id,
            ]
            receipts = await temp_storage.list_receipts_for_event(newer.event_id)
            assert "sent" in [r.status for r in receipts]
            items = await temp_storage.list_outbox_items_for_event(newer.event_id)
            assert [item.status for item in items] == ["sent"]
        finally:
            await runner.stop()


class TestUnrelatedTargetsUnaffected:
    async def test_retry_of_other_native_target_still_delivers(
        self,
        temp_storage: SQLiteStorage,
    ) -> None:
        """A newer edit of a DIFFERENT native message in the same
        destination never blocks the older message's retry."""
        await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")
        await _seed_original(temp_storage, ORIGINAL_B_ID, "out-msg-2")

        adapter = _RecordingEditAdapter(DEST_ADAPTER)
        runner = _make_runner(temp_storage, adapter)
        await runner.start()
        try:
            older = _edit_event("edit-evt-a", "body a", target_event_id=ORIGINAL_A_ID)
            newer_other_target = _edit_event(
                "edit-evt-b", "body b", target_event_id=ORIGINAL_B_ID
            )

            adapter.fail_once.add(older.event_id)
            await runner.handle_ingress(older)
            await runner.handle_ingress(newer_other_target)

            await _run_retry_cycles(temp_storage, runner, cycles=3)

            # Both edits reached the adapter: the unrelated target's newer
            # edit landed, and the older message's retry still delivered.
            assert _delivered_event_ids(adapter) == [
                newer_other_target.event_id,
                older.event_id,
            ]
            receipts = await temp_storage.list_receipts_for_event(older.event_id)
            assert "sent" in [r.status for r in receipts]
        finally:
            await runner.stop()
