"""Ephemeral kind cluster smoke test for the canonical MEDRE Helm chart.

Runs on a GitHub Actions runner where `kind`, `kubectl`, and `helm` are
already installed and a cluster already exists. The harness deploys the
chart into a Pod Security Standards `restricted` namespace using the
repository's SDK-free fake adapters and proves, in order:

1. Scheduling and probes: the pod becomes Ready on chart defaults, the
   in-cluster `medre probe` reports `running`, and the SQLite state file
   under /data is owned and writable by UID 1000 with no root
   initContainer.
2. One active writer: the chart refuses `replicaCount: 2` at upgrade
   time and no second pod ever runs.
3. Data persistence: a marker written under /data survives a
   config-triggered pod replacement, and the replacement rolls the pod
   in ordered fashion back to Ready.
4. Stale heartbeat fence: the replacement container rejects a replay of
   its predecessor's fresh `running` status with the process checks enabled.
5. Dependency outage without a liveness restart: not covered. The fake
   adapters report deterministic health and offer no honest failure
   injection for a steady-state `medre run`; the harness refuses to
   fake it.
6. Rollover, SIGTERM, scale to zero and restore: `replicaCount: 0`
   terminates cleanly within the grace period, the PVC is retained,
   scaling back to 1 becomes Ready with the data intact, and uninstall
   leaves the PVC behind because of the keep policy.
7. Storage access mode: the documented `ReadWriteOnce` fallback on
   kind. No driver here supports `ReadWriteOncePod` exclusivity, so
   nothing in this harness claims it.

Everything is deterministic: `kubectl wait` and bounded polling only,
no sleeps of fixed length for synchronization. Every assertion prints
one evidence line, and any failure leaves a self-contained artifact
directory for remote debugging.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

STATUS_SCHEMA = "medre.runtime-status.v1"
STATUS_FILE_PATH = "/run/medre/runtime.json"
CONTAINER_NAME = "medre"
USER_UID = 1000
READY_TIMEOUT_SECONDS = 300
HELM_TIMEOUT_SECONDS = 300
SCALE_ZERO_TIMEOUT_SECONDS = 120
TERMINATION_DEADLINE_SECONDS = 90
TERMINATION_GRACE_SECONDS = 45
TERMINATION_SLACK_SECONDS = 15
TEARDOWN_POLL_INTERVAL_SECONDS = 0.05
TEARDOWN_STATUS_INTERVAL_SECONDS = 1.0
TEARDOWN_STATUS_EXEC_TIMEOUT_SECONDS = 5.0
TEARDOWN_STATUS_JOIN_SECONDS = 15.0
TEARDOWN_REQUEST_TIMEOUT_SECONDS = 5.0
TEARDOWN_READ_TIMEOUT_SECONDS = 10.0
TEARDOWN_OBSERVER_START_TIMEOUT_SECONDS = 10.0
UNINSTALL_TIMEOUT_SECONDS = 120
SCENARIO_5_NAME = "scenario-5-dependency-outage"


class HarnessError(Exception):
    """A scenario assertion or an unrecoverable harness step failed."""


# ---------------------------------------------------------------------------
# Pure helpers: naming, argument building, parsing
# ---------------------------------------------------------------------------


def resource_names(release: str) -> dict[str, str]:
    """Name every cluster object the chart renders for one release.

    The helm fullname helper collapses to the release name when it
    already contains the chart name and appends the chart name
    otherwise, so the harness derives both spellings the same way.
    """
    fullname = release if "medre" in release else f"{release}-medre"
    return {
        "pod": f"{fullname}-0",
        "statefulset": fullname,
        "pvc": f"{fullname}-data",
        "config": f"{fullname}-config",
    }


def split_image(image: str) -> tuple[str, str]:
    """Split an image reference into repository and tag.

    The chart requires a tag or digest and never falls back to the
    appVersion, so an untagged reference is a harness configuration
    error rather than a silent default.
    """
    if ":" not in image.rpartition("/")[2]:
        raise HarnessError(f"image reference needs an explicit tag: {image!r}")
    repository, _, tag = image.rpartition(":")
    return repository, tag


def build_helm_release_args(
    *,
    release: str,
    chart: str,
    namespace: str,
    config_file: str,
    image: str,
    access_mode: str,
    extra_sets: list[str],
    install: bool,
    wait: bool = True,
) -> list[str]:
    """Assemble one helm upgrade invocation for the smoke release.

    wait=False applies without --wait so the harness can observe the
    teardown itself; helm --wait would hide the termination inside its
    own polling and the SIGTERM evidence would never be seen.
    """
    repository, tag = split_image(image)
    # Image fields are strings: --set parses a numeric tag like 123 as an
    # integer and the chart schema rejects the image before scheduling.
    string_sets = [
        f"image.repository={repository}",
        f"image.tag={tag}",
    ]
    typed_sets = [
        "image.pullPolicy=Never",
        f"persistence.accessModes[0]={access_mode}",
        "config.create=true",
        *extra_sets,
    ]
    args = ["helm", "upgrade"]
    if install:
        args.append("--install")
    args += [release, chart, "--namespace", namespace]
    for item in string_sets:
        args += ["--set-string", item]
    for item in typed_sets:
        args += ["--set", item]
    args += ["--set-file", f"config.inline={config_file}"]
    if wait:
        args += ["--wait", "--timeout", f"{HELM_TIMEOUT_SECONDS}s"]
    return args


def helm_template_args(
    *,
    release: str,
    chart: str,
    namespace: str,
    config_file: str,
    image: str,
    access_mode: str,
    extra_sets: list[str],
) -> list[str]:
    """Render the same values offline for the artifact bundle."""
    upgrade = build_helm_release_args(
        release=release,
        chart=chart,
        namespace=namespace,
        config_file=config_file,
        image=image,
        access_mode=access_mode,
        extra_sets=extra_sets,
        install=False,
    )
    rendered = ["helm", "template", *upgrade[2:]]
    for flag in ("--wait", "--timeout", f"{HELM_TIMEOUT_SECONDS}s"):
        rendered.remove(flag)
    return rendered


def validate_sample_config(text: str) -> None:
    """The generated sample must exercise fakes on the sqlite backend."""
    if "adapter_kind: fake" not in text:
        raise HarnessError(
            "sample config declares no fake adapters; refusing to touch a live service"
        )
    if "backend: sqlite" not in text:
        raise HarnessError("sample config does not select the sqlite storage backend")


def logging_format_json_config(text: str) -> str:
    """Change only the logging format so checksum/config rolls the pod."""
    marker = "\n  format: text\n"
    if text.count(marker) != 1:
        raise HarnessError(
            "sample config has no unique 'format: text' line to switch to json"
        )
    return text.replace(marker, "\n  format: json\n", 1)


def parse_probe_json(stdout: str) -> dict[str, Any]:
    """Parse one `medre probe --json` output document."""
    try:
        document = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise HarnessError(f"probe output is not JSON: {stdout[:200]!r}") from error
    if not isinstance(document, dict) or "ok" not in document or "mode" not in document:
        raise HarnessError(f"probe output lacks probe fields: {stdout[:200]!r}")
    return document


def read_status_document(text: str) -> dict[str, Any]:
    """Parse a runtime status heartbeat, rejecting unsupported schemas."""
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise HarnessError(f"status file is not JSON: {text[:200]!r}") from error
    if not isinstance(document, dict) or document.get("schema") != STATUS_SCHEMA:
        raise HarnessError(f"unsupported status schema: {text[:200]!r}")
    return document


def pod_ready(pod: dict[str, Any]) -> bool:
    for condition in pod.get("status", {}).get("conditions", []):
        if condition.get("type") == "Ready":
            return condition.get("status") == "True"
    return False


def pod_uid(pod: dict[str, Any]) -> str:
    return str(pod.get("metadata", {}).get("uid", ""))


def pod_checksum_config(pod: dict[str, Any]) -> str | None:
    annotation = pod.get("metadata", {}).get("annotations", {}).get("checksum/config")
    return str(annotation) if annotation else None


def _medre_container_status(pod: dict[str, Any]) -> dict[str, Any]:
    statuses = pod.get("status", {}).get("containerStatuses", [])
    for status in statuses:
        if status.get("name") == CONTAINER_NAME:
            return status
    return statuses[0] if statuses else {}


def pod_restart_count(pod: dict[str, Any]) -> int:
    return int(_medre_container_status(pod).get("restartCount", 0))


def terminated_exit_code(pod: dict[str, Any]) -> int | None:
    """Exit code of the current container, never a preceding restart."""
    terminated = _medre_container_status(pod).get("state", {}).get("terminated")
    if isinstance(terminated, dict) and "exitCode" in terminated:
        return int(terminated["exitCode"])
    return None


def container_started_epoch(pod: dict[str, Any]) -> float | None:
    started_at = (
        _medre_container_status(pod)
        .get("state", {})
        .get("running", {})
        .get("startedAt")
    )
    if not isinstance(started_at, str):
        return None
    try:
        moment = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.timestamp()


def pvc_access_modes(pvc: dict[str, Any]) -> list[str]:
    return list(pvc.get("spec", {}).get("accessModes", []))


def namespace_pss_labels(namespace: dict[str, Any]) -> dict[str, str]:
    labels = namespace.get("metadata", {}).get("labels", {})
    return {
        key: str(value)
        for key, value in labels.items()
        if key.startswith("pod-security.kubernetes.io/")
    }


def sts_replicas(statefulset: dict[str, Any]) -> int:
    return int(statefulset.get("spec", {}).get("replicas") or 0)


def sts_init_containers(statefulset: dict[str, Any]) -> list[Any]:
    return list(
        statefulset.get("spec", {})
        .get("template", {})
        .get("spec", {})
        .get(
            "initContainers",
            [],
        )
    )


def cluster_state_args() -> list[str]:
    """The one cluster-wide evidence dump the failure artifact carries."""
    return ["get", "all,pvc,events", "-A", "-o", "wide"]


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


def poll_until(
    observe: Callable[[], Any],
    *,
    deadline_seconds: float,
    interval_seconds: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, Any, float]:
    """Observe until truthy or the deadline passes; never sleep past it."""
    start = clock()
    while True:
        value = observe()
        if value:
            return True, value, clock() - start
        elapsed = clock() - start
        if elapsed >= deadline_seconds:
            return False, value, elapsed
        sleep(min(interval_seconds, deadline_seconds - elapsed))


def observe_scale_down(
    *,
    read_pod: Callable[[], Any],
    read_status: Callable[[], Any],
    expected_uid: str,
    expected_restart: int,
    expected_run: str,
    observations: list[dict[str, Any]],
    stop: threading.Event,
    started: threading.Event,
    errors: list[str],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    poll_interval: float = TEARDOWN_POLL_INTERVAL_SECONDS,
    status_interval: float = TEARDOWN_STATUS_INTERVAL_SECONDS,
    timeline: dict[str, float] | None = None,
) -> None:
    """Sample the pod from before the scale command until it disappears.

    The tight loop reads only the pod object, records every sample with a
    timestamp, and never performs an in-cluster exec: a slow exec against
    the dying container cannot blind the sampler across the window where
    the kubelet publishes the terminated status just before removing the
    object. Heartbeat phases are probed on a separate cadence and recorded
    only when they carry the observed run. A not-found pod gets one
    immediate final read because the API can still serve the object
    during its deletion grace. An exit that was never observed stays a
    failure: this function only collects what the assertions judge.
    When *timeline* is given, ``timeline["begin"]`` records the observer's
    first clock sample so entry timestamps convert to caller-clock values,
    and ``timeline["gone"]`` records the observed deletion on that clock.
    """
    begin = clock()
    if timeline is not None:
        timeline["begin"] = begin

    def stamp() -> float:
        return round(clock() - begin, 3)

    pod_entries: list[dict[str, Any]] = []
    phase_entries: list[dict[str, Any]] = []
    gone_seen = threading.Event()
    status_stop = threading.Event()

    def probe_status() -> None:
        next_probe = begin
        while not status_stop.is_set() and not gone_seen.is_set():
            delay = next_probe - clock()
            if delay > 0:
                sleep(min(status_interval, delay))
                continue
            next_probe = clock() + status_interval
            try:
                live = read_status()
            except Exception:
                continue
            if (
                isinstance(live, dict)
                and live.get("run_id") == expected_run
                and live.get("phase") in ("stopping", "stopped")
            ):
                phase_entries.append({"t": stamp(), "phase": live["phase"]})

    status_thread = threading.Thread(target=probe_status, daemon=True)
    status_thread.start()

    first_sample = True
    while not stop.is_set():
        try:
            current = read_pod()
        except (HarnessError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
            started.set()
            errors.append(str(exc))
            break
        if first_sample:
            started.set()
            first_sample = False
        recheck = False
        if current is None:
            try:
                current = read_pod()
            except (
                HarnessError,
                json.JSONDecodeError,
                subprocess.TimeoutExpired,
            ) as exc:
                errors.append(str(exc))
                break
            if current is None:
                # One clock sample stamps the entry and the timeline, so the
                # caller measures the deletion without reconstructing it from
                # a rounded relative stamp.
                gone_at = clock()
                pod_entries.append({"gone": True, "t": round(gone_at - begin, 3)})
                if timeline is not None:
                    timeline["gone"] = gone_at
                gone_seen.set()
                break
            recheck = True
        if (
            pod_uid(current) != expected_uid
            or pod_restart_count(current) != expected_restart
        ):
            errors.append("pod or container changed before scale-down completed")
            break
        entry: dict[str, Any] = {"t": stamp()}
        if recheck:
            entry["recheck"] = True
        exit_code = terminated_exit_code(current)
        if exit_code is not None:
            entry["exit_code"] = exit_code
        if current.get("metadata", {}).get("deletionTimestamp"):
            entry["terminating"] = True
        pod_entries.append(entry)
        sleep(poll_interval)

    status_stop.set()
    status_thread.join(timeout=TEARDOWN_STATUS_JOIN_SECONDS)
    # Phase entries stage first so the gone marker stays the final
    # observation, which is what the teardown assertions read back.
    observations.extend(phase_entries)
    observations.extend(pod_entries)


# ---------------------------------------------------------------------------
# Assertion recording
# ---------------------------------------------------------------------------


class Recorder:
    """Collect one evidence line per assertion for the report artifact."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failures: list[str] = []

    def note(self, scenario: str, text: str) -> None:
        self.lines.append(f"{scenario} | NOTE | {text}")

    def require(self, scenario: str, name: str, ok: bool, evidence: str = "") -> None:
        suffix = f" | {evidence}" if evidence else ""
        line = f"{scenario} | {'PASS' if ok else 'FAIL'} | {name}{suffix}"
        self.lines.append(line)
        if not ok:
            self.failures.append(line)
            raise HarnessError(line)


