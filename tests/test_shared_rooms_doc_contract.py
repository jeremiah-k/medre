"""Shared-room deployment guidance cannot promise distributed dedup or E2EE."""

from pathlib import Path

_DOC = Path(__file__).resolve().parents[1] / "docs/ops/shared-rooms-with-mmrelay.md"


def test_shared_room_boundary_is_explicit() -> None:
    source = _DOC.read_text()
    assert "one bridge per radio mesh" in source
    assert "does **not** prove exactly-once radio delivery" in source
    assert 'trusted_relays: ["@mmrelay-bot:example.org"]' in source
    assert "An empty list (the default) trusts no peer" in source
    assert "provenance remains an untrusted" in source
    assert "inbound_filtered_untrusted_relay" in source
    assert "inbound_filtered_invalid_relay_envelope" in source
    assert "selecting\nthe setting does not prove either bridge can decrypt" in source
    assert "[{origin_code}] {sender}/{origin_label}: [node/mesh]:" in source
