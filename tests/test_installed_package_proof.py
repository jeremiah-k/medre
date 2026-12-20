"""Unit guards for the installed-wheel proof helper."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_installed_package.py"


def _load_proof_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "medre_installed_package_proof", _SCRIPT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_requirement_check_accepts_declared_installed_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proof = _load_proof_module()
    monkeypatch.setattr(proof.importlib.metadata, "version", lambda _name: "84.0.0")

    proof._verify_build_requirements(["setuptools==84.0.0"])


def test_build_requirement_check_rejects_version_drift(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proof = _load_proof_module()
    monkeypatch.setattr(proof.importlib.metadata, "version", lambda _name: "83.0.0")

    with pytest.raises(SystemExit) as exc_info:
        proof._verify_build_requirements(["setuptools==84.0.0"])

    assert exc_info.value.code == 1
    assert (
        "--no-isolation would use the wrong backend tooling" in capsys.readouterr().err
    )


def test_build_requirement_check_rejects_non_exact_requirement(
    capsys: pytest.CaptureFixture[str],
) -> None:
    proof = _load_proof_module()

    with pytest.raises(SystemExit) as exc_info:
        proof._verify_build_requirements(["setuptools>=84"])

    assert exc_info.value.code == 1
    assert "must be an exact pin" in capsys.readouterr().err


def test_source_build_cleanup_removes_stale_setuptools_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof = _load_proof_module()
    monkeypatch.setattr(proof, "_REPO_ROOT", tmp_path)
    (tmp_path / "build" / "lib").mkdir(parents=True)
    (tmp_path / "build" / "lib" / "stale.py").write_text("stale")
    egg_info = tmp_path / "src" / "medre.egg-info"
    egg_info.mkdir(parents=True)
    (egg_info / "SOURCES.txt").write_text("stale")

    proof._clear_source_build_artifacts()

    assert not (tmp_path / "build").exists()
    assert not egg_info.exists()


@pytest.mark.parametrize(
    "project",
    [
        {"name": "medre", "dependencies": "msgspec>=0.21"},
        {
            "name": "medre",
            "dependencies": [],
            "optional-dependencies": {"matrix": "mindroom-nio==9.9.9"},
        },
    ],
)
def test_declared_distributions_reject_non_list_dependency_collections(
    project: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    proof = _load_proof_module()

    with pytest.raises(SystemExit) as exc_info:
        proof._declared_distributions({"project": project})

    assert exc_info.value.code == 1
    assert "must be a list" in capsys.readouterr().err


def test_declared_distributions_reject_entries_without_distribution_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    proof = _load_proof_module()
    data = {
        "project": {
            "name": "medre",
            "dependencies": ["   "],
            "optional-dependencies": {},
        }
    }

    with pytest.raises(SystemExit) as exc_info:
        proof._declared_distributions(data)

    assert exc_info.value.code == 1
    assert "has no distribution name" in capsys.readouterr().err


def test_declared_distributions_are_derived_from_project_metadata() -> None:
    proof = _load_proof_module()
    data = {
        "project": {
            "name": "medre",
            "dependencies": ["msgspec>=0.21", "PyYAML>=6"],
            "optional-dependencies": {
                "matrix": ["mindroom-nio==9.9.9"],
                "meshtastic": ["mtjk==8.8.8", "PyPubSub==7.7.7"],
                "dev": ["pytest>=8"],
            },
        }
    }

    required, forbidden = proof._declared_distributions(data)

    assert required == frozenset({"medre", "msgspec", "pyyaml"})
    assert forbidden == frozenset({"mindroom-nio", "mtjk", "pypubsub"})
    assert "pytest" not in forbidden


@pytest.mark.parametrize(
    "entries",
    [
        {"medre/__init__.py", "medre/config/adapters/extracted.py"},
        set(),
    ],
)
def test_wheel_proof_rejects_stale_or_missing_package_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entries: set[str]
) -> None:
    from zipfile import ZipFile

    proof = _load_proof_module()
    source = tmp_path / "src/medre"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("")
    monkeypatch.setattr(proof, "_REPO_ROOT", tmp_path)
    wheel = tmp_path / "medre-0.1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        for entry in entries:
            archive.writestr(entry, "")
    with pytest.raises(SystemExit):
        proof._resolve_wheel(str(wheel), tmp_path, "0.1.0", [])


@pytest.mark.parametrize("mutation", [None, "missing", "changed", "extra"])
@pytest.mark.parametrize("required", [False, True])
def test_wheel_schema_proof_checks_inventory_and_frozen_bytes(
    tmp_path: Path, mutation: str | None, required: bool
) -> None:
    import hashlib
    import json
    from zipfile import ZipFile

    proof = _load_proof_module()
    wheel = tmp_path / "distribution.whl"
    schema = b'{"type":"object"}'
    root = "medre/_schemas" if required else "medre/adapters/matrix/_schemas"
    with ZipFile(wheel, "w") as archive:
        if mutation != "missing":
            archive.writestr(
                f"{root}/v0.1.0.freeze.json",
                json.dumps(
                    {
                        "schema_files_sha256": {
                            "event.schema.json": hashlib.sha256(schema).hexdigest()
                        }
                    }
                ),
            )
        archive.writestr(
            f"{root}/event.schema.json", b"changed" if mutation == "changed" else schema
        )
        if mutation == "extra":
            archive.writestr(f"{root}/untracked.schema.json", schema)

    if mutation is None or mutation == "missing" and not required:
        proof._verify_wheel_schema_files(wheel, required=required)
    else:
        with pytest.raises(SystemExit):
            proof._verify_wheel_schema_files(wheel, required=required)


def test_proof_subprocess_decodes_invalid_windows_console_bytes(
    tmp_path: Path,
) -> None:
    """Non-UTF-8 console output cannot kill a reader thread or hide a failure."""
    import sys

    proof = _load_proof_module()
    result = proof._run(
        [
            sys.executable,
            "-c",
            "import os; os.write(1, b'\\x97'); os.write(2, b'\\xff')",
        ],
        cwd=tmp_path,
        env=None,
        timeout=10,
        label="mixed-console-encoding",
    )
    assert result.returncode == 0
    assert result.stdout == "\ufffd"
    assert result.stderr == "\ufffd"


def test_proof_subprocess_keeps_nonzero_status_with_invalid_bytes(
    tmp_path: Path,
) -> None:
    import sys

    proof = _load_proof_module()
    result = proof._run(
        [sys.executable, "-c", "import os, sys; os.write(2, b'\\x97'); sys.exit(7)"],
        cwd=tmp_path,
        env=None,
        timeout=10,
        label="mixed-console-encoding",
    )
    assert result.returncode == 7
    assert result.stderr == "\ufffd"


@pytest.mark.parametrize("location", ["medre/elsewhere/_schemas", "other/_schemas"])
def test_core_schema_proof_requires_the_installed_resource_path(
    tmp_path: Path, location: str
) -> None:
    import hashlib
    import json
    from zipfile import ZipFile

    proof = _load_proof_module()
    wheel = tmp_path / "distribution.whl"
    schema = b'{"type":"object"}'
    with ZipFile(wheel, "w") as archive:
        archive.writestr(f"{location}/event.schema.json", schema)
        archive.writestr(
            f"{location}/v0.1.0.freeze.json",
            json.dumps(
                {
                    "schema_files_sha256": {
                        "event.schema.json": hashlib.sha256(schema).hexdigest()
                    }
                }
            ),
        )
    proof._verify_wheel_schema_files(wheel, required=False)
    with pytest.raises(SystemExit):
        proof._verify_wheel_schema_files(wheel, required=True)


def test_unreadable_current_wheel_schema_reports_named_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CRC failures are wheel-schema failures, never uncaught exceptions."""
    from zipfile import ZipFile

    proof = _load_proof_module()
    monkeypatch.setattr(proof, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(proof, "_verify_wheel_schema_files", lambda _: None)
    source = tmp_path / "src/medre/__init__.py"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")
    current = tmp_path / "docs/schemas/current"
    current.mkdir(parents=True)
    for name in (
        "adapter-config.schema.json",
        "routing-config.schema.json",
        "runtime-config.schema.json",
    ):
        (current / name).write_bytes(b'{"marker":"A"}')
    wheel = tmp_path / "medre-test.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("medre/__init__.py", b"")
        for name in (
            "adapter-config.schema.json",
            "routing-config.schema.json",
            "runtime-config.schema.json",
        ):
            archive.writestr(f"medre/_schemas/current/{name}", b'{"marker":"A"}')
    wheel.write_bytes(
        wheel.read_bytes().replace(b'{"marker":"A"}', b'{"marker":"B"}', 1)
    )
    with pytest.raises(SystemExit) as error:
        proof._verify_wheel_package_files(wheel)
    assert error.value.code == 1
    err = capsys.readouterr().err
    assert "wheel schemas" in err
    assert "cannot read packaged current schema adapter-config.schema.json" in err
    assert "BadZipFile" in err
