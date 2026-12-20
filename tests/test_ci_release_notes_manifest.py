"""The release-notes adapter table must equal the compatibility manifest.

The release notes hand-copy the manifest's pins, and hand copies drift
silently while pins advance. The guard in
``scripts/ci/check_release_notes_manifest.py`` runs at release time and
refuses a notes table that names a transport the manifest does not pin,
omits a pinned transport, or carries a commit other than the manifest
``ref``. These tests pin the rule against offline fixtures, including the
deliberately divergent table the guard exists to catch.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts/ci/check_release_notes_manifest.py"
)
_SPEC = importlib.util.spec_from_file_location(
    "ci_check_release_notes_manifest", _SCRIPT
)
assert _SPEC is not None and _SPEC.loader is not None
guard = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = guard
_SPEC.loader.exec_module(guard)

_MATRIX = "a" * 40
_MESHTASTIC = "b" * 40
_SIMPLEXCHAT = "c" * 40
_TELEGRAM = "d" * 40


def _manifest(tmp_path: Path, entries: dict[str, str]) -> Path:
    path = tmp_path / "adapter-compatibility.json"
    path.write_text(
        json.dumps(
            [
                {
                    "transport": transport,
                    "repository": f"jeremiah-k/medre-adapter-{transport}",
                    "ref": ref,
                    "extras": "",
                    "local_integration": False,
                    "distribution": f"medre-adapter-{transport}",
                }
                for transport, ref in entries.items()
            ]
        ),
        encoding="utf-8",
    )
    return path


def _pyproject(tmp_path: Path, version: str) -> Path:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        f'[project]\nname = "medre"\nversion = "{version}"\n', encoding="utf-8"
    )
    return path


def _table(entries: dict[str, str]) -> str:
    rows = "\n".join(
        f"| {transport:<11} | `{ref}` |" for transport, ref in entries.items()
    )
    return (
        "| Transport   | Merged commit                              |\n"
        "| ----------- | ------------------------------------------ |\n"
        f"{rows}\n"
    )


def _notes(tmp_path: Path, entries: dict[str, str], *, version: str = "0.3.11") -> Path:
    path = tmp_path / "docs" / "changes" / f"{version}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"# MEDRE {version} release notes\n\n## Adapter compatibility snapshot\n\n"
        f"{_table(entries)}\n",
        encoding="utf-8",
    )
    return path


def _validate(tmp_path: Path, manifest: dict[str, str], notes: dict[str, str]) -> str:
    return guard.validate_release_notes_manifest(
        _pyproject(tmp_path, "0.3.11"),
        _manifest(tmp_path, manifest),
        _notes(tmp_path, notes),
    )


def test_aligned_table_passes(tmp_path: Path) -> None:
    """A table carrying every manifest ref for its transport passes."""
    manifest = {"matrix": _MATRIX, "meshtastic": _MESHTASTIC}
    assert _validate(tmp_path, manifest, manifest) == "0.3.11"
    assert guard.extract_table_refs(_notes(tmp_path, manifest)) == manifest


def test_header_followed_directly_by_row_fails(tmp_path: Path) -> None:
    """A table without its two-column delimiter row is refused."""
    notes_path = tmp_path / "docs" / "changes" / "0.3.11.md"
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    notes_path.write_text(
        "# MEDRE 0.3.11 release notes\n\n"
        "| Transport | Merged commit |\n"
        f"| matrix | `{_MATRIX}` |\n",
        encoding="utf-8",
    )
    with pytest.raises(
        ValueError, match="must be followed immediately by a two-column delimiter"
    ):
        guard.extract_table_refs(notes_path)


def test_duplicate_delimiter_row_fails(tmp_path: Path) -> None:
    """A second delimiter row inside the table is refused."""
    notes_path = tmp_path / "docs" / "changes" / "0.3.11.md"
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    notes_path.write_text(
        "# MEDRE 0.3.11 release notes\n\n"
        "| Transport | Merged commit |\n"
        "| --- | --- |\n"
        f"| matrix | `{_MATRIX}` |\n"
        "| --- | --- |\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate or misplaced delimiter row"):
        guard.extract_table_refs(notes_path)


def test_divergent_sha_fails(tmp_path: Path) -> None:
    """A notes SHA that diverges from the manifest ref fails, naming both."""
    manifest = {"matrix": _MATRIX, "simplexchat": _SIMPLEXCHAT}
    notes = {"matrix": _MATRIX, "simplexchat": _TELEGRAM}
    with pytest.raises(ValueError, match=f"simplexchat {_TELEGRAM[:8]}") as excinfo:
        _validate(tmp_path, manifest, notes)
    message = str(excinfo.value)
    assert _SIMPLEXCHAT in message
    assert _TELEGRAM in message


def test_missing_transport_row_fails(tmp_path: Path) -> None:
    """A table that omits a pinned transport fails."""
    manifest = {"matrix": _MATRIX, "meshtastic": _MESHTASTIC}
    with pytest.raises(ValueError, match="no table row for meshtastic"):
        _validate(tmp_path, manifest, {"matrix": _MATRIX})


def test_extra_transport_row_fails(tmp_path: Path) -> None:
    """A table row for a transport the manifest does not pin fails."""
    manifest = {"matrix": _MATRIX}
    notes = {"matrix": _MATRIX, "bitchat": _SIMPLEXCHAT}
    with pytest.raises(ValueError, match="names bitchat"):
        _validate(tmp_path, manifest, notes)


def test_duplicate_transport_row_fails(tmp_path: Path) -> None:
    """A transport listed twice in the notes table fails."""
    notes_path = _notes(tmp_path, {"matrix": _MATRIX, "meshtastic": _MESHTASTIC})
    path = notes_path.read_text(encoding="utf-8").replace(
        f"| meshtastic  | `{_MESHTASTIC}` |",
        f"| meshtastic  | `{_MESHTASTIC}` |\n| meshtastic  | `{_MATRIX}` |",
    )
    notes_path.write_text(path, encoding="utf-8")
    with pytest.raises(ValueError, match="lists meshtastic twice"):
        guard.extract_table_refs(notes_path)


def test_malformed_commit_cell_fails(tmp_path: Path) -> None:
    """A row whose commit cell is not a full lowercase SHA fails."""
    notes_path = _notes(tmp_path, {"matrix": _MATRIX})
    path = notes_path.read_text(encoding="utf-8").replace(f"`{_MATRIX}`", "`a465296`")
    notes_path.write_text(path, encoding="utf-8")
    with pytest.raises(ValueError, match="does not carry a full commit SHA"):
        guard.extract_table_refs(notes_path)


def test_missing_table_header_fails(tmp_path: Path) -> None:
    """Notes without the adapter compatibility table fail."""
    manifest_path = _manifest(tmp_path, {"matrix": _MATRIX})
    notes_path = tmp_path / "docs" / "changes" / "0.3.11.md"
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    notes_path.write_text(
        "# MEDRE 0.3.11 release notes\n\nNo table.\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="exactly one adapter compatibility table"):
        guard.validate_release_notes_manifest(
            _pyproject(tmp_path, "0.3.11"), manifest_path, notes_path
        )


def test_missing_notes_file_fails(tmp_path: Path) -> None:
    """A release without the notes file for its package version fails."""
    pyproject_path = _pyproject(tmp_path, "0.3.11")
    manifest_path = _manifest(tmp_path, {"matrix": _MATRIX})
    with pytest.raises(FileNotFoundError):
        guard.validate_release_notes_manifest(
            pyproject_path,
            manifest_path,
            tmp_path / "docs" / "changes" / "0.3.11.md",
        )


def test_malformed_manifest_fails(tmp_path: Path) -> None:
    """A manifest whose pin is not a full commit SHA fails."""
    pyproject_path = _pyproject(tmp_path, "0.3.11")
    manifest_path = _manifest(tmp_path, {"matrix": "short"})
    notes_path = _notes(tmp_path, {"matrix": _MATRIX})
    with pytest.raises(ValueError, match="not a full commit SHA"):
        guard.validate_release_notes_manifest(pyproject_path, manifest_path, notes_path)


def test_notes_path_derives_from_pyproject_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI reads the notes for the package version when --notes is absent."""
    manifest = {"matrix": _MATRIX, "meshtastic": _MESHTASTIC}
    _pyproject(tmp_path, "0.3.11")
    _manifest(tmp_path, manifest)
    _notes(tmp_path, manifest)
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_release_notes_manifest.py",
            "--pyproject",
            str(tmp_path / "pyproject.toml"),
            "--manifest",
            str(tmp_path / "adapter-compatibility.json"),
        ],
    )
    assert guard.main() == 0
    # Compare the exact rendered message with a Path-built spelling: on
    # Windows the printed notes path carries the platform separators.
    expected_notes_path = tmp_path / "docs" / "changes" / "0.3.11.md"
    assert capsys.readouterr().out == (
        f"Release notes {expected_notes_path} match the compatibility manifest "
        "for version '0.3.11'.\n"
    )


