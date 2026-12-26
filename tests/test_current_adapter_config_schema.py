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
    arm["properties"]["connection_type"]["enum"] = [
        "fake",
        "tcp",
        "serial",
        "ble",
        "websocket",
    ]
    arm["properties"]["websocket_url"] = {
        "type": ["string", "null"],
        "default": None,
        "description": (
            "WebSocket endpoint URL (ws:// or wss://) for WebSocket connections."
        ),
    }
    arm["properties"]["websocket_ca"] = {
        "type": ["string", "null"],
        "default": None,
        "description": (
            "Path to a custom CA certificate bundle for wss:// WebSocket connections."
        ),
    }
    # One reviewed current-only field: the pinned Meshtastic adapter declares
    # connect_attempt_timeout_seconds for its construction watchdog. Null
    # keeps the dynamic floor derived from the sync budget, so no static
    # bound is declared; the frozen released baseline stays unchanged.
    assert "connect_attempt_timeout_seconds" not in arm["properties"]
    arm["properties"]["connect_attempt_timeout_seconds"] = {
        "type": ["number", "null"],
        "default": None,
        "description": (
            "Watchdog in seconds for one native construction attempt, including"
            " every reconnect retry; the deadline is created once per attempt at"
            " its actual launch. Null selects max(60, sync_timeout_ms / 1000 +"
            " 20). An explicit value must be a finite number strictly greater"
            " than the sync budget in seconds."
        ),
    }
    matrix_arm = next(x for x in expected["anyOf"] if x["title"] == "MatrixConfig")
    matrix_arm["properties"]["encryption_mode"]["default"] = "e2ee_required"
    matrix_arm["properties"]["encryption_mode"]["description"] = (
        "Encryption policy. Defaults to 'e2ee_required', which fails startup"
        " closed when the crypto backend or its store is unavailable;"
        " unencrypted rooms keep working unless require_encrypted_rooms is"
        " true. Use 'plaintext' as an explicit opt-out for unencrypted-only"
        " deployments, or 'e2ee_optional' to fall back with degraded health."
    )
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
    # One reviewed current-only field: the pinned XMPP adapter declares
    # allowed_attachment_hosts for its attachment leg; the field object
    # mirrors the adapter's own exported config schema verbatim, and the
    # frozen baseline keeps the pre-attachment XMPP arm unchanged.
    xmpp_arm = next(x for x in expected["anyOf"] if x["title"] == "XMPPConfig")
    assert "allowed_attachment_hosts" not in xmpp_arm["properties"]
    xmpp_arm["properties"]["allowed_attachment_hosts"] = {
        "type": "array",
        "items": {"type": "string"},
        "default": [],
        "description": (
            "Exact lowercase hosts allowed to serve inbound attachment"
            " references; empty keeps public hosts only."
        ),
    }
    # Description-only rewordings of copied frozen fields: the matrix and
    # meshtastic renderers compose the default relay prefix from the
    # shared origin-code variables, while the frozen baseline text names
    # the automatic per-transport templates.
    for title, description in (
        (
            "MatrixConfig",
            "Target-local Matrix prefix. Omitted/null selects the composed"
            " origin-code attribution ([{origin_code}] {sender}/{origin_label}:"
            " , or [{origin_code}] {sender}: without a resolved origin label;"
            " the same transport and unknown origins render the untagged"
            " sender); an empty string disables it. A string is a custom"
            " generic template.",
        ),
        (
            "MeshtasticConfig",
            "Target-local relay prefix. Omitted/null selects the composed"
            " origin-code attribution ([{origin_code}] {sender5}/{origin_label}:"
            " , or [{origin_code}] {sender5}: without a resolved origin label;"
            " the same transport and unknown origins render the generic"
            " sender_short template). An empty string disables it. Declared"
            " sender, sender_short, and origin_label placeholders support"
            " {nameN} Unicode-code-point truncation (N >= 1); the final text"
            " uses the max_text_bytes UTF-8 budget.",
        ),
    ):
        expected_arm = next(x for x in expected["anyOf"] if x["title"] == title)
        field_desc = expected_arm["properties"]["relay_prefix"]["description"]
        assert field_desc != description
        expected_arm["properties"]["relay_prefix"]["description"] = description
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
            {
                "title": "BitchatConfig",
                "description": (
                    "Immutable configuration for the Bitchat adapter: one"
                    " headless LitChat backend connection serving a single"
                    " public mesh channel. Installed-adapter validation also"
                    " checks backend selection, budgets and cross-field"
                    " constraints."
                ),
                "type": "object",
                "properties": {
                    "adapter_id": adapter_id,
                    "connection_type": {
                        "type": "string",
                        "enum": ["fake", "subprocess"],
                        "default": "fake",
                        "description": (
                            "Backend selection. 'fake' spawns the bundled"
                            " deterministic fake backend process, which speaks"
                            " the same v1 newline-delimited JSON contract"
                            " without Bluetooth or hardware; 'subprocess'"
                            " spawns the operator-supplied LitChat headless"
                            " binary through backend_command."
                        ),
                    },
                    "backend_command": {
                        "type": ["array", "null"],
                        "items": {"type": "string", "minLength": 1},
                        "default": None,
                        "description": (
                            "Explicit argv used to spawn the backend when"
                            " connection_type is 'subprocess'; required and"
                            " used verbatim there, and rejected for the fake"
                            " selection, which always runs the bundled in-repo"
                            " backend."
                        ),
                    },
                    "channel": {
                        "type": "string",
                        "default": "#mesh",
                        "description": (
                            "The single public mesh room this adapter serves."
                            " The LitChat headless interface carries public"
                            " broadcast text; MEDRE addresses it as one"
                            " channel."
                        ),
                    },
                    "max_text_bytes": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 32768,
                        "default": 32768,
                        "description": (
                            "Application-text budget for outbound public"
                            " text. The backend rejects bodies above its"
                            " 32768-byte bound with 'too_large'; the renderer"
                            " truncates within this budget first."
                        ),
                    },
                    "startup_timeout_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 10.0,
                        "description": (
                            "Bounded wait for the backend 'hello' line and"
                            " the first 'radio_state' observation after"
                            " spawn."
                        ),
                    },
                    "send_result_timeout_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 10.0,
                        "description": (
                            "Bounded wait for one terminal 'send_result'."
                            " When only 'queued' admission is observed when"
                            " the budget expires, the delivery is reported"
                            " through the deferred contract with attempt"
                            " provenance instead of blocking the pipeline."
                        ),
                    },
                    "shutdown_timeout_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 5.0,
                        "description": (
                            "Bounded wait for the backend 'goodbye' with"
                            " 'radio_released' after the 'shutdown' command."
                        ),
                    },
                    "max_pending_ingress_callbacks": {
                        "type": "integer",
                        "minimum": 1,
                        "default": 100,
                        "description": (
                            "Producer-side bound on inbound publication tasks"
                            " scheduled from the transport's reader loop. At"
                            " the bound a message is refused without admission"
                            " as retryable producer pressure with the"
                            " 'callback_capacity' reason."
                        ),
                    },
                    "origin_label": {
                        "type": "string",
                        "default": "",
                        "description": (
                            "Operator-facing human-readable source label for"
                            " relay prefixes."
                        ),
                    },
                    "relay_prefix": {
                        "type": ["string", "null"],
                        "default": None,
                        "description": (
                            "Relay prefix control for outbound text."
                            " Omitted/null selects the renderer-composed"
                            " cross-transport attribution ([{origin_code}]"
                            " {sender}/{origin_label}: , omitting the"
                            " /{origin_label} segment when no label resolved;"
                            " the same transport and unknown origins render"
                            " the untagged sender). An empty string disables"
                            " attribution. Any other string is a strict"
                            " custom template; declared sender, sender_short,"
                            " and origin_label placeholders support {nameN}"
                            " Unicode-code-point truncation."
                        ),
                    },
                    "identity": {
                        "type": ["string", "null"],
                        "default": None,
                        "description": (
                            "Optional expected node nickname for operator"
                            " display. The backend reports its own identity"
                            " on 'hello'; this value never overrides the"
                            " reported peer identity."
                        ),
                    },
                    "node_config": {
                        "type": "object",
                        "default": {},
                        "description": (
                            "Opaque mapping for future node-specific"
                            " settings. Must not contain secret or private-key"
                            " fields; validation rejects forbidden keys."
                        ),
                    },
                },
                "required": ["adapter_id"],
                "additionalProperties": False,
            },
            {
                "title": "IrcConfig",
                "description": (
                    "Immutable configuration for the IRC adapter: one TLS"
                    " network connection authenticating through SASL with an"
                    " explicit allowlist of channels. Installed-adapter"
                    " validation also checks channel names, nicknames,"
                    " budgets and cross-field constraints."
                ),
                "type": "object",
                "properties": {
                    "adapter_id": adapter_id,
                    "server": {
                        "type": "string",
                        "minLength": 1,
                        "description": (
                            "IRC network hostname to connect to over TLS;"
                            " non-empty text without surrounding whitespace."
                        ),
                    },
                    "channels": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "pattern": r"^#(?![ \x07,])[^\x00-\x1f\x07, :]{1,49}\Z",
                            "description": (
                                "Quoted IRC channel name such as '#medre': a"
                                " leading '#' followed by 1..49 characters"
                                " without control characters, comma, colon,"
                                " or a leading space."
                            ),
                        },
                        "minItems": 1,
                        "uniqueItems": True,
                        "description": (
                            "Distinct allowed IRC channels used as sources"
                            " and destinations; membership compares names"
                            " case-insensitively per RFC 1459."
                        ),
                    },
                    "port": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 65535,
                        "default": 6697,
                        "description": (
                            "IRC server port; TLS is always on (6697 when" " unset)."
                        ),
                    },
                    "nickname": {
                        "type": "string",
                        "pattern": r"^[A-Za-z_`\[\]\\^{}|][A-Za-z0-9_`\[\]\\^{}|\-]{0,62}\Z",
                        "default": "medre",
                        "description": (
                            "Nickname the bridge registers on the network;"
                            " the pattern mirrors the IRC nickname grammar"
                            " the adapter enforces."
                        ),
                    },
                    "fallback_nicknames": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "pattern": r"^[A-Za-z_`\[\]\\^{}|][A-Za-z0-9_`\[\]\\^{}|\-]{0,62}\Z",
                        },
                        "default": [],
                        "description": (
                            "Additional nicknames tried in order when the"
                            " primary nickname is unavailable; each must be"
                            " a valid IRC nickname."
                        ),
                    },
                    "sasl_mechanism": {
                        "type": "string",
                        "enum": ["PLAIN", "EXTERNAL"],
                        "default": "PLAIN",
                        "description": (
                            "SASL authentication mechanism: PLAIN"
                            " authenticates with sasl_username and"
                            " sasl_password; EXTERNAL authenticates with the"
                            " TLS client certificate."
                        ),
                    },
                    "sasl_username": {
                        "type": "string",
                        "default": "",
                        "description": (
                            "SASL account name for PLAIN authentication;"
                            " unused by EXTERNAL."
                        ),
                    },
                    "sasl_password": {
                        "type": "string",
                        "writeOnly": True,
                        "default": "",
                        "description": (
                            "SASL password for PLAIN authentication;"
                            " sensitive \u2014 supplied through the bridge"
                            " environment, never exposed in diagnostics,"
                            " logs, or errors."
                        ),
                    },
                    "tls_client_cert": {
                        "type": "string",
                        "default": "",
                        "description": (
                            "Path to the TLS client certificate chain;"
                            " required for SASL EXTERNAL."
                        ),
                    },
                    "tls_client_key": {
                        "type": "string",
                        "default": "",
                        "description": (
                            "Path to the TLS client certificate private"
                            " key; used with tls_client_cert for SASL"
                            " EXTERNAL."
                        ),
                    },
                    "connect_timeout_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 30.0,
                        "description": (
                            "Bounded wait for the TLS connection and"
                            " capability negotiation; must be a positive"
                            " finite number."
                        ),
                    },
                    "reconnect_delay_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 5.0,
                        "description": (
                            "Initial delay between reconnection attempts;"
                            " grows with bounded backoff."
                        ),
                    },
                    "reconnect_max_delay_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 60.0,
                        "description": (
                            "Upper bound for the reconnection backoff; must"
                            " not be below reconnect_delay_seconds."
                        ),
                    },
                    "send_timeout_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 8.0,
                        "description": (
                            "Bounded wait for one outbound line to be"
                            " submitted; must be a positive finite number."
                        ),
                    },
                    "send_pace_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 1.0,
                        "description": (
                            "Minimum spacing between outbound lines so"
                            " sending respects the server's flood"
                            " thresholds."
                        ),
                    },
                    "echo_window_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "default": 5.0,
                        "description": (
                            "Bounded window in which the bridge's own"
                            " echoed lines are recognized and never relayed"
                            " back."
                        ),
                    },
                    "max_text_bytes": {
                        "type": "integer",
                        "minimum": 50,
                        "maximum": 440,
                        "default": 400,
                        "description": (
                            "UTF-8 byte budget for one outbound message"
                            " body. The 440-byte wire bound holds because"
                            " the client tag, PRIVMSG, the longest channel"
                            " name and CRLF leave at most this many body"
                            " bytes."
                        ),
                    },
                    "inbound_queue_size": {
                        "type": "integer",
                        "minimum": 1,
                        "default": 100,
                        "description": (
                            "Bounded ingress queue depth; must be a"
                            " positive integer."
                        ),
                    },
                    "origin_label": {
                        "type": "string",
                        "default": "",
                        "description": (
                            "Operator-facing human-readable source label for"
                            " relay prefixes."
                        ),
                    },
                    "relay_prefix": {
                        "type": ["string", "null"],
                        "default": None,
                        "description": (
                            "Outbound attribution. Omitted or null selects"
                            " the composed default. An empty string disables"
                            " it. A nonempty string is a strict relay"
                            " template."
                        ),
                    },
                },
                "required": ["adapter_id", "server", "channels"],
                "additionalProperties": False,
            },
        ]
    )
    for arm in expected["anyOf"]:
        if arm["title"] not in {
            "XMPPConfig",
            "ChatmailConfig",
            "SimplexChatConfig",
            "TelegramConfig",
            "DiscordConfig",
        }:
            continue
        arm["properties"]["origin_label"] = {
            "type": "string",
            "default": "",
            "description": "Operator-facing human-readable source label for relay prefixes.",
        }
        arm["properties"]["relay_prefix"] = {
            "type": ["string", "null"],
            "default": None,
            "description": (
                "Outbound attribution. Omitted or null selects the composed"
                " default. An empty string disables it. A nonempty string is"
                " a strict relay template."
            ),
        }
    for arm in expected["anyOf"]:
        if arm["title"] in {"MeshCoreConfig", "LxmfConfig"}:
            arm["properties"]["relay_prefix"] = {
                "type": ["string", "null"],
                "default": None,
                "description": (
                    "Omitted or null selects composed attribution. An empty string"
                    " disables it. A nonempty string is a strict relay template."
                    " Declared sender, sender_short, and origin_label placeholders"
                    " support {nameN} Unicode-code-point truncation (N >= 1)."
                ),
            }
    for arm in expected["anyOf"]:
        if arm["title"] != "LxmfConfig":
            continue
        arm["properties"]["stamp_cost"] = {
            "type": "integer",
            "default": 8,
            "minimum": 0,
            "maximum": 99,
            "description": (
                "Advertised LXMF message stamp cost. 0 leaves the cost"
                " unset; 1..99 are valid. Independent of RNS network stamps."
            ),
        }
        arm["properties"]["announce_interval_seconds"] = {
            "type": "number",
            "default": 600.0,
            "minimum": 0,
            "description": (
                "Interval between LXMF announce requests after the initial"
                " request. 0 disables automatic requests. RNS may defer"
                " emission."
            ),
        }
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


