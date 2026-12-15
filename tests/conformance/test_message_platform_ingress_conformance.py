# medre-test-tier: compatibility
"""Message-platform ingress conformance: Telegram, Discord, and IRC.

Loads deterministic JSON fixtures for the three simple chat adapters and
builds canonical events through each adapter's real SDK-free ingress
mapping (``events.message_event``), asserting the MEDRE ingress
contracts:

* ``event_kind`` matches the fixture expectation.
* ``source_adapter`` and ``source_transport_id`` are correct.
* ``source_channel_id`` is the exact allowlisted address form.
* ``source_native_ref`` carries adapter, channel, message ID, and thread
  identity exactly (a Telegram forum topic; ``None`` where the platform
  carries none, so no thread identity is invented).
* Payload is the canonical text shape.
* Relations are zero (replies and reactions stay capability-gated off).
* Timestamp and native metadata values pass through unchanged.

Only the SDK-free ``events`` modules load; aiogram, hikari, and pydle are
never imported, and no network is touched.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import pytest

from medre.adapters.discord import events as discord_events
from medre.adapters.irc import events as irc_events
from medre.adapters.telegram import events as telegram_events

from .durable_admission import DurableAdmissionContract
from .fixtures.loader import load_all_fixtures

TELEGRAM_ADAPTER_ID = "telegram_conf"
DISCORD_ADAPTER_ID = "discord_conf"
IRC_ADAPTER_ID = "irc_conf"

_TIMESTAMP_KEY = "timestamp"

_ADAPTER_IDS = {
    "telegram": TELEGRAM_ADAPTER_ID,
    "discord": DISCORD_ADAPTER_ID,
    "irc": IRC_ADAPTER_ID,
}

_BUILDERS = {
    "telegram": telegram_events.message_event,
    "discord": discord_events.message_event,
    "irc": irc_events.message_event,
}


def _aware_utc(value: object) -> datetime:
    """Parse a fixture ISO-8601 timestamp into an aware UTC datetime."""
    if not isinstance(value, str):
        raise TypeError(f"fixture timestamp must be an ISO-8601 string: {value!r}")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"fixture timestamp must carry a UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc)


def _build_event(fixture: dict[str, Any]):
    """Call the adapter's real SDK-free builder with the fixture inputs."""
    adapter = fixture["adapter"]
    native_input = dict(fixture["native_input"])
    raw_timestamp = native_input.pop(_TIMESTAMP_KEY)
    kwargs = {**native_input, _TIMESTAMP_KEY: _aware_utc(raw_timestamp)}
    return _BUILDERS[adapter](_ADAPTER_IDS[adapter], **kwargs)


@pytest.fixture(
    params=[
        *load_all_fixtures("telegram"),
        *load_all_fixtures("discord"),
        *load_all_fixtures("irc"),
    ],
    ids=lambda fixture: fixture["name"],
)
def fixture(request: pytest.FixtureRequest) -> dict[str, Any]:
    """Parameterise over every message-platform fixture."""
    loaded: dict[str, Any] = request.param
    assert loaded["adapter"] in _BUILDERS
    return loaded


@pytest.fixture
def event(fixture: dict[str, Any]):
    """Build the canonical event once per fixture through the real builder."""
    return _build_event(fixture)


class TestMessagePlatformIngressConformance(DurableAdmissionContract):
    """Assert the shared ingress contracts across the three adapters.

    All three adapters map native facts through ``events.message_event``
    with the same canonical shape, so one parametrised class asserts the
    shared contract and the fixtures carry each provider's exact identity
    values (address form, thread identity, native namespace metadata).
    """

    @pytest.fixture
    def decoded_event(self, event):
        return event

    def test_event_kind_matches(self, event, fixture):
        """The builder produces the expected event_kind."""
        assert event.event_kind == fixture["expected"]["event_kind"]

    def test_timestamp_unchanged(self, event, fixture):
        """The parsed fixture timestamp passes through as an aware UTC value."""
        expected = _aware_utc(fixture["native_input"]["timestamp"])
        assert event.timestamp == expected
        assert event.timestamp.tzinfo is not None

    def test_source_adapter_correct(self, event, fixture):
        """source_adapter is the conformance adapter ID, matching the fixture."""
        adapter_id = _ADAPTER_IDS[fixture["adapter"]]
        assert fixture["expected"]["source_adapter"] == adapter_id
        assert event.source_adapter == adapter_id

    def test_source_transport_id_correct(self, event, fixture):
        """source_transport_id is the provider platform identifier."""
        assert event.source_transport_id == fixture["expected"]["source_transport_id"]

    def test_source_channel_id_correct(self, event, fixture):
        """source_channel_id is the exact allowlisted address form."""
        assert event.source_channel_id == fixture["expected"]["source_channel_id"]

    def test_source_native_ref(self, event, fixture):
        """source_native_ref carries adapter, channel, message, and thread IDs."""
        expected_ref = fixture["expected"]["source_native_ref"]
        assert event.source_native_ref is not None
        assert event.source_native_ref.adapter == expected_ref["adapter"]
        assert (
            event.source_native_ref.native_channel_id
            == expected_ref["native_channel_id"]
        )
        assert (
            event.source_native_ref.native_message_id
            == expected_ref["native_message_id"]
        )
        assert event.source_native_ref.native_thread_id == expected_ref.get(
            "native_thread_id"
        )

    def test_payload_shape(self, event, fixture):
        """Payload is exactly the fixture's canonical text shape."""
        assert event.payload == fixture["expected"]["payload_shape"]

    def test_relations_count(self, event, fixture):
        """Relations match the fixture expectation (zero for these adapters)."""
        assert len(event.relations) == fixture["expected"]["relations_count"]

    def test_metadata_deterministic(self, event, fixture):
        """Native metadata carries the provider namespace's fixture values."""
        assert event.metadata.native is not None
        assert fixture["expected"]["metadata_has_native"] is True
        native_data = event.metadata.native.data
        provider_data = native_data.get(fixture["adapter"])
        assert isinstance(provider_data, Mapping)
        for key, expected_value in fixture["expected"]["expected_metadata"].items():
            assert provider_data.get(key) == expected_value, (
                f"metadata.{fixture['adapter']}[{key!r}]: "
                f"expected {expected_value!r}, got {provider_data.get(key)!r}"
            )
