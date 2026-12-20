"""Tests for medre.config.routes: route model parsing, validation, ordering."""

from __future__ import annotations

from pathlib import Path

import pytest

from medre.config.errors import ConfigValidationError
from medre.config.loader import load_config
from medre.config.routes import (
    BridgePolicy,
    RouteConfig,
    RouteConfigSet,
    RouteDirectionality,
    RouteRetryConfig,
)

# ---------------------------------------------------------------------------
# BridgePolicy
# ---------------------------------------------------------------------------


class TestBridgePolicy:
    """BridgePolicy construction and defaults."""

    def test_defaults_all_empty_tuples(self) -> None:
        p = BridgePolicy()
        assert p.allowed_event_types == ()
        assert p.allowed_source_adapters == ()
        assert p.allowed_dest_adapters == ()
        assert p.room_allowlist == ()
        assert p.channel_allowlist == ()
        assert p.sender_allowlist == ()

    def test_from_dict_full(self) -> None:
        data = {
            "allowed_event_types": ["message", "reaction"],
            "allowed_source_adapters": ["main"],
            "allowed_dest_adapters": ["radio"],
            "room_allowlist": ["!room:example.com"],
            "channel_allowlist": ["1", "2"],
            "sender_allowlist": ["@alice:example.com"],
        }
        p = BridgePolicy.from_dict(data)
        assert p.allowed_event_types == ("message", "reaction")
        assert p.allowed_source_adapters == ("main",)
        assert p.allowed_dest_adapters == ("radio",)
        assert p.room_allowlist == ("!room:example.com",)
        assert p.channel_allowlist == ("1", "2")
        assert p.sender_allowlist == ("@alice:example.com",)

    def test_from_dict_empty(self) -> None:
        p = BridgePolicy.from_dict({})
        assert p == BridgePolicy()

    def test_frozen(self) -> None:
        p = BridgePolicy()
        with pytest.raises(AttributeError):
            p.allowed_event_types = ("message",)  # type: ignore[misc]

    def test_from_dict_partial(self) -> None:
        data = {"allowed_event_types": ["message"]}
        p = BridgePolicy.from_dict(data)
        assert p.allowed_event_types == ("message",)
        assert p.allowed_source_adapters == ()


# ---------------------------------------------------------------------------
# RouteConfig — valid construction
# ---------------------------------------------------------------------------


class TestRouteConfigValid:
    """RouteConfig construction from valid config data."""

    def test_minimal_route(self) -> None:
        data = {
            "source_adapters": ["main"],
            "dest_adapters": ["radio"],
        }
        r = RouteConfig.from_dict("test_route", data)
        assert r.route_id == "test_route"
        assert r.source_adapters == ("main",)
        assert r.dest_adapters == ("radio",)
        assert r.directionality == RouteDirectionality.SOURCE_TO_DEST
        assert r.priority == 100
        assert r.ownership == "shared"
        assert r.enabled is True
        assert r.source_channel is None
        assert r.dest_channel is None
        assert r.source_room is None
        assert r.dest_room is None
        assert r.policy is None
        assert r.source_origin_label is None
        assert r.dest_origin_label is None

    def test_full_route(self) -> None:
        data = {
            "source_adapters": ["main", "alt"],
            "dest_adapters": ["radio", "lxmf_local"],
            "directionality": "bidirectional",
            "enabled": False,
            "source_room": "!room_a:example.com",
            "dest_room": "!room_b:example.com",
            "policy": {
                "allowed_event_types": ["message"],
            },
        }
        r = RouteConfig.from_dict("full_route", data)
        assert r.route_id == "full_route"
        assert r.source_adapters == ("main", "alt")
        assert r.dest_adapters == ("radio", "lxmf_local")
        assert r.directionality == RouteDirectionality.BIDIRECTIONAL
        assert r.enabled is False
        # source_room aliases to source_channel when source_channel is absent
        assert r.source_channel == "!room_a:example.com"
        assert r.dest_channel == "!room_b:example.com"
        assert r.source_room == "!room_a:example.com"
        assert r.dest_room == "!room_b:example.com"
        assert r.policy is not None
        assert r.policy.allowed_event_types == ("message",)
        assert r.policy.sender_allowlist == ()

    def test_directionality_values(self) -> None:
        base: dict[str, object] = {"source_adapters": ["a"], "dest_adapters": ["b"]}
        for val in ("source_to_dest", "dest_to_source", "bidirectional"):
            base["directionality"] = val
            r = RouteConfig.from_dict(f"route_{val}", base)
            assert r.directionality == RouteDirectionality(val)

    def test_route_id_with_hyphens_and_underscores(self) -> None:
        data = {"source_adapters": ["a"], "dest_adapters": ["b"]}
        r = RouteConfig.from_dict("my-route_id-123", data)
        assert r.route_id == "my-route_id-123"

    def test_frozen(self) -> None:
        data = {"source_adapters": ["a"], "dest_adapters": ["b"]}
        r = RouteConfig.from_dict("frozen_test", data)
        with pytest.raises(AttributeError):
            r.route_id = "changed"  # type: ignore[misc]

    def test_new_ownership_field_preserves_existing_positional_signature(self) -> None:
        route = RouteConfig(
            "positional",
            ("a",),
            ("b",),
            RouteDirectionality.SOURCE_TO_DEST,
            7,
            False,
        )
        assert route.priority == 7
        assert route.enabled is False
        assert route.ownership == "shared"


