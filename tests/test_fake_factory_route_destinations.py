"""The fake factory threads route-declared destinations into fake adapters.

A fake adapter's destination gate admits only its declared channels, so a
destination-addressed route stayed undeliverable on the offline surface while
the factory constructed every fake with its default scope. These tests pin the
builder seam: the channels routes declare toward an adapter reach the fake
under its own allowlist parameter, fakes without one keep their default, and
the gate still refuses undeclared destinations.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from inspect import signature
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from medre import adapter_registry
from medre.adapter_registry import AdapterTypeRegistry, get_adapter_spec
from medre.adapter_spec import SymbolRef
from medre.config.model import (
    AdapterConfigSet,
    ContentCeilingConfig,
    GenericAdapterRuntimeConfig,
    RuntimeConfig,
    RuntimeOptions,
    StorageConfig,
)
from medre.config.paths import MedrePaths, resolve
from medre.config.routes import RouteConfig, RouteConfigSet
from medre.core.contracts.adapter import (
    AdapterCapabilities,
    AdapterContext,
    AdapterContract,
    AdapterHandoffResult,
    AdapterInfo,
    AdapterPermanentError,
    AdapterRole,
)
from medre.core.events.canonical import CanonicalEvent
from medre.core.events.kinds import EventKind
from medre.core.events.metadata import EventMetadata
from medre.core.rendering.renderer import RenderingResult
from medre.runtime.app import RuntimeState
from medre.runtime.builder import (
    RuntimeBuilder,
    _build_fake_adapter,
    _fake_allowlist_kwargs,
    _route_declared_channels,
)
from medre.runtime.errors import RuntimeConfigError
from tests.helpers.adapter_spec import make_adapter_spec

# ---------------------------------------------------------------------------
# Route-declared destination collection
# ---------------------------------------------------------------------------


def _route(*targets: tuple[str, str | None]) -> SimpleNamespace:
    return SimpleNamespace(
        targets=[
            SimpleNamespace(adapter=target_adapter, channel=channel)
            for target_adapter, channel in targets
        ],
    )


def test_route_declared_channels_collects_delivery_targets_in_order() -> None:
    routes = (
        _route(("other", "111"), ("dest", "123")),
        _route(("dest", "456"), ("other", "222")),
        _route(("dest", "123")),
    )
    assert _route_declared_channels(routes, "dest") == ("123", "456")


def test_route_declared_channels_skips_unaddressed_and_channelless_targets() -> None:
    routes = (
        _route(("other", "111"), ("dest", None)),
        _route(),
    )
    assert _route_declared_channels(routes, "dest") == ()


def test_route_declared_channels_without_routes_is_empty() -> None:
    assert _route_declared_channels((), "dest") == ()


# ---------------------------------------------------------------------------
# Adapter-owned allowlist parameter binding
# ---------------------------------------------------------------------------


def _chat_fake_factory(
    adapter_id: str, chat_allowlist: tuple[str, ...] = ("x",)
) -> None:
    del adapter_id, chat_allowlist


def _channel_fake_factory(
    adapter_id: str, channel_allowlist: tuple[str, ...] = ("x",)
) -> None:
    del adapter_id, channel_allowlist


def _plain_fake_factory(adapter_id: str) -> None:
    del adapter_id


def test_allowlist_binds_under_the_declared_parameter_name() -> None:
    assert _fake_allowlist_kwargs(_chat_fake_factory, ("123",)) == {
        "chat_allowlist": ("123",)
    }
    assert _fake_allowlist_kwargs(_channel_fake_factory, ("123",)) == {
        "channel_allowlist": ("123",)
    }


def test_allowlist_without_declared_destinations_passes_nothing() -> None:
    assert _fake_allowlist_kwargs(_channel_fake_factory, ()) == {}


def test_allowlist_for_factory_without_allowlist_parameter_passes_nothing() -> None:
    assert _fake_allowlist_kwargs(_plain_fake_factory, ("123",)) == {}


# ---------------------------------------------------------------------------
# Factory seam with spec doubles
# ---------------------------------------------------------------------------


class _FakeWithAllowlist:
    def __init__(
        self, adapter_id: str, channel_allowlist: tuple[str, ...] = ("555000111",)
    ) -> None:
        self.adapter_id = adapter_id
        self.channel_allowlist = channel_allowlist


class _PlainFake:
    def __init__(self, adapter_id: str) -> None:
        self.adapter_id = adapter_id


def _fake_spec(fake_cls: type) -> SimpleNamespace:
    return SimpleNamespace(
        transport="sample",
        fake_adapter=SimpleNamespace(load=lambda: fake_cls),
    )


def test_factory_receives_declared_destinations() -> None:
    adapter = _build_fake_adapter(_fake_spec(_FakeWithAllowlist), "sample-a", ("123",))
    assert adapter.adapter_id == "sample-a"
    assert adapter.channel_allowlist == ("123",)


def test_factory_without_declared_destinations_keeps_default_scope() -> None:
    adapter = _build_fake_adapter(_fake_spec(_FakeWithAllowlist), "sample-a")
    assert adapter.channel_allowlist == ("555000111",)


def test_factory_without_allowlist_parameter_constructs_on_adapter_id_only() -> None:
    adapter = _build_fake_adapter(_fake_spec(_PlainFake), "sample-a", ("123",))
    assert adapter.adapter_id == "sample-a"


def test_factory_failure_with_destinations_still_wrapped() -> None:
    class _Boom:
        def __init__(self, adapter_id: str, channel_allowlist: tuple[str, ...]) -> None:
            raise TypeError("bad fake")

    with pytest.raises(RuntimeConfigError, match="Could not construct fake adapter"):
        _build_fake_adapter(_fake_spec(_Boom), "sample-a", ("123",))


# ---------------------------------------------------------------------------
# Installed provider fakes accept their destinations (compatibility surface)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("transport", ["discord", "telegram"])
def test_installed_fake_binds_declared_destinations(transport: str) -> None:
    spec = get_adapter_spec(transport)
    if spec is None or spec.fake_adapter is None:
        pytest.skip(f"{transport} provider is outside this adapter selection")
    factory = spec.fake_adapter.load()
    names = {
        name
        for name, parameter in signature(factory).parameters.items()
        if name.endswith("_allowlist")
        and parameter.kind in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY)
    }
    if not names:
        pytest.skip(f"the installed {transport} fake declares no allowlist parameter")
    adapter = _build_fake_adapter(spec, "destination-probe", ("123",))
    assert tuple(getattr(adapter, name) for name in sorted(names)) == (("123",),)


# ---------------------------------------------------------------------------
# Offline surface: a destination-addressed route delivers through the fake
# ---------------------------------------------------------------------------


class _GatedFakeAdapter(AdapterContract):
    """Offline fake mirroring the family's destination-gate constructor."""

    platform = "gated"
    role = AdapterRole.PRESENTATION

    def __init__(
        self, adapter_id: str, channel_allowlist: tuple[str, ...] = ("555000111",)
    ) -> None:
        super().__init__()
        self.adapter_id = adapter_id
        self.channel_allowlist = channel_allowlist
        self.ctx: AdapterContext | None = None
        self.delivered_channels: list[str | None] = []

    async def start(self, ctx: AdapterContext) -> None:
        self.ctx = ctx

    async def stop(self, timeout: float = 5.0) -> None:
        self.ctx = None

    async def health_check(self) -> AdapterInfo:
        return AdapterInfo(
            adapter_id=self.adapter_id,
            platform=self.platform,
            role=self.role,
            version="0.0.0",
            capabilities=AdapterCapabilities(),
            health="healthy" if self.ctx else "unknown",
        )

    def make_event(self, *, text: str, event_kind: str) -> CanonicalEvent:
        return CanonicalEvent(
            event_id=f"{self.adapter_id}:{uuid4()}",
            event_kind=event_kind,
            schema_version=1,
            timestamp=datetime.now(UTC),
            source_adapter=self.adapter_id,
            source_transport_id=self.adapter_id,
            source_channel_id="555000111",
            parent_event_id=None,
            lineage=(),
            relations=(),
            payload={"body": text},
            metadata=EventMetadata(),
        )

    async def deliver(self, result: RenderingResult) -> AdapterHandoffResult:
        if not self.ctx:
            raise AdapterPermanentError("the gated fake is stopped")
        if result.target_channel not in self.channel_allowlist:
            raise AdapterPermanentError("destination must be an allowed channel")
        self.delivered_channels.append(result.target_channel)
        return AdapterHandoffResult(
            native_message_id=result.event_id,
            native_channel_id=result.target_channel,
            confirmation_level="remote_service",
        )


