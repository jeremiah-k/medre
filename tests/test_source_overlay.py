"""Overlay apply/restore, whole-environment states, and capture stay uv-owned.

Regression cases distinguish the overlay workflow from the old scoped guards:
a catalog naming packages under test applies in one complete install while
every unnamed package freezes at its installed commit, with a restorable
previous request; pypi and main switch the whole environment without the
scoped mutable-source guard, disclosing refreshed requests instead.
"""

from __future__ import annotations

import importlib.metadata
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from medre import self_upgrade as upgrade
from medre import source_overlay as overlay
from medre import tool_management as tm
from medre.cli import install_commands
from medre.cli.main import main
from medre.package_sources import plan_source_switch
from tests.helpers.source_overlay_env import (
    COMMITS,
    CORE,
    FORK,
    MAIN,
    MATRIX,
    MESHCORE,
    MESHTASTIC,
    drift_record,
    flags,
    real_source_state_lock,
)


def catalog_file(tmp_path, body):
    path = tmp_path / "overlay.yaml"
    path.write_text("adapters:\n" + body)
    return tm.load_source_catalog(path, defaults={})


pytestmark = pytest.mark.usefixtures("installed_commits", "managed_tool", "home")


@pytest.fixture(autouse=True)
def mock_policy_reconciliation(monkeypatch):
    # These planner and journal tests simulate uv without publishing a receipt.
    # Receipt and policy reconciliation are exercised with real uv separately.
    monkeypatch.setattr(
        install_commands, "_record_results", lambda *args, **kwargs: None
    )


def tonight_catalog(tmp_path, meshcore_commit):
    return catalog_file(
        tmp_path,
        f"  meshcore: medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{meshcore_commit}\n"
        f'  meshcore-sdk: meshcore-sdk @ git+https://github.com/jeremiah-k/meshcore_py.git@{"7" * 40}\n',
    )


def test_tonight_scenario_moves_names_adds_sdk_and_freezes_the_rest(
    installation, tmp_path
):
    catalog = tonight_catalog(tmp_path, "e" * 40)
    plan = overlay.plan_overlay_apply(installation, catalog)
    command = plan.command
    assert list(command[:4]) == ["uv", "tool", "install", "--python"]
    # Named: the catalog commit becomes the requirement.
    assert (
        f"medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{'e' * 40}"
        in command
    )
    # Added: an SDK distribution that was never an explicit requirement.
    assert (
        f"meshcore-sdk @ git+https://github.com/jeremiah-k/meshcore_py.git@{'7' * 40}"
        in command
    )
    # Frozen: unselected moving branches pin to the installed commits.
    assert f"medre @ git+{MAIN}/medre.git@{COMMITS['medre']}" in command
    assert (
        f"medre-adapter-matrix[e2e] @ git+{MAIN}/medre-adapter-matrix.git@{COMMITS['medre-adapter-matrix']}"
        in command
    )
    assert (
        f"medre-adapter-meshtastic @ git+{MAIN}/medre-adapter-meshtastic.git@{COMMITS['medre-adapter-meshtastic']}"
        in command
    )
    assert [command[i + 1] for i in flags(command, "--reinstall-package")] == [
        "medre-adapter-meshcore",
        "meshcore-sdk",
    ]
    labels = {change.package: change.label for change in plan.changes}
    assert labels == {
        "medre": "frozen",
        "medre-adapter-matrix": "frozen",
        "medre-adapter-meshtastic": "frozen",
        "medre-adapter-meshcore": "moved",
        "meshcore-sdk": "added",
    }
    assert plan.state is not None
    assert plan.state["restore"] == [CORE, MATRIX, MESHTASTIC, MESHCORE]
    # Exact applied request: frozen commits, the catalog commit, the SDK.
    applied = plan.state["request"]
    assert applied[0] == f"medre @ git+{MAIN}/medre.git@{COMMITS['medre']}"
    assert applied[-1].startswith("meshcore-sdk @ ")
    assert len(applied) == 5


def test_tonight_apply_executes_through_the_cli_and_records_the_restore_point(
    installation, tmp_path, home, monkeypatch, capsys
):
    path = tmp_path / "overlay.yaml"
    path.write_text(
        "adapters:\n"
        f"  meshcore: medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{'e' * 40}\n"
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    seen = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: seen.append(command)
        or subprocess.CompletedProcess(command, 0),
    )
    main(["sources", "overlay", str(path)])
    out = capsys.readouterr().out
    assert seen and "Overlay applied" in out and "medre sources restore" in out
    state = json.loads((home / "state" / "source_overlay.json").read_text())
    assert state["version"] == 1
    assert state["restore"] == [CORE, MATRIX, MESHTASTIC, MESHCORE]
    assert any(
        value.startswith("medre @ git+") and value.endswith(COMMITS["medre"])
        for value in state["request"]
    )
    # Only the named package is reinstalled; frozen ones keep their artifact.
    command = seen[0]
    assert [command[i + 1] for i in flags(command, "--reinstall-package")] == [
        "medre-adapter-meshcore"
    ]


def test_old_scoped_paths_still_refuse_and_unguarded_install_replays_main(
    installation, tmp_path, monkeypatch
):
    """The walls that motivated overlays: the guard refuses; install replays."""
    catalog = tonight_catalog(tmp_path, "e" * 40)
    monkeypatch.setattr(
        upgrade,
        "installed_adapters",
        lambda **kwargs: {"medre-adapter-meshcore": {"meshcore"}},
    )
    with pytest.raises(
        tm.ToolManagementError, match="cannot preserve the mutable source"
    ):
        upgrade.plan_upgrade(
            installation,
            selections=("medre-adapter-meshcore",),
            catalog=catalog,
            sync_sources=True,
        )
    with pytest.raises(
        tm.ToolManagementError, match="cannot preserve the mutable source"
    ):
        plan_source_switch(
            installation, catalog, ("medre-adapter-meshcore",), source="index"
        )
    # The unguarded install path re-resolves mutable sources it does not select.
    command = installation.change_adapters(["meshcore-sdk"], catalog.adapters)
    assert CORE in command  # medre @main is replayed verbatim, uv will refresh it
    assert any(value.startswith("meshcore-sdk") for value in command)


