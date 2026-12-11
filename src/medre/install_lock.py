"""Operator-state policy recording what adapter install sources resolve to.

Every adapter install and update resolves a requested Git ref to an exact
commit. This module keeps the operator's per-source policy — mode, requested
ref, and what the last managed operation resolved — beside the owned tool
environment, never in a repository. The policy is intent, not evidence: the uv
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
serialized. Deleting the file removes recorded intent. The uv receipt
retains its requests, including exact pins. An unreadable or malformed file
is an error, never silently ignored — a pinned source must not be guessed. URLs are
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
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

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
    "qualified_revisions",
    "record_installed",
    "remove_install_source",
    "resolve_ref",
    "save_install_sources",
    "short_commit",
]

LOCKFILE_VERSION = 1
LOCKFILE_FILENAME = "install-sources.json"
TRACK = "track"
PINNED = "pinned"
_MODES = (TRACK, PINNED)
_RECORD_KEYS = frozenset(
    {"mode", "url", "ref", "resolved", "resolved_at", "tracking_ref"}
)
_COMMIT_RE = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})")
_INSTANT_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")

_MANIFEST_RELPATH = Path(".github") / "adapter-compatibility.json"
_PACKAGE_ROOT = Path(__file__).resolve().parents[2]


def _normalized_ref(value: str | None) -> str | None:
    """Store full commits in lowercase; branch and tag names keep their case."""
    if value is not None and _COMMIT_RE.fullmatch(value):
        return value.lower()
    return value


def same_ref(left: str | None, right: str | None) -> bool:
    """Compare SHA spellings while keeping branch and tag names case-sensitive."""
    return _normalized_ref(left) == _normalized_ref(right)


def _valid_repository(value: object) -> bool:
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        url = urlsplit(value.removeprefix("git+"))
        return bool(url.path) and (
            (url.scheme == "file" and url.path.startswith("/"))
            or (url.scheme in {"http", "https", "ssh", "git"} and bool(url.hostname))
        )
    except ValueError:
        return False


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
    return isinstance(ref, str) and _COMMIT_RE.fullmatch(ref) is not None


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
    tracking_ref: str | None = None

    def as_document(self) -> dict[str, Any]:
        """The JSON object stored under the source's distribution name."""
        return {
            "mode": self.mode,
            "url": redact_source(self.url),
            "ref": self.ref,
            "resolved": self.resolved,
            "resolved_at": self.resolved_at,
            "tracking_ref": self.tracking_ref,
        }


def environment_identity(prefix: Path | None = None) -> str:
    """Identify the tool environment a policy applies to."""
    return os.path.normcase(str((prefix or Path(sys.prefix)).resolve()))


def lockfile_path(path: Path | None = None, *, environment: Path | None = None) -> Path:
    """Keep policy beside the replaceable tool prefix, independent of MEDRE_HOME."""
    prefix = Path(environment_identity(environment))
    return (
        path
        if path is not None
        else prefix.parent / f".{prefix.name}.medre-{LOCKFILE_FILENAME}"
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate policy member")
        result[key] = value
    return result


def load_install_sources(
    path: Path | None = None, *, environment: Path | None = None
) -> dict[str, InstallSource]:
    """Read this environment's policy; only a missing file means no policy.

    A file that exists but cannot be trusted — unreadable, non-JSON, unknown
    version, unknown keys, or a malformed record — is an error. Silently
    treating it as absent would let an install advance a pinned source, which
    no operation may do. A file written for another tool environment is
    refused rather than treated as absent.
    """
    target = lockfile_path(path, environment=environment)
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        raise ToolManagementError(
            f"Cannot read the install source policy file: {target}"
        ) from None
    try:
        document = json.loads(text, object_pairs_hook=_unique_object)
    except ValueError:
        raise ToolManagementError(
            f"Corrupt install source policy file: {target}. Repair or delete "
            "it; a pinned adapter source must never be guessed."
        ) from None
    if (
        not isinstance(document, dict)
        or document.keys() - {"version", "environment", "sources"}
        or type(document.get("version")) is not int
        or document.get("version") != LOCKFILE_VERSION
        or not isinstance(document.get("environment"), str)
        or not isinstance(document.get("sources"), dict)
    ):
        raise ToolManagementError(
            f"Unsupported install source policy file: {target}. Expected version "
            f"{LOCKFILE_VERSION} with a 'sources' mapping; repair or delete the file."
        )
    if document.get("environment") != environment_identity(environment):
        raise ToolManagementError(
            "Install source policy belongs to another environment; no packages changed."
        )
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
        tracking_ref = raw.get("tracking_ref")
        if (
            mode not in _MODES
            or not _valid_repository(url)
            or not isinstance(ref, (str, type(None)))
            or mode == PINNED
            and not is_immutable_ref(ref)
            or isinstance(ref, str)
            and (
                not ref or any(c.isspace() or ord(c) < 32 for c in ref) or "://" in ref
            )
            or tracking_ref is not None
            and (
                not isinstance(tracking_ref, str)
                or not tracking_ref
                or any(c.isspace() or ord(c) < 32 for c in tracking_ref)
                or "://" in tracking_ref
            )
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
        key = package_name(name)
        if key in sources:
            raise ToolManagementError(
                "Duplicate normalized distribution in install source policy."
            )
        assert isinstance(url, str)  # checked by _valid_repository
        sources[key] = InstallSource(
            mode,
            redact_source(url),
            _normalized_ref(ref),
            _normalized_ref(resolved),
            resolved_at,
            _normalized_ref(tracking_ref),
        )
    return sources


def save_install_sources(
    sources: Mapping[str, InstallSource],
    path: Path | None = None,
    *,
    environment: Path | None = None,
) -> Path:
    """Write this environment's policy atomically; a failure preserves the old file."""
    target = lockfile_path(path, environment=environment)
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
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staged, target)
        except BaseException:
            try:
                os.unlink(staged)
            except OSError:
                pass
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
    tracking_ref: str | None = None,
) -> dict[str, InstallSource]:
    """Record what one install or update resolved, timestamped now."""
    if mode not in _MODES:
        raise ToolManagementError(f"Unsupported install source mode: {mode!r}")
    record = InstallSource(
        mode, redact_source(url), ref, resolved, _now(), tracking_ref
    )
    name = package_name(name)
    return {
        **{key: value for key, value in sources.items() if key != name},
        name: record,
    }


