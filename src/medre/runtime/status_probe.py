"""Pure stdlib evaluator for ``medre.runtime-status.v1`` heartbeat files.

Read-only and zero-dependency: never loads adapters, SDKs, configuration,
secrets, or storage.  Opens, reads, and closes the status file immediately so
concurrent atomic replacements remain unblocked.
"""

from __future__ import annotations

import errno
import json
import math
import os
import stat
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

SCHEMA = "medre.runtime-status.v1"
MAX_STATUS_BYTES = 16_384
STATUS_FILE_ENV_VAR = "MEDRE_STATUS_FILE"

ProbeMode = Literal["startup", "readiness", "liveness"]

DEFAULT_MAX_AGE_SECONDS: dict[ProbeMode, float] = {
    "startup": 30.0,
    "readiness": 30.0,
    "liveness": 45.0,
}
DEFAULT_MAX_FUTURE_SKEW_SECONDS = 5.0

_REQUIRED_KEYS: frozenset[str] = frozenset(
    {
        "schema",
        "run_id",
        "process_id",
        "updated_at",
        "phase",
        "health_scope",
        "runtime_health",
        "health_observed_at",
        "adapters_started",
        "startup_routes_registered",
        "startup_routes_blocked",
    }
)
_VALID_PHASES: frozenset[str] = frozenset(
    {"starting", "running", "stopping", "stopped", "failed"}
)
_VALID_HEALTH_SCOPES: frozenset[str] = frozenset({"unavailable", "startup", "retained"})
_VALID_RUNTIME_HEALTH: frozenset[str] = frozenset({"healthy", "degraded", "failed"})
_HEX_LOWER: frozenset[str] = frozenset("0123456789abcdef")
_DEAD_PROC_STATES: frozenset[str] = frozenset({"Z", "X", "x"})

_PHASE_REASONS: dict[str, str] = {
    "starting": "runtime is still starting",
    "stopping": "runtime is stopping",
    "stopped": "runtime has stopped",
    "failed": "runtime has failed",
}


@dataclass(frozen=True)
class ProcessObservation:
    """Local process liveness and kernel start-epoch observation.

    ``alive`` is ``None`` when the kernel cannot answer the liveness
    question at all: on POSIX the evaluator answers that case with a
    fail-closed verdict instead of silently skipping the fence.
    """

    alive: bool | None
    start_epoch: float | None = None


ProcessInspector = Callable[[int], ProcessObservation | None]


@dataclass(frozen=True)
class ProbeResult:
    """Result of evaluating a runtime status heartbeat file."""

    ok: bool
    mode: ProbeMode
    code: str
    reason: str
    phase: str | None = None
    run_id: str | None = None
    process_id: int | None = None
    health_scope: str | None = None
    runtime_health: str | None = None
    age_seconds: float | None = None
    health_age_seconds: float | None = None
    adapters_started: int | None = None
    startup_routes_registered: int | None = None
    startup_routes_blocked: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a deterministic JSON-safe dictionary representation."""
        return {
            "adapters_started": self.adapters_started,
            "age_seconds": self.age_seconds,
            "code": self.code,
            "health_age_seconds": self.health_age_seconds,
            "health_scope": self.health_scope,
            "mode": self.mode,
            "ok": self.ok,
            "phase": self.phase,
            "process_id": self.process_id,
            "reason": self.reason,
            "run_id": self.run_id,
            "runtime_health": self.runtime_health,
            "startup_routes_blocked": self.startup_routes_blocked,
            "startup_routes_registered": self.startup_routes_registered,
        }


def resolve_status_file_path(
    explicit_path: str | None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve status file path: explicit CLI argument wins over ``MEDRE_STATUS_FILE``."""
    if explicit_path is not None:
        return explicit_path
    source = environ if environ is not None else os.environ
    env_value = source.get(STATUS_FILE_ENV_VAR, "").strip()
    return env_value or None


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _as_schema_integer(value: Any) -> int | None:
    """Return *value* as an ``int`` when it is a JSON-Schema integer.

    Draft 2020-12 treats ``42`` and ``42.0`` as the same integer value, so
    integral decimal values are accepted and normalized. Booleans and fractional or
    non-finite numbers are rejected with ``None``.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if (
        isinstance(value, Decimal)
        and _is_finite_number(value)
        and value == value.to_integral_value()
    ):
        return int(value)
    return None


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        # Integers beyond the double range cannot be finite timestamps.
        return False


def _pid_alive_via_signal(pid: int) -> bool | None:
    """Check PID existence with signal 0.

    Returns ``True`` when the process exists (``PermissionError`` still means
    existence), ``False`` when it is absent or its value cannot be represented
    as a native pid, and ``None`` when the OS cannot answer.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OverflowError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None
    return True


