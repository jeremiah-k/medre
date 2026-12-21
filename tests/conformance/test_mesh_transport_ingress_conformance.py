# medre-test-tier: compatibility
"""Ingress conformance for the mesh-text transports: bitchat, LXMF, MeshCore.

Loads the deterministic JSON fixtures under ``fixtures/{bitchat,lxmf,meshcore}/``
and decodes them through the real SDK-free codecs, asserting that each
resulting CanonicalEvent satisfies the ingress contracts:

* ``event_kind`` matches the fixture expectation.
* ``source_adapter``, ``source_channel_id``, and ``source_transport_id``
  carry the conformance adapter identity and native channel key.
* ``source_native_ref`` carries the exact native identity (stable backend
  key, LXMF message hash, or derived ``mc1-`` digest) and channel ref.
* Payload shape is canonical.
* Relations match the fixture (zero relations for bitchat and MeshCore;
  LXMF reconstructs the one reply relation from its MEDRE fields envelope).
* Native metadata is deterministic within the provider namespace.

No Witchat backend, Reticulum/LXMF SDK, MeshCore SDK, hardware, or network
is involved: the bitchat wire frame is parsed by the adapter's own protocol
module, and LXMF fields keys are converted from JSON string keys to the
int keys the native fields dict carries.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timezone

import pytest

pytest.importorskip(
    "medre.adapters.fakes.meshcore",
    reason="requires the medre-adapter-meshcore distribution",
)

from medre.adapters.bitchat.codec import BitchatCodec
from medre.adapters.bitchat.protocol import parse_line
from medre.adapters.lxmf.codec import LxmfCodec
from medre.adapters.meshcore.codec import MeshCoreCodec
from medre.config.adapters.lxmf import LxmfConfig
from medre.config.adapters.meshcore import MeshCoreConfig

from .durable_admission import DurableAdmissionContract
from .fixtures.loader import load_all_fixtures

BITCHAT_ADAPTER_ID = "bitchat_conf"
LXMF_ADAPTER_ID = "lxmf_conf"
MESHCORE_ADAPTER_ID = "meshcore_conf"

BITCHAT_CHANNEL = "#mesh"

#: Deterministic aware-UTC instant every decoded event must carry.
FIXED_TIME = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _lxmf_native(packet: Mapping) -> dict:
    """Convert a fixture packet dict to the native LXMF field-key shape.

    LXMF fields dicts carry integer keys (``0xFD`` for the MEDRE
    envelope); JSON objects carry strings, so numeric string keys at the
    top level of ``fields`` become ints. Everything else passes through.
    """
    native = dict(packet)
    fields = native.get("fields")
    if isinstance(fields, Mapping):
        native["fields"] = {
            int(key) if isinstance(key, str) and key.isdigit() else key: value
            for key, value in fields.items()
        }
    return native


def _assert_native_ref(decoded_event, expected_ref: Mapping) -> None:
    """Assert the decoded event's native ref matches the fixture exactly."""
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


def _assert_payload_shape(decoded_event, payload_shape: Mapping) -> None:
    """Assert each fixture-expected payload key/value on the decoded event."""
    for key, value in payload_shape.items():
        assert decoded_event.payload.get(key) == value, (
            f"payload[{key!r}]: expected {value!r}, "
            f"got {decoded_event.payload.get(key)!r}"
        )


def _assert_first_relation(decoded_event, expected: Mapping) -> None:
    """Assert relation type and exact target native ref when one is expected."""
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
    if "target_native_ref" in first:
        assert rel.target_native_ref is not None
        tnr = first["target_native_ref"]
        assert rel.target_native_ref.adapter == tnr["adapter"]
        assert rel.target_native_ref.native_channel_id == tnr["native_channel_id"]
        assert rel.target_native_ref.native_message_id == tnr["native_message_id"]
    else:
        assert rel.target_native_ref is None