@pytest.mark.parametrize(
    "hosts",
    [
        [],
        ["upload.example.org"],
        ["files.example.net", "media.example.org"],
    ],
)
def test_current_schema_accepts_xmpp_attachment_hosts_without_changing_baseline(hosts):
    config = {"adapter_id": "xmpp-bridge"}
    assert Draft202012Validator(schema()).is_valid(config)
    assert Draft202012Validator(schema(True)).is_valid(config)
    config["allowed_attachment_hosts"] = hosts
    assert not Draft202012Validator(schema()).is_valid(config)
    assert Draft202012Validator(schema(True)).is_valid(config)


def test_current_schema_xmpp_attachment_hosts_default_matches_provider():
    from medre.adapters.xmpp.config import XMPPConfig

    released_arm = next(x for x in schema()["anyOf"] if x["title"] == "XMPPConfig")
    current_arm = next(x for x in schema(True)["anyOf"] if x["title"] == "XMPPConfig")
    assert "allowed_attachment_hosts" not in released_arm["properties"]
    assert current_arm["properties"]["allowed_attachment_hosts"]["default"] == []
    assert XMPPConfig(adapter_id="relay").allowed_attachment_hosts == ()


@pytest.mark.parametrize(
    "config",
    [
        {"adapter_id": "radio", "connection_type": "fake"},
        {"adapter_id": "radio", "connection_type": "tcp", "host": "127.0.0.1"},
        {
            "adapter_id": "radio",
            "connection_type": "serial",
            "serial_port": "/dev/ttyUSB0",
        },
        {
            "adapter_id": "radio",
            "connection_type": "ble",
            "ble_address": "AA:BB:CC:DD:EE:FF",
        },
    ],
)
def test_current_schema_preserves_existing_meshtastic_connection_types(config):
    assert Draft202012Validator(schema()).is_valid(config)
    assert Draft202012Validator(schema(True)).is_valid(config)


