"""Focused tests for newest-delivered-wins ordering of native mutation targets.

A durable retry of an older ``message.edited`` / ``message.deleted`` event
must never apply after a newer mutation of the same native target message
has landed: the outbox orders retries by due time globally, so without a
per-target ordering check the stale retry overwrites the newer delivered
state. These tests prove the delivery-point gate:

* a retry whose native mutation target already received a newer landed
  mutation is SUPPRESSED with evidence before rendering and adapter
  dispatch, and the newer delivered state stays;
* a newer mutation that lands inside the dispatch window — after the
  pre-render ordering read but before the fenced native call — still
  suppresses the older dispatch at the native-start re-check;
* the retry of the newest mutation still delivers;
* retries of unrelated native targets in the same destination are
  unaffected;
* the sibling match keys on the durable relation evidence (resolved
  target event and the relation's own native ref triple), orders
  equal-timestamp admissions by the durable outbox identity, and only
  counts a sent receipt belonging to the qualifying sibling obligation.

All adapters are the generic synthetic presentation fake — no SDK imports,
no platform conditionals.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from medre.adapters.fakes.presentation import FakePresentationAdapter
from medre.core.contracts.adapter import (
    AdapterCapabilities,
    AdapterHandoffResult,
    AdapterSendError,
)
from medre.core.engine.pipeline import PipelineRunner
from medre.core.events import CanonicalEvent
from medre.core.events.canonical import (
    DeliveryReceipt,
    EventRelation,
    NativeMessageRef,
    NativeRef,
)
from medre.core.planning.delivery_plan import RetryPolicy
from medre.core.rendering.renderer import RenderingResult
from medre.core.routing import Route, Router, RouteSource, RouteTarget
from medre.core.storage.backend import DeliveryOutboxItem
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
) -> EventRelation:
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

    async def deliver(self, result: RenderingResult) -> AdapterHandoffResult:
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


def _make_landing_receipt(
    *,
    receipt_id: str,
    event_id: str,
    outbox_id: str,
    delivery_plan_id: str = "plan:mutation-order",
    adapter_message_id: str | None = None,
    target_channel: str | None = DEST_CHANNEL,
) -> DeliveryReceipt:
    """A sent landing receipt correlated to one durable obligation."""
    return DeliveryReceipt(
        receipt_id=receipt_id,
        event_id=event_id,
        delivery_plan_id=delivery_plan_id,
        target_adapter=DEST_ADAPTER,
        target_channel=target_channel,
        route_id="route-1",
        status="sent",
        attempt_number=1,
        outbox_id=outbox_id,
        adapter_message_id=adapter_message_id,
        created_at=datetime.now(timezone.utc),
    )


async def _land_sibling(
    storage: SQLiteStorage,
    *,
    receipt_id: str,
    sibling_row: DeliveryOutboxItem,
    adapter_message_id: str | None = None,
) -> None:
    """Commit a sibling landing correlated to its durable obligation."""
    landing = _make_landing_receipt(
        receipt_id=receipt_id,
        event_id=sibling_row.event_id,
        outbox_id=sibling_row.outbox_id,
        delivery_plan_id=sibling_row.delivery_plan_id,
        adapter_message_id=adapter_message_id,
        target_channel=sibling_row.target_channel,
    )
    await storage.append_receipt(landing)
    await storage.mark_outbox_sent(
        sibling_row.outbox_id,
        receipt_id=landing.receipt_id,
        attempt_number=1,
    )


def _make_sibling_row(
    *,
    outbox_id: str,
    event_id: str,
    created_at: str,
    attempt_number: int = 1,
) -> DeliveryOutboxItem:
    return DeliveryOutboxItem(
        outbox_id=outbox_id,
        event_id=event_id,
        route_id="route-1",
        delivery_plan_id="plan:mutation-order",
        target_adapter=DEST_ADAPTER,
        target_channel=DEST_CHANNEL,
        attempt_number=attempt_number,
        created_at=created_at,
        updated_at=created_at,
        next_attempt_at=(
            datetime.fromisoformat(created_at) + timedelta(hours=1)
        ).isoformat(),
    )


# ---------------------------------------------------------------------------
# Newest-delivered-wins ordering gate
# ---------------------------------------------------------------------------


async def test_retry_of_older_edit_after_newer_edit_landed_is_dropped(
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


def _source_native_ref(msg_id: str) -> NativeMessageRef:
    """The origin-side ref of an original message, as ingress persists it."""
    return NativeMessageRef(
        id=f"nref-{msg_id}-source",
        event_id=ORIGINAL_A_ID,
        adapter=ORIGIN_ADAPTER,
        native_channel_id=DEST_CHANNEL,
        native_message_id=msg_id,
        native_thread_id=None,
        native_relation_id=None,
        direction="inbound",
        metadata={},
    )


async def test_sibling_with_unresolved_source_ref_still_orders_retry(
    temp_storage: SQLiteStorage,
) -> None:
    """A sibling stored before its target resolved — NULL target event id,
    raw source-side native ref — is still matched through the resolved
    target's stored native references.

    Ingress persists a mutation relation exactly as the adapter decoded it:
    the target reference names the origin platform's message, and the
    canonical target event id fills in only when the original was already
    admitted at sibling ingress. A sibling admitted earlier keeps the raw
    source-space reference and a NULL target event id, so the destination-
    scoped fact triple and the resolved target event cannot identify it
    directly; the resolved target's own stored references must."""
    await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")
    await temp_storage.store_native_ref(_source_native_ref("src-msg-1"))

    adapter = _RecordingEditAdapter(DEST_ADAPTER)
    runner = _make_runner(temp_storage, adapter)
    await runner.start()
    try:
        older = _edit_event(
            "edit-evt-older", "older body", target_event_id=ORIGINAL_A_ID
        )
        # Raw ingress shape: the sibling was appended before the target
        # resolved, so its stored relation carries the origin-side
        # reference and no canonical target event id.
        newer = _edit_event(
            "edit-evt-newer",
            "newer body",
            target_event_id=None,
            target_native_ref=NativeRef(ORIGIN_ADAPTER, DEST_CHANNEL, "src-msg-1"),
        )
        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        await temp_storage.append(newer)

        sibling_row = make_outbox_item(
            delivery_plan_id="plan:mutation-order",
            target_adapter=DEST_ADAPTER,
            target_channel=DEST_CHANNEL,
            event_id=newer.event_id,
        )
        await temp_storage.create_outbox_item(sibling_row)
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-source-ref-sibling-landing",
            sibling_row=sibling_row,
        )

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        # The stale retry never reached the adapter — the sibling is
        # durable landing evidence only and itself never dispatches — and
        # the older obligation is terminally abandoned.
        assert _delivered_event_ids(adapter) == []
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        suppressed = [r for r in receipts if r.status == "suppressed"]
        assert suppressed
        assert suppressed[0].error is not None
        assert newer.event_id in suppressed[0].error
        items = await temp_storage.list_outbox_items_for_event(older.event_id)
        assert [item.status for item in items] == ["abandoned"]
    finally:
        await runner.stop()


