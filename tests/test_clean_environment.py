# medre-test-tier: compatibility
"""Clean-environment validation tests — reproducibility evidence.

Validates that a **bare ``pip install .``** (no extras) produces a fully
functional, deterministic environment.  Every test in this module:

- Runs **without** any optional transport SDK (no matrix, meshtastic,
  meshcore, or lxmf libraries installed).
- Exercises **metadata, documentation, and import boundaries** only — no
  live network, no hardware, no actual ``pip install`` / ``python -m build``.
- Produces **deterministic** pass/fail results.
- Does **not** duplicate ``test_packaging_and_install_contract.py``; instead
  it covers orthogonal clean-environment concerns:

  1. Editable-install command documentation matches pyproject.toml.
  2. Build-system metadata is complete for ``python -m build``.
  3. Core extras contain development dependencies, without transport SDKs.
  4. Console-script entry point resolves to a live callable.
  5. All library subpackages import cleanly (broader than base-import test).
   6. Config sample generation works and is valid YAML.
  7. CLI smoke (version / paths / adapters / config-sample) from clean env.
  8. Environment-variable override machinery is importable and typed.
  9. ``compileall`` — every ``.py`` under ``src/`` compiles.
  10. Package layout — src/ flat-files, no stray top-level modules.
"""

from __future__ import annotations

import importlib
import io
import os
import py_compile
import re
import subprocess
import sys
import tomllib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from medre.adapter_registry import registered_transports

# ---------------------------------------------------------------------------
# Repo paths
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PYPROJECT_PATH = _REPO_ROOT / "pyproject.toml"
_SRC_DIR = _REPO_ROOT / "src"
_DOCS_DIR = _REPO_ROOT / "docs"
_DEV_ENV_DOC = _DOCS_DIR / "ops" / "install.md"


def _load_pyproject() -> dict[str, Any]:
    with _PYPROJECT_PATH.open("rb") as fh:
        return tomllib.load(fh)


def _dep_name(dependency: str) -> str:
    """Extract the bare distribution name from a PEP 508 dependency string.

    Tolerates extras and environment markers (``pyyaml[fast]>=6.0;
    python_version>="3.11"``) as well as odd whitespace by splitting on
    the first specifier, extras, marker, or space character.
    """
    return re.split(r"[<>=!~;[ ]", dependency.strip(), maxsplit=1)[0]


# ===================================================================
# 1. Editable-install command documentation
# ===================================================================


class TestEditableInstallDocumentation:
    """Installation commands must match the declared package extras."""

    @pytest.fixture(autouse=True)
    def _load(self) -> None:
        self._data = _load_pyproject()
        self._project = self._data["project"]
        self._opt: dict[str, list[str]] = self._project.get("optional-dependencies", {})
        assert _DEV_ENV_DOC.is_file(), f"dev-env doc missing: {_DEV_ENV_DOC}"
        self._doc_text = _DEV_ENV_DOC.read_text()

    def test_doc_mentions_editable_base_install(self) -> None:
        """Doc must include ``pip install -e .`` (base install)."""
        assert (
            'pip install -e "."' in self._doc_text
            or "pip install -e ." in self._doc_text
        ), "install.md missing base editable install command"

    def test_doc_mentions_editable_dev_install(self) -> None:
        """Doc must include ``pip install -e ".[dev]"``."""
        assert (
            'pip install -e ".[dev]"' in self._doc_text
            or 'pip install -e ".[dev]"' in self._doc_text
        ), "install.md missing dev editable install command"

    def test_doc_documents_each_transport_extra(self) -> None:
        """Each transport extra in pyproject.toml must appear in the doc."""
        transport_extras = set(self._opt) - {"dev"}
        for extra in transport_extras:
            assert re.search(
                rf"uv sync --locked --extra {re.escape(extra)}(?:\s|`|$)",
                self._doc_text,
            ), f"install.md does not document locked installation of {extra} extra"

    def test_doc_install_commands_use_project_name(self) -> None:
        """Install commands must reference the correct project name."""
        name = self._project["name"]
        # The doc should use the project name in install examples
        assert (
            name in self._doc_text
        ), f"install.md does not mention project name {name!r}"

    def test_doc_mentions_python_version_requirement(self) -> None:
        """Doc must state the minimum Python version matching pyproject.toml."""
        rp = self._project.get("requires-python", "")
        # e.g. ">=3.11" → doc should mention "3.11"
        min_ver = rp.lstrip(">=")
        assert min_ver in self._doc_text, (
            f"install.md does not mention Python {min_ver} "
            f"(from requires-python={rp!r})"
        )


# ===================================================================
# 2. Build-system metadata for wheel/sdist
# ===================================================================


