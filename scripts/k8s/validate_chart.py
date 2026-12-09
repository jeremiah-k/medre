"""Docker-only validation for the canonical MEDRE Helm chart.

Runs helm lint, expected-failure renders, positive render variants,
kubeconform schema validation, and structural assertions. Everything
container-related runs in digest-pinned images under an unprivileged
user with capabilities dropped; the host only needs Docker and uv,
which provisions Python and PyYAML from the lockfile.

Validation proves chart rendering and schema conformance only. It does
not prove live cluster behaviour.
"""

from __future__ import annotations

import argparse
import copy
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

# Digest-pinned validation images; renovate.json tracks both references.
HELM_IMAGE = "alpine/helm:4.3.3@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba"
KUBECONFORM_IMAGE = "ghcr.io/yannh/kubeconform:v0.8.0@sha256:faffaf43f95aa6425306e1ab8d6fcad72acb9049158f38e574c085ea1ec0f64e"
KUBECONFORM_VERSIONS = ("1.29.0", "1.32.0")
# Vendored kubeconform schemas (see schemas/README.md): the same
# standalone-strict objects the default upstream location serves, read
# from a read-only mount so validation runs without network access.
KUBECONFORM_SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"
RELEASE_NAME = "medre-val"
# Schema-valid syntactic placeholder for digest-only variants; never used
# to pull anything (helm template runs offline in a no-network container).
PLACEHOLDER_DIGEST = "sha256:" + "0" * 64
INLINE_CONFIG_A = "runtime:\n  name: secret-variant-a\n"
INLINE_CONFIG_B = "runtime:\n  name: secret-variant-b\n"

_LINT_SUMMARY = re.compile(r"(\d+) chart\(s\) failed")


class ValidationFailure(Exception):
    """Raised when a variant or assertion fails; carries a one-line reason."""


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate mapping keys instead of last-wins."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._checked_mappings: set[yaml.MappingNode] = set()

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        if node not in self._checked_mappings:
            seen: set[Any] = set()
            merge_key = object()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    key = merge_key
                else:
                    key = self.construct_object(key_node)
                try:
                    duplicate = key in seen
                except TypeError:
                    raise ValueError(
                        f"unhashable key at line {key_node.start_mark.line + 1}"
                    ) from None
                if duplicate:
                    label = "'<<'" if key is merge_key else repr(key)
                    raise ValueError(
                        f"duplicate mapping key {label} at line {key_node.start_mark.line + 1}"
                    )
                seen.add(key)
            self._checked_mappings.add(node)
        super().flatten_mapping(node)


def load_yaml_strict(text: str) -> Any:
    """Load YAML mapping data, rejecting any duplicate mapping key."""
    return yaml.load(
        text, Loader=_UniqueKeyLoader
    )  # nosec B506 - loader subclasses SafeLoader


def _docker_base() -> list[str]:
    # Map the invoking user into the container so rendered output stays
    # host-owned. A host without POSIX user ids gets the container's own
    # unprivileged user instead.
    user = f"{os.getuid()}:{os.getgid()}" if os.name == "posix" else "1000:1000"
    return [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--user",
        user,
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
    ]