def write_artifacts(directory: Path, files: dict[str, str]) -> list[Path]:
    """Write every artifact file, creating parents; returns sorted paths."""
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in files.items():
        path = directory / name
        path.write_text(content, encoding="utf-8")
        written.append(path)
    return sorted(written)


# ---------------------------------------------------------------------------
# Thin command shell (not unit-tested; exercised only on the runner)
# ---------------------------------------------------------------------------


def run_command(
    command: list[str], *, timeout: float, input_text: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        input=input_text,
        check=False,
    )


class Kubectl:
    def __init__(self, namespace: str) -> None:
        self.namespace = namespace

    def _base(self, args: list[str], namespace: bool = True) -> list[str]:
        command = ["kubectl", *args]
        if namespace:
            command += ["--namespace", self.namespace]
        return command

    def get_json(self, args: list[str], timeout: float = 30.0) -> Any:
        proc = run_command(
            self._base(["get", *args, "--output", "json"]), timeout=timeout
        )
        if proc.returncode != 0:
            raise HarnessError(
                f"kubectl {' '.join(args)} failed: {proc.stderr.strip()[:300]}"
            )
        return json.loads(proc.stdout)

    def try_get_json(
        self,
        args: list[str],
        timeout: float = 30.0,
        request_timeout: float | None = None,
    ) -> Any | None:
        command = self._base(["get", *args, "--ignore-not-found", "--output", "json"])
        if request_timeout is not None:
            command += ["--request-timeout", f"{request_timeout:.0f}s"]
        proc = run_command(command, timeout=timeout)
        if proc.returncode != 0:
            raise HarnessError(
                f"kubectl {' '.join(args)} failed: {proc.stderr.strip()[:300]}"
            )
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def exec_sh(
        self, pod: str, script: str, timeout: float = 30.0
    ) -> tuple[int, str, str]:
        # Built directly rather than through _base: the namespace flag must
        # precede the "--" separator, and _base appends at the end. Anything
        # after "--" is the container command, not a kubectl flag.
        proc = run_command(
            [
                "kubectl",
                "exec",
                pod,
                "--namespace",
                self.namespace,
                "--container",
                CONTAINER_NAME,
                "--",
                "/bin/sh",
                "-c",
                script,
            ],
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def exec_sh_json(self, pod: str, script: str, timeout: float = 30.0) -> Any | None:
        code, stdout, _ = self.exec_sh(pod, script, timeout=timeout)
        if code != 0:
            return None
        try:
            return json.loads(stdout)
        except json.JSONDecodeError:
            return None

    def read_status_file(
        self, pod: str, timeout: float = 30.0
    ) -> dict[str, Any] | None:
        document = self.exec_sh_json(pod, f"cat {STATUS_FILE_PATH}", timeout=timeout)
        if not isinstance(document, dict):
            return None
        return document if document.get("schema") == STATUS_SCHEMA else None

    def logs(self, pod: str, previous: bool = False) -> str:
        args = ["logs", pod, "--container", CONTAINER_NAME]
        if previous:
            args.append("--previous")
        proc = run_command(self._base(args), timeout=30.0)
        return proc.stdout + proc.stderr


def helm(args: list[str]) -> subprocess.CompletedProcess[str]:
    return run_command(args, timeout=HELM_TIMEOUT_SECONDS + 60.0)


def probe_json(
    kubectl: Kubectl,
    pod: str,
    mode: str,
    *,
    options: str = "",
) -> dict[str, Any]:
    """Run the in-cluster probe with the default PID 1 fence.

    Exit 0 and exit 1 are both probe verdicts (pass and fail) and the
    verdict arrives as JSON on stdout. Anything else, including a
    non-JSON stream, is an execution failure that carries the probe's
    stderr for diagnosis.
    """
    code, stdout, stderr = kubectl.exec_sh(pod, f"medre probe {mode} --json {options}")
    if code not in (0, 1):
        raise HarnessError(
            f"medre probe {mode} exec failed (exit {code}): {stderr.strip()[:220]!r}"
        )
    try:
        document = json.loads(stdout)
    except json.JSONDecodeError:
        raise HarnessError(
            f"medre probe {mode} produced no JSON verdict (exit {code}): "
            f"stdout={stdout[:120]!r} stderr={stderr.strip()[:180]!r}"
        ) from None
    if (
        not isinstance(document, dict)
        or document.get("ok") is not (code == 0)
        or document.get("mode") != mode
        or not isinstance(document.get("code"), str)
        or (document["code"] == "ok") != (code == 0)
    ):
        raise HarnessError(
            f"medre probe {mode} verdict disagrees with exit status: {stdout[:160]!r}"
        )
    return document


# ---------------------------------------------------------------------------
# Failure evidence bundle
# ---------------------------------------------------------------------------


class EvidenceBundle:
    """Collects artifact contents while scenarios run; dumped on any failure."""

    def __init__(self, artifact_dir: Path) -> None:
        self.artifact_dir = artifact_dir
        self.files: dict[str, str] = {}

    def put(self, name: str, content: str) -> None:
        self.files[name] = content

    def put_command(self, name: str, command: list[str], timeout: float = 30.0) -> None:
        try:
            proc = run_command(command, timeout=timeout)
            self.files[name] = proc.stdout + proc.stderr
        except Exception as error:  # evidence must never mask the failure
            self.files[name] = f"collection failed: {error}"

    def dump(self) -> list[Path]:
        return write_artifacts(self.artifact_dir, self.files)


def collect_failure_evidence(
    bundle: EvidenceBundle,
    kubectl: Kubectl,
    names: dict[str, str],
    recorder: Recorder,
) -> list[Path]:
    bundle.put_command(
        "cluster-state.txt", ["kubectl", *cluster_state_args()], timeout=60.0
    )
    for name, kind in (
        ("describe-pod.txt", ["pod", names["pod"]]),
        ("describe-pvc.txt", ["pvc", names["pvc"]]),
        ("describe-statefulset.txt", ["statefulset", names["statefulset"]]),
    ):
        bundle.put_command(
            name, ["kubectl", "describe", *kind, "--namespace", kubectl.namespace]
        )
    for name, previous in (
        ("pod-logs-current.txt", False),
        ("pod-logs-previous.txt", True),
    ):
        try:
            bundle.put(name, kubectl.logs(names["pod"], previous=previous))
        except Exception as error:  # evidence must never mask the failure
            bundle.put(name, f"collection failed: {error}")
    return bundle.dump()


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


def create_namespace(
    kubectl: Kubectl, recorder: Recorder, bundle: EvidenceBundle
) -> None:
    manifest = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": kubectl.namespace,
            "labels": {
                "pod-security.kubernetes.io/enforce": "restricted",
                "pod-security.kubernetes.io/enforce-version": "latest",
            },
        },
    }
    proc = run_command(
        ["kubectl", "apply", "-f", "-"],
        timeout=30.0,
        input_text=json.dumps(manifest),
    )
    bundle.put("namespace.json", json.dumps(manifest, indent=2))
    if proc.returncode != 0:
        raise HarnessError(f"namespace apply failed: {proc.stderr.strip()[:300]}")
    observed = namespace_pss_labels(kubectl.get_json(["namespace", kubectl.namespace]))
    recorder.require(
        "scenario-1-scheduling",
        "namespace enforces Pod Security Standard restricted",
        observed.get("pod-security.kubernetes.io/enforce") == "restricted",
        f"labels={json.dumps(observed, sort_keys=True)}",
    )