# ---------------------------------------------------------------------------
# RouteConfig — source_origin_label / dest_origin_label (function-style)
# ---------------------------------------------------------------------------


def test_source_origin_label_parsed() -> None:
    """source_origin_label is parsed as a forward-leg route label string."""
    data = {
        "source_adapters": ["a"],
        "dest_adapters": ["b"],
        "source_origin_label": "East Relay",
    }
    r = RouteConfig.from_dict("labelled_route", data)
    assert r.source_origin_label == "East Relay"
    assert r.dest_origin_label is None


def test_dest_origin_label_parsed() -> None:
    """dest_origin_label is parsed as a reverse-leg route label string."""
    data = {
        "source_adapters": ["a"],
        "dest_adapters": ["b"],
        "dest_origin_label": "West Relay",
    }
    r = RouteConfig.from_dict("labelled_route", data)
    assert r.dest_origin_label == "West Relay"
    assert r.source_origin_label is None


def test_both_origin_labels_parsed() -> None:
    """Both source_origin_label and dest_origin_label can be set."""
    data = {
        "source_adapters": ["a"],
        "dest_adapters": ["b"],
        "source_origin_label": "East Relay",
        "dest_origin_label": "West Relay",
    }
    r = RouteConfig.from_dict("labelled_route", data)
    assert r.source_origin_label == "East Relay"
    assert r.dest_origin_label == "West Relay"


def test_origin_labels_default_none() -> None:
    """source_origin_label and dest_origin_label default to None when not configured."""
    data = {"source_adapters": ["a"], "dest_adapters": ["b"]}
    r = RouteConfig.from_dict("plain_route", data)
    assert r.source_origin_label is None
    assert r.dest_origin_label is None


# ---------------------------------------------------------------------------
# RouteConfig — validation errors
# ---------------------------------------------------------------------------


class TestRoutePriorityValidation:
    """Route priority accepts integers only and defaults compatibly."""

    def test_explicit_priority_parsed(self) -> None:
        route = RouteConfig.from_dict(
            "priority_route",
            {"source_adapters": ["a"], "dest_adapters": ["b"], "priority": -7},
        )
        assert route.priority == -7

    @pytest.mark.parametrize("value", [True, 1.5, "10", None])
    def test_non_integer_priority_rejected(self, value: object) -> None:
        with pytest.raises(ConfigValidationError, match="priority.*integer"):
            RouteConfig.from_dict(
                "bad_priority",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "priority": value,
                },
            )


class TestRouteOwnershipValidation:
    """Route ownership is explicit, closed, and backward compatible."""

    def test_explicit_exclusive_ownership_parsed(self) -> None:
        route = RouteConfig.from_dict(
            "exclusive_route",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "ownership": "exclusive",
            },
        )
        assert route.ownership == "exclusive"

    @pytest.mark.parametrize(
        "value", ["private", "EXCLUSIVE", "", 1, None, ["exclusive"], {"exclusive": 1}]
    )
    def test_invalid_ownership_rejected(self, value: object) -> None:
        with pytest.raises(ConfigValidationError, match="ownership.*shared.*exclusive"):
            RouteConfig.from_dict(
                "bad_ownership",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "ownership": value,
                },
            )

    def test_direct_construction_rejects_invalid_ownership(self) -> None:
        with pytest.raises(ConfigValidationError, match="ownership.*shared.*exclusive"):
            RouteConfig(
                route_id="bad_direct",
                source_adapters=("a",),
                dest_adapters=("b",),
                ownership="private",
            )


