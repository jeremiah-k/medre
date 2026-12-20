"""Route data model definitions for the medre.

This module defines the data structures that describe how events flow from
sources to targets:

* :class:`RouteSource` – what events a route matches (adapter, kinds, channel).
* :class:`RouteDestination` – identity-based addressing for non-channel targets.
* :class:`RouteTarget` – where matched events should be delivered.
* :class:`Route` – a complete source-to-target mapping rule.

All value types are immutable (``frozen=True``) except :class:`Route`,
which is mutable to allow runtime enable/disable toggling.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from medre.core.events.metadata import FrozenDict
from medre.core.policies.route_policy import RoutePolicy

# ---------------------------------------------------------------------------
# Route source
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteSource:
    """Specification of what events a route matches.

    Each field acts as a filter.  A ``None`` value means "match any";
    an empty ``event_kinds`` tuple also means "match any event kind".

    Attributes
    ----------
    adapter:
        Name of the source adapter, or ``None`` to match events from any
        adapter.
    event_kinds:
        Tuple of event kind strings to match.  An empty tuple matches
        all event kinds.
    channel:
        Source channel / conversation ID, or ``None`` to match any
        channel.
    origin_label:
        Optional source-context human-readable label carried from the
        route configuration.  When set, this is the source-side
        origin label threaded into the rendering context so renderers
        can apply route-level precedence over the source adapter's
        ``origin_label``.  ``None`` means "unset".
    """

    adapter: str | None
    event_kinds: tuple[str, ...]
    channel: str | None
    origin_label: str | None = None


# ---------------------------------------------------------------------------
# Route destination
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteDestination:
    """Identity-based addressing for non-channel delivery targets.

    Used when the target is identified by a network address, hash, or
    name rather than a logical channel.

    Attributes
    ----------
    kind:
        The addressing scheme – e.g. ``"channel"``, ``"matrix_room"``,
        ``"lxmf_destination"``.
    destination_hash:
        Hash-based identifier for the destination, if applicable.
    destination_name:
        Human-readable name for the destination, if applicable.
    metadata:
        Arbitrary key-value metadata for adapter-specific addressing
        parameters.
    """

    kind: str
    destination_hash: str | None
    destination_name: str | None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Deep-freeze metadata so RouteDestination values are recursively
        # immutable: nested dicts become FrozenDict and lists become
        # tuples, while ``isinstance(metadata, dict)`` stays true for
        # readers and msgspec serialisation.  No JSON-safety or
        # reserved-key validation happens here — that contract belongs
        # to delivery metadata.
        object.__setattr__(self, "metadata", FrozenDict(self.metadata))


# ---------------------------------------------------------------------------
# Route target
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteTarget:
    """A single delivery destination for matched events.

    A target specifies *where* to send an event.  It can address a
    channel on a specific adapter, or use identity-based addressing via
    a :class:`RouteDestination`.

    Attributes
    ----------
    adapter:
        Name of the target adapter, or ``None`` for any adapter.
    channel:
        Logical channel name for channel-addressed adapters, or ``None``.
    destination:
        Identity-based destination, used when channel addressing does
        not apply.
    """

    adapter: str | None = None
    channel: str | None = None
    destination: RouteDestination | None = None


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------


@dataclass
class Route:
    """A complete source-to-target mapping rule.

    A route connects a :class:`RouteSource` filter to one or more
    :class:`RouteTarget` destinations.  The :class:`Router` evaluates
    all registered routes to determine where an event should be
    delivered.

    Attributes
    ----------
    id:
        Unique identifier for this route.
    source:
        The event filter that must match for this route to activate.
    targets:
        Ordered list of delivery targets for matched events.
    fanout_strategy:
        How events are distributed across targets.  Only ``"broadcast"``
        (deliver to all targets) is supported in Phase 1.
    ownership:
        Whether this route is ``"exclusive"`` (no other exclusive route
        may overlap) or ``"shared"`` (overlaps allowed).
    priority:
        Route matching/planning priority. Lower values are matched and planned first. Routes
        with equal priority are ordered by route ID for deterministic behavior.
    enabled:
        Whether this route is currently enabled.
    policy:
        Optional route-policy allowlist enforced during per-target
        delivery evaluation.
    forward_typing:
        Explicit typing grant resolved through :meth:`Router.typing_routes`.
    typing_only:
        Content-free typing grant: excluded from :meth:`Router.match`,
        exclusive-overlap conflict detection, and content loop
        diagnostics.  Expanded from a ``typing_only`` route config, which
        is the only form allowed to overlap source and destination
        adapters.
    """

    id: str
    source: RouteSource
    targets: list[RouteTarget]
    priority: int = 100
    fanout_strategy: str = "broadcast"
    ownership: str = "shared"
    enabled: bool = True
    policy: RoutePolicy | None = None
    forward_typing: bool = False
    typing_only: bool = False