def _read_proc_stat(pid: int) -> str:
    """Read ``/proc/<pid>/stat``; raises ``OSError`` subclasses on failure."""
    stat_path = Path("/proc") / str(pid) / "stat"
    return stat_path.read_text(encoding="ascii", errors="replace")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object member")
        result[key] = value
    return result


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {token}")


def _read_boottime_seconds() -> float | None:
    clock_boottime = getattr(time, "CLOCK_BOOTTIME", None)
    if clock_boottime is not None:
        try:
            return time.clock_gettime(clock_boottime)
        except OSError:
            pass
    try:
        with open("/proc/uptime", encoding="ascii") as stream:
            first = stream.read(64).split()[0]
        value = float(first)
        return value if math.isfinite(value) and value >= 0.0 else None
    except (OSError, ValueError, IndexError):
        return None


def _process_start_epoch(starttime_ticks: int, clk_tck: int) -> float | None:
    """Estimate a lower bound on process start from nearby clock samples."""
    process_start = starttime_ticks / clk_tck
    best_span = math.inf
    epoch = None
    for _ in range(3):
        before = _read_boottime_seconds()
        wall = time.time()
        after = _read_boottime_seconds()
        if before is None or after is None:
            break
        span = after - before
        if after < process_start or not 0.0 <= span < best_span:
            continue
        # Boot time can only advance during the wall sample. Using the
        # later boot reading avoids rejecting a valid heartbeat on delay.
        epoch = wall - (after - process_start)
        best_span = span
        if span <= 1 / clk_tck:
            break
    return epoch


def inspect_local_process(pid: int) -> ProcessObservation | None:
    """Inspect a local PID's liveness and start time via ``/proc`` or POSIX signals.

    Returns ``None`` on platforms where process inspection is unavailable,
    and ``ProcessObservation(alive=None)`` when a POSIX host cannot answer
    the liveness question through either ``/proc`` or signal 0.
    """
    if not _is_strict_int(pid) or pid < 1:
        return ProcessObservation(alive=False)

    if os.name != "posix":
        return None

    proc_root = Path("/proc")
    if proc_root.is_dir():
        try:
            raw = _read_proc_stat(pid)
        except FileNotFoundError:
            # hidepid can hide a live process's metadata; signal 0 settles it.
            alive = _pid_alive_via_signal(pid)
            if alive is False:
                return ProcessObservation(alive=False)
            if alive is True:
                return ProcessObservation(alive=True, start_epoch=None)
            return ProcessObservation(alive=None)
        except ProcessLookupError:
            return ProcessObservation(alive=False)
        except PermissionError:
            # Under hidepid or cross-UID probing, check existence via signal 0.
            alive = _pid_alive_via_signal(pid)
            if alive is False:
                return ProcessObservation(alive=False)
            if alive is True:
                return ProcessObservation(alive=True, start_epoch=None)
            return ProcessObservation(alive=None)
        except OSError:
            # An overlong PID path (or another failed stat lookup) is not
            # proof that process inspection is unavailable. Signal 0 can
            # still reject a PID that cannot exist on this host.
            alive = _pid_alive_via_signal(pid)
            if alive is not None:
                return ProcessObservation(alive=alive)
            return ProcessObservation(alive=None)

        if ")" not in raw:
            return ProcessObservation(alive=True, start_epoch=None)
        fields = raw.rsplit(")", 1)[1].split()
        if not fields:
            return ProcessObservation(alive=True, start_epoch=None)
        if fields[0] in _DEAD_PROC_STATES:
            return ProcessObservation(alive=False)

        start_epoch: float | None = None
        if len(fields) > 19:
            try:
                starttime_ticks = int(fields[19])
                clk_tck = os.sysconf("SC_CLK_TCK")
                if clk_tck > 0 and starttime_ticks >= 0:
                    start_epoch = _process_start_epoch(starttime_ticks, clk_tck)
            except (OSError, ValueError):
                start_epoch = None
        return ProcessObservation(alive=True, start_epoch=start_epoch)

    alive = _pid_alive_via_signal(pid)
    if alive is not None:
        return ProcessObservation(alive=alive)

    return ProcessObservation(alive=None)


