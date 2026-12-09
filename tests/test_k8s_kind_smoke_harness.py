"""Unit tests for the pure parts of the kind smoke harness.

The harness itself runs only on a GitHub Actions runner with `kind`,
`kubectl`, and `helm` installed; these tests pin its argument building,
output parsing, and polling logic so a red CI run diagnoses behavior and
not syntax.
"""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from scripts.k8s import kind_smoke
from scripts.k8s.kind_smoke import (
    HarnessError,
    Recorder,
    build_helm_release_args,
    cluster_state_args,
    container_started_epoch,
    logging_format_json_config,
    namespace_pss_labels,
    parse_probe_json,
    pod_checksum_config,
    pod_ready,
    pod_restart_count,
    pod_uid,
    poll_until,
    pvc_access_modes,
    read_status_document,
    resource_names,
    split_image,
    sts_init_containers,
    sts_replicas,
    terminated_exit_code,
    validate_sample_config,
    write_artifacts,
)

# ---------------------------------------------------------------------------
# Resource naming and image parsing
# ---------------------------------------------------------------------------


def test_resource_names_derive_from_release() -> None:
    names = resource_names("medre-smoke")
    assert names["pod"] == "medre-smoke-0"
    assert names["statefulset"] == "medre-smoke"
    assert names["pvc"] == "medre-smoke-data"
    assert names["config"] == "medre-smoke-config"


def test_split_image_splits_repository_and_tag() -> None:
    assert split_image("medre:ci") == ("medre", "ci")


def test_split_image_rejects_untagged_reference() -> None:
    with pytest.raises(HarnessError, match="tag"):
        split_image("medre")


# ---------------------------------------------------------------------------
# Helm argument building
# ---------------------------------------------------------------------------


def test_build_helm_release_args_install_shape() -> None:
    args = build_helm_release_args(
        release="medre-smoke",
        chart="deploy/helm/medre",
        namespace="medre-smoke",
        config_file="/tmp/sample.yaml",
        image="medre:ci",
        access_mode="ReadWriteOnce",
        extra_sets=["replicaCount=0"],
        install=True,
    )
    joined = " ".join(args)
    assert args[0:4] == ["helm", "upgrade", "--install", "medre-smoke"]
    assert "deploy/helm/medre" in args
    assert "--namespace medre-smoke" in joined
    # Image fields are strings: a numeric tag must not parse as an int.
    assert "--set-string image.repository=medre" in joined
    assert "--set-string image.tag=ci" in joined
    assert "--set image.pullPolicy=Never" in joined
    assert "--set persistence.accessModes[0]=ReadWriteOnce" in joined
    assert "--set config.create=true" in joined
    assert "--set replicaCount=0" in joined
    assert "--set-file config.inline=/tmp/sample.yaml" in joined
    assert "--wait" in args
    assert "--timeout 300s" in joined


def test_build_helm_release_args_upgrade_has_no_install_flag() -> None:
    args = build_helm_release_args(
        release="medre-smoke",
        chart="deploy/helm/medre",
        namespace="medre-smoke",
        config_file="/tmp/sample.yaml",
        image="medre:ci",
        access_mode="ReadWriteOnce",
        extra_sets=["replicaCount=2"],
        install=False,
    )
    assert "--install" not in args
    assert "--set replicaCount=2" in " ".join(args)


def test_build_helm_release_args_can_skip_wait_for_observed_teardown() -> None:
    args = build_helm_release_args(
        release="medre-smoke",
        chart="deploy/helm/medre",
        namespace="medre-smoke",
        config_file="/tmp/sample.yaml",
        image="medre:ci",
        access_mode="ReadWriteOnce",
        extra_sets=["replicaCount=0"],
        install=False,
        wait=False,
    )
    assert "--wait" not in args
    assert "--timeout" not in args
    assert "--set replicaCount=0" in " ".join(args)


# ---------------------------------------------------------------------------
# Sample configuration validation and mutation
# ---------------------------------------------------------------------------