@pytest.mark.parametrize(
    "config",
    [
        {
            "adapter_id": "radio",
            "connection_type": "websocket",
            "websocket_url": "ws://127.0.0.1:4403/ws",
        },
        {
            "adapter_id": "radio",
            "connection_type": "websocket",
            "websocket_url": "wss://mesh.example.invalid/ws",
            "websocket_ca": "/etc/ssl/certs/custom-ca.pem",
        },
        {
            "adapter_id": "radio",
            "connection_type": "websocket",
            "websocket_url": None,
            "websocket_ca": None,
        },
    ],
)
def test_current_schema_accepts_meshtastic_websocket_without_changing_baseline(config):
    assert not Draft202012Validator(schema()).is_valid(config)
    assert Draft202012Validator(schema(True)).is_valid(config)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("websocket_url", 4403),
        ("websocket_url", True),
        ("websocket_ca", 123),
        ("websocket_ca", False),
    ],
)
def test_current_schema_rejects_invalid_meshtastic_websocket_fields(field, value):
    assert not Draft202012Validator(schema(True)).is_valid(
        {
            "adapter_id": "radio",
            "connection_type": "websocket",
            field: value,
        }
    )


@pytest.mark.parametrize(
    ("channels", "valid"),
    [
        (["#medre"], True),
        (["#Medre-2{}`"], True),
        (["medre"], False),
        (["#hello,world"], False),
        (["#hello:world"], False),
        (["# hello"], False),
        (["#" + "y" * 50], False),
        ([], False),
    ],
)
def test_current_schema_irc_channel_addresses(channels, valid):
    current = schema(True)
    arm = next(x for x in current["anyOf"] if x["title"] == "IrcConfig")
    base = {"adapter_id": "relay", "server": "irc.example.org"}
    config = {**base, "channels": channels}
    assert Draft202012Validator(arm).is_valid(config) is valid
    assert Draft202012Validator(current).is_valid(config) is valid


