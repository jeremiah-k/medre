# medre-test-tier: compatibility
"""Fixture-shape contract for provider conformance fixtures.

Validates every ``tests/conformance/fixtures/<provider>/`` directory
against the shared version-1 fixture shape without importing adapter code:

* each fixture's ``adapter`` field matches its directory (provider) name;
* required fields are present with valid types;
* ``name`` values are unique per directory;
* ``expected`` carries the required keys with valid
  ``relations_count``/``first_relation`` consistency.

Discovery is filesystem-driven: a provider fixture directory added by
another lane is validated automatically on the next run. Assertions target
fixture content, never source text.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from .fixtures.loader import load_all_fixtures

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

REQUIRED_EXPECTED_KEYS = (
    "event_kind",
    "source_adapter",
    "source_transport_id",
    "source_channel_id",
    "source_native_ref",
    "payload_shape",
    "relations_count",
    "metadata_has_native",
    "expected_metadata",
)

REF_IDENTITY_KEYS = ("adapter", "native_channel_id", "native_message_id")


def _provider_directories() -> list[str]:
    """Return provider directory names that hold JSON fixtures, sorted.

    Non-directory entries (``loader.py``, ``__init__.py``) and cache
    directories hold no fixtures and are excluded.
    """
    return sorted(
        entry.name
        for entry in FIXTURES_DIR.iterdir()
        if entry.is_dir() and any(entry.glob("*.json"))
    )


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _is_channel_id(value: Any) -> bool:
    """Channel identities are a non-empty string or ``None`` (no concept)."""
    return value is None or _is_nonempty_str(value)


def _fail(provider: str, name: Any, problem: str) -> None:
    pytest.fail(f"fixtures/{provider}/{name!r}: {problem}")


def _validate_native_ref(provider: str, name: str, ref: Any, label: str) -> None:
    """A native reference names adapter, channel (or None), and message."""
    if not isinstance(ref, dict):
        _fail(provider, name, f"{label} must be an object")
    missing = [key for key in REF_IDENTITY_KEYS if key not in ref]
    if missing:
        _fail(provider, name, f"{label} is missing keys: {missing}")
    if not _is_nonempty_str(ref["adapter"]):
        _fail(provider, name, f"{label}.adapter must be a non-empty string")
    if not _is_channel_id(ref["native_channel_id"]):
        _fail(
            provider,
            name,
            f"{label}.native_channel_id must be a non-empty string or null",
        )
    if not _is_nonempty_str(ref["native_message_id"]):
        _fail(provider, name, f"{label}.native_message_id must be a non-empty string")
    if not _is_channel_id(ref.get("native_thread_id")):
        _fail(
            provider,
            name,
            f"{label}.native_thread_id must be a non-empty string or null",
        )


def _validate_expected(provider: str, name: str, expected: Any) -> None:
    if not isinstance(expected, dict):
        _fail(provider, name, "'expected' must be an object")
    missing = [key for key in REQUIRED_EXPECTED_KEYS if key not in expected]
    if missing:
        _fail(provider, name, f"'expected' is missing keys: {missing}")
    if not _is_nonempty_str(expected["event_kind"]):
        _fail(provider, name, "'expected.event_kind' must be a non-empty string")
    for key in ("source_adapter", "source_transport_id"):
        if not _is_nonempty_str(expected[key]):
            _fail(provider, name, f"'expected.{key}' must be a non-empty string")
    if not _is_channel_id(expected["source_channel_id"]):
        _fail(
            provider,
            name,
            "'expected.source_channel_id' must be a non-empty string or null",
        )
    _validate_native_ref(
        provider, name, expected["source_native_ref"], "expected.source_native_ref"
    )
    if not isinstance(expected["payload_shape"], dict):
        _fail(provider, name, "'expected.payload_shape' must be an object")
    if not isinstance(expected["expected_metadata"], dict):
        _fail(provider, name, "'expected.expected_metadata' must be an object")
    if not isinstance(expected["metadata_has_native"], bool):
        _fail(provider, name, "'expected.metadata_has_native' must be a boolean")
    count = expected["relations_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        _fail(provider, name, "'expected.relations_count' must be a non-negative int")
    first = expected.get("first_relation")
    if count > 0:
        if not isinstance(first, dict):
            _fail(
                provider,
                name,
                "'expected.first_relation' is required when relations_count > 0",
            )
        if not _is_nonempty_str(first.get("relation_type")):
            _fail(
                provider,
                name,
                "'first_relation.relation_type' must be a non-empty string",
            )
        if "key" in first and not isinstance(first["key"], str):
            _fail(provider, name, "'first_relation.key' must be a string")
        _validate_native_ref(
            provider,
            name,
            first.get("target_native_ref"),
            "first_relation.target_native_ref",
        )
    elif "first_relation" in expected:
        _fail(
            provider,
            name,
            "'expected.first_relation' must be omitted when relations_count is 0",
        )


def _validate_fixture(provider: str, fixture: Any, seen: set[str]) -> None:
    if not isinstance(fixture, dict):
        _fail(provider, repr(fixture), "fixture must be a JSON object")
    name = fixture.get("name")
    if not _is_nonempty_str(name):
        _fail(provider, name, "'name' must be a non-empty string")
    if name in seen:
        _fail(provider, name, "duplicate fixture name within the provider directory")
    seen.add(name)
    version = fixture.get("fixture_version")
    if type(version) is not int or version != 1:
        _fail(provider, name, "'fixture_version' must be 1")
    if fixture.get("adapter") != provider:
        _fail(
            provider,
            name,
            f"'adapter' must equal the directory name {provider!r}",
        )
    if not _is_nonempty_str(fixture.get("description")):
        _fail(provider, name, "'description' must be a non-empty string")
    if not isinstance(fixture.get("native_input"), dict):
        _fail(provider, name, "'native_input' must be an object")
    if not isinstance(fixture.get("decode_context"), dict):
        _fail(provider, name, "'decode_context' must be an object")
    _validate_expected(provider, name, fixture.get("expected"))


class TestProviderFixtureShapeContract:
    """Every provider fixture directory satisfies the shared shape."""

    @pytest.mark.parametrize("provider", _provider_directories())
    def test_provider_fixtures_match_version_one_shape(self, provider: str) -> None:
        try:
            fixtures = load_all_fixtures(provider)
        except json.JSONDecodeError as exc:
            pytest.fail(f"fixtures/{provider}: fixture is not valid JSON: {exc}")
        assert (FIXTURES_DIR / provider / "__init__.py").is_file(), (
            f"fixtures/{provider}: provider fixture directory must include "
            "an __init__.py"
        )
        assert fixtures, (
            f"fixtures/{provider}: provider directory must contain at least "
            "one JSON fixture"
        )
        seen: set[str] = set()
        for fixture in fixtures:
            _validate_fixture(provider, fixture, seen)


def test_every_provider_has_a_complete_floor_and_ingress_fixtures() -> None:
    root = FIXTURES_DIR.parents[2]
    profiles = root / "docs/spec/transport-profiles"
    manifest = json.loads(
        (root / ".github/adapter-compatibility.json").read_text(encoding="utf-8")
    )
    # Do not derive coverage from the headings under test: removing a whole
    # profile or its floor must not make its fixture obligation disappear.
    required = {row["transport"] for row in manifest} | {"session"}
    assert set(_provider_directories()) == required
    headings = [
        "### Native admission",
        "### Startup suppression",
        "### Destination and relation identity",
        "### Cancellation, retry, and uncertain outcomes",
        "### Evidence ceiling",
    ]
    for provider in sorted(required):
        lines = (profiles / f"{provider}.md").read_text(encoding="utf-8").splitlines()
        assert lines.count("## Contract floor") == 1, provider
        floor = lines[lines.index("## Contract floor") + 1 :]
        end = next(
            (i for i, line in enumerate(floor) if line.startswith("## ")), len(floor)
        )
        assert [
            line for line in floor[:end] if line.startswith("### ")
        ] == headings, provider


@pytest.mark.parametrize("version", [True, 1.0, "1", None, 2])
def test_fixture_version_requires_exact_integer(version: object) -> None:
    fixture = load_all_fixtures("matrix")[0]
    fixture["fixture_version"] = version
    with pytest.raises(pytest.fail.Exception, match="fixture_version"):
        _validate_fixture("matrix", fixture, set())


@pytest.mark.parametrize("thread", [True, 42, "", []])
def test_fixture_native_thread_identity_is_typed(thread: object) -> None:
    fixture = load_all_fixtures("telegram")[0]
    fixture["expected"]["source_native_ref"]["native_thread_id"] = thread
    with pytest.raises(pytest.fail.Exception, match="native_thread_id"):
        _validate_fixture("telegram", fixture, set())
