"""The in-place installer driver and classification behind source states.

pipx and plain virtual environments install packages with the same uv pip
request builder, MEDRE's request record in MEDRE_HOME being the source of
truth, while deployment projects, developer checkouts and system interpreters
stay refused before uv is invoked.
"""

from __future__ import annotations

import importlib.metadata
import json
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from medre import source_overlay as overlay
from medre import tool_management as tm
from medre.cli import install_commands
from medre.cli.main import main
from medre.tool_management import install_kind as real_install_kind

MAIN = "https://github.com/jeremiah-k"
CORE = f"medre @ git+{MAIN}/medre.git@main"
MATRIX = f"medre-adapter-matrix[e2e] @ git+{MAIN}/medre-adapter-matrix.git@main"
MESHTASTIC = f"medre-adapter-meshtastic @ git+{MAIN}/medre-adapter-meshtastic.git@main"
MESHCORE = f"medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@main"
# Commit-pinned forms never consult installed metadata.
PINNED = (
    f"medre @ git+{MAIN}/medre.git@{'a' * 40}",
    f"medre-adapter-matrix[e2e] @ git+{MAIN}/medre-adapter-matrix.git@{'b' * 40}",
    f"medre-adapter-meshtastic @ git+{MAIN}/medre-adapter-meshtastic.git@{'c' * 40}",
)


@dataclass
class RecordingBackend:
    """A PackageBackend double that records every install_request argv."""

    uv: str = "/bin/uv"
    python: str = "/bin/python"
    kind: str = "venv"
    prefix: object = Path("/venv")
    requirements_list: tuple[str, ...] = (CORE,)
    notes: tuple[str, ...] = ("driver note",)
    extras_known: bool = True
    requests: list[list[str]] = field(default_factory=list)
    reinstalls: list[list[str]] = field(default_factory=list)

    def requirements(self) -> list[str]:
        return list(self.requirements_list)

    def install_request(
        self,
        requirements: list[str],
        *,
        editable: dict[str, bool] | None = None,
        reinstall: object = (),
        dry_run: bool = False,
    ) -> list[str]:
        command = [self.uv, "fake", "install"]
        if dry_run:
            command.append("--dry-run")
        command.extend(requirements)
        self.requests.append(command)
        self.reinstalls.append(list(reinstall))
        return command


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def managed_tool(monkeypatch):
    monkeypatch.setattr(tm, "install_kind", lambda: "uv tool")
    monkeypatch.setattr(overlay, "install_kind", lambda: "uv tool")
    # Mocked installer execution tests are independent of the host's platform.
    monkeypatch.setattr(install_commands, "_source_mutation_supported", lambda: True)
    monkeypatch.setattr(overlay, "source_state_lock", nullcontext)


def classify(monkeypatch, tmp_path, *, marker=None, pipx=False, base=None):
    """Build a fake interpreter prefix with one parent marker, then classify."""
    monkeypatch.setattr(tm, "install_kind", real_install_kind)
    home = tmp_path / "prefix"
    home.mkdir(parents=True, exist_ok=True)
    (home / "pyvenv.cfg").touch()
    if pipx:
        (home / "pipx_metadata.json").write_text("{}")
    if marker == "uv.lock":
        (home.parent / "uv.lock").touch()
    elif marker == "git":
        (home.parent / ".git").mkdir(exist_ok=True)
    monkeypatch.setattr(tm.sys, "prefix", str(home))
    monkeypatch.setattr(tm.sys, "base_prefix", str(base or tmp_path / "base"))
    return tm.install_kind()


def test_install_kind_classifies_pipx_plain_venv_and_markers(tmp_path, monkeypatch):
    assert classify(monkeypatch, tmp_path) == "venv"
    assert classify(monkeypatch, tmp_path, pipx=True) == "pipx"


