"""Tests for the read-only runtime status-file probe evaluator and CLI."""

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
from medre.runtime.status_file import _MAX_EXISTING_BYTES
from medre.runtime.status_file import SCHEMA as STATUS_FILE_SCHEMA
from medre.runtime.status_probe import (
    MAX_STATUS_BYTES,
    SCHEMA,
    STATUS_FILE_ENV_VAR,
    ProcessObservation,
    evaluate_status_file,
    inspect_local_process,
    probe_status_file,
    resolve_status_file_path,
)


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


def test_probe_constants_match_status_file_contract() -> None:
    assert SCHEMA == STATUS_FILE_SCHEMA
    assert MAX_STATUS_BYTES == _MAX_EXISTING_BYTES
    assert STATUS_FILE_ENV_VAR == "MEDRE_STATUS_FILE"


def test_resolve_status_file_path_prefers_cli_over_env() -> None:
    assert (
        resolve_status_file_path(
            "/cli/runtime.json",
            environ={"MEDRE_STATUS_FILE": "/env/runtime.json"},
        )
        == "/cli/runtime.json"
    )
    assert (
        resolve_status_file_path(
            None,
            environ={"MEDRE_STATUS_FILE": "  /env/runtime.json  "},
        )
        == "/env/runtime.json"
    )
    assert resolve_status_file_path(None, environ={"MEDRE_STATUS_FILE": "   "}) is None
    assert resolve_status_file_path(None, environ={}) is None
    # Explicit empty CLI string does not fall back to env.
    assert (
        resolve_status_file_path(
            "",
            environ={"MEDRE_STATUS_FILE": "/env/runtime.json"},
        )
        == ""
    )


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


# ---------------------------------------------------------------------------
# Startup mode
# ---------------------------------------------------------------------------


def test_startup_waits_for_running_phase_and_surfaces_starting_progress(
    tmp_path: Path,
) -> None:
    starting = _write_status(
        tmp_path,
        phase="starting",
        health_scope="unavailable",
        runtime_health=None,
        adapters_started=None,
        startup_routes_registered=2,
        startup_routes_blocked=None,
    )
    res = evaluate_status_file(starting, mode="startup", now=1004.0)
    assert res.ok is False
    assert res.code == "phase_starting"
    assert res.phase == "starting"
    assert res.age_seconds == pytest.approx(4.0)
    assert res.startup_routes_registered == 2

    running = _write_status(tmp_path, phase="running", adapters_started=1)
    ok_res = evaluate_status_file(running, mode="startup", now=1004.0)
    assert ok_res.ok is True
    assert ok_res.code == "ok"
    assert ok_res.adapters_started == 1


def test_startup_requires_at_least_one_started_adapter(tmp_path: Path) -> None:
    zero = _write_status(tmp_path, phase="running", adapters_started=0)
    res = evaluate_status_file(zero, mode="startup", now=1005.0)
    assert res.ok is False
    assert res.code == "no_adapters_started"

    none_started = _write_status(tmp_path, phase="running", adapters_started=None)
    res_none = evaluate_status_file(none_started, mode="startup", now=1005.0)
    assert res_none.ok is False
    assert res_none.code == "no_adapters_started"


def test_startup_rejects_stopping_stopped_and_failed_phases(tmp_path: Path) -> None:
    for phase in ("stopping", "stopped", "failed"):
        p = _write_status(
            tmp_path,
            name=f"{phase}.json",
            phase=phase,
            health_scope="unavailable",
            runtime_health=None,
            adapters_started=None,
        )
        res = evaluate_status_file(p, mode="startup", now=1005.0)
        assert res.ok is False
        assert res.code == f"phase_{phase}"


# ---------------------------------------------------------------------------
# Liveness mode
# ---------------------------------------------------------------------------


def test_liveness_accepts_running_and_stopping_including_degraded_or_blocked(
    tmp_path: Path,
) -> None:
    running = _write_status(
        tmp_path,
        name="running.json",
        phase="running",
        runtime_health="failed",
        startup_routes_registered=2,
        startup_routes_blocked=2,
    )
    res_running = evaluate_status_file(running, mode="liveness", now=1020.0)
    assert res_running.ok is True
    assert res_running.code == "ok"

    stopping = _write_status(
        tmp_path,
        name="stopping.json",
        phase="stopping",
        health_scope="unavailable",
        runtime_health=None,
        adapters_started=None,
    )
    res_stopping = evaluate_status_file(stopping, mode="liveness", now=1020.0)
    assert res_stopping.ok is True
    assert res_stopping.code == "ok"


