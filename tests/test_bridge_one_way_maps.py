"""One-way and reverse-only mapping groups in the guided bridge builder.

The builder keeps ``--map SOURCE DEST`` under the selected direction and
emits each additional direction group as an ordinary route the loader
already accepts: one-way pairs become a separate ``source_to_dest`` route
whose ID is derived from the main route ID, reverse-only pairs become a
separate ``dest_to_source`` route. These tests pin the generated YAML,
the validation refusals, the preserved route identities, and the offline
plan reported by ``config check`` and ``routes plan``.
"""

import io
import json
from dataclasses import replace

import pytest

from medre.config._yaml import dump_yaml_config, parse_yaml_config
from medre.config.errors import ConfigValidationError
from medre.config.paths import resolve
from medre.config.routes import RouteDirectionality
from medre.runtime.bridge_setup import BridgeAuthoring, BridgeRequest, draft_bridge
from tests.helpers.bridge_setup import CONFIG, install_provider
from tests.helpers.cli import _run_cli_raw

MAIN_CONTEXTS = (("room α", "topic=0"), ("other room", "topic=1"))
ONE_WAY_CONTEXTS = (("announce room", "topic=2"),)
REVERSE_ONLY_CONTEXTS = (("watch channel", "topic=3"),)


@pytest.fixture(autouse=True)
def provider(monkeypatch, tmp_path):
    install_provider(monkeypatch)
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "private-state"))
    monkeypatch.setattr("sys.stdin", io.StringIO())


def request(**kwargs):
    return replace(BridgeRequest("left", "right", MAIN_CONTEXTS), **kwargs)


def routes_of(yaml_text):
    return parse_yaml_config(yaml_text)["routes"]


def plan_entry(plan, route_id):
    return next(entry for entry in plan.routes if entry.route_id == route_id)


def leg_ids(plan, route_id, context=None):
    return [
        leg.expanded_route_id
        for leg in plan_entry(plan, route_id).legs
        if context is None or leg.mapping_source_context == context
    ]


def test_one_way_mapping_emits_a_second_source_to_dest_route():
    draft = draft_bridge(
        CONFIG, request(one_way_contexts=ONE_WAY_CONTEXTS), paths=resolve()
    )
    routes = routes_of(draft.yaml)
    assert set(routes) == {"bridge", "bridge_oneway"}
    assert routes["bridge"]["directionality"] == "bidirectional"
    assert routes["bridge"]["context_map"] == {
        "room α": {"dest_context": "topic=0"},
        "other room": {"dest_context": "topic=1"},
    }
    assert routes["bridge_oneway"]["directionality"] == "source_to_dest"
    assert routes["bridge_oneway"]["context_map"] == {
        "announce room": {"dest_context": "topic=2"}
    }
    assert routes["bridge_oneway"]["source_adapters"] == ["left"]
    assert routes["bridge_oneway"]["dest_adapters"] == ["right"]
    assert draft.plan.total_legs == 5
    oneway = [
        (leg.source_adapter_id, leg.direction)
        for leg in plan_entry(draft.plan, "bridge_oneway").legs
    ]
    assert oneway == [("left", "source_to_dest")]


def test_reverse_only_mapping_emits_a_dest_to_source_route():
    draft = draft_bridge(
        CONFIG, request(reverse_only_contexts=REVERSE_ONLY_CONTEXTS), paths=resolve()
    )
    routes = routes_of(draft.yaml)
    assert set(routes) == {"bridge", "bridge_reverse"}
    assert routes["bridge_reverse"]["directionality"] == "dest_to_source"
    assert routes["bridge_reverse"]["context_map"] == {
        "watch channel": {"dest_context": "topic=3"}
    }
    assert draft.plan.total_legs == 5
    reverse = [
        (leg.source_adapter_id, leg.direction)
        for leg in plan_entry(draft.plan, "bridge_reverse").legs
    ]
    assert reverse == [("right", "dest_to_source")]


@pytest.mark.parametrize(
    ("kwargs", "flag"),
    [
        ({"one_way_contexts": (("room α", "topic=0"),)}, "--map-one-way"),
        ({"reverse_only_contexts": (("room α", "topic=0"),)}, "--map-reverse-only"),
    ],
)
def test_duplicate_mapping_across_groups_is_rejected(kwargs, flag):
    assert flag  # the pair repeats verbatim in --map and the named flag
    with pytest.raises(ConfigValidationError, match="more than one direction group"):
        draft_bridge(CONFIG, request(**kwargs), paths=resolve())


@pytest.mark.parametrize(
    ("direction", "kwargs"),
    [
        (
            RouteDirectionality.SOURCE_TO_DEST,
            {"one_way_contexts": ONE_WAY_CONTEXTS},
        ),
        (
            RouteDirectionality.DEST_TO_SOURCE,
            {"reverse_only_contexts": REVERSE_ONLY_CONTEXTS},
        ),
    ],
)
def test_group_redundant_with_selected_direction_is_rejected(direction, kwargs):
    with pytest.raises(ConfigValidationError, match="already flow"):
        draft_bridge(
            CONFIG, request(directionality=direction, **kwargs), paths=resolve()
        )