def test_install_kind_names_project_checkout_and_system(tmp_path, monkeypatch):
    monkeypatch.setattr(tm, "install_kind", real_install_kind)
    project = tmp_path / "proj"
    project.mkdir()
    (project / "uv.lock").touch()
    home = project / ".venv"
    home.mkdir()
    monkeypatch.setattr(tm.sys, "prefix", str(home))
    monkeypatch.setattr(tm.sys, "base_prefix", str(tmp_path / "base"))
    assert tm.install_kind() == "uv project"

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / ".git").mkdir()
    (checkout / "src/medre").mkdir(parents=True)
    home = checkout / ".venv"
    home.mkdir()
    monkeypatch.setattr(tm.sys, "prefix", str(home))
    assert tm.install_kind() == "checkout"

    monkeypatch.setattr(tm.sys, "prefix", str(tmp_path / "base"))
    monkeypatch.setattr(tm.sys, "base_prefix", str(tmp_path / "base"))
    assert tm.install_kind() == "system"
    assert tm.install_kind({"VIRTUAL_ENV": str(tmp_path / "base")}) == "system"


def test_venv_baseline_reads_metadata_without_extras(tmp_path, monkeypatch):
    direct = {
        "medre": {
            "url": f"{MAIN}/medre.git",
            "vcs_info": {"vcs": "git", "commit_id": "a" * 40},
        },
        "medre-adapter-matrix": None,  # index install
        "medre-adapter-meshcore": {
            "url": f"file:///tmp/{'m' * 40}.whl",
            "archive_info": {},
        },
    }

    def distribution(name):
        if name not in direct:
            raise importlib.metadata.PackageNotFoundError(name)
        return SimpleNamespace(
            version="1.0",
            read_text=lambda _, value=direct[name]: (
                None if value is None else json.dumps(value)
            ),
        )

    monkeypatch.setattr(overlay.importlib.metadata, "distribution", distribution)
    requirements, notes = overlay.venv_request()
    assert requirements[0] == f"medre @ git+{MAIN}/medre.git@{'a' * 40}"
    # Index installs pin the installed version: a replay cannot move them.
    pinned = [
        value
        for value in requirements
        if value.startswith("medre-adapter-matrix") and "==" in value
    ]
    assert pinned == ["medre-adapter-matrix==1.0"]
    assert f"medre-adapter-meshcore @ file:///tmp/{'m' * 40}.whl" in requirements
    # Uninstalled default adapters join no baseline.
    assert len(requirements) == 3
    assert any("cannot be discovered" in note for note in notes)


def test_record_is_the_source_of_truth_for_the_venv_driver(home):
    overlay.save_overlay_state(
        {
            "version": 1,
            "install": "venv",
            "request": [CORE, MATRIX],
            "restore": None,
        }
    )
    requirements, notes = overlay.venv_request()
    assert requirements == [CORE, MATRIX]
    assert any("extras cannot be discovered" in note for note in notes)


def test_planners_stay_driver_free_for_a_recording_backend(tmp_path):
    backend = RecordingBackend(requirements_list=PINNED)
    plan = overlay.plan_overlay_apply(
        backend,
        tm.SourceCatalog(None, {"meshcore": MESHCORE, "meshcore-sdk": "meshcore-sdk"}),
        install="venv",
    )
    assert list(plan.command[:2]) == ["/bin/uv", "fake"]
    assert plan.state["install"] == "venv"
    assert plan.state["restore"] == list(PINNED)
    overlay.save_overlay_state(plan.state)
    switched = overlay.plan_state_switch(backend, target="pypi")
    assert list(switched.command[:2]) == ["/bin/uv", "fake"]
    assert switched.state["request"][0] == "medre"
    # A thawing switch clears the restore point; the overlay is over.
    assert switched.state["restore"] is None
    restored = overlay.plan_overlay_restore(backend)
    assert list(restored.command[:2]) == ["/bin/uv", "fake"]
    assert restored.state["request"] == list(PINNED)
    assert restored.state["restore"] is None


