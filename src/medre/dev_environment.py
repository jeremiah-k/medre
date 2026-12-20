"""Checkout development orchestration; uv retains dependency resolution ownership.

The tracked compatibility snapshot supplies repeatable defaults. Local profiles
and command-line overrides select experiments without editing release metadata.
"""

from __future__ import annotations

import argparse
import importlib.metadata as metadata
import json
import os
import platform
import re
import shutil
import site
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Mapping, Set
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, cast
from urllib.parse import urlsplit
from urllib.request import url2pathname

from packaging.markers import Marker
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name

from medre.config._yaml import StrictYAMLError, parse_yaml_config
from medre.tool_management import (
    ToolManagementError,
    load_sources,
    package_name,
    selected_source,
)

# Subprocess deadlines. Git probes and the offline check child read local
# state and must fail closed quickly; uv resolves and downloads a locked
# developer graph and pytest runs a whole adapter suite, so those bounds are
# deliberately generous and never kill ordinary work.
GIT_PROBE_TIMEOUT = 30.0
GIT_DIFF_TIMEOUT = 120.0
UV_CHECK_TIMEOUT = 120.0
UV_SYNC_TIMEOUT = 1800.0
PYTEST_TIMEOUT = 3600.0

# Evidence artifacts are retained verbatim up to this size; a larger working
# tree diff is truncated with an explicit marker instead of filling the disk.
EVIDENCE_PATCH_LIMIT = 1 << 20

# Evidence files are created exclusively: a rerun must never overwrite the
# record of an earlier run, so the operator chooses a fresh directory.
EVIDENCE_ARTIFACTS = (
    "adapter-checkout.txt",
    "adapter-commit.txt",
    "adapter-working-tree.patch",
    "adapter-working-tree-status.txt",
)


class DevelopmentTimeoutError(ToolManagementError):
    """A bounded development subprocess exceeded its deadline."""


def checkout_root(project: str | None = None) -> Path:
    """Locate a MEDRE checkout, independently of the executing installation."""
    start = Path(project).expanduser().resolve() if project else Path.cwd()
    candidates = [start] if project else [start, *start.parents]
    for root in candidates:
        metadata = root / "pyproject.toml"
        if not metadata.is_file():
            continue
        document = tomllib.loads(metadata.read_text(encoding="utf-8"))
        if (
            document.get("project", {}).get("name") == "medre"
            and (root / "uv.lock").is_file()
            and (root / ".github/adapter-compatibility.json").is_file()
        ):
            for parent in root.parents:
                parent_metadata = parent / "pyproject.toml"
                if parent_metadata.is_file():
                    settings = tomllib.loads(
                        parent_metadata.read_text(encoding="utf-8")
                    )
                    if "workspace" in settings.get("tool", {}).get("uv", {}):
                        raise ToolManagementError(
                            "Use a standalone MEDRE checkout outside a parent uv workspace; uv workspaces share environment and lock ownership."
                        )
            if (root / ".venv").resolve() != root / ".venv":
                raise ToolManagementError(
                    "The checkout's .venv must not be a symlink to another environment."
                )
            return root
        # Do not walk through another project's metadata into an unrelated root.
        break
    raise ToolManagementError(
        "Run from a MEDRE checkout, or pass --project PATH to that checkout."
    )


def _local_path(value: str, relative_to: Path) -> Path:
    path = Path(value).expanduser()
    return (relative_to / path).resolve() if not path.is_absolute() else path.resolve()


_SELECTION_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")


def _selection_alias(selection: str) -> str:
    """Return the source alias, independent of extras or a version pin."""
    match = _SELECTION_NAME.match(selection)
    if match is None:
        raise ToolManagementError(f"Invalid adapter selection: {selection!r}.")
    return match[0]


def _parse_requirement(requirement: str) -> Requirement:
    try:
        return Requirement(requirement)
    except InvalidRequirement as exc:
        raise ToolManagementError(
            "The selected adapter requirement is not valid PEP 508 syntax."
        ) from exc


