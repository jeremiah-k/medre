# medre-test-tier: compatibility
"""The install source lockfile records what adapter sources resolved to.

A missing lockfile means resolve-on-next-install; an untrustworthy one is an
error, never a guess. Stored URLs carry no credentials, and the manifest
agreement is information only — it never blocks an operation.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from medre import install_lock as il
from medre.tool_management import ToolManagementError

SHA_A = "42697444c6cda37c180a86b7bf8a6566236a0cb3"
SHA_B = "a732d854bb9b94bdf26cb178d3abbddce8bb21d4"
LOCKFILE = {"version": 1, "sources": {}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path))
    return tmp_path


def write_lockfile(path: Path, sources: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "sources": sources}))
    return path


# ---------------------------------------------------------------------------
# Load
# ---------------------------------------------------------------------------


def test_missing_lockfile_is_resolve_on_install(home):
    assert il.load_install_sources() == {}
    assert il.lockfile_path() == home / "state" / "install-sources.json"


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
    assert set(document["sources"]) == {
        "medre-adapter-lxmf",
        "medre-adapter-matrix",
    }
    records = il.load_install_sources()
    assert records["medre-adapter-matrix"] == il.InstallSource(
        il.TRACK,
        "https://github.com/jeremiah-k/medre-adapter-matrix.git",
        "main",
        SHA_A,
        "2026-12-10T04:12:00Z",
    )
    assert records["medre-adapter-lxmf"].mode == il.PINNED


@pytest.mark.parametrize(
    "document",
    [
        "not json {",
        '{"version": 2, "sources": {}}',
        '{"sources": {}}',
        '{"version": 1}',
        '{"version": 1, "sources": [], "extra": 1}',
        '{"version": 1, "sources": {"matrix": {"mode": "yolo", "url": "u", "ref": "main"}}}',
        '{"version": 1, "sources": {"matrix": {"mode": "track", "url": "u", "ref": "main", "resolved": "abc"}}}',
        '{"version": 1, "sources": {"matrix": {"mode": "track", "url": "u", "ref": "main", "resolved_at": "yesterday"}}}',
        '{"version": 1, "sources": {"matrix": {"mode": "pinned", "url": "u", "ref": null}}}',
        '{"version": 1, "sources": {"matrix": 7}}',
    ],
)
def test_untrustworthy_lockfiles_fail_closed(home, document):
    path = il.lockfile_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document)
    with pytest.raises(ToolManagementError):
        il.load_install_sources()


def test_unreadable_lockfile_is_an_error_not_a_guess(home, monkeypatch):
    path = il.lockfile_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(ToolManagementError):
        il.load_install_sources()


def test_record_keys_are_normalized(home):
    write_lockfile(
        il.lockfile_path(),
        {"Medre_Adapter.Matrix": {"mode": "track", "url": "u", "ref": "main"}},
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


def test_mode_transitions_keep_the_recorded_revision(home):
    records = il.record_installed(
        {},
        "medre-adapter-matrix",
        mode=il.TRACK,
        url="https://example.com/matrix.git",
        ref="main",
        resolved=SHA_A,
    )
    records = il.set_source_mode(records, "medre-adapter-matrix", il.PINNED)
    assert records["medre-adapter-matrix"].mode == il.PINNED
    assert records["medre-adapter-matrix"].ref == "main"
    assert records["medre-adapter-matrix"].resolved == SHA_A
    records = il.set_source_mode(records, "medre-adapter-matrix", il.TRACK)
    assert records["medre-adapter-matrix"].mode == il.TRACK


def test_mode_transitions_require_a_record(home):
    with pytest.raises(ToolManagementError, match="No recorded install source"):
        il.set_source_mode({}, "medre-adapter-matrix", il.PINNED)


def test_remove_reverts_to_resolve_on_install(home):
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


# ---------------------------------------------------------------------------
# Installed Git artifacts
# ---------------------------------------------------------------------------


def test_receipt_artifacts_carry_url_ref_and_resolved_commit(tmp_path):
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

    direct = json.dumps(
        {
            "url": "https://example.com/matrix.git",
            "vcs_info": {
                "vcs": "git",
                "requested_revision": "main",
                "commit": SHA_A,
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


def test_agreement_reports_match_and_differ_but_never_blocks(manifest):
    assert il.manifest_agreement(SHA_A, "medre-adapter-matrix") == "match"
    assert il.manifest_agreement(SHA_B, "medre-adapter-matrix") == "differ"
    assert il.manifest_agreement(SHA_A.lower(), "medre-adapter-matrix") == "match"


def test_agreement_is_unknown_without_a_comparison(manifest):
    assert il.manifest_agreement(None, "medre-adapter-matrix") is None
    assert il.manifest_agreement(SHA_A, "medre-adapter-lxmf") is None


def test_agreement_is_unknown_without_a_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(il, "locate_compatibility_manifest", lambda: None)
    assert il.manifest_agreement(SHA_A, "medre-adapter-matrix") is None
    assert il.qualified_revisions() == {}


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