def test_restore_replays_the_original_request_and_drops_the_sdk(
    installation, tmp_path, home
):
    plan = overlay.plan_overlay_apply(installation, tonight_catalog(tmp_path, "e" * 40))
    assert plan.state is not None
    overlay.save_overlay_state(plan.state)
    restored = overlay.plan_overlay_restore(installation)
    assert restored.state is not None
    assert all(
        not value.startswith("meshcore-sdk") for value in restored.state["request"]
    )
    assert "meshcore-sdk" in restored.command
    assert (
        restored.command[restored.command.index("meshcore-sdk") - 1]
        == "--reinstall-package"
    )
    for raw in (CORE, MATRIX, MESHTASTIC, MESHCORE):
        assert raw in restored.command


def test_restore_cli_clears_state_and_a_second_restore_refuses(
    installation, tmp_path, home, monkeypatch, capsys
):
    plan = overlay.plan_overlay_apply(installation, tonight_catalog(tmp_path, "e" * 40))
    assert plan.state is not None
    overlay.save_overlay_state(plan.state)
    applied = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(plan.state["request"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: applied)
    seen = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: seen.append(command)
        or subprocess.CompletedProcess(command, 0),
    )
    main(["sources", "restore"])
    out = capsys.readouterr().out
    assert "Restore complete" in out and "no longer active" in out
    record = json.loads((home / "state" / "source_overlay.json").read_text())
    assert record["restore"] is None
    assert record["request"] == [CORE, MATRIX, MESHTASTIC, MESHCORE]
    assert seen and CORE in seen[0]
    with pytest.raises(SystemExit) as exc:
        main(["sources", "restore"])
    assert exc.value.code == 2
    assert "No overlay restore point exists" in capsys.readouterr().err


def test_restore_discloses_an_installation_changed_since_apply(installation, home):
    overlay.save_overlay_state(
        {
            "version": 1,
            "install": "uv tool",
            "request": [CORE, MATRIX, "meshcore-sdk @ git+https://example.org/sdk"],
            "restore": [CORE, MATRIX],
        }
    )
    plan = overlay.plan_overlay_restore(installation)
    assert any("changed since the overlay was applied" in note for note in plan.notes)


def test_completed_overlay_record_captures_request_commit_identities():
    completed = overlay.completed_overlay_record(drift_record())
    assert completed["installed_commits"] == {
        "medre": "a" * 40,
        "medre-adapter-matrix": "b" * 40,
        "medre-adapter-meshtastic": "c" * 40,
        "medre-adapter-meshcore": "d" * 40,
    }
    switched = {**drift_record(), "restore": None}
    assert overlay.completed_overlay_record(switched) == switched


def test_completed_overlay_record_keeps_addition_extras_and_markers(monkeypatch):
    state = {
        "version": 1,
        "install": "uv tool",
        "request": [CORE],
        "restore": [CORE],
        "added": [
            "meshcore-sdk[e2e] @ git+https://example.org/sdk.git@main ; "
            'python_version >= "3.11"'
        ],
        "restore_editable": {},
        "catalog": None,
        "time": "2026-12-05T00:00:00+00:00",
    }
    monkeypatch.setattr(
        overlay,
        "_installed_direct_record",
        lambda name: {
            "url": "https://example.org/sdk.git",
            "vcs_info": {"vcs": "git", "commit_id": "e" * 40},
        },
    )
    monkeypatch.setattr(
        overlay,
        "_baseline_requirement",
        lambda name: f"meshcore-sdk @ git+https://example.org/sdk.git@{'e' * 40}",
    )
    completed = overlay.completed_overlay_record(state)
    assert completed["added"] == [
        "meshcore-sdk[e2e] @ git+https://example.org/sdk.git@"
        + "e" * 40
        + ' ; python_version >= "3.11"'
    ]


def test_show_reports_artifact_drift_beyond_receipt_strings(installation, home):
    overlay.save_overlay_state(drift_record())
    requirements = installation.requirements()
    assert overlay.overlay_summary(requirements)["stale"] is False
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            overlay, "_installed_commit", lambda name, requirement=None: "e" * 40
        )
        assert overlay.overlay_summary(requirements)["stale"] is True


def test_restore_reinstalls_packages_whose_artifact_drifted(installation, home):
    overlay.save_overlay_state(drift_record())
    plan = overlay.plan_overlay_restore(installation)
    labels = {change.package: change.label for change in plan.changes}
    assert labels["medre-adapter-meshcore"] == "unchanged"
    assert not any("--reinstall-package" in value for value in plan.command)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            overlay,
            "_installed_commit",
            lambda name, requirement=None: (
                "e" * 40 if name == "medre-adapter-meshcore" else COMMITS[name]
            ),
        )
        plan = overlay.plan_overlay_restore(installation)
    labels = {change.package: change.label for change in plan.changes}
    assert labels["medre-adapter-meshcore"] == "restore"
    assert labels["medre"] == "unchanged"
    assert any("changed since the overlay was applied" in note for note in plan.notes)
    assert [
        plan.command[i + 1] for i in flags(plan.command, "--reinstall-package")
    ] == ["medre-adapter-meshcore"]