def _run(
    image: str, args: list[str], mounts: list[str], env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    cmd = _docker_base()
    for mount in mounts:
        cmd += ["-v", mount]
    for key, value in env.items():
        cmd += ["-e", f"{key}={value}"]
    cmd += [image, *args]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=600, check=False
        )
    except FileNotFoundError as exc:
        raise ValidationFailure(
            "docker CLI not found; chart validation requires Docker"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        tail = "\n".join(stderr.splitlines()[-8:])
        raise ValidationFailure(f"container timed out: {image}\n{tail}") from exc
    return proc


def _helm(
    out_dir: Path, chart_dir: Path, args: list[str]
) -> subprocess.CompletedProcess[str]:
    mounts = [f"{chart_dir}:/chart:ro", f"{out_dir}:/out"]
    env = {
        "HELM_CACHE_HOME": "/out/helm-cache",
        "HELM_CONFIG_HOME": "/out/helm-config",
        "HELM_DATA_HOME": "/out/helm-data",
    }
    return _run(HELM_IMAGE, args, mounts, env)


def _kubeconform(
    out_dir: Path, target: str, version: str, schema_dir: Path
) -> subprocess.CompletedProcess[str]:
    mounts = [f"{out_dir}:/out", f"{schema_dir}:/schemas:ro"]
    env = {"HOME": "/out"}
    args = [
        "-strict",
        "-summary",
        "-schema-location",
        "/schemas",
        "-kubernetes-version",
        version,
        target,
    ]
    return _run(KUBECONFORM_IMAGE, args, mounts, env)


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as stream:
        try:
            data = load_yaml_strict(stream.read())
        except (ValueError, yaml.YAMLError) as error:
            raise ValidationFailure(f"{path}: {error}") from error
    return data if isinstance(data, dict) else {}


def _merge(base: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    delta = copy.deepcopy(delta)
    for key, value in delta.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _prepare(
    defaults: dict[str, Any],
    delta: dict[str, Any],
    *,
    fill_image: bool = True,
    fill_config: bool = True,
) -> dict[str, Any]:
    values = _merge(defaults, delta)
    # The documented operator minimum: an image pin and a config source.
    # Bare chart defaults are intentionally not renderable, so fills are
    # applied per knob and can be withheld to test a specific rejection.
    if fill_image:
        image = values.setdefault("image", {})
        if not image.get("tag") and not image.get("digest"):
            image["tag"] = "0.0.0-dev"
    if fill_config:
        config = values.setdefault("config", {})
        if not config.get("create") and not config.get("existingName"):
            config["existingName"] = "medre-config"
    return values


def _write_values(out_dir: Path, name: str, values: dict[str, Any]) -> str:
    path = out_dir / f"{name}-values.yaml"
    with path.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(values, stream, sort_keys=False)
    return f"/out/{path.name}"


def _render(
    out_dir: Path, chart_dir: Path, name: str, values: dict[str, Any]
) -> list[dict[str, Any]]:
    target = out_dir / name
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    values_ref = _write_values(out_dir, name, values)
    proc = _helm(
        out_dir,
        chart_dir,
        [
            "template",
            RELEASE_NAME,
            "/chart",
            "-f",
            values_ref,
            "--output-dir",
            f"/out/{name}",
        ],
    )
    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        tail = "\n".join(output.splitlines()[-12:])
        raise ValidationFailure(f"render {name} failed\n{tail}")
    docs: list[dict[str, Any]] = []
    for manifest in sorted(target.rglob("*.yaml")):
        try:
            loaded = list(
                yaml.load_all(
                    manifest.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader
                )
            )
        except (ValueError, yaml.YAMLError) as error:
            raise ValidationFailure(f"{manifest}: {error}") from error
        docs.extend(doc for doc in loaded if isinstance(doc, dict))
    if not docs:
        raise ValidationFailure(f"render {name} produced no manifests")
    return docs


def _expect_failure(
    out_dir: Path,
    chart_dir: Path,
    name: str,
    values: dict[str, Any],
    markers: tuple[str, ...],
) -> str | None:
    values_ref = _write_values(out_dir, name, values)
    proc = _helm(
        out_dir,
        chart_dir,
        [
            "template",
            RELEASE_NAME,
            "/chart",
            "-f",
            values_ref,
            "--output-dir",
            f"/out/{name}-rendered",
        ],
    )
    output = proc.stdout + proc.stderr
    rendered = list((out_dir / f"{name}-rendered").rglob("*.yaml"))
    if rendered:
        return f"{name}: expected a failed render but manifests were produced"
    if proc.returncode == 0:
        return f"{name}: expected a failed render but helm exited cleanly"
    if not any(marker in output for marker in markers):
        tail = "\n".join(output.splitlines()[-10:])
        return f"{name}: failed with an unexpected reason\n{tail}"
    return None


def _docs_of_kind(docs: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [doc for doc in docs if doc.get("kind") == kind]


def _statefulset(docs: list[dict[str, Any]]) -> dict[str, Any]:
    sts = _docs_of_kind(docs, "StatefulSet")
    if len(sts) != 1:
        raise ValidationFailure(f"expected exactly one StatefulSet, got {len(sts)}")
    return sts[0]


def _container(sts: dict[str, Any]) -> dict[str, Any]:
    for container in sts["spec"]["template"]["spec"]["containers"]:
        if container.get("name") == "medre":
            return container
    raise ValidationFailure("medre container not found in render")


def _env_map(container: dict[str, Any]) -> dict[str, str]:
    env: dict[str, str] = {}
    for entry in container.get("env", []):
        if "value" in entry:
            env[entry["name"]] = entry["value"]
    return env


def _volume(doc: dict[str, Any], name: str) -> dict[str, Any]:
    volumes = doc["spec"]["template"]["spec"].get("volumes", [])
    for volume in volumes:
        if volume.get("name") == name:
            return volume
    raise ValidationFailure(f"volume {name} not found in render")


def _mount(container: dict[str, Any], path: str) -> dict[str, Any]:
    for mount in container.get("volumeMounts", []):
        if mount.get("mountPath") == path:
            return mount
    raise ValidationFailure(f"mount {path} not found in render")


def _pod_annotations(doc: dict[str, Any]) -> dict[str, Any]:
    template = doc["spec"]["template"]
    return template.get("metadata", {}).get("annotations", {}) or {}


def _assert_default_render(docs: list[dict[str, Any]]) -> list[str]:
    problems: list[str] = []
    sts = _statefulset(docs)
    spec = sts["spec"]
    pod_spec = spec["template"]["spec"]
    container = _container(sts)
    if spec.get("podManagementPolicy") != "OrderedReady":
        problems.append("podManagementPolicy is not OrderedReady")
    replicas = spec.get("replicas", 1)
    if not isinstance(replicas, int) or replicas < 0 or replicas > 1:
        problems.append(f"replicas {replicas} outside 0..1")
    if pod_spec.get("terminationGracePeriodSeconds") != 45:
        problems.append("terminationGracePeriodSeconds is not 45")
    if pod_spec.get("automountServiceAccountToken") is not False:
        problems.append("automountServiceAccountToken is not false")
    if pod_spec.get("initContainers"):
        problems.append("initContainers present in the default render")
    if pod_spec.get("imagePullSecrets"):
        problems.append("imagePullSecrets present in the default render")
    pod_sc = pod_spec.get("securityContext", {})
    expected_pod = {
        "runAsNonRoot": True,
        "runAsUser": 1000,
        "runAsGroup": 1000,
        "fsGroup": 1000,
        "fsGroupChangePolicy": "OnRootMismatch",
    }
    for key, value in expected_pod.items():
        if pod_sc.get(key) != value:
            problems.append(f"podSecurityContext.{key} is {pod_sc.get(key)!r}")
    if pod_sc.get("seccompProfile", {}).get("type") != "RuntimeDefault":
        problems.append("pod seccompProfile is not RuntimeDefault")
    sc = container.get("securityContext", {})
    expected_container = {
        "runAsNonRoot": True,
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
    }
    for key, value in expected_container.items():
        if sc.get(key) != value:
            problems.append(f"containerSecurityContext.{key} is {sc.get(key)!r}")
    if sc.get("capabilities", {}).get("drop") != ["ALL"]:
        problems.append("capabilities.drop is not [ALL]")
    env = _env_map(container)
    expected_env = {
        "MEDRE_HOME": "/data",
        "MEDRE_CONFIG": "/etc/medre/config.yaml",
        "MEDRE_STATUS_FILE": "/run/medre/runtime.json",
    }
    for key, value in expected_env.items():
        if env.get(key) != value:
            problems.append(f"env {key} is {env.get(key)!r}, want {value!r}")
    config_mount = _mount(container, "/etc/medre")
    if not config_mount.get("readOnly"):
        problems.append("/etc/medre mount is not readOnly")
    if "subPath" in config_mount:
        problems.append("/etc/medre mount uses subPath")
    for volume_name in ("status-file", "tmp"):
        if "emptyDir" not in _volume(sts, volume_name):
            problems.append(f"volume {volume_name} is not emptyDir")
    if _volume(sts, "data").get("persistentVolumeClaim") is None:
        problems.append("data volume is not a PVC in the default render")
    probe_modes = {
        "startupProbe": "startup",
        "readinessProbe": "readiness",
        "livenessProbe": "liveness",
    }
    for probe_key, mode in probe_modes.items():
        probe = container.get(probe_key)
        if not probe:
            problems.append(f"{probe_key} missing")
            continue
        command = probe.get("exec", {}).get("command", [])
        if mode not in command:
            problems.append(f"{probe_key} does not invoke `probe {mode}`")
        if "--max-age" not in command:
            problems.append(f"{probe_key} lacks --max-age")
    commands = str(
        [
            container.get(probe_key, {}).get("exec", {}).get("command")
            for probe_key in probe_modes
        ]
    )
    if "--no-process-check" in commands:
        problems.append("probe command passes --no-process-check")
    startup = container.get("startupProbe", {})
    budget = startup.get("initialDelaySeconds", 0) + startup.get(
        "periodSeconds", 0
    ) * startup.get("failureThreshold", 0)
    if budget < 180:
        problems.append(f"startup budget {budget}s is below 180s")
    pvc_docs = _docs_of_kind(docs, "PersistentVolumeClaim")
    if len(pvc_docs) != 1:
        problems.append(f"expected one PVC, got {len(pvc_docs)}")
    else:
        annotations = pvc_docs[0].get("metadata", {}).get("annotations", {})
        if annotations.get("helm.sh/resource-policy") != "keep":
            problems.append("PVC lacks helm.sh/resource-policy: keep")
        modes = pvc_docs[0]["spec"].get("accessModes", [])
        allowed = {"ReadWriteOnce", "ReadWriteOncePod"}
        if not modes or any(mode not in allowed for mode in modes):
            problems.append(f"PVC accessModes {modes} outside the allowed set")
    if _docs_of_kind(docs, "HorizontalPodAutoscaler"):
        problems.append("HorizontalPodAutoscaler rendered")
    return problems


def _assert_variant(docs: list[dict[str, Any]], name: str) -> list[str]:
    problems: list[str] = []
    sts = _statefulset(docs)
    replicas = sts["spec"].get("replicas", 1)
    if replicas > 1:
        problems.append(f"{name}: replicas {replicas} > 1")
    if sts["spec"].get("podManagementPolicy") != "OrderedReady":
        problems.append(f"{name}: podManagementPolicy is not OrderedReady")
    pod_sc = sts["spec"]["template"]["spec"].get("securityContext", {})
    if pod_sc.get("runAsNonRoot") is not True:
        problems.append(f"{name}: runAsNonRoot is not true")
    if _docs_of_kind(docs, "HorizontalPodAutoscaler"):
        problems.append(f"{name}: HorizontalPodAutoscaler rendered")
    return problems


def _assert_secret_config(docs: list[dict[str, Any]], name: str) -> list[str]:
    problems: list[str] = []
    secrets = _docs_of_kind(docs, "Secret")
    if not secrets:
        problems.append(f"{name}: chart-managed Secret missing")
        return problems
    if secrets[0].get("stringData", {}).get("config.yaml") is None:
        problems.append(f"{name}: Secret lacks config.yaml in stringData")
    sts = _statefulset(docs)
    if "checksum/config" not in _pod_annotations(sts):
        problems.append(f"{name}: checksum/config annotation missing")
    if "secret" not in _volume(sts, "config"):
        problems.append(f"{name}: config volume is not Secret-backed")
    return problems


def _assert_probe_tightening(docs: list[dict[str, Any]], name: str) -> list[str]:
    problems: list[str] = []
    container = _container(_statefulset(docs))
    command = container.get("readinessProbe", {}).get("exec", {}).get("command", [])
    if "--require-healthy" not in command:
        problems.append(f"{name}: --require-healthy missing")
    if "--max-health-age" not in command:
        problems.append(f"{name}: --max-health-age missing")
    else:
        # The fixture requests 120 seconds: assert the rendered value, not
        # just the flag, so a value-less flag cannot pass.
        idx = command.index("--max-health-age")
        if idx + 1 >= len(command) or str(command[idx + 1]) != "120":
            problems.append(
                f"{name}: --max-health-age renders "
                f"{command[idx + 1 : idx + 2]!r}, want ['120']"
            )
    return problems


def _assert_pull_secrets(docs: list[dict[str, Any]], name: str) -> list[str]:
    problems: list[str] = []
    pod_spec = _statefulset(docs)["spec"]["template"]["spec"]
    rendered = pod_spec.get("imagePullSecrets")
    expected = [{"name": "ghcr-pull"}, {"name": "quay-pull"}]
    if rendered != expected:
        problems.append(f"{name}: imagePullSecrets is {rendered!r}, want {expected!r}")
    return problems


def _assert_example(
    docs: list[dict[str, Any]],
    name: str,
    *,
    sidecar: bool,
    secret_files: bool,
) -> list[str]:
    problems = _assert_variant(docs, name)
    sts = _statefulset(docs)
    pod_spec = sts["spec"]["template"]["spec"]
    container = _container(sts)
    if "checksum/config" not in _pod_annotations(sts):
        problems.append(f"{name}: checksum/config annotation missing")
    if sidecar and len(pod_spec.get("containers", [])) < 2:
        problems.append(f"{name}: sidecar container missing")
    if secret_files:
        mounts = container.get("volumeMounts", [])
        secret_mounts = [
            str(mount.get("mountPath", ""))
            for mount in mounts
            if str(mount.get("mountPath", "")).startswith("/etc/medre/secrets")
        ]
        if not secret_mounts:
            problems.append(f"{name}: secretFiles mount missing")
        else:
            for mount in mounts:
                if mount.get("mountPath") in secret_mounts and not mount.get(
                    "readOnly"
                ):
                    problems.append(f"{name}: secretFiles mount is not readOnly")
    return problems


def _lint(out_dir: Path, chart_dir: Path, defaults: dict[str, Any]) -> str | None:
    # Bare chart defaults are intentionally not renderable (no image pin,
    # no config source); lint runs with the documented operator minimum.
    values = _prepare(defaults, {})
    values_ref = _write_values(out_dir, "lint", values)
    proc = _helm(out_dir, chart_dir, ["lint", "--strict", "/chart", "-f", values_ref])
    output = proc.stdout + proc.stderr
    match = _LINT_SUMMARY.search(output)
    failed = int(match.group(1)) if match else 1
    if proc.returncode != 0 or failed:
        tail = "\n".join(output.splitlines()[-12:])
        return f"helm lint --strict failed\n{tail}"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Validate the MEDRE Helm chart in digest-pinned containers. "
            "Proves rendering and schema conformance only, not live "
            "cluster behaviour."
        )
    )
    default_chart = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "medre"
    parser.add_argument("--chart", type=Path, default=default_chart)
    parser.add_argument(
        "--k8s-versions",
        default=",".join(KUBECONFORM_VERSIONS),
        help="Comma-separated kubeconform schema versions",
    )
    parser.add_argument(
        "--render-only",
        action="store_true",
        help="Run lint, rejection checks and positive renders (skip kubeconform and structural assertions)",
    )
    parser.add_argument(
        "--schema-dir",
        type=Path,
        default=KUBECONFORM_SCHEMA_DIR,
        help="Local directory holding the requested vVERSION-standalone-strict schema sets",
    )
    options = parser.parse_args()
    versions = tuple(v.strip() for v in options.k8s_versions.split(",") if v.strip())
    if not versions and not options.render_only:
        print(
            "error: --k8s-versions resolved to an empty list; pass at least one "
            "version or use --render-only",
            file=sys.stderr,
        )
        return 2
    schema_dir = options.schema_dir.resolve()
    if not options.render_only:
        missing = [
            version
            for version in versions
            if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
            or not (schema_dir / f"v{version}-standalone-strict").is_dir()
        ]
        if missing:
            parser.error(
                f"schema sets unavailable for {', '.join(missing)} in {schema_dir}; "
                f"vendored versions: {', '.join(KUBECONFORM_VERSIONS)}"
            )
    chart_dir: Path = options.chart.resolve()
    if not (chart_dir / "Chart.yaml").is_file():
        print(f"error: chart not found at {chart_dir}", file=sys.stderr)
        return 2
    examples_dir = chart_dir / "examples"
    try:
        defaults = _load_yaml(chart_dir / "values.yaml")
        examples = {
            transport: _load_yaml(examples_dir / f"values-{transport}.yaml")
            for transport in (
                "chat-bridge",
                "meshtastic-tcp",
                "meshcore-openhop",
                "lxmf-tcp",
            )
        }
    except (OSError, ValidationFailure) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    out_dir = Path(tempfile.mkdtemp(prefix="medre-chart-validate-"))
    failures: list[str] = []
    renders: dict[str, list[dict[str, Any]]] = {}
    try:
        lint_failure = _lint(out_dir, chart_dir, defaults)
        if lint_failure:
            failures.append(lint_failure)
        else:
            print("  ok  helm lint --strict")

        expected_cases: list[
            tuple[str, dict[str, Any], bool, bool, tuple[str, ...]]
        ] = [
            (
                "reject-replicas",
                {"replicaCount": 2},
                True,
                True,
                ("replicaCount",),
            ),
            (
                "reject-empty-inline",
                {"config": {"create": True, "inline": ""}},
                True,
                True,
                ("config.inline is empty",),
            ),
            (
                "reject-unnamed-external-config",
                {"config": {"create": False, "existingName": ""}},
                True,
                False,
                ("existingName is empty",),
            ),
            (
                "reject-claim-without-persistence",
                {"persistence": {"enabled": False, "existingClaim": "kept-claim"}},
                True,
                True,
                ("existingClaim",),
            ),
            (
                "reject-readwritemany",
                {"persistence": {"accessModes": ["ReadWriteMany"]}},
                True,
                True,
                ("accessModes",),
            ),
            (
                "reject-selector-override",
                {"podLabels": {"app.kubernetes.io/name": "other"}},
                True,
                True,
                ("app.kubernetes.io/name",),
            ),
            (
                "reject-checksum-override",
                {"podAnnotations": {"checksum/config": "constant"}},
                True,
                True,
                ("checksum/config",),
            ),
            (
                "reject-pvc-retention-override",
                {"persistence": {"annotations": {"helm.sh/resource-policy": "delete"}}},
                True,
                True,
                ("helm.sh/resource-policy",),
            ),
            (
                "reject-status-mount-overlap",
                {"statusFile": {"mountPath": "/data/runtime"}},
                True,
                True,
                ("statusFile.mountPath overlaps",),
            ),
            (
                "reject-invalid-digest-with-tag",
                {"image": {"tag": "v1", "digest": "sha256:invalid"}},
                True,
                True,
                ("digest",),
            ),
            (
                "reject-missing-image-pin",
                {"image": {"tag": "", "digest": ""}},
                False,
                True,
                ("never falls back", "'/image': 'anyOf' failed"),
            ),
        ]
        for name, delta, fill_image, fill_config, markers in expected_cases:
            values = _prepare(
                defaults, delta, fill_image=fill_image, fill_config=fill_config
            )
            failure = _expect_failure(out_dir, chart_dir, name, values, markers)
            if failure:
                failures.append(failure)
            else:
                print(f"  ok  rejected: {markers[0]}")

        small_inline = {
            "source": "secret",
            "create": True,
            "existingName": "",
            "inline": INLINE_CONFIG_A,
        }
        variants: list[tuple[str, dict[str, Any]]] = [
            ("default", {}),
            ("long-name", {"fullnameOverride": "m" * 63}),
            ("secret-config", {"config": small_inline}),
            ("replica-zero", {"replicaCount": 0}),
            (
                "status-disabled",
                {"statusFile": {"enabled": False}, "probes": {"enabled": False}},
            ),
            (
                "custom-metadata",
                {
                    "podLabels": {"team": "operations"},
                    "podAnnotations": {"owner": "operations"},
                },
            ),
            ("existing-claim", {"persistence": {"existingClaim": "restored-claim"}}),
            ("persistence-off", {"persistence": {"enabled": False}}),
            ("network-policy", {"networkPolicy": {"enabled": True}}),
            (
                "readiness-strict",
                {
                    "probes": {
                        "readiness": {
                            "requireHealthy": True,
                            "maxHealthAgeSeconds": 120,
                        }
                    }
                },
            ),
            ("digest-only", {"image": {"tag": "", "digest": PLACEHOLDER_DIGEST}}),
            ("digest-and-tag", {"image": {"tag": "v1", "digest": PLACEHOLDER_DIGEST}}),
            (
                "service-account",
                {"serviceAccount": {"create": True, "name": ""}},
            ),
            (
                "pull-secrets",
                {"image": {"pullSecrets": ["ghcr-pull", "quay-pull"]}},
            ),
            ("init-chown", {"initChown": {"enabled": True, "image": {"tag": "1.37"}}}),
            (
                "example-chat-bridge",
                examples["chat-bridge"],
            ),
            (
                "example-meshtastic-tcp",
                examples["meshtastic-tcp"],
            ),
            (
                "example-meshcore-openhop",
                examples["meshcore-openhop"],
            ),
            ("example-lxmf-tcp", examples["lxmf-tcp"]),
        ]
        for name, delta in variants:
            try:
                values = _prepare(defaults, delta)
                renders[name] = _render(out_dir, chart_dir, name, values)
                print(f"  ok  render {name}")
            except ValidationFailure as exc:
                failures.append(str(exc))

        if not options.render_only:
            required = {
                "default",
                "long-name",
                "secret-config",
                "readiness-strict",
                "example-chat-bridge",
                "example-meshtastic-tcp",
                "example-meshcore-openhop",
                "example-lxmf-tcp",
                "init-chown",
                "replica-zero",
                "service-account",
                "pull-secrets",
            }
            for suffix, inline in (("a", INLINE_CONFIG_A), ("b", INLINE_CONFIG_B)):
                values = _prepare(
                    defaults,
                    {"config": {**small_inline, "inline": inline}},
                    fill_image=True,
                )
                try:
                    renders[f"checksum-{suffix}"] = _render(
                        out_dir, chart_dir, f"checksum-{suffix}", values
                    )
                except ValidationFailure as exc:
                    failures.append(str(exc))
            required.update(
                {"checksum-a", "checksum-b", "status-disabled", "custom-metadata"}
            )
            if not required <= renders.keys():
                failures.append("renders incomplete; structural assertions skipped")
            else:
                problems: list[str] = []
                checksum_a = _pod_annotations(_statefulset(renders["checksum-a"])).get(
                    "checksum/config"
                )
                checksum_b = _pod_annotations(_statefulset(renders["checksum-b"])).get(
                    "checksum/config"
                )
                if not checksum_a or not checksum_b or checksum_a == checksum_b:
                    problems.append("checksum/config did not change with config.inline")
                problems += _assert_default_render(renders["default"])
                disabled = _statefulset(renders["status-disabled"])
                disabled_container = _container(disabled)
                if (
                    _env_map(disabled_container).get("MEDRE_STATUS_FILE") != ""
                    or any(
                        v.get("name") == "status-file"
                        for v in disabled["spec"]["template"]["spec"]["volumes"]
                    )
                    or any(
                        m.get("name") == "status-file"
                        for m in disabled_container["volumeMounts"]
                    )
                    or any(
                        p in disabled_container
                        for p in ("startupProbe", "readinessProbe", "livenessProbe")
                    )
                ):
                    problems.append(
                        "status-disabled: status volume, env or probe contract violated"
                    )
                metadata = _statefulset(renders["custom-metadata"])["spec"]["template"][
                    "metadata"
                ]
                if (
                    metadata["labels"].get("team") != "operations"
                    or metadata["annotations"].get("owner") != "operations"
                ):
                    problems.append(
                        "custom-metadata: configured metadata was not rendered"
                    )
                long_render = renders["long-name"]
                headless = _docs_of_kind(long_render, "Service")
                expected_name = _statefulset(long_render)["spec"]["serviceName"]
                if (
                    len(headless) != 1
                    or headless[0]["metadata"]["name"] != expected_name
                    or len(expected_name) > 63
                ):
                    problems.append(
                        "long-name: headless Service name is invalid or mismatched"
                    )
                problems += _assert_secret_config(
                    renders["secret-config"], "secret-config"
                )
                problems += _assert_probe_tightening(
                    renders["readiness-strict"], "readiness-strict"
                )
                problems += _assert_example(
                    renders["example-chat-bridge"],
                    "chat",
                    sidecar=False,
                    secret_files=False,
                )
                problems += _assert_example(
                    renders["example-meshtastic-tcp"],
                    "meshtastic",
                    sidecar=False,
                    secret_files=True,
                )
                problems += _assert_example(
                    renders["example-meshcore-openhop"],
                    "meshcore",
                    sidecar=True,
                    secret_files=False,
                )
                problems += _assert_example(
                    renders["example-lxmf-tcp"],
                    "lxmf",
                    sidecar=False,
                    secret_files=True,
                )
                init_sts = _statefulset(renders["init-chown"])
                if not init_sts["spec"]["template"]["spec"].get("initContainers"):
                    problems.append("init-chown: initContainer missing")
                if _statefulset(renders["replica-zero"])["spec"].get("replicas") != 0:
                    problems.append("replica-zero: replicas is not 0")
                sa_docs = _docs_of_kind(renders["service-account"], "ServiceAccount")
                sa_pod_spec = _statefulset(renders["service-account"])["spec"][
                    "template"
                ]["spec"]
                if (
                    not sa_docs
                    or sa_docs[0].get("automountServiceAccountToken") is not False
                ):
                    problems.append(
                        "service-account: ServiceAccount missing or automounts tokens"
                    )
                # The pod must reference the ServiceAccount this render
                # created: a missing serviceAccountName silently falls back
                # to the namespace default account.
                sa_name = (
                    sa_docs[0].get("metadata", {}).get("name") if sa_docs else None
                )
                if sa_pod_spec.get("serviceAccountName") != sa_name:
                    problems.append(
                        "service-account: pod uses "
                        f"{sa_pod_spec.get('serviceAccountName')!r}, want {sa_name!r}"
                    )
                problems += _assert_pull_secrets(
                    renders["pull-secrets"], "pull-secrets"
                )
                failures.extend(problems)
                if not problems:
                    print("  ok  structural assertions (all renders)")

            for name in renders:
                rejected = False
                for version in versions:
                    proc = _kubeconform(out_dir, f"/out/{name}", version, schema_dir)
                    output = proc.stdout + proc.stderr
                    if (
                        proc.returncode != 0
                        or "Invalid: 0" not in output
                        or "Errors: 0" not in output
                        or "Skipped: 0" not in output
                    ):
                        tail = "\n".join(output.splitlines()[-12:])
                        failures.append(
                            f"kubeconform {version} rejected {name}\n{tail}"
                        )
                        rejected = True
                if not rejected:
                    print(f"  ok  kubeconform {', '.join(versions)}: {name}")
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)

    if failures:
        print("chart validation FAILED:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print(f"chart validation passed ({len(renders)} renders checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
