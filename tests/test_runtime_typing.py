"""Explicit activity grants never create durable work or bypass static policy."""

import asyncio

import pytest

from medre.config.errors import ConfigValidationError
from medre.config.route_expansion import expand_route_config
from medre.config.routes import RouteConfig
from medre.core.contracts.typing import TypingActivity
from medre.core.policies.route_policy import RoutePolicy
from medre.core.routing.models import Route, RouteSource, RouteTarget
from medre.core.routing.router import Router
from medre.runtime.typing import TypingRelay
from tests.helpers.async_utils import wait_until


class Port:
    """Record native calls independently of canonical storage and rendering."""

    def __init__(self):
        """Allocate only an observed update list."""
        self.updates = []

    async def send_typing(self, update):
        """Witness the native desired state without fabricating delivery receipts."""
        self.updates.append(update)


def route(
    *, enabled=True, forwarding=True, policy=None, source="source", target="target"
):
    """Build a concrete opt-in route with independently authored identities."""
    return Route(
        "activity",
        RouteSource(source, ("message.created",), "room-a"),
        [RouteTarget(target, "room-b")],
        enabled=enabled,
        forward_typing=forwarding,
        policy=policy,
    )


def activity(sender="alice", typing=True, seconds=30):
    """Express native activity without a canonical event or source adapter claim."""
    return TypingActivity("room-a", sender, typing, seconds)


@pytest.mark.parametrize("value", [True, False, "true", 1, None])
def test_forward_typing_requires_an_explicit_boolean_and_concrete_channels(value):
    """YAML opt-in cannot silently coerce strings, integers, or null."""
    config = dict(
        source_adapters=["source"],
        dest_adapters=["target"],
        source_channel="room-a",
        dest_channel="room-b",
        forward_typing=value,
    )
    if type(value) is bool:
        parsed = RouteConfig.from_dict("activity", config)
        assert parsed.forward_typing is value
    else:
        with pytest.raises(ConfigValidationError, match="boolean"):
            RouteConfig.from_dict("activity", config)


def test_forward_typing_default_and_directional_expansion_are_explicit():
    """A message route does not opt into activity; each expanded leg retains the flag."""
    data = dict(
        source_adapters=["source"],
        dest_adapters=["target"],
        source_channel="room-a",
        dest_channel="room-b",
    )
    assert not RouteConfig.from_dict("activity", data).forward_typing
    configured = RouteConfig.from_dict(
        "activity", {**data, "forward_typing": True, "directionality": "bidirectional"}
    )
    legs = expand_route_config(configured)
    assert len(legs) == 2 and all(leg.route.forward_typing for leg in legs)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"source_channel": "room-a"},
        {"dest_channel": "room-b"},
        {"source_channel": "room-a", "dest_destination": {"kind": "channel"}},
    ],
)
def test_unscoped_typing_configuration_fails_closed(data):
    """Activity cannot introduce wildcard disclosure or structured message destinations."""
    with pytest.raises(ConfigValidationError):
        RouteConfig.from_dict(
            "activity",
            dict(
                source_adapters=["source"],
                dest_adapters=["target"],
                forward_typing=True,
                **data,
            ),
        )


async def test_source_binding_aggregation_and_shutdown_use_only_native_ports():
    """Another actor's stop cannot clear the indicator or spoof a source adapter."""
    source, target = Port(), Port()
    relay = TypingRelay(Router([route()]), {"source": source, "target": target})
    publish = relay.publisher("source")
    assert not await publish(activity())
    relay.start(frozenset({"source", "target"}))
    try:
        assert await publish(activity())
        assert await wait_until(lambda: len(target.updates) == 1)
        assert (
            target.updates[0].typing and target.updates[0].target.channel_id == "room-b"
        )
        assert await publish(activity("bob"))
        assert await publish(activity("alice", False))
        assert not await relay.publisher("spoofed")(activity())
    finally:
        await relay.stop()
    assert not target.updates[-1].typing
    assert not source.updates
    assert not await publish(activity())
    assert not any(
        t.get_name().startswith("medre-typing")
        for t in asyncio.all_tasks()
        if not t.done()
    )


