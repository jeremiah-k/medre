"""The install source policy records what adapter sources resolve to.

The policy is intent; the receipt and installed metadata are evidence. An
untrustworthy file is an error,
never a guess. Stored URLs carry no credentials, pins resolve to full
commits, and manifest agreement is information only — it never blocks an
operation.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from medre import install_lock as il
from medre.tool_management import ToolManagementError

SHA_A = "42697444c6cda37c180a86b7bf8a6566236a0cb3"
SHA_B = "a732d854bb9b94bdf26cb178d3abbddce8bb21d4"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path))
    original = il.lockfile_path
    monkeypatch.setattr(
        il,
        "lockfile_path",
        lambda path=None, *, environment=None: original(
            path, environment=environment or tmp_path / "env"
        ),
    )
    monkeypatch.setattr(
        il,
        "environment_identity",
        lambda prefix=None: str((prefix or tmp_path / "env").resolve()),
    )
    return tmp_path


def write_policy(path: Path, sources: dict, environment: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {"version": 1, "sources": sources}
    if environment is not None:
        document["environment"] = environment
    path.write_text(json.dumps(document))
    return path


# ---------------------------------------------------------------------------
# Load
# ---------------------------------------------------------------------------


def test_missing_policy_has_no_recorded_intent(home):
    assert il.load_install_sources() == {}
    assert il.lockfile_path() == home / ".env.medre-install-sources.json"


def test_round_trip_preserves_every_recorded_fact(home):
    il.save_install_sources(
        {
            "medre-adapter-matrix": il.InstallSource(
                il.TRACK,
                "https://github.com/jeremiah-k/medre-adapter-matrix.git",
                "main",
                SHA_A,
                "2026-12-10T04:12:00Z",
            ),
            "medre-adapter-lxmf": il.InstallSource(
                il.PINNED,
                "https://github.com/jeremiah-k/medre-adapter-lxmf.git",
                SHA_B,
                SHA_B,
                "2026-12-10T04:12:00Z",
            ),
        }
    )
    document = json.loads(il.lockfile_path().read_text())
    assert document["version"] == 1
    assert document["environment"] == il.environment_identity()
    assert set(document["sources"]) == {"medre-adapter-lxmf", "medre-adapter-matrix"}
    records = il.load_install_sources()
    assert records["medre-adapter-matrix"] == il.InstallSource(
        il.TRACK,
        "https://github.com/jeremiah-k/medre-adapter-matrix.git",
        "main",
        SHA_A,
        "2026-12-10T04:12:00Z",
    )
    assert records["medre-adapter-lxmf"].mode == il.PINNED


def test_policy_is_scoped_to_one_tool_environment(home, tmp_path):
    il.save_install_sources(
        {
            "medre-adapter-matrix": il.InstallSource(
                il.TRACK, "https://example.com/matrix.git", "main", SHA_A
            )
        },
        environment=tmp_path / "other-env",
    )
    stored = json.loads(
        il.lockfile_path(environment=tmp_path / "other-env").read_text()
    )
    assert stored["environment"] == str((tmp_path / "other-env").resolve())
    # Each environment has its own file, not one overwritable record.
    il.save_install_sources({}, environment=tmp_path / "this-env")
    assert il.load_install_sources(environment=tmp_path / "this-env") == {}
    records = il.load_install_sources(environment=tmp_path / "other-env")
    assert records["medre-adapter-matrix"].resolved == SHA_A


def policy_document(*, source: dict | None = None, **changes: object) -> str:
    record = {
        "mode": "track",
        "url": "https://example.invalid/adapter.git",
        "ref": "main",
    }
    if source is not None:
        record.update(source)
    return json.dumps(
        {"version": 1, "environment": "e", "sources": {"matrix": record}, **changes}
    )


@pytest.mark.parametrize(
    "document",
    [
        pytest.param("not json {", id="json"),
        pytest.param(policy_document(version=2), id="version"),
        pytest.param('{"environment":"e","sources":{}}', id="missing-version"),
        pytest.param('{"version":1,"sources":{}}', id="missing-environment"),
        pytest.param('{"version":1,"environment":"e"}', id="missing-sources"),
        pytest.param(policy_document(sources=[]), id="sources-type"),
        pytest.param(policy_document(extra=1), id="unknown-field"),
        pytest.param(policy_document(source={"mode": "yolo"}), id="mode"),
        pytest.param(
            policy_document(source={"ref": "", "resolved": SHA_A}), id="empty-ref"
        ),
        pytest.param(policy_document(source={"url": ""}), id="empty-url"),
        pytest.param(policy_document(source={"url": "https://"}), id="invalid-url"),
        pytest.param(policy_document(source={"resolved": "abc"}), id="commit"),
        pytest.param(
            policy_document(source={"resolved_at": "yesterday"}), id="timestamp"
        ),
        pytest.param(
            policy_document(source={"mode": "pinned", "ref": None}), id="missing-pin"
        ),
        pytest.param(policy_document(sources={"matrix": 7}), id="record-type"),
    ],
)
def test_untrustworthy_policies_fail_closed(home, monkeypatch, document):
    monkeypatch.setattr(
        il,
        "lockfile_path",
        lambda path=None, *, environment=None: home / "invalid.json",
    )
    monkeypatch.setattr(il, "environment_identity", lambda prefix=None: "e")
    path = il.lockfile_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document)
    with pytest.raises(ToolManagementError):
        il.load_install_sources()


def test_unreadable_policy_is_an_error_not_a_guess(home):
    path = il.lockfile_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(ToolManagementError):
        il.load_install_sources()


def test_record_keys_are_normalized(home):
    write_policy(
        il.lockfile_path(),
        {
            "Medre_Adapter.Matrix": {
                "mode": "track",
                "url": "https://example.invalid/adapter.git",
                "ref": "main",
            }
        },
        environment=il.environment_identity(),
    )
    assert list(il.load_install_sources()) == ["medre-adapter-matrix"]


# ---------------------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------------------


def test_record_installed_redacts_credentials_and_stamps_the_instant(home):
    records = il.record_installed(
        {},
        "medre-adapter-matrix",
        mode=il.TRACK,
        url="https://user:secret@example.com/medre-adapter-matrix.git?token=hidden",
        ref="main",
        resolved=SHA_A,
    )
    record = records["medre-adapter-matrix"]
    assert record.url == "https://example.com/medre-adapter-matrix.git?redacted"
    assert record.resolved == SHA_A
    assert record.resolved_at is not None
    datetime.strptime(record.resolved_at, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc
    )
    path = il.save_install_sources(records)
    stored = path.read_text()
    assert "secret" not in stored and "hidden" not in stored


def test_remove_clears_recorded_intent(home):
    records = il.record_installed(
        {},
        "medre-adapter-matrix",
        mode=il.TRACK,
        url="https://example.com/matrix.git",
        ref="main",
        resolved=SHA_A,
    )
    il.save_install_sources(il.remove_install_source(records, "medre-adapter-matrix"))
    assert il.load_install_sources() == {}
    assert il.lockfile_path().exists()


def test_policy_publication_keeps_old_file_on_replace_failure(home, monkeypatch):
    il.save_install_sources({})
    previous = il.lockfile_path().read_bytes()

    def fail(*args):
        raise OSError("injected")

    monkeypatch.setattr(il.os, "replace", fail)
    with pytest.raises(ToolManagementError):
        il.save_install_sources(
            {"x": il.InstallSource(il.TRACK, "https://example.com/x", "main", SHA_A)}
        )
    assert il.lockfile_path().read_bytes() == previous


# ---------------------------------------------------------------------------
# Git ref resolution
# ---------------------------------------------------------------------------


@pytest.fixture
def git_repo(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("Ref resolution requires Git")
    path = tmp_path / "medre-adapter-matrix"
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(
        ["git", "config", "user.email", "fixture@example.invalid"], cwd=path, check=True
    )
    subprocess.run(["git", "config", "user.name", "fixture"], cwd=path, check=True)
    (path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "1"\n')
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "one"],
        cwd=path,
        check=True,
    )
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=path,
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()
    subprocess.run(["git", "tag", "--no-sign", "v1.0"], cwd=path, check=True)
    return path, head


def test_resolve_ref_passes_full_commits_through(git_repo):
    path, head = git_repo
    assert il.resolve_ref(path.as_uri(), head) == head


def test_resolve_ref_resolves_a_branch_to_its_head(git_repo):
    path, head = git_repo
    assert il.resolve_ref(path.as_uri(), "main") == head


def test_resolve_ref_resolves_a_tag_to_its_commit(git_repo):
    path, head = git_repo
    assert il.resolve_ref(path.as_uri(), "v1.0") == head


def test_resolve_ref_resolves_the_default_branch(git_repo):
    path, head = git_repo
    assert il.resolve_ref(path.as_uri(), None) == head


def test_resolve_ref_fails_closed_for_unknown_refs(git_repo):
    path, _ = git_repo
    with pytest.raises(ToolManagementError, match="does not resolve"):
        il.resolve_ref(path.as_uri(), "v9.9")


# ---------------------------------------------------------------------------
# Reconciliation and agreement
# ---------------------------------------------------------------------------


def _artifact(ref, resolved):
    return il.InstalledArtifact("https://example.com/matrix.git", ref, resolved)


def test_policy_state_reports_agreement_and_contradiction():
    record = il.InstallSource(il.PINNED, "https://example.com/matrix.git", SHA_A, SHA_A)
    assert il.policy_state(record, _artifact(SHA_A, SHA_A)) == "current"
    assert il.policy_state(record, _artifact(SHA_A, SHA_B)) == "stale"
    moved = il.InstallSource(il.TRACK, "https://example.com/matrix.git", "main", SHA_A)
    assert il.policy_state(moved, _artifact("main", SHA_B)) == "stale"


def test_policy_state_is_unknown_without_something_to_compare():
    record = il.InstallSource(il.TRACK, "https://example.com/matrix.git", "main", SHA_A)
    assert il.policy_state(record, None) == "unknown"
    assert il.policy_state(None, _artifact("main", SHA_A)) == "unknown"
    assert il.policy_state(record, _artifact("main", None)) == "unknown"


def test_a_pin_recorded_as_a_moving_ref_is_stale():
    record = il.InstallSource(il.PINNED, "https://example.com/matrix.git", "v1", "1")
    assert il.policy_state(record, _artifact("v1", "1")) == "stale"


def test_immutable_refs_are_full_commits():
    assert il.is_immutable_ref(SHA_A)
    assert not il.is_immutable_ref("main")
    assert not il.is_immutable_ref("v1.2.0")
    assert not il.is_immutable_ref(None)


def test_age_label_reports_elapsed_time():
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    assert il.age_label(None) == "unknown"
    assert il.age_label("2026-12-10T11:30:00Z", now=now) == "30m"
    assert il.age_label("2026-12-09T12:00:00Z", now=now) == "1d"
    assert il.age_label("2026-12-10T10:00:00Z", now=now) == "2h"
    assert il.age_label("garbage", now=now) == "unknown"


# ---------------------------------------------------------------------------
# Compatibility manifest agreement
# ---------------------------------------------------------------------------


@pytest.fixture
def manifest(tmp_path, monkeypatch):
    path = tmp_path / "adapter-compatibility.json"
    path.write_text(
        json.dumps(
            [
                {
                    "transport": "matrix",
                    "repository": "jeremiah-k/medre-adapter-matrix",
                    "ref": SHA_A,
                    "distribution": "medre-adapter-matrix",
                }
            ]
        )
    )
    monkeypatch.setattr(il, "locate_compatibility_manifest", lambda: path)
    return path


def test_agreement_reports_match_and_different_but_never_blocks(manifest):
    assert il.manifest_agreement(SHA_A, "medre-adapter-matrix") == "match"
    assert il.manifest_agreement(SHA_B, "medre-adapter-matrix") == "different"
    assert il.manifest_agreement(SHA_A.lower(), "medre-adapter-matrix") == "match"


def test_agreement_is_unknown_without_a_comparison(manifest):
    assert il.manifest_agreement(None, "medre-adapter-matrix") is None
    assert il.manifest_agreement(SHA_A, "medre-adapter-lxmf") is None


def test_agreement_is_unknown_without_a_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(il, "locate_compatibility_manifest", lambda: None)
    assert il.manifest_agreement(SHA_A, "medre-adapter-matrix") is None
    assert il.qualified_revisions() == {}


def test_receipt_artifacts_carry_url_ref_and_resolved_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        il,
        "_metadata_sources",
        lambda prefix: {"medre-adapter-matrix": _artifact("main", SHA_A)},
    )
    (tmp_path / "uv-receipt.toml").write_text(
        "[tool]\n"
        "requirements = [\n"
        f'    {{ name = "medre", git = "https://example.com/core.git?rev=main#{"a" * 40}" }},\n'
        f'    {{ name = "medre-adapter-matrix", git = "https://example.com/matrix.git?rev=main#{SHA_A}" }},\n'
        '    { name = "indexed-adapter", specifier = "==1.2" },\n'
        "]\n"
        'entrypoints = [ { name = "medre", from = "medre" } ]\n'
    )
    artifacts = il.installed_sources(
        ["medre-adapter-matrix", "indexed-adapter"], prefix=tmp_path
    )
    assert set(artifacts) == {"medre-adapter-matrix"}
    artifact = artifacts["medre-adapter-matrix"]
    assert artifact.url == "https://example.com/matrix.git"
    assert artifact.ref == "main"
    assert artifact.resolved == SHA_A


def test_metadata_artifacts_read_direct_url_information(monkeypatch):
    import importlib.metadata
    from types import SimpleNamespace

    direct = json.dumps(
        {
            "url": "https://example.com/matrix.git",
            "vcs_info": {
                "vcs": "git",
                "requested_revision": "main",
                "commit_id": SHA_A,
            },
        }
    )

    def distributions():
        yield SimpleNamespace(
            metadata={"Name": "medre-adapter-matrix"},
            read_text=lambda name: direct if name == "direct_url.json" else None,
        )
        yield SimpleNamespace(
            metadata={"Name": "indexed-adapter"}, read_text=lambda name: None
        )

    monkeypatch.setattr(importlib.metadata, "distributions", distributions)
    artifacts = il.installed_sources(["medre-adapter-matrix", "indexed-adapter"])
    assert artifacts["medre-adapter-matrix"].resolved == SHA_A
    assert artifacts["medre-adapter-matrix"].ref == "main"


def test_policy_rejects_duplicate_members_and_normalized_names(home):
    path = il.lockfile_path()
    path.write_text(
        '{"version": 1, "version": 1, "environment": '
        + json.dumps(il.environment_identity())
        + ', "sources": {}}'
    )
    with pytest.raises(ToolManagementError, match="Corrupt"):
        il.load_install_sources()
    record = {
        "mode": "track",
        "url": "https://example.invalid/adapter.git",
        "ref": "main",
    }
    write_policy(
        path,
        {"medre-adapter-test": record, "medre_adapter_test": record},
        environment=il.environment_identity(),
    )
    with pytest.raises(ToolManagementError, match="Duplicate normalized"):
        il.load_install_sources()


def test_pin_retains_subdirectory_extras_and_marker():
    from medre.package_sources import git_source, pinned_requirement

    original = "medre-adapter-test[feature] @ git+https://example.invalid/monorepo.git@feature/line#subdirectory=packages/test ; python_version >= '3.11'"
    pinned = pinned_requirement("medre-adapter-test", original, ref=SHA_A)
    assert git_source(pinned) == (
        "git+https://example.invalid/monorepo.git#subdirectory=packages/test",
        SHA_A,
    )
    assert "[feature]" in pinned and "python_version" in pinned
    record = il.InstallSource(
        il.PINNED,
        "https://example.invalid/monorepo.git#subdirectory=packages/test",
        SHA_A,
        SHA_A,
        tracking_ref="feature/line",
    )
    il.validate_pins({"medre-adapter-test": record}, [pinned])
    with pytest.raises(ToolManagementError, match="would replace or remove"):
        il.validate_pins(
            {"medre-adapter-test": record},
            [pinned.replace("packages/test", "packages/other")],
        )


def test_exact_pin_verification_rejects_missing_or_contradictory_metadata():
    record = il.InstallSource(il.PINNED, "https://example.com/matrix.git", SHA_A, SHA_A)
    il.verify_pin("matrix", record, _artifact(SHA_A, SHA_A))
    for artifact in (
        None,
        _artifact(SHA_A, SHA_B),
        _artifact("main", SHA_A),
        il.InstalledArtifact(record.url, SHA_A, SHA_A, False),
    ):
        with pytest.raises(ToolManagementError, match="Cannot verify"):
            il.verify_pin("matrix", record, artifact)


def test_policy_scope_does_not_depend_on_medre_home(tmp_path, monkeypatch):
    prefix = tmp_path / "tools/medre"
    before = il.lockfile_path(environment=prefix)
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "other"))
    assert il.lockfile_path(environment=prefix) == before


@pytest.mark.skipif(os.name != "posix", reason="POSIX tool mutation lock")
def test_shared_source_lock_survives_policy_replacement(tmp_path, monkeypatch):
    from medre.source_overlay import source_state_lock

    prefix = tmp_path / "tool"
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "home"))
    with source_state_lock(prefix):
        il.save_install_sources({}, environment=prefix)
        # Policy publication replaces its inode, never the sibling lock.
        il.save_install_sources(
            {"x": il.InstallSource(il.TRACK, "https://example.invalid/x", "main")},
            environment=prefix,
        )
        with pytest.raises(ToolManagementError, match="Another source-state operation"):
            with source_state_lock(prefix):
                pytest.fail("another mutation acquired the held lock")
    with source_state_lock(prefix):
        assert "x" in il.load_install_sources(environment=prefix)


def test_immutable_refs_are_stored_in_lowercase(home):
    """A hand-edited policy cannot split one commit across two casings."""
    upper = "A" * 40
    write_policy(
        il.lockfile_path(),
        {
            "medre-adapter-matrix": {
                "mode": "pinned",
                "url": "https://example.com/matrix.git",
                "ref": upper,
                "resolved": upper,
                "resolved_at": None,
                "tracking_ref": upper,
            },
            "medre-adapter-lxmf": {
                "mode": "track",
                "url": "https://example.com/lxmf.git",
                "ref": "Stable/Line",
                "resolved": "B" * 40,
            },
        },
        environment=il.environment_identity(),
    )
    records = il.load_install_sources()
    assert records["medre-adapter-matrix"].ref == "a" * 40
    assert records["medre-adapter-matrix"].resolved == "a" * 40
    assert records["medre-adapter-matrix"].tracking_ref == "a" * 40
    # Branch and tag names keep the operator's spelling.
    assert records["medre-adapter-lxmf"].ref == "Stable/Line"
    assert records["medre-adapter-lxmf"].resolved == "b" * 40


def test_locator_falls_back_to_its_own_checkout_manifest(monkeypatch):
    """An editable install locates the manifest beside its source checkout."""
    import importlib.resources as resources

    class Missing:
        def joinpath(self, *parts):
            return self

        def is_file(self):
            return False

    monkeypatch.setattr(resources, "files", lambda package: Missing())
    path = il.locate_compatibility_manifest()
    assert path is not None
    assert Path(path).is_file()
    assert Path(path).name == "adapter-compatibility.json"


def test_receipt_string_is_corroborated_by_installed_metadata(tmp_path, monkeypatch):
    (tmp_path / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = ["medre", "matrix @ git+https://example.com/matrix.git@main"]\n'
    )
    monkeypatch.setattr(
        il, "_metadata_sources", lambda prefix: {"matrix": _artifact("main", SHA_A)}
    )
    assert il.installed_sources(["matrix"], prefix=tmp_path) == {
        "matrix": _artifact("main", SHA_A)
    }


def test_pin_evidence_compares_commit_case_without_folding_named_refs():
    record = il.InstallSource(il.PINNED, "https://example.com/matrix.git", SHA_A, SHA_A)
    artifact = _artifact(SHA_A.upper(), SHA_A.upper())
    il.verify_pin("matrix", record, artifact)
    assert il.policy_state(record, artifact) == "current"
    il.validate_pins(
        {"matrix": record},
        [f"matrix @ git+https://example.com/matrix.git@{SHA_A.upper()}"],
    )
    assert not il.same_ref("Main", "main")


def test_unresolved_tracking_policy_does_not_claim_agreement():
    record = il.InstallSource(il.TRACK, "https://example.com/matrix.git", "main")
    assert il.policy_state(record, _artifact("main", SHA_A)) == "unknown"
    assert il.policy_state(record, _artifact("next", SHA_A)) == "stale"
