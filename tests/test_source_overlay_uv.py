"""Overlays and whole-environment states run real uv against local Git repos.

The tester hand-off is exercised end to end with disposable tool
environments: mutable branch installs, catalog overlays that freeze the rest,
restores, and the pypi/main transition matrix. Index states resolve through
a disposable PEP 503 simple index served over loopback HTTP. The planners read
installed metadata from the scratch tool environment, so each test syncs it the way the running CLI would
see its own tool environment.
"""

import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import threading
import tomllib
from contextlib import nullcontext
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest

from medre import source_overlay as overlay
from medre.tool_management import (
    ToolInstallation,
    ToolManagementError,
    load_source_catalog,
)
from tests.helpers.uv_packages import build_simple_index, repository, run, venv_python

pytestmark = pytest.mark.timeout(600)

# The local simple-index URL is written by the test that starts the server.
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


def serve_index(root):
    """Serve a PEP 503 directory over loopback HTTP for bare-name installs."""
    handler = partial(_QuietHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    INDEX_URL[0] = f"http://127.0.0.1:{server.server_address[1]}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


FIRST_PARTY = (
    "medre",
    "medre-adapter-matrix",
    "medre-adapter-meshtastic",
    "medre-adapter-meshcore",
)
SDK = "meshcore-sdk"
ALL_NAMES = (*FIRST_PARTY, SDK)


def scratch_env(tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    env.pop("PYTHONPATH", None)
    env.update(
        MEDRE_HOME=str(tmp_path / "home"),
        UV_TOOL_DIR=str(tmp_path / "tools"),
        UV_TOOL_BIN_DIR=str(tmp_path / "bin"),
        UV_CACHE_DIR=str(tmp_path / "cache"),
        UV_PYTHON_DOWNLOADS="never",
        UV_NO_CONFIG="1",
    )
    return env


def build_wheels(root, repos, wheelhouse):
    wheelhouse.mkdir(exist_ok=True)
    for name in repos:
        run(
            [
                sys.executable,
                "-c",
                "import sys,backend;backend.build_wheel(sys.argv[1])",
                str(wheelhouse),
            ],
            cwd=root / name,
        )


def git_requirement(root, name):
    return f"{name} @ git+{(root / name).as_uri()}@main"


def install(repos, env, uv, sdk=False):
    command = [uv, "tool", "install", "--python", sys.executable]
    for name in FIRST_PARTY[1:]:
        command.extend(["--with", git_requirement(repos, name)])
    if sdk:
        command.extend(["--with", git_requirement(repos, SDK)])
    command.append(git_requirement(repos, FIRST_PARTY[0]))
    run(command, env=env)


def installation(tmp_path, uv):
    receipt = tomllib.loads(
        (tmp_path / "tools/medre/uv-receipt.toml").read_text(encoding="utf-8")
    )["tool"]
    return ToolInstallation(uv, tmp_path / "tools/medre", receipt)


def requirement(receipt, name):
    return next(raw for raw in receipt["requirements"] if raw["name"] == name)


def requested_ref(receipt, name):
    git = requirement(receipt, name)["git"]
    query = git.split("?", 1)[-1].split("#", 1)[0]
    return dict(part.split("=", 1) for part in query.split("&"))["rev"]


def receipt_names(receipt):
    return {raw["name"] for raw in receipt["requirements"]}


def versions(env, tmp_path, names):
    return json.loads(
        run(
            [
                str(venv_python(tmp_path / "tools/medre")),
                "-c",
                "import json;from importlib.metadata import version;"
                f"print(json.dumps([version(n) for n in {names!r}]))",
            ],
            env=env,
        )
    )


def sync_tool_metadata(monkeypatch, env, tmp_path, names=ALL_NAMES):
    """Let the planners read the scratch environment's installed metadata."""
    raw = json.loads(
        run(
            [
                str(venv_python(tmp_path / "tools/medre")),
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


def installed_commits(env, tmp_path, names=FIRST_PARTY):
    return dict(
        zip(
            names,
            json.loads(
                run(
                    [
                        str(venv_python(tmp_path / "tools/medre")),
                        "-c",
                        "import json;from importlib.metadata import distribution;"
                        "print(json.dumps([json.loads(distribution(name).read_text"
                        f"('direct_url.json'))['vcs_info']['commit_id'] for name in {names!r}]))",
                    ],
                    env=env,
                )
            ),
            strict=False,
        )
    )


def commits(repos):
    return {
        name: run(["git", "rev-parse", "HEAD"], cwd=repos / name).strip()
        for name in ALL_NAMES
    }


def advance(repos, name, version):
    repository(repos, name, version)
    return run(["git", "rev-parse", "HEAD"], cwd=repos / name).strip()


def meshcore_tip_of(repos):
    return run(
        ["git", "rev-parse", "HEAD"], cwd=repos / "medre-adapter-meshcore"
    ).strip()


def installed_sdk(tmp_path, env):
    raw = run(
        [
            str(venv_python(tmp_path / "tools/medre")),
            "-c",
            "import json;from importlib.metadata import distribution;"
            "d = distribution('meshcore-sdk');du = d.read_text('direct_url.json');"
            "print(json.dumps({'version': d.version, 'url': None if du is None else json.loads(du).get('url')}))",
        ],
        env=env,
    )
    return json.loads(raw)


def overlay_catalog(tmp_path, repos, meshcore_commit, sdk_commit):
    path = tmp_path / "overlay.yaml"
    path.write_text(
        "adapters:\n"
        "  meshcore: medre-adapter-meshcore @ git+"
        f"{(repos / 'medre-adapter-meshcore').as_uri()}@{meshcore_commit}\n"
        f"  meshcore-sdk: {SDK} @ git+{(repos / SDK).as_uri()}@{sdk_commit}\n"
    )
    return load_source_catalog(path, defaults={})


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Keep MEDRE's record writes inside the test's own MEDRE_HOME."""
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "home"))


@pytest.fixture
def repos(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("The installer contract requires Git")
    # Unique per run: uv caches git resolutions by repository URL.
    root = tmp_path / f"repos-{uuid4().hex[:8]}"
    root.mkdir()
    for name in ALL_NAMES:
        repository(root, name, "1.0")
    return root


def test_overlay_apply_restores_and_stays_idempotent_with_real_uv(
    tmp_path, repos, monkeypatch
):
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The overlay contract requires uv and git")
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "home"))
    env = scratch_env(tmp_path)
    install(repos, env, uv)
    original_commits = commits(repos)
    # Advance every branch: only the packages the catalog names may move.
    for name in FIRST_PARTY:
        advance(repos, name, "2.0")
    meshcore_commit = advance(repos, "medre-adapter-meshcore", "3.0")
    sync_tool_metadata(monkeypatch, env, tmp_path)
    catalog = overlay_catalog(tmp_path, repos, meshcore_commit, original_commits[SDK])

    plan = overlay.plan_overlay_apply(installation(tmp_path, uv), catalog)
    assert plan.state is not None
    assert plan.pre_state is not None
    overlay.save_overlay_state(plan.pre_state)
    run(list(plan.command), env=env)
    overlay.save_overlay_state(plan.state)
    sync_tool_metadata(monkeypatch, env, tmp_path)
    applied = installation(tmp_path, uv).receipt
    assert receipt_names(applied) == {*FIRST_PARTY, SDK}
    for name in FIRST_PARTY[:3]:
        assert requested_ref(applied, name) == original_commits[name]
        assert versions(env, tmp_path, [name]) == ["1.0"]
    assert requested_ref(applied, "medre-adapter-meshcore") == meshcore_commit
    assert versions(env, tmp_path, ["medre-adapter-meshcore"]) == ["3.0"]
    assert versions(env, tmp_path, [SDK]) == ["1.0"]
    state = json.loads(overlay.overlay_state_path().read_text())
    assert state["restore"][0].endswith("/medre@main")

    # Idempotence: the same file applies as a planner no-op.
    again = overlay.plan_overlay_apply(installation(tmp_path, uv), catalog)
    assert again.command == ()

    # Restore returns the receipt to the original branch-tracking request.
    restore = overlay.plan_overlay_restore(installation(tmp_path, uv))
    run(list(restore.command), env=env)
    overlay.save_overlay_state(restore.state)
    sync_tool_metadata(monkeypatch, env, tmp_path)
    restored = installation(tmp_path, uv).receipt
    for name in FIRST_PARTY:
        assert requested_ref(restored, name) == "main"
    assert SDK not in receipt_names(restored)
    # Back on main means the advanced branch tips: 3.0 for meshcore.
    assert versions(env, tmp_path, list(FIRST_PARTY)) == ["2.0", "2.0", "2.0", "3.0"]
    assert overlay.load_overlay_state()["restore"] is None
    with pytest.raises(overlay.ToolManagementError, match="No overlay restore point"):
        overlay.plan_overlay_restore(installation(tmp_path, uv))


def test_second_overlay_file_keeps_the_original_restore_point(
    tmp_path, repos, monkeypatch
):
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The overlay contract requires uv and git")
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "home"))
    env = scratch_env(tmp_path)
    install(repos, env, uv)
    sync_tool_metadata(monkeypatch, env, tmp_path)
    original_commits = commits(repos)
    first = advance(repos, "medre-adapter-meshcore", "2.0")
    plan = overlay.plan_overlay_apply(
        installation(tmp_path, uv),
        overlay_catalog(tmp_path, repos, first, original_commits[SDK]),
    )
    assert plan.state is not None
    assert plan.pre_state is not None
    overlay.save_overlay_state(plan.pre_state)
    run(list(plan.command), env=env)
    overlay.save_overlay_state(plan.state)
    sync_tool_metadata(monkeypatch, env, tmp_path)
    state_path = overlay.overlay_state_path()
    recorded = json.loads(state_path.read_text())["restore"]
    assert recorded[0].endswith("/medre@main")

    second = advance(repos, "medre-adapter-meshcore", "3.0")
    plan = overlay.plan_overlay_apply(
        installation(tmp_path, uv),
        overlay_catalog(tmp_path, repos, second, original_commits[SDK]),
    )
    assert plan.state is not None
    assert plan.pre_state is not None
    overlay.save_overlay_state(plan.pre_state)
    run(list(plan.command), env=env)
    overlay.save_overlay_state(plan.state)
    sync_tool_metadata(monkeypatch, env, tmp_path)
    assert json.loads(state_path.read_text())["restore"] == recorded
    receipt = installation(tmp_path, uv).receipt
    assert requested_ref(receipt, "medre-adapter-meshcore") == second

    restore = overlay.plan_overlay_restore(installation(tmp_path, uv))
    run(list(restore.command), env=env)
    overlay.save_overlay_state(restore.state)
    receipt = installation(tmp_path, uv).receipt
    for name in FIRST_PARTY:
        assert requested_ref(receipt, name) == "main"
    assert SDK not in receipt_names(receipt)
    assert overlay.load_overlay_state()["restore"] is None


def test_capture_round_trips_through_real_uv(tmp_path, repos, monkeypatch):
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The overlay contract requires uv and git")
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "home"))
    env = scratch_env(tmp_path)
    install(repos, env, uv)
    sync_tool_metadata(monkeypatch, env, tmp_path)
    pins = installed_commits(env, tmp_path)
    target, document = overlay.capture_catalog(
        installation(tmp_path, uv).requirements(),
    )
    assert document["core"].endswith("@" + pins["medre"])
    assert not any(value.endswith("@main") for value in document["adapters"].values())
    for alias, name in (
        ("matrix", "medre-adapter-matrix"),
        ("meshtastic", "medre-adapter-meshtastic"),
        ("meshcore", "medre-adapter-meshcore"),
    ):
        assert document["adapters"][alias].endswith("@" + pins[name])
    # Applying the captured catalog back is a planner no-op.
    loaded = load_source_catalog(target, defaults={})
    assert overlay.plan_overlay_apply(installation(tmp_path, uv), loaded).command == ()

    # After an overlay moves a package, capture records the new installed commit.
    moved = advance(repos, "medre-adapter-meshcore", "2.0")
    plan = overlay.plan_overlay_apply(
        installation(tmp_path, uv),
        overlay_catalog(tmp_path, repos, moved, commits(repos)[SDK]),
    )
    run(list(plan.command), env=env)
    sync_tool_metadata(monkeypatch, env, tmp_path)
    target, document = overlay.capture_catalog(
        installation(tmp_path, uv).requirements(),
    )
    assert document["adapters"]["meshcore"].endswith("@" + moved)
    assert document["adapters"]["meshcore-sdk"].endswith("@" + commits(repos)[SDK])
    reloaded = load_source_catalog(target, defaults={})
    assert (
        overlay.plan_overlay_apply(installation(tmp_path, uv), reloaded).command == ()
    )


@pytest.mark.parametrize("start", ["main", "overlay"])
def test_state_transition_matrix_with_real_uv(tmp_path, start, monkeypatch):
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The state transition contract requires uv and git")
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "home"))
    repos = tmp_path / "repos"
    repos.mkdir()
    for name in FIRST_PARTY:
        repository(repos, name, "1.0")
    repository(repos, SDK, "1.0")
    wheelhouse = tmp_path / "wheels"
    build_wheels(repos, FIRST_PARTY, wheelhouse)
    serve_index(build_simple_index(wheelhouse))
    # The built-in main sources are patched to the local repositories so the
    # whole-environment switch stays hermetic.
    monkeypatch.setattr(
        overlay,
        "_GIT_BY_NAME",
        {name: git_requirement(repos, name) for name in FIRST_PARTY[1:]},
    )
    monkeypatch.setattr(overlay, "GIT_CORE_SOURCE", git_requirement(repos, "medre"))
    env = scratch_env(tmp_path)
    install(repos, env, uv)
    commits0 = commits(repos)
    meshcore_tip = advance(repos, "medre-adapter-meshcore", "2.0")
    catalog = overlay_catalog(tmp_path, repos, meshcore_tip, commits0[SDK])
    # The baseline is the pre-overlay request; the SDK belongs to the overlay.
    baseline_names = receipt_names(installation(tmp_path, uv).receipt)
    if start == "overlay":
        sync_tool_metadata(monkeypatch, env, tmp_path)
        plan = overlay.plan_overlay_apply(installation(tmp_path, uv), catalog)
        assert plan.state is not None
        assert plan.pre_state is not None
        overlay.save_overlay_state(plan.pre_state)
        run(list(plan.command), env=env)
        overlay.save_overlay_state(plan.state)
        sync_tool_metadata(monkeypatch, env, tmp_path)
    tips = {**commits0, "medre-adapter-meshcore": meshcore_tip}
    state_path = overlay.overlay_state_path()
    recorded = None

    def run_state(command_name):
        """Run one planner command; pypi needs the local index env for uv."""
        nonlocal recorded
        sync_tool_metadata(monkeypatch, env, tmp_path)
        if command_name == "overlay":
            plan = overlay.plan_overlay_apply(installation(tmp_path, uv), catalog)
        elif command_name == "restore":
            plan = overlay.plan_overlay_restore(installation(tmp_path, uv))
        else:
            plan = overlay.plan_state_switch(
                installation(tmp_path, uv), target=command_name
            )
        if plan.command:
            run_env = env
            if command_name == "pypi":
                # Bare index requests resolve from the local simple index.
                run_env = {**env, "UV_DEFAULT_INDEX": INDEX_URL[0]}
            run(list(plan.command), env=run_env)
            if plan.state is not None:
                overlay.save_overlay_state(plan.state)
        sync_tool_metadata(monkeypatch, env, tmp_path)
        if command_name == "overlay" and state_path.exists():
            recorded = json.loads(state_path.read_text())["restore"]
        return plan

    # overlay: named packages move, unnamed freeze, the SDK is added.
    run_state("overlay")
    receipt = installation(tmp_path, uv).receipt
    assert receipt_names(receipt) == baseline_names | {SDK}
    assert requested_ref(receipt, "medre-adapter-meshcore") == meshcore_tip
    for name in FIRST_PARTY[:3]:
        assert requested_ref(receipt, name) == tips[name]
    assert recorded is not None and recorded[0].endswith("/medre@main")
    # overlay again: same planner result, original restore point intact.
    original_restore = list(recorded)
    run_state("overlay")
    assert json.loads(state_path.read_text())["restore"] == original_restore

    # restore: back to the pre-overlay request; a second restore refuses.
    run_state("restore")
    receipt = installation(tmp_path, uv).receipt
    assert receipt_names(receipt) == baseline_names
    assert overlay.load_overlay_state()["restore"] is None
    before = installation(tmp_path, uv).receipt["requirements"]
    with pytest.raises(overlay.ToolManagementError, match="No overlay restore point"):
        run_state("restore")
    assert installation(tmp_path, uv).receipt["requirements"] == before

    # A second main follows the branch even when its package version is unchanged.
    run_state("main")
    receipt = installation(tmp_path, uv).receipt
    assert receipt_names(receipt) == baseline_names
    for name in FIRST_PARTY:
        assert requested_ref(receipt, name) == "main"
    assert overlay.load_overlay_state()["restore"] is None
    repository(
        repos,
        "medre-adapter-meshcore",
        "2.0",
        extra_files={"medre_adapter_meshcore.py": "def main(): return 'refreshed'\n"},
    )
    run_state("main")
    assert installed_commits(env, tmp_path)[
        "medre-adapter-meshcore"
    ] == meshcore_tip_of(repos)

    # overlay once more, then pypi: a whole-state switch removes the overlay
    # in the same request. This run is last because a custom index lands in
    # the receipt options that later scoped replays must refuse.
    run_state("overlay")
    assert state_path.exists()
    plan = run_state("pypi")
    assert plan.clear_state is True
    receipt = installation(tmp_path, uv).receipt
    assert receipt_names(receipt) == baseline_names
    assert all("git" not in raw for raw in receipt["requirements"])
    assert overlay.load_overlay_state()["restore"] is None


def test_pypi_state_installs_real_index_packages_and_refuses_overlay_tools(
    tmp_path, monkeypatch
):
    """A custom index lands in the receipt options; uv direct mgmt applies.

    Default-index (PyPI) installs record no options and accept every overlay
    command; this local index exercises the same bare-name receipts while the
    options refusal pins the documented custom-settings boundary.
    """
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The state transition contract requires uv and git")
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path / "home"))
    repos = tmp_path / "repos"
    repos.mkdir()
    for name in FIRST_PARTY:
        repository(repos, name, "1.0")
    wheelhouse = tmp_path / "wheels"
    build_wheels(repos, FIRST_PARTY, wheelhouse)
    server = serve_index(build_simple_index(wheelhouse))
    try:
        env = {**scratch_env(tmp_path), "UV_DEFAULT_INDEX": INDEX_URL[0]}
        run(
            [
                uv,
                "tool",
                "install",
                "--python",
                sys.executable,
                "--with",
                "medre-adapter-matrix",
                "--with",
                "medre-adapter-meshtastic",
                "--with",
                "medre-adapter-meshcore",
                "medre",
            ],
            env=env,
        )
        receipt = installation(tmp_path, uv).receipt
        assert receipt_names(receipt) == set(FIRST_PARTY)
        assert all("git" not in raw for raw in receipt["requirements"])
        assert receipt.get("options")
        sync_tool_metadata(monkeypatch, env, tmp_path)
        with pytest.raises(ToolManagementError, match="custom uv settings"):
            overlay.plan_state_switch(installation(tmp_path, uv), target="main")
        with pytest.raises(ToolManagementError, match="custom uv settings"):
            overlay.plan_overlay_restore(installation(tmp_path, uv))
    finally:
        server.shutdown()
        server.server_close()


def test_dropped_overlay_dependency_rebuilds_from_the_remaining_request(
    tmp_path, monkeypatch
):
    """A dropped overlay package that stays a dependency is rebuilt.

    The adapter depends on the SDK distribution; the overlay adds the SDK
    from a fork commit at the same version, and restoring — or moving to
    pypi or main — drops that explicit request. uv keeps satisfying the
    adapter's dependency with the installed fork build, so the dropped
    distribution is rebuilt from the resolution the remaining request
    produces: the committed build after restore, and the index build after
    pypi and main.
    """
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("The overlay contract requires uv and git")
    repos = tmp_path / f"repos-{uuid4().hex[:8]}"
    repos.mkdir()
    for name in ("medre", "medre-adapter-matrix", "medre-adapter-meshtastic"):
        repository(repos, name, "1.0")
    repository(repos, SDK, "1.0")
    sdk_base = run(["git", "rev-parse", "HEAD"], cwd=repos / SDK).strip()
    wheelhouse = tmp_path / "wheels"
    build_wheels(repos, (SDK,), wheelhouse)
    dependency = f"meshcore-sdk @ git+{(repos / SDK).as_uri()}@{sdk_base}"
    repository(repos, "medre-adapter-meshcore", "1.0", dependencies=(dependency,))
    base_meshcore = run(
        ["git", "rev-parse", "HEAD"], cwd=repos / "medre-adapter-meshcore"
    ).strip()
    repository(
        repos, "medre-adapter-meshcore", "2.0", dependencies=("meshcore-sdk>=1.0",)
    )
    repository(repos, SDK, "1.0", extra_files={"fork_marker.py": "built = 'fork'\n"})
    sdk_fork = run(["git", "rev-parse", "HEAD"], cwd=repos / SDK).strip()
    repository(repos, SDK, "2.0")
    build_wheels(repos, (*FIRST_PARTY, SDK), wheelhouse)
    serve_index(build_simple_index(wheelhouse))
    catalog = overlay_catalog(tmp_path, repos, meshcore_tip_of(repos), sdk_fork)

    def install_base():
        """A tester-shaped install: four moving branches, no explicit SDK."""
        env = scratch_env(tmp_path)
        pinned_meshcore = (
            f"medre-adapter-meshcore @ git+{(repos / 'medre-adapter-meshcore').as_uri()}"
            f"@{base_meshcore}"
        )
        command = [uv, "tool", "install", "--force", "--python", sys.executable]
        for name in FIRST_PARTY[1:3]:
            command.extend(["--with", git_requirement(repos, name)])
        command.extend(["--with", pinned_meshcore])
        command.append(git_requirement(repos, "medre"))
        run(command, env=env)
        return env

    def sdk_commit():
        env = scratch_env(tmp_path)
        python = venv_python(tmp_path / "tools/medre")
        raw = run(
            [
                str(python),
                "-c",
                "import json;from importlib.metadata import distribution;"
                "du = distribution('meshcore-sdk').read_text('direct_url.json');"
                "print(json.dumps({'version': distribution('meshcore-sdk').version,"
                " 'commit': None if du is None else json.loads(du).get('vcs_info', {}).get('commit_id'),"
                " 'url': None if du is None else json.loads(du).get('url')}))",
            ],
            env=env,
        )
        return json.loads(raw)

    def apply_overlay(env):
        sync_tool_metadata(monkeypatch, env, tmp_path, names=(*FIRST_PARTY, SDK))
        plan = overlay.plan_overlay_apply(installation(tmp_path, uv), catalog)
        assert plan.state is not None
        assert plan.pre_state is not None
        overlay.save_overlay_state(plan.pre_state)
        run(list(plan.command), env=env)
        overlay.save_overlay_state(plan.state)
        sync_tool_metadata(monkeypatch, env, tmp_path, names=(*FIRST_PARTY, SDK))
        record = overlay.peek_overlay_state()
        assert record is not None
        assert record["added"] == [f"{SDK} @ git+{(repos / SDK).as_uri()}@{sdk_fork}"]
        assert sdk_commit()["commit"] == sdk_fork

    # restore: the adapter's own dependency pins the dropped SDK to the
    # committed build a clean install of the restored request resolves.
    env = install_base()
    apply_overlay(env)
    restore = overlay.plan_overlay_restore(installation(tmp_path, uv))
    run(list(restore.command), env=env)
    overlay.save_overlay_state(restore.state)
    assert sdk_commit()["commit"] == sdk_base
    assert sdk_commit()["url"] == f"{(repos / SDK).as_uri()}"
    record = overlay.peek_overlay_state()
    assert record is not None
    assert record["restore"] is None
    assert record["added"] == [f"{SDK} @ git+{(repos / SDK).as_uri()}@{sdk_fork}"]

    # pypi from the overlay state: the dropped SDK lands on the index build.
    env = install_base()
    apply_overlay(env)
    switch = overlay.plan_state_switch(installation(tmp_path, uv), target="pypi")
    assert switch.state is not None
    assert "meshcore-sdk" not in " ".join(switch.state["request"])
    run(list(switch.command), env={**env, "UV_DEFAULT_INDEX": INDEX_URL[0]})
    overlay.save_overlay_state(switch.state)
    installed = sdk_commit()
    assert installed == {"commit": None, "url": None, "version": "2.0"}

    # main from the overlay state: the adapter dependency resolves the SDK
    # from the index again, replacing the fork build.
    env = install_base()
    apply_overlay(env)
    monkeypatch.setattr(
        overlay,
        "_GIT_BY_NAME",
        {name: git_requirement(repos, name) for name in FIRST_PARTY[1:]},
    )
    monkeypatch.setattr(overlay, "GIT_CORE_SOURCE", git_requirement(repos, "medre"))
    switched = overlay.plan_state_switch(installation(tmp_path, uv), target="main")
    run(list(switched.command), env={**env, "UV_DEFAULT_INDEX": INDEX_URL[0]})
    overlay.save_overlay_state(switched.state)
    assert sdk_commit() == {"commit": None, "url": None, "version": "2.0"}


def test_main_switch_recovers_from_a_retained_sdk_pin(
    tmp_path, repos, monkeypatch, capsys
):
    from medre.cli.main import main

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("The installer contract requires uv")
    if sys.platform == "win32":
        pytest.skip("The running Windows tool supports source-switch previews only")
    adapter = "medre-adapter-meshcore"
    sdk_pin = f"{SDK} @ git+{(repos / SDK).as_uri()}@{commits(repos)[SDK]}"
    wheelhouse = tmp_path / "wheels"
    repository(repos, SDK, "2.0")
    build_wheels(repos, [SDK], wheelhouse)
    env = scratch_env(tmp_path)
    run(
        [
            uv,
            "tool",
            "install",
            "--python",
            sys.executable,
            "--with",
            git_requirement(repos, adapter),
            "--with",
            sdk_pin,
            git_requirement(repos, "medre"),
        ],
        env=env,
    )
    repository(repos, adapter, "2.0", dependencies=(f"{SDK}==2.0",))
    monkeypatch.setattr(overlay, "GIT_CORE_SOURCE", git_requirement(repos, "medre"))
    monkeypatch.setattr(
        overlay, "_GIT_BY_NAME", {adapter: git_requirement(repos, adapter)}
    )
    before = installation(tmp_path, uv).requirements()
    monkeypatch.setattr(ToolInstallation, "inspect", lambda: installation(tmp_path, uv))
    monkeypatch.setattr(overlay, "source_state_lock", nullcontext)
    real_run = subprocess.run

    def installer(command, **kwargs):
        if command[0] == uv:
            kwargs["env"] = env
            # Both the resolver probe and the tool install must use only
            # the synthetic wheelhouse and the local Git repositories.
            if tuple(command[1:3]) in (("pip", "install"), ("tool", "install")):
                command = [*command, "--no-index", "--find-links", str(wheelhouse)]
        kwargs.setdefault("timeout", 60)
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", installer)
    with pytest.raises(SystemExit) as failure:
        main(["sources", "main"])
    assert failure.value.code != 0
    assert "No packages or source-state record changed" in capsys.readouterr().err
    assert not overlay.overlay_state_path().exists()
    assert installation(tmp_path, uv).requirements() == before
    assert installed_sdk(tmp_path, env)["url"] is not None

    main(["sources", "main", "--drop-requirement", SDK])
    assert SDK not in receipt_names(installation(tmp_path, uv).receipt)
    assert installed_sdk(tmp_path, env) == {"version": "2.0", "url": None}
    assert not overlay.load_overlay_state().get("pending")


def test_inactive_git_receipt_survives_capture_and_overlay(
    tmp_path, repos, monkeypatch
):
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("The installer contract requires uv")
    env = scratch_env(tmp_path)
    platform = "linux" if sys.platform == "win32" else "win32"
    marked = git_requirement(repos, SDK) + f' ; sys_platform == "{platform}"'
    run(
        [
            uv,
            "tool",
            "install",
            "--python",
            sys.executable,
            "--with",
            marked,
            git_requirement(repos, "medre"),
        ],
        env=env,
    )
    driver = installation(tmp_path, uv)
    requirements = driver.requirements()
    sync_tool_metadata(monkeypatch, env, tmp_path)
    inactive = [raw for raw in requirements if overlay.package_name(raw) == SDK]
    # uv may discard an inactive requirement from its receipt. If retained,
    # no installed metadata can be required for it on this platform.
    if not inactive:
        pytest.skip("This uv version omits inactive entries from tool receipts")
    assert not overlay._active_requirement(inactive[0])
    assert overlay._installed_direct_record(SDK) is None
    _, document = overlay.capture_catalog(requirements, tmp_path / "inactive.yaml")
    assert inactive[0] in document["adapters"].values()
    plan = overlay.plan_overlay_apply(
        driver, load_source_catalog(tmp_path / "inactive.yaml", defaults={})
    )
    assert not plan.command
    moved = overlay.plan_overlay_apply(
        driver,
        overlay.SourceCatalog(
            None, {"matrix": git_requirement(repos, "medre-adapter-matrix")}
        ),
    )
    assert inactive[0] in moved.state["request"]
    run(list(moved.command), env=env)
    assert any(
        overlay.package_name(raw) == SDK
        for raw in installation(tmp_path, uv).requirements()
    )
