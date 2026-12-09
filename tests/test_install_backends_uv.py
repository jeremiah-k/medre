"""The venv driver changes pipx-shaped and plain virtual environments in place.

Every operation is one real `uv pip install --python ...` against a scratch
virtual environment; MEDRE's request record in MEDRE_HOME is the source of
truth, the pypi state resolves from a local loopback index, and a system
interpreter stays refused by uv itself.
"""

import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import threading
from contextlib import nullcontext
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from medre import source_overlay as overlay
from medre import tool_management as tm
from medre.tool_management import VenvBackend
from medre.tool_management import install_kind as real_install_kind
from medre.tool_management import load_source_catalog
from tests.helpers.uv_packages import build_simple_index, repository, run, venv_python

pytestmark = pytest.mark.timeout(600)

FIRST_PARTY = (
    "medre",
    "medre-adapter-matrix",
    "medre-adapter-meshtastic",
    "medre-adapter-meshcore",
)
SDK = "meshcore-sdk"
ALL_NAMES = (*FIRST_PARTY, SDK)
INDEX_URL = [""]


@pytest.fixture(autouse=True)
def close_indexes(monkeypatch):
    servers = []
    original = serve_index

    def tracked(*args, **kwargs):
        server = original(*args, **kwargs)
        servers.append(server)
        return server

    monkeypatch.setitem(globals(), "serve_index", tracked)
    yield
    for server in servers:
        server.shutdown()
        server.server_close()


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def serve_index(wheelhouse):
    simple = build_simple_index(wheelhouse)
    handler = partial(_QuietHandler, directory=str(simple))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    INDEX_URL[0] = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def scratch_env(tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    env.pop("PYTHONPATH", None)
    env.update(
        MEDRE_HOME=str(tmp_path / "home"),
        UV_CACHE_DIR=str(tmp_path / "cache"),
        UV_PYTHON_DOWNLOADS="never",
        UV_NO_CONFIG="1",
    )
    return env


def build_wheels(repos, wheelhouse):
    wheelhouse.mkdir(parents=True)
    for name in FIRST_PARTY:
        run(
            [
                sys.executable,
                "-c",
                "import sys,backend;backend.build_wheel(sys.argv[1])",
                str(wheelhouse),
            ],
            cwd=repos / name,
        )


def git_requirement(repos, name):
    return f"{name} @ git+{(repos / name).as_uri()}@main"


def sync_metadata(monkeypatch, env, tmp_path, python, names=ALL_NAMES):
    raw = json.loads(
        run(
            [
                str(python),
                "-c",
                "import json\n"
                "from importlib.metadata import distribution, PackageNotFoundError\n"
                "def get(name):\n"
                "    try:\n"
                "        d = distribution(name)\n"
                "    except PackageNotFoundError:\n"
                "        return None\n"
                "    du = d.read_text('direct_url.json')\n"
                "    return {'direct': du, 'version': d.version}\n"
                f"print(json.dumps({{name: get(name) for name in {names!r}}}))",
            ],
            env=env,
        )
    )

    def distribution(name):
        if name not in raw or raw[name] is None:
            raise importlib.metadata.PackageNotFoundError(name)
        return SimpleNamespace(
            version=raw[name]["version"],
            read_text=lambda _, value=raw[name]["direct"]: value,
        )

    monkeypatch.setattr(overlay.importlib.metadata, "distribution", distribution)
    monkeypatch.setattr(
        overlay.importlib.metadata,
        "distributions",
        lambda: [
            SimpleNamespace(metadata={"Name": name})
            for name, value in raw.items()
            if value is not None
        ],
    )


def fresh_backend(backend):
    """Rebuild the driver as the CLI does: from MEDRE's request record."""
    requirements, notes = overlay.venv_request()
    return VenvBackend(
        uv=backend.uv,
        python=backend.python,
        kind=backend.kind,
        requirements_list=tuple(requirements),
        notes=notes,
    )


def record(tmp_path):
    state = overlay.peek_overlay_state()
    assert state is not None
    return state


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    # Reused session directories must not inherit an earlier request record.
    shutil.rmtree(home, ignore_errors=True)
    monkeypatch.setenv("MEDRE_HOME", str(home))
    return home


@pytest.fixture
def repos(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("The installer contract requires Git")
    # Unique per run: uv caches git resolutions by repository URL.
    root = tmp_path / f"repos-{uuid4().hex[:8]}"
    root.mkdir()
    for name in FIRST_PARTY:
        repository(root, name, "1.0")
    repository(root, SDK, "1.0")
    return root


def make_venv(tmp_path, env, uv, monkeypatch, repos, kind="venv"):
    """One scratch virtual environment with the first-party stack installed."""
    venv = tmp_path / "venvs" / kind
    # Recreate: reused session directories must not inherit stale installs.
    shutil.rmtree(venv, ignore_errors=True)
    run([uv, "venv", "--python", sys.executable, str(venv)], env=env)
    python = venv_python(venv)
    run(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(python),
            *[flag for name in FIRST_PARTY for flag in ("--reinstall-package", name)],
            *[git_requirement(repos, name) for name in FIRST_PARTY],
        ],
        env=env,
    )
    sync_metadata(monkeypatch, env, tmp_path, python)
    requirements, notes = overlay.venv_request()
    if kind == "pipx":
        (venv / "pipx_metadata.json").write_text("{}")
    return VenvBackend(
        uv=uv,
        python=str(python),
        kind=kind,
        requirements_list=tuple(requirements),
        notes=notes,
    )


def overlay_catalog(tmp_path, repos, meshcore_commit, sdk_commit):
    path = tmp_path / "overlay.yaml"
    path.write_text(
        "adapters:\n"
        "  meshcore: medre-adapter-meshcore @ git+"
        f"{(repos / 'medre-adapter-meshcore').as_uri()}@{meshcore_commit}\n"
        f"  meshcore-sdk: {SDK} @ git+{(repos / SDK).as_uri()}@{sdk_commit}\n"
    )
    return load_source_catalog(path, defaults={})


def test_plain_venv_state_matrix_runs_real_uv_pip(tmp_path, repos, monkeypatch):
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The venv driver contract requires uv and git")
    wheelhouse = tmp_path / "wheels"
    build_wheels(repos, wheelhouse)
    serve_index(wheelhouse)
    env = scratch_env(tmp_path)
    commits0 = {
        name: run(["git", "rev-parse", "HEAD"], cwd=repos / name).strip()
        for name in ALL_NAMES
    }

    # The baseline: medre and the first-party adapters at their commits.
    backend = make_venv(tmp_path, env, uv, monkeypatch, repos)
    assert backend.extras_known is False
    assert backend.requirements()[0].endswith("@" + commits0["medre"])
    assert any("cannot be discovered" in note for note in backend.notes)

    # Advance meshcore: only the catalog-named package may move to it.
    repository(repos, "medre-adapter-meshcore", "2.0")
    meshcore_tip = run(
        ["git", "rev-parse", "HEAD"],
        cwd=repos / "medre-adapter-meshcore",
    ).strip()
    assert meshcore_tip != commits0["medre-adapter-meshcore"]
    catalog = overlay_catalog(tmp_path, repos, meshcore_tip, commits0[SDK])

    # Overlay: named move, the SDK is added, unnamed baseline stays.
    plan = overlay.plan_overlay_apply(backend, catalog, install="venv")
    run(list(plan.command), env=env)
    sync_metadata(monkeypatch, env, tmp_path, backend.python)
    overlay.save_overlay_state(plan.state)
    # The saved pre-overlay request is the commit-pinned baseline.
    assert record(tmp_path)["restore"] == list(backend.requirements())
    again = overlay.plan_overlay_apply(fresh_backend(backend), catalog, install="venv")
    assert again.command == ()
    sdk_installed = run(
        [
            str(backend.python),
            "-c",
            "from importlib.metadata import version;print(version('meshcore-sdk'))",
        ],
        env=env,
    )
    assert sdk_installed.strip() == "1.0"

    # Restore: the record drops the SDK and replays the baseline.
    restore = overlay.plan_overlay_restore(
        overlay.VenvBackend(
            uv=uv,
            python=backend.python,
            kind="venv",
            requirements_list=tuple(plan.state["request"]),
        )
    )
    run(list(restore.command), env=env)
    overlay.save_overlay_state(restore.state)
    assert record(tmp_path)["restore"] is None
    assert record(tmp_path)["request"] == list(plan.state["restore"])
    sync_metadata(monkeypatch, env, tmp_path, backend.python)
    assert (
        overlay._installed_commit("medre-adapter-meshcore")
        == commits0["medre-adapter-meshcore"]
    )
    assert (
        overlay.importlib.metadata.distribution("medre-adapter-meshcore").version
        == "1.0"
    )

    # pypi: bare index requirements installed from the local simple index.
    monkeypatch.setattr(
        overlay,
        "_GIT_BY_NAME",
        {name: git_requirement(repos, name) for name in FIRST_PARTY[1:]},
    )
    monkeypatch.setattr(overlay, "GIT_CORE_SOURCE", git_requirement(repos, "medre"))
    switched = overlay.plan_state_switch(
        overlay.VenvBackend(
            uv=uv,
            python=backend.python,
            kind="venv",
            requirements_list=tuple(record(tmp_path)["request"]),
        ),
        target="pypi",
    )
    assert "--reinstall-package" in switched.command
    run(list(switched.command), env={**env, "UV_DEFAULT_INDEX": INDEX_URL[0]})
    overlay.save_overlay_state(switched.state)
    assert all("@" not in value for value in record(tmp_path)["request"])
    sync_metadata(monkeypatch, env, tmp_path, backend.python)
    for name in FIRST_PARTY:
        assert overlay._installed_direct_record(name) is None
        assert overlay.importlib.metadata.distribution(name).version == "1.0"

    # main: back to the local main branches at the current tips.
    switched = overlay.plan_state_switch(
        overlay.VenvBackend(
            uv=uv,
            python=backend.python,
            kind="venv",
            requirements_list=tuple(record(tmp_path)["request"]),
        ),
        target="main",
    )
    run(list(switched.command), env=env)
    overlay.save_overlay_state(switched.state)
    request = record(tmp_path)["request"]
    assert request[0] == git_requirement(repos, "medre")
    assert set(request) == {git_requirement(repos, name) for name in FIRST_PARTY}
    installed = json.loads(
        run(
            [
                str(backend.python),
                "-c",
                "import json;from importlib.metadata import version;"
                f"print(json.dumps([version(n) for n in {list(FIRST_PARTY)!r}]))",
            ],
            env=env,
        )
    )
    # Back on main means the advanced meshcore tip and the untouched rest.
    assert installed == ["1.0", "1.0", "1.0", "2.0"]


def test_pipx_shaped_environment_drives_the_same_backend(tmp_path, repos, monkeypatch):
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The venv driver contract requires uv and git")
    env = scratch_env(tmp_path)
    backend = make_venv(tmp_path, env, uv, monkeypatch, repos, kind="pipx")
    assert backend.kind == "pipx"
    # The planted pipx metadata classifies this interpreter shape.
    venv_prefix = Path(backend.python).parent.parent
    monkeypatch.setattr(tm.sys, "prefix", str(venv_prefix))
    assert real_install_kind() == "pipx"

    sdk_commit = run(["git", "rev-parse", "HEAD"], cwd=repos / SDK).strip()
    plan = overlay.plan_overlay_apply(
        backend,
        overlay_catalog(tmp_path, repos, commits_tip(repos), sdk_commit),
        install="pipx",
    )
    run(list(plan.command), env=env)
    overlay.save_overlay_state(plan.state)
    assert record(tmp_path)["install"] == "pipx"
    restore = overlay.plan_overlay_restore(
        VenvBackend(
            uv=uv,
            python=backend.python,
            kind="pipx",
            requirements_list=tuple(plan.state["request"]),
        )
    )
    run(list(restore.command), env=env)
    overlay.save_overlay_state(restore.state)
    assert record(tmp_path)["request"] == list(plan.state["restore"])


def commits_tip(repos):
    return run(
        ["git", "rev-parse", "HEAD"], cwd=repos / "medre-adapter-meshcore"
    ).strip()


def test_uv_itself_refuses_a_system_interpreter():
    uv = shutil.which("uv")
    python = "/usr/bin/python3"
    if uv is None or not Path(python).exists():
        pytest.skip("This refusal proof needs uv and the system interpreter")
    marker = run(
        [
            python,
            "-c",
            "import pathlib,sysconfig; print(pathlib.Path(sysconfig.get_path('stdlib')) / 'EXTERNALLY-MANAGED')",
        ]
    ).strip()
    if not Path(marker).is_file():
        pytest.skip("The selected system interpreter is not externally managed")
    result = subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--python",
            python,
            "--no-config",
            "--offline",
            "--dry-run",
            "medre",
        ],
        env={
            key: value for key, value in os.environ.items() if not key.startswith("UV_")
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert "externally managed" in result.stderr


def test_uv_project_checkout_and_system_refuse_before_any_change(
    home, monkeypatch, capsys
):
    import subprocess as sp

    from medre import tool_management as tm
    from medre.cli.main import main as cli_main

    for kind, fragment in (
        ("uv project", "deployment"),
        ("checkout", "checkout"),
        ("system", "system interpreter"),
    ):
        monkeypatch.setattr(tm, "install_kind", lambda kind=kind: kind)

        def unmanaged():
            raise tm.NotToolInstallation("not a managed uv tool")

        monkeypatch.setattr(tm.ToolInstallation, "inspect", unmanaged)
        calls: list[list[str]] = []

        def record_run(command, calls=calls, **kwargs):
            calls.append(command)
            return sp.CompletedProcess(command, 0)

        monkeypatch.setattr(sp, "run", record_run)
        with pytest.raises(SystemExit) as exc:
            cli_main(["sources", "overlay", "unused.yaml"])
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert fragment in err and kind in err
        assert calls == []


def test_venv_restore_preserves_pinned_baseline_versions(tmp_path, repos, monkeypatch):
    """A replay never moves untouched entries to newer releases.

    The baseline pins index installs to their installed version, and the
    reinstall flag rides only on entries whose artifact changes, so a newer
    wheel on the index stays unpicked across restore.
    """
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The venv driver contract requires uv and git")
    wheelhouse = tmp_path / "wheels"
    build_wheels(repos, wheelhouse)
    # A newer release of an installed adapter exists on the index.
    repository(repos, "medre-adapter-meshtastic", "2.0")
    run(
        [
            sys.executable,
            "-c",
            "import sys,backend;backend.build_wheel(sys.argv[1])",
            str(wheelhouse),
        ],
        cwd=repos / "medre-adapter-meshtastic",
    )
    serve_index(wheelhouse)
    venv = tmp_path / "venvs/venv"
    run([uv, "venv", "--python", sys.executable, str(venv)], env=scratch_env(tmp_path))
    python = str(venv_python(venv))
    env = {**scratch_env(tmp_path), "UV_DEFAULT_INDEX": INDEX_URL[0]}
    run(
        [
            uv,
            "pip",
            "install",
            "--python",
            python,
            git_requirement(repos, "medre"),
            git_requirement(repos, "medre-adapter-matrix"),
            git_requirement(repos, "medre-adapter-meshcore"),
            # An index install: the baseline pins its installed version.
            "medre-adapter-meshtastic==1.0",
        ],
        env=env,
    )
    sync_metadata(monkeypatch, env, tmp_path, python)
    requirements, notes = overlay.venv_request()
    print("DEBUG reqs:", requirements)
    pinned = [
        value for value in requirements if value.startswith("medre-adapter-meshtastic")
    ]
    assert pinned == ["medre-adapter-meshtastic==1.0"]
    backend = VenvBackend(
        uv=uv, python=python, kind="venv", requirements_list=tuple(requirements)
    )

    def versions():
        return json.loads(
            run(
                [
                    python,
                    "-c",
                    "import json;from importlib.metadata import version;"
                    f"print(json.dumps([version(n) for n in {list(FIRST_PARTY)!r}]))",
                ],
                env=env,
            )
        )

    assert versions() == ["1.0", "1.0", "1.0", "1.0"]
    # An overlay that moves the adapter, then restore: untouched entries keep
    # their pinned versions across both operations.
    repository(repos, "medre-adapter-meshcore", "2.0")
    tip = run(
        ["git", "rev-parse", "HEAD"], cwd=repos / "medre-adapter-meshcore"
    ).strip()
    sync_metadata(monkeypatch, env, tmp_path, python)
    plan = overlay.plan_overlay_apply(
        backend,
        overlay_catalog(
            tmp_path,
            repos,
            tip,
            run(["git", "rev-parse", "HEAD"], cwd=repos / SDK).strip(),
        ),
        install="venv",
    )
    run(list(plan.command), env=env)
    sync_metadata(monkeypatch, env, tmp_path, python)
    overlay.save_overlay_state(plan.state)
    after_apply = versions()
    assert after_apply[1] == "1.0" and after_apply[2] == "1.0"  # untouched
    assert after_apply[3] == "2.0"  # the named adapter moved
    restored = overlay.plan_overlay_restore(
        VenvBackend(
            uv=uv,
            python=python,
            kind="venv",
            requirements_list=tuple(plan.state["request"]),
        )
    )
    run(list(restored.command), env=env)
    overlay.save_overlay_state(restored.state)
    # Restore returns every entry to its pinned baseline version; the
    # newer release on the index stays unpicked.
    assert versions() == ["1.0", "1.0", "1.0", "1.0"]
    record = overlay.peek_overlay_state()
    assert record is not None
    assert "medre-adapter-meshtastic==1.0" in record["request"]


def test_venv_dropped_overlay_dependency_rebuilds_from_the_remaining_request(
    tmp_path, repos, monkeypatch
):
    """The venv driver rebuilds a dropped overlay addition too.

    The adapter depends on the SDK; the overlay installs the SDK from a fork
    commit at the same version, and restoring drops that explicit request.
    uv keeps satisfying the adapter's dependency with the installed fork
    build, so the dropped distribution is reinstalled from the resolution
    the restored request produces — the index build.
    """
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The venv driver contract requires uv and git")
    wheelhouse = tmp_path / "wheels"
    build_wheels(repos, wheelhouse)  # clean index builds, including the SDK
    run(
        [
            sys.executable,
            "-c",
            "import sys,backend;backend.build_wheel(sys.argv[1])",
            str(wheelhouse),
        ],
        cwd=repos / SDK,
    )
    repository(repos, SDK, "1.0", extra_files={"fork_marker.py": "built = 'fork'\n"})
    run(["git", "rev-parse", "HEAD"], cwd=repos / SDK).strip()
    dependency = "meshcore-sdk>=1.0"
    repository(repos, "medre-adapter-meshcore", "2.0", dependencies=(dependency,))
    tip = run(
        ["git", "rev-parse", "HEAD"], cwd=repos / "medre-adapter-meshcore"
    ).strip()
    serve_index(wheelhouse)
    venv = tmp_path / "venvs/venv"
    run([uv, "venv", "--python", sys.executable, str(venv)], env=scratch_env(tmp_path))
    python = str(venv_python(venv))
    env = {**scratch_env(tmp_path), "UV_DEFAULT_INDEX": INDEX_URL[0]}
    run(
        [
            uv,
            "pip",
            "install",
            "--python",
            python,
            git_requirement(repos, "medre"),
            git_requirement(repos, "medre-adapter-matrix"),
            git_requirement(repos, "medre-adapter-meshtastic"),
            git_requirement(repos, "medre-adapter-meshcore"),
        ],
        env=env,
    )
    sync_metadata(monkeypatch, env, tmp_path, python)
    requirements, _ = overlay.venv_request()
    backend = VenvBackend(
        uv=uv, python=python, kind="venv", requirements_list=tuple(requirements)
    )

    def sdk_source():
        return json.loads(
            run(
                [
                    python,
                    "-c",
                    "import json;from importlib.metadata import distribution;"
                    "du = distribution('meshcore-sdk').read_text('direct_url.json');"
                    "print(json.dumps({'commit': None if du is None else json.loads(du).get('vcs_info', {}).get('commit_id'),"
                    " 'url': None if du is None else json.loads(du).get('url')}))",
                ],
                env=env,
            )
        )

    catalog = overlay_catalog(
        tmp_path, repos, tip, run(["git", "rev-parse", "HEAD"], cwd=repos / SDK).strip()
    )
    plan = overlay.plan_overlay_apply(backend, catalog, install="venv")
    run(list(plan.command), env=env)
    sync_metadata(monkeypatch, env, tmp_path, python)
    installed = sdk_source()
    assert installed["url"] == f"{(repos / SDK).as_uri()}"  # the fork build
    overlay.save_overlay_state(plan.state)

    restored = overlay.plan_overlay_restore(
        VenvBackend(
            uv=uv,
            python=python,
            kind="venv",
            requirements_list=tuple(plan.state["request"]),
        )
    )
    run(list(restored.command), env=env)
    overlay.save_overlay_state(restored.state)
    # The dropped distribution is rebuilt from the index build the restored
    # request resolves, not kept from the fork.
    rebuilt = sdk_source()
    assert rebuilt["url"] is None


@pytest.mark.parametrize("kind", ["venv", "pipx"])
def test_source_cli_dispatches_for_scratch_interpreter(
    tmp_path, repos, monkeypatch, kind
):
    from medre.cli import install_commands
    from medre.cli.main import main

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("The installer contract requires uv")
    env = {**scratch_env(tmp_path), "UV_TOOL_DIR": str(tmp_path / "tools")}
    backend = make_venv(tmp_path, env, uv, monkeypatch, repos, kind=kind)
    baseline = backend.requirements()
    tip = commits_tip(repos)
    sdk = run(["git", "rev-parse", "HEAD"], cwd=repos / SDK).strip()
    overlay_catalog(tmp_path, repos, tip, sdk)
    real_run = subprocess.run
    monkeypatch.setenv("UV_TOOL_DIR", env["UV_TOOL_DIR"])
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)
    monkeypatch.delenv("UV_PROJECT", raising=False)
    monkeypatch.setattr(tm, "install_kind", real_install_kind)
    monkeypatch.setattr(overlay, "install_kind", real_install_kind)
    monkeypatch.setattr(sys, "prefix", str(Path(backend.python).parent.parent))
    monkeypatch.setattr(sys, "executable", backend.python)
    monkeypatch.setattr(install_commands, "_source_mutation_supported", lambda: True)
    monkeypatch.setattr(overlay, "source_state_lock", nullcontext)

    calls = []

    def scratch_run(command, **kwargs):
        kwargs.setdefault("timeout", 60)
        if command[:3] == [uv, "pip", "install"]:
            calls.append(list(command))
            assert kwargs["cwd"] != Path.cwd()
            assert "--no-config" not in command
            assert command[command.index("--python") + 1] == backend.python
        kwargs["env"] = env
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", scratch_run)
    consent = ["--allow-in-place"] if kind == "venv" else []
    main(["sources", "overlay", str(tmp_path / "overlay.yaml"), *consent])
    assert len(calls) == 2
    # The probe replays the real request resolver-only: --dry-run rides
    # directly after the --python interpreter pair, the CLI appends --quiet.
    assert calls[0] == [*calls[1][:5], "--dry-run", *calls[1][5:], "--quiet"]
    state = overlay.load_overlay_state()
    assert state["install"] == kind
    assert state["restore"] == baseline
    main(["sources", "restore", *consent])
    assert len(calls) == 4
    assert calls[2] == [*calls[3][:5], "--dry-run", *calls[3][5:], "--quiet"]
    assert overlay.load_overlay_state()["restore"] is None
    assert overlay.load_overlay_state()["request"] == baseline