def test_reapplying_keeps_the_original_restore_point(installation, tmp_path, home):
    first = overlay.plan_overlay_apply(
        installation, tonight_catalog(tmp_path, "e" * 40)
    )
    assert first.state is not None
    overlay.save_overlay_state(first.state)
    applied_installation = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(first.state["request"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    second = overlay.plan_overlay_apply(
        applied_installation, tonight_catalog(tmp_path, "f" * 40)
    )
    assert second.state is not None
    assert second.state["restore"] == first.state["restore"]
    assert any("original pre-overlay" in note for note in second.notes)


def test_second_apply_of_the_same_file_is_a_noop(installation, tmp_path):
    catalog = tonight_catalog(tmp_path, COMMITS["medre-adapter-meshcore"])
    first = overlay.plan_overlay_apply(installation, catalog)
    assert first.command
    applied_installation = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(first.state["request"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    second = overlay.plan_overlay_apply(applied_installation, catalog)
    assert second.command == ()
    assert all(change.label == "unchanged" for change in second.changes)


def test_matching_installed_commit_catalog_is_a_noop_on_branch_tracking(
    installation, tmp_path
):
    """A captured file names installed commits; applying it back changes nothing."""
    catalog = tm.SourceCatalog(
        f"medre @ git+https://github.com/jeremiah-k/medre.git@{COMMITS['medre']}",
        {
            name: f"{name} @ git+https://github.com/jeremiah-k/{name}.git@{commit}"
            for name, commit in COMMITS.items()
            if name != "medre"
        },
    )
    plan = overlay.plan_overlay_apply(installation, catalog)
    assert plan.command == ()
    assert all(change.label == "unchanged" for change in plan.changes)


def test_mutable_local_source_refuses_apply_without_a_restore_point(installation, home):
    installation.receipt["requirements"].append("community @ file:///tmp/radio")
    overlay.save_overlay_state(
        {
            "version": 1,
            "install": "uv tool",
            "request": [CORE],
            "restore": [CORE],
        }
    )
    existing = (home / "state" / "source_overlay.json").read_text()
    named = tm.SourceCatalog(None, {"sdk": "meshcore-sdk"})
    with pytest.raises(tm.ToolManagementError, match="mutable local source"):
        overlay.plan_overlay_apply(installation, named)
    assert (home / "state" / "source_overlay.json").read_text() == existing


def test_uv_failure_keeps_environment_and_restore_point(
    installation, tmp_path, home, monkeypatch, capsys
):
    path = tmp_path / "overlay.yaml"
    path.write_text(
        f"adapters:\n  meshcore: medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@unresolvable\n"
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(
            command, 0 if "--dry-run" in command else 7
        ),
    )
    with pytest.raises(SystemExit) as exc:
        main(["sources", "overlay", str(path)])
    assert exc.value.code == 7
    output = capsys.readouterr()
    assert "Overlay applied" not in output.out
    assert "unfinished operation" in output.err
    # The write-ahead record marks an unfinished overlay; restore works.
    record = json.loads((home / "state" / "source_overlay.json").read_text())
    assert record["pending"] is True
    assert record["restore"] == [CORE, MATRIX, MESHTASTIC, MESHCORE]


def test_named_requirements_retain_installed_extras(installation, tmp_path):
    plan = overlay.plan_overlay_apply(
        installation,
        tm.SourceCatalog(
            None,
            {
                "matrix": f"medre-adapter-matrix @ git+{MAIN}/medre-adapter-matrix.git@main"
            },
        ),
    )
    assert MATRIX in plan.command  # [e2e] survives the catalog replacement
    plan = overlay.plan_overlay_apply(
        installation,
        tm.SourceCatalog(None, {"matrix": "medre-adapter-matrix[proxy]==0.2.0"}),
    )
    assert "medre-adapter-matrix[e2e,proxy]==0.2.0" in plan.command


def test_capture_round_trips_and_applies_back_as_a_noop(installation, tmp_path):
    target, document = overlay.capture_catalog(
        installation.requirements(), tmp_path / "captured.yaml"
    )
    assert "@main" not in json.dumps(document)
    # Existing catalog aliases are reused for the entries they name.
    assert document["adapters"]["meshcore"] == (
        f"medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{COMMITS['medre-adapter-meshcore']}"
    )
    assert document["adapters"]["matrix"] == (
        f"medre-adapter-matrix[e2e] @ git+{MAIN}/medre-adapter-matrix.git@{COMMITS['medre-adapter-matrix']}"
    )
    loaded = tm.load_source_catalog(target, defaults={})
    assert loaded.core == document["core"]
    assert loaded.adapters == document["adapters"]
    plan = overlay.plan_overlay_apply(installation, loaded)
    assert plan.command == ()
    assert document["core"] == f"medre @ git+{MAIN}/medre.git@{COMMITS['medre']}"
    # A captured catalog is valid input for the CLI overlay command.
    assert target.read_text().startswith("# Source overlay captured")


def test_capture_keeps_named_local_sources(installation, tmp_path, home):
    local = ["community @ file:///tmp/radio", "sdk @ file:///tmp/sdk.whl"]
    installation.receipt["requirements"].extend(local)
    target, _ = overlay.capture_catalog(
        installation.requirements(), tmp_path / "captured.yaml"
    )
    catalog = tm.load_source_catalog(target, defaults={})
    assert catalog.adapters["community"] == local[0]
    assert catalog.adapters["sdk"] == local[1]
    assert overlay.plan_overlay_apply(installation, catalog).command == ()


def test_credential_bearing_requirements_are_never_stored_or_captured(
    installation, tmp_path
):
    installation.receipt["requirements"][
        0
    ] = "medre @ https://user:secret@example.org/medre.zip?token=hidden"
    with pytest.raises(tm.ToolManagementError, match="credentials"):
        overlay.plan_overlay_apply(
            installation, tm.SourceCatalog(None, {"sdk": "meshcore-sdk"})
        )
    with pytest.raises(tm.ToolManagementError, match="credentials"):
        overlay.capture_catalog(installation.requirements(), tmp_path / "captured.yaml")
    assert not (tmp_path / "captured.yaml").exists()


def test_apply_dry_run_prints_the_table_and_writes_nothing(
    installation, tmp_path, home, monkeypatch, capsys
):
    installation.receipt["requirements"].append("unrelated==1.0")
    path = tmp_path / "overlay.yaml"
    path.write_text(
        "adapters:\n"
        f"  meshcore: medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{'e' * 40}\n"
        "  meshcore-sdk: meshcore-sdk @ git+https://github.com/jeremiah-k/meshcore_py.git@main\n"
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("dry run changed packages")
    )
    main(["sources", "overlay", str(path), "--dry-run"])
    out = capsys.readouterr().out
    for label in ("moved", "added", "frozen", "unchanged"):
        assert f": {label}" in out
    assert "uv tool install" in out
    assert not (home / "state" / "source_overlay.json").exists()


def test_overlay_apply_windows_hands_off_without_executing_or_recording(
    installation, tmp_path, home, monkeypatch, capsys
):
    path = tmp_path / "overlay.yaml"
    path.write_text(
        f"adapters:\n  meshcore: medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{'e' * 40}\n"
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    monkeypatch.setattr(install_commands, "_source_mutation_supported", lambda: False)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("Windows mutation")
    )
    with pytest.raises(SystemExit) as exc:
        main(["sources", "overlay", str(path)])
    assert exc.value.code == 2
    assert "after medre.exe exits" in capsys.readouterr().err
    assert not (home / "state" / "source_overlay.json").exists()


def test_apply_alias_matches_overlay_and_stays_hidden_from_help(
    installation, tmp_path, monkeypatch, capsys
):
    path = tmp_path / "overlay.yaml"
    path.write_text(
        f"adapters:\n  meshcore: medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{'e' * 40}\n"
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("dry run changed packages")
    )
    main(["sources", "overlay", str(path), "--dry-run"])
    overlay_out = capsys.readouterr().out
    main(["sources", "apply", str(path), "--dry-run"])
    apply_out = capsys.readouterr().out
    assert apply_out == overlay_out
    with pytest.raises(SystemExit):
        main(["sources", "--help"])
    listing = capsys.readouterr().out
    assert "overlay" in listing
    assert not any(line.lstrip().startswith("apply") for line in listing.splitlines())


@pytest.fixture
def mixed_installation(tmp_path):
    """Index core, index adapter, a community branch and an unrelated pin."""
    return tm.ToolInstallation(
        "uv",
        tmp_path,
        {
            "python": "3.12",
            "requirements": [
                "medre==0.3.2",
                "medre-adapter-matrix[e2e]==0.3.2",
                "community-radio @ git+https://example.org/radio.git@main",
                "unrelated==1.0",
            ],
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )


def test_main_switch_moves_first_party_and_discloses_refreshed_requests(
    mixed_installation,
):
    plan = overlay.plan_state_switch(mixed_installation, target="main")
    assert f"medre @ git+{MAIN}/medre.git@main" in plan.command
    assert (
        f"medre-adapter-matrix[e2e] @ git+{MAIN}/medre-adapter-matrix.git@main"
        in plan.command
    )
    assert "community-radio @ git+https://example.org/radio.git@main" in plan.command
    assert "unrelated==1.0" in plan.command
    labels = {change.package: change.label for change in plan.changes}
    assert labels == {
        "medre": "moved",
        "medre-adapter-matrix": "moved",
        "community-radio": "refreshed",
        "unrelated": "kept",
    }
    assert any("refresh it to its current tip" in note for note in plan.notes)
    # The scoped mutable-source guard does not apply to whole-state switches.
    command = plan.command
    assert [command[i + 1] for i in flags(command, "--upgrade-package")] == [
        "medre",
        "medre-adapter-matrix",
    ]
    assert [command[i + 1] for i in flags(command, "--reinstall-package")] == [
        "medre",
        "medre-adapter-matrix",
    ]


def test_pypi_switch_releases_pins_and_always_reresolves(mixed_installation):
    plan = overlay.plan_state_switch(mixed_installation, target="pypi")
    assert "medre" in plan.command and "medre-adapter-matrix[e2e]" in plan.command
    labels = {change.package: change.label for change in plan.changes}
    # Release pins move to unpinned latest-release requirements.
    assert labels["medre"] == "moved"
    assert labels["community-radio"] == "refreshed"
    assert labels["unrelated"] == "kept"
    assert any("newer releases replace installed" in note for note in plan.notes)
    assert [plan.command[i + 1] for i in flags(plan.command, "--upgrade-package")] == [
        "medre",
        "medre-adapter-matrix",
    ]
    assert not any("medre @ git+" in value for value in plan.command)


def test_pypi_switch_on_index_requirements_keeps_moving_forward():
    installation = tm.ToolInstallation(
        "uv",
        Path("/nonexistent-prefix"),
        {
            "python": "3.12",
            "requirements": ["medre", "medre-adapter-matrix[e2e]"],
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    plan = overlay.plan_state_switch(installation, target="pypi")
    assert plan.command != ()
    labels = {change.package: change.label for change in plan.changes}
    assert labels == {"medre": "kept", "medre-adapter-matrix": "kept"}
    assert [plan.command[i + 1] for i in flags(plan.command, "--upgrade-package")] == [
        "medre",
        "medre-adapter-matrix",
    ]
    assert not any("--reinstall-package" in value for value in plan.command)


def test_pypi_preview_says_the_installed_release_may_lack_the_commands(
    installation, monkeypatch, capsys
):
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("dry run changed packages")
    )
    main(["sources", "pypi", "--dry-run"])
    out = capsys.readouterr().out
    assert "medre sources capture" in out
    assert "original installer" in out
    main_plan = overlay.plan_state_switch(installation, target="main")
    assert not any("medre sources capture" in note for note in main_plan.notes)


def test_main_switch_refreshes_already_tracking_packages():
    installation = tm.ToolInstallation(
        "uv",
        Path("/nonexistent-prefix"),
        {
            "python": "3.12",
            "requirements": [
                CORE,
                f"medre-adapter-matrix[e2e] @ git+{MAIN}/medre-adapter-matrix.git@main",
            ],
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    plan = overlay.plan_state_switch(installation, target="main")
    assert [plan.command[i + 1] for i in flags(plan.command, "--upgrade-package")] == [
        "medre",
        "medre-adapter-matrix",
    ]
    assert all(change.label == "refreshed" for change in plan.changes)
    assert "--reinstall-package" not in plan.command


def test_named_switch_refusal_preserves_existing_record(
    installation, home, monkeypatch, capsys
):
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    installation.receipt["requirements"].append(FORK)
    overlay.save_overlay_state(
        {
            "version": 1,
            "install": "uv tool",
            "request": installation.requirements(),
            "restore": None,
        }
    )
    record = overlay.overlay_state_path()
    state_before = record.read_bytes()
    invocations = []

    def resolver(command, **kwargs):
        invocations.append(command)
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(subprocess, "run", resolver)
    with pytest.raises(SystemExit) as failure:
        main(["sources", "main"])
    assert failure.value.code == 1
    assert len(invocations) == 1
    assert invocations[0][1:4] == ["pip", "install", "--dry-run"]
    assert FORK in invocations[0]
    assert record.read_bytes() == state_before
    output = capsys.readouterr()
    assert "--drop-requirement DIST" in output.err
    assert "unfinished switch" not in output.err


@pytest.mark.parametrize("name", ["medre", "medre-adapter-matrix", "missing", "bad>=1"])
def test_named_switch_refuses_invalid_drop(installation, name):
    with pytest.raises(tm.ToolManagementError):
        overlay.plan_state_switch(
            installation, target="main", drop_requirements=(name,)
        )


def test_state_switch_thaws_an_active_overlay_from_the_restore_point(
    installation, tmp_path, home
):
    apply_plan = overlay.plan_overlay_apply(
        installation, tonight_catalog(tmp_path, "e" * 40)
    )
    assert apply_plan.state is not None
    overlay.save_overlay_state(apply_plan.state)
    overlay_installation = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(apply_plan.state["request"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    for target in ("main", "pypi"):
        state_path = home / "state" / "source_overlay.json"
        state_path.write_text(json.dumps(apply_plan.state))
        plan = overlay.plan_state_switch(overlay_installation, target=target)
        assert plan.clear_state is True
        # The dropped SDK rides --reinstall-package (a remaining requested
        # package may depend on it at an equal version).
        assert "meshcore-sdk" in plan.command
        labels = {change.package: change.label for change in plan.changes}
        assert labels["meshcore-sdk"] == "dropped"
        if target == "main":
            assert CORE in plan.command
            assert (
                f"medre-adapter-meshtastic @ git+{MAIN}/medre-adapter-meshtastic.git@main"
                in plan.command
            )
        else:
            assert "medre" in plan.command
            assert "medre-adapter-meshtastic" in plan.command


def test_state_switch_cli_clears_the_restore_point_after_uv_succeeds(
    installation, tmp_path, home, monkeypatch, capsys
):
    apply_plan = overlay.plan_overlay_apply(
        installation, tonight_catalog(tmp_path, "e" * 40)
    )
    assert apply_plan.state is not None
    overlay.save_overlay_state(apply_plan.state)
    overlay_installation = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(apply_plan.state["request"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: overlay_installation)
    seen = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: seen.append(command)
        or subprocess.CompletedProcess(command, 0),
    )
    main(["sources", "main"])
    out = capsys.readouterr().out
    assert "overlay is no longer active" in out
    record = json.loads((home / "state" / "source_overlay.json").read_text())
    assert record["restore"] is None
    assert seen and "meshcore-sdk" in seen[0]


def test_state_switch_windows_hands_off(mixed_installation, monkeypatch, capsys):
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: mixed_installation)
    monkeypatch.setattr(install_commands, "_source_mutation_supported", lambda: False)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("Windows mutation")
    )
    with pytest.raises(SystemExit) as exc:
        main(["sources", "pypi"])
    assert exc.value.code == 2
    assert "after medre.exe exits" in capsys.readouterr().err


def test_show_names_each_state_without_overlay_words_when_none_is_active(
    home, monkeypatch, capsys
):
    def installation(requirements):
        return tm.ToolInstallation(
            "uv",
            home,
            {
                "python": "3.12",
                "requirements": requirements,
                "entrypoints": [{"name": "medre", "from": "medre"}],
            },
        )

    monkeypatch.setattr(
        tm.ToolInstallation, "inspect", lambda: installation([CORE, MATRIX])
    )
    main(["sources", "show"])
    out = capsys.readouterr().out
    assert "State: main" in out and "restore" not in out and "overlay" not in out

    monkeypatch.setattr(
        tm.ToolInstallation,
        "inspect",
        lambda: installation(["medre==0.3.2", "medre-adapter-matrix==0.3.2"]),
    )
    main(["sources", "show"])
    out = capsys.readouterr().out
    assert "State: releases" in out and "overlay" not in out

    monkeypatch.setattr(
        tm.ToolInstallation,
        "inspect",
        lambda: installation([CORE, "medre-adapter-matrix==0.3.2"]),
    )
    main(["sources", "show"])
    assert "State: custom" in capsys.readouterr().out


def test_show_names_an_active_overlay_and_the_way_back(
    installation, tmp_path, home, monkeypatch, capsys
):
    apply_plan = overlay.plan_overlay_apply(
        installation, tonight_catalog(tmp_path, "e" * 40)
    )
    assert apply_plan.state is not None
    overlay.save_overlay_state(apply_plan.state)
    overlay_installation = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(apply_plan.state["request"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: overlay_installation)
    main(["sources", "show"])
    out = capsys.readouterr().out
    assert "State: overlay" in out and "medre sources restore" in out
    main(["sources", "show", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["overlay"]["state"] == "overlay"
    assert payload["overlay"]["stale"] is False
    # A receipt that drifted from the recorded apply is disclosed as stale.
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    main(["sources", "show", "--json"])
    assert json.loads(capsys.readouterr().out)["overlay"]["stale"] is True
    main(["sources", "show"])
    assert "State: overlay (changed since apply" in capsys.readouterr().out


def test_capture_cli_writes_the_default_overlay_catalog(
    installation, home, monkeypatch, capsys
):
    monkeypatch.setattr(
        overlay, "capture_requirements", lambda: (installation.requirements(), ())
    )
    main(["sources", "capture"])
    out = capsys.readouterr().out
    default = home / "sources-overlay.yaml"
    assert f"Wrote {default}" in out
    loaded = tm.load_source_catalog(default, defaults={})
    assert loaded.core == f"medre @ git+{MAIN}/medre.git@{COMMITS['medre']}"
    assert not any(value.endswith("@main") for value in loaded.adapters.values())


def test_restore_state_file_survives_failed_uv_and_stale_records_are_replayed(
    installation, home, monkeypatch
):
    overlay.save_overlay_state(
        {
            "version": 1,
            "install": "uv tool",
            "request": [CORE],
            "restore": [CORE, MATRIX],
        }
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(
            command, 0 if "--dry-run" in command else 3
        ),
    )
    with pytest.raises(SystemExit) as exc:
        main(["sources", "restore"])
    assert exc.value.code == 3
    assert overlay.load_overlay_state()["restore"] == [
        CORE,
        MATRIX,
        MESHTASTIC,
        MESHCORE,
    ]


def _seed_overlay_record(home, added, request, restore):
    overlay.save_overlay_state(
        {
            "version": 1,
            "install": "uv tool",
            "request": list(request),
            "restore": list(restore),
            "added": list(added),
        }
    )


def test_leftover_requires_matching_overlay_source(home, monkeypatch):
    _seed_overlay_record(home, [FORK], [CORE], [CORE])
    fork_direct = {
        "url": "https://github.com/jeremiah-k/meshcore_py.git",
        "vcs_info": {
            "vcs": "git",
            "commit_id": "7109bb5391a1ec7d85028854d617c1668599e3cb",
        },
    }

    def distribution(name):
        if name == "meshcore":
            return SimpleNamespace(read_text=lambda _: json.dumps(fork_direct))
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(overlay.importlib.metadata, "distribution", distribution)
    leftovers = overlay.overlay_leftovers(overlay.peek_overlay_state(), [CORE])
    assert [name for name, _ in leftovers] == ["meshcore"]
    assert "meshcore_py@7109bb53" in leftovers[0][1]

    # Requested again: not a leftover. Replaced by another source: not one.
    assert overlay.overlay_leftovers(overlay.peek_overlay_state(), [CORE, FORK]) == []
    index_build = SimpleNamespace(read_text=lambda _: None)
    monkeypatch.setattr(
        overlay.importlib.metadata, "distribution", lambda name: index_build
    )
    assert overlay.overlay_leftovers(overlay.peek_overlay_state(), [CORE]) == []


def test_restore_surfaces_a_leftover_instead_of_claiming_completion(
    installation, tmp_path, home, monkeypatch, capsys
):
    path = tmp_path / "defect-catalog.yaml"
    # The SDK distribution itself is named "meshcore"; the overlay adds it as
    # an explicit requirement of the tester's installation.
    path.write_text(f"adapters:\n  meshcore-sdk: {FORK}\n")
    catalog = tm.load_source_catalog(path, defaults={})
    plan = overlay.plan_overlay_apply(installation, catalog)
    assert plan.state is not None
    overlay.save_overlay_state(plan.state)
    overlay_installation = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(plan.state["request"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: overlay_installation)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(command, 0),
    )
    # uv kept the overlay build installed: the fork source remains readable.
    fork_direct = json.dumps(
        {
            "url": "https://github.com/jeremiah-k/meshcore_py.git",
            "vcs_info": {
                "vcs": "git",
                "commit_id": "7109bb5391a1ec7d85028854d617c1668599e3cb",
            },
        }
    )

    def distribution(name):
        if name == "meshcore":
            return SimpleNamespace(read_text=lambda _: fork_direct)
        return SimpleNamespace(read_text=lambda _: None)

    monkeypatch.setattr(overlay.importlib.metadata, "distribution", distribution)
    main(["sources", "restore"])
    out = capsys.readouterr().out
    assert "Leftover: meshcore" in out
    assert "Restore complete" not in out
    record = json.loads((home / "state" / "source_overlay.json").read_text())
    assert record["restore"] is None


def test_restore_reports_completion_when_the_leftover_was_replaced(
    installation, tmp_path, home, monkeypatch, capsys
):
    path = tmp_path / "defect-catalog.yaml"
    path.write_text(f"adapters:\n  meshcore-sdk: {FORK}\n")
    catalog = tm.load_source_catalog(path, defaults={})
    plan = overlay.plan_overlay_apply(installation, catalog)
    assert plan.state is not None
    overlay.save_overlay_state(plan.state)
    overlay_installation = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(plan.state["request"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: overlay_installation)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(command, 0),
    )
    monkeypatch.setattr(
        overlay.importlib.metadata,
        "distribution",
        lambda name: SimpleNamespace(read_text=lambda _: None),
    )
    main(["sources", "restore"])
    out = capsys.readouterr().out
    assert "Restore complete" in out and "Leftover:" not in out


def test_show_lists_overlay_leftovers_after_restore(
    installation, tmp_path, home, monkeypatch, capsys
):
    path = tmp_path / "defect-catalog.yaml"
    path.write_text(f"adapters:\n  meshcore-sdk: {FORK}\n")
    catalog = tm.load_source_catalog(path, defaults={})
    plan = overlay.plan_overlay_apply(installation, catalog)
    assert plan.state is not None
    overlay.save_overlay_state(plan.state)
    overlay_installation = tm.ToolInstallation(
        "uv",
        installation.prefix,
        {
            "python": "3.12",
            "requirements": list(plan.state["restore"]),
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: overlay_installation)
    fork_direct = json.dumps(
        {
            "url": "https://github.com/jeremiah-k/meshcore_py.git",
            "vcs_info": {
                "vcs": "git",
                "commit_id": "7109bb5391a1ec7d85028854d617c1668599e3cb",
            },
        }
    )

    def distribution(name):
        if name == "meshcore":
            return SimpleNamespace(read_text=lambda _: fork_direct)
        return SimpleNamespace(read_text=lambda _: None)

    monkeypatch.setattr(overlay.importlib.metadata, "distribution", distribution)
    # The restored record keeps the added set with the overlay cleared.
    overlay.save_overlay_state(
        {
            "version": 1,
            "install": "uv tool",
            "request": list(plan.state["restore"]),
            "restore": None,
            "added": list(plan.state["added"]),
        }
    )
    main(["sources", "show"])
    out = capsys.readouterr().out
    assert "Leftover: meshcore" in out and "meshcore_py@7109bb53" in out


def test_record_write_failure_after_success_is_reported_and_retry_heals(
    installation, tmp_path, home, monkeypatch, capsys
):
    """A failed record write keeps the environment but says so, and a
    retried apply finalizes the record without touching packages again."""
    path = tmp_path / "overlay.yaml"
    path.write_text(
        f"adapters:\n  meshcore: medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{'e' * 40}\n"
    )
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(command, 0),
    )
    writes = []
    real_save = overlay.save_overlay_state
    fail_next = {"armed": True}

    def failing_write(record):
        writes.append(record)
        if fail_next["armed"] and len(writes) == 2:
            fail_next["armed"] = False
            raise tm.ToolManagementError(
                "The packages changed but the overlay record could not be "
                f"written at {overlay.overlay_state_path()}."
            )
        return real_save(record)

    monkeypatch.setattr(overlay, "save_overlay_state", failing_write)
    with pytest.raises(SystemExit) as exc:
        main(["sources", "overlay", str(path)])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "packages changed" in err and "source_overlay.json" in err
    # uv succeeded: the receipt records the overlay request.
    installation.receipt["requirements"] = list(writes[1]["request"])
    pending = (home / "state" / "source_overlay.json").read_bytes()
    main(["sources", "overlay", str(path), "--dry-run"])
    assert (home / "state" / "source_overlay.json").read_bytes() == pending

    # The retry finalizes the pending record and runs no installer.
    monkeypatch.setattr(overlay, "save_overlay_state", real_save)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("retry ran uv"))
    main(["sources", "overlay", str(path)])
    out = capsys.readouterr().out
    assert "No packages changed" in out
    record = json.loads((home / "state" / "source_overlay.json").read_text())
    assert record.get("pending") is not True
    assert record["restore"] == [CORE, MATRIX, MESHTASTIC, MESHCORE]
    # The restore point survived the failed write.
    restored = overlay.plan_overlay_restore(installation)
    assert CORE in restored.command


def test_restore_replays_a_pending_record_and_discloses_it(
    installation, tmp_path, home, monkeypatch, capsys
):
    _seed_overlay_record(home, [], [CORE], [CORE, MATRIX])
    state = overlay.peek_overlay_state()
    assert state is not None
    overlay.save_overlay_state({**state, "pending": True})
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: subprocess.CompletedProcess(command, 0),
    )
    main(["sources", "restore"])
    out = capsys.readouterr().out
    assert "may not have completed" in out
    assert "Restore complete" in out


@pytest.mark.parametrize("action", ["overlay", "restore"])
def test_source_replay_keeps_journal_pending_if_policy_publication_fails(
    action,
    installation,
    tmp_path,
    monkeypatch,
    capsys,
):
    path = tmp_path / "overlay.yaml"
    path.write_text(
        f"adapters:\n  meshcore: medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@{'e' * 40}\n"
    )
    catalog = tm.load_source_catalog(path, defaults={})
    apply = overlay.plan_overlay_apply(installation, catalog, catalog_path=str(path))
    assert apply.state is not None
    arguments = ["sources", action]
    if action == "restore":
        overlay.save_overlay_state(apply.state)
        installation.receipt["requirements"] = list(apply.state["request"])
    else:
        arguments.append(str(path))
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)

    def run(command, **kwargs):
        if "--dry-run" not in command:
            pending = overlay.load_overlay_state()
            installation.receipt["requirements"] = list(pending["pending_request"])
        return subprocess.CompletedProcess(command, 0)

    calls = []

    def reconcile(installation, records, *, desired, **kwargs):
        calls.append(desired)
        assert desired == installation.requirements()
        if len(calls) == 1:
            raise tm.ToolManagementError(
                "Packages changed; injected policy write failure"
            )

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(install_commands, "_record_results", reconcile)
    with pytest.raises(SystemExit) as exc:
        main(arguments)
    assert exc.value.code == 2
    assert "Packages changed; injected policy write failure" in capsys.readouterr().err
    pending = overlay.load_overlay_state()
    assert pending["pending_action"] == action
    assert pending["restore"] == apply.state["restore"]

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("retry ran uv"))
    main(arguments)
    assert calls[0] == calls[1]
    completed = overlay.load_overlay_state()
    assert not completed.get("pending")
    assert completed["restore"] == (
        None if action == "restore" else apply.state["restore"]
    )


def test_matches_installed_compares_subdirectory_fragments(monkeypatch):
    """A catalog naming the installed commit with a different subdirectory
    selects a different build and is applied, never treated as satisfied."""
    commit = "a" * 40
    same = (
        f"pkg @ git+https://example.org/monorepo.git@{commit}#subdirectory=pkg",
        "pkg @ git+https://example.org/monorepo.git@main#subdirectory=pkg",
    )
    moved = (
        f"pkg @ git+https://example.org/monorepo.git@{commit}#subdirectory=changed",
        "pkg @ git+https://example.org/monorepo.git@main#subdirectory=pkg",
    )
    monkeypatch.setattr(
        overlay,
        "_installed_commit",
        lambda name, requirement=None: commit if name == "pkg" else None,
    )
    assert overlay._matches_installed(same[0], same[1], "pkg")
    assert not overlay._matches_installed(moved[0], moved[1], "pkg")


def test_record_is_bound_to_original_prefix(home, monkeypatch):
    overlay.save_overlay_state({"version": 1, "request": [CORE], "restore": [CORE]})
    original = overlay.overlay_state_path().read_bytes()
    monkeypatch.setattr(overlay.sys, "prefix", str(home / "other-venv"))
    with pytest.raises(tm.ToolManagementError, match="another installation"):
        overlay.read_record()
    with pytest.raises(tm.ToolManagementError, match="another installation"):
        overlay.save_overlay_state({"version": 1, "request": [CORE]})
    assert overlay.overlay_summary(None)["record_error"]
    assert overlay.overlay_state_path().read_bytes() == original


def test_unreadable_record_is_not_replaced(installation, home):
    path = overlay.overlay_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json")
    with pytest.raises(tm.ToolManagementError, match="unusable"):
        overlay.plan_state_switch(installation, target="pypi")
    assert path.read_text() == "not json"


def test_pending_additions_and_later_additions_are_retained(installation, home):
    first = overlay.plan_overlay_apply(
        installation, tm.SourceCatalog(None, {"sdk": FORK})
    )
    assert first.pre_state["added"] == [FORK]
    overlay.save_overlay_state(first.state)
    installation.receipt["requirements"] = first.state["request"]
    second = overlay.plan_overlay_apply(
        installation, tm.SourceCatalog(None, {"sdk2": "other-sdk==1"})
    )
    assert second.pre_state["added"] == [FORK, "other-sdk==1"]
    assert second.state["restore"] == first.state["restore"]
    overlay.save_overlay_state(second.pre_state)
    # The installer may have succeeded even though the completed write failed.
    installation.receipt["requirements"] = second.state["request"]
    restore = overlay.plan_overlay_restore(installation)
    assert restore.state["added"] == [FORK, "other-sdk==1"]
    assert restore.state["request"] == first.state["restore"]


def test_restore_preserves_external_explicit_addition(installation, home):
    first = overlay.plan_overlay_apply(
        installation, tm.SourceCatalog(None, {"sdk": FORK})
    )
    overlay.save_overlay_state(first.state)
    installation.receipt["requirements"] = [*first.state["request"], "outside==1"]
    restored = overlay.plan_overlay_restore(installation)
    assert restored.state["request"] == [*first.state["restore"], "outside==1"]
    assert [restored.command[i + 1] for i in flags(restored.command, "--with")].count(
        "outside==1"
    ) == 1
    assert "outside" not in [
        restored.command[i + 1] for i in flags(restored.command, "--reinstall-package")
    ]


def test_restore_recovers_editable_mode(installation, home, tmp_path):
    local = tmp_path / "radio"
    installation.receipt["requirements"].append(
        {"name": "radio", "editable": str(local)}
    )
    apply = overlay.plan_overlay_apply(
        installation, tm.SourceCatalog(None, {"radio": "radio==1"})
    )
    assert apply.pre_state["restore_editable"]["radio"] is True
    overlay.save_overlay_state(apply.state)
    installation.receipt["requirements"] = apply.state["request"]
    restore = overlay.plan_overlay_restore(installation)
    assert (
        restore.command[restore.command.index(f"radio @ {local.as_uri()}") - 1]
        == "--with-editable"
    )


def test_partial_capture_replay_pins_other_named_branches(installation):
    catalog = tm.SourceCatalog(
        f"medre @ git+{MAIN}/medre.git@{COMMITS['medre']}",
        {
            "matrix": f"medre-adapter-matrix @ git+{MAIN}/medre-adapter-matrix.git@{'e' * 40}"
        },
    )
    plan = overlay.plan_overlay_apply(installation, catalog)
    assert plan.state["request"][0] == catalog.core


def test_named_switch_refuses_secret_in_untouched_request(installation):
    installation.receipt["requirements"].append(
        "radio @ https://example.org/a.whl?key=secret"
    )
    with pytest.raises(tm.ToolManagementError, match="credentials or a query"):
        overlay.plan_state_switch(installation, target="pypi")


def test_capture_reads_receipt_without_uv(home, monkeypatch):
    prefix = home / "tool"
    prefix.mkdir()
    (prefix / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = ["medre", "radio[extra]==1 ; python_version >= \'3.11\'"]\n'
    )
    monkeypatch.setattr(tm.sys, "prefix", str(prefix))
    monkeypatch.setattr(tm.shutil, "which", lambda _: None)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("capture ran uv")
    )
    requirements, notes = overlay.capture_requirements()
    assert requirements == ["medre", "radio[extra]==1 ; python_version >= '3.11'"]
    assert notes == ()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX source-state lock")
def test_source_state_lock_excludes_another_writer(home, monkeypatch):
    monkeypatch.setattr(
        overlay, "_source_lock_path", lambda: home / "installation.lock"
    )
    # The module's real lock is saved before the per-test CLI fixture replaces it.
    with real_source_state_lock():
        with pytest.raises(tm.ToolManagementError, match="operation is running"):
            with real_source_state_lock():
                pytest.fail("concurrent source-state operation entered")
    with real_source_state_lock():
        pass


def test_unchanged_capture_keeps_extras_order(installation):
    installation.receipt["requirements"] = ["medre[b,a]==1.0"]
    plan = overlay.plan_overlay_apply(
        installation, tm.SourceCatalog("medre[b,a]==1.0", {})
    )
    assert plan.command == ()
    assert plan.state is None


def test_git_ssh_userinfo_is_not_a_revision():
    url = "git+ssh://git@example.org/team/radio.git"
    assert overlay._split_git_source(url) == (url, None, None)
    assert overlay._split_git_source(url + "@main#subdirectory=radio") == (
        url,
        "main",
        "#subdirectory=radio",
    )
