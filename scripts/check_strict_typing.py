"""Run reproducible strict-mypy checks across MEDRE distributions.

Usage: python scripts/check_strict_typing.py [--workspace PATH] [--all]
[--manifest]

The default is a passing gate over the covered MEDRE source trees: core and
the matrix, meshtastic, meshcore, lxmf, xmpp, chatmail, simplexchat, and
bitchat adapters. --all is the same whole-tree audit spelled explicitly. The
compatibility manifest's telegram, discord, and irc distributions join the
gate once each declares its own [tool.mypy] section.
--manifest builds the audit workspace from the compatibility manifest's
pins instead of auditing whatever sibling trees happen to be supplied:
the running core repository is cloned at its own HEAD, and every manifest
distribution is fetched read-only from its remote at the pinned commit.
The default build root is a fresh temporary directory; --workspace
selects an empty build root, and the built path is printed so the
materialized trees stay inspectable after the run.
Every repository declares its typing semantics in its own pyproject.toml
under [tool.mypy] — strictness, its Python target, and per-module
exemptions for exactly that repository's optional transport SDKs — and
the checker runs mypy from each repository root so that configuration
applies. Any other unresolved import — including a misspelled
MEDRE-owned module — fails the gate instead of degrading to Any.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

_READY: dict[str, tuple[str, ...]] = {
    "medre": ("src/medre",),
    "medre-adapter-lxmf": ("src/medre",),
    "medre-adapter-meshcore": ("src/medre",),
    "medre-adapter-meshtastic": ("src/medre",),
    "medre-adapter-matrix": ("src/medre",),
    "medre-adapter-xmpp": ("src/medre",),
    "medre-adapter-chatmail": ("src/medre",),
    "medre-adapter-simplexchat": ("src/medre",),
    "medre-adapter-bitchat": ("src/medre",),
}
_CORE_ROOT = Path(__file__).resolve().parents[1]
_MANIFEST_PATH = _CORE_ROOT / ".github" / "adapter-compatibility.json"
_PIN_FIELDS = ("repository", "ref", "distribution")
_REMOTE_PATTERN = re.compile(r"^(git@[^:]+:|https?://[^/]+/)")
_COMMIT_SHA_PATTERN = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_SAFE_DISTRIBUTION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def _git(arguments: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"git {' '.join(arguments)} failed: {detail}")
    return result.stdout


def _manifest_pins(path: Path) -> list[dict[str, str]]:
    with path.open("rb") as stream:
        entries = json.load(stream)
    if not isinstance(entries, list):
        raise ValueError("the compatibility manifest must be a JSON array")
    pins: list[dict[str, str]] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"manifest entry {index} is not an object")
        pin: dict[str, str] = {}
        for field in _PIN_FIELDS:
            value = entry.get(field)
            if not isinstance(value, str) or not value:
                raise ValueError(f"manifest entry {index} lacks a {field} string")
            pin[field] = value
        if _COMMIT_SHA_PATTERN.fullmatch(pin["ref"]) is None:
            raise ValueError(f"manifest entry {index} ref is not a full commit SHA")
        if _SAFE_DISTRIBUTION_PATTERN.fullmatch(pin["distribution"]) is None:
            raise ValueError(
                f"manifest entry {index} distribution is not a single safe path segment"
            )
        pins.append(pin)
    return pins


def _pin_fetch_url(repository: str, origin: str) -> str:
    match = _REMOTE_PATTERN.match(origin)
    if match is None:
        raise ValueError(f"unsupported origin remote for pin fetches: {origin}")
    return f"{origin[: match.end()]}{repository}.git"


def _materialize_pinned_workspace(workspace: Path, pins: list[dict[str, str]]) -> None:
    """Clone core at its HEAD and check out every pin, verifying each HEAD.

    The fetch and checkout happen read-only; each distribution's HEAD is
    resolved after checkout and must equal the pinned commit, so a moved or
    rewritten ref can never pass silently.
    """
    workspace.mkdir(parents=True, exist_ok=True)
    origin = _git(["remote", "get-url", "origin"], _CORE_ROOT).strip()
    core = workspace / "medre"
    _git(["clone", "--quiet", str(_CORE_ROOT), str(core)])
    core_head = _git(["rev-parse", "HEAD"], cwd=core).strip()
    expected_core_head = _git(["rev-parse", "HEAD"], _CORE_ROOT).strip()
    if core_head != expected_core_head:
        raise RuntimeError(
            f"medre: cloned HEAD {core_head} is not the running checkout's "
            f"commit {expected_core_head}"
        )
    print(f"medre: {_CORE_ROOT} at {core_head}", flush=True)
    for pin in pins:
        target = workspace / pin["distribution"]
        _git(["init", "--quiet", str(target)])
        _git(
            ["remote", "add", "origin", _pin_fetch_url(pin["repository"], origin)],
            cwd=target,
        )
        _git(["fetch", "--depth", "1", "--quiet", "origin", pin["ref"]], cwd=target)
        _git(["checkout", "--detach", "--quiet", "FETCH_HEAD"], cwd=target)
        head = _git(["rev-parse", "HEAD"], cwd=target).strip()
        if head != pin["ref"]:
            raise RuntimeError(
                f"{pin['distribution']}: fetched HEAD {head} is not the pinned "
                f"commit {pin['ref']}"
            )
        print(f"{pin['distribution']}: {pin['repository']} at {pin['ref']}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=None)
    parser.add_argument("--all", action="store_true", help="audit whole source trees")
    parser.add_argument(
        "--manifest",
        action="store_true",
        help="build the audit workspace from the compatibility manifest pins",
    )
    args = parser.parse_args(argv)
    if args.manifest:
        if args.workspace is None:
            workspace = Path(tempfile.mkdtemp(prefix="medre-pinned-audit-"))
        else:
            workspace = args.workspace.resolve()
            if workspace.exists() and not workspace.is_dir():
                print(
                    f"pinned workspace must be a directory: {workspace}",
                    file=sys.stderr,
                )
                return 1
            if workspace.exists() and any(workspace.iterdir()):
                print(f"pinned workspace must be empty: {workspace}", file=sys.stderr)
                return 1
        try:
            pins = _manifest_pins(_MANIFEST_PATH)
            _materialize_pinned_workspace(workspace, pins)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"pinned workspace build failed: {exc}", file=sys.stderr)
            return 1
        print(f"pinned workspace: {workspace}", flush=True)
    else:
        workspace = (
            args.workspace
            if args.workspace is not None
            else Path(__file__).resolve().parents[2]
        ).resolve()
    core = workspace / "medre"
    targets = {name: ("src/medre",) for name in _READY} if args.all else _READY
    result = 0
    for name, paths in targets.items():
        repo = workspace / name
        if not repo.is_dir():
            print(f"{name}: repository missing at {repo}", file=sys.stderr)
            result = 1
            continue
        config = repo / "pyproject.toml"
        try:
            with config.open("rb") as stream:
                project = tomllib.load(stream)
            tool = project.get("tool", {})
            mypy = tool.get("mypy", {}) if isinstance(tool, dict) else {}
            if not isinstance(mypy, dict) or mypy.get("strict") is not True:
                raise ValueError("[tool.mypy] must explicitly enable strict mode")
        except (OSError, ValueError) as exc:
            print(f"{name}: invalid typing configuration: {exc}", file=sys.stderr)
            result = 1
            continue
        src_paths = [str(repo / "src")]
        if repo != core:
            src_paths.append(str(core / "src"))
        env = os.environ.copy()
        # Workspace roots come first so caller-provided stub paths cannot
        # shadow the trees under check; caller entries remain searchable.
        caller_paths = env.get("MYPYPATH", "")
        if caller_paths:
            src_paths.append(caller_paths)
        env["MYPYPATH"] = os.pathsep.join(src_paths)
        print(f"\n== {name} ==", flush=True)
        # The repository's own [tool.mypy] supplies the semantics; mypy
        # must use that exact file rather than discover another configuration.
        check = subprocess.run(
            [
                sys.executable,
                "-m",
                "mypy",
                "--config-file",
                str(config),
                "--no-incremental",
                *paths,
            ],
            cwd=repo,
            env=env,
            check=False,
        )
        result |= int(check.returncode != 0)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