def _marker_active(requirement: Requirement) -> bool:
    return requirement.marker is None or requirement.marker.evaluate()


class SnapshotSource(NamedTuple):
    requirement: str
    python_minor: int


def _snapshot_sources(root: Path) -> dict[str, SnapshotSource]:
    entries = json.loads((root / ".github/adapter-compatibility.json").read_text())
    if not isinstance(entries, list) or not entries:
        raise ToolManagementError("The compatibility snapshot must contain adapters.")
    result = {}
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not {"transport", "distribution", "repository", "ref"} <= entry.keys()
        ):
            raise ToolManagementError(
                "The compatibility snapshot has an invalid entry."
            )
        if any(
            entry.get(name) is not None and not isinstance(entry[name], str)
            for name in ("extras", "python_requires")
        ) or not isinstance(entry.get("local_integration", False), bool):
            raise ToolManagementError(
                "The compatibility snapshot has invalid metadata."
            )
        alias, distribution, repo, ref = (
            entry["transport"],
            entry["distribution"],
            entry["repository"],
            entry["ref"],
        )
        if (
            not isinstance(alias, str)
            or not re.fullmatch(r"[a-z][a-z0-9_-]*", alias)
            or not isinstance(repo, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
            or not isinstance(ref, str)
            or not re.fullmatch(r"[0-9a-f]{40}", ref)
            or not isinstance(distribution, str)
            or not re.fullmatch(
                r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", distribution
            )
            or alias in result
        ):
            raise ToolManagementError(
                "The compatibility snapshot requires unique aliases and full commit SHAs; "
                "repository slugs and bare distribution names must also be valid."
            )
        package_name(distribution)
        floor = entry.get("python_requires") or ">=3.0"
        match = re.fullmatch(r">=\s*3\.(0|[1-9][0-9]*)", floor)
        if match is None:
            raise ToolManagementError(
                "Compatibility snapshot python_requires must be a minimum minor such as >=3.13."
            )
        result[alias] = SnapshotSource(
            f"{distribution} @ git+https://github.com/{repo}.git@{ref}", int(match[1])
        )
    if not result:
        raise ToolManagementError("The compatibility snapshot must contain adapters.")
    return result


def _truncate_evidence(
    content: bytes,
    limit: int,
    filename: str,
    *,
    original_size: int | None = None,
) -> bytes:
    """Bound an evidence artifact, marking the cut so it is never mistaken."""
    total = len(content) if original_size is None else original_size
    if total <= limit:
        return content[:total]
    marker = (
        f"\n[medre] truncated {filename}: {total} bytes exceed the "
        f"{limit}-byte evidence limit.\n"
    ).encode("utf-8")
    return content[:limit] + marker


def _capture_git_probe(checkout: Path, arguments: list[str], timeout: float) -> bytes:
    """Run one bounded metadata probe and return its complete stdout."""
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), *arguments],
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise DevelopmentTimeoutError(
            f"Timed out recording adapter Git state at {checkout}; the Git probe exceeded {timeout:.0f}s."
        ) from None
    if result.returncode:
        raise ToolManagementError(
            f"Cannot record adapter Git state at {checkout}; check that this is a Git checkout."
        )
    return result.stdout


def _git_tracks(checkout: Path, candidate: Path) -> bool | None:
    """Return whether Git tracks ``candidate``; ``None`` when unclassifiable.

    ``ls-files --error-unmatch`` exits 0 for a tracked path, 1 when nothing
    under it is tracked, and anything else (no repository, a timeout, a lost
    path) leaves no classification the caller could act on.
    """
    try:
        result = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                str(checkout),
                "ls-files",
                "--error-unmatch",
                "--",
                candidate.relative_to(checkout).as_posix(),
            ],
            capture_output=True,
            check=False,
            timeout=GIT_PROBE_TIMEOUT,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if result.returncode not in (0, 1):
        return None
    return result.returncode == 0