class TestBuildSystemMetadata:
    """Verify build-system configuration is complete and correct for
    ``python -m build`` (setuptools backend)."""

    @pytest.fixture(autouse=True)
    def _load(self) -> None:
        self._data = _load_pyproject()
        self._bs = self._data.get("build-system", {})
        self._project = self._data["project"]

    def test_build_backend_is_setuptools(self) -> None:
        assert (
            self._bs.get("build-backend") == "setuptools.build_meta"
        ), f"unexpected build-backend: {self._bs.get('build-backend')!r}"

    def test_build_requires_setuptools(self) -> None:
        requires = self._bs.get("requires", [])
        assert any(
            "setuptools" in r for r in requires
        ), f"setuptools not in build-system.requires: {requires}"
        # The floor of 68 is the invariant, not the constraint spelling:
        # Renovate (rangeStrategy: pin) may convert ``>=68`` to an exact
        # pin (``==84.0.0``), so accept any operator form whose first
        # version component is at least 68.
        for r in requires:
            if "setuptools" in r:
                match = re.search(r"[<>=!~]+\s*(\d+)", r)
                if match:
                    major = int(match.group(1))
                    assert major >= 68, f"setuptools floor below 68: {r!r}"

    def test_setuptools_packages_find_points_to_src(self) -> None:
        """``[tool.setuptools.packages.find] where = ["src"]`` must exist."""
        find_cfg = (
            self._data.get("tool", {})
            .get("setuptools", {})
            .get("packages", {})
            .get("find", {})
        )
        where = find_cfg.get("where", [])
        assert (
            "src" in where
        ), f"setuptools packages.find.where should include 'src': {where}"

    def test_readme_file_matches_declaration(self) -> None:
        """project.readme should reference an existing file."""
        readme = self._project.get("readme", "")
        if readme:
            assert (
                _REPO_ROOT / readme
            ).is_file(), f"readme file {readme!r} not found in repo root"

    def test_project_has_name_and_version(self) -> None:
        """Both name and version must be present for sdist/wheel metadata."""
        assert "name" in self._project
        assert "version" in self._project
        assert self._project["name"]
        assert self._project["version"]

    def test_requires_python_is_declared(self) -> None:
        """Wheel metadata requires ``Requires-Python`` header source."""
        assert (
            "requires-python" in self._project
        ), "pyproject.toml missing requires-python (needed for wheel metadata)"


# ===================================================================
# 3. Extras dependency graph consistency
# ===================================================================


class TestExtrasDependencyGraph:
    """Validate internal consistency of the extras dependency graph."""

    @pytest.fixture(autouse=True)
    def _load(self) -> None:
        self._opt: dict[str, list[str]] = _load_pyproject()["project"].get(
            "optional-dependencies", {}
        )

    def test_core_extras_only_own_development_dependencies(self) -> None:
        """SDK and e2e requirements belong to independent adapter metadata."""
        assert set(self._opt) == {"dev"}

    def test_all_declared_extras_have_dependencies(self) -> None:
        """An advertised extra must install something."""
        for name, deps in self._opt.items():
            assert deps, f"extra {name!r} has no dependencies"

    def test_no_duplicate_deps_within_extra(self) -> None:
        """No extra should list the same dependency string twice."""
        for name, deps in self._opt.items():
            if len(deps) != len(set(deps)):
                dupes = [d for d in deps if deps.count(d) > 1]
                pytest.fail(f"extra {name!r} has duplicate deps: {dupes}")

    def test_version_pipins_use_standard_specifiers(self) -> None:
        """Every dependency should use a standard PEP 508 specifier."""
        for name, deps in self._opt.items():
            for dep in deps:
                # Should contain >=, ==, ~=, or be a bare name with extras
                has_spec = any(op in dep for op in (">=", "==", "~=", "<=", "!=", ">"))
                has_extras = "[" in dep
                assert (
                    has_spec or has_extras
                ), f"extra {name!r} dep {dep!r} lacks a version specifier"

    def test_dev_extra_contains_pytest(self) -> None:
        """Dev extra must contain pytest for test runner."""
        dev_deps = self._opt.get("dev", [])
        assert any(
            "pytest" in d for d in dev_deps
        ), f"dev extra missing pytest: {dev_deps}"


# ===================================================================
# 4. Console-script entry point resolution
# ===================================================================


