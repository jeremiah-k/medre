"""Regression tests for the bounded evidence artifacts recorded before tests.

The working-tree diff is the largest evidence artifact MEDRE retains, so the
truncation cap and its explicit marker keep an oversized checkout from filling
the disk. These tests pin the cap and the exclusive evidence contract.
"""

import json
import subprocess
from types import SimpleNamespace

import pytest

from medre.cli.main import main
from medre.dev_environment import (
    EVIDENCE_PATCH_LIMIT,
    DevEnvironment,
    _truncate_evidence,
    _write_evidence,
)
from medre.tool_management import ToolManagementError


@pytest.fixture
def adapter_checkout(tmp_path):
    """A minimal editable adapter checkout with a medre.adapters entry point."""
    path = tmp_path / "adapters" / "matrix"
    path.mkdir(parents=True)
    (path / "pyproject.toml").write_text(
        "[project]\n"
        'name = "medre-adapter-matrix"\n'
        '[project.entry-points."medre.adapters"]\n'
        'matrix = "provider:spec"\n'
    )
    return path


@pytest.fixture
def environment(tmp_path, adapter_checkout):
    """A development environment with the adapter checkout selected as editable."""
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
                    "repository": "owner/matrix",
                    "ref": "a" * 40,
                }
            ]
        )
    )
    args = SimpleNamespace(
        project=str(root),
        profile=None,
        sources=None,
        sdk=None,
        editable=[f"matrix={adapter_checkout}"],
        adapters=[],
    )
    return DevEnvironment.inspect(args)


def test_truncate_evidence_keeps_content_within_the_limit():
    """Content at or below the limit is retained verbatim, without a marker."""
    content = b"diff --git a/a b/a\nindex 0000000..1111111 100644\n"

    assert (
        _truncate_evidence(content, len(content), "adapter-working-tree.patch")
        == content
    )
    assert (
        _truncate_evidence(content, len(content) + 64, "adapter-working-tree.patch")
        == content
    )


def test_truncate_evidence_marks_content_beyond_the_limit():
    """An oversized artifact keeps its head and gains an explicit marker."""
    limit = 4096
    content = b"x" * (limit + 512)

    result = _truncate_evidence(content, limit, "adapter-working-tree.patch")

    assert result[:limit] == content[:limit]
    marker = result[limit:]
    assert marker, "an oversized artifact must carry a truncation marker"
    assert b"adapter-working-tree.patch" in marker
    assert str(len(content)).encode("utf-8") in marker
    assert str(limit).encode("utf-8") in marker
    # The result is bounded by the limit plus a short marker, never unbounded.
    assert len(result) == limit + len(marker)
    assert len(result) <= limit + 512


def test_adapter_evidence_truncates_an_oversized_working_tree_patch(
    environment, tmp_path, monkeypatch
):
    """The recorded patch is capped and marked when the diff exceeds the limit."""
    oversized = b"diff --git a/payload b/payload\n" + b"a" * (
        EVIDENCE_PATCH_LIMIT + 4096
    )

    def git(command, **kwargs):
        if command[3] == "diff":
            kwargs["stdout"].write(oversized)
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=0, stdout=b"small output\n")

    monkeypatch.setattr(subprocess, "run", git)
    evidence = tmp_path / "evidence"
    environment.record_adapter_evidence("matrix", evidence)

    patch = (evidence / "adapter-working-tree.patch").read_bytes()
    assert patch[:EVIDENCE_PATCH_LIMIT] == oversized[:EVIDENCE_PATCH_LIMIT]
    marker = patch[EVIDENCE_PATCH_LIMIT:]
    assert marker, "the truncated patch must carry a truncation marker"
    assert b"adapter-working-tree.patch" in marker
    assert str(len(oversized)).encode("utf-8") in marker
    assert str(EVIDENCE_PATCH_LIMIT).encode("utf-8") in marker
    assert len(patch) <= EVIDENCE_PATCH_LIMIT + 512
    # The other artifacts stay small and verbatim.
    assert (evidence / "adapter-commit.txt").read_bytes() == b"small output\n"
    assert (
        evidence / "adapter-working-tree-status.txt"
    ).read_bytes() == b"small output\n"


def test_adapter_evidence_keeps_a_patch_at_the_limit_verbatim(
    environment, tmp_path, monkeypatch
):
    """A diff exactly at the limit is retained without a marker."""

    def git(command, **kwargs):
        if command[3] == "diff":
            kwargs["stdout"].write(b"b" * EVIDENCE_PATCH_LIMIT)
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=0, stdout=b"small output\n")

    monkeypatch.setattr(subprocess, "run", git)
    evidence = tmp_path / "evidence"
    environment.record_adapter_evidence("matrix", evidence)

    patch = (evidence / "adapter-working-tree.patch").read_bytes()
    assert patch == b"b" * EVIDENCE_PATCH_LIMIT
    assert b"truncated" not in patch


def test_adapter_evidence_refuses_before_writing_any_artifact(
    environment, tmp_path, monkeypatch
):
    """An existing artifact blocks the set before any new file is created."""
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    existing = evidence / "adapter-commit.txt"
    existing.write_bytes(b"previous run\n")

    def git(command, **kwargs):
        if command[3] == "diff":
            kwargs["stdout"].write(b"new diff\n")
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=0, stdout=b"new output\n")

    monkeypatch.setattr(subprocess, "run", git)
    with pytest.raises(ToolManagementError, match="already exists.*new --evidence-dir"):
        environment.record_adapter_evidence("matrix", evidence)

    assert existing.read_bytes() == b"previous run\n"
    assert not (evidence / "adapter-checkout.txt").exists()
    assert not (evidence / "adapter-working-tree.patch").exists()
    assert not (evidence / "adapter-working-tree-status.txt").exists()


def test_adapter_evidence_git_timeout_is_a_management_error(
    environment, tmp_path, monkeypatch
):
    """A timed-out evidence probe fails before pytest starts."""

    def timed_out(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 0))

    monkeypatch.setattr(subprocess, "run", timed_out)
    with pytest.raises(
        ToolManagementError, match="Timed out recording adapter Git state"
    ):
        environment.record_adapter_evidence("matrix", tmp_path / "evidence")


def test_evidence_timeout_exits_124(environment, tmp_path, monkeypatch, capsys):
    """A timed-out evidence probe maps to the development timeout status."""
    environment.python.parent.mkdir(parents=True)
    environment.python.touch()
    evidence = tmp_path / "evidence"

    def timed_out(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 0))

    monkeypatch.setattr(subprocess, "run", timed_out)
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "dev",
                "test",
                "--project",
                str(environment.root),
                "--editable",
                f"matrix={environment.editable['matrix']}",
                "--evidence-dir",
                str(evidence),
                "matrix",
                "--",
                "-q",
            ]
        )
    assert exc.value.code == 124
    assert "timed out" in capsys.readouterr().err
    assert not evidence.exists()


def test_write_evidence_removes_a_partial_set_on_failure(tmp_path):
    """A failure after some files are created leaves no partial evidence set."""
    artifacts = {
        "adapter-checkout.txt": b"path\n",
        "adapter-commit.txt": b"commit\n",
        "adapter-working-tree.patch": b"diff\n",
    }
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    with pytest.raises(KeyError):
        _write_evidence(evidence, artifacts)
    assert list(evidence.iterdir()) == []
