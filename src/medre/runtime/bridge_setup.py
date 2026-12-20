"""Author a bridge using production configuration validation and route expansion.

Native fields remain provider-owned. The draft retains the input document's
values and path placeholders; environment overrides affect validation/preview
but are never serialized back into it. No adapters or SDKs are instantiated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from medre.adapter_registry import get_adapter_spec
from medre.config._yaml import dump_yaml_config, parse_yaml_config
from medre.config.env import apply_env_overrides
from medre.config.errors import ConfigValidationError
from medre.config.loader import parse_runtime_config
from medre.config.model import RuntimeConfig
from medre.config.paths import MedrePaths
from medre.config.routes import RouteConfig, RouteDirectionality
from medre.core.events.kinds import EventKind
from medre.runtime.adapter_preparation import prepare_adapter_config
from medre.runtime.route_engine import build_runtime_routes
from medre.runtime.route_plan import RoutePlan, RoutePlanLeg, build_route_plan

_TEXT_EVENT_KINDS = (EventKind.MESSAGE_CREATED, EventKind.MESSAGE_TEXT)

#: Route-ID suffix of the ``source_to_dest`` group built from
#: ``one_way_contexts``.
ONE_WAY_ROUTE_SUFFIX = "_oneway"

#: Route-ID suffix of the ``dest_to_source`` group built from
#: ``reverse_only_contexts``.
REVERSE_ONLY_ROUTE_SUFFIX = "_reverse"


@dataclass(frozen=True)
class _DirectionGroup:
    """One route a bridge draft writes, grouped by mapping direction."""

    route_id: str
    directionality: RouteDirectionality
    contexts: tuple[tuple[str, str], ...]


def _direction_groups(request: BridgeRequest) -> list[_DirectionGroup]:
    """Group a request's mappings by direction, main group first.

    Raises
    ------
    ConfigValidationError
        If a derived group repeats the selected directionality (its
        mappings already flow that way and belong in ``contexts``) or if
        the same normalized mapping appears in two groups.
    """
    main = request.directionality
    groups = [_DirectionGroup(request.route_id, main, request.contexts)]
    derived = (
        (
            "--map-one-way",
            ONE_WAY_ROUTE_SUFFIX,
            RouteDirectionality.SOURCE_TO_DEST,
            request.one_way_contexts,
        ),
        (
            "--map-reverse-only",
            REVERSE_ONLY_ROUTE_SUFFIX,
            RouteDirectionality.DEST_TO_SOURCE,
            request.reverse_only_contexts,
        ),
    )
    for flag, suffix, directionality, contexts in derived:
        if not contexts:
            continue
        if directionality is main:
            raise ConfigValidationError(
                f"{flag} mappings already flow in the selected direction "
                f"{main.value}; pass them with --map"
            )
        groups.append(
            _DirectionGroup(f"{request.route_id}{suffix}", directionality, contexts)
        )
    seen: dict[tuple[str, str], str] = {}
    for group in groups:
        for source, dest in group.contexts:
            normalized = (
                source.strip() if isinstance(source, str) else source,
                dest.strip() if isinstance(dest, str) else dest,
            )
            owner = seen.get(normalized)
            if owner is not None:
                raise ConfigValidationError(
                    f"Mapping {normalized[0]!r} -> {normalized[1]!r} appears in "
                    f"more than one direction group ({owner!r} and "
                    f"{group.route_id!r})"
                )
            seen[normalized] = group.route_id
    return groups


def _group_context_map(
    contexts: tuple[tuple[str, str], ...],
) -> dict[str, dict[str, str]]:
    """Build one direction group's ``context_map`` for the YAML draft.

    Raises
    ------
    ConfigValidationError
        If a pair is empty or whitespace-padded, or if the group repeats
        a source context (the loader keys the map by source).
    """
    context_map: dict[str, dict[str, str]] = {}
    for source, dest in contexts:
        if not all(
            isinstance(value, str) and value.strip() for value in (source, dest)
        ):
            raise ConfigValidationError("Contexts must be non-empty strings")
        if source in context_map:
            raise ConfigValidationError(f"Duplicate source context {source!r}")
        context_map[source] = {"dest_context": dest}
    return context_map


def bridge_route_ids(request: BridgeRequest) -> list[str]:
    """Return every route ID a draft of *request* writes, main group first."""
    return [group.route_id for group in _direction_groups(request)]


@dataclass(frozen=True)
class BridgeRequest:
    """A bounded conversation bridge between two configured adapter instances.

    ``contexts`` carries the mappings that follow the selected
    ``directionality`` under the main ``route_id``.  ``one_way_contexts``
    and ``reverse_only_contexts`` carry per-channel overrides that always
    flow one way within the selected pair regardless of that
    directionality; each non-empty group is written as an additional
    ordinary route whose ID is derived from ``route_id``.
    """

    source_adapter: str
    dest_adapter: str
    contexts: tuple[tuple[str, str], ...]
    directionality: RouteDirectionality = RouteDirectionality.BIDIRECTIONAL
    route_id: str = "bridge"
    source_origin_label: str | None = None
    dest_origin_label: str | None = None
    replace_route: bool = False
    one_way_contexts: tuple[tuple[str, str], ...] = ()
    reverse_only_contexts: tuple[tuple[str, str], ...] = ()
    replace_derived_routes: bool = False


@dataclass(frozen=True)
class BridgeDraft:
    """Validated YAML and the effective offline plan for the entire document."""

    yaml: str
    plan: RoutePlan


def precheck_bridge(
    config: RuntimeConfig, request: BridgeRequest, *, require_contexts: bool = True
) -> None:
    """Reject request preconditions that re-entered contexts cannot repair.

    Checks that both endpoints exist and are enabled, that the endpoints
    differ, that each route ID the draft would write is unused (or exists
    for explicit replacement of the main route or a derived mapping group),
    that every direction group's context map is buildable and satisfies
    the loader's route-level invariants, and that at least one context
    mapping is supplied when *require_contexts* is true. Importable and
    callable without running the full draft. :func:`draft_bridge` calls it
    before the per-pair checks so callers can reject structural mistakes
    before collecting contexts.
    """
    inventory = {aid: rtc for _, aid, rtc in config.adapters.all_configs()}
    for endpoint in (request.source_adapter, request.dest_adapter):
        if endpoint not in inventory:
            raise ConfigValidationError(f"Unknown adapter instance {endpoint!r}")
        if not inventory[endpoint].enabled:
            raise ConfigValidationError(f"Adapter instance {endpoint!r} is disabled")
    if request.source_adapter == request.dest_adapter:
        raise ConfigValidationError("Choose two different adapter instances")
    existing = request.route_id in {route.route_id for route in config.routes.routes}
    if existing and not request.replace_route:
        raise ConfigValidationError(f"Route {request.route_id!r} already exists")
    if request.replace_route and not existing:
        raise ConfigValidationError(
            f"Cannot replace missing route {request.route_id!r}"
        )
    if request.replace_derived_routes and not request.replace_route:
        raise ConfigValidationError("--replace-derived-routes requires --replace-route")
    route_ids = {route.route_id for route in config.routes.routes}
    groups = _direction_groups(request)
    for index, group in enumerate(groups):
        if (
            index > 0
            and group.route_id in route_ids
            and not request.replace_derived_routes
        ):
            raise ConfigValidationError(
                f"Route {group.route_id!r} already exists; use "
                "--replace-derived-routes to replace it explicitly"
            )
        data: dict[str, Any] = {
            "source_adapters": [request.source_adapter],
            "dest_adapters": [request.dest_adapter],
            "directionality": group.directionality.value,
        }
        context_map = _group_context_map(group.contexts)
        if context_map:
            # Route-level validation of the map the draft will write. A
            # defect inside a fixed group cannot be repaired by re-entering
            # main pairs, so it must surface before any prompt collects them.
            data["context_map"] = context_map
        RouteConfig.from_dict(group.route_id, data)
    if require_contexts and not request.contexts:
        raise ConfigValidationError("At least one explicit context mapping is required")


def _checked_plan(config: RuntimeConfig, paths: MedrePaths) -> RoutePlan:
    """Validate complete configuration before classifying request failures."""
    reference_errors = config.routes.adapter_reference_errors(
        {aid for _, aid, _ in config.adapters.all_configs()}
    )
    if reference_errors:
        raise ConfigValidationError(
            "Cannot create bridge: " + "; ".join(reference_errors)
        )
    plan = build_route_plan(config)
    errors = [
        f"{entry.route_id}: {entry.error}" for entry in plan.routes if entry.error
    ]
    errors.extend(
        f"Exclusive routes {conflict.route_a_id!r} and {conflict.route_b_id!r} overlap"
        for conflict in plan.conflicts
    )
    if errors:
        raise ConfigValidationError("Cannot create bridge: " + "; ".join(errors))
    runtime_routes = tuple(build_runtime_routes(config.routes))
    for transport, adapter_id, rtc in config.adapters.all_configs():
        if not rtc.enabled or rtc.config is None:
            continue
        spec = get_adapter_spec(transport)
        if spec is not None:
            # Keep native restrictions in the provider's pure startup hook.
            # Derived values are deliberately not serialized into the draft.
            prepare_adapter_config(
                spec, adapter_id, rtc.config, paths=paths, routes=runtime_routes
            )
    return plan


class BridgeAuthoring:
    """Validate a template once, then try bounded bridges without losing answers.

    Construction rejects errors in existing routes and provider settings. A
    subsequent draft failure can therefore be corrected in the new request.
    The raw template is retained separately from effective environment values.
    """

    def __init__(self, config_yaml: str, *, paths: MedrePaths) -> None:
        self._paths = paths
        self._document = parse_yaml_config(config_yaml)
        self.config = apply_env_overrides(
            parse_runtime_config(self._document, paths), paths
        )
        _checked_plan(self.config, paths)

    def precheck(
        self, request: BridgeRequest, *, require_contexts: bool = True
    ) -> dict[str, dict[str, Any]]:
        """Validate template-specific replacement constraints before prompting.

        Returns the raw document sections of the routes this draft will
        replace, keyed by route ID.  The main route must exist when
        ``replace_route`` is set. Existing derived groups require
        ``replace_derived_routes`` as well.
        """
        precheck_bridge(self.config, request, require_contexts=require_contexts)
        originals: dict[str, dict[str, Any]] = {}
        if request.replace_route:
            routes = self._document.get("routes") or {}
            # Do not flatten arbitrary route policy, structured destinations,
            # retry settings or operator extensions into a text-only bridge.
            accepted = {
                "source_adapters",
                "dest_adapters",
                "directionality",
                "context_map",
                "policy",
                "source_origin_label",
                "dest_origin_label",
            }
            for group in _direction_groups(request):
                original = routes.get(group.route_id)
                if original is None:
                    continue
                if (
                    not isinstance(original, dict)
                    or set(original) - accepted
                    or not isinstance(original.get("context_map"), dict)
                    or any(
                        not isinstance(entry, dict) or set(entry) != {"dest_context"}
                        for entry in original.get("context_map", {}).values()
                    )
                    or original.get("policy")
                    != {"allowed_event_types": list(_TEXT_EVENT_KINDS)}
                ):
                    raise ConfigValidationError(
                        f"Route {group.route_id!r} is not a simple guided text "
                        "bridge; edit its advanced settings manually"
                    )
                if original.get("source_adapters") != [
                    request.source_adapter
                ] or original.get("dest_adapters") != [request.dest_adapter]:
                    raise ConfigValidationError(
                        "Cannot change the endpoints of a guided route in place; "
                        "create a new route instead"
                    )
                originals[group.route_id] = original

        return originals

    def draft(self, request: BridgeRequest) -> BridgeDraft:
        """Return complete validated YAML and its plan, preserving the template.

        The mappings are grouped by direction (:func:`_direction_groups`);
        the main group keeps ``route_id`` and the selected directionality,
        and every additional group is written as an ordinary route with
        the same endpoints, policy, and origin labels.
        """
        document = dict(self._document)
        paths = self._paths
        originals = self.precheck(request)

        written_routes: dict[str, dict[str, Any]] = {}
        for group in _direction_groups(request):
            context_map = _group_context_map(group.contexts)
            route = {
                "source_adapters": [request.source_adapter],
                "dest_adapters": [request.dest_adapter],
                "directionality": group.directionality.value,
                "context_map": context_map,
                "policy": {"allowed_event_types": list(_TEXT_EVENT_KINDS)},
            }
            for field in ("source_origin_label", "dest_origin_label"):
                value = getattr(request, field)
                original = originals.get(group.route_id)
                if original is None and group.route_id != request.route_id:
                    # A group this replacement creates has no original of its
                    # own; omitted labels keep the main route's attribution
                    # instead of silently dropping it for the derived group.
                    original = originals.get(request.route_id)
                if value is None and request.replace_route:
                    # Omission means "keep" when editing, not "erase attribution".
                    value = original.get(field) if original is not None else None
                if value is not None:
                    route[field] = value
            written_routes[group.route_id] = route
        document["routes"] = {**(document.get("routes") or {}), **written_routes}
        text = dump_yaml_config(document)
        effective = apply_env_overrides(
            parse_runtime_config(parse_yaml_config(text), paths), paths
        )
        plan = _checked_plan(effective, paths)
        entries = {entry.route_id: entry for entry in plan.routes}
        written_ids = set(written_routes)
        for route_id in written_ids:
            entry = entries[route_id]
            if not entry.enabled or not entry.legs:
                raise ConfigValidationError("The new bridge has no active route legs")
        policies = {route.route_id: route.policy for route in effective.routes.routes}
        typing_only_routes = {
            route.route_id for route in effective.routes.routes if route.typing_only
        }
        new_addresses = {
            _leg_address(leg, wildcard_source=wildcard, wildcard_dest=wildcard_dest)
            for route_id in written_ids
            for leg in entries[route_id].legs
            for wildcard in (False, True)
            for wildcard_dest in (False, True)
        }
        for existing in plan.routes:
            if not existing.enabled or existing.route_id in written_ids:
                continue
            if existing.route_id in typing_only_routes:
                continue
            policy = policies[existing.route_id]
            if (
                policy
                and policy.allowed_event_types
                and not any(
                    kind in policy.allowed_event_types for kind in _TEXT_EVENT_KINDS
                )
            ):
                continue
            if any(_leg_address(old) in new_addresses for old in existing.legs):
                raise ConfigValidationError(
                    f"Route {existing.route_id!r} already connects a selected context pair. "
                    "Edit that route instead of creating a parallel text bridge."
                )
        return BridgeDraft(text, plan)


def draft_bridge(
    config_yaml: str, request: BridgeRequest, *, paths: MedrePaths
) -> BridgeDraft:
    """Author one bridge through the same session used by the interactive CLI."""
    return BridgeAuthoring(config_yaml, paths=paths).draft(request)


def _leg_address(
    leg: RoutePlanLeg, *, wildcard_source: bool = False, wildcard_dest: bool = False
) -> tuple[str | None, ...]:
    """Compare targets and source domains without interpreting native addresses."""
    return (
        leg.source_adapter_id,
        None if wildcard_source else leg.source_channel,
        leg.dest_adapter_id,
        None if wildcard_dest else leg.dest_channel,
        leg.dest_destination_kind,
        leg.dest_destination_hash,
        leg.dest_destination_name,
    )
