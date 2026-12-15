# medre-test-tier: compatibility
"""Ingress conformance for the chat transports: XMPP, Chatmail, SimpleX Chat.

Loads deterministic JSON fixtures for the three chat providers, decodes them
through the real SDK-free codecs, and asserts that each resulting
CanonicalEvent satisfies the MEDRE ingress contracts:

* ``event_kind`` matches the fixture expectation.
* ``source_adapter``, ``source_transport_id``, and ``source_channel_id`` are
  the exact conversation identities the codecs bind.
* ``source_native_ref`` carries the exact adapter, channel, and native
  message reference (room-issued stanza IDs for XMPP MUC, profile-scoped
  local message IDs for Chatmail, profile/user/channel-scoped item IDs for
  SimpleX Chat).
* The canonical payload is the exact text conversion.
* Relations are exact: reply relations target the native reference of the
  quoted message, and text fixtures carry no relations.
* Native metadata is deterministic per provider namespace.

Fixtures encode XMPP stanzas as JSON XML trees that this module rebuilds as
``Element`` objects; no real server, SDK client, or network is involved and
no optional SDK module is imported.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from xml.etree.ElementTree import (  # nosec B405 - builds repo-controlled fixture XML
    Element,
)

import pytest

from medre.adapters.chatmail.codec import ChatmailCodec
from medre.adapters.chatmail.config import ChatmailConfig
from medre.adapters.simplexchat.codec import SimplexChatCodec
from medre.adapters.simplexchat.config import SimplexChatConfig
from medre.adapters.xmpp.codec import XMPPCodec
from medre.adapters.xmpp.config import XMPPConfig

from .durable_admission import DurableAdmissionContract
from .fixtures.loader import load_all_fixtures

XMPP_ADAPTER_ID = "xmpp_conf"
CHATMAIL_ADAPTER_ID = "chatmail_conf"
SIMPLEXCHAT_ADAPTER_ID = "simplexchat_conf"

# The provider namespace each codec writes under ``metadata.native.data``.
XMPP_METADATA_NAMESPACE = "xmpp"
CHATMAIL_METADATA_NAMESPACE = "chatmail"
SIMPLEXCHAT_METADATA_NAMESPACE = "simplexchat"


# ---------------------------------------------------------------------------
# Configs and codecs
# ---------------------------------------------------------------------------


@pytest.fixture()
def xmpp_codec() -> XMPPCodec:
    """XMPPCodec bound to one room and one direct peer."""
    return XMPPCodec(
        XMPPConfig(
            XMPP_ADAPTER_ID,
            jid="bot@example.org/medre",
            rooms=("room@conference.example.org",),
            peers=("alice@example.org",),
        )
    )


@pytest.fixture()
def chatmail_codec() -> ChatmailCodec:
    """ChatmailCodec bound to one chat of a dedicated conformance profile."""
    return ChatmailCodec(
        ChatmailConfig(CHATMAIL_ADAPTER_ID, chats=(10,)), "conf-chatmail"
    )


@pytest.fixture()
def simplexchat_codec() -> SimplexChatCodec:
    """SimplexChatCodec bound to one group of a dedicated conformance profile."""
    return SimplexChatCodec(
        SimplexChatConfig(SIMPLEXCHAT_ADAPTER_ID, chats=("group:1",)), "conf-simplex"
    )


# ---------------------------------------------------------------------------
# Fixture decoding
# ---------------------------------------------------------------------------


def _aware_utc(value: str) -> datetime:
    """Parse a fixture ISO-8601 timestamp into an aware UTC datetime."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"Fixture timestamp must carry a UTC offset: {value}")
    return parsed.astimezone(timezone.utc)


def _element_from_json(node: Mapping[str, Any]) -> Element:
    """Rebuild one native XML element from the fixture's JSON tree."""
    element = Element(node["tag"], dict(node.get("attrib", {})))
    if "text" in node:
        element.text = node["text"]
    for child in node.get("children", ()):
        element.append(_element_from_json(child))
    return element


def decode_fixture_event(directory: str, fixture: Mapping[str, Any], codec: Any) -> Any:
    """Decode one fixture's native input through the real codec."""
    kwargs = dict(fixture["decode_context"])
    if "timestamp" in kwargs:
        kwargs["timestamp"] = _aware_utc(kwargs.pop("timestamp"))
    if "trusted_rooms" in kwargs:
        kwargs["trusted_rooms"] = frozenset(kwargs.pop("trusted_rooms"))
    native_input = fixture["native_input"]
    if directory == "xmpp":
        return codec.decode(_element_from_json(native_input["xml"]), **kwargs)
    if directory == "chatmail":
        return codec.decode(native_input, **kwargs)
    if directory == "simplexchat":
        return codec.decode(native_input["info"], native_input["item"], **kwargs)
    raise ValueError(f"Unsupported chat transport fixture directory: {directory}")


# ---------------------------------------------------------------------------
# Shared ingress assertions
# ---------------------------------------------------------------------------