def _assert_native_metadata(decoded_event, namespace: str, expected: Mapping) -> None:
    """Assert the provider namespace carries the fixture-expected values."""
    assert decoded_event.metadata.native is not None
    data = decoded_event.metadata.native.data
    provider_data = data.get(namespace)
    assert isinstance(provider_data, Mapping)
    for key, expected_value in expected["expected_metadata"].items():
        assert provider_data.get(key) == expected_value, (
            f"metadata.{namespace}[{key!r}]: expected {expected_value!r}, "
            f"got {provider_data.get(key)!r}"
        )


# ---------------------------------------------------------------------------
# Bitchat ingress conformance
# ---------------------------------------------------------------------------


class TestBitchatIngressConformance(DurableAdmissionContract):
    """Assert BitchatCodec decode contracts against JSON fixtures.

    The native input is the backend's wire ``message`` frame; the real
    protocol parser turns it into the typed event the codec consumes,
    mirroring the live ``hello``/``message`` flow without a backend.
    """

    @pytest.fixture(params=load_all_fixtures("bitchat"))
    def fixture(self, request) -> dict:
        return request.param

    @pytest.fixture
    def decoded_event(self, fixture) -> object:
        codec = BitchatCodec(
            BITCHAT_ADAPTER_ID, BITCHAT_CHANNEL, clock=lambda: FIXED_TIME
        )
        frame = parse_line(json.dumps(fixture["native_input"]))
        return codec.decode(frame, **fixture["decode_context"])

    def test_event_kind_matches(self, decoded_event, fixture):
        assert decoded_event.event_kind == fixture["expected"]["event_kind"]

    def test_source_adapter_correct(self, decoded_event):
        assert decoded_event.source_adapter == BITCHAT_ADAPTER_ID

    def test_source_ids_correct(self, decoded_event, fixture):
        expected = fixture["expected"]
        assert decoded_event.source_transport_id == expected["source_transport_id"]
        assert decoded_event.source_channel_id == expected["source_channel_id"]

    def test_source_native_ref(self, decoded_event, fixture):
        _assert_native_ref(decoded_event, fixture["expected"]["source_native_ref"])

    def test_payload_shape(self, decoded_event, fixture):
        _assert_payload_shape(decoded_event, fixture["expected"]["payload_shape"])

    def test_relations_count(self, decoded_event, fixture):
        assert len(decoded_event.relations) == fixture["expected"]["relations_count"]

    def test_first_relation(self, decoded_event, fixture):
        _assert_first_relation(decoded_event, fixture["expected"])

    def test_timestamp_is_deterministic_utc(self, decoded_event):
        assert decoded_event.timestamp == FIXED_TIME
        assert decoded_event.timestamp.tzinfo is timezone.utc

    def test_metadata_deterministic(self, decoded_event, fixture):
        _assert_native_metadata(decoded_event, "bitchat", fixture["expected"])


# ---------------------------------------------------------------------------
# LXMF ingress conformance
# ---------------------------------------------------------------------------


