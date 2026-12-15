"""Docs contract: published-adapter coverage and Session prototype labeling.

The compatibility manifest (``.github/adapter-compatibility.json``) is the
provider authority. Every manifest provider must appear in the root README
adapters table, in the architecture cross-transport comparison, and in the
transport-profiles index. The unreleased Session prototype must stay labeled
as a prototype wherever docs mention it, so it can never read as a released
table entry.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_README_TEXT = (_ROOT / "README.md").read_text(encoding="utf-8")
_ARCHITECTURE_TEXT = (_ROOT / "docs" / "spec" / "architecture.md").read_text(
    encoding="utf-8"
)
_PROFILES_INDEX_TEXT = (
    _ROOT / "docs" / "spec" / "transport-profiles" / "README.md"
).read_text(encoding="utf-8")

_MANIFEST_PROVIDERS: list[dict[str, object]] = json.loads(
    (_ROOT / ".github" / "adapter-compatibility.json").read_text(encoding="utf-8")
)

#: Manifest transport id → display name used in the docs tables.
_DISPLAY_NAMES: dict[str, str] = {
    "bitchat": "Bitchat",
    "chatmail": "Chatmail",
    "discord": "Discord",
    "irc": "IRC",
    "lxmf": "LXMF",
    "matrix": "Matrix",
    "meshcore": "MeshCore",
    "meshtastic": "Meshtastic",
    "simplexchat": "SimpleX Chat",
    "telegram": "Telegram",
    "xmpp": "XMPP",
}


def _manifest_transports() -> list[str]:
    transports = [str(provider["transport"]) for provider in _MANIFEST_PROVIDERS]
    assert transports, "compatibility manifest must list at least one provider"
    return transports


@pytest.mark.parametrize("transport", sorted(set(_manifest_transports())))
def test_readme_adapters_table_covers_manifest_provider(transport: str) -> None:
    """Every manifest provider is listed in the root README adapters table."""
    repository = f"https://github.com/jeremiah-k/medre-adapter-{transport}"
    rows = _README_TEXT.split("## Adapters\n", 1)[1].split("\n## ", 1)[0]
    matches = re.findall(
        rf"^\|\s*\[[^\]]+\]\({re.escape(repository)}\)\s*\|", rows, re.MULTILINE
    )
    assert (
        len(matches) == 1
    ), f"README adapters table needs exactly one row for {transport}"


@pytest.mark.parametrize("transport", sorted(set(_manifest_transports())))
def test_architecture_comparison_covers_manifest_provider(transport: str) -> None:
    """Every manifest provider has a row in the architecture comparison table."""
    display = _DISPLAY_NAMES.get(transport)
    assert (
        display is not None
    ), f"test map needs a display name for manifest transport {transport!r}"
    row = re.compile(rf"^\|\s*{re.escape(display)}\s*\|", re.MULTILINE)
    assert row.search(
        _ARCHITECTURE_TEXT
    ), f"architecture comparison table misses {transport}"


@pytest.mark.parametrize("transport", sorted(set(_manifest_transports())))
def test_transport_profiles_index_covers_manifest_provider(transport: str) -> None:
    """Every manifest provider has a profile link in the profiles index."""
    display = _DISPLAY_NAMES.get(transport)
    assert (
        display is not None
    ), f"test map needs a display name for manifest transport {transport!r}"
    link = re.compile(
        rf"\[{re.escape(display)}\]\({re.escape(transport)}\.md\)", re.MULTILINE
    )
    assert link.search(
        _PROFILES_INDEX_TEXT
    ), f"transport-profiles index misses {transport}"


def test_architecture_labels_session_as_unreleased_prototype() -> None:
    """The architecture comparison calls out Session as an unreleased prototype."""
    assert "unreleased prototype adapter" in _ARCHITECTURE_TEXT
    assert "[Session transport profile](transport-profiles/session.md)" in (
        _ARCHITECTURE_TEXT
    )


def test_readme_labels_session_as_unpublished_prototype() -> None:
    """The root README Session note says the adapter is not a released entry."""
    assert "unpublished prototype" in _README_TEXT
    assert "not a released table entry" in _README_TEXT


def test_profiles_index_labels_session_as_not_released() -> None:
    """The profiles index keeps Session outside the curated provider set."""
    assert "Session prototype profile" in _PROFILES_INDEX_TEXT
    assert "not a released or curated provider yet" in _PROFILES_INDEX_TEXT


def test_readme_adapters_table_matches_manifest_exactly() -> None:
    rows = _README_TEXT.split("## Adapters\n", 1)[1].split("\n## ", 1)[0]
    listed = re.findall(
        r"^\|\s*\[[^\]]+\]\(https://github\.com/jeremiah-k/medre-adapter-([^/)]+)\)\s*\|",
        rows,
        re.MULTILINE,
    )
    assert sorted(listed) == sorted(_manifest_transports())
