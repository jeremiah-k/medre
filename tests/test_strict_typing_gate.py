"""The strict audit must not silently fall back to default mypy settings."""

import json
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest

from scripts import check_strict_typing as gate


@pytest.mark.parametrize(
    "contents",
    [None, "not toml", "[tool.other]\n", "[tool.mypy]\nstrict = false\n"],
)
def test_missing_or_invalid_configuration_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, contents: str | None
) -> None:
    repo = tmp_path / "medre"
    repo.mkdir()
    if contents is not None:
        (repo / "pyproject.toml").write_text(contents, encoding="utf-8")
    monkeypatch.setattr(gate, "_READY", {"medre": ("src/medre",)})
    run = Mock()
    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.main(["--workspace", str(tmp_path)]) == 1
    run.assert_not_called()


@pytest.mark.parametrize("returncode", [0, 1])
def test_explicit_configuration_and_child_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    repo = tmp_path / "medre"
    repo.mkdir()
    config = repo / "pyproject.toml"
    config.write_text("[tool.mypy]\nstrict = true\n", encoding="utf-8")
    monkeypatch.setattr(gate, "_READY", {"medre": ("src/medre",)})
    run = Mock(return_value=CompletedProcess([], returncode))
    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.main(["--workspace", str(tmp_path), "--all"]) == returncode
    args = run.call_args.args[0]
    assert args[args.index("--config-file") + 1] == str(config)
    assert run.call_args.kwargs["cwd"] == repo


def test_manifest_pins_read_the_compatibility_manifest(tmp_path: Path) -> None:
    path = tmp_path / "adapter-compatibility.json"
    path.write_text(
        json.dumps(
            [
                {
                    "transport": "matrix",
                    "repository": "jeremiah-k/medre-adapter-matrix",
                    "ref": "a" * 40,
                    "distribution": "medre-adapter-matrix",
                },
            ]
        ),
        encoding="utf-8",
    )
    assert gate._manifest_pins(path) == [
        {
            "repository": "jeremiah-k/medre-adapter-matrix",
            "ref": "a" * 40,
            "distribution": "medre-adapter-matrix",
        }
    ]


@pytest.mark.parametrize(
    "entries",
    [
        {},
        ["not an object"],
        [{"repository": "o/r", "ref": "a" * 40}],
        [{"repository": "o/r", "ref": "a" * 40, "distribution": ""}],
        [{"repository": "o/r", "ref": "main", "distribution": "medre-adapter-x"}],
        [{"repository": "o/r", "ref": "a" * 39, "distribution": "medre-adapter-x"}],
        [{"repository": "o/r", "ref": "a" * 40, "distribution": "../escape"}],
        [{"repository": "o/r", "ref": "a" * 40, "distribution": "medre/adapter"}],
    ],
)
def test_invalid_manifest_entries_fail_closed(tmp_path: Path, entries: object) -> None:
    path = tmp_path / "adapter-compatibility.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    with pytest.raises(ValueError):
        gate._manifest_pins(path)


def test_manifest_pins_accept_sha256_commit_refs(tmp_path: Path) -> None:
    path = tmp_path / "adapter-compatibility.json"
    path.write_text(
        json.dumps(
            [
                {
                    "repository": "o/r",
                    "ref": "b" * 64,
                    "distribution": "medre-adapter-x",
                }
            ]
        ),
        encoding="utf-8",
    )
    assert gate._manifest_pins(path) == [
        {"repository": "o/r", "ref": "b" * 64, "distribution": "medre-adapter-x"}
    ]


def test_pin_fetch_url_reuses_the_core_remote_shape() -> None:
    assert (
        gate._pin_fetch_url(
            "jeremiah-k/medre-adapter-matrix", "git@github.com:jeremiah-k/medre.git"
        )
        == "git@github.com:jeremiah-k/medre-adapter-matrix.git"
    )
    assert (
        gate._pin_fetch_url(
            "jeremiah-k/medre-adapter-matrix", "https://github.com/jeremiah-k/medre.git"
        )
        == "https://github.com/jeremiah-k/medre-adapter-matrix.git"
    )
    with pytest.raises(ValueError):
        gate._pin_fetch_url("jeremiah-k/medre-adapter-matrix", "/srv/medre")