def test_current_schema_requires_irc_server():
    current = schema(True)
    arm = next(x for x in current["anyOf"] if x["title"] == "IrcConfig")
    base = {"adapter_id": "relay", "channels": ["#medre"]}
    for validator in (Draft202012Validator(arm), Draft202012Validator(current)):
        assert not validator.is_valid(base)
        assert not validator.is_valid({**base, "server": ""})
        assert validator.is_valid({**base, "server": "irc.example.org"})


def test_current_schema_matrix_encryption_mode_default_matches_provider():
    from medre.config.adapters.matrix import MatrixConfig

    released_arm = next(x for x in schema()["anyOf"] if x["title"] == "MatrixConfig")
    current_arm = next(x for x in schema(True)["anyOf"] if x["title"] == "MatrixConfig")
    assert released_arm["properties"]["encryption_mode"]["default"] == "plaintext"
    assert current_arm["properties"]["encryption_mode"]["default"] == "e2ee_required"

    base = {
        "adapter_id": "relay",
        "homeserver": "https://matrix.example.org",
        "user_id": "@bridge:example.org",
        "access_token": "test-token",
    }
    assert Draft202012Validator(schema()).is_valid(base)
    assert Draft202012Validator(schema(True)).is_valid(base)
    config = MatrixConfig(**base).validate()
    assert config.encryption_mode == "e2ee_required"
    assert current_arm["properties"]["encryption_mode"]["default"] == (
        config.encryption_mode
    )