@pytest.fixture()
def tmp_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MedrePaths:
    """Create a MedrePaths pointing at a temp directory."""
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path))
    return resolve()


@pytest.fixture()
def gated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register one synthetic fake provider for the offline build."""
    spec = replace(
        make_adapter_spec("gated"),
        fake_adapter=SymbolRef(__name__, "_GatedFakeAdapter"),
    )
    monkeypatch.setattr(
        adapter_registry, "ADAPTER_REGISTRY", AdapterTypeRegistry((spec,))
    )


def _gated_config() -> RuntimeConfig:
    return RuntimeConfig(
        content_ceiling=ContentCeilingConfig(enabled=False),
        runtime=RuntimeOptions(name="fake-destination-gate"),
        storage=StorageConfig(backend="memory"),
        adapters=AdapterConfigSet(
            gated={
                "gated_src": GenericAdapterRuntimeConfig(
                    adapter_id="gated_src", enabled=True, adapter_kind="fake"
                ),
                "gated_dst": GenericAdapterRuntimeConfig(
                    adapter_id="gated_dst", enabled=True, adapter_kind="fake"
                ),
            },
        ),
        routes=RouteConfigSet(
            routes=(
                RouteConfig(
                    route_id="gated-bridge",
                    source_adapters=("gated_src",),
                    dest_adapters=("gated_dst",),
                    dest_channel="123",
                ),
            ),
        ),
    )


async def test_destination_addressed_route_delivers_through_fake(
    tmp_paths: MedrePaths, gated_registry: None
) -> None:
    app = RuntimeBuilder(_gated_config(), tmp_paths).build()
    await app.start()
    try:
        assert app.adapters["gated_dst"].channel_allowlist == ("123",)
        event = app.adapters["gated_src"].make_event(
            text="hello destination", event_kind=EventKind.MESSAGE_TEXT
        )
        outcomes = await app.pipeline_runner.handle_ingress(event)
        assert [(o.status, o.target_adapter) for o in outcomes] == [
            ("success", "gated_dst")
        ]
        assert app.adapters["gated_dst"].delivered_channels == ["123"]
    finally:
        await app.stop()
        assert app.state is RuntimeState.STOPPED


async def test_fake_gate_still_refuses_undeclared_destinations(
    tmp_paths: MedrePaths, gated_registry: None
) -> None:
    app = RuntimeBuilder(_gated_config(), tmp_paths).build()
    await app.start()
    try:
        destination = app.adapters["gated_dst"]
        misrouted = RenderingResult(
            event_id="misrouted",
            payload={"text": "x"},
            target_adapter="gated_dst",
            target_channel="999999",
        )
        with pytest.raises(AdapterPermanentError, match="allowed channel"):
            await destination.deliver(misrouted)
        assert destination.delivered_channels == []
    finally:
        await app.stop()
        assert app.state is RuntimeState.STOPPED