async def test_default_channel_landing_orders_retry_via_native_message_id(
    temp_storage: SQLiteStorage,
) -> None:
    """A sibling landing whose route used the adapter default channel
    orders a retry bound through an explicit-channel route.

    Stored ``target_channel`` is route-level and may legitimately differ
    for the same native message: the landing's adapter-confirmed native
    message id is the destination evidence, so a default-channel landing
    of the same native target still supersedes an explicit-channel
    retry."""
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
        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        await temp_storage.append(newer)

        # The sibling's obligation rode a default-channel route: no
        # route-level channel, and its landing receipt carries the
        # adapter-confirmed native message id of this target.
        sibling_row = make_outbox_item(
            delivery_plan_id="plan:mutation-order",
            target_adapter=DEST_ADAPTER,
            target_channel=None,
            event_id=newer.event_id,
        )
        await temp_storage.create_outbox_item(sibling_row)
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-default-channel-landing",
            sibling_row=sibling_row,
            adapter_message_id="out-msg-1",
        )

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        assert _delivered_event_ids(adapter) == []
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        suppressed = [r for r in receipts if r.status == "suppressed"]
        assert suppressed
        assert newer.event_id in (suppressed[0].error or "")
        items = await temp_storage.list_outbox_items_for_event(older.event_id)
        assert [item.status for item in items] == ["abandoned"]
    finally:
        await runner.stop()


