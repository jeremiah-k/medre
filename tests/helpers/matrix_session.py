"""Shared helpers for Matrix session tests.

Provides mock nio module injection, config/context builders, and sleep patches.
No live Matrix/nio dependencies are imported.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from medre.config.adapters.matrix import MatrixConfig
from medre.core.contracts.adapter import AdapterContext

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_matrix_config(**overrides: Any) -> MatrixConfig:
    """Build a MatrixConfig with sensible defaults."""
    defaults: dict[str, Any] = {
        "adapter_id": "matrix-test",
        "homeserver": "https://matrix.example.com",
        "user_id": "@bot:example.com",
        "access_token": "tok_123",
    }
    defaults.update(overrides)
    return MatrixConfig(**defaults)


def make_matrix_context(adapter_id: str = "matrix-test") -> AdapterContext:
    """Build an AdapterContext with minimal fakes."""
    return AdapterContext(
        adapter_id=adapter_id,
        publish_inbound=AsyncMock(),
        logger=logging.getLogger(f"test.{adapter_id}"),
        clock=lambda: datetime.now(timezone.utc),
        shutdown_event=asyncio.Event(),
    )


async def sync_forever_stub(*args: object, **kwargs: object) -> None:
    """Stub for sync_forever — blocks until cancelled."""
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        pass


def fast_sleep_patch():
    """Return a mock sleep that yields for delay=0 but skips backoff delays.

    Usage::

        with fast_sleep_patch():
            await session.start()
            for _ in range(N):
                await asyncio.sleep(0)
    """
    original_sleep = asyncio.sleep

    async def _fast_sleep(delay: float) -> None:
        if delay <= 0:
            await original_sleep(0)
        # positive delays are skipped (instant backoff for tests)

    return patch("asyncio.sleep", side_effect=_fast_sleep)


def build_mock_nio_module() -> MagicMock:
    """Create a mock nio module with AsyncClient and message types."""
    mock = MagicMock(name="mock_nio")
    client = MagicMock(name="mock_async_client")
    client.logged_in = True
    client.restore_login = MagicMock()
    client.add_event_callback = MagicMock()
    client.add_event_admission_callback = MagicMock()
    response_callbacks: list[Callable[[Any], Awaitable[Any]]] = []

    def _add_response_callback(
        callback: Callable[[Any], Awaitable[Any]], *_classes: object
    ) -> None:
        response_callbacks.append(callback)

    client.add_response_callback = MagicMock(side_effect=_add_response_callback)
    stop_sync = asyncio.Event()
    client.stop_sync_forever = MagicMock(side_effect=stop_sync.set)
    client.close = AsyncMock()

    # sync returns a fake SyncResponse with next_batch.  sync_forever delegates
    # to this method so tests that replace client.sync continue to exercise the
    # production supervisor after MEDRE handed Classic Sync iteration to nio.
    async def _sync_stub(*_args: object, **_kwargs: object) -> MagicMock:
        await asyncio.sleep(0)
        resp = MagicMock(name="SyncResponse")
        resp.next_batch = "batch_token_123"
        return resp

    client.sync = _sync_stub

    async def _sync_forever_stub(*args: object, **kwargs: object) -> None:
        stop_sync.clear()
        current_kwargs = dict(kwargs)
        while not stop_sync.is_set():
            response = await client.sync(*args, **current_kwargs)
            for callback in tuple(response_callbacks):
                await callback(response)
            if getattr(response, "next_batch", None):
                # Match nio: initial-only arguments are cleared after the
                # first successful response inside one sync_forever call.
                current_kwargs["since"] = None
                current_kwargs["full_state"] = None
            await asyncio.sleep(0)

    client.sync_forever = _sync_forever_stub
    # The real adapter confirms delivery only on a usable event ID carried
    # over a 2xx transport response; hand back a sendable success shape.
    client.room_send = AsyncMock(
        return_value=SimpleNamespace(
            event_id="$session-sent",
            transport_response=SimpleNamespace(status=200),
        )
    )
    client.rooms = {}
    # whoami() returns a response with device_id for device discovery.
    whoami_resp = MagicMock(name="whoami_response")
    whoami_resp.device_id = "MOCK_DISCOVERED_DEVICE"
    client.whoami = AsyncMock(return_value=whoami_resp)

    async def _join(room_id: str) -> MagicMock:
        join_resp = MagicMock(name="join_response")
        join_resp.room_id = room_id
        return join_resp

    client.join = AsyncMock(side_effect=_join)
    mock.AsyncClient = MagicMock(return_value=client)
    mock.ClientConfig = MagicMock(name="ClientConfig")
    mock.AsyncClientConfig = mock.ClientConfig
    mock.RoomMessageText = MagicMock(name="RoomMessageText")
    mock.RoomMessageNotice = MagicMock(name="RoomMessageNotice")
    mock.RoomMessageEmote = MagicMock(name="RoomMessageEmote")
    mock.ReactionEvent = MagicMock(name="ReactionEvent")
    mock.InviteMemberEvent = MagicMock(name="InviteMemberEvent")
    # nio.events.MegolmEvent for undecryptable event callback
    mock_events = MagicMock(name="nio.events")
    mock_events.MegolmEvent = MagicMock(name="MegolmEvent")
    mock_events.RoomEncryptionEvent = MagicMock(name="RoomEncryptionEvent")
    mock_events.InviteMemberEvent = MagicMock(name="InviteMemberEvent")
    # Explicitly provide room_events submodule WITHOUT ReactionEvent
    # so auto-created MagicMock doesn't create a false match.
    mock_room_events = MagicMock(name="nio.events.room_events")
    del mock_room_events.ReactionEvent
    mock_events.room_events = mock_room_events
    mock.events = mock_events
    return mock


@pytest.fixture
def mock_nio():
    """Inject a mock nio module into sys.modules and patch HAS_NIO."""
    mock = build_mock_nio_module()
    saved_nio = sys.modules.get("nio")
    saved_nio_events = sys.modules.get("nio.events")
    sys.modules["nio"] = mock
    sys.modules["nio.events"] = mock.events
    with patch("medre.adapters.matrix.adapter.HAS_NIO", True):
        yield mock
    # Restore
    if saved_nio is None:
        sys.modules.pop("nio", None)
    else:
        sys.modules["nio"] = saved_nio
    if saved_nio_events is None:
        sys.modules.pop("nio.events", None)
    else:
        sys.modules["nio.events"] = saved_nio_events