SAMPLE_CONFIG = """\
runtime:
  name: medre
logging:
  level: INFO
  format: text
storage:
  backend: sqlite
  path: '{state}/medre.sqlite'
adapters:
  matrix:
    matrix_1:
      enabled: true
      adapter_kind: fake
  irc:
    irc_1:
      enabled: true
      adapter_kind: fake
routes:
  sample_bridge:
    enabled: true
"""


def test_validate_sample_config_accepts_fake_inventory() -> None:
    validate_sample_config(SAMPLE_CONFIG)


def test_validate_sample_config_rejects_missing_fake_adapters() -> None:
    without_fakes = SAMPLE_CONFIG.replace("adapter_kind: fake", "adapter_kind: real")
    with pytest.raises(HarnessError, match="fake"):
        validate_sample_config(without_fakes)


def test_validate_sample_config_rejects_non_sqlite_backend() -> None:
    without_sqlite = SAMPLE_CONFIG.replace("backend: sqlite", "backend: memory")
    with pytest.raises(HarnessError, match="sqlite"):
        validate_sample_config(without_sqlite)


def test_logging_format_json_mutates_only_the_logging_block() -> None:
    mutated = logging_format_json_config(SAMPLE_CONFIG)
    assert "format: json" in mutated
    assert "format: text" not in mutated
    assert "backend: sqlite" in mutated
    assert mutated.count("format:") == 1


def test_logging_format_json_requires_a_text_format_line() -> None:
    already_json = SAMPLE_CONFIG.replace("format: text", "format: json")
    with pytest.raises(HarnessError, match="format"):
        logging_format_json_config(already_json)


# ---------------------------------------------------------------------------
# Output parsing
# ---------------------------------------------------------------------------


def test_parse_probe_json_returns_document() -> None:
    document = parse_probe_json(
        json.dumps({"ok": True, "mode": "readiness", "phase": "running"})
    )
    assert document["ok"] is True
    assert document["phase"] == "running"


def test_parse_probe_json_rejects_non_json_output() -> None:
    with pytest.raises(HarnessError, match="probe"):
        parse_probe_json("probe readiness failed [stale]: age=61.0s")


def test_read_status_document_extracts_fence_fields() -> None:
    document = read_status_document(
        json.dumps(
            {
                "schema": "medre.runtime-status.v1",
                "run_id": "a" * 32,
                "updated_at": 1000.0,
                "phase": "running",
            }
        )
    )
    assert document["run_id"] == "a" * 32
    assert document["updated_at"] == 1000.0
    assert document["phase"] == "running"


def test_read_status_document_rejects_unsupported_schema() -> None:
    with pytest.raises(HarnessError, match="schema"):
        read_status_document(
            json.dumps(
                {
                    "schema": "medre.runtime-status.v99",
                    "run_id": "a" * 32,
                    "updated_at": 1000.0,
                    "phase": "running",
                }
            )
        )


# ---------------------------------------------------------------------------
# kubectl JSON extractors
# ---------------------------------------------------------------------------


def _pod_document(**overrides: Any) -> dict[str, Any]:
    pod: dict[str, Any] = {
        "metadata": {
            "uid": "pod-uid-1",
            "annotations": {"checksum/config": "digest-a"},
        },
        "status": {
            "conditions": [{"type": "Ready", "status": "True"}],
            "containerStatuses": [
                {
                    "name": "medre",
                    "restartCount": 0,
                    "state": {
                        "running": {"startedAt": "2026-12-08T00:00:05Z"},
                    },
                }
            ],
        },
    }
    for path, value in overrides.items():
        keys = path.split("__")
        target = pod
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    return pod


def test_pod_ready_reads_conditions() -> None:
    assert pod_ready(_pod_document()) is True
    not_ready = _pod_document(status__conditions=[{"type": "Ready", "status": "False"}])
    assert pod_ready(not_ready) is False
    assert pod_ready({"status": {}}) is False