def test_liveness_rejects_starting_stopped_and_failed_phases(tmp_path: Path) -> None:
    for phase in ("starting", "stopped", "failed"):
        p = _write_status(
            tmp_path,
            name=f"{phase}.json",
            phase=phase,
            health_scope="unavailable",
            runtime_health=None,
            adapters_started=None,
        )
        res = evaluate_status_file(p, mode="liveness", now=1005.0)
        assert res.ok is False
        assert res.code == f"phase_{phase}"


# ---------------------------------------------------------------------------
# Readiness mode (routes, degraded/failed health, retained health freshness)
# ---------------------------------------------------------------------------


def test_readiness_passes_for_healthy_running_bridge_with_usable_routes(
    tmp_path: Path,
) -> None:
    p = _write_status(
        tmp_path,
        phase="running",
        runtime_health="healthy",
        adapters_started=2,
        startup_routes_registered=2,
        startup_routes_blocked=0,
    )
    res = evaluate_status_file(p, mode="readiness", now=1005.0)
    assert res.ok is True
    assert res.code == "ok"
    assert res.startup_routes_registered == 2
    assert res.startup_routes_blocked == 0


def test_readiness_rejects_when_all_routes_are_blocked(tmp_path: Path) -> None:
    # One adapter started, but every registered startup route is blocked.
    p = _write_status(
        tmp_path,
        phase="running",
        runtime_health="degraded",
        adapters_started=1,
        startup_routes_registered=2,
        startup_routes_blocked=2,
    )
    res = evaluate_status_file(p, mode="readiness", now=1005.0)
    assert res.ok is False
    assert res.code == "all_startup_routes_blocked"
    # Liveness still passes so a dependency outage does not trigger a restart loop.
    assert evaluate_status_file(p, mode="liveness", now=1005.0).ok is True


def test_readiness_rejects_when_some_routes_are_blocked(tmp_path: Path) -> None:
    p = _write_status(
        tmp_path,
        phase="running",
        runtime_health="degraded",
        adapters_started=2,
        startup_routes_registered=4,
        startup_routes_blocked=1,
    )
    res = evaluate_status_file(p, mode="readiness", now=1005.0)
    assert res.ok is False
    assert res.code == "startup_routes_blocked"


def test_readiness_rejects_when_zero_startup_routes_are_registered(
    tmp_path: Path,
) -> None:
    # Second adapter failed build -> zero routes registered at build time.
    p = _write_status(
        tmp_path,
        phase="running",
        runtime_health="degraded",
        adapters_started=1,
        startup_routes_registered=0,
        startup_routes_blocked=0,
    )
    res = evaluate_status_file(p, mode="readiness", now=1005.0)
    assert res.ok is False
    assert res.code == "no_startup_routes_registered"


def test_readiness_degraded_default_vs_require_healthy_and_failed(
    tmp_path: Path,
) -> None:
    degraded = _write_status(
        tmp_path,
        name="degraded.json",
        phase="running",
        runtime_health="degraded",
        startup_routes_registered=2,
        startup_routes_blocked=0,
    )
    assert evaluate_status_file(degraded, mode="readiness", now=1005.0).ok is True
    strict = evaluate_status_file(
        degraded, mode="readiness", require_healthy=True, now=1005.0
    )
    assert strict.ok is False
    assert strict.code == "runtime_health_degraded"

    failed = _write_status(
        tmp_path,
        name="failed.json",
        phase="running",
        runtime_health="failed",
        startup_routes_registered=2,
        startup_routes_blocked=0,
    )
    res_failed = evaluate_status_file(failed, mode="readiness", now=1005.0)
    assert res_failed.ok is False
    assert res_failed.code == "runtime_health_failed"

    unavailable = _write_status(
        tmp_path,
        name="unavailable.json",
        phase="running",
        health_scope="unavailable",
        runtime_health=None,
        startup_routes_registered=2,
        startup_routes_blocked=0,
    )
    res_unavail = evaluate_status_file(unavailable, mode="readiness", now=1005.0)
    assert res_unavail.ok is False
    assert res_unavail.code == "runtime_health_unavailable"