def _capture_git_diff(checkout: Path, timeout: float) -> tuple[bytes, int]:
    """Capture at most one byte past the evidence cap, without buffering it all."""
    with tempfile.TemporaryFile() as capture:
        try:
            result = subprocess.run(
                ["git", "-C", str(checkout), "diff", "--binary", "HEAD"],
                stdout=capture,
                stderr=subprocess.PIPE,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise DevelopmentTimeoutError(
                f"Timed out recording adapter Git state at {checkout}; the Git probe exceeded {timeout:.0f}s."
            ) from None
        if result.returncode:
            raise ToolManagementError(
                f"Cannot record adapter Git state at {checkout}; check that this is a Git checkout."
            )
        capture.seek(0, os.SEEK_END)
        size = capture.tell()
        capture.seek(0)
        return capture.read(EVIDENCE_PATCH_LIMIT + 1), size


def _write_evidence(directory: Path, artifacts: dict[str, bytes]) -> None:
    """Create one complete evidence set, refusing to overwrite an earlier run."""
    existing = [
        filename for filename in EVIDENCE_ARTIFACTS if (directory / filename).exists()
    ]
    if existing:
        raise ToolManagementError(
            f"Adapter evidence already exists in {directory}; choose a new --evidence-dir."
        )
    created: list[Path] = []
    try:
        for filename in EVIDENCE_ARTIFACTS:
            path = directory / filename
            with path.open("xb") as stream:
                created.append(path)
                stream.write(artifacts[filename])
    except FileExistsError as exc:
        for path in created:
            path.unlink(missing_ok=True)
        raise ToolManagementError(
            f"Adapter evidence already exists in {directory}; choose a new --evidence-dir."
        ) from exc
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class DevEnvironment:
    """A fully validated local selection, ready to turn into uv commands."""

    root: Path
    sources: dict[str, str]
    adapters: list[str]
    editable: dict[str, Path]
    sdk: bool
    snapshot: dict[str, SnapshotSource]
    editable_python: dict[str, int]
    profile_path: Path | None = None
    catalog_path: Path | None = None
    python_override: str | None = None

    @property
    def python(self) -> Path:
        return (
            self.root
            / ".venv"
            / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        )

    @classmethod
    def inspect(cls, args: argparse.Namespace) -> DevEnvironment:
        root = checkout_root(args.project)
        profile_path = (
            _local_path(args.profile, Path.cwd())
            if args.profile
            else root / ".medre-dev.yaml"
        )
        profile = {}
        if args.profile or profile_path.exists():
            try:
                profile = parse_yaml_config(
                    profile_path.read_text(encoding="utf-8"), source=str(profile_path)
                )
            except StrictYAMLError as exc:
                raise ToolManagementError(str(exc)) from None

        if profile.keys() - {"adapters", "editable", "sdk", "sources"}:
            raise ToolManagementError(
                "Unknown development profile field; use adapters, editable, sdk, or sources."
            )
        adapters = profile.get("adapters")
        if "adapters" in profile and (
            not isinstance(adapters, list)
            or not all(isinstance(item, str) for item in adapters)
        ):
            raise ToolManagementError(
                "Profile adapters must be a list of source aliases."
            )
        sdk = profile.get("sdk", False)
        if not isinstance(sdk, bool):
            raise ToolManagementError("Profile sdk must be true or false.")
        if args.sdk is not None:
            sdk = args.sdk
        snapshot = _snapshot_sources(root)
        sources = {alias: source.requirement for alias, source in snapshot.items()}
        catalog = args.sources or profile.get("sources")
        catalog_path = None
        if catalog is not None:
            if not isinstance(catalog, str) or not catalog:
                raise ToolManagementError(
                    "Profile sources must name a source catalog file."
                )
            base = Path.cwd() if args.sources else profile_path.parent
            catalog_path = _local_path(catalog, base)
            sources = load_sources(catalog_path, defaults=sources)
        selections = (
            [args.adapter]
            if getattr(args, "adapter", None)
            else (
                list(args.adapters)
                if getattr(args, "adapters", None)
                else (adapters if adapters is not None else list(sources))
            )
        )
        editable = profile.get("editable", {})
        if not isinstance(editable, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v for k, v in editable.items()
        ):
            raise ToolManagementError(
                "Profile editable must map aliases to checkout paths."
            )
        paths = {
            key: _local_path(value, profile_path.parent)
            for key, value in editable.items()
        }
        overrides = set()
        for override in args.editable:
            alias, separator, path = override.partition("=")
            if not separator or not alias or not path or alias in overrides:
                raise ToolManagementError("Use --editable ALIAS=PATH once per alias.")
            overrides.add(alias)
            paths[alias] = _local_path(path, Path.cwd())
        # Validate all profile paths before the first environment mutation.
        editable_python = {}
        for alias, path in paths.items():
            if "[" in alias or "]" in alias:
                raise ToolManagementError(
                    "Editable keys are source aliases without extras; select extras in adapters instead."
                )
            name, _ = selected_source(alias, sources)
            metadata = tomllib.loads(
                (path / "pyproject.toml").read_text(encoding="utf-8")
            )
            project = metadata.get("project", {})
            if package_name(project.get("name")) != name or not project.get(
                "entry-points", {}
            ).get("medre.adapters"):
                raise ToolManagementError(
                    f"Editable checkout for {alias} has the wrong distribution or no medre.adapters entry point: {path}"
                )
            floor = re.fullmatch(
                r">=\s*3\.(0|[1-9][0-9]*)", project.get("requires-python", "")
            )
            if floor:
                editable_python[alias] = int(floor[1])
        seen = set()
        for selection in selections:
            name, _ = selected_source(selection, sources)
            if name in seen:
                raise ToolManagementError(
                    f"Duplicate adapter distribution selected: {name}"
                )
            seen.add(name)
        unused = overrides - {_selection_alias(selection) for selection in selections}
        if unused:
            raise ToolManagementError(
                f"Editable overrides must be selected: {', '.join(sorted(unused))}"
            )
        return cls(
            root,
            sources,
            selections,
            paths,
            sdk,
            snapshot,
            editable_python,
            profile_path if args.profile else None,
            catalog_path,
            getattr(args, "python", None) or None,
        )

    def restore_command(self) -> str:
        """Render the checked selection as a bootstrap command from any directory."""
        from medre.cli.command_display import _command_example

        parts = [
            "uv",
            "run",
            "--no-project",
            "--with-editable",
            self.root.as_uri() + "[dev]",
            "medre",
            "dev",
            "sync",
            "--project",
            str(self.root),
        ]
        if self.profile_path is not None:
            parts.extend(("--profile", str(self.profile_path)))
        if self.catalog_path is not None:
            parts.extend(("--sources", str(self.catalog_path)))
        if self.python_override is not None:
            parts.extend(("--python", self.python_override))
        parts.append("--sdk" if self.sdk else "--no-sdk")
        for selection in self.adapters:
            alias = _selection_alias(selection)
            if alias in self.editable:
                parts.extend(("--editable", f"{alias}={self.editable[alias]}"))
        parts.extend(self.adapters)
        return _command_example(*parts)

    def _snapshot_source(
        self, alias: str, requirement: Requirement
    ) -> SnapshotSource | None:
        source = self.snapshot.get(alias)
        if source is None:
            return None
        snapshot_requirement = _parse_requirement(source.requirement)
        if canonicalize_name(requirement.name) != canonicalize_name(
            snapshot_requirement.name
        ):
            return None
        if (
            requirement.url is None
            or snapshot_requirement.url is None
            or requirement.url != snapshot_requirement.url
        ):
            return None
        return source

    def _python_floor(self) -> int:
        floor = 0
        for selection in self.adapters:
            alias = _selection_alias(selection)
            _, requirement = selected_source(selection, self.sources)
            parsed = _parse_requirement(requirement)
            if alias in self.editable:
                floor = max(floor, self.editable_python.get(alias, 0))
                continue
            if not _marker_active(parsed):
                continue
            source = self._snapshot_source(alias, parsed)
            if source:
                floor = max(floor, source.python_minor)
        return floor

    def sync_commands(self, *, python: str | None = None) -> list[list[str]]:
        uv = shutil.which("uv")
        if uv is None:
            raise ToolManagementError(
                "Install uv and put it on PATH before synchronizing a checkout."
            )
        sync = [uv, "sync", "--project", str(self.root), "--locked", "--extra", "dev"]
        floor = self._python_floor()
        if floor:
            version = re.fullmatch(r"3\.(\d+)(?:\.\d+)?", python or "")
            if version and int(version[1]) < floor:
                raise ToolManagementError(
                    f"The selected adapters require Python 3.{floor} or newer. Choose a compatible --python or a subset."
                )
            python = python or f">=3.{floor}"
        if python:
            sync += ["--python", python]
        commands = [sync]
        if not self.adapters:
            return commands
        install = [uv, "pip", "install", "--python", str(self.python)]
        if self.sdk:
            constraints = self.root / ".venv/medre-core-constraints.txt"
            commands.append(
                [
                    uv,
                    "export",
                    "--project",
                    str(self.root),
                    "--locked",
                    "--extra",
                    "dev",
                    "--no-emit-project",
                    "--no-hashes",
                    "--output-file",
                    str(constraints),
                ]
            )
            install += ["--constraint", constraints.as_uri()]
        else:
            install += ["--no-deps"]
        # Keep core editable at this checkout even if an adapter requires a
        # different core version: resolution must fail instead of replacing it.
        install += ["--editable", self.root.as_uri()]
        for selection in self.adapters:
            _, requirement = selected_source(selection, self.sources)
            alias = _selection_alias(selection)
            if alias in self.editable:
                match = re.match(r"[A-Za-z0-9._-]+(\[[A-Za-z0-9,._-]+\])?", requirement)
                assert match is not None
                extras = match[1] or ""
                install += ["--editable", self.editable[alias].as_uri() + extras]
            else:
                install.append(requirement)
        commands.append(install)
        return commands

    def clean_build_residue(self) -> list[Path]:
        """Remove build residue this sync's editable installs left behind.

        uv builds every editable install with setuptools inside the checkout,
        and setuptools writes ``<name>.egg-info`` beside the wrapped packages.
        The install's live metadata is the environment's ``.dist-info``; the
        in-tree copy is build residue that package discovery over a
        bind-mounted ``src`` can still mistake for a distribution. Importing
        an editable checkout also scatters ``__pycache__`` bytecode through
        its ``src`` tree. Pinned qualification checkouts refuse both as
        non-inputs. Sweep the checkouts this selection installed from, and
        remove only what Git reports untracked: an unclassifiable path is
        left alone.
        """
        removed: list[Path] = []
        for checkout in [self.root, *self.editable.values()]:
            candidates: list[Path] = []
            for base in (checkout, checkout / "src"):
                if base.is_dir():
                    candidates.extend(base.glob("*.egg-info"))
            source_tree = checkout / "src"
            if source_tree.is_dir():
                candidates.extend(source_tree.rglob("__pycache__"))
            for candidate in sorted(set(candidates)):
                if not candidate.is_dir():
                    continue
                tracked = _git_tracks(checkout, candidate)
                # Remove only what Git classifies as untracked; a tracked
                # path belongs to the checkout and an unclassifiable probe
                # (no repository, timeout) must not delete anything.
                if tracked is not False:
                    continue
                shutil.rmtree(candidate)
                removed.append(candidate)
        return removed

    def check_commands(self) -> list[list[str]]:
        """Check the selection from its interpreter without caller overlays."""
        if not self.python.is_file():
            raise ToolManagementError(
                "The checkout environment is missing. Restore it with:\n"
                f"  {self.restore_command()}"
            )
        uv = shutil.which("uv")
        if uv is None:
            raise ToolManagementError(
                "Install uv and put it on PATH before checking a checkout."
            )
        expected = {}
        for selection in self.adapters:
            name, requirement = selected_source(selection, self.sources)
            alias = _selection_alias(selection)
            parsed = _parse_requirement(requirement)
            source = self._snapshot_source(alias, parsed)
            editable = self.editable.get(alias)
            expected[name] = {
                "editable": editable.as_uri() if editable else None,
                "snapshot": (
                    source.requirement.split(" @ git+", 1)[-1] if source else None
                ),
                "marker": (
                    None
                    if editable
                    else (str(parsed.marker) if parsed.marker else None)
                ),
            }
        return [
            # The child checks core's editable origin. uv checks the rest of
            # the locked developer graph and leaves the adapter overlay alone.
            [
                uv,
                "--quiet",
                "--offline",
                "--no-cache",
                "sync",
                "--check",
                "--project",
                str(self.root),
                "--python",
                str(self.python),
                "--locked",
                "--extra",
                "dev",
                "--inexact",
                "--no-install-project",
            ],
            [
                str(self.python),
                "-I",
                "-B",
                "-m",
                "medre.dev_environment",
                "--check",
                self.root.as_uri(),
                str(self._python_floor()),
                json.dumps(expected),
            ],
        ]

    def test_command(self, alias: str, arguments: list[str]) -> tuple[list[str], Path]:
        name, _ = selected_source(alias, self.sources)
        if alias not in self.editable:
            raise ToolManagementError(
                f"Testing {alias} requires an editable checkout; set --editable {alias}=/path/to/checkout."
            )
        if not self.python.is_file():
            raise ToolManagementError(
                "The checkout environment is missing. Restore it with:\n"
                f"  {self.restore_command()}"
            )
        return [
            str(self.python),
            "-m",
            "medre.dev_environment",
            name,
            self.editable[alias].as_uri(),
            self.root.as_uri(),
            *(arguments or ["-q"]),
        ], self.editable[alias]

    def record_adapter_evidence(self, alias: str, directory: Path) -> None:
        """Retain the selected checkout's Git state before its tests execute."""
        checkout = self.editable[alias]
        artifacts = {"adapter-checkout.txt": (str(checkout) + "\n").encode("utf-8")}
        artifacts["adapter-commit.txt"] = _capture_git_probe(
            checkout, ["rev-parse", "HEAD"], GIT_PROBE_TIMEOUT
        )
        patch, patch_size = _capture_git_diff(checkout, GIT_DIFF_TIMEOUT)
        artifacts["adapter-working-tree.patch"] = _truncate_evidence(
            patch,
            EVIDENCE_PATCH_LIMIT,
            "adapter-working-tree.patch",
            original_size=patch_size,
        )
        artifacts["adapter-working-tree-status.txt"] = _capture_git_probe(
            checkout,
            ["status", "--short", "--untracked-files=all"],
            GIT_PROBE_TIMEOUT,
        )
        directory.mkdir(parents=True, exist_ok=True)
        _write_evidence(directory, artifacts)


def development_process_environment() -> dict[str, str]:
    """Keep explicit checkout targeting independent of the caller's environment."""
    environment = os.environ.copy()
    for key in (
        "UV_PROJECT_ENVIRONMENT",
        "UV_PROJECT",
        "UV_WORKING_DIRECTORY",
        "UV_WORKING_DIR",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "PYTHONPATH",
        "PYTHONHOME",
    ):
        environment.pop(key, None)
    return environment


def _site_package_paths() -> list[str]:
    """Return distinct physical site-package roots for this interpreter."""
    paths = []
    seen = set()
    for value in site.getsitepackages():
        resolved = Path(value).resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        paths.append(str(resolved))
    return paths


def _distribution_path(distribution: metadata.Distribution) -> Path | None:
    raw = getattr(distribution, "_path", None)
    if raw is None:
        return None
    try:
        return Path(raw).resolve()
    except (OSError, TypeError):
        return None


def _installed_distributions(names: Set[str]) -> dict[str, metadata.Distribution]:
    # The adapter cwd can contain build-generated egg-info without direct_url.
    # Restrict discovery to this interpreter's installed site-packages.
    installed: dict[str, metadata.Distribution] = {}
    for distribution in metadata.distributions(path=_site_package_paths()):
        # ``PackageMetadata`` is a message-style mapping at runtime but the
        # stdlib protocol types only ``__getitem__``; read through the
        # mapping view it actually implements.
        fields = cast(Mapping[str, str], distribution.metadata)
        raw_name = fields.get("Name")
        if not isinstance(raw_name, str):
            continue
        try:
            normalized = package_name(raw_name)
        except ToolManagementError:
            continue
        if normalized not in names:
            continue
        if normalized in installed:
            previous = _distribution_path(installed[normalized])
            current = _distribution_path(distribution)
            if previous is not None and previous == current:
                continue
            raise ToolManagementError(
                f"Multiple installations of {normalized} in this environment."
            )
        installed[normalized] = distribution
    return installed


def _direct_url(distribution: metadata.Distribution | None) -> dict[str, object]:
    try:
        direct = (
            json.loads(distribution.read_text("direct_url.json") or "{}")
            if distribution
            else {}
        )
    except (ValueError, OSError, UnicodeError):
        direct = {}
    return direct if isinstance(direct, dict) else {}


def _file_path(url: object) -> Path | None:
    if not isinstance(url, str):
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "file":
        return None
    path = f"//{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
    return Path(url2pathname(path)).resolve()


def _editable_path(direct: dict[str, object]) -> Path | None:
    info = direct.get("dir_info")
    return (
        _file_path(direct.get("url"))
        if isinstance(info, dict) and info.get("editable") is True
        else None
    )


def _snapshot_state(path: Path) -> tuple[str | None, bool]:
    """Return the HEAD commit and cleanliness from a single Git probe.

    ``git status --porcelain=v2 --branch`` reports the current HEAD in its
    ``# branch.oid`` header and the working tree state in the remaining
    lines, so one invocation cannot describe two different commits. A failed
    probe reports no commit and an unclean tree; a timed-out probe raises
    ``DevelopmentTimeoutError``. The porcelain v2 format has been available
    since Git 2.11.
    """
    try:
        status = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                str(path),
                "status",
                "--porcelain=v2",
                "--branch",
                "--untracked-files=all",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_PROBE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise DevelopmentTimeoutError(
            f"Git status probe timed out after {GIT_PROBE_TIMEOUT:.0f}s at {path}."
        ) from None
    if status.returncode:
        return None, False
    head = None
    clean = True
    for line in status.stdout.splitlines():
        if line.startswith("# branch.oid "):
            head = line.removeprefix("# branch.oid ").strip()
        elif not line.startswith("# "):
            clean = False
    return head, clean


def _matches_snapshot(direct: dict[str, object], snapshot: str) -> bool:
    url, _, pin = snapshot.rpartition("@")
    info = direct.get("vcs_info")
    if isinstance(info, dict):
        return (
            direct.get("url") == url
            and info.get("vcs") == "git"
            and info.get("commit_id") == pin
        )
    path = _editable_path(direct)
    if path is None or not (path / ".git").exists():
        return False
    head, clean = _snapshot_state(path)
    return head == pin and clean


def _check_environment(
    root_uri: str,
    floor: int,
    expected: dict[str, dict[str, str | None]],
) -> None:
    import medre
    from medre.adapter_registry import registered_transports

    failures = []
    root = _file_path(root_uri)
    if root is None:
        raise ValueError("The checkout root must be a file URI.")
    if Path(sys.prefix).resolve() != (root / ".venv").resolve():
        failures.append("Python is not running from the checkout's .venv.")
    if sys.version_info[:2] < (3, floor):
        failures.append(
            f"Python {sys.version_info.major}.{sys.version_info.minor} is below the selected adapters' minimum of 3.{floor}."
        )
    installed = _installed_distributions({"medre", *expected})
    core = _editable_path(_direct_url(installed.get("medre")))
    if (
        core != root
        or Path(medre.__file__).resolve().parent != (root / "src/medre").resolve()
    ):
        failures.append("MEDRE does not resolve to this editable core checkout.")
    registered = set(registered_transports())
    python_version = platform.python_version()
    providers = set()
    inactive = set()
    for name, selection in expected.items():
        marker = selection.get("marker")
        if marker is not None and not Marker(marker).evaluate():
            inactive.add(name)
            continue
        distribution = installed.get(name)
        if distribution is None:
            failures.append(f"{name} is missing.")
            continue
        direct = _direct_url(distribution)
        if requires := cast(Mapping[str, str], distribution.metadata).get(
            "Requires-Python"
        ):
            try:
                if not SpecifierSet(requires).contains(
                    python_version, prereleases=True
                ):
                    failures.append(
                        f"{name} requires Python {requires}, but the checkout uses {python_version}."
                    )
            except InvalidSpecifier:
                failures.append(f"{name} has invalid Requires-Python metadata.")
        if editable := selection["editable"]:
            path = _editable_path(direct)
            if path != _file_path(editable):
                failures.append(
                    f"{name} is installed from {path or 'a non-editable source'}; expected {_file_path(editable)}."
                )
        elif snapshot := selection["snapshot"]:
            if not _matches_snapshot(direct, snapshot):
                failures.append(
                    f"{name} does not match snapshot commit {snapshot.rpartition('@')[2]}."
                )
        entries = {
            entry.name
            for entry in distribution.entry_points
            if entry.group == "medre.adapters"
        }
        if not entries or entries - registered:
            failures.append(f"{name} has a missing or unusable provider.")
        providers.update(entries)
    for name in inactive:
        distribution = installed.get(name)
        if distribution is not None:
            providers.update(
                entry.name
                for entry in distribution.entry_points
                if entry.group == "medre.adapters"
            )
    unexpected = registered - providers
    if unexpected:
        failures.append(
            f"Unexpected adapter providers: {', '.join(sorted(unexpected))}."
        )
    if failures:
        print("\n".join(failures), file=sys.stderr)
        raise SystemExit(2)
    print(
        f"Checkout ready on Python {sys.version.split()[0]} with {len(providers)} adapter providers."
    )


def _test_installed_adapter(
    name: str, expected: str, core_expected: str, arguments: list[str]
) -> None:
    """Verify target-environment metadata before launching pytest."""
    installed = _installed_distributions({"medre", name})
    for distribution_name, source, label in (
        ("medre", core_expected, "Core"),
        (name, expected, "Adapter"),
    ):
        direct = _direct_url(installed.get(distribution_name))
        if _editable_path(direct) != _file_path(source):
            print(
                f"{label} checkout does not match the installed editable distribution. Run medre dev sync with the same profile and overrides first.",
                file=sys.stderr,
            )
            raise SystemExit(2)
    command = [sys.executable, "-m", "pytest", *arguments]
    if sys.platform == "win32":
        try:
            completed = subprocess.run(command, check=False, timeout=PYTEST_TIMEOUT)
        except subprocess.TimeoutExpired:
            print(
                f"Adapter tests timed out after {PYTEST_TIMEOUT:.0f}s; the suite did not finish.",
                file=sys.stderr,
            )
            raise SystemExit(124) from None
        except KeyboardInterrupt:
            print("Adapter tests interrupted.", file=sys.stderr)
            raise SystemExit(130) from None
        raise SystemExit(completed.returncode)
    os.execv(
        sys.executable, command
    )  # nosec B606 - replaces this process with the pinned interpreter and a literal argv


if __name__ == "__main__":
    if len(sys.argv) < 4:
        raise SystemExit("Use medre dev test ALIAS -- PYTEST_ARGUMENTS.")
    try:
        if sys.argv[1] == "--check":
            _check_environment(sys.argv[2], int(sys.argv[3]), json.loads(sys.argv[4]))
        else:
            _test_installed_adapter(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:])
    except DevelopmentTimeoutError as exc:
        print(f"Development check timed out: {exc}", file=sys.stderr)
        raise SystemExit(124) from None
    except (ValueError, OSError) as exc:
        raise SystemExit(f"Development error: {exc}") from None