def scenario_scheduling(
    kubectl: Kubectl,
    recorder: Recorder,
    names: dict[str, str],
    pod: str,
    bundle: EvidenceBundle,
    *,
    release: str,
    chart: str,
    config_file: str,
    image: str,
    access_mode: str,
) -> None:
    scenario = "scenario-1-scheduling"
    install_args = build_helm_release_args(
        release=release,
        chart=chart,
        namespace=kubectl.namespace,
        config_file=config_file,
        image=image,
        access_mode=access_mode,
        extra_sets=[],
        install=True,
    )
    proc = helm(install_args)
    bundle.put(
        "rendered-install.yaml",
        run_command(
            helm_template_args(
                release=release,
                chart=chart,
                namespace=kubectl.namespace,
                config_file=config_file,
                image=image,
                access_mode=access_mode,
                extra_sets=[],
            ),
            timeout=60.0,
        ).stdout,
    )
    if proc.returncode != 0:
        raise HarnessError(f"helm install failed: {proc.stderr.strip()[:400]}")
    recorder.note(
        scenario,
        f"helm install completed: {proc.stdout.strip().splitlines()[0][:120]}",
    )

    ready, _, elapsed = poll_until(
        lambda: pod_ready(kubectl.try_get_json(["pod", pod]) or {}),
        deadline_seconds=READY_TIMEOUT_SECONDS,
        interval_seconds=3.0,
    )
    recorder.require(
        scenario,
        "pod becomes Ready under chart defaults",
        ready,
        f"pod/{pod} Ready=True after {elapsed:.1f}s",
    )

    statefulset = kubectl.get_json(["statefulset", names["statefulset"]])
    recorder.require(
        scenario,
        "statefulset runs with no initContainer",
        not sts_init_containers(statefulset),
        f"initContainers={sts_init_containers(statefulset)}",
    )

    document = probe_json(kubectl, pod, "readiness")
    recorder.require(
        scenario,
        "in-cluster medre probe reports running",
        bool(
            document
            and document.get("ok") is True
            and document.get("phase") == "running"
        ),
        json.dumps(document, sort_keys=True)[:220] if document else "no verdict",
    )

    code, stdout, stderr = kubectl.exec_sh(
        pod,
        "stat -c '%u' /data/state/medre.sqlite; test -w /data/state/medre.sqlite && echo writable",
    )
    lines = stdout.split()
    owned = code == 0 and lines and lines[0] == str(USER_UID)
    recorder.require(
        scenario,
        "sqlite state file owned and writable by UID 1000",
        bool(owned and "writable" in stdout),
        f"stat={stdout.strip()!r} stderr={stderr.strip()[:120]!r}",
    )

    pvc = kubectl.get_json(["pvc", names["pvc"]])
    modes = pvc_access_modes(pvc)
    recorder.require(
        scenario,
        "PVC uses the documented ReadWriteOnce fallback",
        modes == [access_mode],
        f"accessModes={modes}",
    )
    recorder.note(
        scenario,
        "access mode under test is ReadWriteOnce on kind local-path storage; "
        "ReadWriteOncePod exclusivity is not exercised: no driver here supports it",
    )