def test_readiness_rejects_non_running_phases(tmp_path: Path) -> None:
    for phase in ("starting", "stopping", "stopped", "failed"):
        p = _write_status(
            tmp_path,
            name=f"{phase}.json",
            phase=phase,
            health_scope="unavailable",
            runtime_health=None,
            adapters_started=None,
        )
        res = evaluate_status_file(p, mode="readiness", now=1005.0)
        assert res.ok is False
        assert res.code == f"phase_{phase}"


def test_readiness_opt_in_retained_health_freshness_limit(tmp_path: Path) -> None:
    startup_only = _write_status(
        tmp_path,
        name="startup_only.json",
        health_scope="startup",
        health_observed_at=None,
        runtime_health="healthy",
    )
    res_unavail = evaluate_status_file(
        startup_only, mode="readiness", max_health_age_seconds=60.0, now=1005.0
    )
    assert res_unavail.ok is False
    assert res_unavail.code == "retained_health_unavailable"

    fresh_retained = _write_status(
        tmp_path,
        name="fresh_retained.json",
        health_scope="retained",
        health_observed_at=980.0,
        runtime_health="healthy",
    )
    res_ok = evaluate_status_file(
        fresh_retained, mode="readiness", max_health_age_seconds=60.0, now=1005.0
    )
    assert res_ok.ok is True
    assert res_ok.health_age_seconds == pytest.approx(25.0)

    stale_retained = _write_status(
        tmp_path,
        name="stale_retained.json",
        health_scope="retained",
        health_observed_at=900.0,
        runtime_health="healthy",
    )
    res_stale = evaluate_status_file(
        stale_retained, mode="readiness", max_health_age_seconds=60.0, now=1005.0
    )
    assert res_stale.ok is False
    assert res_stale.code == "retained_health_stale"

    future_retained = _write_status(
        tmp_path,
        name="future_retained.json",
        health_scope="retained",
        health_observed_at=1020.0,
        runtime_health="healthy",
    )
    res_future = evaluate_status_file(
        future_retained, mode="readiness", max_health_age_seconds=60.0, now=1005.0
    )
    assert res_future.ok is False
    assert res_future.code == "health_timestamp_in_future"

    pre_start_retained = _write_status(
        tmp_path,
        name="pre_start_retained.json",
        updated_at=1004.0,
        health_scope="retained",
        health_observed_at=998.0,
        runtime_health="healthy",
    )
    res_pre = evaluate_status_file(
        pre_start_retained,
        mode="readiness",
        max_health_age_seconds=60.0,
        now=1005.0,
        container_start_epoch=1000.0,
    )
    assert res_pre.ok is False
    assert res_pre.code == "health_predates_process_start"


def test_readiness_requires_known_startup_route_counts(tmp_path: Path) -> None:
    # Readiness asserts registered routes with none blocked; unknown counts
    # cannot establish either, so both null shapes fail readiness while
    # liveness stays green.
    all_unknown = _write_status(
        tmp_path,
        name="routes_null.json",
        phase="running",
        runtime_health="healthy",
        adapters_started=1,
        startup_routes_registered=None,
        startup_routes_blocked=None,
    )
    res = evaluate_status_file(all_unknown, mode="readiness", now=1005.0)
    assert res.ok is False
    assert res.code == "startup_routes_unavailable"
    assert evaluate_status_file(all_unknown, mode="liveness", now=1005.0).ok is True

    blocked_unknown = _write_status(
        tmp_path,
        name="blocked_null.json",
        phase="running",
        runtime_health="healthy",
        adapters_started=1,
        startup_routes_registered=2,
        startup_routes_blocked=None,
    )
    res_blocked_unknown = evaluate_status_file(
        blocked_unknown, mode="readiness", now=1005.0
    )
    assert res_blocked_unknown.ok is False
    assert res_blocked_unknown.code == "startup_routes_unavailable"

    # Zero registered routes still fail with their specific code.
    zero = _write_status(
        tmp_path,
        name="zero_routes.json",
        phase="running",
        runtime_health="healthy",
        adapters_started=1,
        startup_routes_registered=0,
        startup_routes_blocked=0,
    )
    res_zero = evaluate_status_file(zero, mode="readiness", now=1005.0)
    assert res_zero.ok is False
    assert res_zero.code == "no_startup_routes_registered"

    # Startup mode still passes with unknown counts: it measures process
    # progress, not route usability. Serialization keeps the null fields.
    res_startup = evaluate_status_file(all_unknown, mode="startup", now=1005.0)
    assert res_startup.ok is True
    payload = res_startup.to_dict()
    assert payload["ok"] is True
    assert payload["startup_routes_registered"] is None
    assert payload["startup_routes_blocked"] is None
    assert str(tmp_path) not in json.dumps(payload)