@pytest.mark.parametrize(
    "policy",
    [
        RoutePolicy(sender_allowlist=("someone-else",)),
        RoutePolicy(room_allowlist=("another-room",)),
        RoutePolicy(channel_allowlist=("another-room",)),
        RoutePolicy(allowed_source_adapters=("other",)),
        RoutePolicy(allowed_dest_adapters=("other",)),
    ],
)
async def test_existing_static_allowlists_authorize_activity(policy):
    """The independent activity flag cannot bypass existing source/target policy."""
    source, target = Port(), Port()
    relay = TypingRelay(
        Router([route(policy=policy)]), {"source": source, "target": target}
    )
    relay.start(frozenset({"source", "target"}))
    try:
        assert not await relay.publisher("source")(activity())
    finally:
        await relay.stop()
    assert target.updates == []


@pytest.mark.parametrize("change", ["disable", "withdraw_flag", "remove", "policy"])
async def test_dynamic_grant_withdrawal_clears_without_new_source_activity(change):
    """Permission withdrawal never renews or waits for a fresh actor notification."""
    source, target = Port(), Port()
    grant = route()
    router = Router([grant])
    relay = TypingRelay(router, {"source": source, "target": target})
    relay.start(frozenset({"source", "target"}))
    try:
        await relay.publisher("source")(activity())
        assert await wait_until(lambda: bool(target.updates))
        if change == "disable":
            grant.enabled = False
        elif change == "withdraw_flag":
            grant.forward_typing = False
        elif change == "remove":
            router.remove_route(grant.id)
        else:
            grant.policy = RoutePolicy(sender_allowlist=("other",))
        assert await wait_until(lambda: not target.updates[-1].typing, timeout=3)
    finally:
        await relay.stop()


async def test_silent_activity_expires_without_native_stop():
    """An actual deadline clears the receiver even when the native source goes quiet."""
    source, target = Port(), Port()
    relay = TypingRelay(Router([route()]), {"source": source, "target": target})
    relay.start(frozenset({"source", "target"}))
    try:
        await relay.publisher("source")(activity(seconds=0.5))
        assert await wait_until(lambda: len(target.updates) >= 2)
        assert target.updates[0].typing and not target.updates[-1].typing
    finally:
        await relay.stop()


async def test_cancelled_stop_retains_owned_cleanup_until_joined():
    """Cancelling a caller cannot orphan a blocked native send or its final clear."""
    entered, cancelled = asyncio.Event(), asyncio.Event()

    class Blocked(Port):
        """Block positive requests and acknowledge task cancellation independently."""

        async def send_typing(self, update):
            """Leave clear calls live so cancellation does not mask cleanup."""
            if update.typing:
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            else:
                self.updates.append(update)

    target = Blocked()
    relay = TypingRelay(Router([route()]), {"source": Port(), "target": target})
    relay.start(frozenset({"source", "target"}))
    await relay.publisher("source")(activity())
    await asyncio.wait_for(entered.wait(), 1)
    stopping = asyncio.create_task(relay.stop())
    await asyncio.wait_for(cancelled.wait(), 1)
    stopping.cancel()
    await asyncio.gather(stopping, return_exceptions=True)
    await relay.stop()
    assert target.updates and not target.updates[-1].typing


