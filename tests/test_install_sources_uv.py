"""Real uv policy transitions in an isolated disposable tool environment."""

# medre-test-tier: compatibility
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers.uv_packages import repository, run, venv_python


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="running tool self-replacement is unsupported on Windows",
)
def test_track_pin_update_unpin_and_source_switch(tmp_path):
    uv = shutil.which("uv")
    if uv is None or shutil.which("git") is None:
        pytest.skip("Requires uv and Git")
    packages = tmp_path / "repos"
    packages.mkdir()
    core = repository(packages, "medre", "1.0")
    core_sha = run(["git", "rev-parse", "HEAD"], cwd=packages / "medre").strip()
    core = core.rsplit("@", 1)[0] + "@" + core_sha
    name = "medre-adapter-example"
    repo = packages / name
    request = repository(packages, name, "1.0", extras=("feature",))
    run(["git", "branch", "-m", "stable/line"], cwd=repo)
    first = run(["git", "rev-parse", "HEAD"], cwd=repo).strip()
    tracked = request.rsplit("@", 1)[0] + "@stable/line"
    env = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    env.update(
        UV_TOOL_DIR=str(tmp_path / "tools"),
        UV_TOOL_BIN_DIR=str(tmp_path / "bin"),
        UV_CACHE_DIR=str(tmp_path / "cache"),
        UV_PYTHON_DOWNLOADS="never",
        UV_NO_CONFIG="1",
        UV_OFFLINE="1",
        MEDRE_HOME=str(tmp_path / "home"),
        PYTHONPATH=os.pathsep.join(str(Path(p).resolve()) for p in sys.path if p),
    )
    run([uv, "tool", "install", "--python", sys.executable, core], env=env)
    prefix = tmp_path / "tools/medre"
    python = venv_python(prefix)
    catalog = tmp_path / "sources.yaml"
    catalog.write_text(f"adapters:\n  example: {tracked}\n")
    policy = prefix.parent / ".medre.medre-install-sources.json"

    def cli(*args, expected=0):
        proc = subprocess.run(
            [str(python), "-c", "from medre.cli.main import main;main()", *args],
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
        )
        assert proc.returncode == expected, proc.stdout + proc.stderr
        return proc.stdout + proc.stderr

    def record():
        return json.loads(policy.read_text())["sources"][name]

    def installed():
        script = "import importlib.metadata as m,json;d=m.distribution('medre-adapter-example');print(json.dumps({'version':d.version, 'direct':json.loads(d.read_text('direct_url.json') or 'null')}))"
        return json.loads(run([str(python), "-c", script], env=env))

    cli("adapters", "install", "example[feature]", "--sources", str(catalog))
    assert record()["ref"] == "stable/line"
    assert record()["resolved"] == first
    cli("adapters", "pin", name)
    assert record()["ref"] == first and record()["tracking_ref"] == "stable/line"
    repository(packages, name, "2.0", extras=("feature",))
    second = run(["git", "rev-parse", "HEAD"], cwd=repo).strip()
    cli("update")
    assert installed()["direct"]["vcs_info"]["commit_id"] == first
    refused = cli(
        "sources",
        "switch",
        name,
        "--from",
        "git",
        "--git-url",
        repo.as_uri(),
        "--ref",
        second,
        "--allow-refresh",
        expected=2,
    )
    assert "would replace or remove the pin" in refused
    before = policy.read_bytes()
    cli("adapters", "pin", name, "--to", "f" * 40, expected=1)
    assert policy.read_bytes() == before
    assert installed()["direct"]["vcs_info"]["commit_id"] == first
    cli("adapters", "unpin", name)
    assert record()["mode"] == "track" and record()["ref"] == "stable/line"
    assert installed()["direct"]["vcs_info"]["commit_id"] == second
    assert "feature" in (prefix / "uv-receipt.toml").read_text()
    repository(packages, name, "3.0", extras=("feature",))
    third = run(["git", "rev-parse", "HEAD"], cwd=repo).strip()
    cli("update")
    assert record()["resolved"] == third
    assert installed()["version"] == "3.0"

    # A deliberate index switch releases tracked Git policy rather than
    # retaining stale source evidence. Build a dependency-free index wheel
    # from a separate fixture and let actual uv resolve it via find-links.
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    repository(packages, name, "4.0", extras=("feature",))
    run(
        [
            sys.executable,
            "-c",
            f"import backend; backend.build_wheel({str(wheelhouse)!r})",
        ],
        cwd=repo,
    )
    env["UV_FIND_LINKS"] = str(wheelhouse)
    env["UV_NO_INDEX"] = "1"
    cli(
        "sources",
        "switch",
        name,
        "--from",
        "index",
        "--version",
        "4.0",
        "--allow-refresh",
    )
    assert name not in json.loads(policy.read_text())["sources"]
    assert installed()["version"] == "4.0"
    assert installed()["direct"] is None
    assert "feature" in (prefix / "uv-receipt.toml").read_text()