# ---------------------------------------------------------------------------
# Freshness, clock skew, and container/process lifetime fencing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["startup", "readiness", "liveness"])
def test_rejects_stale_and_unexpectedly_future_heartbeats(
    tmp_path: Path, mode: str
) -> None:
    stale = _write_status(tmp_path, name="stale.json", updated_at=900.0)
    res_stale = evaluate_status_file(
        stale, mode=mode, max_age_seconds=30.0, now=1000.0  # type: ignore[arg-type]
    )
    assert res_stale.ok is False
    assert res_stale.code == "status_stale"
    assert res_stale.age_seconds == pytest.approx(100.0)

    future = _write_status(tmp_path, name="future.json", updated_at=1020.0)
    res_future = evaluate_status_file(
        future, mode=mode, max_age_seconds=30.0, now=1000.0  # type: ignore[arg-type]
    )
    assert res_future.ok is False
    assert res_future.code == "status_timestamp_in_future"


@pytest.mark.parametrize("mode", ["startup", "readiness", "liveness"])
def test_rejects_predecessor_container_status_file_even_on_fast_restart(
    tmp_path: Path, mode: str
) -> None:
    # Predecessor container wrote phase=running at t=999.8, crashed, and the
    # new container started 200ms later at t=1000.0 on the same emptyDir.
    predecessor = _write_status(tmp_path, updated_at=999.8, process_id=1)
    res = evaluate_status_file(
        predecessor,
        mode=mode,  # type: ignore[arg-type]
        now=1001.0,
        container_start_epoch=1000.0,
    )
    assert res.ok is False
    assert res.code == "predates_container_start"


@pytest.mark.parametrize("mode", ["startup", "readiness", "liveness"])
def test_rejects_dead_or_restarted_process_id(tmp_path: Path, mode: str) -> None:
    doc = _write_status(tmp_path, updated_at=999.0, process_id=42)

    dead = evaluate_status_file(
        doc,
        mode=mode,  # type: ignore[arg-type]
        now=1001.0,
        process_inspector=lambda _pid: ProcessObservation(alive=False),
    )
    assert dead.ok is False
    assert dead.code == "process_not_running"

    recycled = evaluate_status_file(
        doc,
        mode=mode,  # type: ignore[arg-type]
        now=1001.0,
        process_inspector=lambda _pid: ProcessObservation(
            alive=True, start_epoch=1000.0
        ),
    )
    assert recycled.ok is False
    assert recycled.code == "predates_process_start"

    alive_current = evaluate_status_file(
        doc,
        mode=mode,  # type: ignore[arg-type]
        now=1001.0,
        container_start_epoch=900.0,
        process_inspector=lambda _pid: ProcessObservation(
            alive=True, start_epoch=950.0
        ),
    )
    assert alive_current.ok is True


@pytest.mark.parametrize("mode", ["startup", "readiness", "liveness"])
def test_rejects_inconclusive_posix_process_existence(
    tmp_path: Path, mode: str
) -> None:
    doc = _write_status(tmp_path, updated_at=999.0, process_id=42)

    inconclusive = evaluate_status_file(
        doc,
        mode=mode,  # type: ignore[arg-type]
        now=1001.0,
        process_inspector=lambda _pid: ProcessObservation(alive=None),
    )
    assert inconclusive.ok is False
    assert inconclusive.code == "process_check_unavailable"


def test_no_process_checks_still_skips_the_unavailable_verdict(tmp_path: Path) -> None:
    doc = _write_status(tmp_path, updated_at=999.0, process_id=42)

    unchecked = evaluate_status_file(
        doc,
        mode="liveness",
        now=1001.0,
        process_inspector=None,
    )
    assert unchecked.ok is True


