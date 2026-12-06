"""Shared fixtures and constants for the source-overlay test modules.

The fixtures pin the install kind to the uv tool backend, answer
installed-distribution metadata from a fixed commit map, and confine every
restore-point read and write to the test's MEDRE_HOME. The suite conftest
registers them; source-overlay modules activate the trio with a module-level
``usefixtures`` marker.
"""

from __future__ import annotations

import importlib.metadata
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from medre import source_overlay as overlay
from medre import tool_management as tm
from medre.cli import install_commands

MAIN = "https://github.com/jeremiah-k"
CORE = f"medre @ git+{MAIN}/medre.git@main"
MATRIX = f"medre-adapter-matrix[e2e] @ git+{MAIN}/medre-adapter-matrix.git@main"
MESHTASTIC = f"medre-adapter-meshtastic @ git+{MAIN}/medre-adapter-meshtastic.git@main"
MESHCORE = f"medre-adapter-meshcore @ git+{MAIN}/medre-adapter-meshcore.git@main"
FORK = "meshcore @ git+https://github.com/jeremiah-k/meshcore_py.git@7109bb5391a1ec7d85028854d617c1668599e3cb"
real_source_state_lock = overlay.source_state_lock

COMMITS = {
    "medre": "a" * 40,
    "medre-adapter-matrix": "b" * 40,
    "medre-adapter-meshtastic": "c" * 40,
    "medre-adapter-meshcore": "d" * 40,
}


@pytest.fixture(name="installation")
def installation(tmp_path):
    """The family-standard shape: four mutable Git branch requirements."""
    return tm.ToolInstallation(
        "uv",
        tmp_path,
        {
            "python": "3.12",
            "requirements": [CORE, MATRIX, MESHTASTIC, MESHCORE],
            "entrypoints": [{"name": "medre", "from": "medre"}],
        },
    )


@pytest.fixture(name="installed_commits")
def installed_commits(monkeypatch):
    def distribution(name):
        if name not in COMMITS:
            raise importlib.metadata.PackageNotFoundError(name)
        direct = {
            "url": f"https://github.com/jeremiah-k/{name}.git",
            "vcs_info": {"vcs": "git", "commit_id": COMMITS[name]},
        }
        return SimpleNamespace(read_text=lambda _: json.dumps(direct))

    monkeypatch.setattr(overlay.importlib.metadata, "distribution", distribution)


@pytest.fixture(name="home")
def home(tmp_path, monkeypatch):
    """Keep every restore-point read and write inside the test's MEDRE_HOME."""
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture(name="managed_tool")
def managed_tool(monkeypatch):
    """Tests drive the uv tool backend; the dev venv itself is not one."""
    monkeypatch.setattr(tm, "install_kind", lambda: "uv tool")
    monkeypatch.setattr(overlay, "install_kind", lambda: "uv tool")
    # Mocked installer execution tests are independent of the host's platform.
    monkeypatch.setattr(install_commands, "_source_mutation_supported", lambda: True)
    monkeypatch.setattr(overlay, "source_state_lock", nullcontext)
    monkeypatch.setattr(
        overlay,
        "display_requirements",
        lambda: tm.ToolInstallation.inspect().requirements(),
    )


def flags(command, name):
    return [index for index, value in enumerate(command) if value == name]


def drift_record():
    """An active overlay whose completed record observed the installed commits."""
    return {
        "version": 1,
        "install": "uv tool",
        "request": [CORE, MATRIX, MESHTASTIC, MESHCORE],
        "restore": [CORE, MATRIX, MESHTASTIC, MESHCORE],
        "added": [],
        "restore_editable": {},
        "catalog": None,
        "time": "2026-12-05T00:00:00+00:00",
        "installed_commits": {
            "medre": "a" * 40,
            "medre-adapter-meshcore": "d" * 40,
        },
    }