@pytest.mark.parametrize(
    "schema_name,definition",
    [
        ("routing-config.schema.json", None),
        ("routing-config.schema.json", "RouteConfigRef"),
        ("runtime-config.schema.json", "RouteEntry"),
    ],
)
def test_schema_and_model_agree_on_explicit_typing_scopes(schema_name, definition):
    """All schema copies reject wildcard activity and accept concrete mapping forms."""
    import json
    from pathlib import Path

    from jsonschema import Draft202012Validator

    schema = json.loads(
        (Path(__file__).parents[1] / "docs/schemas" / schema_name).read_text()
    )
    if definition:
        schema = {"$ref": "#/$defs/" + definition, "$defs": schema["$defs"]}
    validator = Draft202012Validator(schema)
    data = dict(
        source_adapters=["source"], dest_adapters=["target"], forward_typing=True
    )
    if definition != "RouteEntry":
        data["route_id"] = "activity"
    assert list(validator.iter_errors(data))
    assert not list(
        validator.iter_errors({**data, "source_channel": "a", "dest_channel": "b"})
    )
    assert not list(
        validator.iter_errors({**data, "source_room": "a", "dest_room": "b"})
    )
    assert not list(
        validator.iter_errors({**data, "context_map": {"a": {"dest_context": "b"}}})
    )
    assert list(
        validator.iter_errors({**data, "source_channel": "a", "dest_channel": None})
    )
    assert list(
        validator.iter_errors(
            {**data, "context_map": {"a": {"dest_destination": {"kind": "channel"}}}}
        )
    )


def test_environment_overrides_preserve_and_explicitly_disable_typing(monkeypatch):
    """Editing a route's enabled state cannot silently discard or enable activity."""
    from medre.config.env import apply_env_overrides
    from medre.config.model import RuntimeConfig
    from medre.config.routes import RouteConfigSet

    grant = RouteConfig.from_dict(
        "activity",
        dict(
            source_adapters=["source"],
            dest_adapters=["target"],
            source_channel="a",
            dest_channel="b",
            forward_typing=True,
        ),
    )
    original = RuntimeConfig(routes=RouteConfigSet((grant,)))
    monkeypatch.setenv("MEDRE_ROUTE__ACTIVITY__ENABLED", "false")
    updated = apply_env_overrides(original).routes.routes[0]
    assert not updated.enabled and updated.forward_typing
    monkeypatch.setenv("MEDRE_ROUTE__ACTIVITY__FORWARD_TYPING", "false")
    updated = apply_env_overrides(original).routes.routes[0]
    assert not updated.enabled and not updated.forward_typing


def test_environment_overrides_create_typing_only_grant(monkeypatch):
    """TYPING_ONLY env fields create a same-adapter content-free grant."""
    from medre.config.env import apply_env_overrides
    from medre.config.model import RuntimeConfig
    from medre.config.routes import RouteConfigSet

    monkeypatch.setenv("MEDRE_ROUTE__TYPING_BRIDGE__SOURCE_ADAPTERS", "medre")
    monkeypatch.setenv("MEDRE_ROUTE__TYPING_BRIDGE__DEST_ADAPTERS", "medre")
    monkeypatch.setenv("MEDRE_ROUTE__TYPING_BRIDGE__SOURCE_CHANNEL", "room-a")
    monkeypatch.setenv("MEDRE_ROUTE__TYPING_BRIDGE__DEST_CHANNEL", "room-b")
    monkeypatch.setenv("MEDRE_ROUTE__TYPING_BRIDGE__FORWARD_TYPING", "true")
    monkeypatch.setenv("MEDRE_ROUTE__TYPING_BRIDGE__TYPING_ONLY", "true")

    route = apply_env_overrides(RuntimeConfig(routes=RouteConfigSet())).routes.routes[0]

    assert route.route_id == "typing-bridge"
    assert route.source_adapters == ("medre",)
    assert route.dest_adapters == ("medre",)
    assert route.source_channel == "room-a"
    assert route.dest_channel == "room-b"
    assert route.forward_typing is True
    assert route.typing_only is True