class TestLxmfIngressConformance(DurableAdmissionContract):
    """Assert LxmfCodec decode contracts against JSON fixtures.

    The codec reconstructs relations only from the MEDRE fields envelope
    under key ``0xFD``; the plain-text fixture pins the zero-relation
    default, and the envelope fixture pins the one decoded reply with its
    exact cross-transport target ref.
    """

    @pytest.fixture(params=load_all_fixtures("lxmf"))
    def fixture(self, request) -> dict:
        return request.param

    @pytest.fixture
    def decoded_event(self, fixture) -> object:
        config = LxmfConfig(adapter_id=LXMF_ADAPTER_ID)
        codec = LxmfCodec(LXMF_ADAPTER_ID, config, clock=lambda: FIXED_TIME)
        return codec.decode(_lxmf_native(fixture["native_input"]))

    def test_event_kind_matches(self, decoded_event, fixture):
        assert decoded_event.event_kind == fixture["expected"]["event_kind"]

    def test_source_adapter_correct(self, decoded_event):
        assert decoded_event.source_adapter == LXMF_ADAPTER_ID

    def test_source_ids_correct(self, decoded_event, fixture):
        expected = fixture["expected"]
        assert decoded_event.source_transport_id == expected["source_transport_id"]
        assert decoded_event.source_channel_id == expected["source_channel_id"]

    def test_source_native_ref(self, decoded_event, fixture):
        _assert_native_ref(decoded_event, fixture["expected"]["source_native_ref"])

    def test_payload_shape(self, decoded_event, fixture):
        _assert_payload_shape(decoded_event, fixture["expected"]["payload_shape"])

    def test_relations_count(self, decoded_event, fixture):
        assert len(decoded_event.relations) == fixture["expected"]["relations_count"]

    def test_first_relation(self, decoded_event, fixture):
        _assert_first_relation(decoded_event, fixture["expected"])

    def test_timestamp_is_deterministic_utc(self, decoded_event):
        assert decoded_event.timestamp == FIXED_TIME
        assert decoded_event.timestamp.tzinfo is timezone.utc

    def test_metadata_deterministic(self, decoded_event, fixture):
        _assert_native_metadata(decoded_event, "lxmf", fixture["expected"])

    def test_envelope_relations_stored_in_custom_metadata(self, decoded_event, fixture):
        """Decoded relations come from the envelope retained in custom metadata."""
        if fixture["expected"]["relations_count"] == 0:
            assert "medre_envelope" not in decoded_event.metadata.custom
            return
        envelope = decoded_event.metadata.custom.get("medre_envelope")
        assert isinstance(envelope, Mapping)
        assert envelope.get("relations")


# ---------------------------------------------------------------------------
# MeshCore ingress conformance
# ---------------------------------------------------------------------------


class TestMeshCoreIngressConformance(DurableAdmissionContract):
    """Assert MeshCoreCodec decode contracts against JSON fixtures.

    The derived ``mc1-`` identity digest is pinned as a fixture literal,
    so the test asserts the codec reproduces exactly the digest over the
    identity-bearing fields rather than re-deriving it with the same
    helper the codec uses.
    """

    @pytest.fixture(params=load_all_fixtures("meshcore"))
    def fixture(self, request) -> dict:
        return request.param

    @pytest.fixture
    def decoded_event(self, fixture) -> object:
        config = MeshCoreConfig(adapter_id=MESHCORE_ADAPTER_ID)
        codec = MeshCoreCodec(MESHCORE_ADAPTER_ID, config, clock=lambda: FIXED_TIME)
        return codec.decode(dict(fixture["native_input"]), **fixture["decode_context"])

    def test_event_kind_matches(self, decoded_event, fixture):
        assert decoded_event.event_kind == fixture["expected"]["event_kind"]

    def test_source_adapter_correct(self, decoded_event):
        assert decoded_event.source_adapter == MESHCORE_ADAPTER_ID

    def test_source_ids_correct(self, decoded_event, fixture):
        expected = fixture["expected"]
        assert decoded_event.source_transport_id == expected["source_transport_id"]
        assert decoded_event.source_channel_id == expected["source_channel_id"]

    def test_source_native_ref(self, decoded_event, fixture):
        _assert_native_ref(decoded_event, fixture["expected"]["source_native_ref"])

    def test_payload_shape(self, decoded_event, fixture):
        _assert_payload_shape(decoded_event, fixture["expected"]["payload_shape"])

    def test_relations_count(self, decoded_event, fixture):
        assert len(decoded_event.relations) == fixture["expected"]["relations_count"]

    def test_first_relation(self, decoded_event, fixture):
        _assert_first_relation(decoded_event, fixture["expected"])

    def test_timestamp_is_deterministic_utc(self, decoded_event):
        assert decoded_event.timestamp == FIXED_TIME
        assert decoded_event.timestamp.tzinfo is timezone.utc

    def test_metadata_deterministic(self, decoded_event, fixture):
        _assert_native_metadata(decoded_event, "meshcore", fixture["expected"])