def detect_pid1_start_epoch() -> float | None:
    """Return PID 1's kernel start epoch on Linux when readable, else ``None``.

    Unreadable PID 1 metadata (for example under ``hidepid``) yields ``None``
    rather than an error: the fence is disabled and evaluation continues.
    """
    obs = inspect_local_process(1)
    if obs is None or not obs.alive:
        return None
    return obs.start_epoch


def _read_status_bytes(path: Path) -> tuple[bytes | None, str, str]:
    """Open, read up to ``MAX_STATUS_BYTES + 1``, and close *path* immediately."""
    try:
        if path.is_symlink():
            return None, "status_file_symlink", "status file must not be a symlink"
    except (OSError, ValueError):
        # pathlib raises ValueError (not OSError) for embedded null bytes.
        return None, "status_file_unreadable", "status file could not be read"

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, "status_file_missing", "status file does not exist"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, "status_file_symlink", "status file must not be a symlink"
        if exc.errno == errno.EISDIR:
            return None, "status_file_not_regular", "status file must be a regular file"
        if exc.errno in (errno.EACCES, errno.EPERM):
            try:
                is_dir = path.is_dir()
            except (OSError, ValueError):
                is_dir = False
            if is_dir:
                # Windows refuses os.open on directories with EACCES.
                return (
                    None,
                    "status_file_not_regular",
                    "status file must be a regular file",
                )
        return None, "status_file_unreadable", "status file could not be read"
    except ValueError:
        # Newer pathlib predicates swallow embedded null bytes, so os.open
        # is where the same unusable path can surface as ValueError.
        return None, "status_file_unreadable", "status file could not be read"

    try:
        st = os.fstat(fd)
    except OSError:
        os.close(fd)
        return None, "status_file_unreadable", "status file could not be read"

    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        return None, "status_file_not_regular", "status file must be a regular file"

    try:
        with os.fdopen(fd, "rb") as stream:
            data = stream.read(MAX_STATUS_BYTES + 1)
    except OSError:
        return None, "status_file_unreadable", "status file could not be read"

    if len(data) > MAX_STATUS_BYTES:
        return (
            None,
            "status_file_too_large",
            "status file exceeds maximum allowed size",
        )
    return data, "", ""