def test_environment_overrides_preserve_typing_only_grant(monkeypatch):
    """An unrelated env override preserves a configured typing-only route."""
    from medre.config.env import apply_env_overrides
    from medre.config.model import RuntimeConfig
    from medre.config.routes import RouteConfigSet

    grant = RouteConfig.from_dict(
        "typing-bridge",
        dict(
            source_adapters=["medre"],
            dest_adapters=["medre"],
            source_channel="room-a",
            dest_channel="room-b",
            forward_typing=True,
            typing_only=True,
        ),
    )
    original = RuntimeConfig(routes=RouteConfigSet((grant,)))
    monkeypatch.setenv("MEDRE_ROUTE__TYPING_BRIDGE__PRIORITY", "7")

    updated = apply_env_overrides(original).routes.routes[0]

    assert updated.priority == 7
    assert updated.forward_typing is True
    assert updated.typing_only is True


async def test_stopped_typing_relay_cannot_reuse_closed_native_sessions():
    """A second runtime gets fresh lifecycle ownership and empty transient state."""
    relay = TypingRelay(Router([route()]), {"source": Port(), "target": Port()})
    relay.start(frozenset({"source", "target"}))
    await relay.stop()
    with pytest.raises(RuntimeError, match="fresh runtime"):
        relay.start(frozenset({"source", "target"}))


async def test_native_replacement_list_releases_omitted_actors_without_adapter_cache():
    """Matrix-style complete room state coexists with actor-scoped stop updates."""
    from medre.core.contracts.typing import TypingSnapshot

    target = Port()
    relay = TypingRelay(Router([route()]), {"source": Port(), "target": target})
    relay.start(frozenset({"source", "target"}))
    publish = relay.publisher("source")
    try:
        assert await publish(TypingSnapshot("room-a", ("alice", "bob")))
        assert await wait_until(lambda: bool(target.updates))
        assert await publish(TypingSnapshot("room-a", ("bob",)))
        assert await publish(activity("alice", False))
        assert target.updates[-1].typing
        assert await publish(TypingSnapshot("room-a", ()))
        assert await wait_until(lambda: not target.updates[-1].typing)
    finally:
        await relay.stop()


async def test_obsolete_clear_cannot_promote_an_untracked_positive():
    """Renewal while a clear waits must go through a tracked poll before sending."""
    from medre.core.contracts.typing import TypingTarget, TypingUpdate

    source, target = Port(), Port()
    relay = TypingRelay(Router([route()]), {"source": source, "target": target})
    destination = TypingTarget("target", "room-b")
    relay._pool.observe("source", activity(), (destination,))
    relay._pool.poll()
    relay._pool.observe("source", activity(typing=False), ())
    (clear,) = relay._pool.poll()
    assert clear == TypingUpdate(destination, 0)
    relay._pool.observe("source", activity(), (destination,))
    await relay._send(clear)
    assert target.updates == []
    (positive,) = relay._pool.poll()
    await relay._send(positive)
    assert target.updates[-1].typing
    await relay.stop()
    assert not target.updates[-1].typing


def _same_adapter_config():
    """The operator-authorized room-to-room grant on one adapter."""
    return RouteConfig.from_dict(
        "typing_bridge",
        dict(
            source_adapters=["medre"],
            dest_adapters=["medre"],
            source_room="room-a",
            dest_channel="room-b",
            directionality="bidirectional",
            forward_typing=True,
            typing_only=True,
        ),
    )


def _same_adapter_legs():
    """Expand the operator-authorized room-to-room grant on one adapter."""
    return expand_route_config(_same_adapter_config())


class _ContentEvent:
    """Minimal canonical-event shape the router matcher reads."""

    def __init__(self, adapter, kind="message.created", channel=None):
        self.source_adapter = adapter
        self.event_kind = kind
        self.source_channel_id = channel