async def test_sibling_landing_on_other_native_message_does_not_order_retry(
    temp_storage: SQLiteStorage,
) -> None:
    """A sibling that landed a different native message in another
    channel never orders this retry: neither the native message id nor
    the destination channel matches, so the older retry delivers."""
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
        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        await temp_storage.append(newer)

        sibling_row = make_outbox_item(
            delivery_plan_id="plan:mutation-order",
            target_adapter=DEST_ADAPTER,
            target_channel="other-room",
            event_id=newer.event_id,
        )
        await temp_storage.create_outbox_item(sibling_row)
        # The landing is production-consistent: the receipt names the
        # obligation's own destination channel and the native message the
        # sibling's adapter actually confirmed — a different native
        # message in a different channel than this target's.
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-other-message-landing",
            sibling_row=sibling_row,
            adapter_message_id="out-other-msg",
        )

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        # The retry delivers: the sibling's landing names another native
        # message in another channel, so it is not ordering evidence for
        # this target.
        assert _delivered_event_ids(adapter) == [older.event_id]
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        assert not [r for r in receipts if r.status == "suppressed"]
    finally:
        await runner.stop()


async def test_sibling_landing_same_id_in_other_channel_does_not_order_retry(
    temp_storage: SQLiteStorage,
) -> None:
    """A sibling that landed the shared native message id in another
    channel never orders this retry: the landing receipt names its own
    route channel, which differs from this target's native channel, so
    the complete native identity does not match and the older retry
    delivers."""
    await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")
    # The original exists in two destination channels on the adapter
    # sharing one native message id: native identity is the channel and
    # the id together, never the id alone.
    await temp_storage.store_native_ref(
        NativeMessageRef(
            id=f"nref-{ORIGINAL_A_ID}-second-channel",
            event_id=ORIGINAL_A_ID,
            adapter=DEST_ADAPTER,
            native_channel_id="dest-room-2",
            native_message_id="out-msg-1",
            native_thread_id=None,
            native_relation_id=None,
            direction="outbound",
            metadata={},
        )
    )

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
        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        await temp_storage.append(newer)

        sibling_row = make_outbox_item(
            delivery_plan_id="plan:mutation-order",
            target_adapter=DEST_ADAPTER,
            target_channel="dest-room-2",
            event_id=newer.event_id,
        )
        await temp_storage.create_outbox_item(sibling_row)
        # Production-consistent landing: the receipt names the sibling
        # obligation's own destination channel and the adapter-confirmed
        # id of the copy in that channel — the same id this target names,
        # in a different native channel.
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-same-id-other-channel-landing",
            sibling_row=sibling_row,
            adapter_message_id="out-msg-1",
        )

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        # The retry delivers: a landing of the shared id in another
        # channel is a different native message than this target, so it
        # is not ordering evidence here.
        assert _delivered_event_ids(adapter) == [older.event_id]
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        assert not [r for r in receipts if r.status == "suppressed"]
    finally:
        await runner.stop()


