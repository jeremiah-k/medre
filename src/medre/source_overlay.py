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
import tempfile
from collections.abc import Collection, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlsplit, urlunsplit

from packaging.markers import InvalidMarker, Marker
from packaging.requirements import InvalidRequirement, Requirement
from packaging.version import Version

from medre.config.paths import resolve
from medre.runtime.installation_summary import describe_direct_source
from medre.self_upgrade import _retain_extras
from medre.tool_management import (
    _NAME,
    _REQUIREMENT,
    DEFAULT_CORE_SOURCE,
    DEFAULT_SOURCES,
    GIT_CORE_SOURCE,
    GIT_SOURCES,
    SourceCatalog,
    ToolInstallation,
    ToolManagementError,
    VenvBackend,
    _subdirectory_fragment,
    _uv_owned_prefix,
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
        dry_run: bool = False,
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
    preflight: tuple[str, ...] = ()


def _replay_commands(
    installation: PackageBackend,
    requirements: list[str],
    *,
    editable: dict[str, bool],
    reinstall: Collection[str],
    upgrade: Collection[str] = (),
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Build the installer and its resolver-only check from one request."""
    upgrade_flags = [part for name in upgrade for part in ("--upgrade-package", name)]
    command = installation.install_request(
        requirements, editable=editable, reinstall=reinstall
    )
    preflight = installation.install_request(
        requirements, editable=editable, reinstall=reinstall, dry_run=True
    )
    return (*command, *upgrade_flags), (*preflight, *upgrade_flags)


# ---------------------------------------------------------------------------
# Restore-point state file
# ---------------------------------------------------------------------------


def overlay_state_path() -> Path:
    """Keep the restore point beside MEDRE's other mutable state."""
    return resolve().state_dir / _STATE_FILENAME


def _installation_identity() -> str:
    return os.path.normcase(str(Path(sys.prefix).resolve()))


def _source_lock_path(prefix: Path | None = None) -> Path:
    # The installer may replace the environment itself. Keep the lock outside
    # it, independent of MEDRE_HOME, and never unlink a held lock file.
    prefix = (prefix or Path(sys.prefix)).resolve()
    return prefix.parent / f".{prefix.name}.medre-sources.lock"


@contextmanager
def source_state_lock(prefix: Path | None = None) -> Iterator[tuple[int, ...]]:
    """Serialize source-state changes for one interpreter on supported hosts."""
    import fcntl

    paths = (
        _source_lock_path(prefix) if prefix is not None else _source_lock_path(),
        overlay_state_path().with_suffix(".lock"),
    )
    descriptors: list[int] = []
    try:
        for path in paths:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                descriptor = os.open(
                    path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
                )
                descriptors.append(descriptor)
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ToolManagementError(
                    f"Another source-state operation is running, or the lock at {path} is unavailable."
                ) from None
        # The installer inherits these open file descriptions. Even if the
        # parent exits abruptly, the child holds both locks until it exits.
        yield tuple(descriptors)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


@contextmanager
def source_policy_read_lock(prefix: Path) -> Iterator[None]:
    """Read a managed install without writing a lock file on first inspection."""
    if os.name != "posix":
        yield  # managed mutations are unsupported on Windows
        return
    import fcntl

    path = _source_lock_path(prefix)
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        yield
        # A first mutation could create the lock after the initial lookup.
        if path.exists():
            raise ToolManagementError(
                "Install sources changed during inspection."
            ) from None
        return
    except OSError:
        raise ToolManagementError("Cannot inspect the install source lock.") from None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            raise ToolManagementError(
                "An install source change is in progress."
            ) from None
        yield
    finally:
        os.close(descriptor)


def _record_requirements(state: dict[str, object]) -> list[str]:
    values: list[str] = []
    for key in ("request", "restore", "added", "historical_added", "pending_request"):
        items = state.get(key)
        if items is None:
            continue
        if not isinstance(items, list) or any(
            not isinstance(item, str) for item in items
        ):
            raise ToolManagementError("The overlay restore point file is unusable.")
        values.extend(items)
    return values


def _validate_record_sources(state: dict[str, object]) -> None:
    for key in ("request", "restore", "pending_request"):
        items = state.get(key)
        if items is not None:
            request = _string_list(items)
            if request is None:
                raise ToolManagementError("The overlay restore point file is unusable.")
            names = [package_name(raw) for raw in request]
            if names[0] != "medre" or len(names) != len(set(names)):
                raise ToolManagementError(
                    "The overlay restore point contains an ambiguous request."
                )
    for raw in _record_requirements(state):
        package_name(raw)
        if _carries_secret(raw):
            raise ToolManagementError(
                "A requirement carries URL credentials or a query string; MEDRE cannot record it."
            )


def save_overlay_state(state: dict[str, object]) -> Path:
    """Atomically persist a pending or completed installation-bound record."""
    path = overlay_state_path()
    _validate_record_sources(state)
    _read_overlay_state_if_present()
    state = {**state, "prefix": _installation_identity()}
    tmp: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".source-overlay-",
            delete=False,
        ) as stream:
            tmp = Path(stream.name)
            stream.write(json.dumps(state, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except OSError:
        raise ToolManagementError(
            f"Cannot write the overlay record at {path}; any previous record is retained. "
            "Inspect 'medre sources show'."
        ) from None
    finally:
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)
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
    if state.get("prefix") != _installation_identity():
        raise ToolManagementError(
            "The overlay record belongs to another installation or has no installation identity. "
            "Use the original interpreter or a separate MEDRE_HOME; do not replay this record."
        )
    modes = state.get("restore_editable")
    if modes is not None and (
        not isinstance(modes, dict)
        or any(not isinstance(v, bool) for v in modes.values())
    ):
        raise ToolManagementError("The overlay restore point file is unusable.")
    if "extras_known" in state and not isinstance(state["extras_known"], bool):
        raise ToolManagementError("The overlay restore point file is unusable.")
    _validate_record_sources(state)
    return state


def _read_overlay_state_if_present() -> dict[str, object] | None:
    path = overlay_state_path()
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise ToolManagementError(
            "Cannot inspect the overlay restore point file."
        ) from None
    return load_overlay_state()


def read_record() -> list[str] | None:
    """MEDRE's last installed request, or None when nothing is recorded."""
    state = _read_overlay_state_if_present()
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
    scheme = rest.find("://")
    if scheme != -1:
        slash = rest.find("/", scheme + 3)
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


def _active_requirement(raw: str) -> bool:
    _, marker = split_requirement_marker(raw)
    if marker is None:
        return True
    try:
        return Marker(marker).evaluate()
    except (InvalidMarker, ValueError):
        raise ToolManagementError(
            f"Cannot evaluate the environment marker for {package_name(raw)}. No packages changed."
        ) from None


def _installed_fragment(direct: dict[str, object]) -> str | None:
    if direct.get("subdirectory") is None:
        return None
    return _subdirectory_fragment(direct["subdirectory"])


def _git_identity_matches(source: str, direct: dict[str, object]) -> bool:
    base, _, fragment = _split_git_source(source)
    url = direct.get("url")
    vcs = direct.get("vcs_info")
    if not isinstance(url, str) or not isinstance(vcs, dict) or vcs.get("vcs") != "git":
        return False
    try:
        return base == "git+" + url and fragment == _installed_fragment(direct)
    except ToolManagementError:
        return False


def _installed_commit(name: str, requirement: str | None = None) -> str | None:
    """Read a Git commit only from matching PEP 610 provenance when supplied."""
    direct = _installed_direct_record(name)
    if direct is None:
        return None
    vcs = direct.get("vcs_info")
    if not isinstance(vcs, dict) or vcs.get("vcs") != "git":
        return None
    if requirement is not None:
        source = _direct_source(requirement)
        if (
            source is None
            or not source.startswith("git+")
            or not _git_identity_matches(source, direct)
        ):
            return None
    commit = vcs.get("commit_id")
    if isinstance(commit, str) and _COMMIT.fullmatch(commit):
        return commit
    return None


def _freeze_index_requirement(name: str, raw: str) -> str:
    """Freeze a mutable index request without changing its extras or marker."""
    try:
        requirement = Requirement(raw)
    except InvalidRequirement:
        raise ToolManagementError(f"Invalid index requirement for {name}.") from None
    # An exact non-wildcard equality already fixes the selected version.
    if len(requirement.specifier) == 1 and any(
        spec.operator in {"==", "==="} and "*" not in spec.version
        for spec in requirement.specifier
    ):
        return raw
    try:
        dist = importlib.metadata.distribution(name)
        version = Version(dist.version)
        if dist.read_text("direct_url.json") or not requirement.specifier.contains(
            version, prereleases=True
        ):
            raise ValueError
    except (importlib.metadata.PackageNotFoundError, AttributeError, ValueError):
        raise ToolManagementError(
            f"Cannot freeze the installed index version for {name}; its metadata does not match the request. No packages changed."
        ) from None
    body, marker = split_requirement_marker(raw)
    match = _REQUIREMENT.match(body)
    assert match is not None
    return (
        body[: match.end()] + "==" + str(version) + (" ; " + marker if marker else "")
    )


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
    commit = _installed_commit(name, raw)
    if commit is None:
        raise ToolManagementError(
            f"Cannot read the installed Git commit for {name} from matching "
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
    if not _active_requirement(previous) or not _active_requirement(target):
        return False
    installed = _installed_commit(name, previous)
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
    if not _active_requirement(raw):
        return display + " (inactive)"
    commit = _installed_commit(name, raw)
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
    return bool(url.query or url.password) or bool(
        url.username and url.scheme not in {"git+ssh", "ssh"}
    )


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
    if target == previous:
        return previous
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


def _backend_kind(installation: PackageBackend) -> str:
    if isinstance(installation, ToolInstallation):
        return "uv tool"
    if isinstance(installation, VenvBackend):
        return installation.kind
    return install_kind()


def _recorded_added(state: dict[str, object] | None) -> list[str]:
    """The requirement strings the last overlay added, kept for leftovers."""
    if state is None:
        return []
    added = state.get("added")
    if isinstance(added, list):
        return [str(value) for value in added if isinstance(value, str)]
    return []


def _active_added(state: dict[str, object] | None) -> list[str]:
    return _recorded_added(state) if _saved_restore(state) is not None else []


def _historical_added(state: dict[str, object] | None) -> list[str]:
    if state is None:
        return []
    history = state.get("historical_added")
    previous = (
        [str(raw) for raw in history if isinstance(raw, str)]
        if isinstance(history, list)
        else []
    )
    if _saved_restore(state) is None:
        previous.extend(_recorded_added(state))
    return list(dict.fromkeys(previous))


def _extras_known(
    installation: PackageBackend, existing: dict[str, object] | None
) -> bool:
    if isinstance(installation, ToolInstallation):
        return True
    if existing is not None:
        return existing.get("extras_known") is True
    return bool(getattr(installation, "extras_known", False))


def _editable_modes(
    installation: PackageBackend, requirements: list[str]
) -> dict[str, bool]:
    modes = {package_name(raw): False for raw in requirements}
    if isinstance(installation, ToolInstallation):
        for entry in installation.receipt["requirements"]:
            if isinstance(entry, dict) and "editable" in entry:
                modes[package_name(entry["name"])] = True
    elif isinstance(installation, VenvBackend):
        for name in modes:
            direct = _installed_direct_record(name)
            info = direct.get("dir_info") if direct else None
            modes[name] = isinstance(info, dict) and info.get("editable") is True
    return modes


def _restore_modes(state: dict[str, object]) -> dict[str, bool]:
    modes = state.get("restore_editable")
    return (
        {str(name): bool(value) for name, value in modes.items()}
        if isinstance(modes, dict)
        else {}
    )


def _merged_additions(
    existing: dict[str, object] | None, added: list[str], targets: list[str]
) -> list[str]:
    additions = {package_name(raw): raw for raw in _active_added(existing)}
    additions.update((package_name(raw), raw) for raw in added)
    for raw in targets:
        name = package_name(raw)
        if name in additions:
            additions[name] = raw
    return list(additions.values())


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


def _recorded_commits(state: dict[str, object]) -> dict[str, str]:
    """The installed Git commits the completed record observed, else empty."""
    commits = state.get("installed_commits")
    if not isinstance(commits, dict):
        return {}
    return {
        str(name): str(commit)
        for name, commit in commits.items()
        if isinstance(commit, str) and _COMMIT.fullmatch(commit)
    }


def _drifted_names(state: dict[str, object]) -> set[str]:
    """Packages whose installed Git artifact moved since the record was written.

    Receipt strings survive an installer re-resolving a moving source, so the
    recorded commit identities carry the drift the strings cannot show.
    """
    requests = {
        package_name(raw): raw for raw in _string_list(state.get("request")) or []
    }
    return {
        name
        for name, commit in _recorded_commits(state).items()
        if name in requests
        and _active_requirement(requests[name])
        and _installed_commit(name, requests[name]) != commit
    }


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
        raise ToolManagementError(
            f"Installed metadata for {name} is not a direct source record."
        )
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
        raise ToolManagementError(
            f"Installed metadata for {name} names an unsupported direct source."
        )
    if "subdirectory" in direct:
        if urlsplit(requirement.split(" @ ", 1)[1]).fragment:
            raise ToolManagementError(
                f"Installed metadata for {name} has conflicting source fragments."
            )
        requirement += _subdirectory_fragment(direct["subdirectory"])
    package_name(requirement)
    return requirement


def venv_request() -> tuple[list[str], tuple[str, ...]]:
    """The explicit request for an in-place install, or a metadata baseline.

    MEDRE's request record is the source of truth once one exists; pip and
    pipx keep no replayable request. The baseline covers medre and every
    installed medre-adapter-* distribution. Extras cannot be discovered from
    installed metadata and are recorded as absent, never guessed.
    """
    state = _read_overlay_state_if_present()
    extras_note = (
        "Installed extras cannot be discovered from this installer's metadata; "
        "the baseline records none. Capture, edit, and apply the catalog to add any required extras."
    )
    if state is not None:
        record = _string_list(state.get("request"))
        assert record is not None
        return record, () if state.get("extras_known") is True else (extras_note,)
    names: set[str] = set()
    for dist in importlib.metadata.distributions():
        try:
            name = dist.metadata["Name"]
        except KeyError:
            continue
        if package_name(name).startswith("medre-adapter-"):
            names.add(package_name(name))
    requirements = [
        requirement
        for name in ("medre", *sorted(names | set(_DEFAULT_BY_NAME)))
        if (requirement := _baseline_requirement(name)) is not None
    ]
    if not requirements or package_name(requirements[0]) != "medre":
        raise ToolManagementError(
            "Cannot find installed MEDRE core metadata; no request can be captured."
        )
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
        extras_known=not any("extras cannot be discovered" in note for note in notes),
    )


def display_requirements() -> list[str] | None:
    """The explicit request for show, whatever installer is running.

    The uv tool receipt is authoritative for a tool install; a non-tool
    interpreter falls back to MEDRE's record or the metadata baseline.
    Deployment projects, checkouts and system interpreters have no
    MEDRE-managed request and display none.
    """
    try:
        return capture_requirements()[0]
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
    persisted by the caller before installation and completed after success.
    """
    requirements = installation.requirements()
    existing = _read_overlay_state_if_present()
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
    matched_pins: dict[str, str] = {}
    for raw in requirements:
        name = package_name(raw)
        if name in named:
            target = _retained_target(named[name], raw)
            if target == raw or _matches_installed(target, raw, name):
                if target != raw:
                    matched_pins[name] = target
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
            if _active_requirement(target):
                reinstall.append(name)
            changed = True
            changes.append(
                OverlayChange(
                    name, "moved", _current_display(raw, name), redact_source(target)
                )
            )
            continue
        if not _active_requirement(raw):
            targets.append(raw)
            changes.append(
                OverlayChange(name, "inactive", redact_source(raw), redact_source(raw))
            )
            continue
        source = _direct_source(raw)
        if source is None:
            pinned = _freeze_index_requirement(name, raw)
        elif _mutability_reason(raw) is not None:
            pinned = _pinned_requirement(name, raw)
        else:
            pinned = raw
        if pinned == raw:
            targets.append(raw)
            changes.append(
                OverlayChange(
                    name, "unchanged", _current_display(raw, name), redact_source(raw)
                )
            )
            continue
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
        if _active_requirement(raw):
            reinstall.append(name)
        changed = True
        changes.append(
            OverlayChange(name, "added", "not installed", redact_source(raw))
        )
    if existing is not None and existing.get("pending"):
        if _saved_restore(existing) is None or existing.get("pending_action") not in {
            None,
            "overlay",
        }:
            raise ToolManagementError(
                "An earlier source-state operation is unfinished; finish that switch or restore before applying another overlay."
            )
        if not isinstance(installation, ToolInstallation):
            changed = True
            reinstall.extend(package_name(raw) for raw in targets)
    if not changed:
        # An interrupted earlier apply leaves a pending record behind; the
        # matching replay finalizes it so the record matches the environment.
        if (
            existing is not None
            and existing.get("pending")
            and isinstance(installation, ToolInstallation)
            and existing.get("pending_action") == "overlay"
            and existing.get("pending_request") == requirements
        ):
            record = dict(existing)
            record.pop("pending", None)
            record.pop("pending_request", None)
            record.pop("pending_action", None)
            record["request"] = list(requirements)
            return OverlayPlan(
                (),
                tuple(changes),
                (
                    "The catalog already matches the installed request; no packages changed.",
                ),
                record,
            )
        if existing is not None and existing.get("pending"):
            raise ToolManagementError(
                "The pending overlay does not match the installed request; restore it before applying a different catalog."
            )
        return OverlayPlan(
            (),
            tuple(changes),
            (
                "The catalog already matches the installed request; no packages changed.",
            ),
        )
    # A matching captured pin is a no-op in isolation, but must actually be
    # pinned if another package causes a complete installer replay.
    targets = [matched_pins.get(package_name(raw), raw) for raw in targets]
    changes = [
        (
            OverlayChange(
                row.package,
                "frozen",
                row.current,
                redact_source(matched_pins[row.package]),
            )
            if row.package in matched_pins
            else row
        )
        for row in changes
    ]
    saved = _saved_restore(existing)
    notes = [
        "Unnamed active Git and index sources freeze at their installed commits "
        "and versions until the saved request is restored. Inactive requests are preserved.",
        "The previous request is recorded before installation; the overlay is marked complete only after success.",
    ]
    if saved is not None:
        notes.append(
            "An overlay restore point already exists; the original pre-overlay "
            "request is kept so it stays reachable."
        )
    restore_point = saved if saved is not None else list(requirements)
    modes = _editable_modes(installation, requirements)
    restore_modes = (
        _restore_modes(existing)
        if saved is not None and existing is not None
        else modes
    )
    target_modes = {
        package_name(raw): modes.get(package_name(raw), False) and raw in requirements
        for raw in targets
    }
    additions = _merged_additions(existing, added, targets)
    stamped = datetime.now(timezone.utc).isoformat(timespec="seconds")
    install_label = _record_install(existing, install or _backend_kind(installation))
    pre_state: dict[str, object] = {
        "version": _STATE_VERSION,
        "prefix": _installation_identity(),
        "install": install_label,
        "request": list(requirements),
        "restore": list(restore_point),
        "added": additions,
        "historical_added": _historical_added(existing),
        "extras_known": _extras_known(installation, existing),
        "restore_editable": restore_modes,
        "pending_request": list(targets),
        "pending_action": "overlay",
        "catalog": catalog_path,
        "time": stamped,
        "pending": True,
    }
    state: dict[str, object] = {
        "version": _STATE_VERSION,
        "prefix": _installation_identity(),
        "install": install_label,
        "request": list(targets),
        "restore": list(restore_point),
        "added": additions,
        "historical_added": _historical_added(existing),
        "extras_known": _extras_known(installation, existing),
        "restore_editable": restore_modes,
        "catalog": catalog_path,
        "time": stamped,
    }
    _validate_record_sources(pre_state)
    _validate_record_sources(state)
    command, preflight = _replay_commands(
        installation,
        targets,
        editable=target_modes,
        reinstall=list(dict.fromkeys(reinstall)),
    )
    return OverlayPlan(
        command,
        tuple(changes),
        tuple(notes),
        state,
        pre_state=pre_state,
        preflight=preflight,
    )


def _restore_with_external_requests(
    state: dict[str, object], saved: list[str], current: list[str]
) -> list[str]:
    """Undo overlay-owned additions without dropping later explicit installs."""
    owned = {package_name(raw) for raw in (*saved, *_active_added(state))}
    return [*saved, *(raw for raw in current if package_name(raw) not in owned)]


def plan_overlay_restore(installation: PackageBackend) -> OverlayPlan:
    """Replay the saved pre-overlay request and drop the recorded apply."""
    current = installation.requirements()
    state = load_overlay_state()
    restore = _saved_restore(state)
    if restore is None:
        raise ToolManagementError(
            "No overlay restore point exists; 'medre sources overlay FILE' records one."
        )
    restore = _restore_with_external_requests(state, restore, current)
    for value in restore:
        package_name(value)
    recorded_request = _string_list(state.get("request")) or []
    applied = [str(value) for value in recorded_request]
    drifted = _drifted_names(state)
    current_names = {package_name(raw): raw for raw in current}
    restore_names = {package_name(raw): raw for raw in restore}
    notes = []
    if current != applied or drifted:
        notes.append(
            "The installation changed since the overlay was applied; replaying "
            "the saved request anyway."
        )
    dropped = list(
        dict.fromkeys(
            name
            for name in (
                *current_names,
                *(package_name(raw) for raw in _active_added(state)),
            )
            if name not in restore_names
        )
    )
    changed = []
    changes = []
    for name, saved in restore_names.items():
        now = current_names.get(name)
        label = "unchanged" if now == saved and name not in drifted else "restore"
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
    current_modes = _editable_modes(installation, current)
    modes = {
        name: mode
        for name, mode in {**current_modes, **_restore_modes(state)}.items()
        if name in restore_names
    }
    stamped = datetime.now(timezone.utc).isoformat(timespec="seconds")
    recorded_request = _string_list(state.get("request")) or []
    pre_state: dict[str, object] = {
        "version": _STATE_VERSION,
        "prefix": _installation_identity(),
        "install": _record_install(state, None),
        "request": [str(value) for value in recorded_request],
        "restore": list(restore),
        "added": _active_added(state),
        "historical_added": _historical_added(state),
        "extras_known": _extras_known(installation, state),
        "restore_editable": modes,
        "pending_request": list(restore),
        "pending_request_changed": current != restore,
        "pending_action": "restore",
        "catalog": None,
        "time": stamped,
        "pending": True,
    }
    record: dict[str, object] = {
        "version": _STATE_VERSION,
        "prefix": _installation_identity(),
        "install": _record_install(state, None),
        "request": list(restore),
        "restore": None,
        "added": _recorded_added(state),
        "historical_added": _historical_added(state),
        "extras_known": _extras_known(installation, state),
        "catalog": None,
        "time": stamped,
    }
    if (
        isinstance(installation, ToolInstallation)
        and state.get("pending")
        and state.get("pending_action") == "restore"
        and state.get("pending_request_changed") is True
        and state.get("pending_request") == current == restore
        and modes == current_modes
    ):
        return OverlayPlan((), (), ("The saved request is already installed.",), record)
    if state.get("pending"):
        notes.append(
            "The overlay may not have completed; the saved restore point is "
            "replayed as recorded."
        )
    if state.get("pending"):
        changed = list(restore_names)
    changed.extend(
        name for name, mode in modes.items() if mode != current_modes.get(name, False)
    )
    command, preflight = _replay_commands(
        installation,
        restore,
        editable=modes,
        reinstall=list(dict.fromkeys([*changed, *dropped])),
    )
    return OverlayPlan(
        command,
        tuple(changes),
        tuple(notes),
        record,
        pre_state=pre_state,
        preflight=preflight,
    )


# ---------------------------------------------------------------------------
# Whole-environment states: pypi and main
# ---------------------------------------------------------------------------


def plan_state_switch(
    installation: PackageBackend,
    *,
    target: str,
    drop_requirements: Collection[str] = (),
) -> OverlayPlan:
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
    state = _read_overlay_state_if_present()
    base_requirements = requirements
    saved = _saved_restore(state)
    thawed = state is not None and saved is not None
    notes = []
    if state is not None and saved is not None:
        base_requirements = _restore_with_external_requests(state, saved, requirements)
        notes.append(
            "The overlay is undone by this switch from its saved restore "
            "point; the restore point is removed after the install succeeds."
        )
        if not _overlay_active(state, requirements) or _drifted_names(state):
            notes.append(
                "The installation changed since the overlay was applied; the "
                "saved restore point is applied as recorded."
            )
    explicit = {package_name(raw): raw for raw in requirements}
    baseline = {package_name(raw): raw for raw in base_requirements}
    drop_names = set()
    for raw in drop_requirements:
        if not re.fullmatch(_NAME, raw):
            raise ToolManagementError("--drop-requirement expects a distribution name.")
        name = package_name(raw)
        if name == "medre" or name.startswith("medre-adapter-"):
            raise ToolManagementError(
                f"--drop-requirement cannot remove {name}; it is a MEDRE package."
            )
        if name not in explicit and name not in baseline:
            raise ToolManagementError(
                f"{name} is not an explicit installer requirement."
            )
        drop_names.add(name)
    base_requirements = [
        raw for name, raw in baseline.items() if name not in drop_names
    ]
    target_names = baseline.keys() - drop_names
    candidates = {package_name(raw): raw for raw in _active_added(state) if thawed}
    candidates.update(explicit)
    candidates.update({name: baseline[name] for name in drop_names if name in baseline})
    dropped = [raw for name, raw in candidates.items() if name not in target_names]
    current_by_name = {package_name(raw): raw for raw in requirements}
    drifted = _drifted_names(state) if thawed and state is not None else set()
    targets: list[str] = []
    changes: list[OverlayChange] = []
    moved: list[str] = []
    first_party: list[str] = []
    for raw in (*requirements, *base_requirements):
        if _carries_secret(raw):
            raise ToolManagementError(
                "A requirement carries URL credentials or a query string; MEDRE cannot record it."
            )
    for raw in base_requirements:
        name = package_name(raw)
        if name == "medre":
            source = GIT_CORE_SOURCE if not index else DEFAULT_CORE_SOURCE
        elif name in _DEFAULT_BY_NAME:
            source = _GIT_BY_NAME[name] if not index else _DEFAULT_BY_NAME[name]
        else:
            targets.append(raw)
            if current_by_name.get(name) != raw or name in drifted:
                moved.append(name)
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
        current = current_by_name.get(name, raw)
        first_party.append(name)
        if resolved != current_by_name.get(name) or name in drifted:
            moved.append(name)
            changes.append(
                OverlayChange(
                    name,
                    "moved",
                    _current_display(current, name),
                    redact_source(resolved),
                )
            )
        else:
            changes.append(
                OverlayChange(
                    name,
                    "kept" if index else "refreshed",
                    _current_display(current, name),
                    redact_source(resolved),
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
        notes.append(
            "Save this request first ('medre sources capture'): the release "
            "this switch installs provides these 'sources' commands only if "
            "it is new enough, and if it is not, the original installer "
            "command is the way back."
        )
    else:
        notes.append(
            "Core and first-party adapters are resolved against the latest main tips."
        )
    if dropped:
        notes.append(
            "Dropped requirements are omitted from the replay. If a remaining package "
            "needs one of them, uv reinstalls it from the remaining requirements."
        )
    stamped = datetime.now(timezone.utc).isoformat(timespec="seconds")
    install_label = _record_install(state, _backend_kind(installation))
    completed: dict[str, object] = {
        "version": _STATE_VERSION,
        "prefix": _installation_identity(),
        "install": install_label,
        "request": list(targets),
        "restore": None,
        "added": _recorded_added(state),
        "historical_added": _historical_added(state),
        "extras_known": _extras_known(installation, state),
        "catalog": None,
        "time": stamped,
    }
    pre_state = _pending(
        {
            "version": _STATE_VERSION,
            "prefix": _installation_identity(),
            "install": install_label,
            "request": list(requirements),
            "restore": list(saved) if saved is not None else None,
            "added": _recorded_added(state),
            "historical_added": _historical_added(state),
            "extras_known": _extras_known(installation, state),
            "restore_editable": _restore_modes(state) if state is not None else {},
            "pending_request": list(targets),
            "pending_action": "switch",
            "catalog": None,
            "time": stamped,
        }
    )
    if state is not None and state.get("pending"):
        moved.extend(package_name(raw) for raw in targets)
    modes = _editable_modes(installation, requirements)
    if thawed and state is not None:
        modes.update(_restore_modes(state))
    target_modes = {
        name: enabled and name not in first_party
        for name, enabled in modes.items()
        if name in {package_name(raw) for raw in targets}
    }
    current_modes = _editable_modes(installation, requirements)
    moved.extend(
        name
        for name, enabled in target_modes.items()
        if enabled != current_modes.get(name, False)
    )
    _validate_record_sources(completed)
    if pre_state is not None:
        _validate_record_sources(pre_state)
    command, preflight = _replay_commands(
        installation,
        targets,
        editable=target_modes,
        reinstall=list(
            dict.fromkeys([*moved, *(package_name(raw) for raw in dropped)])
        ),
        upgrade=first_party,
    )
    return OverlayPlan(
        command,
        tuple(changes),
        tuple(notes),
        completed,
        clear_state=thawed,
        pre_state=pre_state,
        preflight=preflight,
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
            base, ref, fragment = _split_git_source(source)
            default_base, default_ref, default_fragment = _split_git_source(
                _direct_source(default) or default
            )
            if (
                base == default_base
                and ref == default_ref
                and fragment == default_fragment
            ):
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
    try:
        state = _read_overlay_state_if_present()
    except ToolManagementError as exc:
        return {
            "state": environment_state(requirements),
            "record_error": str(exc),
            "leftovers": [],
        }
    record: dict[str, object] = {
        "install": str(state.get("install")) if state else None,
    }
    overlay_restore = _saved_restore(state)
    if state is None or overlay_restore is None:
        record["state"] = environment_state(requirements)
        if state is not None and state.get("pending"):
            record["pending"] = True
        record["leftovers"] = overlay_leftovers(state, requirements) if state else []
        return record
    stale = requirements is not None and (
        not _overlay_active(state, requirements) or bool(_drifted_names(state))
    )
    record.update(
        state="overlay",
        stale=stale,
        catalog=state.get("catalog"),
        recorded=state.get("time"),
        pending=bool(state.get("pending")),
        restore_command="medre sources restore"
        + (" --allow-in-place" if state.get("install") == "venv" else ""),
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


def _archive_hashes(direct: dict[str, object]) -> dict[str, str]:
    info = direct.get("archive_info")
    if not isinstance(info, dict):
        return {}
    hashes = info.get("hashes")
    result = (
        {
            str(key): value
            for key, value in hashes.items()
            if isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]+", value)
        }
        if isinstance(hashes, dict)
        else {}
    )
    legacy = info.get("hash")
    if isinstance(legacy, str):
        algorithm, _, digest = legacy.partition("=")
        if re.fullmatch(r"[a-fA-F0-9]+", digest):
            result.setdefault(algorithm, digest)
    return result


def _direct_artifact_matches(raw: str, direct: dict[str, object]) -> bool:
    source = _direct_source(raw)
    if source is None:
        return False
    if source.startswith("git+"):
        if not _git_identity_matches(source, direct):
            return False
        _, ref, _ = _split_git_source(source)
        vcs = direct.get("vcs_info")
        return isinstance(vcs, dict) and (
            ref is None or _COMMIT.fullmatch(ref) is None or vcs.get("commit_id") == ref
        )
    url = direct.get("url")
    if not isinstance(url, str) or "vcs_info" in direct:
        return False
    if not isinstance(direct.get("archive_info"), dict) and not isinstance(
        direct.get("dir_info"), dict
    ):
        return False
    try:
        requested, installed = urlsplit(source), urlsplit(url)
        if requested._replace(fragment="") != installed._replace(fragment=""):
            return False
        fragment = parse_qs(requested.fragment, keep_blank_values=True)
        installed_fragment = _installed_fragment(direct)
        expected_subdirectory = (
            parse_qs(installed_fragment[1:]) if installed_fragment else {}
        )
        if fragment.pop("subdirectory", None) != expected_subdirectory.get(
            "subdirectory"
        ):
            return False
    except (ValueError, ToolManagementError):
        return False
    hashes = _archive_hashes(direct)
    return all(
        len(values) == 1 and hashes.get(key, "").lower() == values[0].lower()
        for key, values in fragment.items()
    )


def _with_source(raw: str, source: str) -> str:
    body, marker = split_requirement_marker(raw)
    match = _REQUIREMENT.match(body)
    assert match is not None
    return body[: match.end()] + " @ " + source + (" ; " + marker if marker else "")


def _observed_addition(raw: str) -> str:
    """Record the immutable identity of an installed addition, when observable."""
    if not _active_requirement(raw):
        return raw
    source = _direct_source(raw)
    if source is None:
        return raw
    direct = _installed_direct_record(package_name(raw))
    if direct is None or not _direct_artifact_matches(raw, direct):
        return raw
    if source.startswith("git+"):
        vcs = direct.get("vcs_info")
        commit = vcs.get("commit_id") if isinstance(vcs, dict) else None
        if isinstance(commit, str) and _COMMIT.fullmatch(commit):
            base, _, fragment = _split_git_source(source)
            return _with_source(raw, base + "@" + commit + (fragment or ""))
    else:
        # Only append a validated immutable archive hash; local directories
        # have path identity but no content identity in PEP 610 metadata.
        digest = _archive_hashes(direct).get("sha256")
        if digest and len(digest) == 64:
            url = urlsplit(source)
            if not parse_qs(url.fragment).get("sha256"):
                fragment = "&".join(filter(None, (url.fragment, "sha256=" + digest)))
                return _with_source(raw, urlunsplit(url._replace(fragment=fragment)))
    return raw


def completed_overlay_record(state: dict[str, object]) -> dict[str, object]:
    """Record observed artifact identities after a successful overlay replay."""
    if _saved_restore(state) is None:
        return state
    additions = [_observed_addition(raw) for raw in _active_added(state)]
    commits: dict[str, str] = {}
    for raw in _string_list(state.get("request")) or []:
        if not _active_requirement(raw):
            continue
        name = package_name(raw)
        source = _direct_source(raw)
        if source is None or not source.startswith("git+"):
            continue
        commit = _installed_commit(name, raw)
        if commit is not None:
            commits[name] = commit
    return {**state, "added": additions, "installed_commits": commits}


def overlay_leftovers(
    state: dict[str, object], requirements: list[str] | None
) -> list[tuple[str, str]]:
    """Report no-longer-requested additions still carrying overlay provenance.

    Git commits and archive hashes distinguish replacements at the same URL.
    Local directories have path identity only. Index-only installations do
    not identify the supplying index or artifact through direct_url.json.
    Historical artifacts are diagnostic candidates, never active ownership.
    """
    if requirements is None:
        requirements = _string_list(state.get("request")) or []
    requested = {package_name(raw) for raw in requirements if _active_requirement(raw)}
    leftovers: dict[str, str] = {}
    for raw in (*_active_added(state), *_historical_added(state)):
        name = package_name(raw)
        if name in requested or name in leftovers or not _active_requirement(raw):
            continue
        direct = _installed_direct_record(name)
        if direct is not None and _direct_artifact_matches(raw, direct):
            label, _ = describe_direct_source(direct)
            leftovers[name] = label
    return list(leftovers.items())


def capture_requirements() -> tuple[list[str], tuple[str, ...]]:
    """The explicit request capture records, from any supported install.

    Capture reads the receipt for a uv tool install and MEDRE's record or
    installed metadata elsewhere; it never runs a package operation and does
    not need uv.
    """
    prefix = Path(sys.prefix)
    receipt = prefix / "uv-receipt.toml"
    if receipt.exists() or receipt.is_symlink():
        return ToolInstallation.from_receipt(prefix).requirements(), ()
    if _uv_owned_prefix(prefix, os.environ) or install_kind() not in {"pipx", "venv"}:
        raise ToolManagementError(
            "No supported installation request is available for capture."
        )
    return venv_request()


def _capture_requirement(name: str, raw: str) -> str:
    """Reproduce one requirement at its installed commit for Git sources."""
    if not _active_requirement(raw):
        return raw
    source = _direct_source(raw)
    # Named local sources are explicit catalog entries, not unnamed sources
    # that the overlay planner would need to freeze. Their path is portable
    # only when the recipient has the same file or directory.
    if source is None or not source.startswith("git+"):
        return raw
    commit = _installed_commit(name, raw)
    if commit is None:
        raise ToolManagementError(
            f"Cannot read the installed Git commit for {name} from matching metadata; capture "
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
    reserved = {
        alias_by_name[name]
        for raw in requirements[1:]
        if (name := package_name(raw)) in alias_by_name
    }
    for raw in requirements[1:]:
        name = package_name(raw)
        captured = _capture_requirement(name, raw)
        alias = alias_by_name.get(name, name)
        if name not in alias_by_name:
            suffix = 2
            while alias in used or alias in reserved:
                alias = f"{name}-{suffix}"
                suffix += 1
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
    tmp: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=".source-capture-",
            delete=False,
        ) as stream:
            tmp = Path(stream.name)
            stream.write(text)
        reloaded = load_source_catalog(tmp, defaults={})
        if reloaded.core != core or reloaded.adapters != adapters:
            raise ToolManagementError(
                "The captured catalog did not round-trip; no file was written."
            )
        os.replace(tmp, target)
    except OSError:
        raise ToolManagementError(
            f"Cannot write the captured catalog at {target}. No file was written."
        ) from None
    finally:
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)
    return target, document
