"""Test overlays and whole-environment source states for the owned tool.

`sources overlay FILE` replays one complete request in which the catalog's
packages take the catalog requirements, every unnamed explicit requirement is
frozen at its installed artifact, and the previous request is recorded as a
restore point. `sources pypi` and `sources main` switch the whole environment
between index releases and the built-in main branches, undoing an active
overlay in the same request. `sources restore` replays the saved request.
uv keeps ownership of resolution, installation and the receipt.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import shutil
import sys
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from medre.config.paths import resolve
from medre.runtime.installation_summary import describe_direct_source
from medre.self_upgrade import _retain_extras
from medre.tool_management import (
    _REQUIREMENT,
    DEFAULT_CORE_SOURCE,
    DEFAULT_SOURCES,
    GIT_CORE_SOURCE,
    GIT_SOURCES,
    SourceCatalog,
    ToolInstallation,
    ToolManagementError,
    VenvBackend,
    install_kind,
    load_source_catalog,
    package_name,
    redact_source,
    split_requirement_marker,
)

_COMMIT = re.compile(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})")
# Catalog defaults are keyed by alias; first-party states resolve by
# distribution name, exactly like the scoped updaters do.
_DEFAULT_BY_NAME = {package_name(raw): raw for raw in DEFAULT_SOURCES.values()}
_GIT_BY_NAME = {package_name(raw): raw for raw in GIT_SOURCES.values()}
_STATE_FILENAME = "source_overlay.json"
_CAPTURE_FILENAME = "sources-overlay.yaml"
_STATE_VERSION = 1


class PackageBackend(Protocol):
    """What an installer backend exposes to this planning layer.

    The planner reads one explicit request (requirement strings, extras
    included) and asks the backend for one complete install command. Nothing
    here knows how an installer records its request: the uv tool backend
    translates its receipt, a pipx or pip backend would supply its own
    records. `install_kind()` reports which backend applies.
    """

    @property
    def prefix(self) -> Path:
        """The environment this backend changes (display only)."""
        ...

    def requirements(self) -> list[str]:
        """The explicit request, medre first, extras and markers intact."""
        ...

    def install_request(
        self,
        requirements: list[str],
        *,
        editable: dict[str, bool] | None = None,
        reinstall: Collection[str] = (),
    ) -> list[str]:
        """The complete install command replaying exactly this request."""
        ...


@dataclass(frozen=True)
class OverlayChange:
    """One package row of the per-package plan table (display strings)."""

    package: str
    label: str
    current: str
    result: str


@dataclass(frozen=True)
class OverlayPlan:
    """A verified request plus the records kept before and after it runs.

    ``pre_state`` marks the restore point as not completed before the
    installer runs, so a failed or interrupted install leaves the previous
    request reachable; ``state`` is the completed record written after
    success.
    """

    command: tuple[str, ...]
    changes: tuple[OverlayChange, ...]
    notes: tuple[str, ...]
    state: dict[str, object] | None = None
    clear_state: bool = False
    pre_state: dict[str, object] | None = None


# ---------------------------------------------------------------------------
# Restore-point state file
# ---------------------------------------------------------------------------


def overlay_state_path() -> Path:
    """Keep the restore point beside MEDRE's other mutable state."""
    return resolve().state_dir / _STATE_FILENAME


