"""Source selection tests for immutable, non-editable image installations."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from medre.tool_management import ToolManagementError
from tests.helpers.uv_packages import BACKEND, run

ROOT = Path(__file__).resolve().parents[1]


def module(relative: str):
    spec = importlib.util.spec_from_file_location(relative, ROOT / relative)
    assert spec is not None and spec.loader is not None
    result = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(ROOT / "docker"), *sys.path]):
        spec.loader.exec_module(result)
    return result


installer = module("docker/install_adapters.py")
builder = module("scripts/docker/build.py")
verifier = module("docker/verify.py")
MANIFEST = [
    {
        "transport": "matrix",
        "distribution": "medre-adapter-matrix",
        "extras": "e2e",
        "repository": "example/matrix",
        "ref": "a" * 40,
    },
    {
        "transport": "meshtastic",
        "distribution": "medre-adapter-meshtastic",
        "repository": "example/meshtastic",
        "ref": "b" * 40,
    },
]


def test_default_git_selection_uses_exact_compatibility_refs():
    assert installer.requirements(MANIFEST, "all", "git", set()) == [
        "medre-adapter-matrix[e2e] @ git+https://github.com/example/matrix.git@"
        + "a" * 40,
        "medre-adapter-meshtastic @ git+https://github.com/example/meshtastic.git@"
        + "b" * 40,
    ]


def test_index_selection_retains_required_extras():
    assert installer.requirements(MANIFEST, "matrix", "index", set()) == [
        "medre-adapter-matrix[e2e]"
    ]


def test_core_only_does_not_install_providers():
    assert installer.requirements(MANIFEST, "none", "git", set()) == []


def test_local_context_is_an_ordinary_requirement_with_extras():
    assert installer.requirements(MANIFEST, "matrix", "git", {"matrix"}) == [
        "medre-adapter-matrix[e2e] @ file:///sources/matrix"
    ]


@pytest.mark.parametrize(
    "selection,local",
    [("matrix matrix", set()), ("unknown", set()), ("none", {"matrix"})],
)
def test_invalid_adapter_selection_is_rejected(selection, local):
    with pytest.raises(ToolManagementError):
        installer.requirements(MANIFEST, selection, "git", local)


def test_catalog_can_disable_or_replace_packages_without_changing_pins(tmp_path):
    path = tmp_path / "sources.yaml"
    path.write_text(
        'adapters:\n  matrix: null\n  meshtastic: "medre-adapter-meshtastic==0.1.0"\n'
    )
    assert installer.requirements(MANIFEST, "all", "git", set(), path) == [
        "medre-adapter-meshtastic==0.1.0"
    ]
    assert MANIFEST[1]["ref"] == "b" * 40


@pytest.mark.parametrize(
    "content",
    [
        "core: medre\nadapters: {}\n",
        "adapters:\n  matrix: medre\n",
        "adapters:\n  matrix: medre-adapter-matrix\n  matrix: null\n",
    ],
)
def test_catalog_rejects_core_replacement_and_ambiguous_sources(tmp_path, content):
    path = tmp_path / "sources.yaml"
    path.write_text(content)
    with pytest.raises(ToolManagementError):
        installer.requirements(MANIFEST, "all", "git", set(), path)


def arguments(**overrides):
    result = argparse.Namespace(
        tag="medre:test",
        adapters="matrix",
        source="git",
        sources=None,
        local=[],
        no_cache=False,
        platform=None,
    )
    for key, value in overrides.items():
        setattr(result, key, value)
    return result


def test_build_uses_separate_arguments_and_named_local_context(tmp_path):
    context = tmp_path / "fork with spaces"
    context.mkdir()
    (context / "pyproject.toml").write_text('[project]\nname="medre-adapter-matrix"\n')
    catalog = tmp_path / "sources.yaml"
    catalog.write_text("adapters: {}\n")
    argv = builder.command(
        arguments(local=[f"matrix={context}"], sources=catalog, no_cache=True)
    )
    assert argv[:3] == ["docker", "buildx", "build"]
    assert "matrix=" + str(context) in argv
    assert "id=sources,src=" + str(catalog) in argv
    assert "MEDRE_LOCAL_ADAPTERS=matrix" in argv
    assert "--no-cache" in argv
    assert "MEDRE_UV_NO_CACHE=1" in argv
    assert "--load" in argv


@pytest.mark.parametrize("override", ["unknown=/tmp", "matrix", "matrix=/missing"])
def test_build_rejects_unusable_local_contexts(override):
    with pytest.raises(ValueError):
        builder.command(arguments(local=[override]))


def test_build_rejects_missing_catalog(tmp_path):
    with pytest.raises(ValueError):
        builder.command(arguments(sources=tmp_path / "missing"))


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@example.com/fork",
        "HTTPS://example.com/fork?token=secret",
        "git+https://user:secret@example.com/fork@main",
        "https://example.com/fork#token=secret",
    ],
)
def test_credential_bearing_sources_rejected_before_install_and_runtime_copy(
    tmp_path, url
):
    catalog = tmp_path / "sources.yaml"
    catalog.write_text(
        json.dumps({"adapters": {"matrix": "medre-adapter-matrix @ " + url}})
    )
    with pytest.raises(
        ToolManagementError, match="Image source URLs must be public"
    ) as error:
        installer.requirements(MANIFEST, "matrix", "git", set(), catalog)
    assert "secret" not in str(error.value)
    raw = json.dumps({"url": url, "archive_info": {}})
    with pytest.raises(ValueError, match="Image source URLs must be public") as error:
        verifier.source_record(raw)
    assert "secret" not in str(error.value)


def test_source_record_preserves_public_revision_and_refuses_editable():
    raw = {"url": "https://example.com/fork", "vcs_info": {"commit_id": "abc"}}
    assert verifier.source_record(json.dumps(raw)) == raw
    with pytest.raises(ValueError, match="editable"):
        verifier.source_record(
            '{"url":"file:///checkout","dir_info":{"editable":true}}'
        )


def test_source_policy_allows_integrity_hash_and_subdirectory(tmp_path):
    catalog = tmp_path / "sources.yaml"
    for url in (
        "https://example.com/adapter.whl#sha256=" + "a" * 64,
        "git+https://example.com/adapter.git@main#subdirectory=python",
    ):
        requirement = "medre-adapter-matrix @ " + url
        catalog.write_text(json.dumps({"adapters": {"matrix": requirement}}))
        assert installer.requirements(MANIFEST, "matrix", "git", set(), catalog) == [
            requirement
        ]


def test_local_requirements_bypass_uv_cache(tmp_path):
    requirements = installer.requirements(MANIFEST, "matrix", "git", {"matrix"})
    command = installer.install_command(tmp_path / "requirements.txt", requirements)
    assert "--no-cache" in command
    assert "-r" in command
    assert "--no-cache" not in installer.install_command(
        tmp_path / "requirements.txt",
        installer.requirements(MANIFEST, "matrix", "git", set()),
    )


def test_requested_catalog_must_be_present_and_match_digest(tmp_path):
    catalog = tmp_path / "sources.yaml"
    assert installer.checked_catalog(catalog, "none") is None
    with pytest.raises(ToolManagementError, match="missing or stale"):
        installer.checked_catalog(catalog, "a" * 64)
    catalog.write_text("adapters: {}")
    expected = hashlib.sha256(catalog.read_bytes()).hexdigest()
    assert installer.checked_catalog(catalog, expected) == catalog
    with pytest.raises(ToolManagementError, match="missing or stale"):
        installer.checked_catalog(catalog, "none")


def test_secret_catalog_changes_invalidate_build_cache(tmp_path):
    catalog = tmp_path / "sources.yaml"
    catalog.write_text("adapters: {}\n")
    before = builder.command(arguments(sources=catalog))
    catalog.write_text("adapters:\n  matrix: null\n")
    after = builder.command(arguments(sources=catalog))
    assert before != after
    assert next(
        value for value in before if value.startswith("MEDRE_SOURCES_DIGEST=")
    ) != next(value for value in after if value.startswith("MEDRE_SOURCES_DIGEST="))


tagger = module("scripts/docker/image_tags.py")


def test_dev_tags_are_separate_from_release_tags_and_bind_revision():
    revision = "c" * 40
    assert tagger.tags("workflow_dispatch", "", False, "dev-feature", revision) == [
        "dev-feature",
        "dev-feature-" + revision,
    ]
    assert tagger.tags("release", "0.1.1", False, "dev", revision) == [
        "0.1.1",
        "latest",
    ]
    assert tagger.tags("release", "0.1.1rc1", True, "dev", revision) == ["0.1.1rc1"]
    assert tagger.tags("pull_request", "", False, "dev", revision) == []
    assert tagger.tags("push", "", False, "dev", revision) == []


@pytest.mark.parametrize(
    "tag",
    [
        "latest",
        "0.1.1",
        "dev/feature",
        "dev;echo-secret",
        "dev-" + "x" * 81,
        "dev-" + "a" * 40,
    ],
)
def test_manual_builds_cannot_replace_release_tags_or_inject_commands(tag):
    with pytest.raises(ValueError):
        tagger.tags("workflow_dispatch", "", False, tag, "d" * 40)


@pytest.mark.parametrize(
    "tag", ["0.1.1rc1", "v0.1.1rc1", "0.1.1a1", "0.1.1b1", "0.1.1.dev1"]
)
def test_prerelease_tags_are_shared_with_version_validation(tmp_path, tag):
    from scripts.ci.validate_release_version import validate_release_version

    path = tmp_path / "pyproject.toml"
    version = tag.removeprefix("v")
    path.write_text(f'[project]\nversion = "{version}"\n')
    assert validate_release_version(tag, path) == version
    assert tagger.tags("release", tag, True, "dev", "c" * 40) == [tag]
    with pytest.raises(ValueError, match="marked as prereleases"):
        tagger.tags("release", tag, False, "dev", "c" * 40)


@pytest.mark.parametrize(
    "tag", ["dev", "dev-feature", "latest", "v0.1.1rc", "0.1.1+local"]
)
def test_release_tags_cannot_collide_with_dev_namespace(tag):
    with pytest.raises(ValueError):
        tagger.tags("release", tag, False, "dev", "c" * 40)


def _write_release_tree(tmp_path, version, app_version=None):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
    chart = tmp_path / "deploy" / "helm" / "medre" / "Chart.yaml"
    chart.parent.mkdir(parents=True)
    if app_version is not None:
        chart.write_text(f'appVersion: "{app_version}"\n', encoding="utf-8")
    return pyproject, chart


def test_release_tag_validation_covers_the_chart_app_version(tmp_path):
    from scripts.ci.validate_release_version import (
        read_chart_app_version,
        validate_chart_app_version,
    )

    _, chart = _write_release_tree(tmp_path, "0.3.6", "0.3.6")
    assert read_chart_app_version(chart) == "0.3.6"
    assert validate_chart_app_version("0.3.6", chart) == "0.3.6"


def test_chart_app_version_reads_bare_and_annotated_scalars(tmp_path):
    from scripts.ci.validate_release_version import read_chart_app_version

    chart = tmp_path / "Chart.yaml"
    chart.write_text(
        "apiVersion: v2\nname: medre\nversion: 0.1.0\n"
        "appVersion: 0.3.6 # released image tag\n",
        encoding="utf-8",
    )
    assert read_chart_app_version(chart) == "0.3.6"


@pytest.mark.parametrize(
    "content",
    [
        "apiVersion: v2\nname: medre\nversion: 0.1.0\n",
        'appVersion: "0.3.5"\nappVersion: "0.3.6"\n',
        "appVersion:\n",
        'appVersion: ""\n',
    ],
)
def test_chart_app_version_refuses_missing_or_ambiguous_scalars(tmp_path, content):
    from scripts.ci.validate_release_version import read_chart_app_version

    chart = tmp_path / "Chart.yaml"
    chart.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        read_chart_app_version(chart)


def test_release_validation_fails_when_the_chart_lags_the_package(tmp_path):
    from scripts.ci.validate_release_version import validate_chart_app_version

    _, chart = _write_release_tree(tmp_path, "0.3.6", "0.3.5")
    with pytest.raises(ValueError, match="appVersion is '0\\.3\\.5'"):
        validate_chart_app_version("0.3.6", chart)


def test_release_validation_refuses_a_missing_chart(tmp_path):
    from scripts.ci.validate_release_version import validate_chart_app_version

    with pytest.raises(OSError):
        validate_chart_app_version("0.3.6", tmp_path / "Chart.yaml")


def test_publish_policy_uses_workflow_revision_and_trusted_event(tmp_path, monkeypatch):
    # A selected checkout cannot supply publication tags. Only the checkout
    # action's resolved SHA crosses into the policy helper.
    workflow = yaml.safe_load((ROOT / ".github/workflows/docker-image.yml").read_text())
    qualify = workflow["jobs"]["qualify"]
    publish = workflow["jobs"]["publish"]
    assert qualify["steps"][0]["with"]["ref"] == "${{ inputs.core_ref || github.sha }}"
    assert qualify["outputs"] == {"revision": "${{ steps.checkout.outputs.commit }}"}
    assert publish["steps"][0]["with"]["ref"] == "${{ github.workflow_sha }}"
    authorize = publish["steps"][1]
    assert authorize["working-directory"] == "publication-policy"
    assert authorize["env"]["DEV_TAG"] == "${{ inputs.dev_tag || 'dev' }}"
    assert (
        publish["steps"][-1]["env"]["IMAGE_TAGS"] == "${{ steps.policy.outputs.tags }}"
    )
    assert publish["steps"][3]["name"] == "Verify qualified image provenance"
    output = tmp_path / "output"
    revision = "a" * 40
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    monkeypatch.setenv("CORE_REF", "feature")
    monkeypatch.setenv("DEV_TAG", "dev-example")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("IMAGE_TAGS", '["latest"]')
    monkeypatch.setattr(sys, "argv", ["image_tags", "--revision", revision])
    tagger.main()
    assert json.loads(output.read_text().split("tags=", 1)[1]) == [
        "dev-example",
        "dev-example-" + revision,
    ]
    monkeypatch.setenv("CORE_REF", "")
    with pytest.raises(ValueError, match="triggering event SHA"):
        tagger.main()
    monkeypatch.setenv("CORE_REF", "d" * 40)
    with pytest.raises(ValueError, match="requested core SHA"):
        tagger.main()


def test_image_verification_rejects_wrong_installed_provider_revision():
    from scripts.docker.qualify import validate_installation

    manifest = json.loads((ROOT / ".github/adapter-compatibility.json").read_text())
    record = {
        "core": "0.1.1",
        "providers": [entry["transport"] for entry in manifest],
        "direct_sources": {
            entry["distribution"]: {
                "url": f"https://github.com/{entry['repository']}.git",
                "vcs_info": {"vcs": "git", "commit_id": entry["ref"]},
            }
            for entry in manifest
        },
    }
    validate_installation(record, manifest, "0.1.1")
    source = record["direct_sources"][manifest[0]["distribution"]]
    source["vcs_info"]["commit_id"] = "0" * 40
    with pytest.raises(ValueError, match="provider provenance mismatch"):
        validate_installation(record, manifest, "0.1.1")


@pytest.mark.parametrize("bad", ["runtime", "adapter", "oom", "running", "exit"])
def test_shutdown_requires_terminal_lifecycle_and_process_evidence(bad):
    from scripts.docker.qualify import validate_shutdown

    adapter_count = 9
    state = {"ExitCode": 0, "OOMKilled": False, "Running": False}
    lifecycle = {
        "runtime_state": "stopped",
        "adapters": {str(i): "stopped" for i in range(adapter_count)},
    }
    snapshot = {"lifecycle": lifecycle}
    validate_shutdown(state, snapshot, adapter_count=adapter_count)
    if bad == "runtime":
        lifecycle["runtime_state"] = "failed"
    elif bad == "adapter":
        lifecycle["adapters"]["0"] = "failed"
    elif bad == "oom":
        state["OOMKilled"] = True
    elif bad == "running":
        state["Running"] = True
    else:
        state["ExitCode"] = 1
    with pytest.raises(ValueError, match="shutdown was not clean"):
        validate_shutdown(state, snapshot, adapter_count=adapter_count)


def test_named_local_requirement_rebuilds_source_only_edits(tmp_path):
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("The local source cache contract requires uv")
    source = tmp_path / "local adapter with spaces"
    source.mkdir()
    (source / "pyproject.toml").write_text(
        '[project]\nname = "example-provider"\nversion = "1.0"\n'
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
    )
    (source / "backend.py").write_text(
        BACKEND.replace(
            'name + ".py": "def main(): pass\\n",',
            'name + ".py": pathlib.Path(name + ".py").read_text(),',
        )
    )
    module = source / "example_provider.py"
    requirements = [f"example-provider @ {source.as_uri()}"]
    path = tmp_path / "requirements.txt"
    path.write_text("\n".join(requirements) + "\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    env.pop("PYTHONPATH", None)
    env.update(
        UV_CACHE_DIR=str(tmp_path / "shared-cache"),
        UV_PYTHON_DOWNLOADS="never",
        UV_NO_CONFIG="1",
    )

    def installed_value(label: str, *, bypass_cache: bool) -> str:
        venv = tmp_path / label
        run([uv, "venv", "--python", sys.executable, str(venv)], env=env)
        python = venv / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        command = installer.install_command(path, requirements)
        assert "--no-cache" in command
        command[0] = uv
        command[command.index("/opt/venv/bin/python")] = str(python)
        # The standalone fixture has no core package. Keep the named -r input.
        command.remove("/core")
        if not bypass_cache:
            command.remove("--no-cache")
        run([*command, "--no-index"], env=env)
        return run(
            [
                str(python),
                "-c",
                "import example_provider; print(example_provider.VALUE)",
            ],
            env=env,
        ).strip()

    module.write_text("VALUE = 'before'\n")
    assert installed_value("seed", bypass_cache=False) == "before"
    packaging_mtime = (source / "pyproject.toml").stat().st_mtime_ns
    module.write_text("VALUE = 'after'\n")
    assert (source / "pyproject.toml").stat().st_mtime_ns == packaging_mtime
    assert installed_value("rebuild", bypass_cache=True) == "after"


@pytest.mark.parametrize("bad", ["missing", "disabled", "real", "duplicate", "extra"])
def test_sample_inventory_requires_one_enabled_fake_per_manifest_provider(bad):
    from scripts.docker.qualify import validate_sample_inventory

    manifest = [{"transport": "telegram"}, {"transport": "discord"}]
    inventory = {
        "telegram": {"telegram_1": {"enabled": True, "adapter_kind": "fake"}},
        "discord": {"discord_1": {"enabled": True, "adapter_kind": "fake"}},
    }
    assert validate_sample_inventory(inventory, manifest) == {"telegram_1", "discord_1"}
    if bad == "missing":
        del inventory["telegram"]
    elif bad == "disabled":
        inventory["telegram"]["telegram_1"]["enabled"] = False
    elif bad == "real":
        inventory["telegram"]["telegram_1"]["adapter_kind"] = "real"
    elif bad == "duplicate":
        inventory["telegram"]["discord_1"] = inventory["telegram"].pop("telegram_1")
    else:
        inventory["other"] = {}
    with pytest.raises(ValueError):
        validate_sample_inventory(inventory, manifest)


def _dockerfile_instructions(text: str) -> list[tuple[str, str]]:
    """Join Dockerfile continuation lines into ``(INSTRUCTION, args)`` pairs."""
    instructions: list[tuple[str, str]] = []
    buffer: list[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            buffer.append(stripped[:-1].rstrip())
            continue
        buffer.append(stripped)
        logical = " ".join(part for part in buffer if part)
        buffer.clear()
        keyword, _, rest = logical.partition(" ")
        instructions.append((keyword.upper(), rest.strip()))
    if buffer:
        logical = " ".join(part for part in buffer if part)
        keyword, _, rest = logical.partition(" ")
        instructions.append((keyword.upper(), rest.strip()))
    return instructions


def _parse_mount_spec(token: str) -> dict[str, str | None]:
    spec = token.removeprefix("--mount=")
    options: dict[str, str | None] = {}
    for part in spec.split(","):
        if "=" in part:
            key, value = part.split("=", 1)
        else:
            key, value = part, None
        if key in options:
            raise AssertionError(f"Duplicate mount option {key!r}: {token}")
        options[key] = value
    return options


def _validate_dockerfile_local_contexts(
    dockerfile_text: str, manifest: list[dict[str, object]]
) -> None:
    """Assert Dockerfile scratch stages and /sources bind mounts match the manifest."""
    expected = [str(entry["transport"]) for entry in manifest]
    assert expected and len(expected) == len(
        set(expected)
    ), "Compatibility manifest must declare unique adapter transports"
    expected_set = set(expected)

    instructions = _dockerfile_instructions(dockerfile_text)

    scratch_stages: list[str] = []
    for keyword, args in instructions:
        if keyword != "FROM":
            continue
        match = re.fullmatch(
            r"(?:--platform=\S+\s+)?scratch(?:\s+AS\s+(\S+))?",
            args,
            flags=re.IGNORECASE,
        )
        if match is None:
            continue
        stage = match.group(1)
        if stage is None:
            raise AssertionError("Unnamed FROM scratch stage in Dockerfile")
        scratch_stages.append(stage)

    if len(scratch_stages) != len(set(scratch_stages)):
        raise AssertionError(
            f"Duplicate FROM scratch stages in Dockerfile: {scratch_stages}"
        )
    if set(scratch_stages) != expected_set:
        missing = sorted(expected_set - set(scratch_stages))
        extra = sorted(set(scratch_stages) - expected_set)
        raise AssertionError(
            "Dockerfile FROM scratch stages drifted from compatibility manifest "
            f"(missing={missing}, extra={extra})"
        )

    install_runs: list[str] = []
    stray_source_mounts: list[str] = []
    for keyword, args in instructions:
        if keyword != "RUN":
            continue
        tokens = shlex.split(args)
        mounts = [tok for tok in tokens if tok.startswith("--mount=")]
        source_mounts = [
            tok
            for tok in mounts
            if (_parse_mount_spec(tok).get("target") or "").startswith("/sources")
        ]
        if "/core/docker/install_adapters.py" in tokens:
            install_runs.append(args)
        elif source_mounts:
            stray_source_mounts.extend(source_mounts)

    if stray_source_mounts:
        raise AssertionError(
            "Unexpected /sources bind mounts outside install_adapters RUN: "
            f"{stray_source_mounts}"
        )
    if len(install_runs) != 1:
        raise AssertionError(
            "Expected one RUN invoking /core/docker/install_adapters.py, "
            f"found {len(install_runs)}"
        )

    mounted: list[str] = []
    for token in shlex.split(install_runs[0]):
        if not token.startswith("--mount="):
            continue
        options = _parse_mount_spec(token)
        target = options.get("target") or ""
        if options.get("type") != "bind" and not target.startswith("/sources"):
            continue
        if options.get("type") != "bind":
            raise AssertionError(f"Expected bind mount for {target!r}: {token}")
        if not target.startswith("/sources/"):
            raise AssertionError(f"Bind mount target must be under /sources/: {token}")
        name = target.removeprefix("/sources/")
        if not name or "/" in name:
            raise AssertionError(f"Bind mount target must name one adapter: {token}")
        source_stage = options.get("from")
        if source_stage != name:
            raise AssertionError(
                f"Bind mount stage/target mismatch (from={source_stage!r}, target={target!r})"
            )
        readonly = ("ro" in options and options["ro"] not in {"false", "0"}) or (
            "readonly" in options and options["readonly"] not in {"false", "0"}
        )
        writable = ("rw" in options and options["rw"] not in {"false", "0"}) or (
            "readwrite" in options and options["readwrite"] not in {"false", "0"}
        )
        if readonly or not writable:
            raise AssertionError(
                f"Bind mount for {name!r} must be writable (rw): {token}"
            )
        mounted.append(name)

    if len(mounted) != len(set(mounted)):
        raise AssertionError(f"Duplicate /sources bind mounts in Dockerfile: {mounted}")
    if set(mounted) != expected_set:
        missing = sorted(expected_set - set(mounted))
        extra = sorted(set(mounted) - expected_set)
        raise AssertionError(
            "Dockerfile /sources bind mounts drifted from compatibility manifest "
            f"(missing={missing}, extra={extra})"
        )


def test_dockerfile_local_contexts_match_compatibility_manifest():
    manifest = json.loads((ROOT / ".github/adapter-compatibility.json").read_text())
    transports = {entry["transport"] for entry in manifest}
    assert {"telegram", "discord", "bitchat", "irc"} <= transports
    _validate_dockerfile_local_contexts((ROOT / "Dockerfile").read_text(), manifest)


@pytest.mark.parametrize(
    "drift",
    [
        "missing_stage",
        "extra_stage",
        "duplicate_stage",
        "missing_mount",
        "extra_mount",
        "duplicate_mount",
        "mismatched_from",
        "readonly_mount",
        "stray_mount",
    ],
)
def test_dockerfile_local_context_drift_check_fails_closed(drift):
    manifest = json.loads((ROOT / ".github/adapter-compatibility.json").read_text())
    dockerfile = (ROOT / "Dockerfile").read_text()
    if drift == "missing_stage":
        mutated = dockerfile.replace("FROM scratch AS irc\n", "", 1)
    elif drift == "extra_stage":
        mutated = dockerfile.replace(
            "FROM scratch AS irc\n",
            "FROM scratch AS irc\nFROM scratch AS phantom\n",
            1,
        )
    elif drift == "duplicate_stage":
        mutated = dockerfile.replace(
            "FROM scratch AS irc\n",
            "FROM scratch AS irc\nFROM scratch AS irc\n",
            1,
        )
    elif drift == "missing_mount":
        mutated = dockerfile.replace(
            "    --mount=type=bind,from=irc,rw,target=/sources/irc \\\n", "", 1
        )
    elif drift == "extra_mount":
        mutated = dockerfile.replace(
            "    --mount=type=bind,from=irc,rw,target=/sources/irc \\\n",
            "    --mount=type=bind,from=irc,rw,target=/sources/irc \\\n"
            "    --mount=type=bind,from=phantom,rw,target=/sources/phantom \\\n",
            1,
        )
    elif drift == "duplicate_mount":
        mutated = dockerfile.replace(
            "    --mount=type=bind,from=irc,rw,target=/sources/irc \\\n",
            "    --mount=type=bind,from=irc,rw,target=/sources/irc \\\n"
            "    --mount=type=bind,from=irc,rw,target=/sources/irc \\\n",
            1,
        )
    elif drift == "mismatched_from":
        mutated = dockerfile.replace(
            "--mount=type=bind,from=irc,rw,target=/sources/irc",
            "--mount=type=bind,from=discord,rw,target=/sources/irc",
            1,
        )
    elif drift == "readonly_mount":
        mutated = dockerfile.replace(
            "--mount=type=bind,from=irc,rw,target=/sources/irc",
            "--mount=type=bind,from=irc,target=/sources/irc",
            1,
        )
    else:
        mutated = dockerfile.replace(
            "RUN /opt/venv/bin/python /core/docker/verify.py --prepare",
            "RUN --mount=type=bind,from=irc,rw,target=/sources/irc "
            "/opt/venv/bin/python /core/docker/verify.py --prepare",
            1,
        )
    assert mutated != dockerfile
    with pytest.raises(AssertionError):
        _validate_dockerfile_local_contexts(mutated, manifest)


def test_all_manifest_adapters_support_local_build_and_install_selection(tmp_path):
    manifest = json.loads((ROOT / ".github/adapter-compatibility.json").read_text())
    all_local = {entry["transport"] for entry in manifest}
    expected_all = []
    for entry in manifest:
        transport = entry["transport"]
        checkout = tmp_path / transport
        checkout.mkdir()
        (checkout / "pyproject.toml").write_text(
            f'[project]\nname = "{entry["distribution"]}"\n'
        )
        argv = builder.command(
            arguments(adapters=transport, local=[f"{transport}={checkout}"])
        )
        assert f"{transport}={checkout}" in argv
        assert f"MEDRE_LOCAL_ADAPTERS={transport}" in argv

        spec = entry["distribution"]
        if extras := entry.get("extras"):
            spec += f"[{extras}]"
        expected_req = f"{spec} @ file:///sources/{transport}"
        expected_all.append(expected_req)
        assert installer.requirements(manifest, transport, "git", {transport}) == [
            expected_req
        ]

    assert installer.requirements(manifest, "all", "git", all_local) == expected_all


def test_checked_local_sources_requires_mounted_pyproject(tmp_path):
    installer.checked_local_sources(set(), tmp_path)
    with pytest.raises(ToolManagementError, match="telegram"):
        installer.checked_local_sources({"telegram"}, tmp_path)
    empty_stage = tmp_path / "telegram"
    empty_stage.mkdir()
    with pytest.raises(ToolManagementError, match="telegram"):
        installer.checked_local_sources({"telegram"}, tmp_path)
    (empty_stage / "pyproject.toml").write_text(
        '[project]\nname = "medre-adapter-telegram"\n'
    )
    installer.checked_local_sources({"telegram"}, tmp_path)


def test_verify_installed_adapters_enforces_entry_points_and_local_provenance(tmp_path):
    sources_root = tmp_path / "sources"
    manifest = [
        {"transport": "telegram", "distribution": "medre-adapter-telegram"},
        {"transport": "discord", "distribution": "medre-adapter-discord"},
    ]
    local_url = (sources_root / "telegram").resolve().as_uri()
    valid_direct = {
        "medre-adapter-telegram": json.dumps({"url": local_url, "dir_info": {}})
    }

    installer.verify_installed_adapters(
        manifest,
        ["telegram", "discord"],
        {"telegram"},
        registered_providers={"telegram", "discord"},
        direct_urls=valid_direct,
        sources_root=sources_root,
    )
    # Disabled or non-manifest aliases do not trigger false manifest failures.
    installer.verify_installed_adapters(
        manifest,
        ["telegram", "custom_plugin"],
        {"telegram"},
        registered_providers={"telegram"},
        direct_urls=valid_direct,
        sources_root=sources_root,
    )
    with pytest.raises(ToolManagementError, match="discord"):
        installer.verify_installed_adapters(
            manifest,
            ["telegram", "discord"],
            {"telegram"},
            registered_providers={"telegram"},
            direct_urls=valid_direct,
            sources_root=sources_root,
        )
    for bad_direct in (
        {},
        {"medre-adapter-telegram": None},
        {"medre-adapter-telegram": "not-json"},
        {
            "medre-adapter-telegram": json.dumps(
                {"url": "https://github.com/example/telegram.git", "vcs_info": {}}
            )
        },
        {
            "medre-adapter-telegram": json.dumps(
                {"url": local_url, "dir_info": {"editable": True}}
            )
        },
    ):
        with pytest.raises(ToolManagementError, match="telegram"):
            installer.verify_installed_adapters(
                manifest,
                ["telegram"],
                {"telegram"},
                registered_providers={"telegram"},
                direct_urls=bad_direct,
                sources_root=sources_root,
            )


def test_local_install_registers_entry_point_and_local_direct_url(tmp_path):
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("The local adapter installation proof requires uv")
    sources_root = tmp_path / "sources"
    checkout = sources_root / "telegram"
    checkout.mkdir(parents=True)
    (checkout / "pyproject.toml").write_text(
        '[project]\nname = "medre-adapter-telegram"\nversion = "1.0"\n'
        '[project.entry-points."medre.adapters"]\ntelegram = "example_telegram:provider"\n'
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
    )
    (checkout / "backend.py").write_text(
        BACKEND.replace(
            '"[medre.adapters]\\n" + name + " = " + name + ":main\\n"',
            '"[medre.adapters]\\ntelegram = " + name + ":main\\n"',
        )
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    env.pop("PYTHONPATH", None)
    env.update(
        UV_CACHE_DIR=str(tmp_path / "uv-cache"),
        UV_PYTHON_DOWNLOADS="never",
        UV_NO_CONFIG="1",
    )
    venv = tmp_path / "venv"
    run([uv, "venv", "--python", sys.executable, str(venv)], env=env)
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    req_file = tmp_path / "requirements.txt"
    requirements = [f"medre-adapter-telegram @ {checkout.resolve().as_uri()}"]
    req_file.write_text("\n".join(requirements) + "\n")
    command = installer.install_command(req_file, requirements)
    command[0] = uv
    command[command.index("/opt/venv/bin/python")] = str(python)
    command.remove("/core")
    run([*command, "--no-index"], env=env)
    observed = json.loads(
        run(
            [
                str(python),
                "-c",
                "import importlib.metadata as m, json; "
                "print(json.dumps({"
                "'providers': sorted(ep.name for ep in m.entry_points(group='medre.adapters')), "
                "'direct_url': m.distribution('medre-adapter-telegram').read_text('direct_url.json')"
                "}))",
            ],
            env=env,
        )
    )
    manifest = [{"transport": "telegram", "distribution": "medre-adapter-telegram"}]
    installer.verify_installed_adapters(
        manifest,
        ["telegram"],
        {"telegram"},
        registered_providers=set(observed["providers"]),
        direct_urls={"medre-adapter-telegram": observed["direct_url"]},
        sources_root=sources_root,
    )