@pytest.mark.skipif(
    not Path("/proc/self/stat").is_file(),
    reason="Linux /proc process lifetime check",
)
def test_linux_proc_lifetime_rejects_predecessor_and_exited_subprocess(
    tmp_path: Path,
) -> None:
    # Spawn a real child process waiting on stdin (no sleeps).
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('ready\\n'); sys.stdout.flush(); sys.stdin.read()",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            assert proc.stdout is not None
            assert proc.stdout.readline().strip() == "ready"
            obs = inspect_local_process(proc.pid)
            assert obs is not None
            assert obs.alive is True
            assert obs.start_epoch is not None

            # Predecessor observation dated before the child started is rejected.
            stale_pred = _write_status(
                tmp_path,
                name="pred.json",
                process_id=proc.pid,
                updated_at=obs.start_epoch - 0.5,
            )
            # Isolate the child-process fence from the PID 1 fence: on a
            # recently booted host the fixture (child start - 500ms) also
            # predates PID 1, and the container fence would fire first with
            # the wrong code. Keep real child inspection enabled.
            res_pred = evaluate_status_file(
                stale_pred,
                mode="liveness",
                now=obs.start_epoch + 0.1,
                process_inspector=inspect_local_process,
            )
            assert res_pred.ok is False
            assert res_pred.code == "predates_process_start"

            # Current observation dated after the child started passes the
            # full probe (container fence included).
            current = _write_status(
                tmp_path,
                name="current.json",
                process_id=proc.pid,
                updated_at=time.time(),
            )
            res_ok = probe_status_file(
                current, mode="readiness", check_process_lifetime=True
            )
            assert res_ok.ok is True
        finally:
            if proc.stdin is not None:
                proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise

    # After the process exits, the same fresh file fails immediately.
    res_dead = evaluate_status_file(
        tmp_path / "current.json",
        mode="liveness",
        process_inspector=inspect_local_process,
    )
    assert res_dead.ok is False
    assert res_dead.code == "process_not_running"


# ---------------------------------------------------------------------------
# File safety, malformed JSON, and strict v1 schema validation
# ---------------------------------------------------------------------------


def test_rejects_symlink(tmp_path: Path) -> None:
    target = _write_status(tmp_path, name="real.json")
    link = tmp_path / "link.json"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable")
    sym = evaluate_status_file(link, mode="liveness", now=1005.0)
    assert sym.ok is False
    assert sym.code == "status_file_symlink"


def test_rejects_missing_directory_fifo_and_oversized(tmp_path: Path) -> None:
    missing = evaluate_status_file(
        tmp_path / "missing.json", mode="liveness", now=1005.0
    )
    assert missing.ok is False
    assert missing.code == "status_file_missing"

    as_dir = evaluate_status_file(tmp_path, mode="liveness", now=1005.0)
    assert as_dir.ok is False
    assert as_dir.code == "status_file_not_regular"

    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "pipe.json"
        os.mkfifo(fifo)
        res_fifo = evaluate_status_file(fifo, mode="liveness", now=1005.0)
        assert res_fifo.ok is False
        assert res_fifo.code == "status_file_not_regular"

    huge = tmp_path / "huge.json"
    huge.write_text("{" + " " * (MAX_STATUS_BYTES + 10) + "}", encoding="utf-8")
    res_huge = evaluate_status_file(huge, mode="liveness", now=1005.0)
    assert res_huge.ok is False
    assert res_huge.code == "status_file_too_large"