@pytest.mark.parametrize(
    "kind,fragment",
    [
        ("system", "system interpreter"),
        ("uv project", "deployment"),
        ("checkout", "checkout"),
    ],
)
def test_unsupported_kinds_refuse_before_uv(home, monkeypatch, capsys, kind, fragment):
    monkeypatch.setattr(tm, "install_kind", lambda: kind)

    def unmanaged():
        raise tm.NotToolInstallation("not a managed uv tool")

    monkeypatch.setattr(tm.ToolInstallation, "inspect", unmanaged)
    with pytest.raises(SystemExit) as exc:
        main(["sources", "pypi"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert kind in err and fragment in err


def test_venv_cli_validates_with_a_dry_run_before_changing(
    home, tmp_path, monkeypatch, capsys
):
    backend = RecordingBackend(
        requirements_list=PINNED,
        notes=("Installed extras cannot be discovered",),
    )
    monkeypatch.setattr(tm, "install_kind", lambda: "venv")

    def unmanaged():
        raise tm.NotToolInstallation("not a managed uv tool")

    monkeypatch.setattr(tm.ToolInstallation, "inspect", unmanaged)
    monkeypatch.setattr(overlay, "install_kind", lambda: "venv")
    monkeypatch.setattr(overlay, "venv_backend", lambda kind: backend)
    seen = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: seen.append(command)
        or subprocess.CompletedProcess(command, 0),
    )
    main(["sources", "main", "--allow-in-place"])
    out = capsys.readouterr().out
    assert len(seen) == 2
    # The executed probe is the planner preflight: the backend's resolver-only
    # request, with the CLI's --quiet appended after it.
    assert seen[0] == [*seen[1][:3], "--dry-run", *seen[1][3:], "--quiet"]
    assert (
        "Changed environment" in out
        and "original installer request" in out
        and "medre sources restore" not in out
    )
    assert "Installed extras cannot be discovered" in out
    record = json.loads((home / "state" / "source_overlay.json").read_text())
    assert record["install"] == "venv"
    assert record["request"][0].endswith("medre.git@main")


def test_venv_dry_run_probe_failure_leaves_the_record_untouched(
    home, tmp_path, monkeypatch, capsys
):
    backend = RecordingBackend(requirements_list=(CORE,))
    monkeypatch.setattr(tm, "install_kind", lambda: "venv")

    def unmanaged():
        raise tm.NotToolInstallation("not a managed uv tool")

    monkeypatch.setattr(tm.ToolInstallation, "inspect", unmanaged)
    monkeypatch.setattr(overlay, "install_kind", lambda: "venv")
    monkeypatch.setattr(overlay, "venv_backend", lambda kind: backend)
    calls = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **kw: calls.append(command)
        or subprocess.CompletedProcess(command, 5),
    )
    with pytest.raises(SystemExit) as exc:
        main(["sources", "pypi", "--allow-in-place"])
    assert exc.value.code == 5
    assert len(calls) == 1
    assert calls[0] == [
        "/bin/uv",
        "fake",
        "install",
        "--dry-run",
        "medre",
        "--upgrade-package",
        "medre",
        "--quiet",
    ]
    assert not (home / "state" / "source_overlay.json").exists()


def test_venv_overlay_requires_uv(home, monkeypatch):
    monkeypatch.setattr(tm, "install_kind", lambda: "venv")
    monkeypatch.setattr(overlay, "install_kind", lambda: "venv")
    monkeypatch.setattr(overlay.shutil, "which", lambda _: None)
    with pytest.raises(tm.ToolManagementError, match="uv is required"):
        overlay.venv_backend("venv")


def test_venv_capture_discloses_missing_extras(home, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tm, "install_kind", lambda: "venv")

    def unmanaged():
        raise tm.NotToolInstallation("not a managed uv tool")

    monkeypatch.setattr(tm.ToolInstallation, "inspect", unmanaged)
    monkeypatch.setattr(overlay, "install_kind", lambda: "venv")
    monkeypatch.setattr(overlay, "_uv_owned_prefix", lambda *_: False)
    monkeypatch.setattr(overlay.sys, "prefix", str(home / "venv"))
    monkeypatch.setattr(overlay.importlib.metadata, "distributions", lambda: [])
    monkeypatch.setattr(overlay.shutil, "which", lambda _: None)
    monkeypatch.setattr(
        overlay.importlib.metadata,
        "distribution",
        lambda name: (
            SimpleNamespace(version="1.0", read_text=lambda _: None)
            if name in {"medre", "medre-adapter-meshcore"}
            else (_ for _ in ()).throw(importlib.metadata.PackageNotFoundError(name))
        ),
    )
    main(["sources", "capture", "--output", str(tmp_path / "cap.yaml")])
    out = capsys.readouterr().out
    assert "Installed extras cannot be discovered" in out
    loaded = tm.load_source_catalog(tmp_path / "cap.yaml", defaults={})
    assert loaded.adapters == {"meshcore": "medre-adapter-meshcore==1.0"}


