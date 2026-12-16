"""The strict audit must not silently fall back to default mypy settings."""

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