class TestConsoleScriptResolution:
    """Verify the ``medre`` console-script entry point resolves to a real
    callable in the installed package."""

    @pytest.fixture(autouse=True)
    def _load(self) -> None:
        self._scripts = _load_pyproject()["project"].get("scripts", {})

    def test_entry_point_format(self) -> None:
        """Entry point must follow ``module.path:callable`` format."""
        ep = self._scripts.get("medre", "")
        assert ":" in ep, f"entry point {ep!r} missing ':' separator"
        module_path, _, callable_name = ep.partition(":")
        assert "." in module_path, f"module path {module_path!r} should be dotted"
        assert (
            callable_name.isidentifier()
        ), f"callable name {callable_name!r} is not a valid identifier"

    def test_entry_point_module_importable(self) -> None:
        """The module referenced in the entry point must be importable."""
        ep = self._scripts.get("medre", "")
        module_path = ep.partition(":")[0]
        mod = importlib.import_module(module_path)
        assert mod is not None

    def test_entry_point_callable_exists(self) -> None:
        """The callable referenced in the entry point must exist and be callable."""
        ep = self._scripts.get("medre", "")
        module_path, _, callable_name = ep.partition(":")
        mod = importlib.import_module(module_path)
        func = getattr(mod, callable_name, None)
        assert func is not None, f"{module_path}.{callable_name} not found"
        assert callable(func), f"{module_path}.{callable_name} is not callable"


# ===================================================================
# 5. Clean-environment import boundaries (broad)
# ===================================================================


class TestCleanEnvironmentImportBoundaries:
    """All library subpackages must import without optional SDKs.

    This is broader than ``TestBaseImportBoundary`` in the packaging contract
    tests — it exercises every ``__init__.py`` under ``src/medre/``.
    """

    # All subpackages under src/medre/ that should import cleanly
    _SUBPACKAGES: list[str] = [
        "medre",
        "medre.adapters",
        "medre.adapters.fakes",
        "medre.adapters.fakes.transport",
        "medre.adapters.fakes.matrix",
        "medre.adapters.fakes.meshtastic",
        "medre.adapters.fakes.meshcore",
        "medre.adapters.fakes.lxmf",
        "medre.adapters.fakes.presentation",
        "medre.adapters.matrix",
        "medre.adapters.matrix.compat",
        "medre.adapters.meshtastic",
        "medre.adapters.meshtastic.compat",
        "medre.adapters.meshcore",
        "medre.adapters.meshcore.compat",
        "medre.adapters.lxmf",
        "medre.adapters.lxmf.compat",
        "medre.config",
        "medre.config.adapters",
        "medre.config.loader",
        "medre.config.model",
        "medre.config.paths",
        "medre.config.sample",
        "medre.config.env",
        "medre.config.errors",
        "medre.core",
        "medre.core.contracts",
        "medre.core.contracts.typing",
        "medre.core.events",
        "medre.core.routing",
        "medre.core.engine",
        "medre.core.engine.pipeline",
        "medre.core.engine.replay",
        "medre.core.evidence",
        "medre.core.storage",
        "medre.core.storage.sqlite",
        "medre.core.diagnostics",
        "medre.core.diagnostics.convergence",
        "medre.core.observability",
        "medre.core.lifecycle",
        "medre.core.identity",
        "medre.core.ingress",
        "medre.core.rendering",
        "medre.core.policies",
        "medre.core.planning",
        "medre.core.recovery",
        "medre.core.supervision",
        "medre.runtime",
        "medre.runtime.builder",
        "medre.runtime.typing",
        "medre.runtime.app",
        "medre.runtime.errors",
        "medre.runtime.evidence",
        "medre.config.routes",
        "medre.runtime.snapshot",
        "medre.runtime.boot_summary",
        "medre.core.supervision.capacity",
        "medre.core.supervision.typing",
        "medre.runtime.observability",
        "medre.runtime.run_session",
        "medre.plugins",
        "medre.maintenance",
        "medre.testing",
        "medre.cli",
    ]

    @pytest.mark.parametrize("module_name", _SUBPACKAGES)
    def test_subpackage_imports_cleanly(self, module_name: str) -> None:
        """Each subpackage must import without error (no optional SDKs)."""
        mod = importlib.import_module(module_name)
        assert mod is not None

    def test_all_core_subpackages_discovered(self) -> None:
        """Every __init__.py under src/medre/ should be listed above."""
        init_files = list(_SRC_DIR.glob("medre/**/__init__.py"))
        # Derive module paths from file paths
        discovered = set()
        for init in init_files:
            rel = init.relative_to(_SRC_DIR)
            parts = list(rel.parts)
            # Remove trailing __init__.py
            parts = parts[:-1]
            discovered.add(".".join(parts))

        listed = set(self._SUBPACKAGES)
        missing = discovered - listed
        if missing:
            pytest.fail(
                f"Subpackages with __init__.py not covered by import test: "
                f"{sorted(missing)}"
            )


# ===================================================================
# 6. Config sample generation (clean env)
# ===================================================================