def test_rejects_malformed_json_nan_unsupported_and_schema_violations(
    tmp_path: Path,
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert (
        evaluate_status_file(bad, mode="liveness", now=1005.0).code
        == "status_file_malformed"
    )

    nan_doc = tmp_path / "nan.json"
    nan_doc.write_text('{"schema":"medre.runtime-status.v1","updated_at":NaN}')
    assert (
        evaluate_status_file(nan_doc, mode="liveness", now=1005.0).code
        == "status_file_malformed"
    )

    overflow = tmp_path / "overflow.json"
    overflow.write_text(
        json.dumps(
            {
                "schema": "medre.runtime-status.v1",
                "run_id": "a" * 32,
                "process_id": 1,
                "updated_at": 10**400,
                "phase": "running",
                "health_scope": "unavailable",
                "runtime_health": None,
                "health_observed_at": None,
                "adapters_started": None,
                "startup_routes_registered": None,
                "startup_routes_blocked": None,
            }
        ),
        encoding="utf-8",
    )
    res_overflow = evaluate_status_file(overflow, mode="liveness", now=1005.0)
    assert res_overflow.ok is False
    assert res_overflow.code == "invalid_document"

    wrong_schema = _write_status(
        tmp_path, name="v99.json", schema="medre.runtime-status.v99"
    )
    assert (
        evaluate_status_file(wrong_schema, mode="liveness", now=1005.0).code
        == "unsupported_schema"
    )

    extra_key = _write_status(tmp_path, name="extra.json", unexpected_field=1)
    assert (
        evaluate_status_file(extra_key, mode="liveness", now=1005.0).code
        == "invalid_document"
    )

    bool_pid = _write_status(tmp_path, name="bool_pid.json", process_id=True)
    assert (
        evaluate_status_file(bool_pid, mode="liveness", now=1005.0).code
        == "invalid_document"
    )

    bad_run_id = _write_status(tmp_path, name="bad_run_id.json", run_id="not-hex")
    assert (
        evaluate_status_file(bad_run_id, mode="liveness", now=1005.0).code
        == "invalid_document"
    )

    # Violates schema allOf: retained scope without health_observed_at.
    bad_retained = _write_status(
        tmp_path,
        name="bad_retained.json",
        health_scope="retained",
        health_observed_at=None,
    )
    assert (
        evaluate_status_file(bad_retained, mode="liveness", now=1005.0).code
        == "invalid_document"
    )

    # Violates schema allOf: startup scope with non-running phase.
    bad_scope_phase = _write_status(
        tmp_path,
        name="bad_scope_phase.json",
        phase="stopping",
        health_scope="startup",
        runtime_health="healthy",
    )
    assert (
        evaluate_status_file(bad_scope_phase, mode="liveness", now=1005.0).code
        == "invalid_document"
    )

    # Corrupt route counts: blocked exceeds registered.
    bad_routes = _write_status(
        tmp_path,
        name="bad_routes.json",
        startup_routes_registered=1,
        startup_routes_blocked=2,
    )
    assert (
        evaluate_status_file(bad_routes, mode="readiness", now=1005.0).code
        == "invalid_document"
    )


def test_rejects_nonintegral_wire_numbers_even_when_float_rounds_them(
    tmp_path: Path,
) -> None:
    path = _write_status(tmp_path, process_id=7)
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace('"process_id": 7', '"process_id": 7.0000000000000001'),
        encoding="utf-8",
    )
    assert (
        evaluate_status_file(path, mode="liveness", now=1005.0).code
        == "invalid_document"
    )


def test_accepts_integral_json_numbers_for_schema_integer_fields(
    tmp_path: Path,
) -> None:
    # JSON Schema Draft 2020-12 treats 42.0 and 42 as the same integer value.
    integral = _write_status(
        tmp_path,
        name="integral.json",
        process_id=os.getpid(),
        adapters_started=2.0,
        startup_routes_registered=2.0,
        startup_routes_blocked=0.0,
        updated_at=1000.0,
    )
    res = evaluate_status_file(integral, mode="startup", now=1005.0)
    assert res.ok is True
    assert res.process_id == os.getpid()
    assert res.adapters_started == 2
    assert res.startup_routes_registered == 2
    payload = res.to_dict()
    assert payload["adapters_started"] == 2
    assert isinstance(payload["adapters_started"], int)

    fractional_pid = _write_status(
        tmp_path, name="frac_pid.json", process_id=42.5, updated_at=1000.0
    )
    assert (
        evaluate_status_file(fractional_pid, mode="liveness", now=1005.0).code
        == "invalid_document"
    )

    fractional_count = _write_status(
        tmp_path, name="frac_count.json", adapters_started=1.5, updated_at=1000.0
    )
    assert (
        evaluate_status_file(fractional_count, mode="liveness", now=1005.0).code
        == "invalid_document"
    )


