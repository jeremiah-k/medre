"""The family version guard pins adapter levels to core's announced level."""

import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci/check_family_versions.py"
_SPEC = importlib.util.spec_from_file_location("ci_check_family_versions", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
guard = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = guard
_SPEC.loader.exec_module(guard)


def _entry(transport: str, ref: str, **overrides: object) -> dict:
    return {
        "transport": transport,
        "repository": f"jeremiah-k/medre-adapter-{transport}",
        "ref": ref,
        "extras": "",
        "local_integration": False,
        **overrides,
    }


def _manifest(tmp_path: Path, entries: list[dict]) -> Path:
    path = tmp_path / "adapter-compatibility.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def _core_pyproject(tmp_path: Path, version: str) -> Path:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        f'[project]\nname = "medre"\nversion = "{version}"\n', encoding="utf-8"
    )
    return path


def _marker_file(
    tmp_path: Path,
    *,
    level: object = "0.4",
    authorized_by: object = "jeremiah-k",
    date: object = "2026-12-19",
) -> Path:
    path = tmp_path / "family-train-marker.json"
    path.write_text(
        json.dumps(
            {
                "authorized_level": level,
                "authorized_by": authorized_by,
                "date": date,
            }
        ),
        encoding="utf-8",
    )
    return path


def _contents_payload(version: str) -> str:
    """GitHub contents-API body for an adapter pyproject at a pinned commit."""
    encoded = base64.b64encode(
        f'[project]\nname = "adapter"\nversion = "{version}"\n'.encode("utf-8")
    ).decode("ascii")
    wrapped = "\n".join(
        encoded[start : start + 60] for start in range(0, len(encoded), 60)
    )
    return json.dumps({"encoding": "base64", "content": wrapped})


def _pin_gh(
    monkeypatch: pytest.MonkeyPatch, versions: dict[tuple[str, str], str]
) -> list[str]:
    """Serve pinned pyproject versions without any network or caching."""
    calls: list[str] = []

    def fake_run(args: list[str], **kwargs: object) -> SimpleNamespace:
        endpoint = args[2]
        calls.append(endpoint)
        key = (endpoint.split("/")[2], endpoint.rsplit("ref=", 1)[1])
        if key not in versions:
            raise AssertionError(f"unexpected pinned lookup: {endpoint}")
        return SimpleNamespace(stdout=_contents_payload(versions[key]))

    monkeypatch.setattr(guard.subprocess, "run", fake_run)
    return calls


_CURRENT_FAMILY = [
    _entry("matrix", "0" * 40),
    _entry("meshtastic", "1" * 40),
    _entry("meshcore", "2" * 40),
    _entry("lxmf", "3" * 40),
    _entry("xmpp", "4" * 40),
    _entry("chatmail", "5" * 40),
    _entry("simplexchat", "6" * 40),
    _entry("telegram", "7" * 40),
    _entry("discord", "8" * 40),
    _entry("bitchat", "9" * 40),
    _entry("irc", "a" * 40),
]
_CURRENT_VERSIONS = {
    ("medre-adapter-matrix", "0" * 40): "0.3.6",
    ("medre-adapter-meshtastic", "1" * 40): "0.3.8",
    ("medre-adapter-meshcore", "2" * 40): "0.3.3",
    ("medre-adapter-lxmf", "3" * 40): "0.3.2",
    ("medre-adapter-xmpp", "4" * 40): "0.3.4",
    ("medre-adapter-chatmail", "5" * 40): "0.3.9",
    ("medre-adapter-simplexchat", "6" * 40): "0.3.10",
    ("medre-adapter-telegram", "7" * 40): "0.3.5",
    ("medre-adapter-discord", "8" * 40): "0.3.4",
    ("medre-adapter-bitchat", "9" * 40): "0.3.1",
    ("medre-adapter-irc", "a" * 40): "0.3.7",
}


def _resolve_current_family(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list[dict]:
    calls = _pin_gh(monkeypatch, _CURRENT_VERSIONS)
    assert calls == []
    adapters = guard.resolve_adapter_versions(
        guard.read_manifest(_manifest(tmp_path, _CURRENT_FAMILY))
    )
    assert len(calls) == 11
    return adapters


def test_current_family_passes_strict_equality_without_a_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapters = _resolve_current_family(tmp_path, monkeypatch)
    assert guard.family_violations((0, 3), None, adapters) == []


def test_adapter_level_above_core_without_a_marker_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        guard.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=_contents_payload("0.4.0")),
    )
    adapters = guard.resolve_adapter_versions(
        guard.read_manifest(_manifest(tmp_path, [_entry("telegram", "7" * 40)]))
    )
    violations = guard.family_violations((0, 3), None, adapters)
    assert len(violations) == 1
    assert "telegram: version 0.4.0 exceeds the family level 0.3" in violations[0]
    assert "no train marker authorizes a higher level" in violations[0]


def test_live_marker_authorizes_adapters_at_the_train_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions = {
        ("medre-adapter-telegram", "7" * 40): "0.4.0",
        ("medre-adapter-irc", "a" * 40): "0.3.7",
    }
    _pin_gh(monkeypatch, versions)
    adapters = guard.resolve_adapter_versions(
        guard.read_manifest(
            _manifest(tmp_path, [_entry("telegram", "7" * 40), _entry("irc", "a" * 40)])
        )
    )
    marker = guard.read_train_marker(_marker_file(tmp_path))
    assert guard.family_violations((0, 3), marker, adapters) == []