def save_overlay_state(state: dict[str, object]) -> Path:
    """Record the restore point atomically; call only after uv succeeds."""
    path = overlay_state_path()
    tmp = path.parent / (path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise ToolManagementError(
            f"The packages changed but the overlay record could not be "
            f"written at {path}; the restore point is unavailable until the "
            "record is written. Inspect 'medre sources show' and the printed "
            "request above."
        ) from None
    return path


def load_overlay_state() -> dict[str, object]:
    """Read and validate MEDRE's request record; raise when absent or unusable.

    The record is installer-independent: the requirement strings MEDRE last
    installed (``request``) and the saved pre-overlay request (``restore``,
    present only while an overlay is active). Installers such as pipx or pip
    keep no replayable request, so this record is the source of truth there.
    """
    path = overlay_state_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ToolManagementError(
            "No overlay restore point exists; 'medre sources overlay FILE' records one."
        ) from None
    except (OSError, UnicodeError):
        raise ToolManagementError(
            "Cannot read the overlay restore point file."
        ) from None
    try:
        state = json.loads(text)
    except ValueError:
        state = None
    restore = state.get("restore") if isinstance(state, dict) else None
    added = state.get("added") if isinstance(state, dict) else None
    pending = state.get("pending") if isinstance(state, dict) else None
    if (
        not isinstance(state, dict)
        or state.get("version") != _STATE_VERSION
        or not _string_list(state.get("request"))
        or not (restore is None or isinstance(restore, list))
        or (restore is not None and not all(isinstance(v, str) for v in restore))
        or not (added is None or isinstance(added, list))
        or (added is not None and not all(isinstance(v, str) for v in added))
        or not (pending is None or isinstance(pending, bool))
    ):
        raise ToolManagementError(
            "The overlay restore point file is unusable; delete it or manage "
            "packages with the original installer directly."
        )
    return state


def read_record() -> list[str] | None:
    """MEDRE's last installed request, or None when nothing is recorded."""
    state = peek_overlay_state()
    if state is None:
        return None
    request = _string_list(state.get("request"))
    return [str(value) for value in request] if request else None


def peek_overlay_state() -> dict[str, object] | None:
    """Best-effort state read for display; problems read as no overlay."""
    try:
        return load_overlay_state()
    except ToolManagementError:
        return None


def clear_overlay_state() -> None:
    """Forget the restore point; call only after a successful replay."""
    overlay_state_path().unlink(missing_ok=True)


def _string_list(value: object) -> list[str] | None:
    if not isinstance(value, list) or not value:
        return None
    if any(not isinstance(item, str) for item in value):
        return None
    return value


# ---------------------------------------------------------------------------
# Requirement inspection helpers
# ---------------------------------------------------------------------------


def _direct_source(requirement: str) -> str | None:
    """The direct source text after the name, or None for index requests."""
    body, _ = split_requirement_marker(requirement)
    match = _REQUIREMENT.match(body)
    assert match is not None
    tail = body[match.end() :].lstrip()
    if not tail.startswith("@"):
        return None
    return tail[1:].strip()


def _split_git_source(source: str) -> tuple[str, str | None, str | None]:
    """Split 'git+URL@REF#FRAG' without re-encoding any part.

    uv receipts and MEDRE replays carry percent-encoded refs, so the revision
    is spliced textually: everything before the last '@' of the path (the
    authority before the first '/' keeps SSH usernames intact).
    """
    rest = source[len("git+") :]
    fragment = None
    hash_index = rest.find("#")
    if hash_index != -1:
        rest, fragment = rest[:hash_index], rest[hash_index:]
    if rest.startswith("//"):
        slash = rest.find("/", 2)
        if slash == -1:
            authority, path = rest, ""
        else:
            authority, path = rest[:slash], rest[slash:]
    else:
        authority, path = "", rest
    base, separator, ref = path.rpartition("@")
    if not separator:
        return "git+" + authority + path, None, fragment
    return "git+" + authority + base, ref, fragment


def _mutability_reason(requirement: str) -> str | None:
    """Why uv would re-resolve this request, or None when it is immutable."""
    source = _direct_source(requirement)
    if source is None:
        return None
    if source.startswith("git+"):
        _, ref, _ = _split_git_source(source)
        if ref is None or _COMMIT.fullmatch(ref) is None:
            return "a moving Git revision"
        return None
    try:
        scheme = urlsplit(source).scheme
    except ValueError:
        return "an invalid source URL"
    if scheme == "file":
        return "a local file or directory source"
    return None


def _installed_commit(name: str) -> str | None:
    """The installed Git commit from PEP 610 metadata, or None."""
    try:
        raw = importlib.metadata.distribution(name).read_text("direct_url.json")
    except Exception:
        return None
    if not raw:
        return None
    try:
        direct = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(direct, dict):
        return None
    vcs = direct.get("vcs_info")
    if not isinstance(vcs, dict):
        return None
    commit = vcs.get("commit_id")
    if isinstance(commit, str) and _COMMIT.fullmatch(commit):
        return commit
    return None


def _pinned_requirement(name: str, raw: str) -> str:
    """Freeze one unnamed mutable requirement to the installed artifact."""
    source = _direct_source(raw)
    if source is None or not source.startswith("git+"):
        raise ToolManagementError(
            f"{name} is installed from a mutable local source "
            f"({redact_source(source or raw)}); an overlay cannot pin it to a "
            "commit. Give it an immutable source with 'medre sources switch', "
            "or name it in the overlay catalog. No packages changed."
        )
    commit = _installed_commit(name)
    if commit is None:
        raise ToolManagementError(
            f"Cannot read the installed Git commit for {name} from its "
            "metadata; the overlay refuses to guess a revision. "
            "No packages changed."
        )
    body, marker = split_requirement_marker(raw)
    match = _REQUIREMENT.match(body)
    assert match is not None
    base, _, fragment = _split_git_source(source)
    pinned = body[: match.end()] + " @ " + base + "@" + commit
    if fragment:
        pinned += fragment
    if marker:
        pinned += " ; " + marker
    package_name(pinned)
    return pinned


def _matches_installed(target: str, previous: str, name: str) -> bool:
    """True when a catalog Git requirement names the installed commit.

    Captured catalogs pin the installed commit, so applying one back must not
    rewrite tracking intent when the artifact is already the named commit.
    """
    target_source = _direct_source(target)
    previous_source = _direct_source(previous)
    if (
        target_source is None
        or previous_source is None
        or not target_source.startswith("git+")
        or not previous_source.startswith("git+")
    ):
        return False
    target_base, target_ref, target_fragment = _split_git_source(target_source)
    previous_base, previous_ref, previous_fragment = _split_git_source(previous_source)
    if target_base != previous_base or target_ref is None:
        return False
    if _COMMIT.fullmatch(target_ref) is None or target_ref == previous_ref:
        return False
    # A fragment is part of the source: a different subdirectory is a
    # different build, whatever the commit says.
    if (target_fragment or "") != (previous_fragment or ""):
        return False
    installed = _installed_commit(name)
    if installed is None or target_ref != installed:
        return False
    target_marker = split_requirement_marker(target)[1]
    previous_marker = split_requirement_marker(previous)[1]
    return target_marker == previous_marker and _extras(target) == _extras(previous)


def _extras(requirement: str) -> list[str]:
    body, _ = split_requirement_marker(requirement)
    match = _REQUIREMENT.match(body)
    assert match is not None
    return sorted(filter(None, (match[2] or "").split(",")))


def _current_display(raw: str | None, name: str) -> str:
    if raw is None:
        return "not installed"
    display = redact_source(raw)
    commit = _installed_commit(name)
    if commit is not None:
        display += f" (installed {commit[:8]})"
    return display


def _carries_secret(requirement: str) -> bool:
    """Restore points are stored verbatim, so reject credential-bearing URLs."""
    source = _direct_source(requirement)
    if source is None:
        return False
    try:
        url = urlsplit(source)
    except ValueError:
        return True
    return bool(url.password) or bool(url.query)


def _overlay_names(catalog: SourceCatalog) -> dict[str, str]:
    """The distributions the overlay names, core first, conflicts refused."""
    named: dict[str, str] = {}
    if catalog.core is not None:
        named["medre"] = catalog.core
    for alias, raw in catalog.adapters.items():
        if not isinstance(raw, str) or not raw:
            raise ToolManagementError(
                f"Overlay alias {alias!r} names no requirement; set a source "
                "or remove the alias. No packages changed."
            )
        name = package_name(raw)
        previous = named.get(name)
        if previous is not None and previous != raw:
            raise ToolManagementError(
                f"Conflicting overlay sources for {name}; name each "
                "distribution once. No packages changed."
            )
        named[name] = raw
    if not named:
        raise ToolManagementError(
            "The overlay catalog names no package; set 'core' or 'adapters' "
            "entries. No packages changed."
        )
    return named


def _retained_target(target: str, previous: str) -> str:
    target = _retain_extras(target, previous)
    _, marker = split_requirement_marker(previous)
    if marker and split_requirement_marker(target)[1] is None:
        target = target + " ; " + marker
    return target


def _overlay_active(state: dict[str, object], requirements: list[str]) -> bool:
    request = state.get("request")
    return isinstance(request, list) and requirements == [
        value for value in request if isinstance(value, str)
    ]


def _pending(record: dict[str, object]) -> dict[str, object]:
    """Mark a record copy as an installer run that has not completed."""
    marked = dict(record)
    marked["pending"] = True
    return marked


def saved_restore_or(state: dict[str, object], fallback: list[str]) -> list[str]:
    saved = _saved_restore(state)
    return saved if saved is not None else list(fallback)


def _record_install(state: dict[str, object] | None, install: str | None) -> str:
    """The installer label for a new record: explicit, recorded, or detected."""
    if install:
        return install
    if state:
        value = state.get("install")
        if isinstance(value, str) and value:
            return value
    return install_kind()


def _recorded_added(state: dict[str, object] | None) -> list[str]:
    """The requirement strings the last overlay added, kept for leftovers."""
    if state is None:
        return []
    added = state.get("added")
    if isinstance(added, list):
        return [str(value) for value in added if isinstance(value, str)]
    return []


def _saved_restore(state: dict[str, object] | None) -> list[str] | None:
    """The pre-overlay request while one is active, else None."""
    if state is None:
        return None
    restore = state.get("restore")
    if (
        isinstance(restore, list)
        and restore
        and all(isinstance(value, str) for value in restore)
    ):
        return [str(value) for value in restore]
    return None


# ---------------------------------------------------------------------------
# In-place installers (pipx, plain virtual environments)
# ---------------------------------------------------------------------------


def _baseline_requirement(name: str) -> str | None:
    """Rebuild one requirement from installed metadata, without extras.

    None means the distribution is not installed and joins no baseline.
    """
    try:
        dist = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        return None
    raw = dist.read_text("direct_url.json")
    if not raw:
        # An index install is pinned to the installed version so a replay
        # cannot move the environment to a newer release.
        return f"{name}=={dist.version}"
    try:
        direct = json.loads(raw)
    except ValueError:
        raise ToolManagementError(
            f"Installed metadata for {name} is unreadable; the request "
            "refuses to guess a source. No packages changed."
        ) from None
    if not isinstance(direct, dict):
        return name
    url = direct.get("url")
    vcs = direct.get("vcs_info")
    if isinstance(vcs, dict) and vcs.get("vcs") == "git":
        commit = vcs.get("commit_id")
        if (
            not isinstance(url, str)
            or not isinstance(commit, str)
            or _COMMIT.fullmatch(commit) is None
        ):
            raise ToolManagementError(
                f"Installed metadata for {name} lacks a Git commit; the "
                "request refuses to guess a source. No packages changed."
            )
        requirement = f"{name} @ git+{url}@{commit}"
    elif isinstance(url, str) and ("dir_info" in direct or "archive_info" in direct):
        requirement = f"{name} @ {url}"
    else:
        return name
    package_name(requirement)
    return requirement


def venv_request() -> tuple[list[str], tuple[str, ...]]:
    """The explicit request for an in-place install, or a metadata baseline.

    MEDRE's request record is the source of truth once one exists; pip and
    pipx keep no replayable request. The baseline covers medre and every
    installed medre-adapter-* distribution. Extras cannot be discovered from
    installed metadata and are recorded as absent, never guessed.
    """
    record = read_record()
    if record is not None:
        return record, ()
    requirements = [
        requirement
        for requirement in (
            _baseline_requirement(name) for name in ("medre", *_DEFAULT_BY_NAME)
        )
        if requirement is not None
    ]
    notes = (
        "No earlier request record exists; the baseline was read from "
        "installed metadata: medre and every installed medre-adapter-* "
        "distribution. Anything else this environment installs is not "
        "covered by the record.",
        "Installed extras cannot be discovered from this installer's "
        "metadata; the request records none. If an adapter uses extras (for "
        "example [e2e]), run 'medre sources capture', edit the file to add "
        "them, then apply it.",
    )
    return requirements, notes


def venv_backend(kind: str) -> VenvBackend:
    """Assemble the in-place driver; uv must be available to change packages."""
    uv = shutil.which("uv")
    if uv is None:
        raise ToolManagementError(
            "uv is required to change packages in place; install uv, then "
            "retry. No packages changed."
        )
    requirements, notes = venv_request()
    return VenvBackend(
        uv=uv,
        python=sys.executable,
        kind=kind,
        requirements_list=tuple(requirements),
        notes=notes,
    )


def display_requirements() -> list[str] | None:
    """The explicit request for show, whatever installer is running.

    The uv tool receipt is authoritative for a tool install; a non-tool
    interpreter falls back to MEDRE's record or the metadata baseline.
    Deployment projects, checkouts and system interpreters have no
    MEDRE-managed request and display none.
    """
    try:
        return ToolInstallation.inspect().requirements()
    except ToolManagementError:
        pass
    try:
        return venv_request()[0]
    except ToolManagementError:
        return None


# ---------------------------------------------------------------------------
# Overlay apply and restore
# ---------------------------------------------------------------------------


def plan_overlay_apply(
    installation: PackageBackend,
    catalog: SourceCatalog,
    *,
    catalog_path: str | None = None,
    install: str | None = None,
) -> OverlayPlan:
    """Build the overlay request, freezing everything the catalog omits.

    Named requirements take the catalog source with installed extras; unnamed
    requirements are frozen to the installed commit; catalog-only distributions
    are added because applying the file is an explicit request. Nothing is
    changed here; the installer stays authoritative and the restore point is
    persisted by the caller only after the install succeeds.
    """
    requirements = installation.requirements()
    named = _overlay_names(catalog)
    for value in (*requirements, *named.values()):
        if _carries_secret(value):
            raise ToolManagementError(
                "A requirement carries URL credentials or a query string; "
                "MEDRE cannot record a restorable copy of it. Remove embedded "
                "credentials and use a credential helper, or manage this test "
                "with uv directly. No packages changed."
            )
    targets: list[str] = []
    changes: list[OverlayChange] = []
    reinstall: list[str] = []
    changed = False
    for raw in requirements:
        name = package_name(raw)
        if name in named:
            target = _retained_target(named[name], raw)
            if target == raw or _matches_installed(target, raw, name):
                targets.append(raw)
                changes.append(
                    OverlayChange(
                        name,
                        "unchanged",
                        _current_display(raw, name),
                        redact_source(raw),
                    )
                )
                continue
            targets.append(target)
            reinstall.append(name)
            changed = True
            changes.append(
                OverlayChange(
                    name, "moved", _current_display(raw, name), redact_source(target)
                )
            )
            continue
        mutability = _mutability_reason(raw)
        if mutability is None:
            targets.append(raw)
            changes.append(
                OverlayChange(
                    name, "unchanged", _current_display(raw, name), redact_source(raw)
                )
            )
            continue
        pinned = _pinned_requirement(name, raw)
        if _mutability_reason(pinned) is not None:  # fail closed, never replay
            raise ToolManagementError(
                f"Cannot freeze {name} to an immutable source. No packages changed."
            )
        targets.append(pinned)
        changed = True
        changes.append(
            OverlayChange(
                name, "frozen", _current_display(raw, name), redact_source(pinned)
            )
        )
    added: list[str] = []
    installed_names = {package_name(raw) for raw in requirements}
    for name, raw in named.items():
        if name in installed_names:
            continue
        added.append(raw)
        targets.append(raw)
        reinstall.append(name)
        changed = True
        changes.append(
            OverlayChange(name, "added", "not installed", redact_source(raw))
        )
    if not changed:
        # An interrupted earlier apply leaves a pending record behind; the
        # matching replay finalizes it so the record matches the environment.
        existing = peek_overlay_state()
        if existing is not None:
            record: dict[str, object] = {
                "version": _STATE_VERSION,
                "install": _record_install(existing, install),
                "request": list(requirements),
                "restore": saved_restore_or(existing, requirements),
                "added": _recorded_added(existing),
                "catalog": existing.get("catalog"),
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            return OverlayPlan(
                (),
                tuple(changes),
                (
                    "The catalog already matches the installed request; no packages changed.",
                ),
                record,
            )
        return OverlayPlan(
            (),
            tuple(changes),
            (
                "The catalog already matches the installed request; no packages changed.",
            ),
        )
    existing = peek_overlay_state()
    saved = _saved_restore(existing)
    notes = [
        "Unnamed Git sources freeze at their installed commits until "
        "'medre sources restore'; unnamed index requests replay verbatim and "
        "uv may resolve newer releases for them.",
        "The previous request is recorded only after the install succeeds.",
    ]
    if saved is not None:
        notes.append(
            "An overlay restore point already exists; the original pre-overlay "
            "request is kept so it stays reachable."
        )
    restore_point = saved if saved is not None else list(requirements)
    stamped = datetime.now(timezone.utc).isoformat(timespec="seconds")
    install_label = _record_install(existing, install)
    pre_state: dict[str, object] = {
        "version": _STATE_VERSION,
        "install": install_label,
        "request": list(requirements),
        "restore": list(restore_point),
        "added": _recorded_added(existing),
        "catalog": catalog_path,
        "time": stamped,
        "pending": True,
    }
    state: dict[str, object] = {
        "version": _STATE_VERSION,
        "install": install_label,
        "request": list(targets),
        "restore": list(restore_point),
        "added": added or _recorded_added(existing),
        "catalog": catalog_path,
        "time": stamped,
    }
    return OverlayPlan(
        tuple(installation.install_request(targets, reinstall=reinstall)),
        tuple(changes),
        tuple(notes),
        state,
        pre_state=pre_state,
    )


def plan_overlay_restore(installation: PackageBackend) -> OverlayPlan:
    """Replay the saved pre-overlay request and drop the recorded apply."""
    current = installation.requirements()
    state = load_overlay_state()
    restore = _saved_restore(state)
    if restore is None:
        raise ToolManagementError(
            "No overlay restore point exists; 'medre sources overlay FILE' records one."
        )
    for value in restore:
        package_name(value)
    recorded_request = _string_list(state.get("request")) or []
    applied = [str(value) for value in recorded_request]
    notes = []
    if current != applied:
        notes.append(
            "The installation changed since the overlay was applied; replaying "
            "the saved request anyway."
        )
    current_names = {package_name(raw): raw for raw in current}
    restore_names = {package_name(raw): raw for raw in restore}
    dropped = [name for name in current_names if name not in restore_names]
    changed = []
    changes = []
    for name, saved in restore_names.items():
        now = current_names.get(name)
        label = "unchanged" if now == saved else "restore"
        if label == "restore":
            changed.append(name)
        changes.append(
            OverlayChange(
                name,
                label,
                _current_display(now, name) if now is not None else "not requested",
                redact_source(saved),
            )
        )
    for name, now in current_names.items():
        if name not in restore_names:
            changes.append(
                OverlayChange(
                    name, "remove", _current_display(now, name), "not requested"
                )
            )
    if dropped:
        notes.append(
            "Dropped packages are reinstalled from the remaining request's "
            "resolution because another requested package may depend on them."
        )
    stamped = datetime.now(timezone.utc).isoformat(timespec="seconds")
    recorded_request = _string_list(state.get("request")) or []
    pre_state: dict[str, object] = {
        "version": _STATE_VERSION,
        "install": _record_install(state, None),
        "request": [str(value) for value in recorded_request],
        "restore": list(restore),
        "added": _recorded_added(state),
        "catalog": None,
        "time": stamped,
        "pending": True,
    }
    record: dict[str, object] = {
        "version": _STATE_VERSION,
        "install": _record_install(state, None),
        "request": list(restore),
        "restore": None,
        "added": _recorded_added(state),
        "catalog": None,
        "time": stamped,
    }
    if state.get("pending"):
        notes.append(
            "The overlay may not have completed; the saved restore point is "
            "replayed as recorded."
        )
    return OverlayPlan(
        tuple(installation.install_request(restore, reinstall=[*changed, *dropped])),
        tuple(changes),
        tuple(notes),
        record,
        pre_state=pre_state,
    )


# ---------------------------------------------------------------------------
# Whole-environment states: pypi and main
# ---------------------------------------------------------------------------


def plan_state_switch(installation: PackageBackend, *, target: str) -> OverlayPlan:
    """Switch core and installed first-party adapters to pypi or main.

    The whole environment is one explicit request, so the scoped mutable-source
    guard does not apply: other explicit requests are replayed exactly, and any
    of them uv will refresh is disclosed instead of refused. An active overlay
    is undone inside the same request and its restore point is removed after
    uv succeeds.
    """
    if target not in {"pypi", "main"}:
        raise ToolManagementError("Choose the 'pypi' or 'main' source state.")
    index = target == "pypi"
    requirements = installation.requirements()
    state = peek_overlay_state()
    base_requirements = requirements
    saved = _saved_restore(state)
    thawed = state is not None and saved is not None
    notes = []
    if state is not None and saved is not None:
        base_requirements = saved
        notes.append(
            "The overlay is undone by this switch from its saved restore "
            "point; the restore point is removed after the install succeeds."
        )
        if not _overlay_active(state, requirements):
            notes.append(
                "The installation changed since the overlay was applied; the "
                "saved restore point is applied as recorded."
            )
    base_names = {package_name(raw) for raw in base_requirements}
    dropped = [raw for raw in requirements if package_name(raw) not in base_names]
    targets: list[str] = []
    changes: list[OverlayChange] = []
    moved: list[str] = []
    first_party: list[str] = []
    for raw in base_requirements:
        name = package_name(raw)
        if name == "medre":
            source = GIT_CORE_SOURCE if not index else DEFAULT_CORE_SOURCE
        elif name in _DEFAULT_BY_NAME:
            source = _GIT_BY_NAME[name] if not index else _DEFAULT_BY_NAME[name]
        else:
            targets.append(raw)
            if _mutability_reason(raw) is None:
                changes.append(
                    OverlayChange(
                        name, "kept", _current_display(raw, name), redact_source(raw)
                    )
                )
            else:
                changes.append(
                    OverlayChange(
                        name,
                        "refreshed",
                        _current_display(raw, name),
                        redact_source(raw),
                    )
                )
                notes.append(
                    f"{name} follows a moving source; uv will refresh it to "
                    "its current tip."
                )
            continue
        resolved = _retained_target(source, raw)
        targets.append(resolved)
        first_party.append(name)
        if resolved != raw:
            moved.append(name)
            changes.append(
                OverlayChange(
                    name, "moved", _current_display(raw, name), redact_source(resolved)
                )
            )
        else:
            changes.append(
                OverlayChange(
                    name, "kept", _current_display(raw, name), redact_source(resolved)
                )
            )
    for raw in dropped:
        name = package_name(raw)
        changes.append(
            OverlayChange(name, "dropped", _current_display(raw, name), "not requested")
        )
    if index:
        notes.append(
            "Index releases are re-resolved; newer releases replace installed "
            "versions of core and first-party adapters."
        )
    elif moved:
        notes.append(
            "Moving packages to main re-resolves them, and this complete "
            "replay also resolves already-tracking requests to their current "
            "tips."
        )
    if thawed and dropped:
        notes.append(
            "Dropped packages are reinstalled from the remaining request's "
            "resolution because another requested package may depend on them."
        )
    stamped = datetime.now(timezone.utc).isoformat(timespec="seconds")
    install_label = _record_install(state, None)
    completed: dict[str, object] = {
        "version": _STATE_VERSION,
        "install": install_label,
        "request": list(targets),
        "restore": None if thawed else saved,
        "added": _recorded_added(state),
        "catalog": None,
        "time": stamped,
    }
    pre_state = (
        _pending(
            {
                "version": _STATE_VERSION,
                "install": install_label,
                "request": list(requirements),
                "restore": list(saved) if saved is not None else [],
                "added": _recorded_added(state),
                "catalog": None,
                "time": stamped,
            }
        )
        if thawed
        else None
    )
    if (
        not index
        and not thawed
        and not moved
        and not dropped
        and targets == requirements
    ):
        notes.insert(
            0,
            "Every core and first-party request already tracks main; no "
            "packages changed.",
        )
        return OverlayPlan((), tuple(changes), tuple(notes), completed)
    command = installation.install_request(
        targets, reinstall=[*moved, *(package_name(raw) for raw in dropped)]
    )
    for name in (first_party if index else moved):
        command.extend(["--upgrade-package", name])
    return OverlayPlan(
        tuple(command),
        tuple(changes),
        tuple(notes),
        completed,
        thawed,
        pre_state,
    )


def environment_state(requirements: list[str] | None) -> str:
    """Classify first-party requests: releases, main, or custom."""
    if requirements is None:
        return "custom"
    first_party = {"medre", *_DEFAULT_BY_NAME}
    kinds = set()
    for raw in requirements:
        name = package_name(raw)
        if name not in first_party:
            continue
        default = GIT_CORE_SOURCE if name == "medre" else _GIT_BY_NAME[name]
        source = _direct_source(raw)
        if source is None:
            kinds.add("index")
            continue
        if source.startswith("git+"):
            base, ref, _ = _split_git_source(source)
            default_base, default_ref, _ = _split_git_source(
                _direct_source(default) or default
            )
            if base == default_base and ref == default_ref:
                kinds.add("main")
                continue
        kinds.add("other")
    if kinds == {"index"}:
        return "releases"
    if kinds == {"main"}:
        return "main"
    return "custom"


def overlay_summary(requirements: list[str] | None) -> dict[str, object]:
    """One display record for `sources show`: the current state and its hint.

    A saved pre-overlay request names the state 'overlay' even when the
    installed request drifted: replaying the saved request stays available,
    and the stale flag discloses the drift.
    """
    state = peek_overlay_state()
    record: dict[str, object] = {
        "install": str(state.get("install")) if state else None,
    }
    overlay_restore = _saved_restore(state)
    if state is None or overlay_restore is None:
        record["state"] = environment_state(requirements)
        record["leftovers"] = overlay_leftovers(state, requirements) if state else []
        return record
    stale = requirements is not None and not _overlay_active(state, requirements)
    record.update(
        state="overlay",
        stale=stale,
        catalog=state.get("catalog"),
        recorded=state.get("time"),
        pending=bool(state.get("pending")),
        restore_command="medre sources restore",
        leftovers=overlay_leftovers(state, requirements),
    )
    return record


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


def _installed_direct_record(name: str) -> dict[str, object] | None:
    """One parsed PEP 610 record for an installed distribution, else None."""
    try:
        raw = importlib.metadata.distribution(name).read_text("direct_url.json")
    except Exception:
        return None
    if not raw:
        return None
    try:
        direct = json.loads(raw)
    except ValueError:
        return None
    return direct if isinstance(direct, dict) else None


def overlay_leftovers(
    state: dict[str, object], requirements: list[str] | None
) -> list[tuple[str, str]]:
    """Overlay-added packages still installed from their overlay source.

    A leftover exists when an overlay-added distribution is no longer part of
    the request and its installed Git source is still the one the overlay
    named — the shape uv produces when a remaining requested package depends
    on it and an equal version keeps the request satisfied. Index-sourced
    additions cannot be told apart from their replacement and are never
    reported.
    """
    added = _recorded_added(state)
    if not added:
        return []
    if requirements is None:
        recorded = _string_list(state.get("request")) or []
        requirements = [str(value) for value in recorded]
    requested = {package_name(raw) for raw in requirements}
    leftovers = []
    for raw in added:
        name = package_name(raw)
        if name in requested:
            continue
        source = _direct_source(raw)
        if source is None or not source.startswith("git+"):
            continue
        base, _, _ = _split_git_source(source)
        direct = _installed_direct_record(name)
        if direct is None:
            continue
        url = direct.get("url")
        vcs = direct.get("vcs_info")
        if (
            not isinstance(url, str)
            or not isinstance(vcs, dict)
            or vcs.get("vcs") != "git"
        ):
            continue
        installed_base, _, _ = _split_git_source("git+" + url)
        if installed_base != base:
            continue
        label, _ = describe_direct_source(direct)
        leftovers.append((name, label))
    return leftovers


def capture_requirements() -> tuple[list[str], tuple[str, ...]]:
    """The explicit request capture records, from any supported install.

    Capture reads the receipt for a uv tool install and MEDRE's record or
    installed metadata elsewhere; it never runs a package operation and does
    not need uv.
    """
    try:
        return ToolInstallation.inspect().requirements(), ()
    except ToolManagementError:
        return venv_request()


def _capture_requirement(name: str, raw: str) -> str:
    """Reproduce one requirement at its installed commit for Git sources."""
    if _mutability_reason(raw) is None:
        return raw
    source = _direct_source(raw)
    if source is None or not source.startswith("git+"):
        raise ToolManagementError(
            f"{name} is installed from a mutable local source "
            f"({redact_source(source or raw)}); capture cannot reproduce it "
            "as an immutable catalog requirement. No file was written."
        )
    commit = _installed_commit(name)
    if commit is None:
        raise ToolManagementError(
            f"Cannot read the installed Git commit for {name}; capture "
            "refuses to record a requirement that would not reinstall the "
            "same artifact. No file was written."
        )
    body, marker = split_requirement_marker(raw)
    match = _REQUIREMENT.match(body)
    assert match is not None
    base, _, fragment = _split_git_source(source)
    captured = body[: match.end()] + " @ " + base + "@" + commit
    if fragment:
        captured += fragment
    if marker:
        captured += " ; " + marker
    package_name(captured)
    return captured


def capture_catalog(
    requirements: list[str], output: Path | None = None
) -> tuple[Path, dict[str, object]]:
    """Write a catalog that reproduces one explicit request.

    Git requirements are pinned to their installed commits so that applying
    the captured file back is a no-op; index and local requests are copied
    verbatim. Existing catalog aliases are reused for the entries they name.
    """
    for raw in requirements:
        package_name(raw)
        if _carries_secret(raw):
            raise ToolManagementError(
                "A requirement carries URL credentials or a query string; "
                "capturing it into a shareable file would publish them. "
                "Remove embedded credentials and use a credential helper. "
                "No file was written."
            )
    existing = load_source_catalog()
    alias_by_name: dict[str, str] = {}
    for alias, raw in existing.adapters.items():
        try:
            name = package_name(str(raw))
        except ToolManagementError:
            continue
        alias_by_name.setdefault(name, alias)
    adapters: dict[str, str] = {}
    used: set[str] = set()
    for raw in requirements[1:]:
        name = package_name(raw)
        captured = _capture_requirement(name, raw)
        alias = alias_by_name.get(name, name)
        if alias in used:
            alias = name
        if alias in used:
            raise ToolManagementError(
                f"Cannot choose a unique catalog alias for {name}. "
                "No file was written."
            )
        used.add(alias)
        adapters[alias] = captured
    core = _capture_requirement("medre", requirements[0])
    document: dict[str, object] = {"core": core, "adapters": adapters}
    target = (
        output
        if output is not None
        else resolve().config_file.parent / _CAPTURE_FILENAME
    )
    import yaml

    text = (
        "# Source overlay captured from this installation. Edit the lines under\n"
        "# test, then hand the file over:\n"
        "#   medre sources overlay FILE   (undo with 'medre sources restore')\n"
        + yaml.safe_dump(document, sort_keys=False)
    )
    tmp = target.parent / (target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise ToolManagementError(
            f"Cannot write the captured catalog at {target}. No file was written."
        ) from None
    reloaded = load_source_catalog(target, defaults={})
    if reloaded.core != core or reloaded.adapters != adapters:
        raise ToolManagementError(
            f"The captured catalog at {target} does not load back as written; "
            "delete it and retry capture."
        )
    return target, document
