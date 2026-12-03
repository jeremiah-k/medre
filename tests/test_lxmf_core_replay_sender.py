# medre-test-tier: compatibility
"""Success evidence requires receiver handshake, clean teardown, and an exact schema."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from tests.helpers import lxmf_core_replay_sender as sender


@pytest.mark.parametrize(
    ("exit_code", "delivery_count", "timeout"),
    [(0, 1, False), (3, 1, False), (0, 2, False), (-9, 1, True)],
)
async def test_receiver_teardown_guards_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exit_code: int,
    delivery_count: int,
    timeout: bool,
) -> None:
    inventory = {"delivery_hash": "target", "propagation_hash": "propagation"}
    (tmp_path / "b-started.json").write_text(json.dumps(inventory), encoding="utf-8")
    (tmp_path / "b-ready.json").write_text(
        json.dumps(
            {
                **inventory,
                "cold_stamp_seconds": {"delivery": 0.1, "propagation": 0.2},
            }
        ),
        encoding="utf-8",
    )
    verdict_path = tmp_path / "recipient-verdict.json"
    replay = AsyncMock(return_value={"native_evidence_fingerprint": "a" * 64})
    real_await_json = sender._await_json
    awaited: list[tuple[str, float]] = []

    async def spy_await_json(path: Path, wait_timeout: float) -> dict[str, object]:
        awaited.append((path.name, wait_timeout))
        return await real_await_json(path, wait_timeout)

    monkeypatch.setattr(sender, "_await_json", spy_await_json)
    monkeypatch.setattr(sender, "_replay_core", replay)
    monkeypatch.setattr(sender, "_ports", lambda: (12345, 12346))
    monkeypatch.setattr(sender.os, "environ", dict(sender.os.environ))

    async def wait() -> int:
        assert not verdict_path.exists(), "success cannot precede receiver teardown"
        (tmp_path / "b-received.json").write_text(
            json.dumps({"received": True, "delivery_count": delivery_count}),
            encoding="utf-8",
        )
        return exit_code

    child = SimpleNamespace(
        returncode=exit_code,
        wait=AsyncMock(side_effect=wait),
        kill=Mock(),
    )
    if timeout:
        child.wait.side_effect = [TimeoutError(), exit_code]
    monkeypatch.setattr(
        sender.asyncio, "create_subprocess_exec", AsyncMock(return_value=child)
    )
    if (exit_code, delivery_count, timeout) == (0, 1, False):
        await sender._main(tmp_path, tmp_path / "receiver.py")
        published = json.loads(verdict_path.read_text(encoding="utf-8"))
        assert set(published) == {
            "received",
            "delivery_count",
            "body_matches",
            "native_id_matches",
            "destination_matches",
            "evidence_fingerprint",
        }
        assert published["evidence_fingerprint"] == "a" * 64
        out = capsys.readouterr().out
        assert "Receiver cold stamp preparation:" in out
        assert sender._RESULT_PREFIX in out
    else:
        with pytest.raises(AssertionError, match="receiver"):
            await sender._main(tmp_path, tmp_path / "receiver.py")
        assert not verdict_path.exists()
        assert sender._RESULT_PREFIX not in capsys.readouterr().out
    expected_awaited = [("b-started.json", 60.0), ("b-ready.json", 370.0)]
    if exit_code == 0 and not timeout:
        expected_awaited.append(("b-received.json", 30.0))
    assert awaited == expected_awaited
    assert (tmp_path / "stop").is_file()
    replay.assert_awaited_once_with(tmp_path, "target", "propagation")
    if timeout:
        child.kill.assert_called_once_with()
        assert child.wait.await_count == 2
    else:
        child.kill.assert_not_called()


@pytest.mark.parametrize(
    ("started_payload", "ready_payload", "expected_awaited", "error_match"),
    [
        (
            None,
            {"delivery_hash": "target", "propagation_hash": "propagation"},
            [("b-started.json", 60.0)],
            r"b-started\.json within 60\.0s",
        ),
        (
            {"delivery_hash": "target", "propagation_hash": "propagation"},
            None,
            [("b-started.json", 60.0), ("b-ready.json", 370.0)],
            r"b-ready\.json within 370\.0s",
        ),
        (
            {"delivery_hash": "target", "propagation_hash": "propagation"},
            {"error": "delivery cold stamp preparation failed"},
            [("b-started.json", 60.0), ("b-ready.json", 370.0)],
            "delivery cold stamp preparation failed",
        ),
    ],
    ids=["missing-started", "missing-ready", "ready-error"],
)
async def test_receiver_handshake_guards_replay_and_teardown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    started_payload: dict[str, object] | None,
    ready_payload: dict[str, object] | None,
    expected_awaited: list[tuple[str, float]],
    error_match: str,
) -> None:
    if started_payload is not None:
        (tmp_path / "b-started.json").write_text(
            json.dumps(started_payload), encoding="utf-8"
        )
    if ready_payload is not None:
        (tmp_path / "b-ready.json").write_text(
            json.dumps(ready_payload), encoding="utf-8"
        )
    replay = AsyncMock(return_value={"native_evidence_fingerprint": "a" * 64})
    real_await_json = sender._await_json
    awaited: list[tuple[str, float]] = []

    async def spy_await_json(path: Path, wait_timeout: float) -> dict[str, object]:
        awaited.append((path.name, wait_timeout))
        return await real_await_json(path, wait_timeout)

    async def immediate_wait(
        condition: Callable[[], object],
        timeout: float = 5.0,
        interval: float = 0.05,
    ) -> bool:
        del timeout, interval
        return bool(condition())

    child = SimpleNamespace(
        returncode=0,
        wait=AsyncMock(return_value=0),
        kill=Mock(),
    )
    monkeypatch.setattr(sender, "_await_json", spy_await_json)
    monkeypatch.setattr(sender, "wait_until", immediate_wait)
    monkeypatch.setattr(sender, "_replay_core", replay)
    monkeypatch.setattr(sender, "_ports", lambda: (12345, 12346))
    monkeypatch.setattr(sender.os, "environ", dict(sender.os.environ))
    monkeypatch.setattr(
        sender.asyncio, "create_subprocess_exec", AsyncMock(return_value=child)
    )

    with pytest.raises(AssertionError, match=error_match):
        await sender._main(tmp_path, tmp_path / "receiver.py")

    assert awaited == expected_awaited
    replay.assert_not_awaited()
    assert (tmp_path / "stop").is_file()
    child.wait.assert_awaited_once_with()
    child.kill.assert_not_called()
    assert not (tmp_path / "recipient-verdict.json").exists()
    assert sender._RESULT_PREFIX not in capsys.readouterr().out


def test_recipient_artifact_upload_requires_successful_qualification() -> None:
    workflow = yaml.safe_load(
        (
            Path(__file__).resolve().parents[1]
            / ".github/workflows/lxmf-core-native-qualification.yml"
        ).read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["core-lxmf-replay"]["steps"]
    recipient = [
        step
        for step in steps
        if step.get("name") == "Upload verified recipient evidence"
    ]
    assert len(recipient) == 1
    assert recipient[0]["if"] == "success()"
    assert "recipient-verdict.json" in recipient[0]["with"]["path"]
    diagnostic = [
        step
        for step in steps
        if step.get("name") == "Upload native qualification diagnostics"
    ]
    assert len(diagnostic) == 1
    assert diagnostic[0]["if"] == "always()"
    assert "recipient-verdict.json" not in diagnostic[0]["with"]["path"]
