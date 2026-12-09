"""Offline parity checks for the canonical MEDRE Helm chart.

Runs without Docker: Chart.yaml fields, values.schema.json conformance
for the shipped defaults (with the documented operator minimum) and
every example, and the negative schema cases behind the chart's
guardrails. Rendering and template-level guardrails are covered by
scripts/k8s/validate_chart.py, which needs Docker.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from scripts.k8s.validate_chart import load_yaml_strict

REPO_ROOT = Path(__file__).resolve().parents[1]
CHART_DIR = REPO_ROOT / "deploy" / "helm" / "medre"
EXAMPLE_NAMES = (
    "values-chat-bridge.yaml",
    "values-meshtastic-tcp.yaml",
    "values-meshcore-openhop.yaml",
    "values-lxmf-tcp.yaml",
)


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_yaml(path: Path) -> dict[str, Any]:
    data = load_yaml_strict(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path} must be a mapping"
    return data


def _validate(schema: Any, values: dict[str, Any]) -> None:
    jsonschema.Draft7Validator(schema).validate(values)


def _merge(base: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    merged = json.loads(json.dumps(base))
    for key, value in delta.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _with_operator_minimum(defaults: dict[str, Any]) -> dict[str, Any]:
    values = json.loads(json.dumps(defaults))
    values["image"]["tag"] = "0.0.0-dev"
    values["config"]["existingName"] = "medre-config"
    return values


def test_chart_metadata_matches_the_package() -> None:
    chart = _load_yaml(CHART_DIR / "Chart.yaml")
    assert chart["apiVersion"] == "v2"
    assert chart["name"] == "medre"
    assert chart["type"] == "application"
    pyproject = (REPO_ROOT / "pyproject.toml").read_bytes()
    assert (
        chart["appVersion"] == tomllib.loads(pyproject.decode())["project"]["version"]
    )


def test_values_schema_is_valid_draft07() -> None:
    schema = _load_json(CHART_DIR / "values.schema.json")
    assert schema["$schema"] == "http://json-schema.org/draft-07/schema#"
    jsonschema.Draft7Validator.check_schema(schema)


def test_schema_validates_defaults_with_the_operator_minimum() -> None:
    schema = _load_json(CHART_DIR / "values.schema.json")
    defaults = _load_yaml(CHART_DIR / "values.yaml")
    _validate(schema, _with_operator_minimum(defaults))


def test_chart_defaults_intentionally_require_an_image_pin() -> None:
    """Bare defaults reject: the chart never falls back to appVersion."""
    schema = _load_json(CHART_DIR / "values.schema.json")
    defaults = _load_yaml(CHART_DIR / "values.yaml")
    assert defaults["image"]["tag"] == ""
    assert defaults["image"]["digest"] == ""
    try:
        _validate(schema, defaults)
    except jsonschema.ValidationError as exc:
        assert "image" in [str(part) for part in exc.absolute_path]
    else:
        raise AssertionError("bare defaults validated despite the missing pin")


def test_schema_validates_every_example() -> None:
    """Validate each example merged over the defaults, as helm coalesces."""
    schema = _load_json(CHART_DIR / "values.schema.json")
    defaults = _load_yaml(CHART_DIR / "values.yaml")
    for name in EXAMPLE_NAMES:
        example = _load_yaml(CHART_DIR / "examples" / name)
        _validate(schema, _merge(defaults, example))


def test_examples_pin_an_image_and_inline_config() -> None:
    for name in EXAMPLE_NAMES:
        example = _load_yaml(CHART_DIR / "examples" / name)
        assert example["image"]["tag"] or example["image"]["digest"], name
        config = example["config"]
        assert config["create"] is True, name
        assert config["inline"].strip(), name


def test_schema_rejects_replica_count_two() -> None:
    schema = _load_json(CHART_DIR / "values.schema.json")
    values = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    values["replicaCount"] = 2
    try:
        _validate(schema, values)
    except jsonschema.ValidationError:
        pass
    else:
        raise AssertionError("replicaCount 2 validated")


def test_schema_rejects_readwritemany_and_readonlymany() -> None:
    schema = _load_json(CHART_DIR / "values.schema.json")
    for mode in ("ReadWriteMany", "ReadOnlyMany"):
        values = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
        values["persistence"]["accessModes"] = [mode]
        try:
            _validate(schema, values)
        except jsonschema.ValidationError:
            continue
        else:
            raise AssertionError(f"accessModes [{mode}] validated")


def test_schema_rejects_unknown_config_source() -> None:
    schema = _load_json(CHART_DIR / "values.schema.json")
    values = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    values["config"]["source"] = "hostpath"
    try:
        _validate(schema, values)
    except jsonschema.ValidationError:
        pass
    else:
        raise AssertionError("config.source hostpath validated")


def test_schema_rejects_termination_grace_below_minimum() -> None:
    schema = _load_json(CHART_DIR / "values.schema.json")
    values = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    values["terminationGracePeriodSeconds"] = 10
    try:
        _validate(schema, values)
    except jsonschema.ValidationError:
        pass
    else:
        raise AssertionError("terminationGracePeriodSeconds 10 validated")


@pytest.mark.parametrize(
    ("section", "overrides"),
    [
        ("persistence", {"accessModes": ["ReadWriteOnce", "ReadWriteOncePod"]}),
        ("statusFile", {"filename": "heartbeat.txt"}),
    ],
)
def test_schema_rejects_incompatible_storage_and_probe_settings(section, overrides):
    schema = _load_json(CHART_DIR / "values.schema.json")
    values = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    values[section].update(overrides)
    with pytest.raises(jsonschema.ValidationError):
        _validate(schema, values)


@pytest.mark.parametrize("name", ["MEDRE_HOME", "MEDRE_CONFIG", "MEDRE_STATUS_FILE"])
def test_schema_reserves_environment_paths_managed_by_the_chart(name):
    schema = _load_json(CHART_DIR / "values.schema.json")
    values = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    values["env"] = [{"name": name, "value": "/tmp/example"}]
    with pytest.raises(jsonschema.ValidationError):
        _validate(schema, values)


def test_defaults_keep_restricted_pod_security_and_writable_once() -> None:
    defaults = _load_yaml(CHART_DIR / "values.yaml")
    assert defaults["initChown"]["enabled"] is False
    pod = defaults["podSecurityContext"]
    assert pod["runAsNonRoot"] is True
    assert pod["runAsUser"] == 1000
    assert pod["fsGroup"] == 1000
    assert pod["fsGroupChangePolicy"] == "OnRootMismatch"
    assert pod["seccompProfile"]["type"] == "RuntimeDefault"
    container = defaults["containerSecurityContext"]
    assert container["allowPrivilegeEscalation"] is False
    assert container["readOnlyRootFilesystem"] is True
    assert container["capabilities"]["drop"] == ["ALL"]
    assert defaults["persistence"]["accessModes"] == ["ReadWriteOncePod"]
    assert defaults["replicaCount"] == 1


def test_statefulset_template_renders_configured_pull_secrets() -> None:
    """image.pullSecrets is schema-defined, so the pod template references it."""
    template = (CHART_DIR / "templates" / "statefulset.yaml").read_text(
        encoding="utf-8"
    )
    assert "imagePullSecrets:" in template
    assert ".Values.image.pullSecrets" in template


def test_statefulset_name_reserves_room_for_the_ordinal() -> None:
    """A 63-char fullnameOverride must still yield pod names within 63 chars."""
    helper = (CHART_DIR / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    assert 'define "medre.statefulsetName"' in helper
    # The canonical name is bounded to 61 characters: 52 + 1 + 8 hash
    # characters, leaving room for the appended ordinal under the
    # 63-character DNS label limit on pod names.
    assert "gt (len $name) 61" in helper
    assert "trunc 52" in helper
    sts = (CHART_DIR / "templates" / "statefulset.yaml").read_text(encoding="utf-8")
    notes = (CHART_DIR / "templates" / "NOTES.txt").read_text(encoding="utf-8")
    assert sts.count('include "medre.statefulsetName"') == 1
    assert 'include "medre.fullname" . }} statefulset' not in notes
    assert notes.count('include "medre.statefulsetName"') == 4


def test_headless_service_name_is_dns1035_safe() -> None:
    """Release names like 123 or bridge.prod must still yield valid labels."""
    helper = (CHART_DIR / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    assert 'define "medre.headlessServiceName"' in helper
    # Dots and other characters outside DNS-1035 are replaced, and a name
    # that would start with a digit gains an alphabetic prefix.
    assert "regexReplaceAll" in helper
    assert 'regexMatch "^[^a-z]"' in helper


def test_schema_accepts_helm_injected_globals() -> None:
    """A parent chart injecting globals must validate against this schema."""
    schema = _load_json(CHART_DIR / "values.schema.json")
    values = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    values["global"] = {"imageRegistry": "ghcr.io", "nested": {"key": "value"}}
    _validate(schema, values)


def test_schema_requires_integer_pod_identity_for_ownership_repair() -> None:
    """The init container interpolates these ids, so they must be present."""
    schema = _load_json(CHART_DIR / "values.schema.json")

    missing_group = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    del missing_group["podSecurityContext"]["runAsGroup"]
    with pytest.raises(jsonschema.ValidationError) as exc:
        _validate(schema, missing_group)
    assert "runAsGroup" in str(exc.value)

    string_id = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    string_id["podSecurityContext"]["runAsUser"] = "1000"
    with pytest.raises(jsonschema.ValidationError):
        _validate(schema, string_id)

    extra_fields = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    extra_fields["podSecurityContext"]["supplementalGroups"] = [40000]
    _validate(schema, extra_fields)


def test_validator_pins_both_validation_images_by_digest() -> None:
    script = (REPO_ROOT / "scripts" / "k8s" / "validate_chart.py").read_text(
        encoding="utf-8"
    )
    assert "alpine/helm:" in script
    assert "ghcr.io/yannh/kubeconform:" in script
    # Each image constant carries its own complete sha256 digest, so one
    # image losing its pin cannot hide behind another image's digest.
    for image, repo in (
        ("HELM_IMAGE", "alpine/helm:"),
        ("KUBECONFORM_IMAGE", "ghcr.io/yannh/kubeconform:"),
    ):
        declaration = re.search(rf'{image} = "({re.escape(repo)}[^"]*)"', script)
        assert declaration, image
        assert re.fullmatch(
            rf"{re.escape(repo)}(?:[Vv])?[0-9][^@\" ]*@sha256:[0-9a-f]{{64}}",
            declaration.group(1),
        ), declaration.group(1)


def test_vendored_kubeconform_schemas_cover_the_chart_kinds() -> None:
    """Offline kubeconform needs a vendored schema for every chart kind."""
    from scripts.k8s.validate_chart import (
        KUBECONFORM_SCHEMA_DIR,
        KUBECONFORM_VERSIONS,
    )

    # Mirror kubeconform's schema file naming: lowercase kind, then the
    # group's first dot-separated segment and the apiVersion when the
    # resource carries a group, e.g. StatefulSet in apps/v1 resolves to
    # statefulset-apps-v1.json.
    schema_names = set()
    for template in (CHART_DIR / "templates").glob("*.yaml"):
        for document in re.split(
            r"(?m)^---[ \t]*(?:#.*)?$", template.read_text(encoding="utf-8")
        ):
            fields = dict(re.findall(r"(?m)^(apiVersion|kind):[ \t]*(\S+)", document))
            if not {"apiVersion", "kind"} <= fields.keys():
                continue
            api_version, kind = fields["apiVersion"], fields["kind"]
            group_parts = api_version.split("/")
            suffix = "-" + group_parts[0].split(".")[0].lower()
            if len(group_parts) > 1:
                suffix += "-" + group_parts[1].lower()
            schema_names.add(f"{kind.lower()}{suffix}.json")
    assert schema_names, "chart templates must declare kinds"

    for version in KUBECONFORM_VERSIONS:
        version_dir = KUBECONFORM_SCHEMA_DIR / f"v{version}-standalone-strict"
        assert version_dir.is_dir(), f"no vendored schemas for {version}"
        for name in sorted(schema_names):
            schema = version_dir / name
            assert schema.is_file(), f"{name} has no vendored schema for {version}"
            loaded = json.loads(schema.read_text(encoding="utf-8"))
            assert loaded.get("type") == "object", schema


@pytest.mark.parametrize(
    "delta",
    [
        {"podLabels": {"app.kubernetes.io/name": "other"}},
        {"podLabels": {"app.kubernetes.io/instance": "other"}},
        {"podAnnotations": {"checksum/config": "constant"}},
        {"persistence": {"annotations": {"helm.sh/resource-policy": "delete"}}},
        {"image": {"tag": "valid", "digest": "sha256:invalid"}},
        {"image": {"tag": "bad tag"}},
        {"initChown": {"enabled": True, "image": {"tag": "valid", "digest": "bad"}}},
    ],
)
def test_schema_rejects_overrides_of_chart_owned_contracts(delta):
    schema = _load_json(CHART_DIR / "values.schema.json")
    values = _with_operator_minimum(_load_yaml(CHART_DIR / "values.yaml"))
    with pytest.raises(jsonschema.ValidationError):
        _validate(schema, _merge(values, delta))


def test_validator_does_not_accept_partial_render_after_failed_helm(
    tmp_path, monkeypatch
):
    import subprocess

    from scripts.k8s import validate_chart as validator

    def failed_helm(out_dir, chart_dir, args):
        (out_dir / "partial" / "resource.yaml").write_text("kind: StatefulSet\n")
        return subprocess.CompletedProcess(args, 1, "rendered one resource", "failed")

    monkeypatch.setattr(validator, "_helm", failed_helm)
    with pytest.raises(validator.ValidationFailure, match="render partial failed"):
        validator._render(tmp_path, CHART_DIR, "partial", {})


def test_validator_does_not_count_successful_command_as_expected_failure(
    tmp_path, monkeypatch
):
    import subprocess

    from scripts.k8s import validate_chart as validator

    monkeypatch.setattr(
        validator,
        "_helm",
        lambda *a: subprocess.CompletedProcess([], 0, "Error: in a comment", ""),
    )
    assert "exited cleanly" in validator._expect_failure(
        tmp_path, CHART_DIR, "negative", {}, ("Error",)
    )


def test_validator_handles_timeout_with_byte_stderr(monkeypatch):
    import subprocess

    from scripts.k8s import validate_chart as validator

    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], 600, stderr=b"diagnostic\n")

    monkeypatch.setattr(validator.subprocess, "run", timeout)
    with pytest.raises(validator.ValidationFailure, match="diagnostic"):
        validator._run("image", [], [], {})


def test_validator_maps_a_container_user_without_posix_ids(monkeypatch):
    from scripts.k8s import validate_chart as validator

    monkeypatch.setattr(validator.os, "name", "nt")
    command = validator._docker_base()
    assert command[command.index("--user") + 1] == "1000:1000"
    assert "--cap-drop" in command and "no-new-privileges" in command


def test_strict_yaml_load_rejects_duplicate_keys_at_any_depth():
    from scripts.k8s.validate_chart import load_yaml_strict

    with pytest.raises(ValueError, match="duplicate mapping key 'image'"):
        load_yaml_strict("image:\n  tag: a\nimage:\n  tag: b\n")
    with pytest.raises(ValueError, match="duplicate mapping key 'tag'"):
        load_yaml_strict("image:\n  tag: a\n  tag: b\n")


def test_validator_load_yaml_rejects_duplicate_keys(tmp_path):
    from scripts.k8s import validate_chart as validator

    path = tmp_path / "values.yaml"
    path.write_text("image:\n  tag: a\nimage:\n  tag: b\n", encoding="utf-8")
    with pytest.raises(validator.ValidationFailure, match="duplicate mapping key"):
        validator._load_yaml(path)


def test_validator_render_rejects_duplicate_keys_in_rendered_manifests(
    tmp_path, monkeypatch
):
    import subprocess

    from scripts.k8s import validate_chart as validator

    rendered = tmp_path / "dup" / "resource.yaml"
    rendered.parent.mkdir(parents=True)

    def fake_helm(out_dir, chart_dir, args):
        # _render empties the target before invoking helm, so the double
        # writes the render output the way the container would.
        rendered.write_text(
            "kind: ConfigMap\nmetadata:\n  name: a\nmetadata:\n  name: b\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(args, 0, "rendered one resource", "")

    monkeypatch.setattr(validator, "_helm", fake_helm)
    with pytest.raises(validator.ValidationFailure, match="duplicate mapping key"):
        validator._render(tmp_path, CHART_DIR, "dup", {})


def test_strict_yaml_preserves_merges_and_rejects_duplicate_merge_source_keys():
    assert load_yaml_strict("image: {<<: {tag: base}, tag: release}") == {
        "image": {"tag": "release"}
    }
    with pytest.raises(ValueError, match="duplicate mapping key 'tag'"):
        load_yaml_strict("image: {<<: {tag: base, tag: repeated}}")
    with pytest.raises(ValueError, match="unhashable key at line 2"):
        load_yaml_strict("image:\n  ? [a, b]\n  : bad\n")
