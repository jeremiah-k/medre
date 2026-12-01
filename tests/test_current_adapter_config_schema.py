# medre-test-tier: compatibility
"""Current provider configuration can evolve without rewriting release snapshots."""

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1] / "docs/schemas"


def schema(current=False):
    path = ROOT / "current" if current else ROOT
    return json.loads((path / "adapter-config.schema.json").read_text())


def test_current_schema_contains_only_reviewed_changes():
    released = schema()
    current = schema(True)
    Draft202012Validator.check_schema(current)
    expected = deepcopy(released)
    expected["$id"] = current["$id"]
    arm = next(x for x in expected["anyOf"] if x["title"] == "MeshtasticConfig")
    field = next(x for x in current["anyOf"] if x["title"] == "MeshtasticConfig")[
        "properties"
    ]["startup_packet_drain_seconds"]
    assert field["type"] == "number" and field["minimum"] == 0
    assert field["maximum"] == sys.float_info.max
    from medre.config.adapters.meshtastic import MeshtasticConfig

    assert (
        field["default"]
        == MeshtasticConfig(adapter_id="radio").startup_packet_drain_seconds
        == 15
    )
    arm["properties"]["startup_packet_drain_seconds"] = field
    matrix_arm = next(x for x in expected["anyOf"] if x["title"] == "MatrixConfig")
    matrix_arm["properties"]["trusted_relays"] = {
        "type": "array",
        "items": {
            "type": "string",
            "pattern": r"^@[^:]+:.+",
            "not": {"pattern": r"[\s*]"},
        },
        "uniqueItems": True,
        "default": [],
        "description": (
            "Exact Matrix user IDs permitted to send the reserved MEDRE envelope. "
            "An empty list trusts no peer. Membership compares the wire sender "
            "exactly. A permitted sender does not give embedded claims authority."
        ),
    }
    # Description-only rewordings of copied frozen arms: the adapter and
    # transport vocabulary replaces the retired provider wording. Each delta
    # names its arm with the pinned new literal.
    for title, description in (
        (
            "XMPPConfig",
            "Immutable configuration for the XMPP adapter: explicitly configured"
            " bare-JID rooms and peers, text limits, and optional relay"
            " attribution. Installed-adapter validation also checks native"
            " identities, allowlists and cross-field constraints.",
        ),
        (
            "ChatmailConfig",
            "Immutable configuration for the Chatmail adapter: one private native"
            " account with an explicit allowlist of ordinary chats."
            " Installed-adapter validation also checks native identities,"
            " allowlists and cross-field constraints.",
        ),
        (
            "SimplexChatConfig",
            "Immutable configuration for the SimpleX Chat adapter: one native"
            " profile with explicit group and contact allowlists."
            " Installed-adapter validation also checks native identities,"
            " allowlists and cross-field constraints.",
        ),
    ):
        expected_arm = next(x for x in expected["anyOf"] if x["title"] == title)
        assert expected_arm["description"] != description
        expected_arm["description"] = description
    # Registered Telegram and Discord providers: whole arms are additive
    # deltas over the released snapshot. The canonical adapter_id shape is
    # copied from the released Matrix arm; the reviewed change names each
    # allowlist and token field exactly.
    adapter_id = deepcopy(expected["anyOf"][0]["properties"]["adapter_id"])
    expected["anyOf"].extend(
        [
            {
                "title": "TelegramConfig",
                "description": (
                    "Immutable configuration for the Telegram adapter: one"
                    " environment-held bot token with an explicit allowlist of"
                    " chats and forum topics. Installed-adapter validation also"
                    " checks chat addresses, allowlist uniqueness and"
                    " cross-field constraints."
                ),
                "type": "object",
                "properties": {
                    "adapter_id": adapter_id,
                    "chat_allowlist": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "pattern": r"^-?[1-9][0-9]{0,15}(/[1-9][0-9]{0,9})?$",
                            "description": (
                                "Quoted Telegram chat ID, or CHAT_ID/TOPIC_ID"
                                " for a forum topic; group and supergroup IDs"
                                " keep their leading minus sign."
                            ),
                        },
                        "minItems": 1,
                        "uniqueItems": True,
                        "description": (
                            "Distinct allowed chats and forum topics used as"
                            " sources and destinations."
                        ),
                    },
                    "bot_token": {
                        "type": "string",
                        "writeOnly": True,
                        "default": "",
                        "description": (
                            "BotFather bot token for the adapter instance;"
                            " sensitive \u2014 supplied through the bridge"
                            " environment, never exposed in diagnostics, logs,"
                            " or errors."
                        ),
                    },
                },
                "required": ["adapter_id", "chat_allowlist"],
                "additionalProperties": False,
            },
            {
                "title": "DiscordConfig",
                "description": (
                    "Immutable configuration for the Discord adapter: one"
                    " environment-held bot token with an explicit allowlist of"
                    " guild text channels. Installed-adapter validation also"
                    " checks channel addresses, allowlist uniqueness and"
                    " cross-field constraints."
                ),
                "type": "object",
                "properties": {
                    "adapter_id": adapter_id,
                    "channel_allowlist": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "pattern": r"^[1-9][0-9]{0,19}$",
                            "description": (
                                "Quoted Discord guild text channel snowflake ID."
                            ),
                        },
                        "minItems": 1,
                        "uniqueItems": True,
                        "description": (
                            "Distinct allowed guild text channels used as"
                            " sources and destinations."
                        ),
                    },
                    "bot_token": {
                        "type": "string",
                        "writeOnly": True,
                        "default": "",
                        "description": (
                            "Discord bot token for the adapter instance;"
                            " sensitive \u2014 supplied through the bridge"
                            " environment, never exposed in diagnostics, logs,"
                            " or errors."
                        ),
                    },
                },
                "required": ["adapter_id", "channel_allowlist"],
                "additionalProperties": False,
            },
        ]
    )
    assert current == expected
    assert current["$id"].endswith("/current/adapter-config.schema.json")