def test_fixed_group_duplicate_source_is_rejected_before_prompting():
    """A fixed group that cannot draft must surface before any context prompt.

    Re-entering main pairs cannot repair the ``--map-one-way`` flags, so
    the structural precheck refuses the request instead of leaving the
    interactive loop rejecting every entered pair.
    """
    authoring = BridgeAuthoring(CONFIG, paths=resolve())
    with pytest.raises(ConfigValidationError, match="Duplicate source context"):
        authoring.precheck(
            request(
                contexts=(),
                one_way_contexts=(
                    ("announce room", "topic=2"),
                    ("announce room", "topic=3"),
                ),
            ),
            require_contexts=False,
        )


def test_replacement_inherits_main_route_labels_for_a_derived_group_it_creates():
    first = draft_bridge(
        CONFIG,
        request(source_origin_label="Chat A name", dest_origin_label="Chat B name"),
        paths=resolve(),
    )
    after = draft_bridge(
        first.yaml,
        request(
            contexts=(("room α", "topic=0"),),
            one_way_contexts=(("other room", "topic=1"),),
            replace_route=True,
        ),
        paths=resolve(),
    )
    routes = routes_of(after.yaml)
    assert routes["bridge"]["source_origin_label"] == "Chat A name"
    assert routes["bridge_oneway"]["source_origin_label"] == "Chat A name"
    assert routes["bridge_oneway"]["dest_origin_label"] == "Chat B name"
    oneway_legs = plan_entry(after.plan, "bridge_oneway").legs
    assert oneway_legs[0].source_origin_label == "Chat A name"
    assert oneway_legs[0].source_origin_label_source == "route"


def test_replacement_keeps_each_existing_group_labels():
    first = draft_bridge(
        CONFIG, request(one_way_contexts=ONE_WAY_CONTEXTS), paths=resolve()
    )
    data = parse_yaml_config(first.yaml)
    data["routes"]["bridge"]["source_origin_label"] = "Main name"
    data["routes"]["bridge_oneway"]["source_origin_label"] = "Announce name"
    after = draft_bridge(
        dump_yaml_config(data),
        request(
            contexts=MAIN_CONTEXTS,
            one_way_contexts=ONE_WAY_CONTEXTS,
            replace_route=True,
            replace_derived_routes=True,
        ),
        paths=resolve(),
    )
    routes = routes_of(after.yaml)
    assert routes["bridge"]["source_origin_label"] == "Main name"
    assert routes["bridge_oneway"]["source_origin_label"] == "Announce name"


def test_policy_and_labels_carry_into_both_groups():
    draft = draft_bridge(
        CONFIG,
        request(
            one_way_contexts=ONE_WAY_CONTEXTS,
            source_origin_label="Chat A name",
            dest_origin_label="Chat B name",
        ),
        paths=resolve(),
    )
    routes = routes_of(draft.yaml)
    expected_policy = {"allowed_event_types": ["message.created", "message.text"]}
    assert routes["bridge"]["policy"] == expected_policy
    assert routes["bridge_oneway"]["policy"] == expected_policy
    assert routes["bridge"]["source_origin_label"] == "Chat A name"
    assert routes["bridge_oneway"]["source_origin_label"] == "Chat A name"
    assert routes["bridge"]["dest_origin_label"] == "Chat B name"
    assert routes["bridge_oneway"]["dest_origin_label"] == "Chat B name"
    oneway_legs = plan_entry(draft.plan, "bridge_oneway").legs
    assert oneway_legs[0].source_origin_label == "Chat A name"
    assert oneway_legs[0].source_origin_label_source == "route"


def test_bidirectional_route_id_and_leg_ids_survive_adding_a_one_way_mapping():
    before = draft_bridge(CONFIG, request(), paths=resolve())
    kept = leg_ids(before.plan, "bridge", "room α")
    assert len(kept) == 2  # forward and reverse legs of the unmoved mapping
    moved = leg_ids(before.plan, "bridge", "other room")
    assert len(moved) == 2
    moved_forward = next(leg_id for leg_id in moved if leg_id.endswith("__fwd"))
    moved_reverse = next(leg_id for leg_id in moved if leg_id.endswith("__rev"))
    after = draft_bridge(
        before.yaml,
        request(
            contexts=(("room α", "topic=0"),),
            one_way_contexts=(("other room", "topic=1"),),
            replace_route=True,
        ),
        paths=resolve(),
    )
    routes = routes_of(after.yaml)
    assert set(routes) == {"bridge", "bridge_oneway"}
    assert routes["bridge"]["directionality"] == "bidirectional"
    assert routes["bridge"]["context_map"] == {"room α": {"dest_context": "topic=0"}}
    assert routes["bridge_oneway"]["context_map"] == {
        "other room": {"dest_context": "topic=1"}
    }
    assert leg_ids(after.plan, "bridge") == kept
    assert leg_ids(after.plan, "bridge_oneway") == [
        moved_forward.replace("bridge__map", "bridge_oneway__map", 1)
    ]
    assert moved_reverse not in leg_ids(after.plan, "bridge")
    assert moved_reverse not in leg_ids(after.plan, "bridge_oneway")