def test_same_adapter_typing_only_grant_is_content_inert():
    """The exempted self-route carries typing only and matches no canonical event."""
    legs = _same_adapter_legs()
    assert len(legs) == 2
    assert all(leg.route.forward_typing and leg.route.typing_only for leg in legs)
    router = Router([leg.route for leg in legs])
    assert router.match(_ContentEvent("medre", channel="room-a")) == []
    assert router.match(_ContentEvent("medre", channel="room-b")) == []
    forward_ids = [leg.route.id for leg in legs if leg.route.source.channel == "room-a"]
    assert router.typing_routes("medre", "room-a") and all(
        grant.id in forward_ids for grant in router.typing_routes("medre", "room-a")
    )
    assert router.typing_routes("medre", "room-b")


async def test_bidirectional_same_adapter_pair_targets_only_the_other_room():
    """A signal from either room reaches exactly the opposite room, never itself.

    Each direction runs on its own relay and port, so one leg's emissions
    cannot hide inside the other's: every update each isolated relay emits
    must target exactly the opposite room, and shutdown must leave that
    room's final observed state at typing=False.
    """
    legs = _same_adapter_legs()
    for source_room, target_room, leg in (
        ("room-a", "room-b", legs[0]),
        ("room-b", "room-a", legs[1]),
    ):
        port = Port()
        relay = TypingRelay(Router([leg.route]), {"medre": port})
        relay.start(frozenset({"medre"}))
        try:
            assert await relay.publisher("medre")(
                TypingActivity(source_room, "alice", True)
            )
            assert await wait_until(
                lambda port=port, target_room=target_room: any(
                    update.typing and update.target.channel_id == target_room
                    for update in port.updates
                )
            )
            assert all(
                update.target.channel_id == target_room for update in port.updates
            )
        finally:
            await relay.stop()
        assert port.updates
        assert not port.updates[-1].typing


async def test_shutdown_sends_the_final_stop_to_every_active_room():
    """With two rooms active, each room's final update is its stop."""
    port = Port()
    relay = TypingRelay(
        Router([leg.route for leg in _same_adapter_legs()]), {"medre": port}
    )
    relay.start(frozenset({"medre"}))
    try:
        assert await relay.publisher("medre")(TypingActivity("room-a", "alice", True))
        assert await wait_until(
            lambda: any(
                u.typing and u.target.channel_id == "room-b" for u in port.updates
            )
        )
        assert await relay.publisher("medre")(TypingActivity("room-b", "bob", True))
        assert await wait_until(
            lambda: any(
                u.typing and u.target.channel_id == "room-a" for u in port.updates
            )
        )
    finally:
        await relay.stop()
    for room in ("room-a", "room-b"):
        room_updates = [u for u in port.updates if u.target.channel_id == room]
        assert room_updates, f"shutdown never cleared {room}"
        assert not room_updates[-1].typing


def test_content_loop_diagnostics_skip_typing_only_routes():
    """The exempted self-route contributes no content-loop edge."""
    from medre.runtime.route_engine import check_route_loops

    legs = _same_adapter_legs()
    assert check_route_loops([leg.route for leg in legs]) == []


def test_runtime_route_builder_registers_the_same_adapter_typing_grant():
    """The expansion boundary carries the admitted self-route to registration.

    ``expand_route_configs`` performs no overlap rejection: both legs keep
    ``typing_only`` through ``build_runtime_routes``, and the exclusive-overlap
    and content-loop diagnostics stay silent for the content-free form —
    the route the parser admits at its only exemption reaches runtime
    registration intact.
    """
    from medre.config.routes import RouteConfigSet
    from medre.core.routing.router import find_route_conflicts
    from medre.runtime.route_engine import build_runtime_routes, check_route_loops

    runtime = build_runtime_routes(RouteConfigSet(routes=(_same_adapter_config(),)))
    assert [route.id for route in runtime] == [
        "typing_bridge",
        "typing_bridge__rev_0",
    ]
    assert all(route.typing_only for route in runtime)
    assert find_route_conflicts(runtime) == []
    assert check_route_loops(runtime) == []