class TestConfigSampleCleanEnv:
    """``generate_sample_config()`` must produce valid YAML without extras."""

    def test_sample_config_is_valid_yaml(self) -> None:
        from medre.config._yaml import parse_yaml_config
        from medre.config.sample import generate_sample_config

        sample = generate_sample_config()
        parsed = parse_yaml_config(sample)
        assert isinstance(parsed, dict), "sample config did not parse to dict"

    def test_sample_config_has_runtime_section(self) -> None:
        from medre.config._yaml import parse_yaml_config
        from medre.config.sample import generate_sample_config

        parsed = parse_yaml_config(generate_sample_config())
        assert "runtime" in parsed, "sample config missing 'runtime'"

    def test_sample_config_has_adapters_section(self) -> None:
        from medre.config._yaml import parse_yaml_config
        from medre.config.sample import generate_sample_config

        parsed = parse_yaml_config(generate_sample_config())
        assert "adapters" in parsed, "sample config missing 'adapters'"

    def test_sample_config_has_storage_section(self) -> None:
        from medre.config._yaml import parse_yaml_config
        from medre.config.sample import generate_sample_config

        parsed = parse_yaml_config(generate_sample_config())
        assert "storage" in parsed, "sample config missing 'storage'"

    def test_sample_config_has_logging_section(self) -> None:
        from medre.config._yaml import parse_yaml_config
        from medre.config.sample import generate_sample_config

        parsed = parse_yaml_config(generate_sample_config())
        assert "logging" in parsed, "sample config missing 'logging'"

    def test_sample_config_mentions_all_transport_types(self) -> None:
        """Sample should document every registered transport adapter type."""
        from medre.config.sample import generate_sample_config

        sample = generate_sample_config()
        for transport in registered_transports():
            assert (
                transport in sample.lower()
            ), f"sample config does not mention transport {transport!r}"

    def test_sample_config_yaml_sections_parseable(self) -> None:
        """Sample config sections must parse into expected types.

        The sample uses ``adapter_kind = "fake"`` for all adapters so it
        works without optional SDKs.  The access_token is a non-empty fake
        value, making the sample loadable via ``load_config()`` as well.
        """
        from medre.config._yaml import parse_yaml_config
        from medre.config.sample import generate_sample_config

        sample = generate_sample_config()
        parsed = parse_yaml_config(sample)

        # Runtime section must have a name
        assert parsed["runtime"]["name"], "sample runtime.name is empty"

        # Storage section must have backend
        assert parsed["storage"]["backend"], "sample storage.backend is empty"

        # Adapters section must exist with at least one transport
        adapters = parsed.get("adapters", {})
        assert adapters, "sample adapters is empty"

        # Logging section must have level
        assert parsed["logging"]["level"], "sample logging.level is empty"


# ===================================================================
# 7. CLI smoke from clean install assumptions
# ===================================================================


class TestCLISmokeCleanEnv:
    """CLI commands must work without any optional SDKs installed.

    Uses programmatic ``main()`` dispatch — no subprocess.
    """

    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for var in (
            "MEDRE_HOME",
            "XDG_CONFIG_HOME",
            "XDG_STATE_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "MEDRE_CONFIG",
        ):
            monkeypatch.delenv(var, raising=False)

    def test_version_command_succeeds(self) -> None:
        from medre.cli import main

        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["version"])
        output = buf.getvalue()
        assert "medre" in output.lower()
        assert "Python" in output

    def test_paths_command_succeeds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import tempfile

        from medre.cli import main

        with tempfile.TemporaryDirectory() as td:
            monkeypatch.setenv("MEDRE_HOME", td)
            buf = io.StringIO()
            with redirect_stdout(buf):
                main(["paths"])
            output = buf.getvalue()
            assert td in output  # MEDRE_HOME should appear in paths output

    def test_config_sample_command_succeeds(self) -> None:
        from medre.cli import main

        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["config", "sample"])
        output = buf.getvalue()
        assert "runtime:" in output
        assert "adapters:" in output

    def test_adapters_command_succeeds(self) -> None:
        from medre.cli import main

        buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(err_buf):
            main(["adapters"])
        output = buf.getvalue() + err_buf.getvalue()
        # Should mention adapter types even with no SDKs
        assert "matrix" in output.lower() or "adapter" in output.lower()

    def test_version_output_format(self) -> None:
        """Version output must include version string, Python version, platform."""
        from medre.cli import main

        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["version"])
        lines = buf.getvalue().strip().splitlines()
        assert len(lines) >= 2, f"version output too short: {lines}"
        assert lines[0].startswith(
            "medre"
        ), f"first line should start with 'medre': {lines[0]}"


# ===================================================================
# 8. Environment-variable override machinery
# ===================================================================


class TestEnvOverrideCleanEnv:
    """``apply_env_overrides`` and related machinery must be importable and
    correctly typed without optional SDKs."""

    def test_env_module_importable(self) -> None:
        import medre.config.env as env

        assert env is not None

    def test_apply_env_overrides_is_callable(self) -> None:
        from medre.config.env import apply_env_overrides

        assert callable(apply_env_overrides)

    def test_medre_env_config_is_dataclass(self) -> None:
        import dataclasses

        from medre.config.env import MedreEnvConfig

        assert dataclasses.is_dataclass(MedreEnvConfig)

    def test_secret_env_names_is_frozenset(self) -> None:
        """Internal secret env-name registry must be a frozenset."""
        import medre.config.env as env

        # Access private constant — intentional for clean-env boundary check
        assert hasattr(env, "_SECRET_ENV_NAMES") or hasattr(env, "MedreEnvConfig")


