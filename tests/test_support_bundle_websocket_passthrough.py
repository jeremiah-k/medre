"""Support-bundle adapter inventory passthrough for Meshtastic WebSocket configs."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from medre.runtime.support_bundle import _build_adapters


@pytest.mark.parametrize(
    "connection_type",
    ["fake", "tcp", "serial", "ble", "websocket"],
)
def test_support_bundle_passes_meshtastic_connection_type_verbatim(
    connection_type: str,
) -> None:
    """_build_adapters preserves connection_type verbatim, including websocket."""
    adapter_cfg = SimpleNamespace(
        adapter_id="mesh-ws",
        connection_type=connection_type,
        origin_label="mesh",
    )
    rtc = SimpleNamespace(
        enabled=True,
        adapter_kind="real",
        config=adapter_cfg,
    )
    adapters_container = SimpleNamespace(
        all_configs=lambda: [("meshtastic", "mesh-ws", rtc)],
    )
    runtime_cfg = SimpleNamespace(adapters=adapters_container)

    inventory = _build_adapters(runtime_cfg)

    assert len(inventory["adapters"]) == 1
    entry = inventory["adapters"][0]
    assert entry["adapter_id"] == "mesh-ws"
    assert entry["transport"] == "meshtastic"
    assert entry["connection_type"] == connection_type