def scenario_single_writer(
    kubectl: Kubectl,
    recorder: Recorder,
    pod: str,
    *,
    release: str,
    chart: str,
    config_file: str,
    image: str,
    access_mode: str,
) -> None:
    scenario = "scenario-2-single-writer"
    before = kubectl.get_json(["pod", pod])
    upgrade = helm(
        build_helm_release_args(
            release=release,
            chart=chart,
            namespace=kubectl.namespace,
            config_file=config_file,
            image=image,
            access_mode=access_mode,
            extra_sets=["replicaCount=2"],
            install=False,
        )
    )
    recorder.require(
        scenario,
        "chart refuses replicaCount 2 at upgrade time",
        upgrade.returncode != 0 and "replicaCount" in (upgrade.stderr + upgrade.stdout),
        f"helm exit {upgrade.returncode}: {(upgrade.stderr + upgrade.stdout).strip()[:200]!r}",
    )
    after = kubectl.get_json(["pod", pod])
    pods = kubectl.get_json(["pods"])
    recorder.require(
        scenario,
        "no second pod ever ran",
        len(pods.get("items", [])) == 1 and pod_uid(after) == pod_uid(before),
        f"pods={len(pods.get('items', []))} uid_before={pod_uid(before)} uid_after={pod_uid(after)}",
    )


