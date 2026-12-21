# medre-test-tier: compatibility
"""Exercise provider attribution through configured routes and native renderers."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from msgspec.structs import replace

from medre.adapter_registry import get_adapter_spec
from medre.config.loader import parse_runtime_config
from medre.config.paths import resolve
from medre.core.events import EventKind, EventRelation
from medre.core.planning.delivery_plan import DeliveryFailureKind
from medre.runtime.app import MedreApp
from medre.runtime.builder import RuntimeBuilder
from medre.runtime.smoke_ingress import make_smoke_event

CHANNELS = {
    "bitchat": "#mesh",
    "chatmail": "10",
    "discord": "1",
    "irc": "#medre",
    "lxmf": "ab" * 16,
    "matrix": "!room:example.com",
    "meshcore": "1",
    "meshtastic": "0",
    "simplexchat": "group:1",
    "telegram": "-1001234567890",
    "xmpp": "bridge@conference.example.org",
}
SOURCE_CHANNEL = CHANNELS["simplexchat"]
BODY = "Hello from SimpleX"

# A wire field and the omitted-prefix output for each pinned destination.
EXPECTED = {
    "bitchat": ("text", "[SC] Alice/Source Room: "),
    "chatmail": ("text", "[SC] Alice/Source Room: "),
    "discord": ("text", "[SC] Alice/Source Room: "),
    "irc": ("text", "[SC] Alice/Source Room: "),
    "lxmf": ("content", "[SC] Alice/Source Room: "),
    "matrix": ("body", "[SC] Alice/Source Room: "),
    "meshcore": ("text", "[SC] Alice/Source Room: "),
    "meshtastic": ("text", "[SC] Alice/Source Room: "),
    "simplexchat": ("text", "Alice: "),
    "telegram": ("text", "[SC] Alice/Source Room: "),
    "xmpp": ("body", "[SC] Alice/Source Room: "),
}
# Providers whose current schema adds or changes the nullable prefix field.
NULLABLE_PREFIX_TARGETS = (
    "chatmail",
    "discord",
    "lxmf",
    "meshcore",
    "simplexchat",
    "telegram",
    "xmpp",
)


def _runtime_for(
    tmp_path: Path,
    target: str,
    *,
    target_settings: dict[str, object] | None = None,
    origin_label: str = "Source Room",
    event_kind: str = EventKind.MESSAGE_TEXT,
) -> MedreApp:
    groups: dict[str, dict[str, object]] = {}
    for instance, transport in (("source", "simplexchat"), ("target", target)):
        spec = get_adapter_spec(transport)
        if spec is None:
            pytest.skip(f"Install the {transport} provider for this route")
        assert spec.sample_config is not None
        settings = dict(spec.sample_config.load()().config)
        if transport == "discord":
            settings["channel_allowlist"] = [CHANNELS["discord"]]
        if instance == "target":
            settings.pop("relay_prefix", None)
            if target_settings is not None:
                settings.update(target_settings)
        groups.setdefault(transport, {})[instance] = {
            **settings,
            "adapter_kind": "fake",
        }
    paths = resolve(environ={"MEDRE_HOME": str(tmp_path)})
    config = parse_runtime_config(
        {
            "adapters": groups,
            "storage": {"backend": "sqlite", "path": str(tmp_path / "medre.sqlite")},
            "retry": {"enabled": False},
            # Injects through handle_ingress, the inline path a content
            # ceiling refuses; opt the lab config out.
            "content_ceiling": {"enabled": False},
            "routes": {
                "attribution": {
                    "source_adapters": ["source"],
                    "dest_adapters": ["target"],
                    "source_channel": SOURCE_CHANNEL,
                    "dest_channel": CHANNELS[target],
                    "source_origin_label": origin_label,
                    "policy": {"allowed_event_types": [event_kind]},
                }
            },
        },
        paths,
    )
    return RuntimeBuilder(config, paths).build()


@asynccontextmanager
async def _observe_delivery(app: MedreApp) -> AsyncIterator[AsyncMock]:
    destination = app.adapters["target"]
    deliver = AsyncMock(wraps=destination.deliver)
    with patch.object(destination, "deliver", deliver):
        try:
            await app.start()
            yield deliver
        finally:
            await app.stop()


def test_every_selected_provider_has_an_attribution_case() -> None:
    manifest = (
        Path(__file__).resolve().parents[1] / ".github/adapter-compatibility.json"
    )
    selected = {entry["transport"] for entry in json.loads(manifest.read_text())}
    assert CHANNELS.keys() == EXPECTED.keys() == selected


@pytest.mark.parametrize(
    ("target", "target_settings", "origin_label", "explicit_prefix"),
    [
        pytest.param(target, *args, id=f"{target}-{mode}")
        for target in sorted(EXPECTED)
        for mode, args in (
            ("default", ({}, "Source Room", None)),
            ("unlabeled", ({}, "", None)),
            ("disabled", ({"relay_prefix": ""}, "Source Room", "")),
            (
                "custom",
                (
                    {"relay_prefix": "<{origin_code}> {sender}: "},
                    "Source Room",
                    "<SC> Alice: ",
                ),
            ),
        )
    ]
    + [
        pytest.param(
            target, {"relay_prefix": None}, "Source Room", None, id=f"{target}-null"
        )
        for target in NULLABLE_PREFIX_TARGETS
    ],
)
async def test_simplex_origin_survives_runtime_registration_and_delivery(
    target, target_settings, origin_label, explicit_prefix, tmp_path
):
    app = _runtime_for(
        tmp_path, target, target_settings=target_settings, origin_label=origin_label
    )
    async with _observe_delivery(app) as deliver:
        event = make_smoke_event(
            app.adapters["source"], BODY, source_context=SOURCE_CHANNEL
        )
        assert event.source_native_ref is not None
        assert event.source_transport_id == "fake-profile:user:1:group:1:member:2"
        await app.pipeline_runner.handle_ingress(event)

        deliver.assert_awaited_once()
        assert deliver.await_args is not None
        result = deliver.await_args.args[0]
        field, default_prefix = EXPECTED[target]
        if not origin_label:
            default_prefix = default_prefix.replace("/Source Room", "")
        expected = (
            default_prefix if explicit_prefix is None else explicit_prefix
        ) + BODY
        if target == "matrix":
            from tests.helpers.matrix import matrix_payload_content

            content = matrix_payload_content(result)
            assert content["formatted_body"] == f"<p>{escape(expected)}</p>"
        else:
            content = result.payload
        assert content[field] == expected
        assert result.target_channel == CHANNELS[target]
        assert result.rendering_evidence is not None
        assert result.rendering_evidence.renderer == target
        assert app.storage is not None
        stored = await app.storage.get(event.event_id)
        assert stored is not None
        assert stored.source_native_ref == event.source_native_ref
        assert stored.source_transport_id == event.source_transport_id


# Pinned providers whose installed capability profile declares no attachment
# capability.  The list is pinned on purpose: providers gain the capability
# over time (chatmail already did), and each case asserts the declaration
# below so a flip fails loudly here instead of quietly retiring the only
# message.file ineligibility coverage at this seam.
ATTACHMENT_INELIGIBLE_TARGETS = ("bitchat", "irc", "lxmf", "meshcore", "meshtastic")


@pytest.mark.parametrize("target", ATTACHMENT_INELIGIBLE_TARGETS)
async def test_explicit_route_cannot_deliver_file_events_to_attachment_ineligible_target(
    target, tmp_path
):
    app = _runtime_for(tmp_path, target, event_kind=EventKind.MESSAGE_FILE)
    # The negative only demonstrates capability ineligibility while the built
    # target declares no attachment capability; a provider that gains the
    # capability must leave the list rather than keep a gate test green.
    assert app.adapters["target"]._capabilities.attachments is False
    async with _observe_delivery(app) as deliver:
        text = make_smoke_event(
            app.adapters["source"], BODY, source_context=SOURCE_CHANNEL
        )
        event = replace(text, event_kind=EventKind.MESSAGE_FILE)
        outcomes = await app.pipeline_runner.handle_ingress(event)

        deliver.assert_not_awaited()
        # The plan-level skip fires before rendering, so the refusal evidence
        # must be the capability suppression itself, not a renderer accident.
        assert len(outcomes) == 1
        outcome = outcomes[0]
        assert outcome.status == "skipped"
        assert outcome.failure_kind is DeliveryFailureKind.CAPABILITY_SUPPRESSED
        receipt = outcome.receipt
        assert receipt is not None
        assert receipt.status == "suppressed"
        assert receipt.failure_kind == "capability_suppressed"
        assert receipt.capability_field == "attachments"
        assert receipt.capability_level == "unsupported"


@pytest.mark.parametrize("target", ["telegram", "discord"])
async def test_explicit_route_cannot_deliver_system_audit_events(target, tmp_path):
    app = _runtime_for(tmp_path, target, event_kind=EventKind.SYSTEM_AUDIT)
    async with _observe_delivery(app) as deliver:
        text = make_smoke_event(
            app.adapters["source"], BODY, source_context=SOURCE_CHANNEL
        )
        event = replace(text, event_kind=EventKind.SYSTEM_AUDIT)
        outcomes = await app.pipeline_runner.handle_ingress(event)

        deliver.assert_not_awaited()
        # system.audit passes the capability gate as a passthrough kind, so
        # this refusal is not capability suppression: no renderer covers
        # system kinds, and the pipeline records a permanent renderer failure
        # before any adapter hand-off.
        assert len(outcomes) == 1
        outcome = outcomes[0]
        assert outcome.status == "permanent_failure"
        assert outcome.failure_kind is DeliveryFailureKind.RENDERER_FAILURE
        receipt = outcome.receipt
        assert receipt is not None
        assert receipt.status == "failed"
        assert receipt.failure_kind == "renderer_failure"


async def test_unresolved_reply_keeps_attribution_in_text_fallback(tmp_path):
    app = _runtime_for(tmp_path, "xmpp")
    async with _observe_delivery(app) as deliver:
        text = make_smoke_event(
            app.adapters["source"], BODY, source_context=SOURCE_CHANNEL
        )
        reply = EventRelation("reply", None, None, None, "Earlier message")
        await app.pipeline_runner.handle_ingress(replace(text, relations=(reply,)))

        deliver.assert_awaited_once()
        assert deliver.await_args is not None
        result = deliver.await_args.args[0]
        assert result.payload["body"] == (
            f"[SC] Alice/Source Room: [replying to: Earlier message] {BODY}"
        )
        assert result.fallback_applied is not None
