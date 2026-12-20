#!/usr/bin/env python3
"""Require the release-notes adapter table to match the compatibility manifest.

The release notes hand-copy the adapter compatibility snapshot: one table row
per manifest transport, carrying the pinned commit. Hand copies drift
silently while pins advance, so at release time the notes table is checked
against ``.github/adapter-compatibility.json``: the table must name exactly
the manifest's transports, once each, and every row must carry the manifest
``ref`` for that transport. A release whose own document cannot reproduce its
adapter snapshot is refused before any artifact is built.

Run from a release workflow, where the tag/version identity is validated
separately and the notes for the package version exist; every input is
overridable so the checks run offline against fixtures too.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]

_SHA = re.compile(r"[0-9a-f]{40}")
_TRANSPORT = re.compile(r"[a-z][a-z0-9_-]*")
# The table every release notes file carries since 0.1.1: one header row, a
# two-column delimiter row, then one ``| transport | `sha` |`` row per manifest
# transport.
_HEADER = re.compile(r"\|\s*Transport\s*\|\s*Merged commit\s*\|\s*\Z")
_SEPARATOR = re.compile(r"\|\s*:?-+:?\s*\|\s*:?-+:?\s*\|\s*\Z")
_SEPARATOR_LIKE = re.compile(r"\|[\s|:-]*\|\s*\Z")
_ROW = re.compile(
    r"\|\s*(?P<transport>[a-z][a-z0-9_-]*)\s*\|\s*`(?P<sha>[0-9a-f]{40})`\s*\|\s*\Z"
)


def read_project_version(pyproject_path: Path) -> str:
    """Read the PEP 621 project version from ``pyproject.toml``."""
    with pyproject_path.open("rb") as pyproject_file:
        pyproject = tomllib.load(pyproject_file)
    try:
        version = pyproject["project"]["version"]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"Unable to read project.version from {pyproject_path}"
        ) from exc
    if not isinstance(version, str) or not version:
        raise ValueError(f"Invalid project.version in {pyproject_path}")
    return version


def read_manifest_refs(manifest_path: Path) -> dict[str, str]:
    """Return the manifest's transport-to-ref mapping, refusing malformed pins."""
    with manifest_path.open(encoding="utf-8") as manifest_file:
        entries = json.load(manifest_file)
    if not isinstance(entries, list) or not entries:
        raise ValueError(
            f"The compatibility manifest {manifest_path} must be a non-empty list"
        )
    refs: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"Manifest entry in {manifest_path} is not an object")
        transport = entry.get("transport")
        ref = entry.get("ref")
        if not isinstance(transport, str) or _TRANSPORT.fullmatch(transport) is None:
            raise ValueError(
                f"Manifest entry in {manifest_path} has an invalid transport: "
                f"{transport!r}"
            )
        if not isinstance(ref, str) or _SHA.fullmatch(ref) is None:
            raise ValueError(
                f"Manifest pin for {transport} is not a full commit SHA: {ref!r}"
            )
        if transport in refs:
            raise ValueError(f"Manifest lists {transport} twice in {manifest_path}")
        refs[transport] = ref
    return refs


def extract_table_refs(notes_path: Path) -> dict[str, str]:
    """Return the release-notes table's transport-to-SHA mapping."""
    text = notes_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    headers = [index for index, line in enumerate(lines) if _HEADER.fullmatch(line)]
    if len(headers) != 1:
        raise ValueError(
            f"{notes_path} must carry exactly one adapter compatibility table "
            f"header, found {len(headers)}"
        )
    delimiter_index = headers[0] + 1
    if (
        delimiter_index >= len(lines)
        or _SEPARATOR.fullmatch(lines[delimiter_index]) is None
    ):
        raise ValueError(
            f"{notes_path} adapter compatibility table header must be followed "
            "immediately by a two-column delimiter row"
        )
    rows: dict[str, str] = {}
    for line in lines[delimiter_index + 1 :]:
        if _SEPARATOR_LIKE.fullmatch(line):
            raise ValueError(
                f"{notes_path} adapter compatibility table carries a duplicate "
                f"or misplaced delimiter row: {line!r}"
            )
        if not line.startswith("|"):
            break
        row = _ROW.fullmatch(line)
        if row is None:
            raise ValueError(
                f"{notes_path} table row does not carry a full commit SHA: {line!r}"
            )
        transport = row["transport"]
        if transport in rows:
            raise ValueError(f"{notes_path} lists {transport} twice in its table")
        rows[transport] = row["sha"]
    if not rows:
        raise ValueError(f"{notes_path} adapter compatibility table carries no rows")
    return rows


def validate_release_notes_manifest(
    pyproject_path: Path, manifest_path: Path, notes_path: Path
) -> str:
    """Require the notes table to equal the manifest refs; return the version."""
    version = read_project_version(pyproject_path)
    manifest_refs = read_manifest_refs(manifest_path)
    table_refs = extract_table_refs(notes_path)
    errors = []
    for transport, ref in manifest_refs.items():
        table_sha = table_refs.get(transport)
        if table_sha is None:
            errors.append(
                f"{notes_path} has no table row for {transport}; "
                f"the manifest pins {ref}"
            )
        elif table_sha != ref:
            errors.append(
                f"{notes_path} names {transport} {table_sha}, "
                f"but the manifest pins {ref}"
            )
    for transport in sorted(set(table_refs) - set(manifest_refs)):
        errors.append(
            f"{notes_path} names {transport}, which the manifest does not pin"
        )
    if errors:
        raise ValueError("\n".join(errors))
    return version


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pyproject",
        type=Path,
        default=_ROOT / "pyproject.toml",
        help="Path to pyproject.toml",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=_ROOT / ".github/adapter-compatibility.json",
        help="Path to the adapter compatibility manifest",
    )
    parser.add_argument(
        "--notes",
        type=Path,
        default=None,
        help="Path to the release notes (default: docs/changes/<version>.md)",
    )
    return parser.parse_args()


def main() -> int:
    """Run the release-notes manifest check."""
    args = parse_args()
    try:
        version = read_project_version(args.pyproject)
        notes_path = args.notes
        if notes_path is None:
            notes_path = args.pyproject.parent / "docs" / "changes" / f"{version}.md"
        validate_release_notes_manifest(args.pyproject, args.manifest, notes_path)
    except (OSError, json.JSONDecodeError, tomllib.TOMLDecodeError, ValueError) as exc:
        for line in str(exc).splitlines():
            print(f"::error::{line}", file=sys.stderr)
        return 1
    print(
        f"Release notes {notes_path} match the compatibility manifest "
        f"for version {version!r}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