def scenario_persistence_and_rollover(
    kubectl: Kubectl,
    recorder: Recorder,
    names: dict[str, str],
    pod: str,
    bundle: EvidenceBundle,
    *,
    release: str,
    chart: str,
    config_text: str,
    image: str,
    access_mode: str,
) -> tuple[Path, str]:
    scenario = "scenario-3-persistence"
    marker = f"medre-smoke-{uuid.uuid4().hex}"
    code, stdout, stderr = kubectl.exec_sh(
        pod,
        f"printf '%s' '{marker}' > /data/smoke-marker.txt && cat /data/smoke-marker.txt",
    )
    recorder.require(
        scenario,
        "marker written under /data",
        code == 0 and stdout.strip() == marker,
        f"write exit {code} out={stdout.strip()!r} err={stderr.strip()[:120]!r}",
    )
    uid_before = pod_uid(kubectl.get_json(["pod", pod]))
    checksum_before = pod_checksum_config(kubectl.get_json(["pod", pod]))

    upgraded_config = logging_format_json_config(config_text)
    upgrade_file = bundle.artifact_dir.parent / "upgrade-config-logging-json.yaml"
    upgrade_file.parent.mkdir(parents=True, exist_ok=True)
    upgrade_file.write_text(upgraded_config, encoding="utf-8")
    bundle.put("upgrade-config-logging-json.yaml", upgraded_config)

    rollover_exit_codes: list[int] = []

    def rolled() -> dict[str, Any] | None:
        current = kubectl.try_get_json(["pod", pod])
        if current is None:
            return None
        if pod_uid(current) and pod_uid(current) != uid_before:
            return current
        exit_code = terminated_exit_code(current)
        if exit_code is not None:
            rollover_exit_codes.append(exit_code)
        return None

    # Applied without --wait so the harness watches the predecessor's
    # SIGTERM termination itself; helm's own waiting hides it.
    proc = helm(
        build_helm_release_args(
            release=release,
            chart=chart,
            namespace=kubectl.namespace,
            config_file=str(upgrade_file),
            image=image,
            access_mode=access_mode,
            extra_sets=[],
            install=False,
            wait=False,
        )
    )
    bundle.put(
        "rendered-upgrade-json.yaml",
        run_command(
            helm_template_args(
                release=release,
                chart=chart,
                namespace=kubectl.namespace,
                config_file=str(upgrade_file),
                image=image,
                access_mode=access_mode,
                extra_sets=[],
            ),
            timeout=60.0,
        ).stdout,
    )
    if proc.returncode != 0:
        raise HarnessError(
            f"config rollout upgrade failed: {proc.stderr.strip()[:400]}"
        )
    rolled_ok, current, elapsed = poll_until(
        rolled, deadline_seconds=READY_TIMEOUT_SECONDS, interval_seconds=1.0
    )
    recorder.require(
        scenario,
        "checksum/config replaces the pod in ordered fashion",
        rolled_ok and pod_uid(current) != uid_before,
        f"pod uid {uid_before} -> "
        f"{pod_uid(current) if current is not None else 'unobserved'} "
        f"after {elapsed:.1f}s",
    )
    if rollover_exit_codes:
        recorder.require(
            scenario,
            "replaced predecessor exited zero from SIGTERM",
            all(code == 0 for code in rollover_exit_codes),
            f"observed exit codes {sorted(set(rollover_exit_codes))}",
        )
    else:
        recorder.note(
            scenario, "predecessor termination state not observed before deletion"
        )

    ready, _, ready_elapsed = poll_until(
        lambda: pod_ready(kubectl.try_get_json(["pod", pod]) or {}),
        deadline_seconds=READY_TIMEOUT_SECONDS,
        interval_seconds=3.0,
    )
    recorder.require(
        scenario,
        "replacement pod becomes Ready",
        ready,
        f"Ready=True after {ready_elapsed:.1f}s",
    )
    checksum_after = pod_checksum_config(kubectl.get_json(["pod", pod]))
    recorder.require(
        scenario,
        "config checksum annotation changed with the rollout",
        bool(checksum_after) and checksum_after != checksum_before,
        f"checksum {checksum_before} -> {checksum_after}",
    )
    code, stdout, _ = kubectl.exec_sh(pod, "cat /data/smoke-marker.txt")
    recorder.require(
        scenario,
        "marker survives the pod replacement on the PVC",
        code == 0 and stdout.strip() == marker,
        f"exit {code} content={stdout.strip()!r}",
    )
    code, stdout, _ = kubectl.exec_sh(
        pod, "test -s /data/state/medre.sqlite && echo present"
    )
    recorder.require(
        scenario,
        "sqlite state file persists across the replacement",
        code == 0 and "present" in stdout,
        f"exit {code} out={stdout.strip()!r}",
    )
    return upgrade_file, marker