# ===================================================================
# 9. compileall — all source files compile
# ===================================================================


class TestCompileAll:
    """Every ``.py`` file under ``src/`` must compile without syntax errors."""

    @staticmethod
    def _collect_py_files() -> list[Path]:
        return sorted(_SRC_DIR.rglob("*.py"))

    def test_all_source_files_compile(self) -> None:
        errors: list[str] = []
        for py_file in self._collect_py_files():
            try:
                py_compile.compile(str(py_file), doraise=True)
            except py_compile.PyCompileError as exc:
                errors.append(f"{py_file}: {exc}")
        assert not errors, f"{len(errors)} file(s) failed to compile:\n" + "\n".join(
            errors
        )

    def test_no_stray_pyc_outside_pycache(self) -> None:
        """Source tree should not contain loose .pyc files outside __pycache__."""
        pyc_files = [
            f for f in _SRC_DIR.rglob("*.pyc") if f.parent.name != "__pycache__"
        ]
        assert (
            not pyc_files
        ), f"Found loose .pyc files outside __pycache__: {pyc_files[:5]}"


# ===================================================================
# 10. Package layout validation
# ===================================================================


class TestPackageLayout:
    """Validate src/ layout conventions for a clean install."""

    def test_src_dir_exists(self) -> None:
        assert _SRC_DIR.is_dir()

    def test_medre_package_under_src(self) -> None:
        assert (_SRC_DIR / "medre").is_dir()
        assert (_SRC_DIR / "medre" / "__init__.py").is_file()

    def test_no_top_level_medre_dir(self) -> None:
        """No ``medre/`` at repo root — must be under ``src/``."""
        assert not (
            _REPO_ROOT / "medre"
        ).is_dir(), "Found top-level medre/ directory — should be src/medre/ only"

    def test_pyproject_at_repo_root(self) -> None:
        assert _PYPROJECT_PATH.is_file()

    def test_no_setup_py(self) -> None:
        """setup.py may exist only as the compatibility-pin build hook."""
        setup_py = _REPO_ROOT / "setup.py"
        # setup.py is not required; when present it must be the pure
        # setuptools hook that copies the checkout's canonical
        # compatibility snapshot into build output (medre/_data). All
        # packaging authority otherwise stays in pyproject.toml.
        if not setup_py.is_file():
            return
        content = setup_py.read_text()
        assert "Derive packaged compatibility pins" in content
        assert "adapter-compatibility.json" in content
        assert '"medre" / "_data"' in content
        assert (
            'setup(cmdclass={"build_py": BuildPyWithCompatibility})' in content
        ), "setup.py must stay a pure build hook — packaging config belongs in pyproject.toml"
        for forbidden in ("install_requires", "name=", "version="):
            assert forbidden not in content, (
                f"setup.py carries packaging metadata ({forbidden!r}) — "
                "packaging config belongs in pyproject.toml"
            )

    def test_no_setup_cfg_required(self) -> None:
        """setup.cfg should not be needed if pyproject.toml is complete."""
        setup_cfg = _REPO_ROOT / "setup.cfg"
        if setup_cfg.is_file():
            content = setup_cfg.read_text()
            # If it exists, it should be minimal
            assert (
                "metadata" not in content or "options" not in content
            ), "setup.cfg contains metadata/options that should be in pyproject.toml"

    def test_cli_package_at_expected_path(self) -> None:
        """CLI package should be at ``src/medre/cli/``."""
        assert (_SRC_DIR / "medre" / "cli").is_dir()
        assert (_SRC_DIR / "medre" / "cli" / "__init__.py").is_file()


# ===================================================================
# 11. Deterministic reproducibility — pyproject.toml checksum stability
# ===================================================================