class ChatIngressContract(DurableAdmissionContract):
    """Assertion categories shared by the chat-transport ingress suites.

    Subclasses bind the fixture directory, the codec fixture, the adapter ID,
    and the provider's native metadata namespace. The duplication across
    concrete classes stays intentional: each provider decodes a different
    native shape through a different codec.
    """

    fixtures_dir: str
    codec_fixture: str
    adapter_id: str
    metadata_namespace: str

    @pytest.fixture
    def decoded_event(self, fixture: dict, request: pytest.FixtureRequest) -> Any:
        """Decode the fixture once and return the CanonicalEvent."""
        codec = request.getfixturevalue(self.codec_fixture)
        return decode_fixture_event(self.fixtures_dir, fixture, codec)

    def test_event_kind_matches(self, decoded_event: Any, fixture: dict) -> None:
        """Codec decode produces the expected event_kind."""
        assert decoded_event.event_kind == fixture["expected"]["event_kind"]

    def test_source_adapter_correct(self, decoded_event: Any) -> None:
        """source_adapter is set to the codec's adapter ID."""
        assert decoded_event.source_adapter == self.adapter_id

    def test_source_transport_id_correct(
        self, decoded_event: Any, fixture: dict
    ) -> None:
        """source_transport_id is the exact native sender identity."""
        assert (
            decoded_event.source_transport_id
            == fixture["expected"]["source_transport_id"]
        )

    def test_source_channel_id_correct(self, decoded_event: Any, fixture: dict) -> None:
        """source_channel_id is the exact native conversation identity."""
        assert (
            decoded_event.source_channel_id == fixture["expected"]["source_channel_id"]
        )

    def test_source_native_ref(self, decoded_event: Any, fixture: dict) -> None:
        """source_native_ref carries the exact adapter, channel, and message ID."""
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

    def test_payload_shape(self, decoded_event: Any, fixture: dict) -> None:
        """The canonical payload is the exact text conversion."""
        assert decoded_event.payload == fixture["expected"]["payload_shape"]

    def test_relations_count(self, decoded_event: Any, fixture: dict) -> None:
        """Number of relations matches the fixture expectation."""
        assert len(decoded_event.relations) == fixture["expected"]["relations_count"]

    def test_first_relation(self, decoded_event: Any, fixture: dict) -> None:
        """The reply relation targets the exact quoted native reference."""
        expected = fixture["expected"]
        if expected["relations_count"] == 0:
            assert decoded_event.relations == ()
            return
        rel = decoded_event.relations[0]
        first = expected["first_relation"]
        assert rel.relation_type == first["relation_type"]
        if "key" in first:
            assert rel.key == first["key"]
        else:
            assert rel.key is None
        target = first["target_native_ref"]
        assert rel.target_native_ref is not None
        assert rel.target_native_ref.adapter == target["adapter"]
        assert rel.target_native_ref.native_channel_id == target["native_channel_id"]
        assert rel.target_native_ref.native_message_id == target["native_message_id"]

    def test_metadata_deterministic(self, decoded_event: Any, fixture: dict) -> None:
        """Native metadata carries the fixture-known provider values."""
        assert fixture["expected"]["metadata_has_native"] is True
        assert decoded_event.metadata.native is not None
        namespace = decoded_event.metadata.native.data.get(self.metadata_namespace)
        assert isinstance(namespace, Mapping)
        for key, expected_value in fixture["expected"]["expected_metadata"].items():
            assert namespace.get(key) == expected_value, (
                f"metadata.{self.metadata_namespace}[{key!r}]: "
                f"expected {expected_value!r}, got {namespace.get(key)!r}"
            )


# ---------------------------------------------------------------------------
# Concrete provider suites
# ---------------------------------------------------------------------------


class TestXmppIngressConformance(ChatIngressContract):
    """XMPP stanza decode contracts against JSON fixtures."""

    fixtures_dir = "xmpp"
    codec_fixture = "xmpp_codec"
    adapter_id = XMPP_ADAPTER_ID
    metadata_namespace = XMPP_METADATA_NAMESPACE

    @pytest.fixture(params=load_all_fixtures("xmpp"))
    def fixture(self, request: pytest.FixtureRequest) -> dict:
        """Parameterise over all XMPP fixtures."""
        return request.param


class TestChatmailIngressConformance(ChatIngressContract):
    """Chatmail snapshot decode contracts against JSON fixtures."""

    fixtures_dir = "chatmail"
    codec_fixture = "chatmail_codec"
    adapter_id = CHATMAIL_ADAPTER_ID
    metadata_namespace = CHATMAIL_METADATA_NAMESPACE

    @pytest.fixture(params=load_all_fixtures("chatmail"))
    def fixture(self, request: pytest.FixtureRequest) -> dict:
        """Parameterise over all Chatmail fixtures."""
        return request.param


class TestSimplexChatIngressConformance(ChatIngressContract):
    """SimpleX Chat conversation-item decode contracts against JSON fixtures."""

    fixtures_dir = "simplexchat"
    codec_fixture = "simplexchat_codec"
    adapter_id = SIMPLEXCHAT_ADAPTER_ID
    metadata_namespace = SIMPLEXCHAT_METADATA_NAMESPACE

    @pytest.fixture(params=load_all_fixtures("simplexchat"))
    def fixture(self, request: pytest.FixtureRequest) -> dict:
        """Parameterise over all SimpleX Chat fixtures."""
        return request.param