def _validate_document(raw: Any) -> tuple[dict[str, Any] | None, str, str]:
    """Validate *raw* against the frozen ``medre.runtime-status.v1`` contract."""
    if not isinstance(raw, dict):
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )
    if raw.get("schema") != SCHEMA:
        return None, "unsupported_schema", "status file schema is unsupported"
    if set(raw.keys()) != _REQUIRED_KEYS:
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )

    run_id = raw["run_id"]
    if (
        not isinstance(run_id, str)
        or len(run_id) != 32
        or any(ch not in _HEX_LOWER for ch in run_id)
    ):
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )

    process_id = _as_schema_integer(raw["process_id"])
    if process_id is None or process_id < 1:
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )
    raw["process_id"] = process_id

    updated_at = raw["updated_at"]
    if not _is_finite_number(updated_at):
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )

    phase = raw["phase"]
    if not isinstance(phase, str) or phase not in _VALID_PHASES:
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )

    health_scope = raw["health_scope"]
    if not isinstance(health_scope, str) or health_scope not in _VALID_HEALTH_SCOPES:
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )

    runtime_health = raw["runtime_health"]
    if runtime_health is not None and (
        not isinstance(runtime_health, str)
        or runtime_health not in _VALID_RUNTIME_HEALTH
    ):
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )

    health_observed_at = raw["health_observed_at"]
    if health_observed_at is not None and not _is_finite_number(health_observed_at):
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )

    for count_key in (
        "adapters_started",
        "startup_routes_registered",
        "startup_routes_blocked",
    ):
        count = _as_schema_integer(raw[count_key])
        if raw[count_key] is not None and (count is None or count < 0):
            return (
                None,
                "invalid_document",
                "status file does not match medre.runtime-status.v1 schema",
            )
        raw[count_key] = count

    # Cross-field schema invariants (allOf).
    if health_scope == "retained":
        if health_observed_at is None or runtime_health is None or phase != "running":
            return (
                None,
                "invalid_document",
                "status file does not match medre.runtime-status.v1 schema",
            )
    elif health_scope == "startup":
        if (
            health_observed_at is not None
            or runtime_health is None
            or phase != "running"
        ):
            return (
                None,
                "invalid_document",
                "status file does not match medre.runtime-status.v1 schema",
            )
    else:  # health_scope == "unavailable"
        if health_observed_at is not None or runtime_health is not None:
            return (
                None,
                "invalid_document",
                "status file does not match medre.runtime-status.v1 schema",
            )

    registered = raw["startup_routes_registered"]
    blocked = raw["startup_routes_blocked"]
    if registered is not None and blocked is not None and blocked > registered:
        return (
            None,
            "invalid_document",
            "status file does not match medre.runtime-status.v1 schema",
        )

    return raw, "", ""