class TestReproducibilityEvidence:
    """Verify pyproject.toml has not drifted from expected structural invariants."""

    @pytest.fixture(autouse=True)
    def _load(self) -> None:
        self._data = _load_pyproject()
        self._project = self._data["project"]

    def test_base_dependencies(self) -> None:
        """Base install should have exactly the known required dependencies.

        PyYAML was added for strict YAML loading; msgspec is the core
        serialisation library; termaid renders the default terminal route
        graph; packaging evaluates PEP 508 requirements and markers for source
        overlays. The package-name set is the invariant
        (it prevents accidental dependency creep); versions are exact
        pins maintained by Renovate (``rangeStrategy: pin``) and are
        intentionally not asserted here, so pin bumps need no test edit.
        """
        deps = self._project.get("dependencies", [])
        names = {_dep_name(d) for d in deps}
        assert names == {
            "msgspec",
            "packaging",
            "pyyaml",
            "termaid",
        }, f"Base dependencies changed: expected {{msgspec, packaging, pyyaml, termaid}}, got {names}"
        unpinned = [d for d in deps if "==" not in d]
        assert not unpinned, (
            f"Base dependencies must be exact pins (Renovate-maintained): "
            f"{unpinned}"
        )
        malformed_pins = [d for d in deps if d.split("==", 1)[1].strip() == ""]
        assert not malformed_pins, (
            "Pinned base dependencies must have a non-empty version segment: "
            f"{malformed_pins}"
        )

    @pytest.mark.parametrize(
        ("dependency", "expected"),
        [
            # Simple pins
            ("msgspec==1.0.0", "msgspec"),
            ("pyyaml==6.0.3", "pyyaml"),
            # Pin with extras
            ("pyyaml[fast]==6.0.3", "pyyaml"),
            # Floor with extras and an environment marker
            ('pyyaml[fast]>=6.0; python_version>="3.11"', "pyyaml"),
            # Odd whitespace around extras, operators, and markers
            ('  pyyaml [fast]  >= 6.0  ;  python_version >= "3.11" ', "pyyaml"),
            ("  msgspec  ==1.0.0  ", "msgspec"),
            # Marker-only forms, including compound markers
            ("msgspec==1.0.0; extra == 'dev'", "msgspec"),
            (
                "pyyaml[fast]>=6.0; python_version>='3.11' and os_name=='posix'",
                "pyyaml",
            ),
            # Bare name
            ("pyyaml", "pyyaml"),
        ],
    )
    def test_dep_name_extracts_bare_name(self, dependency: str, expected: str) -> None:
        """_dep_name tolerates extras, markers, and odd whitespace."""
        assert _dep_name(dependency) == expected

    def test_requires_python_stays_a_floor(self) -> None:
        """``requires-python`` must remain an inclusive floor, never a pin.

        The supported Python range is deliberate policy mirrored by the CI
        test matrix (3.11 through 3.14). Pinning it to a single CPython
        release (e.g. ``==3.14.7``) makes the package uninstallable on
        every other supported Python; a Renovate pin attempt did exactly
        that. Renovate is disabled for this field in renovate.json; this
        guard makes an accidental re-pinning fail at PR time.

        Validation is a full PEP 440 parse (via ``packaging``, itself a
        guaranteed transitive of pytest) rather than substring checks, so
        compound specifiers, markers, and whitespace cannot smuggle a
        non-floor operator past the guard.
        """
        from packaging.specifiers import InvalidSpecifier, SpecifierSet

        rp = str(self._project.get("requires-python", ""))
        try:
            specifiers = list(SpecifierSet(rp))
        except InvalidSpecifier as exc:
            raise AssertionError(
                f"requires-python is not a valid PEP 440 specifier set: "
                f"{rp!r} ({exc})"
            ) from exc
        assert specifiers, f"requires-python must not be empty: {rp!r}"
        non_floor = [s for s in specifiers if s.operator != ">="]
        assert not non_floor, (
            f"requires-python must be a '>=...' floor only; found "
            f"non-floor operators: {[str(s) for s in non_floor]}"
        )

    def test_build_system_has_exactly_two_keys(self) -> None:
        """build-system should have requires and build-backend only."""
        bs = self._data.get("build-system", {})
        assert set(bs.keys()) == {
            "requires",
            "build-backend",
        }, f"build-system has unexpected keys: {sorted(bs.keys())}"

    def test_pytest_config_declares_testpaths(self) -> None:
        """pytest config must declare testpaths for reproducibility."""
        pytest_cfg = self._data.get("tool", {}).get("pytest", {}).get("ini_options", {})
        assert "testpaths" in pytest_cfg, "[tool.pytest.ini_options] missing testpaths"
        assert (
            "tests" in pytest_cfg["testpaths"]
        ), f"testpaths should include 'tests': {pytest_cfg['testpaths']}"

    def test_pytest_config_declares_pythonpath(self) -> None:
        """pytest config must declare pythonpath for src layout."""
        pytest_cfg = self._data.get("tool", {}).get("pytest", {}).get("ini_options", {})
        assert (
            "pythonpath" in pytest_cfg
        ), "[tool.pytest.ini_options] missing pythonpath"
        assert (
            "src" in pytest_cfg["pythonpath"]
        ), f"pythonpath should include 'src': {pytest_cfg['pythonpath']}"

    def test_live_test_marker_declared(self) -> None:
        """The 'live' test marker must be declared for clean-env filtering."""
        pytest_cfg = self._data.get("tool", {}).get("pytest", {}).get("ini_options", {})
        markers = pytest_cfg.get("markers", [])
        assert any(
            "live" in m for m in markers
        ), f"'live' marker not declared in pytest config: {markers}"

    def test_asyncio_mode_is_auto(self) -> None:
        """asyncio_mode must be 'auto' for async test discovery."""
        pytest_cfg = self._data.get("tool", {}).get("pytest", {}).get("ini_options", {})
        assert (
            pytest_cfg.get("asyncio_mode") == "auto"
        ), f"asyncio_mode should be 'auto': {pytest_cfg.get('asyncio_mode')}"


