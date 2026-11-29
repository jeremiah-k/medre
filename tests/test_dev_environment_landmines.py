"""Regression tests for the development command hazards and their remedies."""

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from medre import dev_environment
from medre.cli.main import main
from medre.dev_environment import DevEnvironment


@pytest.fixture(autouse=True)
def available_uv(monkeypatch):
    monkeypatch.setattr(
        "medre.dev_environment.shutil.which",
        lambda name: "/test-tools/uv" if name == "uv" else None,
    )


@pytest.fixture
def core(tmp_path):
    """A MEDRE checkout the development commands accept."""
    root = tmp_path / "core"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "medre"\n')
    (root / "uv.lock").touch()
    (root / ".github").mkdir()
    (root / ".github/adapter-compatibility.json").write_text(
        json.dumps(
            [
                {
                    "transport": "matrix",
                    "distribution": "medre-adapter-matrix",
                    "repository": "example/matrix",
                    "ref": "a" * 40,
                }
            ]
        )
    )
    return root


def adapter_checkout(tmp_path, name="matrix"):
    """A minimal editable adapter checkout with a medre.adapters entry point."""
    path = tmp_path / "adapters" / name
    path.mkdir(parents=True)
    (path / "pyproject.toml").write_text(f"""[project]
name = "medre-adapter-{name}"
[project.entry-points."medre.adapters"]
{name} = "provider:spec"
""")
    return path


def arguments(root, **overrides):
    """Build the parsed arguments the environment inspector expects."""
    values = dict(
        project=str(root),
        profile=None,
        sources=None,
        sdk=None,
        editable=[],
        adapters=[],
        python=None,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def test_restore_command_replays_profile_catalog_and_selection(
    core, tmp_path, monkeypatch
):
    """A command copied to another directory keeps the selection, its paths,
    and its interpreter selection."""
    import shlex

    from medre.cli.command_display import _command_example

    adapter = adapter_checkout(tmp_path / "checkout with spaces")
    profile = tmp_path / "selected profile.yaml"
    profile.write_text("sdk: true\n")
    catalog = tmp_path / "sources override.yaml"
    catalog.write_text("adapters:\n  matrix: medre-adapter-matrix>=0.3\n")
    monkeypatch.chdir(tmp_path)
    env = DevEnvironment.inspect(
        arguments(
            core,
            profile=profile.name,
            sources=catalog.name,
            sdk=False,
            adapters=["matrix[e2e]<0.4"],
            editable=[f"matrix={adapter}"],
            python="3.13",
        )
    )
    expected = [
        "uv",
        "run",
        "--no-project",
        "--with-editable",
        core.as_uri() + "[dev]",
        "medre",
        "dev",
        "sync",
        "--project",
        str(core),
        "--profile",
        str(profile),
        "--sources",
        str(catalog),
        "--python",
        "3.13",
        "--no-sdk",
        "--editable",
        f"matrix={adapter}",
        "matrix[e2e]<0.4",
    ]
    command = env.restore_command()
    assert command == _command_example(*expected)
    if sys.platform != "win32":
        assert shlex.split(command) == expected


def test_linked_worktree_uses_its_own_environment(core, capsys):
    """The Git reference does not change the project's environment path."""
    (core / ".git").write_text("gitdir: ../original/.git/worktrees/linked\n")
    main(["dev", "sync", "--project", str(core), "--dry-run", "matrix"])
    assert str(core / ".venv") in capsys.readouterr().out


def test_check_failure_names_the_restore_command(core, capsys, monkeypatch):
    """A failed check tells the operator the exact command that restores it."""
    interpreter = (
        core
        / ".venv"
        / ("Scripts" if sys.platform == "win32" else "bin")
        / ("python.exe" if sys.platform == "win32" else "python")
    )
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 2)

    monkeypatch.setattr("medre.cli.dev_commands.subprocess.run", run)
    with pytest.raises(SystemExit) as exc:
        main(["dev", "check", "--project", str(core), "matrix"])
    assert exc.value.code == 2
    error = capsys.readouterr().err
    assert "medre dev sync" in error
    assert "--project" in error


@pytest.mark.parametrize(
    ("same_path", "requires", "error"),
    [
        (False, ">=3.11", "expected"),
        (True, ">=3.13.1", "requires Python >=3.13.1"),
        (True, "<3.13", "requires Python <3.13"),
        (True, ">=3.13", None),
    ],
)
def test_dev_check_verifies_the_selected_editable_and_full_python_requirement(
    core, tmp_path, capsys, monkeypatch, same_path, requires, error
):
    import medre
    from medre import adapter_registry

    # A neighboring clone must never alter whether another source passes.
    (tmp_path / "medre-adapter-matrix").mkdir()
    selected = tmp_path / "selected adapter"
    installed = selected if same_path else tmp_path / "another checkout"
    monkeypatch.setattr(medre, "__file__", str(core / "src/medre/__init__.py"))
    monkeypatch.setattr(dev_environment.sys, "prefix", str(core / ".venv"))
    monkeypatch.setattr(dev_environment.platform, "python_version", lambda: "3.13.0")
    monkeypatch.setattr(adapter_registry, "registered_transports", lambda: ("matrix",))
    distributions = {
        "medre": SimpleNamespace(
            read_text=lambda _: json.dumps(
                {"url": core.as_uri(), "dir_info": {"editable": True}}
            )
        ),
        "medre-adapter-matrix": SimpleNamespace(
            metadata={"Requires-Python": requires},
            read_text=lambda _: json.dumps(
                {"url": installed.as_uri(), "dir_info": {"editable": True}}
            ),
            entry_points=[SimpleNamespace(group="medre.adapters", name="matrix")],
        ),
    }
    monkeypatch.setattr(
        dev_environment, "_installed_distributions", lambda _: distributions
    )
    expected = {
        "medre-adapter-matrix": {"editable": selected.as_uri(), "snapshot": None}
    }
    if error is None:
        dev_environment._check_environment(core.as_uri(), 0, expected)
        assert "Checkout ready" in capsys.readouterr().out
    else:
        with pytest.raises(SystemExit) as exc:
            dev_environment._check_environment(core.as_uri(), 0, expected)
        assert exc.value.code == 2
        output = capsys.readouterr()
        assert error in output.err
        assert "Checkout ready" not in output.out
