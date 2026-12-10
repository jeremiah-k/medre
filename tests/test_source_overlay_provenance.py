"""Provenance and artifact identity govern overlay planning and leftovers.

Git provenance from PEP 610 direct-url metadata is verified before an
installed commit is reused; archive and local-directory artifacts anchor
overlay leftovers by their recorded identity; unnamed requests freeze at
their installed versions; alias reservation and active-versus-historical
additions keep restore points stable across successive overlays; on POSIX
the installer child inherits both source-state lock descriptors.
"""

from __future__ import annotations

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from medre import source_overlay as overlay
from medre import tool_management as tm
from medre.cli.main import main
from tests.helpers.source_overlay_env import (  # noqa: F401
    COMMITS,
    CORE,
    FORK,
    MAIN,
    drift_record,
    flags,
    real_source_state_lock,
)


def test_freeze_unnamed_index_request_at_installed_version(installation, monkeypatch):
    raw = 'outside[extra]>=1 ; python_version >= "3.11"'
    installation.receipt["requirements"].append(raw)
    installed = overlay.importlib.metadata.distribution
    monkeypatch.setattr(
        overlay.importlib.metadata,
        "distribution",
        lambda name: (
            SimpleNamespace(version="1.2", read_text=lambda _: None)
            if name == "outside"
            else installed(name)
        ),
    )
    plan = overlay.plan_overlay_apply(
        installation, tm.SourceCatalog(None, {"sdk": "sdk==1"})
    )
    assert 'outside[extra]==1.2 ; python_version >= "3.11"' in plan.state["request"]
    assert raw in plan.state["restore"]
    assert (
        next(row for row in plan.changes if row.package == "outside").label == "frozen"
    )


pytestmark = pytest.mark.usefixtures("installed_commits", "managed_tool", "home")


def test_inactive_requests_are_neither_pinned_nor_looked_up(
    installation, tmp_path, monkeypatch
):
    marker = ' ; python_version < "2"'
    inactive = [
        "not-installed @ git+https://example.org/sdk@main" + marker,
        "other-sdk>=1" + marker,
    ]
    installation.receipt["requirements"].extend(inactive)
    metadata = overlay.importlib.metadata.distribution

    def distribution(name):
        assert name not in {"not-installed", "other-sdk"}
        return metadata(name)

    monkeypatch.setattr(overlay.importlib.metadata, "distribution", distribution)
    plan = overlay.plan_overlay_apply(
        installation, tm.SourceCatalog(None, {"sdk": "sdk==1"})
    )
    assert all(raw in plan.state["request"] for raw in inactive)
    _, captured = overlay.capture_catalog(
        installation.requirements(), tmp_path / "capture.yaml"
    )
    assert all(raw in captured["adapters"].values() for raw in inactive)


@pytest.mark.parametrize(
    "direct",
    [
        {
            "url": "https://example.org/other.git",
            "vcs_info": {"vcs": "git", "commit_id": "a" * 40},
        },
        {"url": f"{MAIN}/medre.git", "vcs_info": {"vcs": "hg", "commit_id": "a" * 40}},
        {
            "url": f"{MAIN}/medre.git",
            "vcs_info": {"vcs": "git", "commit_id": "a" * 40},
            "subdirectory": "other",
        },
    ],
)
def test_capture_and_freeze_refuse_mismatched_git_provenance(
    installation, tmp_path, monkeypatch, direct
):
    installed = overlay._installed_direct_record
    monkeypatch.setattr(
        overlay,
        "_installed_direct_record",
        lambda name: direct if name == "medre" else installed(name),
    )
    output = tmp_path / "capture.yaml"
    with pytest.raises(tm.ToolManagementError, match="matching metadata"):
        overlay.capture_catalog(installation.requirements(), output)
    assert not output.exists()
    with pytest.raises(tm.ToolManagementError, match="matching metadata"):
        overlay.plan_overlay_apply(
            installation, tm.SourceCatalog(None, {"sdk": "sdk==1"})
        )
    assert not overlay.overlay_state_path().exists()


@pytest.mark.parametrize("target", ["main", "pypi"])
def test_named_state_switch_discloses_git_artifact_drift(
    installation, target, monkeypatch
):
    overlay.save_overlay_state(drift_record())
    monkeypatch.setattr(
        overlay, "_installed_commit", lambda name, requirement=None: "e" * 40
    )
    plan = overlay.plan_state_switch(installation, target=target)
    assert any("changed since the overlay was applied" in note for note in plan.notes)
    assert plan.pre_state["restore"] == drift_record()["restore"]
    assert plan.state["restore"] is None
    assert overlay.load_overlay_state()["restore"] == drift_record()["restore"]