def test_signal_fallback_rejects_unrepresentable_pids() -> None:
    if os.name != "posix":
        pytest.skip("signal-0 fallback is POSIX-only")
    # 10**30 parses as a positive integer but cannot convert to a native pid.
    res = inspect_local_process(10**30)
    assert res is not None
    assert res.alive is False


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="permission-based unreadable-directory fixture requires a non-root user",
)
def test_untraversable_parent_reports_unreadable_not_traceback(
    tmp_path: Path,
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    target = locked / "runtime.json"
    target.write_text("{}", encoding="utf-8")
    locked.chmod(0o000)
    try:
        res = evaluate_status_file(target, mode="liveness", now=1005.0)
        assert res.ok is False
        assert res.code == "status_file_unreadable"
    finally:
        locked.chmod(0o755)


def test_embedded_null_path_reports_unreadable_verdict(tmp_path: Path) -> None:
    # pathlib raises ValueError (not OSError) for embedded null bytes, and
    # newer interpreters make the is_symlink/is_dir predicates return False
    # instead; the probe must still yield the unreadable-file verdict.
    res = evaluate_status_file(
        tmp_path / "null\x00byte.json", mode="liveness", now=1005.0
    )
    assert res.ok is False
    assert res.code == "status_file_unreadable"


def test_hidden_proc_metadata_falls_back_to_signal_existence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not Path("/proc/self/stat").is_file():
        pytest.skip("Linux /proc process inspection")
    # Spawn a real child process waiting on stdin (no sleeps).
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('ready\\n'); sys.stdout.flush(); sys.stdin.read()",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            assert proc.stdout is not None
            assert proc.stdout.readline().strip() == "ready"

            import medre.runtime.status_probe as status_probe_module

            original_read = status_probe_module._read_proc_stat

            def hide_proc_metadata(pid: int) -> str:
                # Simulate hidepid: the stat read fails for a live process.
                if pid == proc.pid:
                    raise FileNotFoundError(2, "No such file or directory")
                return original_read(pid)

            monkeypatch.setattr(
                status_probe_module, "_read_proc_stat", hide_proc_metadata
            )
            hidden = status_probe_module.inspect_local_process(proc.pid)
            assert hidden is not None
            # Alive with an unknown start epoch: existence confirmed, metadata hidden.
            assert hidden.alive is True
            assert hidden.start_epoch is None

            def always_missing(_pid: int) -> str:
                raise FileNotFoundError(2, "No such file or directory")

            monkeypatch.setattr(status_probe_module, "_read_proc_stat", always_missing)
        finally:
            if proc.stdin is not None:
                proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise

    # After the process exits, hidden metadata plus a failed existence check
    # keep the observation dead through the same fallback.
    import medre.runtime.status_probe as status_probe_module

    def always_missing(_pid: int) -> str:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(status_probe_module, "_read_proc_stat", always_missing)
    dead_obs = status_probe_module.inspect_local_process(proc.pid)
    assert dead_obs is not None
    assert dead_obs.alive is False


def test_pid1_epoch_tolerates_unreadable_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if not Path("/proc/1/stat").is_file():
        pytest.skip("Linux /proc process inspection")

    import medre.runtime.status_probe as status_probe_module

    def permission_denied(_pid: int) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(status_probe_module, "_read_proc_stat", permission_denied)
    # A hidden PID 1 disables the fence (unknown epoch) without raising.
    assert status_probe_module.detect_pid1_start_epoch() is None


def test_process_start_epoch_uses_paired_clock_samples(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types

    import medre.runtime.status_probe as status_probe_module

    wall = iter((1_000_100.0, 1_000_100.25))
    boot = iter((100.0, 100.2, 100.249, 100.251))
    monkeypatch.setattr(
        status_probe_module, "_read_boottime_seconds", lambda: next(boot)
    )
    monkeypatch.setattr(
        status_probe_module, "time", types.SimpleNamespace(time=lambda: next(wall))
    )

    # A pause widens the first sample. The tight retry still puts the
    # fence on the conservative side of the true start at 1_000_050.
    assert status_probe_module._process_start_epoch(5000, 100) == pytest.approx(
        1_000_049.999, abs=0.0001
    )


def test_probe_freshness_clock_samples_after_the_heartbeat_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import medre.runtime.status_probe as status_probe_module

    recorded: dict[str, Any] = {}
    dummy = status_probe_module.ProbeResult(
        ok=True, mode="liveness", code="ok", reason="x"
    )

    def record_evaluation(path: Path, **kwargs: Any) -> Any:
        recorded["path"] = path
        recorded.update(kwargs)
        return dummy

    monkeypatch.setattr(status_probe_module, "evaluate_status_file", record_evaluation)
    result = status_probe_module.probe_status_file(
        Path("/unused/runtime.json"), mode="liveness"
    )
    assert result is dummy
    # No pre-sampled freshness clock: the evaluator samples after the read.
    assert recorded["now"] is None
    # Forward the sampled epoch, not an assertion about host permissions.
    monkeypatch.setattr(status_probe_module, "detect_pid1_start_epoch", lambda: 999.0)
    status_probe_module.probe_status_file(Path("/unused/runtime.json"), mode="liveness")
    assert recorded["container_start_epoch"] == 999.0
    assert recorded["process_inspector"] is status_probe_module.inspect_local_process

    status_probe_module.probe_status_file(
        Path("/unused/runtime.json"), mode="liveness", check_process_lifetime=False
    )
    assert recorded["now"] is None
    assert recorded["container_start_epoch"] is None
    assert recorded["process_inspector"] is None

    status_probe_module.probe_status_file(
        Path("/unused/runtime.json"), mode="readiness", now=1234.5
    )
    assert recorded["now"] == 1234.5


def test_evaluator_validates_caller_arguments(tmp_path: Path) -> None:
    p = _write_status(tmp_path)
    with pytest.raises(ValueError, match="max_age_seconds"):
        evaluate_status_file(p, mode="liveness", max_age_seconds=0.0, now=1005.0)
    with pytest.raises(ValueError, match="max_future_skew_seconds"):
        evaluate_status_file(
            p, mode="liveness", max_future_skew_seconds=-1.0, now=1005.0
        )
    with pytest.raises(ValueError, match="readiness"):
        evaluate_status_file(p, mode="liveness", require_healthy=True, now=1005.0)
    with pytest.raises(ValueError, match="readiness"):
        evaluate_status_file(p, mode="startup", max_health_age_seconds=30.0, now=1005.0)


# ---------------------------------------------------------------------------
# CLI: medre probe + MEDRE_STATUS_FILE + lightweight import isolation
# ---------------------------------------------------------------------------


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


def test_medre_status_file_registered_in_core_env_names_not_config_override() -> None:
    from medre.config.env import (
        ALL_RECOGNIZED_ENV_NAMES,
        CORE_ENV_NAMES,
        MedreEnvConfig,
    )
    from medre.runtime.support_bundle import _has_config_env_overrides

    assert "MEDRE_STATUS_FILE" in CORE_ENV_NAMES
    assert "MEDRE_STATUS_FILE" in ALL_RECOGNIZED_ENV_NAMES
    env = MedreEnvConfig.from_environ({"MEDRE_STATUS_FILE": "/run/medre/runtime.json"})
    assert env.status_file == "/run/medre/runtime.json"
    assert (
        _has_config_env_overrides({"MEDRE_STATUS_FILE": "/run/medre/runtime.json"})
        is False
    )


@pytest.mark.parametrize(
    "key,value", [("phase", '"failed"'), ("process_id", "0"), ("adapters_started", "0")]
)
def test_duplicate_members_are_rejected(tmp_path, key, value):
    path = _write_status(tmp_path)
    path.write_text("{" + json.dumps(key) + ":" + value + "," + path.read_text()[1:])
    result = evaluate_status_file(path, mode="readiness", now=1005.0)
    assert not result.ok
    assert result.code == "status_file_malformed"


def test_unrepresentable_pid_path_does_not_bypass_process_check(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX process inspection")
    path = _write_status(tmp_path, process_id=10**300)
    result = evaluate_status_file(
        path, mode="liveness", now=1005.0, process_inspector=inspect_local_process
    )
    assert result.code == "process_not_running"


@pytest.mark.parametrize("now", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_injected_clock_is_refused(tmp_path, now):
    with pytest.raises(ValueError, match="now must be a finite number"):
        evaluate_status_file(_write_status(tmp_path), mode="liveness", now=now)


def test_extreme_timestamps_do_not_emit_nonstandard_json(tmp_path):
    result = evaluate_status_file(
        _write_status(tmp_path, updated_at=-1e308), mode="liveness", now=1e308
    )
    assert not result.ok
    json.dumps(result.to_dict(), allow_nan=False)