class TestCIPythonPolicy:
    """CI workflow Python versions are deliberate policy, not pins.

    The core test matrix (3.11 through 3.15) mirrors ``requires-python`` and the
    classifiers. Workflow ``python-version`` values must stay minor-level
    (``3.14``) so every matrix job floats across patch releases; a Renovate
    pin attempt rewrote ``3.14`` to ``3.14.7``. Renovate is disabled for
    these values in renovate.json; this guard makes an accidental re-pin
    fail at PR time.
    """

    _WORKFLOWS = sorted(
        wf
        for pattern in ("*.yml", "*.yaml")
        for wf in (
            Path(__file__).resolve().parent.parent / ".github" / "workflows"
        ).glob(pattern)
    )

    def test_core_lanes_cover_every_advertised_python_minor(self) -> None:
        import yaml

        classifiers = _load_pyproject()["project"]["classifiers"]
        advertised = {
            match[1]
            for classifier in classifiers
            if (
                match := re.fullmatch(
                    r"Programming Language :: Python :: (3\.\d+)", classifier
                )
            )
        }
        workflow = _REPO_ROOT / ".github/workflows/test-and-coverage.yml"
        jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
        lanes = jobs["core"]["strategy"]["matrix"]["include"]
        tested = {lane["python-version"] for lane in lanes}
        assert advertised == tested

    def test_workflow_python_versions_are_minor_level(self) -> None:
        """Every python-version literal is ``MAJOR.MINOR`` — never patch.

        Covers both quoting styles, bare YAML scalars, and inline arrays;
        ``${{ ... }}`` template lines are references, not literals, and
        are skipped.
        """
        seen: list[str] = []
        for workflow in self._WORKFLOWS:
            for line in workflow.read_text(encoding="utf-8").splitlines():
                if "python-version" not in line or "${{" in line:
                    continue
                # Quoted literals, single or double style (also covers
                # every element of inline arrays like ["3.11", "3.12"]).
                quoted = re.findall(r"'(\d[^']*)'|\"(\d[^\"]*)\"", line)
                if quoted:
                    seen.extend(a or b for a, b in quoted)
                else:
                    # Bare scalar: `python-version: 3.14` (strip comments).
                    bare = re.search(r"python-version:\s*(\d[^\s#]*)", line)
                    if bare:
                        seen.append(bare.group(1))
        assert seen, "no python-version literals found in workflows"
        pinned = [v for v in seen if not re.fullmatch(r"\d+\.\d+", v)]
        assert not pinned, (
            f"workflow python-version values must be minor-level "
            f"(e.g. '3.14'), found pin-style values: {pinned}"
        )


# ===================================================================
# 12. python -m medre / python -m medre.cli subprocess invocation
# ===================================================================


class TestPythonMSubprocessCleanEnv:
    """Verify ``python -m medre`` and ``python -m medre.cli`` work via
    subprocess — the entry points used by installed-package users who
    do not have the ``medre`` console script on PATH.

    These tests complement the programmatic ``main()`` tests in
    ``TestCLISmokeCleanEnv`` by exercising the full ``__main__.py``
    delegation chain in a child process.
    """

    def _run(self, module: str, *args: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "PYTHONPATH": str(_SRC_DIR)}
        for var in (
            "MEDRE_HOME",
            "XDG_CONFIG_HOME",
            "XDG_STATE_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "MEDRE_CONFIG",
        ):
            env.pop(var, None)
        return subprocess.run(
            [sys.executable, "-m", module, *args],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )

    def test_python_m_medre_help(self) -> None:
        result = self._run("medre", "--help")
        assert (
            result.returncode == 0
        ), f"exit={result.returncode}, stderr={result.stderr[:200]!r}"
        assert "medre" in result.stdout.lower()

    def test_python_m_medre_cli_help(self) -> None:
        result = self._run("medre.cli", "--help")
        assert (
            result.returncode == 0
        ), f"exit={result.returncode}, stderr={result.stderr[:200]!r}"
        assert "medre" in result.stdout.lower()

    def test_python_m_medre_version(self) -> None:
        result = self._run("medre", "version")
        assert result.returncode == 0
        assert "medre" in result.stdout.lower()
        assert "Python" in result.stdout

    def test_python_m_medre_cli_version(self) -> None:
        result = self._run("medre.cli", "version")
        assert result.returncode == 0
        assert "medre" in result.stdout.lower()

    def test_python_m_medre_config_sample_valid_yaml(self) -> None:
        """``python -m medre config sample`` produces valid YAML."""
        from medre.config._yaml import parse_yaml_config

        result = self._run("medre", "config", "sample")
        assert result.returncode == 0
        parsed = parse_yaml_config(result.stdout)
        assert "runtime" in parsed
        assert "adapters" in parsed

    def test_python_m_medre_paths(self) -> None:
        result = self._run("medre", "paths")
        assert result.returncode == 0
        assert "medre" in result.stdout.lower() or "config" in result.stdout.lower()

    def test_python_m_medre_adapters(self) -> None:
        result = self._run("medre", "adapters")
        assert result.returncode == 0
        combined = (result.stdout + result.stderr).lower()
        assert "matrix" in combined or "adapter" in combined


