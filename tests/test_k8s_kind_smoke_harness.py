"""Unit tests for the pure parts of the kind smoke harness.

The harness itself runs only on a GitHub Actions runner with `kind`,
`kubectl`, and `helm` installed; these tests pin its argument building,
output parsing, and polling logic so a red CI run diagnoses behavior and
not syntax.
"""

from __future__ import annotations

import json
import subprocess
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
    assert "--set image.repository=medre" in joined
    assert "--set image.tag=ci" in joined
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
            return 1, '{"ok": true}', ""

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