def test_pod_uid_and_checksum_annotation() -> None:
    assert pod_uid(_pod_document()) == "pod-uid-1"
    assert pod_checksum_config(_pod_document()) == "digest-a"
    assert pod_checksum_config({"metadata": {}}) is None


def test_pod_restart_count_targets_the_medre_container() -> None:
    assert pod_restart_count(_pod_document()) == 0
    restarted = _pod_document(
        status__containerStatuses=[{"name": "medre", "restartCount": 1}]
    )
    assert pod_restart_count(restarted) == 1
    assert pod_restart_count({"status": {}}) == 0


def test_terminated_exit_code_reads_only_current_state() -> None:
    first_instance = _pod_document(
        status__containerStatuses=[
            {
                "name": "medre",
                "restartCount": 0,
                "state": {"terminated": {"exitCode": 0, "reason": "Completed"}},
            }
        ]
    )
    assert terminated_exit_code(first_instance) == 0
    restarted = _pod_document(
        status__containerStatuses=[
            {
                "name": "medre",
                "restartCount": 1,
                "state": {"running": {"startedAt": "2026-12-08T00:00:05Z"}},
                "lastState": {"terminated": {"exitCode": 137, "reason": "Error"}},
            }
        ]
    )
    assert terminated_exit_code(restarted) is None
    assert terminated_exit_code(_pod_document()) is None


def test_container_started_epoch_parses_utc_timestamp() -> None:
    epoch = container_started_epoch(_pod_document())
    assert epoch == pytest.approx(1796688005.0)
    assert container_started_epoch({"status": {}}) is None


def test_pvc_access_modes_and_namespace_labels() -> None:
    pvc = {"spec": {"accessModes": ["ReadWriteOnce"]}}
    assert pvc_access_modes(pvc) == ["ReadWriteOnce"]
    assert pvc_access_modes({}) == []
    namespace = {
        "metadata": {
            "labels": {
                "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/enforce-version": "latest",
            }
        }
    }
    labels = namespace_pss_labels(namespace)
    assert labels["pod-security.kubernetes.io/enforce"] == "restricted"
    assert labels["pod-security.kubernetes.io/enforce-version"] == "latest"


def test_sts_extractors_read_replicas_and_init_containers() -> None:
    sts = {"spec": {"replicas": 1, "template": {"spec": {}}}}
    assert sts_replicas(sts) == 1
    assert sts_init_containers(sts) == []
    with_init = {
        "spec": {
            "replicas": 0,
            "template": {"spec": {"initContainers": [{"name": "init-chown-data"}]}},
        }
    }
    assert sts_replicas(with_init) == 0
    assert sts_init_containers(with_init) == [{"name": "init-chown-data"}]


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_poll_until_returns_value_on_success() -> None:
    clock = _FakeClock()
    observations = [None, None, "ready"]
    ok, value, elapsed = poll_until(
        lambda: observations.pop(0),
        deadline_seconds=30.0,
        interval_seconds=1.0,
        clock=clock.monotonic,
        sleep=clock.sleep,
    )
    assert ok is True
    assert value == "ready"
    assert elapsed == 2.0
    assert clock.sleeps == [1.0, 1.0]


def test_poll_until_returns_last_value_on_deadline() -> None:
    clock = _FakeClock()
    ok, value, elapsed = poll_until(
        lambda: None,
        deadline_seconds=3.0,
        interval_seconds=1.0,
        clock=clock.monotonic,
        sleep=clock.sleep,
    )
    assert ok is False
    assert value is None
    assert elapsed == 3.0
    # The deadline stops the loop: no sleep once the deadline is reached.
    assert clock.sleeps == [1.0, 1.0, 1.0]


# ---------------------------------------------------------------------------
# Assertion recorder and artifacts
# ---------------------------------------------------------------------------


def test_recorder_formats_pass_lines_and_notes() -> None:
    recorder = Recorder()
    recorder.require("scenario-1", "pod ready", True, "Ready=True after 12.0s")
    recorder.note("scenario-1", "image loaded into kind")
    assert recorder.lines == [
        "scenario-1 | PASS | pod ready | Ready=True after 12.0s",
        "scenario-1 | NOTE | image loaded into kind",
    ]
    assert recorder.failures == []