async def test_retry_dropped_by_sibling_native_ref_without_resolved_target(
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
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-sibling-landing",
            sibling_row=sibling_row,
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


async def test_sibling_landing_between_ordering_reads_suppresses_at_native_start(
    temp_storage: SQLiteStorage,
) -> None:
    """A newer sibling that lands inside the dispatch window — after the
    pre-render ordering read, while rendering waits — suppresses the older
    mutation at the pre-native re-check, before the fenced native call."""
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
        await temp_storage.append(newer)

        # The older mutation is admitted first and its first attempt fails,
        # so its durable obligation sits in retry_wait.
        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)

        # A queued newer obligation is admitted after the older row.
        sibling_row = make_outbox_item(
            delivery_plan_id="plan:mutation-order",
            target_adapter=DEST_ADAPTER,
            target_channel=DEST_CHANNEL,
            event_id=newer.event_id,
        )
        await temp_storage.create_outbox_item(sibling_row)

        # Deferred hand-off finalization runs concurrently with the older
        # mutation's retry dispatch: the sibling's landing commits between
        # the pre-render ordering read and the pre-native re-check.
        original_read = temp_storage.get_newer_landed_mutation_sibling
        reads = {"count": 0}

        async def _read_with_window_landing(**kwargs: object) -> str | None:
            reads["count"] += 1
            if reads["count"] == 1:
                await _land_sibling(
                    temp_storage,
                    receipt_id="rcpt-sibling-window-landing",
                    sibling_row=sibling_row,
                )
                return None
            return await original_read(**kwargs)  # type: ignore[arg-type]

        temp_storage.get_newer_landed_mutation_sibling = (  # type: ignore[method-assign]
            _read_with_window_landing
        )

        await _run_retry_cycles(temp_storage, runner, cycles=2)

        # The pre-native re-check saw the window landing: the stale native
        # call never started and the obligation finalizes as an abandon.
        assert _delivered_event_ids(adapter) == []
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        suppressed = [r for r in receipts if r.status == "suppressed"]
        assert len(suppressed) == 1
        assert suppressed[0].receipt_kind == "lifecycle"
        assert suppressed[0].error is not None
        assert suppressed[0].error.startswith("mutation_target_superseded:")
        assert newer.event_id in suppressed[0].error
        items = await temp_storage.list_outbox_items_for_event(older.event_id)
        assert [item.status for item in items] == ["abandoned"]
    finally:
        await runner.stop()


async def test_lease_lost_during_native_start_ordering_read_refuses_dispatch(
    temp_storage: SQLiteStorage,
) -> None:
    """A worker lease that expires while the native-start ordering read
    waits never reaches the native call: the final authorization runs
    after that read, so the lost lease refuses the dispatch instead of
    starting a duplicate native mutation from stale authority."""
    await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")

    adapter = _RecordingEditAdapter(DEST_ADAPTER)
    runner = _make_runner(temp_storage, adapter)
    await runner.start()
    try:
        older = _edit_event(
            "edit-evt-older", "older body", target_event_id=ORIGINAL_A_ID
        )

        original_read = temp_storage.get_newer_landed_mutation_sibling
        reads = {"count": 0}
        competing_claims: list[list[str]] = []

        async def _read_with_lease_loss(**kwargs: object) -> str | None:
            reads["count"] += 1
            if reads["count"] == 2:
                # The native-start ordering read can wait unboundedly on
                # storage; a lease expiring inside that wait lets another
                # worker claim the row while this worker's authorization
                # has already been observed.
                claim_now = (
                    datetime.now(timezone.utc) + timedelta(hours=1)
                ).isoformat()
                claimed = await temp_storage.claim_due_outbox_items(
                    claim_now, "competing-worker", lease_seconds=30
                )
                competing_claims.append([item.event_id for item in claimed])
            return await original_read(**kwargs)  # type: ignore[arg-type]

        temp_storage.get_newer_landed_mutation_sibling = (  # type: ignore[method-assign]
            _read_with_lease_loss
        )

        await runner.handle_ingress(older)

        # The second ordering read ran before the final authorization, so
        # the competing claim it observed refuses this dispatch and no
        # native call starts on stale authority.
        assert competing_claims and competing_claims[0] == [older.event_id]
        assert _delivered_event_ids(adapter) == []
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        assert not [r for r in receipts if r.status == "sent"]
    finally:
        await runner.stop()