class TestRouteConfigValidation:
    """RouteConfig raises ConfigValidationError for invalid input."""

    def test_missing_source_adapters(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="missing required 'source_adapters'"
        ):
            RouteConfig.from_dict("bad", {"dest_adapters": ["b"]})

    def test_missing_dest_adapters(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="missing required 'dest_adapters'"
        ):
            RouteConfig.from_dict("bad", {"source_adapters": ["a"]})

    def test_empty_source_adapters(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="'source_adapters' must not be empty"
        ):
            RouteConfig.from_dict(
                "bad", {"source_adapters": [], "dest_adapters": ["b"]}
            )

    def test_empty_source_adapters_names_route(self) -> None:
        """Empty source_adapters error names the route."""
        with pytest.raises(ConfigValidationError, match="Route 'empty_src'"):
            RouteConfig.from_dict(
                "empty_src", {"source_adapters": [], "dest_adapters": ["b"]}
            )

    def test_empty_dest_adapters(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="'dest_adapters' must not be empty"
        ):
            RouteConfig.from_dict(
                "bad", {"source_adapters": ["a"], "dest_adapters": []}
            )

    def test_empty_dest_adapters_names_route(self) -> None:
        """Empty dest_adapters error names the route."""
        with pytest.raises(ConfigValidationError, match="Route 'empty_dst'"):
            RouteConfig.from_dict(
                "empty_dst", {"source_adapters": ["a"], "dest_adapters": []}
            )

    def test_invalid_directionality(self) -> None:
        with pytest.raises(ConfigValidationError, match="invalid directionality"):
            RouteConfig.from_dict(
                "bad",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "directionality": "invalid",
                },
            )

    def test_empty_route_id(self) -> None:
        with pytest.raises(ConfigValidationError, match="must not be empty"):
            RouteConfig.from_dict(
                "", {"source_adapters": ["a"], "dest_adapters": ["b"]}
            )

    def test_source_origin_label_non_string_rejected(self) -> None:
        """source_origin_label must be a string; non-string values are rejected."""
        with pytest.raises(
            ConfigValidationError, match="'source_origin_label' must be a string"
        ):
            RouteConfig.from_dict(
                "bad_label",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "source_origin_label": 42,
                },
            )

    def test_source_origin_label_bool_rejected(self) -> None:
        """source_origin_label must be a string; bool is rejected."""
        with pytest.raises(
            ConfigValidationError, match="'source_origin_label' must be a string"
        ):
            RouteConfig.from_dict(
                "bad_label",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "source_origin_label": True,
                },
            )

    def test_dest_origin_label_non_string_rejected(self) -> None:
        """dest_origin_label must be a string; non-string values are rejected."""
        with pytest.raises(
            ConfigValidationError, match="'dest_origin_label' must be a string"
        ):
            RouteConfig.from_dict(
                "bad_label",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "dest_origin_label": 42,
                },
            )

    def test_dest_origin_label_bool_rejected(self) -> None:
        """dest_origin_label must be a string; bool is rejected."""
        with pytest.raises(
            ConfigValidationError, match="'dest_origin_label' must be a string"
        ):
            RouteConfig.from_dict(
                "bad_label",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "dest_origin_label": True,
                },
            )

    def test_invalid_route_id_spaces(self) -> None:
        with pytest.raises(ConfigValidationError, match="Invalid route ID"):
            RouteConfig.from_dict(
                "bad id", {"source_adapters": ["a"], "dest_adapters": ["b"]}
            )

    def test_invalid_route_id_special_chars(self) -> None:
        with pytest.raises(ConfigValidationError, match="Invalid route ID"):
            RouteConfig.from_dict(
                "bad@id!", {"source_adapters": ["a"], "dest_adapters": ["b"]}
            )

    def test_self_route_overlap(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="source and destination adapters overlap"
        ):
            RouteConfig.from_dict(
                "self_route",
                {
                    "source_adapters": ["main", "alt"],
                    "dest_adapters": ["alt", "radio"],
                },
            )

    def test_duplicate_dest_adapters(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="duplicate entries in 'dest_adapters'"
        ):
            RouteConfig.from_dict(
                "dup_dest",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b", "b"],
                },
            )

    def test_duplicate_source_adapters(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="duplicate entries in 'source_adapters'"
        ):
            RouteConfig.from_dict(
                "dup_src",
                {
                    "source_adapters": ["a", "a"],
                    "dest_adapters": ["b"],
                },
            )

    def test_source_adapters_not_list(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="'source_adapters' must be a list"
        ):
            RouteConfig.from_dict(
                "bad", {"source_adapters": "not_a_list", "dest_adapters": ["b"]}
            )

    def test_dest_adapters_not_list(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="'dest_adapters' must be a list"
        ):
            RouteConfig.from_dict(
                "bad", {"source_adapters": ["a"], "dest_adapters": 42}
            )

    def test_policy_not_dict(self) -> None:
        with pytest.raises(ConfigValidationError, match="'policy' must be a table"):
            RouteConfig.from_dict(
                "bad",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "policy": "not_a_table",
                },
            )

    # --- filter_hooks key removed (A8) ---

    def test_filter_hooks_now_treated_as_unknown_key(self) -> None:
        """filter_hooks is removed from the schema and from RouteConfig.

        It is now an unknown route-level key and is rejected the same
        way as any other typo.
        """
        with pytest.raises(ConfigValidationError, match=r"unknown key\(s\)"):
            RouteConfig.from_dict(
                "bad",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "filter_hooks": ["spam_filter"],
                },
            )

    # --- room/channel aliasing ---

    def test_source_room_aliases_to_source_channel(self) -> None:
        r = RouteConfig.from_dict(
            "alias",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "source_room": "!room:test",
            },
        )
        assert r.source_room == "!room:test"
        assert r.source_channel == "!room:test"

    def test_dest_room_aliases_to_dest_channel(self) -> None:
        r = RouteConfig.from_dict(
            "alias",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "dest_room": "!room2:test",
            },
        )
        assert r.dest_room == "!room2:test"
        assert r.dest_channel == "!room2:test"

    def test_room_channel_same_value_ok(self) -> None:
        r = RouteConfig.from_dict(
            "same",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "source_room": "!room:test",
                "source_channel": "!room:test",
            },
        )
        assert r.source_channel == "!room:test"
        assert r.source_room == "!room:test"

    def test_source_room_source_channel_conflict(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="source_room.*source_channel.*differ"
        ):
            RouteConfig.from_dict(
                "conflict",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "source_room": "!room_a:test",
                    "source_channel": "ch-1",
                },
            )

    def test_source_room_source_channel_conflict_names_values(self) -> None:
        """Conflicting alias error names both fields and their values."""
        with pytest.raises(ConfigValidationError) as exc_info:
            RouteConfig.from_dict(
                "conflict",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "source_room": "!room_a:test",
                    "source_channel": "ch-1",
                },
            )
        msg = str(exc_info.value)
        assert "'!room_a:test'" in msg
        assert "'ch-1'" in msg

    def test_dest_room_dest_channel_conflict(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="dest_room.*dest_channel.*differ"
        ):
            RouteConfig.from_dict(
                "conflict",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "dest_room": "!room_b:test",
                    "dest_channel": "ch-2",
                },
            )

    def test_dest_room_dest_channel_conflict_names_values(self) -> None:
        """Conflicting alias error names both fields and their values."""
        with pytest.raises(ConfigValidationError) as exc_info:
            RouteConfig.from_dict(
                "conflict",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "dest_room": "!room_b:test",
                    "dest_channel": "ch-2",
                },
            )
        msg = str(exc_info.value)
        assert "'!room_b:test'" in msg
        assert "'ch-2'" in msg

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("source_channel", 1),
            ("dest_channel", 7),
            ("source_room", ["room"]),
            ("dest_room", True),
        ],
    )
    def test_channel_selectors_reject_non_strings(self, field, value) -> None:
        """Route channel and room selectors accept only strings or null."""
        with pytest.raises(
            ConfigValidationError, match=f"'{field}' must be a string or null"
        ):
            RouteConfig.from_dict(
                "bad_channel",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    field: value,
                },
            )

    def test_channel_selectors_accept_strings_and_none(self) -> None:
        """String and null route selectors remain valid with alias handling."""
        parsed = RouteConfig.from_dict(
            "typed_channel",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "source_channel": "one",
                "dest_channel": None,
            },
        )
        assert parsed.source_channel == "one"
        assert parsed.dest_channel is None

    def test_typing_only_cross_adapter_allows_same_channel_name(self) -> None:
        """The distinct-channel rule applies only when adapter sets overlap."""
        parsed = RouteConfig.from_dict(
            "cross_adapter_typing",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "source_channel": "general",
                "dest_channel": "general",
                "forward_typing": True,
                "typing_only": True,
            },
        )
        assert parsed.typing_only is True
        assert parsed.source_channel == parsed.dest_channel == "general"

    # --- policy fields now supported at runtime ---

    def test_sender_allowlist_accepted(self) -> None:
        """sender_allowlist is now enforced by the route-policy evaluator."""
        r = RouteConfig.from_dict(
            "ok",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "policy": {"sender_allowlist": ["@alice:test"]},
            },
        )
        assert r.policy is not None
        assert r.policy.sender_allowlist == ("@alice:test",)

    def test_allowed_source_adapters_accepted(self) -> None:
        r = RouteConfig.from_dict(
            "ok",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "policy": {"allowed_source_adapters": ["main"]},
            },
        )
        assert r.policy is not None
        assert r.policy.allowed_source_adapters == ("main",)

    def test_allowed_dest_adapters_accepted(self) -> None:
        r = RouteConfig.from_dict(
            "ok",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "policy": {"allowed_dest_adapters": ["radio"]},
            },
        )
        assert r.policy is not None
        assert r.policy.allowed_dest_adapters == ("radio",)

    def test_room_allowlist_accepted(self) -> None:
        r = RouteConfig.from_dict(
            "ok",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "policy": {"room_allowlist": ["!room:test"]},
            },
        )
        assert r.policy is not None
        assert r.policy.room_allowlist == ("!room:test",)

    def test_channel_allowlist_accepted(self) -> None:
        r = RouteConfig.from_dict(
            "ok",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "policy": {"channel_allowlist": ["1", "2"]},
            },
        )
        assert r.policy is not None
        assert r.policy.channel_allowlist == ("1", "2")

    def test_policy_allowed_event_types_still_supported(self) -> None:
        r = RouteConfig.from_dict(
            "ok",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "policy": {"allowed_event_types": ["message"]},
            },
        )
        assert r.policy is not None
        assert r.policy.allowed_event_types == ("message",)

    def test_policy_allowlist_item_not_string(self) -> None:
        """Non-string items in a policy allowlist are rejected."""
        with pytest.raises(
            ConfigValidationError,
            match=r"policy\.sender_allowlist\[1\] must be a string",
        ):
            RouteConfig.from_dict(
                "bad",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "policy": {"sender_allowlist": ["@alice:test", 123]},
                },
            )


