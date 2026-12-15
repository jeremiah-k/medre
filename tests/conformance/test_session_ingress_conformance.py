# medre-test-tier: compatibility
"""Session ingress conformance: one swarm message becomes one canonical event.

Loads the deterministic Session JSON fixture and builds the canonical event
through the adapter's SDK-free ``message_event`` mapping — the same builder
the adapter calls at ingress.  Session is a prototype distribution outside
the curated compatibility snapshot, so the module skips cleanly when the
adapter is not installed in the checkout under test.

No real Session storage node, swarm network, or SDK import is involved.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

import pytest

from .durable_admission import DurableAdmissionContract
from .fixtures.loader import load_all_fixtures, load_fixture

# The Session adapter ships separately from the curated compatibility
# manifest; skip the whole module when it is absent instead of failing.
session_events = pytest.importorskip(
    "medre.adapters.session.events",
    reason="Session adapter (prototype) is not installed",
)
session_protocols = pytest.importorskip(
    "medre.adapters.session.protocols",
    reason="Session adapter (prototype) is not installed",
)

SESSION_ADAPTER_ID = "session_conf"


def expected_timestamp(timestamp_ms: int) -> datetime:
    """Parse one envelope millisecond timestamp into an aware UTC datetime."""
    seconds, milliseconds = divmod(int(timestamp_ms), 1000)
    return datetime.fromtimestamp(seconds, tz=UTC).replace(
        microsecond=milliseconds * 1000
    )


class TestSessionIngressConformance(DurableAdmissionContract):
    """Assert the SDK-free swarm-message mapping against the JSON fixture."""

    @pytest.fixture(params=load_all_fixtures("session"))
    def fixture(self, request: pytest.FixtureRequest) -> dict:
        """Parameterise over the Session ingress fixtures."""
        return request.param

    @pytest.fixture
    def decoded_event(self, fixture):
        """Build the canonical event once through the real SDK-free path."""
        context = fixture["decode_context"]
        message = session_protocols.InboundMessage(**fixture["native_input"])
        return session_events.message_event(
            context["adapter_id"],
            peer=context["peer"],
            msg=message,
        )

    def test_event_kind_matches(self, decoded_event, fixture):
        """The mapping produces the expected event kind."""
        assert decoded_event.event_kind == fixture["expected"]["event_kind"]

    def test_source_adapter_correct(self, decoded_event, fixture):
        """``source_adapter`` carries the configured adapter ID."""
        assert decoded_event.source_adapter == fixture["expected"]["source_adapter"]

    def test_source_transport_id_correct(self, decoded_event, fixture):
        """The wire sender Session ID is the transport actor."""
        assert (
            decoded_event.source_transport_id
            == fixture["expected"]["source_transport_id"]
        )

    def test_source_channel_id_is_the_normalized_peer_key(self, decoded_event, fixture):
        """The conversation channel is the lowercase peer identity key."""
        assert (
            decoded_event.source_channel_id == fixture["expected"]["source_channel_id"]
        )

    def test_source_native_ref(self, decoded_event, fixture):
        """The native ref carries the adapter, peer key, and swarm hash."""
        expected_ref = fixture["expected"]["source_native_ref"]
        assert decoded_event.source_native_ref is not None
        assert decoded_event.source_native_ref.adapter == expected_ref["adapter"]
        assert (
            decoded_event.source_native_ref.native_channel_id
            == expected_ref["native_channel_id"]
        )
        assert (
            decoded_event.source_native_ref.native_message_id
            == expected_ref["native_message_id"]
        )

    def test_event_identity_is_hash_scoped(self, decoded_event, fixture):
        """The event ID is derived from the stable swarm message hash."""
        expected_ref = fixture["expected"]["source_native_ref"]
        assert decoded_event.event_id == (
            f"session:{fixture['expected']['source_adapter']}:"
            f"{expected_ref['native_channel_id']}"
            f":{expected_ref['native_message_id']}"
        )

    def test_timestamp_is_aware_utc(self, decoded_event, fixture):
        """The envelope millisecond timestamp becomes an aware UTC datetime."""
        expected = expected_timestamp(fixture["native_input"]["timestamp_ms"])
        assert decoded_event.timestamp == expected
        assert decoded_event.timestamp.tzinfo is UTC

    def test_payload_shape(self, decoded_event, fixture):
        """The payload carries the message body as canonical text."""
        for key, value in fixture["expected"]["payload_shape"].items():
            assert decoded_event.payload.get(key) == value, (
                f"payload[{key!r}]: expected {value!r}, "
                f"got {decoded_event.payload.get(key)!r}"
            )

    def test_relations_count(self, decoded_event, fixture):
        """A plain Session message carries no relations."""
        assert len(decoded_event.relations) == fixture["expected"]["relations_count"]

    def test_metadata_deterministic(self, decoded_event, fixture):
        """Native metadata mirrors the envelope under the session namespace."""
        assert decoded_event.metadata.native is not None
        assert fixture["expected"]["metadata_has_native"] is True
        native_data = decoded_event.metadata.native.data
        session_data = native_data.get("session")
        assert isinstance(session_data, Mapping)
        expected_metadata = fixture["expected"]["expected_metadata"]
        for key, expected_value in expected_metadata.items():
            assert session_data.get(key) == expected_value, (
                f"metadata.session[{key!r}]: expected {expected_value!r}, "
                f"got {session_data.get(key)!r}"
            )


def test_case_only_peer_spellings_keep_one_identity():
    """Case-only allowlist re-spellings fold to one durable identity.

    The event ID, conversation channel, and native channel reference use the
    lowercase Session ID key, so a re-spelled allowlist entry cannot fork a
    redelivered message's identity or double-admit it.
    """
    fx = load_fixture("session", "session_text_message")
    peer = fx["decode_context"]["peer"]
    message = session_protocols.InboundMessage(**fx["native_input"])
    adapter_id = fx["decode_context"]["adapter_id"]

    upper = session_events.message_event(adapter_id, peer=peer.upper(), msg=message)
    lower = session_events.message_event(adapter_id, peer=peer.lower(), msg=message)

    assert peer.upper() != peer.lower(), "fixture peer must carry mixed case"
    assert upper.event_id == lower.event_id
    assert upper.source_channel_id == lower.source_channel_id
    assert upper.source_native_ref.native_channel_id == (
        lower.source_native_ref.native_channel_id
    )