def test_pinned_workspace_fetches_every_manifest_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pins = gate._manifest_pins(gate._MANIFEST_PATH)
    by_distribution = {pin["distribution"]: pin for pin in pins}
    calls: list[tuple[list[str], Path | None]] = []

    def record(arguments: list[str], cwd: Path | None = None) -> str:
        calls.append((arguments, cwd))
        if arguments[:3] == ["remote", "get-url", "origin"]:
            return "git@github.com:jeremiah-k/medre.git\n"
        if arguments[:2] == ["rev-parse", "HEAD"] and cwd is not None:
            pin = by_distribution.get(Path(cwd).name)
            if pin is not None:
                return f"{pin['ref']}\n"
            return "0" * 40 + "\n"
        return ""

    monkeypatch.setattr(gate, "_git", record)
    gate._materialize_pinned_workspace(tmp_path, pins)
    clones = [arguments for arguments, _ in calls if arguments[0] == "clone"]
    assert clones == [
        ["clone", "--quiet", str(gate._CORE_ROOT), str(tmp_path / "medre")]
    ]
    fetches = [(arguments, cwd) for arguments, cwd in calls if arguments[0] == "fetch"]
    assert len(fetches) == len(pins)
    for arguments, cwd in fetches:
        pin = by_distribution[Path(cwd).name]
        assert arguments == ["fetch", "--depth", "1", "--quiet", "origin", pin["ref"]]
    checkouts = [arguments for arguments, _ in calls if arguments[0] == "checkout"]
    assert checkouts == [["checkout", "--detach", "--quiet", "FETCH_HEAD"]] * len(pins)
    heads = [
        (arguments, cwd) for arguments, cwd in calls if arguments[0] == "rev-parse"
    ]
    assert len(heads) == len(pins) + 2
    printed = capsys.readouterr().out
    assert f"medre: {gate._CORE_ROOT} at {'0' * 40}\n" in printed
    for distribution, pin in by_distribution.items():
        assert f"{distribution}: {pin['repository']} at {pin['ref']}\n" in printed
    remotes = {
        Path(cwd).name: arguments
        for arguments, cwd in calls
        if arguments[0] == "remote"
    }
    for distribution, pin in by_distribution.items():
        assert remotes[distribution][3] == f"git@github.com:{pin['repository']}.git"
    assert not any("push" in arguments for arguments, _ in calls)


def test_pinned_workspace_verifies_the_fetched_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pins = [
        {
            "repository": "jeremiah-k/medre-adapter-matrix",
            "ref": "a" * 40,
            "distribution": "medre-adapter-matrix",
        }
    ]

    def drifted(arguments: list[str], cwd: Path | None = None) -> str:
        if arguments[:3] == ["remote", "get-url", "origin"]:
            return "git@github.com:jeremiah-k/medre.git\n"
        if arguments[:2] == ["rev-parse", "HEAD"]:
            return "b" * 40
        return ""

    monkeypatch.setattr(gate, "_git", drifted)
    with pytest.raises(RuntimeError, match="is not the pinned commit"):
        gate._materialize_pinned_workspace(tmp_path, pins)


def test_pinned_workspace_verifies_the_core_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def drifted_core(arguments: list[str], cwd: Path | None = None) -> str:
        if arguments[:3] == ["remote", "get-url", "origin"]:
            return "git@github.com:jeremiah-k/medre.git\n"
        if arguments[:2] == ["rev-parse", "HEAD"] and cwd == gate._CORE_ROOT:
            return "a" * 40
        return "b" * 40

    monkeypatch.setattr(gate, "_git", drifted_core)
    with pytest.raises(RuntimeError, match="is not the running checkout"):
        gate._materialize_pinned_workspace(tmp_path, [])


def test_manifest_mode_builds_a_fresh_workspace_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    materialize = Mock()
    monkeypatch.setattr(gate, "_materialize_pinned_workspace", materialize)
    monkeypatch.setattr(gate.tempfile, "mkdtemp", lambda prefix: str(tmp_path))
    monkeypatch.setattr(gate, "_READY", {})
    assert gate.main(["--manifest"]) == 0
    materialize.assert_called_once_with(
        tmp_path, gate._manifest_pins(gate._MANIFEST_PATH)
    )


def test_manifest_mode_rejects_a_populated_build_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "medre-adapter-matrix").mkdir()
    materialize = Mock()
    monkeypatch.setattr(gate, "_materialize_pinned_workspace", materialize)
    assert gate.main(["--manifest", "--workspace", str(tmp_path)]) == 1
    materialize.assert_not_called()


def test_manifest_mode_rejects_a_workspace_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    build_root = tmp_path / "build-root"
    build_root.write_text("not a directory", encoding="utf-8")
    materialize = Mock()
    monkeypatch.setattr(gate, "_materialize_pinned_workspace", materialize)
    assert gate.main(["--manifest", "--workspace", str(build_root)]) == 1
    assert "pinned workspace must be a directory" in capsys.readouterr().err
    materialize.assert_not_called()


def test_manifest_mode_reports_a_failed_workspace_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    materialize = Mock(side_effect=RuntimeError("git fetch failed: unknown ref"))
    monkeypatch.setattr(gate, "_materialize_pinned_workspace", materialize)
    assert gate.main(["--manifest", "--workspace", str(tmp_path)]) == 1
    assert "pinned workspace build failed" in capsys.readouterr().err