def test_in_place_cli_uses_user_index_not_project_config(tmp_path, repos, monkeypatch):
    from medre.cli import install_commands
    from medre.cli.main import main

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("The installer contract requires uv")
    wheelhouse = tmp_path / "wheels"
    build_wheels(repos, wheelhouse)
    serve_index(wheelhouse)
    env = scratch_env(tmp_path)
    env["UV_TOOL_DIR"] = str(tmp_path / "tools")
    backend = make_venv(tmp_path, env, uv, monkeypatch, repos)
    # A valid user-level index is deliberately the only usable index.
    config_home = tmp_path / "user-config"
    (config_home / "uv").mkdir(parents=True)
    (config_home / "uv" / "uv.toml").write_text(
        f'[[index]]\nurl = "{INDEX_URL[0]}"\ndefault = true\n'
    )
    project = tmp_path / "unrelated-project"
    project.mkdir()
    (project / "uv.toml").write_text(
        '[[index]]\nurl = "http://127.0.0.1:1/"\ndefault = true\n'
    )
    env.pop("UV_NO_CONFIG", None)
    for key in tuple(os.environ):
        if key.startswith("UV_"):
            monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        if key.startswith("UV_"):
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("APPDATA", str(config_home))
    monkeypatch.chdir(project)
    monkeypatch.setattr(tm, "install_kind", real_install_kind)
    monkeypatch.setattr(overlay, "install_kind", real_install_kind)
    monkeypatch.setattr(sys, "prefix", str(Path(backend.python).parent.parent))
    monkeypatch.setattr(sys, "executable", backend.python)
    monkeypatch.setattr(install_commands, "_source_mutation_supported", lambda: True)
    monkeypatch.setattr(overlay, "source_state_lock", nullcontext)
    # Keep the real subprocess environment (including user config). Bound
    # the run so a broken configuration fails rather than hanging CI.
    real_run = subprocess.run

    def bounded_run(command, **kwargs):
        kwargs.setdefault("timeout", 30)
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", bounded_run)
    main(["sources", "pypi", "--allow-in-place"])
    assert overlay.load_overlay_state()["request"] == [
        "medre",
        *sorted(FIRST_PARTY[1:]),
    ]
    sync_metadata(monkeypatch, env, tmp_path, backend.python)
    assert all(overlay._installed_direct_record(name) is None for name in FIRST_PARTY)