def test_stale_marker_refuses_instead_of_authorizing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapters = _resolve_current_family(tmp_path, monkeypatch)
    reached = guard.read_train_marker(_marker_file(tmp_path, level="0.4"))
    below = guard.read_train_marker(_marker_file(tmp_path, level="0.2"))
    for marker in (reached, below):
        violations = guard.family_violations((0, 4), marker, adapters)
        assert violations, "a marker at or under core's level must refuse"
        assert any("stale train marker" in violation for violation in violations)


def test_adapter_above_the_authorized_train_level_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        guard.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=_contents_payload("0.5.1")),
    )
    adapters = guard.resolve_adapter_versions(
        guard.read_manifest(_manifest(tmp_path, [_entry("telegram", "7" * 40)]))
    )
    marker = guard.read_train_marker(_marker_file(tmp_path, level="0.4"))
    violations = guard.family_violations((0, 3), marker, adapters)
    assert len(violations) == 1
    assert "telegram: version 0.5.1 exceeds the authorized train level 0.4" in (
        violations[0]
    )


def test_adapter_below_core_level_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        guard.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=_contents_payload("0.2.9")),
    )
    adapters = guard.resolve_adapter_versions(
        guard.read_manifest(_manifest(tmp_path, [_entry("telegram", "7" * 40)]))
    )
    violations = guard.family_violations((0, 3), None, adapters)
    assert len(violations) == 1
    assert "telegram: version 0.2.9 is below the family level 0.3" in violations[0]


@pytest.mark.parametrize(
    "payload",
    [
        json.dumps({"encoding": "none", "content": "raw"}),
        json.dumps({"encoding": "base64"}),
        json.dumps({"message": "Not Found"}),
    ],
)
def test_unreadable_pinned_pyproject_payloads_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: str
) -> None:
    monkeypatch.setattr(
        guard.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=payload),
    )
    with pytest.raises(ValueError, match="no readable pyproject.toml"):
        guard.resolve_adapter_versions(
            guard.read_manifest(_manifest(tmp_path, [_entry("telegram", "7" * 40)]))
        )


def test_manifest_moving_refs_refuse_before_any_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        guard.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("network used")),
    )
    with pytest.raises(ValueError, match="full commit SHAs"):
        guard.read_manifest(_manifest(tmp_path, [_entry("telegram", "main")]))


@pytest.mark.parametrize(
    "overrides",
    [
        {"level": "0.4.0"},
        {"level": "next"},
        {"level": 4},
        {"date": "2026-02-30"},
        {"date": "20261219"},
        {"authorized_by": "owner agent"},
        {"authorized_by": ""},
    ],
)
def test_malformed_markers_refuse(tmp_path: Path, overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="train marker"):
        guard.read_train_marker(_marker_file(tmp_path, **overrides))


def test_marker_shape_is_exact(tmp_path: Path) -> None:
    path = tmp_path / "family-train-marker.json"
    path.write_text(
        json.dumps({"authorized_level": "0.4", "authorized_by": "jeremiah-k"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must set exactly"):
        guard.read_train_marker(path)
    extra_field = _marker_file(tmp_path)
    extra_field.write_text(
        json.dumps(
            {
                "authorized_level": "0.4",
                "authorized_by": "jeremiah-k",
                "date": "2026-12-19",
                "note": "extra field",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must set exactly"):
        guard.read_train_marker(extra_field)


def test_absent_marker_reads_as_none(tmp_path: Path) -> None:
    assert guard.read_train_marker(tmp_path / "absent.json") is None


def test_versions_carry_prerelease_and_patch_forms() -> None:
    assert guard.parse_level("0.3.11rc1", what="test") == (0, 3)
    assert guard.parse_level("0.3.11.post1", what="test") == (0, 3)
    assert guard.parse_level("0.4", what="test") == (0, 4)
    with pytest.raises(ValueError, match="not a supported family version"):
        guard.parse_level("v0.4.0", what="test")


def test_main_reports_the_family_and_exits_nonzero_on_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _pin_gh(monkeypatch, _CURRENT_VERSIONS)
    argv = [
        "check_family_versions.py",
        "--pyproject",
        str(_core_pyproject(tmp_path, "0.3.10")),
        "--manifest",
        str(_manifest(tmp_path, _CURRENT_FAMILY)),
        "--marker",
        str(tmp_path / "family-train-marker.json"),
    ]
    monkeypatch.setattr("sys.argv", argv)
    assert guard.main() == 0
    summary = capsys.readouterr().out
    assert "Family level 0.3 (core 0.3.10) covers 11 pinned adapters" in summary
    assert "no train marker; strict family equality" in summary
    assert "telegram: 0.3.5 at 777777777777" in summary

    _pin_gh(monkeypatch, {("medre-adapter-telegram", "7" * 40): "0.4.0"})
    monkeypatch.setattr(
        "sys.argv",
        [
            "check_family_versions.py",
            "--pyproject",
            str(_core_pyproject(tmp_path, "0.3.10")),
            "--manifest",
            str(_manifest(tmp_path, [_entry("telegram", "7" * 40)])),
            "--marker",
            str(tmp_path / "family-train-marker.json"),
        ],
    )
    assert guard.main() == 1
    assert "exceeds the family level 0.3" in capsys.readouterr().err