def test_recorder_require_raises_on_failure_after_recording() -> None:
    recorder = Recorder()
    with pytest.raises(HarnessError, match="marker"):
        recorder.require("scenario-3", "marker survives", False, "exit 1")
    assert recorder.lines == ["scenario-3 | FAIL | marker survives | exit 1"]
    assert recorder.failures == ["scenario-3 | FAIL | marker survives | exit 1"]


def test_write_artifacts_writes_named_files(tmp_path: Any) -> None:
    written = write_artifacts(
        tmp_path / "artifacts",
        {"00-harness-report.txt": "line one\n", "nested.txt": "value"},
    )
    assert sorted(path.name for path in written) == [
        "00-harness-report.txt",
        "nested.txt",
    ]
    assert (tmp_path / "artifacts" / "nested.txt").read_text() == "value"


# ---------------------------------------------------------------------------
# Cluster state evidence
# ---------------------------------------------------------------------------


def test_cluster_state_args_cover_namespaced_resources() -> None:
    assert cluster_state_args() == ["get", "all,pvc,events", "-A", "-o", "wide"]


def test_get_json_distinguishes_not_found_from_cluster_error(monkeypatch) -> None:
    calls = []

    def run(command, *, timeout):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(kind_smoke, "run_command", run)
    kubectl = kind_smoke.Kubectl("example")
    assert kubectl.try_get_json(["pod", "bridge-0"]) is None
    assert "--ignore-not-found" in calls[0]

    def unavailable(command, *, timeout):
        return subprocess.CompletedProcess(
            command, 1, stdout="", stderr="API unavailable"
        )

    monkeypatch.setattr(kind_smoke, "run_command", unavailable)
    with pytest.raises(HarnessError, match="API unavailable"):
        kubectl.try_get_json(["pod", "bridge-0"])


def test_probe_json_rejects_verdict_inconsistent_with_exit_status() -> None:
    class KubectlStub:
        def exec_sh(self, pod, script):
            # Everything agrees with exit 1 except `ok`, so the exit/ok
            # comparison is the only reason the verdict can be rejected.
            return 1, '{"ok": true, "mode": "readiness", "code": "status_stale"}', ""

    with pytest.raises(HarnessError, match="disagrees with exit status"):
        kind_smoke.probe_json(KubectlStub(), "bridge-0", "readiness")


def test_poll_until_clips_the_last_sleep():
    clock = _FakeClock()
    assert poll_until(
        lambda: None,
        deadline_seconds=2.5,
        interval_seconds=2.0,
        clock=clock.monotonic,
        sleep=clock.sleep,
    ) == (False, None, 2.5)
    assert clock.sleeps == [2.0, 0.5]


@pytest.mark.parametrize(
    "verdict",
    [
        {"ok": True, "mode": "liveness", "code": "ok"},
        {"ok": True, "mode": "readiness", "code": "status_stale"},
        {"ok": True, "mode": "readiness"},
    ],
)
def test_probe_json_rejects_wrong_mode_or_code(verdict):
    class Stub:
        def exec_sh(self, pod, script):
            return 0, json.dumps(verdict), ""

    with pytest.raises(HarnessError, match="disagrees"):
        kind_smoke.probe_json(Stub(), "bridge-0", "readiness")


# ---------------------------------------------------------------------------
# Scale-down teardown observation (scenario-6 evidence collection)
# ---------------------------------------------------------------------------


TEARDOWN_RUN_ID = "c" * 32
TEARDOWN_MARKER = "medre-smoke-roundtrip"


def _running_pod(**overrides: Any) -> dict[str, Any]:
    return _pod_document(**overrides)


def _terminating_pod(**overrides: Any) -> dict[str, Any]:
    return _pod_document(
        metadata__deletionTimestamp="2026-12-08T00:01:00Z", **overrides
    )