def test_main_reports_the_refusal_and_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A divergent table exits nonzero with one ::error:: per mismatch."""
    manifest = {"matrix": _MATRIX, "meshtastic": _MESHTASTIC}
    notes = {"matrix": _MATRIX, "meshtastic": _TELEGRAM}
    _pyproject(tmp_path, "0.3.11")
    _manifest(tmp_path, manifest)
    _notes(tmp_path, notes)
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_release_notes_manifest.py",
            "--pyproject",
            str(tmp_path / "pyproject.toml"),
            "--manifest",
            str(tmp_path / "adapter-compatibility.json"),
            "--notes",
            str(tmp_path / "docs" / "changes" / "0.3.11.md"),
        ],
    )
    assert guard.main() == 1
    err = capsys.readouterr().err
    assert "::error::" in err
    assert f"names meshtastic {_TELEGRAM[:8]}" in err


def test_main_reports_one_error_line_per_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI prefixes each mismatch with its own GitHub error annotation."""
    manifest = {"matrix": _MATRIX, "meshtastic": _MESHTASTIC}
    notes = {"matrix": _TELEGRAM, "bitchat": _SIMPLEXCHAT}
    _pyproject(tmp_path, "0.3.11")
    _manifest(tmp_path, manifest)
    _notes(tmp_path, notes)
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_release_notes_manifest.py",
            "--pyproject",
            str(tmp_path / "pyproject.toml"),
            "--manifest",
            str(tmp_path / "adapter-compatibility.json"),
        ],
    )
    assert guard.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert len(lines) == 3
    assert all(line.startswith("::error::") for line in lines)
    assert f"names matrix {_TELEGRAM[:8]}" in lines[0]
    assert "no table row for meshtastic" in lines[1]
    assert "names bitchat, which the manifest does not pin" in lines[2]