@pytest.mark.parametrize(
    ("title", "field", "address"),
    [
        ("TelegramConfig", "chat_allowlist", "-1001234567890/17"),
        ("DiscordConfig", "channel_allowlist", "123456789012345678"),
    ],
)
def test_current_schema_requires_nonempty_bot_allowlists(title, field, address):
    current = schema(True)
    arm = next(x for x in current["anyOf"] if x["title"] == title)
    base = {"adapter_id": "bot", "bot_token": "test-token"}

    for validator in (Draft202012Validator(arm), Draft202012Validator(current)):
        assert not validator.is_valid(base)
        assert not validator.is_valid({**base, field: []})
        assert validator.is_valid({**base, field: [address]})


@pytest.mark.parametrize(
    ("relays", "valid"),
    [
        ([], True),
        (["@relay:example.org", "@second:[::1]:8448"], True),
        (["@relay:example.org", "@relay:example.org"], False),
        (["@:example.org"], False),
        (["@relay:"], False),
        (["@relay:example.org\n"], False),
        (["@*:example.org"], False),
    ],
)
def test_trusted_relays_schema_matches_matrix_config(relays, valid):
    from medre.config.adapters.matrix import MatrixConfig
    from medre.config.adapters.matrix_errors import MatrixConfigError

    base = {
        "adapter_id": "relay",
        "homeserver": "https://matrix.example.org",
        "user_id": "@bridge:example.org",
        "access_token": "test-token",
    }
    assert Draft202012Validator(schema()).is_valid(base)
    assert not Draft202012Validator(schema()).is_valid({**base, "trusted_relays": []})
    assert (
        Draft202012Validator(schema(True)).is_valid({**base, "trusted_relays": relays})
        is valid
    )
    config = MatrixConfig(**base, trusted_relays=tuple(relays))
    if valid:
        config.validate()
    else:
        with pytest.raises(MatrixConfigError, match="trusted_relays"):
            config.validate()


@pytest.mark.parametrize("window", [0, 0.5, 15, 60])
def test_current_schema_accepts_drain_configs_without_changing_the_baseline(window):
    config = {"adapter_id": "radio", "connection_type": "fake"}
    assert Draft202012Validator(schema()).is_valid(config)
    assert Draft202012Validator(schema(True)).is_valid(config)
    config["startup_packet_drain_seconds"] = window
    assert not Draft202012Validator(schema()).is_valid(config)
    assert Draft202012Validator(schema(True)).is_valid(config)


@pytest.mark.parametrize("window", [True, False, -1, "15", None, 10**309])
def test_current_schema_rejects_invalid_drain_values(window):
    assert not Draft202012Validator(schema(True)).is_valid(
        {
            "adapter_id": "radio",
            "connection_type": "fake",
            "startup_packet_drain_seconds": window,
        }
    )
