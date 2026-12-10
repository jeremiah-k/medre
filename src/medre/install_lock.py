"""Operator-state policy recording what adapter install sources resolve to.

Every adapter install and update resolves a requested Git ref to an exact
commit. This module keeps the operator's per-source policy — mode, requested
ref, and what the last managed operation resolved — in MEDRE's state
directory, never in a repository. The policy is intent, not evidence: the uv
receipt and the installed distribution metadata are what actually ran, and
every reader compares the policy against that evidence instead of trusting
either side.

Two modes exist:

- ``track`` (the default) resolves the recorded ref at install/update time.
  This is the historical behavior, made legible by recording the resolution.
- ``pinned`` installs exactly one resolved commit. MEDRE resolves a branch or
  tag once, writes the full commit into the uv request, and verifies the
  installed commit afterwards — the enforcement lives in the installer
  request, not only in the policy file.

The policy is scoped to one tool environment and mutations to it are
serialized. A missing file means "resolve on the next install": deleting it
reverts to resolve-on-install. An unreadable or malformed file is an error,
never silently ignored — a pinned source must not be guessed. URLs are
redacted before they are written, so the policy file carries no credentials.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Collection, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

from medre.config.paths import resolve
from medre.tool_management import ToolManagementError, package_name, redact_source

__all__ = [
    "LOCKFILE_FILENAME",
    "LOCKFILE_VERSION",
    "PINNED",
    "InstallSource",
    "InstalledArtifact",
    "TRACK",
    "age_label",
    "installed_sources",
    "is_immutable_ref",
    "load_install_sources",
    "locate_compatibility_manifest",
    "lockfile_path",
    "manifest_agreement",
    "policy_lock",
    "qualified_revisions",
    "record_installed",
    "remove_install_source",
    "resolve_ref",
    "save_install_sources",
    "set_source_mode",
    "short_commit",
]

LOCKFILE_VERSION = 1
LOCKFILE_FILENAME = "install-sources.json"
TRACK = "track"
PINNED = "pinned"
_MODES = (TRACK, PINNED)
_RECORD_KEYS = frozenset({"mode", "url", "ref", "resolved", "resolved_at"})
_COMMIT_RE = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")
_INSTANT_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")

_MANIFEST_RELPATH = Path(".github") / "adapter-compatibility.json"
_PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def _now() -> str:
    """One UTC instant in the policy file's stored format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def short_commit(value: str | None) -> str | None:
    """Return the display form of a resolved commit."""
    return value[:12] if value else None


