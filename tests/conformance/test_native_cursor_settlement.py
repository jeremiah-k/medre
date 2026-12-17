# medre-test-tier: compatibility
"""Core admission and checkpoint-persistence conformance for settlement surfaces.

Covers the four manifest transports with named durable settlement surfaces —
Telegram (poll offset), Matrix (durable batch acknowledgement), Chatmail
(checkpoint), and SimpleX Chat (processed-ID ledger) — over real durable
admission with SQLite close/reopen. Reuses the shared durable-admission
harness and the provider fixture loader from the ingress suites; every
provider fact decodes through its real SDK-free codec before settlement.

Like every shared-harness module, this establishes core storage behavior
for the fixtures, not native cursor settlement: the provider's
cursor-advance logic is adapter-owned and stays covered by the adapter
repositories. The fixtures model each settlement step at the core
boundary — the ingress admission call plus the checkpoint persistence a
provider committer performs after a proven admission — and pin that
boundary under fault injection:

* durable admission commits before any cursor persistence, and a failed
  or deferred admission leaves the persisted cursor untouched with the
  fact replayable;
* a duplicate native identity admits exactly once across SQLite
  close/reopen;
* a storage error injected mid-admission leaves no admitted state, the
  persisted cursor untouched, and the fact replayable after reopen;
* cancellation between durable admission and checkpoint persistence
  leaves the fact admitted and unsettled, and restart resumes without
  double-admission;
* restart replays from the persisted checkpoint only, and replaying
  settled identities never moves the cursor;
* rejected facts never advance the persisted cursor absent the explicit
  documented suppression contract, and suppressed facts never route as
  live work.

No real Telegram, Matrix, Chatmail, or SimpleX service, SDK client, or
network is involved; no optional SDK module is imported at conformance
run time beyond the SDK-free codec packages.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import msgspec
import pytest

from medre.adapters.chatmail.codec import ChatmailCodec
from medre.adapters.chatmail.config import ChatmailConfig
from medre.adapters.matrix.codec import MatrixCodec
from medre.adapters.simplexchat.codec import SimplexChatCodec
from medre.adapters.simplexchat.config import SimplexChatConfig
from medre.adapters.telegram import events as telegram_events
from medre.config.adapters.matrix import MatrixConfig
from medre.core.engine.pipeline import PipelineRunner
from medre.core.events import CanonicalEvent
from medre.core.ingress import (
    AdapterCheckpoint,
    DurableIngressDeferredError,
    IngressProvenance,
)
from medre.core.routing import Router
from medre.core.storage.backend import DuplicateEventError, StorageError
from medre.core.storage.sqlite.storage import SQLiteStorage
from tests.helpers.pipeline import make_pipeline_config_for_pipeline

from .conftest import MATRIX_ADAPTER_ID
from .durable_admission import assert_durable_admission
from .fixtures.loader import load_fixture

TELEGRAM_ADAPTER_ID = "telegram_conf"
CHATMAIL_ADAPTER_ID = "chatmail_conf"
SIMPLEXCHAT_ADAPTER_ID = "simplexchat_conf"


# ---------------------------------------------------------------------------
# Provider settlement surfaces
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SettlementProvider:
    """One manifest transport's settlement surface and its fixtures.

    ``stream`` names the provider-owned cursor stream the settlement
    commits to; the cursor literals model that provider's surface value
    (poll offset, sync batch token, snapshot checkpoint, processed item).
    """

    name: str
    adapter_id: str
    surface: str
    stream: str
    first_fixture: str
    second_fixture: str
    first_cursor: str
    second_cursor: str


PROVIDERS = (
    SettlementProvider(
        name="telegram",
        adapter_id=TELEGRAM_ADAPTER_ID,
        surface="poll offset",
        stream="poll:-1009876543210/42",
        first_fixture="telegram_settlement_offset_first",
        second_fixture="telegram_settlement_offset_second",
        first_cursor="501",
        second_cursor="502",
    ),
    SettlementProvider(
        name="matrix",
        adapter_id=MATRIX_ADAPTER_ID,
        surface="durable batch acknowledgement",
        stream="sync:!room_conf:example.com",
        first_fixture="matrix_settlement_batch_first",
        second_fixture="matrix_settlement_batch_second",
        first_cursor="s43_1",
        second_cursor="s43_2",
    ),
    SettlementProvider(
        name="chatmail",
        adapter_id=CHATMAIL_ADAPTER_ID,
        surface="checkpoint",
        stream="checkpoint:conf-chatmail:10",
        first_fixture="chatmail_settlement_first",
        second_fixture="chatmail_settlement_second",
        first_cursor="msg:30",
        second_cursor="msg:31",
    ),
    SettlementProvider(
        name="simplexchat",
        adapter_id=SIMPLEXCHAT_ADAPTER_ID,
        surface="processed-ID ledger",
        stream="ledger:conf-simplex:group:1",
        first_fixture="simplexchat_settlement_first",
        second_fixture="simplexchat_settlement_second",
        first_cursor="item:30",
        second_cursor="item:31",
    ),
)


# ---------------------------------------------------------------------------
# Decoding and settlement helpers
# ---------------------------------------------------------------------------


def _aware_utc(value: str) -> datetime:
    """Parse a fixture ISO-8601 timestamp into an aware UTC datetime."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"fixture timestamp must carry a UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc)


