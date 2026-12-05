"""Default relay prefixes use projected facts and a destination display policy."""

import pytest

from medre.core.rendering.attribution import (
    RelayAttribution,
    format_default_relay_prefix,
)


@pytest.mark.parametrize(
    ("source", "target", "origin", "compact", "expected", "template"),
    [
        (
            "simplexchat",
            "matrix",
            "East",
            False,
            "[SC] é🚀abcdef/East: ",
            "[SC] {sender}/{origin_label}: ",
        ),
        ("matrix", "bitchat", "", False, "[MA] é🚀abcdef: ", "[MA] {sender}: "),
        ("matrix", "matrix", "East", False, "é🚀abcdef: ", "{sender}: "),
        (None, "telegram", "East", False, "é🚀abcdef: ", "{sender}: "),
        ("custom", "telegram", "East", False, "é🚀abcdef: ", "{sender}: "),
        (
            "irc",
            "matrix",
            "East",
            False,
            "[IR] é🚀abcdef/East: ",
            "[IR] {sender}/{origin_label}: ",
        ),
        ("irc", "bitchat", "", False, "[IR] é🚀abcdef: ", "[IR] {sender}: "),
        ("irc", "irc", "East", False, "é🚀abcdef: ", "{sender}: "),
        (
            "simplexchat",
            "meshtastic",
            "East",
            True,
            "[SC] é🚀abc/East: ",
            "[SC] {sender5}/{origin_label}: ",
        ),
        ("meshtastic", "meshtastic", "East", True, "AB: ", "{sender_short}: "),
        (None, "meshtastic", "East", True, "AB: ", "{sender_short}: "),
    ],
)
def test_default_prefix_uses_origin_and_destination_sender_rules(
    source, target, origin, compact, expected, template
):
    attr = RelayAttribution(
        source_platform=source,
        source_sender_label="é🚀abcdef",
        source_sender_short_label="AB",
        source_origin_label=origin,
    )
    result = format_default_relay_prefix(
        attr, target_platform=target, compact_sender=compact
    )
    assert result.rendered_prefix == expected
    assert result.template_used == template
    assert result.formatting_error is None


def test_default_prefix_falls_back_to_a_printable_identifier():
    attr = RelayAttribution(
        source_platform="simplexchat",
        source_sender_label="\n",
        source_sender_short_label=" ",
        source_sender_id="\x00",
        source_transport="native-sender",
        source_adapter_id="source",
        source_native_message_id="$event",
    )
    result = format_default_relay_prefix(attr, target_platform="matrix")
    assert result.rendered_prefix == "[SC] native-sender: "
    assert result.variables_used == ("sender",)
    assert attr.source_native_message_id == "$event"
    assert attr.source_sender_label == "\n"


def test_compact_default_uses_available_full_sender_if_short_label_is_missing():
    result = format_default_relay_prefix(
        RelayAttribution(source_sender_label="Alice"),
        target_platform="meshtastic",
        compact_sender=True,
    )
    assert result.rendered_prefix == "Alice: "


def test_default_prefix_omits_attribution_when_no_sender_resolves():
    result = format_default_relay_prefix(
        RelayAttribution(source_platform="matrix", source_origin_label="East"),
        target_platform="bitchat",
    )
    assert result.rendered_prefix == ""
    assert not result.variables_used


@pytest.mark.parametrize("label", ["   ", "East\nRoom", "\x07"])
def test_default_prefix_omits_unusable_origin_label_without_rewriting_it(label):
    attr = RelayAttribution(
        source_platform="matrix", source_sender_label="Sam", source_origin_label=label
    )
    result = format_default_relay_prefix(attr, target_platform="meshcore")
    assert result.rendered_prefix == "[MA] Sam: "
    assert result.template_used == "[MA] {sender}: "
    assert attr.source_origin_label == label
