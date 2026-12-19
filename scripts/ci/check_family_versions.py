#!/usr/bin/env python3
"""Enforce the family version level core announces over pinned adapters.

Every adapter pinned in the compatibility manifest sits at the major.minor
level of core's own package version. An adapter above that level is an
unauthorized family bump and fails this check unless the owner-set train
marker authorizes the higher level; an adapter below core's level is a
straggler outside the family contract. An absent or stale marker means
strict major.minor equality. The marker file is written by the owner at
train authorization and removed once core reaches the authorized level;
no code path in this repository creates, updates, or deletes it.

Adapter versions are read from each pinned commit's ``pyproject.toml``
through the GitHub contents API, so the manifest pins remain the only
source of truth and nothing is cached between runs.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

_ROOT = Path(__file__).resolve().parents[2]
_MANIFEST = _ROOT / ".github/adapter-compatibility.json"
_MARKER = _ROOT / ".github/family-train-marker.json"
_PYPROJECT = _ROOT / "pyproject.toml"

_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
_SHA = re.compile(r"[0-9a-f]{40}")
_TRANSPORT = re.compile(r"[a-z][a-z0-9_-]*")

# Canonical PEP 440 public versions in the family's three-component
# namespace, plus bare "major.minor" levels used by the train marker.
_VERSION = re.compile(
    r"(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)"
    r"(?:\.(?:0|[1-9][0-9]*))?"
    r"(?:(?:a|b|rc)(?:0|[1-9][0-9]*))?"
    r"(?:\.post(?:0|[1-9][0-9]*))?"
    r"(?:\.dev(?:0|[1-9][0-9]*))?\Z"
)
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_MARKER_FIELDS = frozenset({"authorized_level", "authorized_by", "date"})
# Marker levels are bare "major.minor" authorizations, never full versions.
_MARKER_LEVEL = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")


@dataclass(frozen=True)
class TrainMarker:
    """Owner authorization for one family train level."""

    level: tuple[int, int]
    authorized_by: str
    date: str


def format_level(level: tuple[int, int]) -> str:
    return f"{level[0]}.{level[1]}"


def parse_level(text: str, *, what: str) -> tuple[int, int]:
    """Return the (major, minor) level of a version or marker level string."""
    match = _VERSION.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise ValueError(f"{what} is not a supported family version: {text!r}")
    return int(match["major"]), int(match["minor"])


def read_core_level(pyproject_path: Path) -> tuple[str, tuple[int, int]]:
    """Read core's own ``project.version`` and its family level."""
    try:
        metadata = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"cannot parse {pyproject_path}") from exc
    version = metadata.get("project", {}).get("version")
    if not isinstance(version, str) or not version:
        raise ValueError(f"cannot read project.version from {pyproject_path}")
    return version, parse_level(version, what=f"core project.version {version!r}")


def read_train_marker(marker_path: Path) -> TrainMarker | None:
    """Return the owner-set train marker, or ``None`` when it is absent."""
    try:
        raw = marker_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"train marker {marker_path} is not valid JSON") from exc
    if not isinstance(payload, dict) or set(payload) != _MARKER_FIELDS:
        raise ValueError(
            f"train marker {marker_path} must set exactly " f"{sorted(_MARKER_FIELDS)}"
        )
    level_text, authorized_by, date_text = (
        payload["authorized_level"],
        payload["authorized_by"],
        payload["date"],
    )
    if not all(
        isinstance(field, str) for field in (level_text, authorized_by, date_text)
    ):
        raise ValueError(f"train marker {marker_path} fields must be strings")
    if _MARKER_LEVEL.fullmatch(level_text) is None:
        raise ValueError(
            f"train marker {marker_path} authorized_level must be a bare "
            f"major.minor level such as 0.4, got {level_text!r}"
        )
    if not authorized_by or any(character.isspace() for character in authorized_by):
        raise ValueError(
            f"train marker {marker_path} authorized_by must be one owner identity"
        )
    if _DATE.fullmatch(date_text) is None:
        raise ValueError(
            f"train marker {marker_path} date must be YYYY-MM-DD, got {date_text!r}"
        )
    try:
        date.fromisoformat(date_text)
    except ValueError as exc:
        raise ValueError(
            f"train marker {marker_path} date {date_text!r} is not a calendar date"
        ) from exc
    return TrainMarker(
        level=parse_level(
            level_text, what=f"train marker authorized_level {level_text!r}"
        ),
        authorized_by=authorized_by,
        date=date_text,
    )