# ---------------------------------------------------------------------------
# RouteConfigSet — ordering and validation
# ---------------------------------------------------------------------------


class TestRouteConfigSet:
    """RouteConfigSet ordering, validation, and config parsing."""

    def test_empty_set(self) -> None:
        rs = RouteConfigSet.from_dict({})
        assert rs.routes == ()

    def test_empty_routes_section(self) -> None:
        rs = RouteConfigSet.from_dict({"routes": {}})
        assert rs.routes == ()

    def test_none_routes_section(self) -> None:
        rs = RouteConfigSet.from_dict({"routes": None})
        assert rs.routes == ()

    def test_deterministic_ordering(self) -> None:
        """Routes are returned in config definition order."""
        data = {
            "routes": {
                "zebra": {"source_adapters": ["a"], "dest_adapters": ["b"]},
                "alpha": {"source_adapters": ["c"], "dest_adapters": ["d"]},
                "middle": {"source_adapters": ["e"], "dest_adapters": ["f"]},
            },
        }
        rs = RouteConfigSet.from_dict(data)
        ids = [r.route_id for r in rs.routes]
        assert ids == ["zebra", "alpha", "middle"]

    def test_duplicate_route_ids(self) -> None:
        """Duplicate route IDs raise ConfigValidationError."""
        # First, create manually to test set-level validation
        r1 = RouteConfig.from_dict(
            "dup", {"source_adapters": ["a"], "dest_adapters": ["b"]}
        )
        r2 = RouteConfig.from_dict(
            "dup", {"source_adapters": ["c"], "dest_adapters": ["d"]}
        )
        rs = RouteConfigSet(routes=(r1, r2))
        with pytest.raises(ConfigValidationError, match="Duplicate route ID"):
            rs.validate()

    def test_non_table_route_section(self) -> None:
        """A route section that isn't a table raises an error."""
        data = {
            "routes": {
                "bad": "not_a_table",
            },
        }
        with pytest.raises(ConfigValidationError, match="must be a config table"):
            RouteConfigSet.from_dict(data)

    def test_single_route(self) -> None:
        data = {
            "routes": {
                "r1": {"source_adapters": ["a"], "dest_adapters": ["b"]},
            },
        }
        rs = RouteConfigSet.from_dict(data)
        assert len(rs.routes) == 1
        assert rs.routes[0].route_id == "r1"