async def test_equal_admission_timestamp_orders_by_durable_outbox_identity(
    temp_storage: SQLiteStorage,
) -> None:
    """Two obligations admitted with an equal ``created_at`` still order:
    the landed sibling holding the greater durable outbox identity
    suppresses the older mutation's retry."""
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
        await temp_storage.append(newer)

        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        rows = await temp_storage.list_outbox_items_for_event(older.event_id)
        older_row = rows[0]
        assert older_row.created_at is not None

        # Equal durable admission timestamp; the tie breaks on the stored
        # outbox identity. 'obox-zzzz-…' sorts after every generated id.
        sibling_row = _make_sibling_row(
            outbox_id="obox-zzzz-newer-sibling",
            event_id=newer.event_id,
            created_at=older_row.created_at,
        )
        await temp_storage.create_outbox_item(sibling_row)
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-tied-sibling-landing",
            sibling_row=sibling_row,
        )

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        assert _delivered_event_ids(adapter) == []
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        suppressed = [r for r in receipts if r.status == "suppressed"]
        assert suppressed
        assert suppressed[0].error is not None
        assert suppressed[0].error.startswith("mutation_target_superseded:")
    finally:
        await runner.stop()


async def test_equal_admission_timestamp_lesser_identity_sibling_does_not_suppress(
    temp_storage: SQLiteStorage,
) -> None:
    """The durable identity order cuts both ways: a landed sibling with an
    equal timestamp but lesser outbox identity is ordered BEFORE the
    current obligation and never suppresses its retry."""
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
        await temp_storage.append(newer)

        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        rows = await temp_storage.list_outbox_items_for_event(older.event_id)
        older_row = rows[0]
        assert older_row.created_at is not None

        # 'obox-0000-…' sorts before every generated id.
        sibling_row = _make_sibling_row(
            outbox_id="obox-0000-older-sibling",
            event_id=newer.event_id,
            created_at=older_row.created_at,
        )
        await temp_storage.create_outbox_item(sibling_row)
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-tied-lesser-sibling-landing",
            sibling_row=sibling_row,
        )

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        assert _delivered_event_ids(adapter) == [older.event_id]
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        assert not [r for r in receipts if r.status == "suppressed"]
    finally:
        await runner.stop()


async def test_stale_generation_receipt_does_not_suppress_pending_newer_obligation(
    temp_storage: SQLiteStorage,
) -> None:
    """A sent receipt from an EARLIER obligation generation of the sibling
    event must not pair with a LATER pending obligation of the same event:
    only a sent receipt for the qualifying sibling obligation suppresses."""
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
        await temp_storage.append(newer)

        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        rows = await temp_storage.list_outbox_items_for_event(older.event_id)
        older_row = rows[0]
        assert older_row.created_at is not None
        admitted_at = datetime.fromisoformat(older_row.created_at)

        # Generation 1 landed BEFORE the older obligation was admitted.
        landed_generation = _make_sibling_row(
            outbox_id="obox-gen1-landed",
            event_id=newer.event_id,
            created_at=(admitted_at - timedelta(seconds=5)).isoformat(),
        )
        await temp_storage.create_outbox_item(landed_generation)
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-gen1-landing",
            sibling_row=landed_generation,
        )

        # A later replay obligation for the same sibling event is admitted
        # AFTER the older row and has not landed. The replay allocator
        # issues it as a fresh generation with a new attempt number.
        pending_generation = _make_sibling_row(
            outbox_id="obox-gen2-pending",
            event_id=newer.event_id,
            created_at=(admitted_at + timedelta(seconds=5)).isoformat(),
            attempt_number=2,
        )
        await temp_storage.create_outbox_item(pending_generation)

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        # The older mutation's retry delivers: the qualifying newer
        # obligation has no sent receipt of its own.
        assert _delivered_event_ids(adapter) == [older.event_id]
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        assert not [r for r in receipts if r.status == "suppressed"]
        sibling_receipts = await temp_storage.list_receipts_for_event(newer.event_id)
        landing_receipts = {
            r.receipt_id: r.status for r in sibling_receipts if r.outbox_id is not None
        }
        assert landing_receipts["rcpt-gen1-landing"] == "sent"
        assert "rcpt-gen2-landing" not in landing_receipts
        sibling_items = await temp_storage.list_outbox_items_for_event(newer.event_id)
        statuses = {item.outbox_id: item.status for item in sibling_items}
        assert statuses[pending_generation.outbox_id] == "pending"
    finally:
        await runner.stop()