def test_existing_derived_route_id_requires_replacement():
    draft = draft_bridge(
        CONFIG, request(one_way_contexts=ONE_WAY_CONTEXTS), paths=resolve()
    )
    data = parse_yaml_config(draft.yaml)
    del data["routes"]["bridge"]
    without_main = dump_yaml_config(data)
    with pytest.raises(ConfigValidationError, match="'bridge_oneway' already exists"):
        draft_bridge(
            without_main, request(one_way_contexts=ONE_WAY_CONTEXTS), paths=resolve()
        )


def test_replace_refreshes_both_groups_with_changed_maps():
    first = draft_bridge(
        CONFIG,
        request(one_way_contexts=(("stale room", "topic=9"),)),
        paths=resolve(),
    )
    with pytest.raises(ConfigValidationError, match="--replace-derived-routes"):
        draft_bridge(
            first.yaml,
            request(one_way_contexts=ONE_WAY_CONTEXTS, replace_route=True),
            paths=resolve(),
        )
    second = draft_bridge(
        first.yaml,
        request(
            contexts=(("room α", "topic=0"),),
            one_way_contexts=ONE_WAY_CONTEXTS,
            replace_route=True,
            replace_derived_routes=True,
        ),
        paths=resolve(),
    )
    routes = routes_of(second.yaml)
    assert routes["bridge"]["context_map"] == {"room α": {"dest_context": "topic=0"}}
    assert routes["bridge_oneway"]["context_map"] == {
        "announce room": {"dest_context": "topic=2"}
    }
    with pytest.raises(ConfigValidationError, match="already exists"):
        draft_bridge(
            second.yaml,
            request(
                contexts=(("room α", "topic=0"),),
                one_way_contexts=ONE_WAY_CONTEXTS,
            ),
            paths=resolve(),
        )


def test_cli_check_and_plan_show_grouped_directions(tmp_path):
    input_path = tmp_path / "input.yaml"
    input_path.write_text(CONFIG)
    output = tmp_path / "bridge.yaml"
    stdout, stderr, code = _run_cli_raw(
        "config",
        "bridge",
        "--config",
        str(input_path),
        "--output",
        str(output),
        "--source",
        "left",
        "--dest",
        "right",
        "--direction",
        "bidirectional",
        "--map",
        "room α",
        "topic=0",
        "--map-one-way",
        "announce room",
        "topic=2",
        "--json",
    )
    assert code == 0, stderr
    plan = json.loads(stdout)
    assert plan["total_legs"] == 3
    assert {entry["route_id"] for entry in plan["routes"]} == {
        "bridge",
        "bridge_oneway",
    }
    check_stdout, _, check_code = _run_cli_raw(
        "config", "check", "--config", str(output)
    )
    assert check_code == 0
    assert "Config valid" in check_stdout
    assert "2/2 route(s) active" in check_stdout
    assert "bridge_oneway: enabled" in check_stdout
    assert "--source_to_dest-->" in check_stdout
    plan_stdout, _, plan_code = _run_cli_raw("routes", "plan", "--config", str(output))
    assert plan_code == 0
    assert "bridge [bidirectional]" in plan_stdout
    assert "bridge_oneway [source_to_dest]" in plan_stdout
    assert "2 configured, 3 legs" in plan_stdout
    # Direction markers: the oneway route header plus its leg and the
    # bidirectional route's forward leg say source_to_dest; only the
    # bidirectional reverse leg says dest_to_source.
    assert plan_stdout.count("[source_to_dest]") == 3
    assert plan_stdout.count("[dest_to_source]") == 1


def test_cli_reverse_only_flag_plans_a_dest_to_source_group(tmp_path):
    input_path = tmp_path / "input.yaml"
    input_path.write_text(CONFIG)
    output = tmp_path / "bridge.yaml"
    stdout, stderr, code = _run_cli_raw(
        "config",
        "bridge",
        "--config",
        str(input_path),
        "--output",
        str(output),
        "--source",
        "left",
        "--dest",
        "right",
        "--direction",
        "bidirectional",
        "--map",
        "room α",
        "topic=0",
        "--map-reverse-only",
        "watch channel",
        "topic=3",
        "--json",
    )
    assert code == 0, stderr
    assert json.loads(stdout)["total_legs"] == 3
    plan_stdout, _, plan_code = _run_cli_raw("routes", "plan", "--config", str(output))
    assert plan_code == 0
    assert "bridge_reverse [dest_to_source]" in plan_stdout
    assert plan_stdout.count("[source_to_dest]") == 1
    assert plan_stdout.count("[dest_to_source]") == 3