def scenario_stale_heartbeat_fence(
    kubectl: Kubectl,
    recorder: Recorder,
    pod: str,
    bundle: EvidenceBundle,
) -> None:
    scenario = "scenario-4-stale-heartbeat-fence"
    document = probe_json(kubectl, pod, "readiness")
    recorder.require(
        scenario,
        "pod passes readiness before the restart",
        bool(document and document.get("ok") is True),
        json.dumps(document, sort_keys=True)[:200] if document else "no verdict",
    )
    code, predecessor_text, _ = kubectl.exec_sh(pod, f"cat {STATUS_FILE_PATH}")
    if code != 0:
        raise HarnessError(
            "status file unreadable before the restart; cannot test the fence"
        )
    predecessor = read_status_document(predecessor_text)
    bundle.put("predecessor-heartbeat.json", predecessor_text)
    predecessor_run_id = predecessor["run_id"]
    if document.get("run_id") != predecessor_run_id:
        raise HarnessError(
            "readiness and the predecessor heartbeat identify different runs"
        )
    previous_pod = kubectl.get_json(["pod", pod])
    previous_uid = pod_uid(previous_pod)
    previous_restart_count = pod_restart_count(previous_pod)

    code, _, stderr = kubectl.exec_sh(pod, "kill -TERM 1")
    recorder.note(
        scenario,
        f"kill -TERM 1 exit {code} err={stderr.strip()[:120]!r}; the kernel only "
        "delivers handled signals to a namespace's PID 1, so SIGKILL from inside "
        "the container cannot crash it (a real crash's stale running heartbeat is "
        "covered by the probe contract tests instead); SIGTERM reaches the "
        "runtime's handler, the container exits and kubelet restarts it in place",
    )

    restarted, pod_after_restart, _ = poll_until(
        lambda: (
            lambda current: (
                current
                if pod_uid(current) == previous_uid
                and pod_restart_count(current) > previous_restart_count
                and container_started_epoch(current)
                else None
            )
        )(kubectl.try_get_json(["pod", pod]) or {}),
        deadline_seconds=60.0,
        interval_seconds=1.0,
    )
    recorder.require(
        scenario,
        "container restarted inside the same pod",
        bool(restarted),
        f"restartCount={pod_restart_count(pod_after_restart or {})} "
        f"startedAt={container_started_epoch(pod_after_restart or {})}",
    )
    # Replay the exact running observation inside the replacement container.
    # This avoids sampling a race between two reads of the live status file.
    replay_path = "/tmp/medre-smoke-predecessor.json"
    payload = shlex.quote(predecessor_text)
    code, _, _ = kubectl.exec_sh(pod, f"printf '%s' {payload} > {replay_path}")
    if code != 0:
        raise HarnessError("could not stage the predecessor heartbeat")
    code, staged_text, _ = kubectl.exec_sh(pod, f"cat {replay_path}")
    if code != 0 or staged_text != predecessor_text:
        raise HarnessError(
            "staged predecessor heartbeat differs from the captured file"
        )
    options = f"--status-file {replay_path} --max-age 120"
    control = probe_json(
        kubectl, pod, "readiness", options=options + " --no-process-check"
    )
    fenced = probe_json(kubectl, pod, "readiness", options=options)
    bundle.put(
        "restart-probe-verdicts.json",
        json.dumps({"control": control, "fenced": fenced}, indent=2, sort_keys=True),
    )
    recorder.require(
        scenario,
        "the predecessor heartbeat passes freshness and readiness without the process check",
        control.get("ok") is True and control.get("run_id") == predecessor_run_id,
        json.dumps(control, sort_keys=True)[:250],
    )
    recorder.require(
        scenario,
        "the replacement rejects the same heartbeat at the container lifetime fence",
        fenced.get("ok") is False
        and fenced.get("run_id") == predecessor_run_id
        and fenced.get("code") == "predates_container_start",
        json.dumps(fenced, sort_keys=True)[:250],
    )

    ready, _, ready_elapsed = poll_until(
        lambda: pod_ready(kubectl.try_get_json(["pod", pod]) or {}),
        deadline_seconds=READY_TIMEOUT_SECONDS,
        interval_seconds=3.0,
    )
    recorder.require(
        scenario,
        "pod becomes Ready again after the restart",
        ready,
        f"Ready=True after {ready_elapsed:.1f}s",
    )
    final = probe_json(kubectl, pod, "readiness")
    successor_run_id = final.get("run_id")
    recorder.require(
        scenario,
        "post-restart probe reports running on a new run",
        final.get("ok") is True
        and isinstance(successor_run_id, str)
        and successor_run_id != predecessor_run_id,
        f"run_id {predecessor_run_id} -> {successor_run_id}",
    )