def _decode_event(provider: SettlementProvider, fixture_name: str) -> CanonicalEvent:
    """Decode one settlement fixture through the provider's real codec."""
    fixture = load_fixture(provider.name, fixture_name)
    kwargs = dict(fixture["decode_context"])
    native_input = fixture["native_input"]
    if provider.name == "telegram":
        raw = dict(native_input)
        raw["timestamp"] = _aware_utc(raw["timestamp"])
        return telegram_events.message_event(provider.adapter_id, **raw)
    if provider.name == "matrix":
        codec = MatrixCodec(
            provider.adapter_id,
            MatrixConfig(
                adapter_id=provider.adapter_id,
                homeserver="https://example.com",
                user_id="@bot:example.com",
            ),
        )
        return codec.decode(native_input, **kwargs)
    if provider.name == "chatmail":
        codec = ChatmailCodec(
            ChatmailConfig(provider.adapter_id, chats=(10,)), "conf-chatmail"
        )
        if "timestamp" in kwargs:
            kwargs["timestamp"] = _aware_utc(kwargs["timestamp"])
        return codec.decode(native_input, **kwargs)
    if provider.name == "simplexchat":
        codec = SimplexChatCodec(
            SimplexChatConfig(provider.adapter_id, chats=("group:1",)),
            "conf-simplex",
        )
        return codec.decode(native_input["info"], native_input["item"], **kwargs)
    raise AssertionError(f"unsettled settlement provider: {provider.name}")


def _identity(event: CanonicalEvent) -> tuple[str, str | None, str]:
    """Return the native identity tuple a settlement replay dedupes on."""
    native = event.source_native_ref
    assert native is not None
    return (native.adapter, native.native_channel_id, native.native_message_id)


async def _settle(
    runner: PipelineRunner,
    storage: SQLiteStorage,
    provider: SettlementProvider,
    event: CanonicalEvent,
    cursor: str,
    *,
    metadata_json: str = "{}",
) -> str:
    """Model one settlement step at the core boundary and return the event ID.

    Admission runs through the real core ingress runner; the cursor advance
    is the checkpoint persistence a provider committer performs after a
    proven admission. The provider's own cursor logic is not exercised.
    """
    result = await runner.admit_ingress(event, "live")
    assert result.created, f"{provider.surface} fact must admit freshly"
    await storage.put_adapter_checkpoint(
        provider.adapter_id, provider.stream, cursor, metadata_json=metadata_json
    )
    return result.event_id


async def _settled_cursor(
    storage: SQLiteStorage, provider: SettlementProvider
) -> AdapterCheckpoint:
    """Read the persisted checkpoint for the provider's settlement stream."""
    checkpoint = await storage.get_adapter_checkpoint(
        provider.adapter_id, provider.stream
    )
    assert checkpoint is not None, f"{provider.surface} checkpoint must persist"
    return checkpoint


@pytest.fixture(params=PROVIDERS, ids=lambda provider: provider.name)
def provider(request: pytest.FixtureRequest) -> SettlementProvider:
    """Parameterise the settlement contract over the four providers."""
    return request.param