def evaluate_status_file(
    path: Path,
    *,
    mode: ProbeMode,
    max_age_seconds: float | None = None,
    max_future_skew_seconds: float = DEFAULT_MAX_FUTURE_SKEW_SECONDS,
    require_healthy: bool = False,
    max_health_age_seconds: float | None = None,
    now: float | None = None,
    container_start_epoch: float | None = None,
    process_inspector: ProcessInspector | None = None,
) -> ProbeResult:
    """Evaluate a runtime status file for ``startup``, ``readiness``, or ``liveness``."""
    if mode not in DEFAULT_MAX_AGE_SECONDS:
        raise ValueError(f"unsupported probe mode: {mode!r}")

    effective_max_age = (
        DEFAULT_MAX_AGE_SECONDS[mode] if max_age_seconds is None else max_age_seconds
    )
    if not _is_finite_number(effective_max_age) or effective_max_age <= 0.0:
        raise ValueError("max_age_seconds must be a positive finite number")
    if not _is_finite_number(max_future_skew_seconds) or max_future_skew_seconds < 0.0:
        raise ValueError("max_future_skew_seconds must be a non-negative finite number")
    if mode != "readiness" and (require_healthy or max_health_age_seconds is not None):
        raise ValueError(
            "require_healthy and max_health_age_seconds are valid only for readiness probes"
        )
    if max_health_age_seconds is not None and (
        not _is_finite_number(max_health_age_seconds) or max_health_age_seconds <= 0.0
    ):
        raise ValueError("max_health_age_seconds must be a positive finite number")

    raw_bytes, err_code, err_reason = _read_status_bytes(path)
    if raw_bytes is None:
        return ProbeResult(ok=False, mode=mode, code=err_code, reason=err_reason)

    try:
        parsed = json.loads(
            raw_bytes.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_json_object,
        )
    except (UnicodeError, ValueError, RecursionError, InvalidOperation):
        return ProbeResult(
            ok=False,
            mode=mode,
            code="status_file_malformed",
            reason="status file is not valid UTF-8 JSON",
        )

    doc, doc_code, doc_reason = _validate_document(parsed)
    if doc is None:
        return ProbeResult(ok=False, mode=mode, code=doc_code, reason=doc_reason)

    current_now = time.time() if now is None else now
    if not _is_finite_number(current_now):
        raise ValueError("now must be a finite number")
    current_now = float(current_now)
    updated_at = float(doc["updated_at"])
    age_seconds = current_now - updated_at
    health_observed_at: float | None = (
        float(doc["health_observed_at"])
        if doc["health_observed_at"] is not None
        else None
    )
    health_age_seconds = (
        current_now - health_observed_at if health_observed_at is not None else None
    )

    if not math.isfinite(age_seconds) or (
        health_age_seconds is not None and not math.isfinite(health_age_seconds)
    ):
        return ProbeResult(
            ok=False,
            mode=mode,
            code="invalid_document",
            reason="status timestamps exceed the supported age range",
        )

    phase: str = doc["phase"]
    run_id: str = doc["run_id"]
    process_id: int = doc["process_id"]
    health_scope: str = doc["health_scope"]
    runtime_health: str | None = doc["runtime_health"]
    adapters_started: int | None = doc["adapters_started"]
    routes_registered: int | None = doc["startup_routes_registered"]
    routes_blocked: int | None = doc["startup_routes_blocked"]

    def _result(ok: bool, code: str, reason: str) -> ProbeResult:
        return ProbeResult(
            ok=ok,
            mode=mode,
            code=code,
            reason=reason,
            phase=phase,
            run_id=run_id,
            process_id=process_id,
            health_scope=health_scope,
            runtime_health=runtime_health,
            age_seconds=age_seconds,
            health_age_seconds=health_age_seconds,
            adapters_started=adapters_started,
            startup_routes_registered=routes_registered,
            startup_routes_blocked=routes_blocked,
        )

    # Freshness and clock sanity.
    if age_seconds < -max_future_skew_seconds:
        return _result(
            False,
            "status_timestamp_in_future",
            "status heartbeat timestamp is ahead of local clock",
        )
    if age_seconds > effective_max_age:
        return _result(
            False,
            "status_stale",
            "status heartbeat is stale",
        )

    # Container and process lifetime fence.
    if container_start_epoch is not None and updated_at < container_start_epoch:
        return _result(
            False,
            "predates_container_start",
            "status heartbeat predates current container start",
        )

    process_start_epoch: float | None = None
    if process_inspector is not None:
        obs = process_inspector(process_id)
        if obs is not None:
            if obs.alive is None:
                # Neither /proc nor signal 0 could answer on a POSIX host:
                # an exited predecessor must not qualify on an unanswered
                # existence check.
                return _result(
                    False,
                    "process_check_unavailable",
                    "status heartbeat process existence could not be determined",
                )
            if not obs.alive:
                return _result(
                    False,
                    "process_not_running",
                    "status heartbeat process is not running",
                )
            process_start_epoch = obs.start_epoch
            if process_start_epoch is not None and updated_at < process_start_epoch:
                return _result(
                    False,
                    "predates_process_start",
                    "status heartbeat predates current process start",
                )

    if now is None:
        # Freshness re-check on a fresh clock sample: a heartbeat whose age
        # crossed the bound between the first sample and inspection must not
        # pass on the pre-inspection read. Same boundaries, same codes.
        current_now = time.time()
        age_seconds = current_now - updated_at
        health_age_seconds = (
            current_now - health_observed_at if health_observed_at is not None else None
        )
        if age_seconds < -max_future_skew_seconds:
            return _result(
                False,
                "status_timestamp_in_future",
                "status heartbeat timestamp is ahead of local clock",
            )
        if age_seconds > effective_max_age:
            return _result(
                False,
                "status_stale",
                "status heartbeat is stale",
            )

    # Mode-specific evaluation.
    if mode == "liveness":
        if phase == "running":
            return _result(True, "ok", "runtime process heartbeat is current")
        if phase == "stopping":
            return _result(True, "ok", "runtime process is stopping cleanly")
        return _result(
            False,
            f"phase_{phase}",
            _PHASE_REASONS.get(phase, f"runtime phase is {phase}"),
        )

    # Both startup and readiness require running phase and at least one started adapter.
    if phase != "running":
        return _result(
            False,
            f"phase_{phase}",
            _PHASE_REASONS.get(phase, f"runtime phase is {phase}"),
        )
    if adapters_started is None or adapters_started < 1:
        return _result(False, "no_adapters_started", "no adapters have started")

    if mode == "startup":
        return _result(True, "ok", "runtime is running with started adapters")

    # Readiness: usable running bridge (health, startup routes, optional retained health).
    if runtime_health is None:
        return _result(
            False, "runtime_health_unavailable", "runtime health is unavailable"
        )
    if runtime_health == "failed":
        return _result(False, "runtime_health_failed", "runtime health is failed")

    if routes_registered is None or routes_blocked is None:
        return _result(
            False,
            "startup_routes_unavailable",
            "startup route counts are unavailable",
        )
    if routes_registered == 0:
        return _result(
            False,
            "no_startup_routes_registered",
            "no startup routes are registered",
        )
    if routes_blocked > 0:
        if routes_blocked >= routes_registered:
            return _result(
                False,
                "all_startup_routes_blocked",
                "all registered startup routes are blocked",
            )
        return _result(
            False,
            "startup_routes_blocked",
            "registered startup routes are blocked",
        )

    if require_healthy and runtime_health != "healthy":
        return _result(
            False,
            f"runtime_health_{runtime_health}",
            f"runtime health is {runtime_health}",
        )

    if max_health_age_seconds is not None:
        if (
            health_scope != "retained"
            or health_observed_at is None
            or health_age_seconds is None
        ):
            return _result(
                False,
                "retained_health_unavailable",
                "retained adapter health is unavailable",
            )
        if health_age_seconds < -max_future_skew_seconds:
            return _result(
                False,
                "health_timestamp_in_future",
                "retained health observation timestamp is ahead of local clock",
            )
        if health_age_seconds > max_health_age_seconds:
            return _result(
                False,
                "retained_health_stale",
                "retained adapter health observation is stale",
            )
        if (
            container_start_epoch is not None
            and health_observed_at < container_start_epoch
        ) or (
            process_start_epoch is not None and health_observed_at < process_start_epoch
        ):
            return _result(
                False,
                "health_predates_process_start",
                "retained health observation predates current process start",
            )

    if runtime_health == "degraded":
        reason = "runtime is running (degraded health, startup routes unblocked)"
    else:
        reason = "runtime is running with usable startup routes"
    return _result(True, "ok", reason)