def remove_install_source(
    sources: Mapping[str, InstallSource], name: str
) -> dict[str, InstallSource]:
    """Drop recorded intent without changing the installer request."""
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
    if ref is not None and is_immutable_ref(ref):
        return ref.lower()
    if ref is not None and (
        not ref or any(c.isspace() or ord(c) < 32 for c in ref) or "://" in ref
    ):
        raise ToolManagementError(
            "Invalid Git revision; supply a branch, tag or full commit."
        )
    if ref is None:
        patterns = ["HEAD"]
    elif ref.startswith("refs/tags/"):
        patterns = [ref + "^{}", ref]
    elif ref.startswith("refs/heads/") or ref == "HEAD":
        patterns = [ref]
    else:
        patterns = [f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"]
    # A subdirectory belongs to the package request, not Git transport.
    url = urlunsplit(urlsplit(url)._replace(fragment=""))
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--", url, *patterns],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolManagementError(
            f"Cannot resolve Git ref {ref!r} in {redact_source(url)} ({type(exc).__name__})."
        ) from None
    if result.returncode:
        raise ToolManagementError(
            f"Cannot resolve Git ref {ref!r} in {redact_source(url)}: "
            "git ls-remote failed; check the repository and credentials."
        )
    commits: dict[str, str] = {}
    for line in result.stdout.splitlines():
        commit, _, name = line.partition("\t")
        if _COMMIT_RE.fullmatch(commit.strip()) and name.strip():
            commits[name.strip()] = commit.strip()
    if (
        len(patterns) == 3
        and patterns[-1] in commits
        and any(pattern in commits for pattern in patterns[:2])
    ):
        raise ToolManagementError(
            "Git ref is ambiguous between a branch and tag; use refs/heads/ or refs/tags/."
        )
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
    consistent: bool = True


def installed_sources(
    names: Collection[str], *, prefix: Path | None = None
) -> dict[str, InstalledArtifact]:
    """Map requested distributions to the Git sources actually installed.

    For a tool environment, corroborate the receipt request and any commit
    fragment against freshly read distribution metadata. A receipt alone
    cannot prove what is installed. Without a prefix, inspect the current
    interpreter metadata. Non-Git installations have no Git artifact.
    """
    wanted = {package_name(name) for name in names}
    metadata = _metadata_sources(prefix)
    if prefix is None:
        return {name: artifact for name, artifact in metadata.items() if name in wanted}
    receipt = _receipt_sources(prefix)
    artifacts = {}
    for name in wanted & receipt.keys():
        requested = receipt[name]
        observed = metadata.get(name)
        if observed is None:
            artifacts[name] = InstalledArtifact(
                requested.url, requested.ref, None, False
            )
            continue
        artifacts[name] = InstalledArtifact(
            observed.url,
            requested.ref,
            observed.resolved,
            same_repository(requested.url, observed.url)
            and same_ref(requested.ref, observed.ref)
            and (
                requested.resolved is None
                or requested.resolved.lower() == (observed.resolved or "").lower()
            ),
        )
    return artifacts