@pytest.mark.parametrize(
    "url,metadata",
    [
        (
            "https://example.org/sdk.whl",
            {"archive_info": {"hashes": {"sha256": "a" * 64}}},
        ),
        ("file:///work/sdk", {"dir_info": {"editable": False}}),
    ],
)
def test_leftovers_include_matching_non_git_artifacts_only(url, metadata, monkeypatch):
    raw = f"sdk @ {url}"
    direct = {"url": url, **metadata}
    monkeypatch.setattr(
        overlay,
        "_installed_direct_record",
        lambda name: direct if name == "sdk" else None,
    )
    active = {"request": [CORE, raw], "restore": [CORE], "added": [raw]}
    completed = overlay.completed_overlay_record(active)
    restored = {**completed, "restore": None, "request": [CORE]}
    assert [name for name, _ in overlay.overlay_leftovers(restored, None)] == ["sdk"]
    assert overlay.overlay_leftovers(restored, [CORE, raw]) == []
    if "archive_info" in metadata:
        assert "#sha256=" + "a" * 64 in completed["added"][0]
        direct["archive_info"]["hashes"]["sha256"] = "b" * 64
    else:
        direct["url"] = "file:///work/other-sdk"
    assert overlay.overlay_leftovers(restored, None) == []


def test_historical_leftover_is_not_owned_by_a_new_overlay(installation, monkeypatch):
    overlay.save_overlay_state(
        {
            "version": 1,
            "request": installation.requirements(),
            "restore": None,
            "added": [FORK],
        }
    )
    plan = overlay.plan_overlay_apply(
        installation, tm.SourceCatalog(None, {"unrelated": "unrelated==1"})
    )
    assert plan.state["added"] == ["unrelated==1"]
    assert plan.state["historical_added"] == [FORK]
    overlay.save_overlay_state(plan.state)
    installation.receipt["requirements"] = [*plan.state["request"], FORK]
    restore = overlay.plan_overlay_restore(installation)
    assert FORK in restore.state["request"]
    assert "meshcore" not in [
        restore.command[i + 1] for i in flags(restore.command, "--reinstall-package")
    ]


@pytest.mark.parametrize(
    "entries", [["radio==1", "example-radio==1"], ["example-radio==1", "radio==1"]]
)
def test_capture_reserves_configured_aliases_before_fallback(
    entries, tmp_path, monkeypatch
):
    original = overlay.load_source_catalog
    monkeypatch.setattr(
        overlay,
        "load_source_catalog",
        lambda *args, **kwargs: (
            original(*args, **kwargs)
            if args
            else tm.SourceCatalog(None, {"radio": "example-radio==1"})
        ),
    )
    _, document = overlay.capture_catalog(
        ["medre==1", *entries], tmp_path / "captured.yaml"
    )
    assert document["adapters"] == {"radio": "example-radio==1", "radio-2": "radio==1"}


def test_main_refresh_reports_historical_leftovers(installation, monkeypatch, capsys):
    overlay.save_overlay_state(
        {
            "version": 1,
            "request": installation.requirements(),
            "restore": None,
            "added": [FORK],
        }
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    original = overlay._installed_direct_record
    monkeypatch.setattr(
        overlay,
        "_installed_direct_record",
        lambda name: (
            {
                "url": "https://github.com/jeremiah-k/meshcore_py.git",
                "vcs_info": {"vcs": "git", "commit_id": FORK.rsplit("@", 1)[1]},
            }
            if name == "meshcore"
            else original(name)
        ),
    )

    def fake_install(command, **kw):
        # A completed uv install leaves the replayed request in the receipt;
        # completion reconciles install policy against it before publishing.
        lines = ["[tool]", "requirements = ["]
        lines += [f"    {json.dumps(raw)}," for raw in installation.requirements()]
        lines += ["]", 'entrypoints = [ { name = "medre", from = "medre" } ]', ""]
        (installation.prefix / "uv-receipt.toml").write_text("\n".join(lines))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_install)
    main(["sources", "main"])
    output = capsys.readouterr().out
    assert "Switch complete" not in output
    assert "Leftover: meshcore" in output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX inherited source-state lock")
def test_installer_inherits_both_locks_after_owner_exits(home, monkeypatch):
    monkeypatch.setattr(
        overlay, "_source_lock_path", lambda: home / "installation.lock"
    )
    # Drop the parent's copies while a real child still owns them. Neither
    # file can be locked independently until that child has exited.
    with real_source_state_lock() as fds:
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            pass_fds=fds,
        )
    try:
        import fcntl

        for path in (
            home / "installation.lock",
            overlay.overlay_state_path().with_suffix(".lock"),
        ):
            with path.open("rb") as stream:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        child.communicate(timeout=5)
    with real_source_state_lock():
        pass