def _terminated_pod(exit_code: int, **overrides: Any) -> dict[str, Any]:
    return _pod_document(
        status__containerStatuses=[
            {
                "name": "medre",
                "restartCount": 0,
                "state": {"terminated": {"exitCode": exit_code, "reason": "Completed"}},
            }
        ],
        **overrides,
    )


def _scripted_reads(*documents: Any):
    remaining = list(documents)

    def read_pod() -> Any:
        if remaining:
            return remaining.pop(0)
        return None

    return read_pod


class _GatedStatusProbe:
    """Status probes that fire only when the pod loop releases them.

    Each stage is ``(gate, outcome)``: the probe serving that stage blocks
    on the gate, signals that it has taken the released outcome, and then
    returns the outcome document or raises the outcome exception. Gates are
    sticky, so a release that lands before the probe arms still fires, and
    every wait is bounded so a lost probe fails the assertion loudly
    instead of hanging the observer.
    """

    def __init__(self, *stages: tuple[threading.Event | None, Any]) -> None:
        self.gates = [gate for gate, _outcome in stages]
        self._stages = list(stages)
        self.picked = [threading.Event() for _ in self._stages]
        self._next = 0

    def read_status(self) -> Any:
        index = self._next
        if index >= len(self._stages):
            return None
        self._next += 1
        gate, outcome = self._stages[index]
        if gate is not None and not gate.wait(timeout=5.0):
            return None
        self.picked[index].set()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _run_observer(
    read_pod,
    read_status=lambda: None,
    *,
    clock=None,
    sleep=None,
    poll_interval: float = 0.05,
    status_interval: float = 0.1,
):
    if clock is None:
        fake = _FakeClock()
        clock = fake.monotonic
        sleep = sleep or fake.sleep
    errors: list[str] = []
    stop = threading.Event()
    started = threading.Event()
    observations: list[dict[str, Any]] = []
    kind_smoke.observe_scale_down(
        read_pod=read_pod,
        read_status=read_status,
        expected_uid="pod-uid-1",
        expected_restart=0,
        expected_run=TEARDOWN_RUN_ID,
        observations=observations,
        stop=stop,
        started=started,
        errors=errors,
        clock=clock,
        sleep=sleep,
        poll_interval=poll_interval,
        status_interval=status_interval,
    )
    return observations, errors, started


def test_observe_scale_down_records_the_exit_before_the_pod_disappears() -> None:
    observations, errors, started = _run_observer(
        _scripted_reads(_running_pod(), _terminating_pod(), _terminated_pod(0))
    )
    assert errors == []
    assert started.is_set()
    assert observations
    assert observations[-1].get("gone") is True
    assert [entry["exit_code"] for entry in observations if "exit_code" in entry] == [0]
    assert any(entry.get("terminating") for entry in observations)
    assert all("t" in entry for entry in observations)


def test_observe_scale_down_makes_one_final_read_after_not_found() -> None:
    observations, errors, _ = _run_observer(
        _scripted_reads(_running_pod(), None, _terminated_pod(0))
    )
    assert errors == []
    assert observations[-1].get("gone") is True
    rechecks = [entry for entry in observations if entry.get("recheck")]
    assert [entry["exit_code"] for entry in rechecks] == [0]


def test_observe_scale_down_marks_gone_when_the_exit_is_never_seen() -> None:
    observations, errors, _ = _run_observer(
        _scripted_reads(_running_pod(), _terminating_pod())
    )
    assert errors == []
    assert observations[-1].get("gone") is True
    assert not any("exit_code" in entry for entry in observations)


@pytest.mark.parametrize(
    "foreign",
    [
        _pod_document(
            status__containerStatuses=[
                {
                    "name": "medre",
                    "restartCount": 1,
                    "state": {"running": {"startedAt": "2026-12-08T00:00:05Z"}},
                }
            ]
        ),
        _pod_document(metadata__uid="pod-uid-2"),
    ],
)
def test_observe_scale_down_rejects_a_foreign_pod_generation(foreign) -> None:
    observations, errors, started = _run_observer(
        _scripted_reads(_running_pod(), foreign)
    )
    assert errors == ["pod or container changed before scale-down completed"]
    assert started.is_set()
    assert not any(entry.get("gone") for entry in observations)