def note_outage_boundary(recorder: Recorder) -> None:
    recorder.note(
        SCENARIO_5_NAME,
        "not covered: fake adapters report deterministic health and expose no "
        "failure injection for a steady-state medre run, so a dependency outage "
        "cannot be simulated honestly here; readiness under degraded health and "
        "liveness immunity to degraded health stay unproven in cluster conditions",
    )


def scenario_scale_zero_and_restore(
    kubectl: Kubectl,
    recorder: Recorder,
    names: dict[str, str],
    pod: str,
    bundle: EvidenceBundle,
    *,
    release: str,
    chart: str,
    config_file: str,
    image: str,
    access_mode: str,
    marker: str,
) -> None:
    scenario = "scenario-6-rollover-scale"

    before = kubectl.get_json(["pod", pod])
    expected_uid = pod_uid(before)
    expected_restart = pod_restart_count(before)
    expected_run = probe_json(kubectl, pod, "readiness")["run_id"]
    observations: list[dict[str, Any]] = []
    observer_stop = threading.Event()
    observer_started = threading.Event()
    observer_errors: list[str] = []
    observer_timeline: dict[str, float] = {}

    def read_pod() -> dict[str, Any] | None:
        return kubectl.try_get_json(
            ["pod", pod],
            timeout=TEARDOWN_READ_TIMEOUT_SECONDS,
            request_timeout=TEARDOWN_REQUEST_TIMEOUT_SECONDS,
        )

    observer = threading.Thread(
        target=observe_scale_down,
        kwargs={
            "read_pod": read_pod,
            "read_status": lambda: kubectl.read_status_file(
                pod, timeout=TEARDOWN_STATUS_EXEC_TIMEOUT_SECONDS
            ),
            "expected_uid": expected_uid,
            "expected_restart": expected_restart,
            "expected_run": expected_run,
            "observations": observations,
            "stop": observer_stop,
            "started": observer_started,
            "errors": observer_errors,
            "timeline": observer_timeline,
        },
        daemon=True,
    )
    observer.start()
    # The first sample lands before the scale command is issued, so the
    # terminating window is sampled from its first moment.
    observer_started.wait(timeout=TEARDOWN_OBSERVER_START_TIMEOUT_SECONDS)
    scale_started = time.monotonic()
    try:
        proc = helm(
            build_helm_release_args(
                release=release,
                chart=chart,
                namespace=kubectl.namespace,
                config_file=config_file,
                image=image,
                access_mode=access_mode,
                extra_sets=["replicaCount=0"],
                install=False,
                wait=False,
            )
        )
        bundle.put(
            "rendered-scale-zero.yaml",
            run_command(
                helm_template_args(
                    release=release,
                    chart=chart,
                    namespace=kubectl.namespace,
                    config_file=config_file,
                    image=image,
                    access_mode=access_mode,
                    extra_sets=["replicaCount=0"],
                ),
                timeout=60.0,
            ).stdout,
        )
        if proc.returncode != 0:
            raise HarnessError(
                f"scale-to-zero upgrade failed: {proc.stderr.strip()[:400]}"
            )
        observer.join(timeout=TERMINATION_DEADLINE_SECONDS + 30.0)
    finally:
        observer_stop.set()
        observer.join(timeout=10.0)
    if observer.is_alive():
        raise HarnessError("scale-down observer did not finish within its deadline")
    if observer_errors:
        raise HarnessError(f"could not observe scale-down: {observer_errors[0]}")
    gone = bool(observations) and bool(observations[-1].get("gone"))
    if gone:
        # The deadline is measured at the observed deletion on the
        # observer's monotonic clock: artifact rendering and thread
        # cleanup after the pod disappeared cannot inflate it.
        teardown_elapsed = observer_timeline["gone"] - scale_started
    else:
        teardown_elapsed = time.monotonic() - scale_started
    bundle.put(
        "scale-down-observations.json",
        json.dumps(observations, indent=2, sort_keys=True),
    )
    exit_codes = [
        entry["exit_code"]
        for entry in observations
        if "exit_code" in entry and entry.get("exit_code") is not None
    ]
    phases = [
        entry["phase"]
        for entry in observations
        if entry.get("phase") in ("stopping", "stopped")
    ]
    recorder.require(
        scenario,
        "scale to zero terminates the pod within the grace period",
        gone
        and teardown_elapsed <= TERMINATION_GRACE_SECONDS + TERMINATION_SLACK_SECONDS,
        f"pod deleted after {teardown_elapsed:.1f}s (grace "
        f"{TERMINATION_GRACE_SECONDS}s + {TERMINATION_SLACK_SECONDS}s slack); "
        f"observations={json.dumps(observations[-4:], sort_keys=True)}",
    )
    recorder.require(
        scenario,
        "SIGTERM ends the runtime cleanly (exit 0 or stopped heartbeat observed)",
        all(exit_code == 0 for exit_code in exit_codes)
        and (bool(exit_codes) or "stopped" in phases),
        f"exit codes={sorted(set(exit_codes))} phases={sorted(set(phases))}",
    )
    if phases:
        recorder.note(
            scenario,
            f"status heartbeat captured during teardown at phase {sorted(set(phases))}",
        )

    pvc = kubectl.try_get_json(["pvc", names["pvc"]])
    recorder.require(
        scenario,
        "PVC retained across scale to zero",
        pvc is not None,
        f"pvc/{names['pvc']} present={pvc is not None}",
    )

    proc = helm(
        build_helm_release_args(
            release=release,
            chart=chart,
            namespace=kubectl.namespace,
            config_file=config_file,
            image=image,
            access_mode=access_mode,
            extra_sets=["replicaCount=1"],
            install=False,
        )
    )
    bundle.put(
        "rendered-scale-one.yaml",
        run_command(
            helm_template_args(
                release=release,
                chart=chart,
                namespace=kubectl.namespace,
                config_file=config_file,
                image=image,
                access_mode=access_mode,
                extra_sets=["replicaCount=1"],
            ),
            timeout=60.0,
        ).stdout,
    )
    if proc.returncode != 0:
        raise HarnessError(f"scale-back upgrade failed: {proc.stderr.strip()[:400]}")
    ready, _, ready_elapsed = poll_until(
        lambda: pod_ready(kubectl.try_get_json(["pod", pod]) or {}),
        deadline_seconds=READY_TIMEOUT_SECONDS,
        interval_seconds=3.0,
    )
    recorder.require(
        scenario,
        "scale back to one becomes Ready",
        ready,
        f"Ready=True after {ready_elapsed:.1f}s",
    )
    code, stdout, _ = kubectl.exec_sh(pod, "cat /data/smoke-marker.txt")
    recorder.require(
        scenario,
        "data survives the scale-to-zero round trip",
        code == 0 and stdout.strip() == marker,
        f"exit {code} content={stdout.strip()[:60]!r}",
    )

    proc = run_command(
        [
            "helm",
            "uninstall",
            release,
            "--namespace",
            kubectl.namespace,
            "--wait",
            "--timeout",
            f"{UNINSTALL_TIMEOUT_SECONDS}s",
        ],
        timeout=UNINSTALL_TIMEOUT_SECONDS + 60.0,
    )
    if proc.returncode != 0:
        raise HarnessError(f"helm uninstall failed: {proc.stderr.strip()[:400]}")
    # helm uninstall --wait can return while the workload's cascade
    # deletion is still propagating; the absence check polls bounded.
    absent, _, absent_elapsed = poll_until(
        lambda: kubectl.try_get_json(["pod", pod]) is None,
        deadline_seconds=60.0,
        interval_seconds=1.0,
    )
    recorder.require(
        scenario,
        "uninstall removes the workload",
        absent,
        f"pod/{pod} absent after {absent_elapsed:.1f}s",
    )
    pvc = kubectl.try_get_json(["pvc", names["pvc"]])
    recorder.require(
        scenario,
        "uninstall leaves the PVC behind under the keep policy",
        pvc is not None,
        f"pvc/{names['pvc']} retained after uninstall",
    )
    recorder.note(
        scenario,
        f"grace period {TERMINATION_GRACE_SECONDS}s; predecessor SIGTERM evidence "
        "appears in the scenario-3 rollover only when its exit was observed",
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--release", default="medre-smoke")
    parser.add_argument("--namespace", default="medre-smoke")
    parser.add_argument("--chart", default="deploy/helm/medre")
    parser.add_argument("--image", default="medre:ci")
    parser.add_argument(
        "--config-file",
        required=True,
        help="Path to the generated sample config (medre config sample output)",
    )
    parser.add_argument(
        "--artifact-dir",
        default=".ci-artifacts/kind-smoke",
        help="Directory receiving the debugging bundle on failure",
    )
    parser.add_argument(
        "--access-mode",
        default="ReadWriteOnce",
        help="PVC access mode under test (kind supports the documented ReadWriteOnce fallback)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    artifact_dir = Path(args.artifact_dir)
    bundle = EvidenceBundle(artifact_dir)
    recorder = Recorder()
    names = resource_names(args.release)
    pod = names["pod"]
    kubectl = Kubectl(args.namespace)

    config_text = ""
    failed = False
    try:
        config_text = Path(args.config_file).read_text(encoding="utf-8")
        validate_sample_config(config_text)
        bundle.put("sample-config.yaml", config_text)

        create_namespace(kubectl, recorder, bundle)
        scenario_scheduling(
            kubectl,
            recorder,
            names,
            pod,
            bundle,
            release=args.release,
            chart=args.chart,
            config_file=args.config_file,
            image=args.image,
            access_mode=args.access_mode,
        )
        scenario_single_writer(
            kubectl,
            recorder,
            pod,
            release=args.release,
            chart=args.chart,
            config_file=args.config_file,
            image=args.image,
            access_mode=args.access_mode,
        )
        upgrade_file, marker = scenario_persistence_and_rollover(
            kubectl,
            recorder,
            names,
            pod,
            bundle,
            release=args.release,
            chart=args.chart,
            config_text=config_text,
            image=args.image,
            access_mode=args.access_mode,
        )
        scenario_stale_heartbeat_fence(kubectl, recorder, pod, bundle)
        note_outage_boundary(recorder)
        scenario_scale_zero_and_restore(
            kubectl,
            recorder,
            names,
            pod,
            bundle,
            release=args.release,
            chart=args.chart,
            config_file=str(upgrade_file),
            image=args.image,
            marker=marker,
            access_mode=args.access_mode,
        )
    except HarnessError as error:
        recorder.lines.append(f"harness | FAIL | {error}")
        failed = True
    except Exception as error:  # report, dump evidence, exit non-zero
        recorder.lines.append(f"harness | ERROR | {error}")
        recorder.lines.append(traceback.format_exc())
        failed = True
    finally:
        if failed:
            # A rejected sample config is itself evidence: bundle the content
            # that failed the step before collecting cluster state, so the
            # artifact explains the refusal without cluster access.
            if config_text and "sample-config.yaml" not in bundle.files:
                bundle.put("sample-config.yaml", config_text)
            try:
                collect_failure_evidence(bundle, kubectl, names, recorder)
            except Exception as evidence_error:  # evidence never masks the failure
                bundle.put(
                    "collection-error.txt",
                    f"evidence collection failed: {evidence_error}",
                )
        bundle.put("00-harness-report.txt", "\n".join(recorder.lines) + "\n")
        written = bundle.dump()
        for line in recorder.lines:
            print(line)
        if failed:
            print(
                f"KIND SMOKE FAIL: artifacts written to {artifact_dir}",
                file=sys.stderr,
            )
            print(
                "artifact files: " + ", ".join(path.name for path in written),
                file=sys.stderr,
            )
    if not failed:
        print("KIND SMOKE PASS: every scenario assertion held")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
