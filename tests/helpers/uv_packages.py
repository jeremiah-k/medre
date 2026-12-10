"""Disposable dependency-free Git packages for actual uv tool contracts."""

import json
import os
import shutil
import subprocess
from collections.abc import Collection, Mapping
from pathlib import Path

BACKEND = """import pathlib, tomllib, zipfile

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    project = tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]
    name, version = project["name"].replace("-", "_"), project["version"]
    info = name + "-" + version + ".dist-info"
    module = pathlib.Path(name + ".py")
    metadata = "Metadata-Version: 2.3\\nName: " + project["name"] + "\\nVersion: " + version + "\\n"
    for dependency in project.get("dependencies", []):
        metadata += "Requires-Dist: " + dependency + "\\n"
    for extra in project.get("optional-dependencies", {}):
        metadata += "Provides-Extra: " + extra + "\\n"
    files = {
        module.name: module.read_text() if module.is_file() else "def main(): pass\\n",
        info + "/METADATA": metadata,
        info + "/WHEEL": "Wheel-Version: 1.0\\nGenerator: medre-uv-contract\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
        info + "/entry_points.txt": "[console_scripts]\\nmedre = medre:main\\n" if name == "medre" else "[medre.adapters]\\n" + name + " = " + name + ":main\\n",
    }
    files[info + "/RECORD"] = "".join(path + ",,\\n" for path in files) + info + "/RECORD,,\\n"
    wheel = name + "-" + version + "-py3-none-any.whl"
    with zipfile.ZipFile(pathlib.Path(wheel_directory) / wheel, "w") as archive:
        for path, content in files.items(): archive.writestr(path, content)
    return wheel
"""


def venv_python(prefix: Path) -> Path:
    return prefix / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run(command, *, env=None, cwd=None):
    result = subprocess.run(
        command,
        env=env,
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def repository(
    root: Path,
    name: str,
    version: str,
    dependencies: Collection[str] = (),
    extra_files: Mapping[str, str] | None = None,
    *,
    extras: Collection[str] = (),
    subdirectory: str = "",
) -> str:
    path = root / name
    path.mkdir(exist_ok=True)
    if not (path / ".git").exists():
        run(["git", "init", "-b", "main"], cwd=path)
        run(["git", "config", "user.name", "MEDRE fixture"], cwd=path)
        run(["git", "config", "user.email", "fixture@example.invalid"], cwd=path)
    requirements = ", ".join(json.dumps(dependency) for dependency in dependencies)
    dependency_list = f"dependencies = [{requirements}]\n" if dependencies else ""
    extra_table = (
        (
            "[project.optional-dependencies]\n"
            + "".join(f"{extra} = []\n" for extra in extras)
        )
        if extras
        else ""
    )
    project = path / subdirectory
    project.mkdir(parents=True, exist_ok=True)
    (project / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\n'
        f"{dependency_list}{extra_table}"
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
    )
    (project / "backend.py").write_text(BACKEND)
    for relative, content in (extra_files or {}).items():
        (path / relative).write_text(content)
    run(["git", "add", "."], cwd=path)
    run(
        [
            "git",
            "-c",
            "core.hooksPath=",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            version,
        ],
        cwd=path,
    )
    fragment = f"#subdirectory={subdirectory}" if subdirectory else ""
    return f"{name} @ git+{path.as_uri()}@main{fragment}"


def build_simple_index(wheelhouse):
    """Lay out a PEP 503 simple index beside a flat wheel directory."""
    simple = wheelhouse.parent / "simple"
    links: dict[str, list[str]] = {}
    for wheel in sorted(wheelhouse.glob("*.whl")):
        project = wheel.name.split("-")[0].lower().replace("_", "-")
        directory = simple / project
        directory.mkdir(parents=True, exist_ok=True)
        shutil.copy(wheel, directory / wheel.name)
        links.setdefault(project, []).append(wheel.name)
    for project, wheels in links.items():
        (simple / project / "index.html").write_text(
            "<!DOCTYPE html><html><body>"
            + "".join(f'<a href="{name}">{name}</a>' for name in wheels)
            + "</body></html>"
        )
    return simple