def _status_doc(phase: str) -> dict[str, Any]:
    return {
        "schema": kind_smoke.STATUS_SCHEMA,
        "run_id": TEARDOWN_RUN_ID,
        "phase": phase,
    }


def _release_gate(gate: threading.Event, picked: threading.Event, clock) -> float:
    """Release one probe stage and stamp when the pod loop served it.

    Returns the observer-clock value at the release, taken before the probe
    picks the outcome up: causality on the shared fake clock orders every
    downstream stamp at or after this value, regardless of thread timing.
    """
    released_at = round(clock(), 3)
    gate.set()
    assert picked.wait(timeout=5.0), "released probe stage never ran"
    return released_at


def test_observe_scale_down_records_phases_only_for_the_observed_run() -> None:
    terminating = _terminating_pod()
    terminated = _terminated_pod(0)
    script = [_running_pod(), _running_pod(), terminating, terminated]

    other_run = {
        "schema": kind_smoke.STATUS_SCHEMA,
        "run_id": "other-run",
        "phase": "stopped",
    }
    fake = _FakeClock()
    releases: dict[str, float] = {}
    probe = _GatedStatusProbe(
        (None, other_run),
        (threading.Event(), _status_doc("stopping")),
        (threading.Event(), _status_doc("stopped")),
    )

    def read_pod() -> Any:
        doc = script.pop(0) if script else None
        if doc is terminating:
            releases["terminating"] = _release_gate(
                probe.gates[1], probe.picked[1], fake.monotonic
            )
        elif doc is terminated:
            releases["terminated"] = _release_gate(
                probe.gates[2], probe.picked[2], fake.monotonic
            )
        return doc

    observations, errors, _ = _run_observer(
        read_pod, probe.read_status, clock=fake.monotonic, sleep=fake.sleep
    )
    assert errors == []
    assert any(entry.get("terminating") for entry in observations)

    # The predecessor's heartbeat is filtered: only the observed run's
    # phases are recorded, in observation order, and the gone marker still
    # stages last, which is what teardown reads back.
    phases = [entry for entry in observations if "phase" in entry]
    assert [entry["phase"] for entry in phases] == ["stopping", "stopped"]
    gone = observations[-1]
    assert gone.get("gone") is True

    # Each phase record is tied to the pod event that released its probe:
    # the stopping heartbeat is probed after the terminating object was
    # served and before the terminated object was served; the stopped
    # heartbeat after that, and before the gone marker.
    assert releases["terminating"] <= phases[0]["t"] <= releases["terminated"]
    assert releases["terminated"] <= phases[1]["t"] <= gone["t"]


def test_observe_scale_down_tolerates_status_probe_failures() -> None:
    terminating = _terminating_pod()
    terminated = _terminated_pod(0)
    script = [_running_pod(), _running_pod(), terminating, terminated]

    fake = _FakeClock()
    releases: dict[str, float] = {}
    probe = _GatedStatusProbe(
        (threading.Event(), RuntimeError("exec against the dying container failed")),
        (threading.Event(), _status_doc("stopped")),
    )

    def read_pod() -> Any:
        doc = script.pop(0) if script else None
        if doc is terminating:
            releases["terminating"] = _release_gate(
                probe.gates[0], probe.picked[0], fake.monotonic
            )
        elif doc is terminated:
            releases["terminated"] = _release_gate(
                probe.gates[1], probe.picked[1], fake.monotonic
            )
        return doc

    observations, errors, _ = _run_observer(
        read_pod, probe.read_status, clock=fake.monotonic, sleep=fake.sleep
    )
    assert errors == []

    # The failed probe leaves no record and the next probe still lands,
    # probed after the terminated object was served and before the gone
    # marker.
    phases = [entry for entry in observations if "phase" in entry]
    assert [entry["phase"] for entry in phases] == ["stopped"]
    gone = observations[-1]
    assert gone.get("gone") is True
    assert releases["terminated"] <= phases[0]["t"] <= gone["t"]