def test_restore_without_a_record_refuses_on_a_venv(home, monkeypatch, capsys):
    backend = RecordingBackend()
    monkeypatch.setattr(tm, "install_kind", lambda: "venv")

    def unmanaged():
        raise tm.NotToolInstallation("not a managed uv tool")

    monkeypatch.setattr(tm.ToolInstallation, "inspect", unmanaged)
    monkeypatch.setattr(overlay, "install_kind", lambda: "venv")
    monkeypatch.setattr(overlay, "venv_backend", lambda kind: backend)
    with pytest.raises(SystemExit) as exc:
        main(["sources", "restore", "--allow-in-place"])
    assert exc.value.code == 2
    assert "No overlay restore point exists" in capsys.readouterr().err


def test_uv_tool_backend_still_owns_the_uv_tool_path(home, monkeypatch):
    installation = tm.ToolInstallation(
        "uv",
        home,
        {
            "python": "3.12",
            "requirements": [CORE],
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )
    command = installation.install_request(["medre", "x==1"])
    assert command[:4] == ["uv", "tool", "install", "--python"]
    venv = tm.VenvBackend(
        uv="uv", python="/bin/python", kind="venv", requirements_list=(CORE,)
    )
    assert venv.prefix == Path(sys.prefix)
    # Working-directory uv configuration must not reach the request; the
    # reinstall flag rides only on entries whose artifact must change.
    assert venv.install_request([CORE], reinstall=()) == [
        "uv",
        "pip",
        "install",
        "--python",
        "/bin/python",
        CORE,
    ]
    assert venv.install_request(
        ["medre==0.3.2", "medre-adapter-matrix"], reinstall=("medre-adapter-matrix",)
    ) == [
        "uv",
        "pip",
        "install",
        "--python",
        "/bin/python",
        "--reinstall-package",
        "medre-adapter-matrix",
        "medre==0.3.2",
        "medre-adapter-matrix",
    ]
    assert venv.requirements() == [CORE]


def test_restore_and_thaw_rebuild_dropped_distributions(home):
    """A dropped distribution rides --reinstall-package in both planners.

    uv keeps an installed distribution that a remaining requested package
    still depends on at an equal version, so the drop alone would leave the
    overlay's build in place.
    """
    backend = RecordingBackend(requirements_list=PINNED)
    plan = overlay.plan_overlay_apply(
        backend,
        tm.SourceCatalog(
            None, {"meshcore-sdk": "meshcore-sdk @ git+https://example.org/sdk"}
        ),
        install="venv",
    )
    assert plan.state is not None
    assert plan.state["added"] == ["meshcore-sdk @ git+https://example.org/sdk"]
    overlay.save_overlay_state(plan.state)
    applied = RecordingBackend(requirements_list=tuple(plan.state["request"]))

    restored = overlay.plan_overlay_restore(applied)
    assert applied.reinstalls[-1] == ["meshcore-sdk"]
    assert restored.state["added"] == plan.state["added"]

    switched = overlay.plan_state_switch(applied, target="main")
    assert "meshcore-sdk" in applied.reinstalls[-1]
    assert "meshcore-sdk" not in {
        tm.package_name(raw) for raw in switched.state["request"]
    }
    assert switched.state["added"] == plan.state["added"]


def test_venv_baseline_includes_community_subdirectory(home, monkeypatch):
    direct = {
        "url": "https://example.org/radio.git",
        "vcs_info": {"vcs": "git", "commit_id": "a" * 40},
        "subdirectory": "plugins/radio",
    }

    def distribution(name):
        if name == "medre":
            return SimpleNamespace(version="1.0", read_text=lambda _: None)
        if name == "medre-adapter-community":
            return SimpleNamespace(
                version="1.0", read_text=lambda _: json.dumps(direct)
            )
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(overlay.importlib.metadata, "distribution", distribution)
    monkeypatch.setattr(
        overlay.importlib.metadata,
        "distributions",
        lambda: [SimpleNamespace(metadata={"Name": "medre_adapter_community"})],
    )
    requirements, _ = overlay.venv_request()
    assert requirements == [
        "medre==1.0",
        f"medre-adapter-community @ git+https://example.org/radio.git@{'a' * 40}#subdirectory=plugins/radio",
    ]


def test_damaged_tool_receipt_never_selects_venv(home, monkeypatch, capsys):
    def damaged():
        raise tm.ToolManagementError("Cannot read a valid MEDRE uv tool receipt")

    monkeypatch.setattr(tm.ToolInstallation, "inspect", damaged)
    monkeypatch.setattr(tm, "install_kind", lambda: "venv")
    monkeypatch.setattr(
        overlay, "venv_backend", lambda *_: pytest.fail("unsafe fallback")
    )
    with pytest.raises(SystemExit) as exc:
        main(["sources", "pypi"])
    assert exc.value.code == 2
    assert "receipt" in capsys.readouterr().err


def test_transient_and_external_project_prefixes_refuse(tmp_path, monkeypatch):
    monkeypatch.setattr(tm, "install_kind", real_install_kind)
    prefix = tmp_path / "cache" / "archive-v0" / "temporary"
    prefix.mkdir(parents=True)
    monkeypatch.setattr(tm.sys, "prefix", str(prefix))
    assert tm.install_kind({}) == "uv-owned"
    prefix = tmp_path / "external"
    prefix.mkdir()
    (prefix / "pyvenv.cfg").touch()
    monkeypatch.setattr(tm.sys, "prefix", str(prefix))
    assert tm.install_kind({"UV_PROJECT_ENVIRONMENT": str(prefix)}) == "uv project"


def test_venv_in_unrelated_git_repository_is_supported(tmp_path, monkeypatch):
    monkeypatch.setattr(tm, "install_kind", real_install_kind)
    (tmp_path / ".git").mkdir()
    prefix = tmp_path / "venv"
    prefix.mkdir()
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
    assert tm.install_kind({}) == "venv"


def test_project_hints_must_identify_running_prefix(tmp_path, monkeypatch):
    prefix = tmp_path / "plain" / "venv"
    prefix.mkdir(parents=True)
    monkeypatch.setattr(tm.sys, "prefix", str(prefix))
    monkeypatch.setattr(tm.sys, "base_prefix", str(tmp_path / "base"))
    assert (
        real_install_kind({"UV_PROJECT_ENVIRONMENT": str(tmp_path / "other")}) == "venv"
    )
    assert (
        real_install_kind(
            {"UV_PROJECT": str(tmp_path / "plain"), "UV_PROJECT_ENVIRONMENT": "venv"}
        )
        == "uv project"
    )


def test_unidentified_venv_requires_explicit_consent(monkeypatch, home, capsys):
    def unmanaged():
        raise tm.NotToolInstallation("not a tool")

    monkeypatch.setattr(tm.ToolInstallation, "inspect", unmanaged)
    monkeypatch.setattr(tm, "install_kind", lambda: "venv")
    monkeypatch.setattr(
        overlay,
        "venv_backend",
        lambda _: pytest.fail("inspected mutation backend without consent"),
    )
    with pytest.raises(SystemExit) as exc:
        main(["sources", "pypi", "--dry-run"])
    assert exc.value.code == 2
    assert "--allow-in-place" in capsys.readouterr().err
    assert not overlay.overlay_state_path().exists()


def test_show_reads_venv_record_in_text_and_json(monkeypatch, home, capsys):
    from medre import package_sources

    def unmanaged():
        raise tm.NotToolInstallation("not a tool")

    monkeypatch.setattr(tm.ToolInstallation, "inspect", unmanaged)
    monkeypatch.setattr(tm, "install_kind", lambda: "venv")
    monkeypatch.setattr(overlay, "install_kind", lambda: "venv")
    monkeypatch.setattr(package_sources, "installed_adapters", lambda: [])
    overlay.save_overlay_state(
        {
            "version": 1,
            "install": "venv",
            "request": [CORE, MATRIX],
            "restore": [CORE],
            "extras_known": False,
        }
    )
    main(["sources", "show", "--json"])
    report = json.loads(capsys.readouterr().out)
    row = next(
        row for row in report["packages"] if row["package"] == "medre-adapter-matrix"
    )
    assert row["requested"] == MATRIX
    assert (
        report["overlay"]["restore_command"] == "medre sources restore --allow-in-place"
    )
    main(["sources", "show"])
    assert f"requested: {MATRIX}" in capsys.readouterr().out
    assert any(
        "extras cannot be discovered" in note
        for note in overlay.capture_requirements()[1]
    )