def _delete_event(
    event_id: str,
    *,
    target_event_id: str | None,
    target_native_ref: NativeRef | None = None,
) -> CanonicalEvent:
    """A deletion event carrying the same identity facts as the original."""
    relation = EventRelation(
        relation_type="delete",
        target_event_id=target_event_id,
        target_native_ref=target_native_ref,
        key=None,
        fallback_text=None,
    )
    return make_event(
        event_id=event_id,
        event_kind="message.deleted",
        source_adapter=ORIGIN_ADAPTER,
        source_channel_id=DEST_CHANNEL,
        payload={"body": "deleted"},
        relations=(relation,),
    )


async def test_retry_of_older_delete_after_newer_edit_landed_is_dropped(
    temp_storage: SQLiteStorage,
) -> None:
    """Deletions ride the same ordering gate as edits: a retry whose
    native target already received a newer landed edit is suppressed
    with evidence naming the edit, and the obligation is abandoned."""
    await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")

    adapter = _RecordingEditAdapter(DEST_ADAPTER)
    runner = _make_runner(temp_storage, adapter)
    await runner.start()
    try:
        older = _delete_event("delete-evt-older", target_event_id=ORIGINAL_A_ID)
        newer = _edit_event(
            "edit-evt-newer", "newer body", target_event_id=ORIGINAL_A_ID
        )

        # The older deletion's first attempt fails transiently; the
        # newer edit lands while the deletion sits in retry_wait.
        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        await runner.handle_ingress(newer)

        landed = await temp_storage.list_receipts_for_event(newer.event_id)
        assert [r.status for r in landed] == ["sent"]

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        # Only the newer edit was ever delivered; the stale deletion
        # retry is suppressed with evidence naming the winning event.
        assert _delivered_event_ids(adapter) == [newer.event_id]
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        suppressed = [r for r in receipts if r.status == "suppressed"]
        assert suppressed
        assert suppressed[0].error is not None
        assert suppressed[0].error.startswith("mutation_target_superseded:")
        assert newer.event_id in suppressed[0].error
        items = await temp_storage.list_outbox_items_for_event(older.event_id)
        assert [item.status for item in items] == ["abandoned"]
    finally:
        await runner.stop()


async def test_newer_delete_landing_suppresses_older_edit_retry(
    temp_storage: SQLiteStorage,
) -> None:
    """A landed deletion is ordering evidence against an older edit's
    retry: the delete relation matches the shared mutation family, so
    the edit retry is suppressed and the deletion's state stands."""
    await _seed_original(temp_storage, ORIGINAL_A_ID, "out-msg-1")

    adapter = _RecordingEditAdapter(DEST_ADAPTER)
    runner = _make_runner(temp_storage, adapter)
    await runner.start()
    try:
        older = _edit_event(
            "edit-evt-older", "older body", target_event_id=ORIGINAL_A_ID
        )
        newer = _delete_event("delete-evt-newer", target_event_id=ORIGINAL_A_ID)

        adapter.fail_once.add(older.event_id)
        await runner.handle_ingress(older)
        await temp_storage.append(newer)

        sibling_row = make_outbox_item(
            delivery_plan_id="plan:mutation-order",
            target_adapter=DEST_ADAPTER,
            target_channel=DEST_CHANNEL,
            event_id=newer.event_id,
        )
        await temp_storage.create_outbox_item(sibling_row)
        await _land_sibling(
            temp_storage,
            receipt_id="rcpt-delete-landing",
            sibling_row=sibling_row,
        )

        await _run_retry_cycles(temp_storage, runner, cycles=3)

        assert _delivered_event_ids(adapter) == []
        receipts = await temp_storage.list_receipts_for_event(older.event_id)
        suppressed = [r for r in receipts if r.status == "suppressed"]
        assert suppressed
        assert newer.event_id in (suppressed[0].error or "")
        items = await temp_storage.list_outbox_items_for_event(older.event_id)
        assert [item.status for item in items] == ["abandoned"]
    finally:
        await runner.stop()


async def test_retry_of_newest_edit_delivers(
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


async def test_retry_of_other_native_target_still_delivers(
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