def test_observe_scale_down_records_the_clock_baseline_for_measurement() -> None:
    fake = _FakeClock()
    timeline: dict[str, float] = {}
    errors: list[str] = []
    stop = threading.Event()
    started = threading.Event()
    observations: list[dict[str, Any]] = []
    kind_smoke.observe_scale_down(
        read_pod=_scripted_reads(_running_pod(), None),
        read_status=lambda: None,
        expected_uid="pod-uid-1",
        expected_restart=0,
        expected_run=TEARDOWN_RUN_ID,
        observations=observations,
        stop=stop,
        started=started,
        errors=errors,
        clock=fake.monotonic,
        sleep=fake.sleep,
        timeline=timeline,
    )
    assert errors == []
    assert observations[-1]["gone"] is True
    # The caller measures the grace-period deadline at the observed
    # deletion, so thread cleanup after the pod disappeared cannot inflate
    # it, and the artifact's relative stamp describes that same instant.
    assert timeline["begin"] == 0.0
    assert timeline["begin"] + observations[-1]["t"] == pytest.approx(
        timeline["gone"], abs=0.001
    )
    assert timeline["gone"] <= fake.monotonic()


def test_try_get_json_can_bound_the_request_timeout(monkeypatch) -> None:
    commands: list[list[str]] = []

    def run(command, *, timeout):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(kind_smoke, "run_command", run)
    kubectl = kind_smoke.Kubectl("example")
    assert kubectl.try_get_json(["pod", "bridge-0"], request_timeout=5.0) is None
    assert "--request-timeout" in commands[0]
    assert "5s" in commands[0]
    kubectl.try_get_json(["pod", "bridge-0"])
    assert "--request-timeout" not in commands[1]


def test_read_status_file_bounds_the_exec_timeout(monkeypatch) -> None:
    timeouts: list[float] = []

    def run(command, *, timeout, input_text=None):
        timeouts.append(timeout)
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="")

    monkeypatch.setattr(kind_smoke, "run_command", run)
    kubectl = kind_smoke.Kubectl("example")
    assert kubectl.read_status_file("bridge-0", timeout=5.0) is None
    assert timeouts[-1] == 5.0


class _ScenarioKubectl:
    """Scripted cluster: one pod lifecycle plus probe and marker verdicts."""

    def __init__(self, pod_reads, statuses, events):
        self.namespace = "medre-smoke"
        self._pod_reads = list(pod_reads)
        self._statuses = list(statuses)
        self._events = events

    def _event(self, name: str) -> None:
        self._events.append(name)

    def get_json(self, args, timeout=30.0):
        # The setup lookup happens before the observer exists; naming it
        # distinctly keeps the scale-ordering assertion from being
        # satisfied by this call alone.
        self._event("setup-read")
        return _running_pod()

    def try_get_json(self, args, timeout=30.0, request_timeout=None):
        self._event("observer-read")
        if args[0] == "pvc":
            return {"metadata": {"name": args[1]}}
        if self._pod_reads:
            return self._pod_reads.pop(0)
        return None

    def exec_sh(self, pod, script, timeout=30.0):
        if script.startswith("medre probe"):
            verdict = {
                "ok": True,
                "mode": "readiness",
                "code": "ok",
                "run_id": TEARDOWN_RUN_ID,
            }
            return 0, json.dumps(verdict), ""
        return 0, TEARDOWN_MARKER, ""

    def read_status_file(self, pod, timeout=30.0):
        if self._statuses:
            return self._statuses.pop(0)
        return None