def same_repository(left: str, right: str) -> bool:
    # Display redaction is never used to construct a request. Compare only
    # the repository/subdirectory identity, excluding URL credentials.
    return redact_source(left.removeprefix("git+")) == redact_source(
        right.removeprefix("git+")
    )


def _receipt_sources(prefix: Path) -> dict[str, InstalledArtifact]:
    from medre.package_sources import git_source
    from medre.tool_management import ToolInstallation

    installation = ToolInstallation.from_receipt(prefix)
    requirements = installation.requested_requirements()
    artifacts: dict[str, InstalledArtifact] = {}
    for raw, requirement in zip(
        installation.receipt["requirements"], requirements, strict=True
    ):
        parsed = git_source(requirement)
        if parsed is None:
            continue
        fragment = (
            urlsplit(raw["git"]).fragment
            if isinstance(raw, dict) and isinstance(raw.get("git"), str)
            else None
        )
        artifacts[package_name(requirement)] = InstalledArtifact(
            parsed[0][4:], parsed[1], fragment if is_immutable_ref(fragment) else None
        )
    return artifacts


def _metadata_sources(prefix: Path | None = None) -> dict[str, InstalledArtifact]:
    import importlib.metadata

    from medre.tool_management import _subdirectory_fragment

    paths = (
        None
        if prefix is None
        else [
            str(p)
            for p in (
                *prefix.glob("lib/python*/site-packages"),
                prefix / "Lib/site-packages",
            )
            if p.is_dir()
        ]
    )
    artifacts: dict[str, InstalledArtifact] = {}
    distributions = (
        importlib.metadata.distributions()
        if paths is None
        else importlib.metadata.distributions(path=paths)
    )
    for distribution in distributions:
        try:
            name = package_name(distribution.metadata["Name"])
            direct = json.loads(distribution.read_text("direct_url.json") or "null")
            if not isinstance(direct, dict):
                continue
            vcs = direct.get("vcs_info") or {}
            url = direct.get("url")
            ref = vcs.get("requested_revision")
            commit = vcs.get("commit_id")
            if (
                vcs.get("vcs") != "git"
                or not isinstance(url, str)
                or not is_immutable_ref(commit)
            ):
                continue
            subdirectory = direct.get("subdirectory")
            if isinstance(subdirectory, str) and subdirectory:
                url += _subdirectory_fragment(subdirectory)
            artifacts[name] = InstalledArtifact(
                url, ref if isinstance(ref, str) else None, commit
            )
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            continue
    return artifacts


def validate_pins(
    records: Mapping[str, InstallSource],
    requirements: Collection[str],
    *,
    explicit: Collection[str] = (),
    current: Collection[str] = (),
) -> None:
    """Validate the complete planned request before any managed mutation."""
    from medre.package_sources import git_source

    desired = {package_name(raw): raw for raw in requirements}
    previously_requested = {package_name(raw) for raw in current}
    for name, record in records.items():
        if (
            record.mode != PINNED
            or name in explicit
            or (name not in desired and name not in previously_requested)
        ):
            continue
        parsed = git_source(desired[name]) if name in desired else None
        if (
            parsed is None
            or not same_ref(parsed[1], record.ref)
            or not same_repository(parsed[0][4:], record.url)
        ):
            raise ToolManagementError(
                f"{name} is pinned at {record.ref}; this request would replace or remove the pin. Unpin it or explicitly select a new pin first. No packages changed."
            )


def verify_pin(
    name: str, record: InstallSource, artifact: InstalledArtifact | None
) -> None:
    if (
        artifact is None
        or not artifact.consistent
        or not is_immutable_ref(record.ref)
        or not same_ref(artifact.ref, record.ref)
        or not same_ref(artifact.resolved, record.ref)
        or not same_repository(record.url, artifact.url)
    ):
        raise ToolManagementError(
            f"Cannot verify the requested pin for {name} against the receipt and installed metadata; previous policy retained. Inspect 'medre sources show'."
        )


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
    if resolved is None or not is_immutable_ref(resolved):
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
    if not same_repository(record.url, artifact.url) or not same_ref(
        record.ref, artifact.ref
    ):
        return "stale"
    if not is_immutable_ref(artifact.resolved):
        return "unknown"
    if not artifact.consistent:
        return "stale"
    expected = record.ref if record.mode == PINNED else record.resolved
    if expected is None:
        return "unknown"
    return "current" if same_ref(expected, artifact.resolved) else "stale"