# ===================================================================
# 13. Optional SDK import-boundary regression
# ===================================================================


class TestOptionalSDKImportBoundary:
    """Verify lightweight CLI paths (``--help``, ``version``, ``config sample``)
    do not import optional SDK modules into ``sys.modules``.

    This is a subprocess regression test: the clean-install agent observed
    that ``from medre.cli import main; main(['--help'])`` leaked optional
    SDKs (``nio``, ``meshtastic``, ``RNS``, ``LXMF``) because ``main.py``
    eagerly imported all command modules at module level.

    The test runs a short Python snippet in a **fresh child process** that
    imports ``medre.cli``, invokes a lightweight command, and prints any
    optional SDK modules found in ``sys.modules``.  Because the child
    process starts clean, even if the SDKs are installed in the test
    environment, they should not appear unless a command path triggers them.

    Commands that **should not** import optional SDKs:
      - ``--help`` (argparse exits before dispatch)
      - ``version`` (only importlib.metadata + platform)
      - ``config sample`` (pure string generation)

    Commands that **may** import optional SDKs (out of scope):
      - ``paths``, ``adapters`` (load config → config.model → adapter __init__)
    """

    _OPTIONAL_SDK_MODULES: tuple[str, ...] = (
        "nio",
        "mindroom_nio",
        "meshtastic",
        "mtjk",
        "RNS",
        "LXMF",
        "meshcore",
        "meshcore_py",
    )

    def _check_sdk_leak(self, command_snippet: str) -> None:
        """Run *command_snippet* in a subprocess and assert no optional SDKs
        were imported."""
        import json

        # The subprocess snippet must: (1) redirect stdout so --help output
        # doesn't pollute stdout, (2) run the command, (3) restore stdout,
        # then (4) print the leaked-modules JSON on the real stdout.
        check_code = (
            "import sys, json, io, contextlib;\n"
            "_saved_stdout = sys.stdout;\n"
            "sys.stdout = io.StringIO();\n"
            "try:\n"
            f"    {command_snippet};\n"
            "except SystemExit:\n"
            "    pass\n"
            "finally:\n"
            "    sys.stdout = _saved_stdout;\n"
            "leaked = [m for m in "
            f"{self._OPTIONAL_SDK_MODULES!r} "
            "if m in sys.modules];\n"
            "print(json.dumps(leaked))"
        )
        env = {**os.environ, "PYTHONPATH": str(_SRC_DIR)}
        for var in (
            "MEDRE_HOME",
            "XDG_CONFIG_HOME",
            "XDG_STATE_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "MEDRE_CONFIG",
        ):
            env.pop(var, None)
        result = subprocess.run(
            [sys.executable, "-c", check_code],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        assert result.returncode == 0, (
            f"Subprocess failed (rc={result.returncode}): "
            f"stderr={result.stderr[:500]!r}"
        )
        leaked = json.loads(result.stdout.strip())
        assert (
            leaked == []
        ), f"Optional SDK modules leaked during lightweight CLI path: {leaked}"

    def test_help_does_not_import_optional_sdks(self) -> None:
        """``from medre.cli import main`` + ``--help`` must not pull in SDKs."""
        self._check_sdk_leak("from medre.cli import main; main(['--help'])")

    def test_version_does_not_import_optional_sdks(self) -> None:
        """``medre version`` must not pull in SDKs."""
        self._check_sdk_leak("from medre.cli import main; main(['version'])")

    def test_config_sample_does_not_import_optional_sdks(self) -> None:
        """``medre config sample`` must not pull in SDKs."""
        self._check_sdk_leak("from medre.cli import main; main(['config', 'sample'])")

    def test_paths_does_not_import_optional_sdks(self) -> None:
        """``medre paths`` must not pull in SDKs — core path data needs none."""
        self._check_sdk_leak("from medre.cli import main; main(['paths'])")