def _teardown_scenario(monkeypatch, tmp_path, pod_reads, statuses):
    events: list[str] = []
    kubectl = _ScenarioKubectl(pod_reads, statuses, events)

    def fake_helm(args):
        events.append("helm")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    def fake_run(command, *, timeout, input_text=None):
        events.append("run")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(kind_smoke, "helm", fake_helm)
    monkeypatch.setattr(kind_smoke, "run_command", fake_run)
    recorder = Recorder()
    bundle = kind_smoke.EvidenceBundle(tmp_path / "artifacts")
    names = kind_smoke.resource_names("medre-smoke")

    def scenario() -> None:
        kind_smoke.scenario_scale_zero_and_restore(
            kubectl,
            recorder,
            names,
            names["pod"],
            bundle,
            release="medre-smoke",
            chart="deploy/helm/medre",
            config_file="sample.yaml",
            image="medre:ci",
            access_mode="ReadWriteOnce",
            marker=TEARDOWN_MARKER,
        )

    return recorder, bundle, events, scenario


def test_scenario_scale_zero_collects_the_terminating_exit(
    monkeypatch, tmp_path
) -> None:
    pod_reads = [
        _running_pod(),
        _terminating_pod(),
        _terminated_pod(0),
        None,
        None,
        _pod_document(metadata__uid="pod-uid-2"),
        None,
    ]
    # No status observations: the observed exit 0 alone proves the clean
    # shutdown, so this test pins exactly that path.
    recorder, bundle, events, scenario = _teardown_scenario(
        monkeypatch, tmp_path, pod_reads, []
    )
    scenario()
    assert recorder.failures == []
    assert any(
        line.startswith(
            "scenario-6-rollover-scale | PASS | scale to zero terminates the pod "
            "within the grace period"
        )
        for line in recorder.lines
    )
    assert (
        "scenario-6-rollover-scale | PASS | SIGTERM ends the runtime cleanly "
        "(exit 0 or stopped heartbeat observed) | exit codes=[0] phases=[]"
    ) in recorder.lines
    # The observer's baseline sample, not the setup lookup, precedes the
    # scale command itself.
    assert events.index("observer-read") < events.index("helm")
    assert events.index("setup-read") < events.index("observer-read")
    staged = json.loads(bundle.files["scale-down-observations.json"])
    assert staged[-1]["gone"] is True
    assert any(entry.get("exit_code") == 0 for entry in staged)


def test_scenario_scale_zero_still_fails_without_an_observed_exit(
    monkeypatch, tmp_path
) -> None:
    pod_reads = [_running_pod(), None, None]
    recorder, bundle, events, scenario = _teardown_scenario(
        monkeypatch, tmp_path, pod_reads, []
    )
    with pytest.raises(HarnessError, match="SIGTERM ends the runtime cleanly"):
        scenario()
    assert recorder.lines[-1] == (
        "scenario-6-rollover-scale | FAIL | SIGTERM ends the runtime cleanly "
        "(exit 0 or stopped heartbeat observed) | exit codes=[] phases=[]"
    )
    assert any(
        line.startswith(
            "scenario-6-rollover-scale | PASS | scale to zero terminates the pod "
            "within the grace period"
        )
        for line in recorder.lines
    )
    staged = json.loads(bundle.files["scale-down-observations.json"])
    assert staged[-1]["gone"] is True
    assert not any("exit_code" in entry for entry in staged)


def test_main_reports_a_rejected_config_without_collecting_it(
    tmp_path: Path, monkeypatch
) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("configuration refusal contacted Kubernetes")

    monkeypatch.setattr(kind_smoke, "run_command", unexpected)
    config = tmp_path / "sample-config.yaml"
    config.write_text(
        "runtime:\n  name: live\nstorage:\n  backend: memory\n", encoding="utf-8"
    )
    artifacts = tmp_path / "artifacts"
    exit_code = kind_smoke.main(
        [
            "--config-file",
            str(config),
            "--artifact-dir",
            str(artifacts),
        ]
    )
    assert exit_code == 1
    assert not (artifacts / "sample-config.yaml").exists()
    report = (artifacts / "00-harness-report.txt").read_text(encoding="utf-8")
    assert "sample config declares no fake adapters" in report