# ---------------------------------------------------------------------------
# Integration: routes through YAML loader
# ---------------------------------------------------------------------------


ROUTES_YAML = """\
runtime:
  name: test_routes

routes:
  matrix_to_radio:
    source_adapters:
      - main
    dest_adapters:
      - radio
    directionality: source_to_dest
    enabled: true
    source_room: "!room:example.com"
    dest_channel: "1"
    policy:
      allowed_event_types:
        - message
  radio_to_lxmf:
    source_adapters:
      - radio
    dest_adapters:
      - lxmf_local
    directionality: dest_to_source
    enabled: false
"""

ROUTES_NO_ROUTES_YAML = """\
runtime:
  name: no_routes
"""


class TestRouteLoaderIntegration:
    """Routes are parsed correctly through load_config."""

    def test_routes_parsed(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text(ROUTES_YAML)
        config, _, _ = load_config(str(p))
        assert len(config.routes.routes) == 2

    def test_route_ordering_preserved(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text(ROUTES_YAML)
        config, _, _ = load_config(str(p))
        ids = [r.route_id for r in config.routes.routes]
        assert ids == ["matrix_to_radio", "radio_to_lxmf"]

    def test_first_route_fields(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text(ROUTES_YAML)
        config, _, _ = load_config(str(p))
        r = config.routes.routes[0]
        assert r.route_id == "matrix_to_radio"
        assert r.source_adapters == ("main",)
        assert r.dest_adapters == ("radio",)
        assert r.directionality == RouteDirectionality.SOURCE_TO_DEST
        assert r.enabled is True
        assert r.source_room == "!room:example.com"
        assert r.source_channel == "!room:example.com"  # aliased from source_room
        assert r.dest_channel == "1"
        assert r.policy is not None
        assert r.policy.allowed_event_types == ("message",)

    def test_second_route_fields(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text(ROUTES_YAML)
        config, _, _ = load_config(str(p))
        r = config.routes.routes[1]
        assert r.route_id == "radio_to_lxmf"
        assert r.directionality == RouteDirectionality.DEST_TO_SOURCE
        assert r.enabled is False
        assert r.policy is None

    def test_no_routes_section(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text(ROUTES_NO_ROUTES_YAML)
        config, _, _ = load_config(str(p))
        assert config.routes.routes == ()

    def test_existing_config_no_routes_unchanged(self, tmp_path: Path) -> None:
        """Existing configs without routes still load correctly."""
        minimal = "runtime:\n  name: legacy\n"
        p = tmp_path / "config.yaml"
        p.write_text(minimal)
        config, _, _ = load_config(str(p))
        assert config.routes.routes == ()
        assert config.runtime.name == "legacy"


# ---------------------------------------------------------------------------
# RouteRetryConfig — construction and validation
# ---------------------------------------------------------------------------


class TestRouteRetryConfig:
    """RouteRetryConfig parsing, defaults, and validation."""

    def test_defaults(self) -> None:
        rc = RouteRetryConfig.from_dict(
            {},
            route_id="test",
            section_path="routes.test",
        )
        assert rc.enabled is True
        assert rc.max_attempts == 3
        assert rc.backoff_base == 2.0
        assert rc.max_delay_seconds == 60.0
        assert rc.jitter is False

    def test_full_config(self) -> None:
        rc = RouteRetryConfig.from_dict(
            {
                "enabled": True,
                "max_attempts": 5,
                "backoff_base": 1.5,
                "max_delay_seconds": 120.0,
                "jitter": True,
            },
            route_id="test",
            section_path="routes.test",
        )
        assert rc.enabled is True
        assert rc.max_attempts == 5
        assert rc.backoff_base == 1.5
        assert rc.max_delay_seconds == 120.0
        assert rc.jitter is True

    def test_disabled(self) -> None:
        rc = RouteRetryConfig.from_dict(
            {"enabled": False},
            route_id="test",
            section_path="routes.test",
        )
        assert rc.enabled is False

    def test_frozen(self) -> None:
        rc = RouteRetryConfig.from_dict(
            {},
            route_id="test",
            section_path="routes.test",
        )
        with pytest.raises(AttributeError):
            rc.enabled = False  # type: ignore[misc]

    # --- validation errors ---

    def test_enabled_not_bool(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.enabled must be a boolean"
        ):
            RouteRetryConfig.from_dict(
                {"enabled": "yes"},
                route_id="test",
                section_path="routes.test",
            )

    def test_max_attempts_not_int(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.max_attempts must be an integer"
        ):
            RouteRetryConfig.from_dict(
                {"max_attempts": 3.5},
                route_id="test",
                section_path="routes.test",
            )

    def test_max_attempts_bool_rejected(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.max_attempts must be an integer"
        ):
            RouteRetryConfig.from_dict(
                {"max_attempts": True},
                route_id="test",
                section_path="routes.test",
            )

    def test_max_attempts_zero(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.max_attempts must be > 0"
        ):
            RouteRetryConfig.from_dict(
                {"max_attempts": 0},
                route_id="test",
                section_path="routes.test",
            )

    def test_max_attempts_negative(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.max_attempts must be > 0"
        ):
            RouteRetryConfig.from_dict(
                {"max_attempts": -1},
                route_id="test",
                section_path="routes.test",
            )

    def test_backoff_base_negative(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.backoff_base must be >= 0"
        ):
            RouteRetryConfig.from_dict(
                {"backoff_base": -0.1},
                route_id="test",
                section_path="routes.test",
            )

    def test_backoff_base_not_number(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.backoff_base must be a number"
        ):
            RouteRetryConfig.from_dict(
                {"backoff_base": "fast"},
                route_id="test",
                section_path="routes.test",
            )

    def test_max_delay_seconds_negative(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.max_delay_seconds must be >= 0"
        ):
            RouteRetryConfig.from_dict(
                {"max_delay_seconds": -1.0},
                route_id="test",
                section_path="routes.test",
            )

    def test_max_delay_seconds_not_number(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.max_delay_seconds must be a number"
        ):
            RouteRetryConfig.from_dict(
                {"max_delay_seconds": "forever"},
                route_id="test",
                section_path="routes.test",
            )

    def test_jitter_not_bool(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.jitter must be a boolean"
        ):
            RouteRetryConfig.from_dict(
                {"jitter": "yes"},
                route_id="test",
                section_path="routes.test",
            )

    def test_zero_backoff_base_ok(self) -> None:
        rc = RouteRetryConfig.from_dict(
            {"backoff_base": 0},
            route_id="test",
            section_path="routes.test",
        )
        assert rc.backoff_base == 0.0

    def test_zero_max_delay_ok(self) -> None:
        rc = RouteRetryConfig.from_dict(
            {"max_delay_seconds": 0},
            route_id="test",
            section_path="routes.test",
        )
        assert rc.max_delay_seconds == 0.0


# ---------------------------------------------------------------------------
# RouteConfig — retry field integration
# ---------------------------------------------------------------------------


class TestRouteConfigRetry:
    """RouteConfig correctly parses and validates the retry field."""

    def test_no_retry_defaults_none(self) -> None:
        r = RouteConfig.from_dict(
            "test",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
            },
        )
        assert r.retry is None

    def test_retry_table_parsed(self) -> None:
        r = RouteConfig.from_dict(
            "test",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "retry": {
                    "enabled": True,
                    "max_attempts": 3,
                    "backoff_base": 2.0,
                    "max_delay_seconds": 60.0,
                    "jitter": False,
                },
            },
        )
        assert r.retry is not None
        assert r.retry.enabled is True
        assert r.retry.max_attempts == 3
        assert r.retry.backoff_base == 2.0
        assert r.retry.max_delay_seconds == 60.0
        assert r.retry.jitter is False

    def test_retry_defaults_only_enabled(self) -> None:
        r = RouteConfig.from_dict(
            "test",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "retry": {"enabled": True},
            },
        )
        assert r.retry is not None
        assert r.retry.enabled is True
        assert r.retry.max_attempts == 3  # default

    def test_retry_disabled(self) -> None:
        r = RouteConfig.from_dict(
            "test",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "retry": {"enabled": False},
            },
        )
        assert r.retry is not None
        assert r.retry.enabled is False

    def test_retry_not_table_raises(self) -> None:
        with pytest.raises(ConfigValidationError, match="'retry' must be a table"):
            RouteConfig.from_dict(
                "test",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "retry": "not_a_table",
                },
            )

    def test_retry_invalid_max_attempts_propagates(self) -> None:
        with pytest.raises(
            ConfigValidationError, match="retry.max_attempts must be > 0"
        ):
            RouteConfig.from_dict(
                "test",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "retry": {"max_attempts": 0},
                },
            )

    def test_retry_with_policy(self) -> None:
        """Retry and policy can coexist on a route."""
        r = RouteConfig.from_dict(
            "test",
            {
                "source_adapters": ["a"],
                "dest_adapters": ["b"],
                "policy": {"allowed_event_types": ["message"]},
                "retry": {"enabled": True, "max_attempts": 5},
            },
        )
        assert r.policy is not None
        assert r.retry is not None
        assert r.retry.max_attempts == 5

    def test_retry_preserves_route_id_in_errors(self) -> None:
        """Retry validation errors include the route ID."""
        with pytest.raises(ConfigValidationError, match="Route 'my_route'"):
            RouteConfig.from_dict(
                "my_route",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "retry": {"max_attempts": -1},
                },
            )

    def test_retry_section_path_in_errors(self) -> None:
        """Retry validation errors include the section_path."""
        with pytest.raises(ConfigValidationError) as exc_info:
            RouteConfig.from_dict(
                "my_route",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "retry": {"max_attempts": -1},
                },
            )
        assert exc_info.value.section_path == "routes.my_route.retry"