def read_manifest(manifest_path: Path) -> list[dict[str, Any]]:
    """Read pinned adapter entries, validating the fields this check uses."""
    try:
        entries = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"compatibility manifest {manifest_path} is not valid JSON"
        ) from exc
    if not isinstance(entries, list) or not entries:
        raise ValueError("compatibility manifest must be a nonempty list")
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("each compatibility entry must be an object")
        transport = entry.get("transport")
        repository = entry.get("repository")
        ref = entry.get("ref")
        if (
            not isinstance(transport, str)
            or _TRANSPORT.fullmatch(transport) is None
            or transport in seen
        ):
            raise ValueError(f"invalid or duplicate transport: {transport!r}")
        seen.add(transport)
        if not isinstance(repository, str) or _REPOSITORY.fullmatch(repository) is None:
            raise ValueError(f"invalid repository for {transport}: {repository!r}")
        if not isinstance(ref, str) or _SHA.fullmatch(ref) is None:
            raise ValueError(
                f"family version checks require full commit SHAs; {transport} "
                f"pins {ref!r}"
            )
    return entries


def _github_json(endpoint: str) -> Any:
    try:
        result = subprocess.run(
            ["gh", "api", endpoint],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return json.loads(result.stdout)
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        OSError,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError(f"cannot read {endpoint} through gh") from exc


def fetch_pyproject_text(repository: str, ref: str) -> str:
    """Read ``pyproject.toml`` exactly at the pinned commit through gh."""
    payload = _github_json(
        f"repos/{repository}/contents/pyproject.toml?ref={quote(ref, safe='')}"
    )
    if (
        not isinstance(payload, dict)
        or payload.get("encoding") != "base64"
        or not isinstance(payload.get("content"), str)
    ):
        raise ValueError(f"{repository}: no readable pyproject.toml at {ref}")
    try:
        return base64.b64decode(payload["content"]).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"{repository}: undecodable pyproject.toml at {ref}") from exc


def resolve_adapter_versions(
    entries: list[dict[str, Any]],
    *,
    fetch: Any = fetch_pyproject_text,
) -> list[dict[str, Any]]:
    """Resolve each pinned adapter's version from its own pinned commit."""
    resolved: list[dict[str, Any]] = []
    for entry in entries:
        version: Any = None
        try:
            text = fetch(entry["repository"], entry["ref"])
            metadata = tomllib.loads(text)
            version = metadata.get("project", {}).get("version")
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(
                f"{entry['transport']}: pinned commit {entry['ref']} carries an "
                "unreadable pyproject.toml"
            ) from exc
        if not isinstance(version, str) or not version:
            raise ValueError(
                f"{entry['transport']}: pinned commit {entry['ref']} has no "
                "project.version"
            )
        resolved.append(
            {
                **entry,
                "version": version,
                "level": parse_level(
                    version, what=f"{entry['transport']} version {version!r}"
                ),
            }
        )
    return resolved


def family_violations(
    core_level: tuple[int, int],
    marker: TrainMarker | None,
    adapters: list[dict[str, Any]],
) -> list[str]:
    """List every family-level violation across the pinned adapters."""
    violations: list[str] = []
    if marker is not None and marker.level <= core_level:
        violations.append(
            f"stale train marker: authorized level {format_level(marker.level)} "
            f"does not exceed the family level {format_level(core_level)} core "
            "announces; the owner removes the consumed marker file"
        )
    ceiling = marker.level if marker is not None else core_level
    for adapter in adapters:
        level = adapter["level"]
        transport = adapter["transport"]
        version = adapter["version"]
        if level > ceiling:
            if marker is None:
                violations.append(
                    f"{transport}: version {version} exceeds the family level "
                    f"{format_level(core_level)} core announces and no train "
                    "marker authorizes a higher level; only the owner sets "
                    ".github/family-train-marker.json"
                )
            else:
                violations.append(
                    f"{transport}: version {version} exceeds the authorized "
                    f"train level {format_level(marker.level)}"
                )
        elif level < core_level:
            violations.append(
                f"{transport}: version {version} is below the family level "
                f"{format_level(core_level)} core announces"
            )
    return violations


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pyproject", type=Path, default=_PYPROJECT, help="Core pyproject.toml"
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=_MANIFEST,
        help="Adapter compatibility manifest with full SHA pins",
    )
    parser.add_argument(
        "--marker",
        type=Path,
        default=_MARKER,
        help="Owner-set family train marker (absent means strict equality)",
    )
    return parser.parse_args()


def main() -> int:
    """Run the family version check."""
    args = parse_args()
    try:
        core_version, core_level = read_core_level(args.pyproject)
        marker = read_train_marker(args.marker)
        adapters = resolve_adapter_versions(read_manifest(args.manifest))
    except (OSError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    violations = family_violations(core_level, marker, adapters)
    if violations:
        for violation in violations:
            print(f"::error::{violation}", file=sys.stderr)
        return 1
    marker_note = (
        f"train marker {format_level(marker.level)} authorized by "
        f"{marker.authorized_by} on {marker.date}"
        if marker is not None
        else "no train marker; strict family equality"
    )
    print(
        f"Family level {format_level(core_level)} (core {core_version}) covers "
        f"{len(adapters)} pinned adapters; {marker_note}."
    )
    for adapter in sorted(adapters, key=lambda entry: entry["transport"]):
        print(
            f"  {adapter['transport']}: {adapter['version']} at "
            f"{adapter['ref'][:12]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
