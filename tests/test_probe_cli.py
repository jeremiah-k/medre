"""Tests for the ``medre probe`` CLI surface and its status-file wiring."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from medre.cli.exit_codes import EXIT_CONFIG
from medre.cli.probe_commands import _resolve_probe_path


def _write_status(tmp_path: Path, name: str = "runtime.json", **overrides: Any) -> Path:
    doc: dict[str, Any] = {
        "schema": "medre.runtime-status.v1",
        "run_id": "a" * 32,
        "process_id": 1,
        "updated_at": 1000.0,
        "phase": "running",
        "health_scope": "startup",
        "runtime_health": "healthy",
        "health_observed_at": None,
        "adapters_started": 2,
        "startup_routes_registered": 2,
        "startup_routes_blocked": 0,
    }
    doc.update(overrides)
    path = tmp_path / name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_resolve_probe_path_expands_home_from_the_environment_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", "/homes/bridge")
    # Expectations use each platform's normalized absolute form: on Windows a
    # root-anchored path such as "/abs/runtime.json" is completed with the
    # current drive by Path.absolute() and os.path.abspath alike, so a
    # drive-less literal never matches there.
    absolute = _resolve_probe_path("/abs/runtime.json")
    assert os.path.isabs(absolute)
    assert absolute == Path(os.path.abspath("/abs/runtime.json"))
    assert _resolve_probe_path("runtime.json") == Path("runtime.json").absolute()
    home = Path(os.path.abspath("/homes/bridge"))
    assert _resolve_probe_path("~/runtime.json") == home / "runtime.json"
    assert _resolve_probe_path("~/sub/runtime.json") == home / "sub" / "runtime.json"
    assert _resolve_probe_path("~") == home


def test_resolve_probe_path_rejects_account_lookup_forms(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", "/homes/bridge")
    with pytest.raises(SystemExit) as exc:
        _resolve_probe_path("~other/runtime.json")
    assert exc.value.code == EXIT_CONFIG
    assert "~user" in capsys.readouterr().err

    monkeypatch.delenv("HOME")
    with pytest.raises(SystemExit) as exc:
        _resolve_probe_path("~/runtime.json")
    assert exc.value.code == EXIT_CONFIG
    assert "HOME is not set" in capsys.readouterr().err


def test_cli_probe_positional_and_flag_modes_json_and_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.helpers.cli import _run_cli_raw

    monkeypatch.delenv("MEDRE_STATUS_FILE", raising=False)
    now = time.time()
    p = _write_status(
        tmp_path,
        process_id=os.getpid(),
        updated_at=now,
        phase="running",
        runtime_health="healthy",
        adapters_started=2,
        startup_routes_registered=2,
        startup_routes_blocked=0,
    )

    # Positional mode + --json -> exit 0
    out, err, code = _run_cli_raw(
        "probe", "readiness", "--status-file", str(p), "--json"
    )
    assert code == 0, err
    data = json.loads(out)
    assert data["ok"] is True
    assert data["mode"] == "readiness"
    assert data["code"] == "ok"

    # --mode flag -> exit 0
    out_flag, err_flag, code_flag = _run_cli_raw(
        "probe", "--mode", "liveness", "--status-file", str(p), "--json"
    )
    assert code_flag == 0, err_flag
    assert json.loads(out_flag)["mode"] == "liveness"

    # Human output on pass (stdout) and fail (stderr)
    out_h, err_h, code_h = _run_cli_raw("probe", "startup", "--status-file", str(p))
    assert code_h == 0, err_h
    assert "probe startup ok" in out_h

    blocked = _write_status(
        tmp_path,
        name="blocked.json",
        process_id=os.getpid(),
        updated_at=now,
        phase="running",
        runtime_health="degraded",
        adapters_started=1,
        startup_routes_registered=2,
        startup_routes_blocked=2,
    )
    out_b, err_b, code_b = _run_cli_raw(
        "probe", "readiness", "--status-file", str(blocked)
    )
    assert code_b == 1
    assert out_b == ""
    assert "all_startup_routes_blocked" in err_b or "blocked" in err_b

    # --json prints structured failure to stdout even on exit 1
    out_bj, err_bj, code_bj = _run_cli_raw(
        "probe", "readiness", "--status-file", str(blocked), "--json"
    )
    assert code_bj == 1
    assert err_bj == ""
    parsed_bj = json.loads(out_bj)
    assert parsed_bj["ok"] is False
    assert parsed_bj["code"] == "all_startup_routes_blocked"

    # Liveness on the same blocked-routes file passes (exit 0)
    _, err_live, code_live = _run_cli_raw(
        "probe", "liveness", "--status-file", str(blocked)
    )
    assert code_live == 0, err_live


def test_cli_probe_reads_env_fallback_and_validates_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.helpers.cli import _run_cli_raw

    monkeypatch.delenv("MEDRE_STATUS_FILE", raising=False)

    # Missing both --status-file and MEDRE_STATUS_FILE -> exit 2
    _, err_missing, code_missing = _run_cli_raw("probe", "liveness")
    assert code_missing == 2
    assert "MEDRE_STATUS_FILE" in err_missing

    # MEDRE_STATUS_FILE fallback -> exit 0
    env_file = _write_status(
        tmp_path, name="env.json", process_id=os.getpid(), updated_at=time.time()
    )
    monkeypatch.setenv("MEDRE_STATUS_FILE", str(env_file))
    out, err, code = _run_cli_raw("probe", "liveness", "--json")
    assert code == 0, err
    assert json.loads(out)["ok"] is True

    # Explicit --status-file wins over MEDRE_STATUS_FILE
    cli_missing = tmp_path / "does-not-exist.json"
    _, _, code_override = _run_cli_raw(
        "probe", "liveness", "--status-file", str(cli_missing)
    )
    assert code_override == 1

    # Argument validation errors -> exit 2
    for bad_args in (
        ("probe",),
        ("probe", "liveness", "--mode", "readiness"),
        ("probe", "liveness", "--require-healthy"),
        ("probe", "startup", "--max-health-age", "30"),
        ("probe", "liveness", "--max-age", "0"),
        ("probe", "liveness", "--max-age", "nan"),
        ("probe", "liveness", "--max-future-skew", "-1"),
    ):
        _, _, bad_code = _run_cli_raw(*bad_args)
        assert bad_code == 2, bad_args


def test_cli_probe_no_process_check_and_readiness_strict_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.helpers.cli import _run_cli_raw

    monkeypatch.delenv("MEDRE_STATUS_FILE", raising=False)
    now = time.time()
    degraded_retained = _write_status(
        tmp_path,
        name="retained.json",
        process_id=999_999_999,
        updated_at=now,
        phase="running",
        health_scope="retained",
        runtime_health="degraded",
        health_observed_at=now - 120.0,
        adapters_started=2,
        startup_routes_registered=2,
        startup_routes_blocked=0,
    )

    # Without --no-process-check, non-existent PID fails on POSIX.
    if os.name == "posix":
        out_dead, _, code_dead = _run_cli_raw(
            "probe", "liveness", "--status-file", str(degraded_retained), "--json"
        )
        assert code_dead == 1
        assert json.loads(out_dead)["code"] == "process_not_running"

    # With --no-process-check, default readiness passes on degraded with unblocked routes.
    out_ok, err_ok, code_ok = _run_cli_raw(
        "probe",
        "readiness",
        "--status-file",
        str(degraded_retained),
        "--no-process-check",
        "--json",
    )
    assert code_ok == 0, err_ok
    assert json.loads(out_ok)["ok"] is True

    # --require-healthy rejects degraded health.
    out_strict, _, code_strict = _run_cli_raw(
        "probe",
        "readiness",
        "--status-file",
        str(degraded_retained),
        "--no-process-check",
        "--require-healthy",
        "--json",
    )
    assert code_strict == 1
    assert json.loads(out_strict)["code"] == "runtime_health_degraded"

    # --max-health-age rejects stale retained health observation.
    out_stale_h, _, code_stale_h = _run_cli_raw(
        "probe",
        "readiness",
        "--status-file",
        str(degraded_retained),
        "--no-process-check",
        "--max-health-age",
        "60",
        "--json",
    )
    assert code_stale_h == 1
    assert json.loads(out_stale_h)["code"] == "retained_health_stale"


def test_cli_probe_help_and_zero_heavy_imports_in_subprocess(tmp_path: Path) -> None:
    from tests.helpers.cli import _run_cli_raw

    for help_args in (("probe", "--help"), ("help", "probe"), ("--help", "probe")):
        out, err, code = _run_cli_raw(*help_args)
        assert code == 0, err
        assert "MEDRE_STATUS_FILE" in out
        assert "readiness" in out
        assert "liveness" in out
        assert "startup" in out

    p = _write_status(
        tmp_path,
        process_id=os.getpid(),
        updated_at=time.time(),
    )
    for scenario_args in (
        ["probe", "readiness", "--status-file", None, "--no-process-check", "--json"],
        ["help", "probe"],
    ):
        argv = [str(p) if a is None else a for a in scenario_args]
        check_script = (
            "import json, sys\n"
            "from medre.cli import main\n"
            "try:\n"
            f"    main({argv!r})\n"
            "    rc = 0\n"
            "except SystemExit as exc:\n"
            "    rc = exc.code if isinstance(exc.code, int) else 1\n"
            "forbidden = ['msgspec', 'yaml', 'sqlite3', 'medre.core', 'medre.config', 'medre.adapter_registry']\n"
            "loaded = [name for name in forbidden if any(m == name or m.startswith(name + '.') for m in sys.modules)]\n"
            "sys.stderr.write(json.dumps({'rc': rc, 'loaded': loaded}))\n"
            "sys.exit(0 if rc == 0 and not loaded else 1)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", check_script],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
        meta = json.loads(proc.stderr)
        assert meta == {"rc": 0, "loaded": []}


def test_cli_probe_unresolvable_home_path_is_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.helpers.cli import _run_cli_raw

    monkeypatch.delenv("MEDRE_STATUS_FILE", raising=False)
    if os.name != "posix":
        pytest.skip("unresolvable ~user home expansion is POSIX behavior")
    out, err, code = _run_cli_raw(
        "probe", "liveness", "--status-file", "~no-such-user-xyz/runtime.json", "--json"
    )
    assert code == 2
    assert out == ""
    assert "Traceback" not in err
    assert "status" in err.lower() or "probe" in err.lower()


def test_cli_probe_null_byte_status_path_is_verdict_not_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.helpers.cli import _run_cli_raw

    monkeypatch.delenv("MEDRE_STATUS_FILE", raising=False)
    out, err, code = _run_cli_raw(
        "probe",
        "liveness",
        "--status-file",
        str(tmp_path / "null\x00byte.json"),
        "--json",
    )
    assert code == 1
    data = json.loads(out)
    assert data["ok"] is False
    assert data["code"] == "status_file_unreadable"
    assert "Traceback" not in err


async def test_run_uses_medre_status_file_env_and_cli_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import medre.cli.run_commands as run_mod
    from tests.helpers.cli import _run_cli_raw

    env_status = tmp_path / "env-runtime.json"
    monkeypatch.setenv("MEDRE_STATUS_FILE", str(env_status))

    observed_probe: dict[str, Any] = {}

    async def simulated_runtime(
        _config_path: str | None,
        _snapshot_path: str | None,
        *,
        status: Any,
    ) -> None:
        # The core-only lane installs no adapter distributions, so `_run`
        # cannot start real transports here. Drive the heartbeat with a
        # stand-in app the way the core-lane RuntimeStatusFile tests do, so
        # this file stays free of compatibility-lane helpers. Initialize the
        # output first like the real `_run_runtime` does after config load.
        await status.initialize()
        status.app = SimpleNamespace(
            started_adapter_ids=("fake-a", "fake-b"),
            live_health=None,
            boot_summary=SimpleNamespace(runtime_health="healthy"),
            route_eligibility=SimpleNamespace(
                registered=("fake-route-a", "fake-route-b")
            ),
            startup_readiness=SimpleNamespace(skipped=()),
        )
        await status.publish("running")
        for mode in ("startup", "readiness", "liveness"):
            out, err, code = _run_cli_raw("probe", mode, "--json")
            observed_probe[f"{mode}_code"] = code
            observed_probe[f"{mode}_err"] = err
            observed_probe[f"{mode}_doc"] = json.loads(out)

    monkeypatch.setattr(run_mod, "_run_runtime", simulated_runtime)
    await run_mod._run(None)

    for mode in ("startup", "readiness", "liveness"):
        assert observed_probe[f"{mode}_code"] == 0, observed_probe[f"{mode}_err"]
        assert observed_probe[f"{mode}_doc"]["ok"] is True
        assert observed_probe[f"{mode}_doc"]["phase"] == "running"
    assert observed_probe["startup_doc"]["adapters_started"] == 2
    assert observed_probe["readiness_doc"]["startup_routes_registered"] == 2
    assert observed_probe["readiness_doc"]["startup_routes_blocked"] == 0
    assert json.loads(env_status.read_text(encoding="utf-8"))["phase"] == "stopped"

    # After clean shutdown, all three probe modes fail with phase_stopped.
    for mode in ("startup", "readiness", "liveness"):
        out_stopped, _, code_stopped = _run_cli_raw("probe", mode, "--json")
        assert code_stopped == 1
        assert json.loads(out_stopped)["code"] == "phase_stopped"

    # Explicit --status-file takes precedence over MEDRE_STATUS_FILE.
    cli_status = tmp_path / "cli-runtime.json"
    other_env_status = tmp_path / "untouched-env.json"
    monkeypatch.setenv("MEDRE_STATUS_FILE", str(other_env_status))

    async def immediate_stop(
        _config_path: str | None,
        _snapshot_path: str | None,
        *,
        status: Any,
    ) -> None:
        # Initialize the output so `_run`'s final stopped publication lands.
        await status.initialize()

    monkeypatch.setattr(run_mod, "_run_runtime", immediate_stop)
    await run_mod._run(None, status_path=str(cli_status))
    assert cli_status.is_file()
    assert not other_env_status.exists()