@pytest.fixture()
async def settlement_storage(tmp_path: Path) -> AsyncIterator[SQLiteStorage]:
    """One initialized settlement database per test."""
    storage = SQLiteStorage(str(tmp_path / "settlement.db"))
    await storage.initialize()
    yield storage
    await storage.close()


@pytest.fixture()
def settlement_runner(settlement_storage: SQLiteStorage) -> PipelineRunner:
    """A pipeline runner wired to the settlement database."""
    return PipelineRunner(
        make_pipeline_config_for_pipeline(settlement_storage, Router([]))
    )


# ---------------------------------------------------------------------------
# Named settlement edge failures
# ---------------------------------------------------------------------------


class TestNativeCursorSettlement:
    """Core settlement persistence observed through canonical events and state."""

    async def test_duplicate_native_identity_admits_once_across_restart(
        self,
        provider: SettlementProvider,
        tmp_path: Path,
    ) -> None:
        """A duplicate native identity admits once across SQLite reopen."""
        event = _decode_event(provider, provider.first_fixture)
        await assert_durable_admission(event, tmp_path / "admission.db", "live")

    async def test_cursor_advance_past_unsettled_fact_is_refused(
        self,
        provider: SettlementProvider,
        settlement_storage: SQLiteStorage,
        settlement_runner: PipelineRunner,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A deferred fact refuses the settlement advance and stays replayable.

        ``DurableIngressDeferredError`` is the documented pre-admission
        deferral signal: the transport rejects and re-dispatches the native
        event without advancing its source cursor.
        """
        first = _decode_event(provider, provider.first_fixture)
        await _settle(
            settlement_runner,
            settlement_storage,
            provider,
            first,
            provider.first_cursor,
        )

        second = _decode_event(provider, provider.second_fixture)

        async def deferred(
            event: CanonicalEvent,
            inbound_ref: object,
            provenance: IngressProvenance,
            **_: Any,
        ) -> None:
            raise DurableIngressDeferredError(
                event.event_id,
                (f"{provider.surface} fact deferred before admission",),
            )

        monkeypatch.setattr(settlement_storage, "admit_ingress", deferred)
        with pytest.raises(DurableIngressDeferredError):
            await settlement_runner.admit_ingress(second, "live")

        checkpoint = await _settled_cursor(settlement_storage, provider)
        assert checkpoint.cursor == provider.first_cursor
        assert await settlement_storage.get(second.event_id) is None
        assert await settlement_storage.resolve_native_ref(*_identity(second)) is None
        assert await settlement_storage.count_ingress_work_by_status() == {"pending": 1}

        # The re-dispatched fact admits on retry and only then settles.
        monkeypatch.undo()
        replayed = await settlement_runner.admit_ingress(second, "recovered")
        assert replayed.created and replayed.work_status == "pending"
        await settlement_storage.put_adapter_checkpoint(
            provider.adapter_id,
            provider.stream,
            provider.second_cursor,
        )
        checkpoint = await _settled_cursor(settlement_storage, provider)
        assert checkpoint.cursor == provider.second_cursor

    async def test_storage_error_mid_admission_leaves_cursor_untouched(
        self,
        provider: SettlementProvider,
        settlement_storage: SQLiteStorage,
        settlement_runner: PipelineRunner,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """A storage error mid-admission leaves the fact replayable after reopen."""
        first = _decode_event(provider, provider.first_fixture)
        await _settle(
            settlement_runner,
            settlement_storage,
            provider,
            first,
            provider.first_cursor,
        )
        second = _decode_event(provider, provider.second_fixture)

        async def fault(
            event: CanonicalEvent,
            inbound_ref: object,
            provenance: IngressProvenance,
            **_: Any,
        ) -> None:
            raise StorageError(f"injected {provider.surface} storage fault")

        monkeypatch.setattr(settlement_storage, "admit_ingress", fault)
        with pytest.raises(StorageError):
            await settlement_runner.admit_ingress(second, "live")

        checkpoint = await _settled_cursor(settlement_storage, provider)
        assert checkpoint.cursor == provider.first_cursor
        await settlement_storage.close()

        reopened = SQLiteStorage(str(tmp_path / "settlement.db"))
        await reopened.initialize()
        try:
            assert await reopened.get(second.event_id) is None
            assert await reopened.resolve_native_ref(*_identity(second)) is None
            assert await reopened.count_ingress_work_by_status() == {"pending": 1}
            assert (
                await _settled_cursor(reopened, provider)
            ).cursor == provider.first_cursor

            runner = PipelineRunner(
                make_pipeline_config_for_pipeline(reopened, Router([]))
            )
            replayed = await runner.admit_ingress(second, "recovered")
            assert replayed.created and replayed.work_status == "pending"
            # Replay never moves the cursor; only proven settlement does.
            assert (
                await _settled_cursor(reopened, provider)
            ).cursor == provider.first_cursor
        finally:
            await reopened.close()

    async def test_cancellation_between_admission_and_settlement_resumes_once(
        self,
        provider: SettlementProvider,
        settlement_storage: SQLiteStorage,
        settlement_runner: PipelineRunner,
        tmp_path: Path,
    ) -> None:
        """Cancellation after durable admission resumes without double-admission.

        The fact is durably admitted, settlement is still pending when the
        process stops, and the restart re-poll of the same native identity
        resolves to the original admission exactly once.
        """
        first = _decode_event(provider, provider.first_fixture)
        await _settle(
            settlement_runner,
            settlement_storage,
            provider,
            first,
            provider.first_cursor,
        )
        second = _decode_event(provider, provider.second_fixture)
        admitted = await settlement_runner.admit_ingress(second, "live")
        assert admitted.created and admitted.work_status == "pending"

        # Cancellation lands after durable admission and before settlement:
        # no checkpoint write, then the process stops.
        await settlement_storage.close()

        reopened = SQLiteStorage(str(tmp_path / "settlement.db"))
        await reopened.initialize()
        try:
            assert (
                await _settled_cursor(reopened, provider)
            ).cursor == provider.first_cursor
            assert await reopened.count_ingress_work_by_status() == {"pending": 2}

            # The restart re-poll replays the unsettled fact; the decoder
            # allocates a fresh canonical ID for the same native identity.
            rediscovered = msgspec.structs.replace(second, event_id=str(uuid4()))
            runner = PipelineRunner(
                make_pipeline_config_for_pipeline(reopened, Router([]))
            )
            resumed = await runner.admit_ingress(rediscovered, "recovered")
            assert resumed.duplicate and not resumed.created
            assert resumed.event_id == admitted.event_id
            assert await reopened.get(rediscovered.event_id) is None
            assert await reopened.count_ingress_work_by_status() == {"pending": 2}

            # Resume settles the pending fact and drains the work it created:
            # two admitted facts, two completed rows, nothing duplicated.
            await reopened.put_adapter_checkpoint(
                provider.adapter_id, provider.stream, provider.second_cursor
            )
            claimed = await reopened.claim_ingress_work(
                worker_id="settlement-owner", limit=5, lease_seconds=60
            )
            assert sorted(item.event_id for item in claimed) == sorted(
                [first.event_id, second.event_id]
            )
            for item in claimed:
                assert await reopened.complete_ingress_work(
                    item.event_id, worker_id="settlement-owner"
                )
            assert await reopened.count_ingress_work_by_status() == {"completed": 2}
            assert (
                await _settled_cursor(reopened, provider)
            ).cursor == provider.second_cursor
        finally:
            await reopened.close()

    async def test_restart_replays_from_persisted_checkpoint_only(
        self,
        provider: SettlementProvider,
        settlement_storage: SQLiteStorage,
        settlement_runner: PipelineRunner,
        tmp_path: Path,
    ) -> None:
        """Restart replays strictly from the persisted checkpoint.

        No speculative cursor survives restart: the reopened process reads
        exactly the last committed cursor, settled identities re-admit as
        duplicates without new work, and the cursor never moves on replay.
        """
        first = _decode_event(provider, provider.first_fixture)
        second = _decode_event(provider, provider.second_fixture)
        first_metadata = json.dumps({"ack": provider.first_cursor})
        second_metadata = json.dumps({"ack": provider.second_cursor})
        first_id = await _settle(
            settlement_runner,
            settlement_storage,
            provider,
            first,
            provider.first_cursor,
            metadata_json=first_metadata,
        )
        second_id = await _settle(
            settlement_runner,
            settlement_storage,
            provider,
            second,
            provider.second_cursor,
            metadata_json=second_metadata,
        )
        await settlement_storage.close()

        reopened = SQLiteStorage(str(tmp_path / "settlement.db"))
        await reopened.initialize()
        try:
            checkpoint = await _settled_cursor(reopened, provider)
            assert checkpoint.adapter_id == provider.adapter_id
            assert checkpoint.stream == provider.stream
            assert checkpoint.cursor == provider.second_cursor
            assert checkpoint.metadata_json == second_metadata
            # Only the settled stream persists; unpersisted sibling cursors
            # and other adapters read nothing.
            assert (
                await reopened.get_adapter_checkpoint(
                    provider.adapter_id, f"{provider.stream}-speculative"
                )
                is None
            )
            assert (
                await reopened.get_adapter_checkpoint(
                    "unsettlement-adapter", provider.stream
                )
                is None
            )

            # The replay from the persisted checkpoint re-delivers settled
            # identities; each native identity resolves to its original
            # admission exactly once and creates no second work row.
            runner = PipelineRunner(
                make_pipeline_config_for_pipeline(reopened, Router([]))
            )
            for event, settled_id in (
                (first, first_id),
                (second, second_id),
            ):
                replayed = await runner.admit_ingress(event, "recovered")
                assert replayed.duplicate and replayed.event_id == settled_id
                resolved = await reopened.resolve_native_ref(*_identity(event))
                assert resolved == settled_id
                refs = await reopened.list_native_refs_for_event(settled_id)
                assert len(refs) == 1
            assert await reopened.count_ingress_work_by_status() == {"pending": 2}
            assert (
                await _settled_cursor(reopened, provider)
            ).cursor == provider.second_cursor
        finally:
            await reopened.close()

    async def test_rejected_fact_never_advances_cursor_absent_contract(
        self,
        provider: SettlementProvider,
        settlement_storage: SQLiteStorage,
        settlement_runner: PipelineRunner,
    ) -> None:
        """A rejected fact advances the cursor only under the explicit contract.

        The canonical-ID collision makes core reject the fact's admission;
        absent a documented filter or suppression contract the cursor stays
        put. The explicit startup-suppression contract (history provenance)
        admits the same fact suppressed, after which the cursor may advance
        past it — and the suppressed fact never routes as live work.
        """
        first = _decode_event(provider, provider.first_fixture)
        first_id = await _settle(
            settlement_runner,
            settlement_storage,
            provider,
            first,
            provider.first_cursor,
        )
        claimed = await settlement_storage.claim_ingress_work(
            worker_id="settlement-owner", limit=2, lease_seconds=60
        )
        assert [item.event_id for item in claimed] == [first_id]
        assert await settlement_storage.complete_ingress_work(
            first_id, worker_id="settlement-owner"
        )

        second = _decode_event(provider, provider.second_fixture)
        rejected = msgspec.structs.replace(second, event_id=first.event_id)
        with pytest.raises(DuplicateEventError):
            await settlement_runner.admit_ingress(rejected, "live")

        checkpoint = await _settled_cursor(settlement_storage, provider)
        assert checkpoint.cursor == provider.first_cursor
        assert await settlement_storage.get(second.event_id) is None
        assert await settlement_storage.resolve_native_ref(*_identity(second)) is None
        assert await settlement_storage.count_ingress_work_by_status() == {
            "completed": 1
        }

        # The explicit documented suppression contract admits the rejected
        # fact durably suppressed, and only then does the cursor advance.
        suppressed = await settlement_runner.admit_ingress(second, "history")
        assert suppressed.created
        assert suppressed.work_status == "suppressed_history"
        await settlement_storage.put_adapter_checkpoint(
            provider.adapter_id, provider.stream, provider.second_cursor
        )
        assert (
            await _settled_cursor(settlement_storage, provider)
        ).cursor == provider.second_cursor
        assert (
            await settlement_storage.claim_ingress_work(
                worker_id="settlement-owner", limit=2, lease_seconds=60
            )
            == []
        )
        assert await settlement_storage.count_ingress_work_by_status() == {
            "completed": 1,
            "suppressed_history": 1,
        }