# ---------------------------------------------------------------------------
# Route retry YAML loader integration
# ---------------------------------------------------------------------------


ROUTES_WITH_RETRY_YAML = """\
runtime:
  name: test_retry_routes

routes:
  matrix_to_mesh:
    source_adapters:
      - main
    dest_adapters:
      - radio
    directionality: source_to_dest
    retry:
      enabled: true
      max_attempts: 3
      backoff_base: 2.0
      max_delay_seconds: 60.0
      jitter: false
  no_retry_route:
    source_adapters:
      - main
    dest_adapters:
      - lxmf
"""

ROUTES_WITH_DISABLED_RETRY_YAML = """\
runtime:
  name: disabled_retry

routes:
  disabled_retry:
    source_adapters:
      - a
    dest_adapters:
      - b
    retry:
      enabled: false
      max_attempts: 5
"""


class TestRouteRetryLoaderIntegration:
    """Route retry config is parsed correctly through load_config."""

    def test_retry_parsed_via_loader(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text(ROUTES_WITH_RETRY_YAML)
        config, _, _ = load_config(str(p))
        assert len(config.routes.routes) == 2

        retry_route = config.routes.routes[0]
        assert retry_route.route_id == "matrix_to_mesh"
        assert retry_route.retry is not None
        assert retry_route.retry.enabled is True
        assert retry_route.retry.max_attempts == 3
        assert retry_route.retry.backoff_base == 2.0
        assert retry_route.retry.max_delay_seconds == 60.0
        assert retry_route.retry.jitter is False

    def test_no_retry_route_still_none(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text(ROUTES_WITH_RETRY_YAML)
        config, _, _ = load_config(str(p))
        no_retry = config.routes.routes[1]
        assert no_retry.route_id == "no_retry_route"
        assert no_retry.retry is None

    def test_disabled_retry_parsed(self, tmp_path: Path) -> None:
        p = tmp_path / "config.yaml"
        p.write_text(ROUTES_WITH_DISABLED_RETRY_YAML)
        config, _, _ = load_config(str(p))
        route = config.routes.routes[0]
        assert route.retry is not None
        assert route.retry.enabled is False
        assert route.retry.max_attempts == 5


# ---------------------------------------------------------------------------
# RouteDirectionality enum
# ---------------------------------------------------------------------------


class TestRouteDirectionality:
    """RouteDirectionality enum values."""

    def test_values(self) -> None:
        assert RouteDirectionality.SOURCE_TO_DEST.value == "source_to_dest"
        assert RouteDirectionality.DEST_TO_SOURCE.value == "dest_to_source"
        assert RouteDirectionality.BIDIRECTIONAL.value == "bidirectional"

    def test_from_string(self) -> None:
        assert (
            RouteDirectionality("source_to_dest") is RouteDirectionality.SOURCE_TO_DEST
        )
        assert (
            RouteDirectionality("dest_to_source") is RouteDirectionality.DEST_TO_SOURCE
        )
        assert RouteDirectionality("bidirectional") is RouteDirectionality.BIDIRECTIONAL


# ---------------------------------------------------------------------------
# typing_only self-route exemption
# ---------------------------------------------------------------------------


class TestTypingOnlySelfRouteExemption:
    """A content-free typing grant is the only same-adapter route form."""

    SAME_ADAPTER = {
        "source_adapters": ["medre"],
        "dest_adapters": ["medre"],
        "source_room": "!bridge:example.invalid",
        "dest_channel": "!bridge-ch2:example.invalid",
        "forward_typing": True,
        "typing_only": True,
    }

    def test_same_adapter_typing_only_route_parses(self) -> None:
        """Room-to-room typing on one transport parses with rooms aliased."""
        parsed = RouteConfig.from_dict("typing_bridge", dict(self.SAME_ADAPTER))
        assert parsed.typing_only is True
        assert parsed.source_channel == "!bridge:example.invalid"
        assert parsed.dest_channel == "!bridge-ch2:example.invalid"

    def test_content_self_route_still_rejected_with_unchanged_message(self) -> None:
        """Without typing_only the overlap rejection message is unchanged."""
        with pytest.raises(
            ConfigValidationError,
            match=(
                r"source and destination adapters overlap: \['medre'\]\. "
                r"A route must not bridge an adapter to itself\."
            ),
        ):
            RouteConfig.from_dict(
                "self_route",
                {"source_adapters": ["medre"], "dest_adapters": ["medre"]},
            )

    def test_content_self_route_not_bypassed_by_enabled_false(self) -> None:
        """A disabled content self-route still fails at parse time."""
        with pytest.raises(
            ConfigValidationError, match="must not bridge an adapter to itself"
        ):
            RouteConfig.from_dict(
                "self_route",
                {
                    "source_adapters": ["medre"],
                    "dest_adapters": ["medre"],
                    "enabled": False,
                },
            )

    def test_same_adapter_typing_only_requires_distinct_channels(self) -> None:
        """Identical source/destination channels stay rejected even when typing-only."""
        with pytest.raises(
            ConfigValidationError,
            match="must name distinct source and destination channels",
        ):
            RouteConfig.from_dict(
                "typing_bridge",
                {
                    **self.SAME_ADAPTER,
                    "source_room": "!same:example.invalid",
                    "dest_channel": "!same:example.invalid",
                },
            )

    def test_typing_only_requires_forward_typing(self) -> None:
        """A content-free route without a typing grant is meaningless."""
        with pytest.raises(
            ConfigValidationError, match="typing_only requires forward_typing"
        ):
            RouteConfig.from_dict(
                "typing_bridge",
                {
                    "source_adapters": ["a"],
                    "dest_adapters": ["b"],
                    "source_channel": "one",
                    "dest_channel": "two",
                    "typing_only": True,
                },
            )

    def test_typing_only_rejects_context_map(self) -> None:
        """Mapped legs have no route-level channel pair to prove distinct."""
        with pytest.raises(
            ConfigValidationError, match="typing_only rejects context_map"
        ):
            RouteConfig.from_dict(
                "typing_bridge",
                {
                    "source_adapters": ["medre"],
                    "dest_adapters": ["medre"],
                    "forward_typing": True,
                    "typing_only": True,
                    "context_map": {"room-a": {"dest_context": "room-b"}},
                },
            )

    def test_typing_only_requires_explicit_boolean(self) -> None:
        """YAML strings cannot silently coerce into the content-free form."""
        with pytest.raises(
            ConfigValidationError, match="typing_only must be a boolean"
        ):
            RouteConfig.from_dict(
                "typing_bridge",
                {**self.SAME_ADAPTER, "typing_only": "yes"},
            )