def probe_status_file(
    path: Path,
    *,
    mode: ProbeMode,
    max_age_seconds: float | None = None,
    max_future_skew_seconds: float = DEFAULT_MAX_FUTURE_SKEW_SECONDS,
    require_healthy: bool = False,
    max_health_age_seconds: float | None = None,
    check_process_lifetime: bool = True,
    now: float | None = None,
) -> ProbeResult:
    """Evaluate *path* using local container and process lifetime checks by default.

    When *now* is not explicitly supplied, freshness is measured from a clock
    sample taken after the heartbeat is read, so a heartbeat published during
    a slow read is never mistaken for a future timestamp, and it is re-sampled
    after process inspection with the same boundaries and verdict codes, so a
    heartbeat that crossed its age bound during inspection cannot pass on the
    pre-inspection read. A caller-supplied *now* pins the freshness verdict.
    The lifetime fence samples its clocks independently at inspection time.
    """
    container_start_epoch = (
        detect_pid1_start_epoch() if check_process_lifetime else None
    )
    inspector: ProcessInspector | None = (
        inspect_local_process if check_process_lifetime else None
    )
    return evaluate_status_file(
        path,
        mode=mode,
        max_age_seconds=max_age_seconds,
        max_future_skew_seconds=max_future_skew_seconds,
        require_healthy=require_healthy,
        max_health_age_seconds=max_health_age_seconds,
        now=now,
        container_start_epoch=container_start_epoch,
        process_inspector=inspector,
    )