def age_label(resolved_at: str | None, *, now: datetime | None = None) -> str:
    """Humanize how long ago a source resolved; display only, never persisted."""
    if resolved_at is None:
        return "unknown"
    try:
        resolved = datetime.strptime(resolved_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return "unknown"
    current = now or datetime.now(timezone.utc)
    seconds = (current - resolved).total_seconds()
    if seconds < 0:
        return "0m"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return "0m"


def is_immutable_ref(ref: str | None) -> bool:
    """A full commit SHA never moves; branches, tags and HEAD can."""
    return ref is not None and _COMMIT_RE.fullmatch(ref) is not None


# ---------------------------------------------------------------------------
# Policy file
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstallSource:
    """One recorded adapter install source and what it last resolved to.

    ``url`` is a display form: credentials are redacted before the record is
    written, so every reader of the policy file is automatically
    credential-free. ``ref`` is the revision this policy enforces — for a
    pinned source, the exact commit written into the uv request; ``None``
    means the source installs the repository's default branch without naming
    it. ``resolved`` is the full commit that request last resolved to,
    ``None`` when the operation completed without an observable commit.
    """

    mode: str
    url: str
    ref: str | None
    resolved: str | None = None
    resolved_at: str | None = None

    def as_document(self) -> dict[str, Any]:
        """The JSON object stored under the source's distribution name."""
        return {
            "mode": self.mode,
            "url": self.url,
            "ref": self.ref,
            "resolved": self.resolved,
            "resolved_at": self.resolved_at,
        }


def environment_identity(prefix: Path | None = None) -> str:
    """Identify the tool environment a policy applies to."""
    return str((prefix or Path(sys.prefix)).resolve())


def lockfile_path(path: Path | None = None) -> Path:
    """Resolve the policy file inside MEDRE's operator state directory."""
    return path if path is not None else resolve().state_dir / LOCKFILE_FILENAME


@contextmanager
def policy_lock(path: Path | None = None, *, exclusive: bool = True):
    """Serialize policy mutations across processes.

    Reads share the file; a load-modify-save mutation holds an exclusive lock
    so concurrent managed operations cannot interleave and lose a record.
    Windows source-state mutations are unsupported, so the lock is a no-op
    where it cannot exist.
    """
    target = lockfile_path(path)
    if sys.platform == "win32" or not exclusive:
        yield
        return
    import fcntl

    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def load_install_sources(
    path: Path | None = None, *, environment: Path | None = None
) -> dict[str, InstallSource]:
    """Read this environment's policy; a missing or foreign file is no policy.

    A file that exists but cannot be trusted — unreadable, non-JSON, unknown
    version, unknown keys, or a malformed record — is an error. Silently
    treating it as absent would let an install advance a pinned source, which
    no operation may do. A file written for another tool environment is not
    this environment's policy and is reported as absent here; the evidence in
    the receipt and installed metadata remains the truth either way.
    """
    target = lockfile_path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        raise ToolManagementError(
            f"Cannot read the install source policy file: {target}"
        ) from None
    if not text.strip():
        return {}  # the serialized-mutation lock created the file; no policy yet
    try:
        document = json.loads(text)
    except ValueError:
        raise ToolManagementError(
            f"Corrupt install source policy file: {target}. Repair or delete "
            "it; a pinned adapter source must never be guessed."
        ) from None
    if (
        not isinstance(document, dict)
        or document.keys() - {"version", "environment", "sources"}
        or document.get("version") != LOCKFILE_VERSION
        or not isinstance(document.get("sources"), dict)
    ):
        raise ToolManagementError(
            f"Unsupported install source policy file: {target}. Expected version "
            f"{LOCKFILE_VERSION} with a 'sources' mapping; repair or delete the file."
        )
    if document.get("environment") != environment_identity(environment):
        return {}
    sources: dict[str, InstallSource] = {}
    for name, raw in document["sources"].items():
        if (
            not isinstance(name, str)
            or not isinstance(raw, dict)
            or raw.keys() - _RECORD_KEYS
        ):
            raise ToolManagementError(
                f"Malformed install source record for {name!r} in {target}."
            )
        mode = raw.get("mode")
        url, ref = raw.get("url"), raw.get("ref")
        resolved, resolved_at = raw.get("resolved"), raw.get("resolved_at")
        if (
            mode not in _MODES
            or not isinstance(url, str)
            or not isinstance(ref, (str, type(None)))
            or mode == PINNED
            and not isinstance(ref, str)
            or isinstance(ref, str)
            and (not ref or any(c.isspace() or ord(c) < 32 for c in ref))
            or resolved is not None
            and (
                not isinstance(resolved, str) or _COMMIT_RE.fullmatch(resolved) is None
            )
            or resolved_at is not None
            and (
                not isinstance(resolved_at, str)
                or _INSTANT_RE.fullmatch(resolved_at) is None
            )
        ):
            raise ToolManagementError(
                f"Malformed install source record for {name!r} in {target}."
            )
        sources[package_name(name)] = InstallSource(
            mode, url, ref, resolved, resolved_at
        )
    return sources


def save_install_sources(
    sources: Mapping[str, InstallSource],
    path: Path | None = None,
    *,
    environment: Path | None = None,
) -> Path:
    """Write this environment's policy atomically; a failure preserves the old file."""
    target = lockfile_path(path)
    document = {
        "version": LOCKFILE_VERSION,
        "environment": environment_identity(environment),
        "sources": {name: sources[name].as_document() for name in sorted(sources)},
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, staged = tempfile.mkstemp(
            dir=target.parent, prefix=f".{LOCKFILE_FILENAME}-"
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(document, stream, indent=2)
                stream.write("\n")
            os.replace(staged, target)
        except BaseException:
            os.unlink(staged)
            raise
    except OSError as exc:
        raise ToolManagementError(
            f"Cannot write the install source policy file at {target}: {exc}"
        ) from None
    return target


# ---------------------------------------------------------------------------
# Record transitions
# ---------------------------------------------------------------------------


def record_installed(
    sources: Mapping[str, InstallSource],
    name: str,
    *,
    mode: str,
    url: str,
    ref: str | None,
    resolved: str | None,
) -> dict[str, InstallSource]:
    """Record what one install or update resolved, timestamped now."""
    if mode not in _MODES:
        raise ToolManagementError(f"Unsupported install source mode: {mode!r}")
    record = InstallSource(mode, redact_source(url), ref, resolved, _now())
    return {
        **{key: value for key, value in sources.items() if key != name},
        name: record,
    }


def set_source_mode(
    sources: Mapping[str, InstallSource], name: str, mode: str
) -> dict[str, InstallSource]:
    """Switch an existing record between track and pinned."""
    if mode not in _MODES:
        raise ToolManagementError(f"Unsupported install source mode: {mode!r}")
    key = package_name(name)
    record = sources.get(key)
    if record is None:
        raise ToolManagementError(
            f"No recorded install source for {key}; run 'medre adapters install {key}' first."
        )
    return {**sources, key: replace(record, mode=mode)}


def remove_install_source(
    sources: Mapping[str, InstallSource], name: str
) -> dict[str, InstallSource]:
    """Drop one record; the adapter reverts to resolve-on-next-install."""
    key = package_name(name)
    return {key_: value for key_, value in sources.items() if key_ != key}


# ---------------------------------------------------------------------------
# Git ref resolution and installed artifacts
# ---------------------------------------------------------------------------


def resolve_ref(url: str, ref: str | None) -> str:
    """Resolve a branch or tag to the full commit a pin must enforce.

    A full SHA passes through unchanged. Anything else is resolved exactly
    once against the remote with ``git ls-remote`` — a tag prefers its peeled
    commit so annotated tags pin the commit, not the tag object. Resolution
    failure is an error: a pin that cannot name its commit is not a pin.
    """
    if is_immutable_ref(ref):
        return ref
    if not ref:
        patterns = ["HEAD"]
    elif "/" in ref:
        patterns = [ref, f"refs/tags/{ref}^{{}}", f"refs/heads/{ref}"]
    else:
        patterns = [f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"]
    try:
        result = subprocess.run(
            ["git", "ls-remote", url, *patterns],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolManagementError(
            f"Cannot resolve Git ref {ref!r} in {redact_source(url)}: {exc}"
        ) from None
    if result.returncode:
        raise ToolManagementError(
            f"Cannot resolve Git ref {ref!r} in {redact_source(url)}: "
            f"{result.stderr.strip() or 'git ls-remote failed'}"
        )
    commits: dict[str, str] = {}
    for line in result.stdout.splitlines():
        commit, _, name = line.partition("\t")
        if _COMMIT_RE.fullmatch(commit.strip()) and name.strip():
            commits[name.strip()] = commit.strip()
    for pattern in patterns:
        if pattern in commits:
            return commits[pattern]
    raise ToolManagementError(
        f"Git ref {ref!r} does not resolve in {redact_source(url)}; "
        "pin a full commit SHA, an existing tag, or a branch."
    )


@dataclass(frozen=True)
class InstalledArtifact:
    """What one installed distribution's own metadata records about its source.

    ``url`` is the repository location without a requested ref, ``ref`` the
    revision the installer was asked for (``None`` for a default-branch
    install), and ``resolved`` the full commit actually installed. Index and
    local installations have no Git artifact and are never reported.
    """

    url: str
    ref: str | None
    resolved: str | None


def installed_sources(
    names: Collection[str], *, prefix: Path | None = None
) -> dict[str, InstalledArtifact]:
    """Map requested distributions to the Git sources actually installed.

    A uv tool installation records the requested revision and the resolved
    commit in its receipt's Git requirement, so *prefix* is the tool
    environment whose receipt is re-read from disk. Other in-place
    installations expose the same facts through installed
    ``direct_url.json`` metadata. Distributions without a Git artifact are
    omitted rather than guessed.
    """
    wanted = {package_name(name) for name in names}
    artifacts = (
        _receipt_sources(prefix) if prefix is not None else _metadata_sources()
    )
    return {name: artifact for name, artifact in artifacts.items() if name in wanted}


def _receipt_sources(prefix: Path) -> dict[str, InstalledArtifact]:
    from medre.tool_management import ToolInstallation

    installation = ToolInstallation.from_receipt(prefix)
    artifacts: dict[str, InstalledArtifact] = {}
    for raw in installation.receipt["requirements"]:
        if not isinstance(raw, dict) or not isinstance(raw.get("git"), str):
            continue
        try:
            url = urlsplit(raw["git"])
        except ValueError:
            continue
        query = parse_qs(url.query, keep_blank_values=True)
        ref = next(
            (query[key][0] for key in ("rev", "branch", "tag") if query.get(key)),
            None,
        )
        if not isinstance(raw.get("name"), str):
            continue
        artifacts[package_name(raw["name"])] = InstalledArtifact(
            urlunsplit((url.scheme, url.netloc, url.path, "", "")),
            ref or None,
            url.fragment if _COMMIT_RE.fullmatch(url.fragment or "") else None,
        )
    return artifacts


def _metadata_sources() -> dict[str, InstalledArtifact]:
    import importlib.metadata

    artifacts: dict[str, InstalledArtifact] = {}
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata["Name"]
        if not isinstance(name, str):
            continue
        try:
            raw = distribution.read_text("direct_url.json")
        except Exception:  # metadata discovery is best effort
            continue
        if not raw:
            continue
        try:
            direct = json.loads(raw)
            vcs = direct.get("vcs_info") or {}
            url = direct.get("url")
            ref = vcs.get("requested_revision")
            commit = vcs.get("commit")
        except (ValueError, AttributeError):
            continue
        if (
            isinstance(url, str)
            and url
            and (ref is None or isinstance(ref, str))
            and isinstance(commit, str)
            and _COMMIT_RE.fullmatch(commit)
        ):
            artifacts[package_name(name)] = InstalledArtifact(url, ref, commit)
    return artifacts


# ---------------------------------------------------------------------------
# Compatibility manifest agreement
# ---------------------------------------------------------------------------


def locate_compatibility_manifest() -> Path | Traversable | None:
    """Find the compatibility snapshot for this installation.

    The built resource is authoritative when present; editable installs
    otherwise use their own source checkout. An installation without either
    reports ``None``. Another checkout discovered from the working directory
    never supplies the running installation's pins.
    """
    from importlib.resources import files

    packaged = files("medre").joinpath("_data", "adapter-compatibility.json")
    if packaged.is_file():
        return packaged
    # Only the source file's own src-layout checkout can supply a fallback.
    # Wheel locations must not borrow an incidental parent/cwd snapshot.
    source = _PACKAGE_ROOT / "src" / "medre" / "install_lock.py"
    if source.resolve() != Path(__file__).resolve():
        return None
    candidate = _PACKAGE_ROOT / _MANIFEST_RELPATH
    return candidate if candidate.is_file() else None


def qualified_revisions() -> dict[str, str]:
    """Map distribution names to the manifest's qualified commits.

    The manifest is information here, not enforcement: a snapshot that is
    missing or unreadable yields an empty mapping, and agreement stays
    unknown rather than failing an operation.
    """
    path = locate_compatibility_manifest()
    if path is None:
        return {}
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {}
    revisions: dict[str, str] = {}
    if not isinstance(entries, list):
        return revisions
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        distribution, ref = entry.get("distribution"), entry.get("ref")
        if (
            isinstance(distribution, str)
            and isinstance(ref, str)
            and _COMMIT_RE.fullmatch(ref)
        ):
            revisions[package_name(distribution)] = ref
    return revisions


def manifest_agreement(resolved: str | None, distribution: str) -> str | None:
    """Compare a resolved commit with the manifest: ``match``, ``different`` or ``None``.

    ``None`` means the comparison is unknown — no qualified revision for this
    distribution, or no resolved commit to compare. ``different`` states only
    that the resolved commit differs from the qualified revision; it implies
    neither direction nor incompatibility. Agreement never blocks an
    operation: tracking past the qualified revision is allowed and only
    reported.
    """
    if resolved is None or _COMMIT_RE.fullmatch(resolved) is None:
        return None
    qualified = qualified_revisions().get(package_name(distribution))
    if qualified is None:
        return None
    return "match" if resolved.lower() == qualified.lower() else "different"


def policy_state(
    record: InstallSource | None, artifact: InstalledArtifact | None
) -> str:
    """Reconcile one policy record against the environment's evidence.

    ``current`` means the evidence agrees with the recorded policy.
    ``stale`` means they contradict — the environment moved past the policy,
    or the policy no longer describes the request. ``unknown`` means there is
    nothing to compare: no policy record, no Git artifact, or an incomplete
    resolution. Neither side is silently trusted; the caller reports the
    state as-is.
    """
    if record is None or artifact is None:
        return "unknown"
    if record.mode == PINNED and not is_immutable_ref(record.ref):
        return "stale"  # a pin the request can move is not a pin
    if not is_immutable_ref(artifact.resolved):
        return "unknown"
    ref_agrees = record.ref is None or record.ref == artifact.ref
    resolved_agrees = record.resolved is None or record.resolved.lower() == (
        artifact.resolved or ""
    ).lower()
    return "current" if ref_agrees and resolved_agrees else "stale"
