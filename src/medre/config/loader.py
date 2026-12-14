"""YAML configuration file loader for MEDRE.

Public API
----------
:func:`load_config`
    Find, read, and parse the YAML config file into a :class:`RuntimeConfig`.
:func:`find_config`
    Search for a config file along the defined search path.
:class:`ConfigSource`
    Enum indicating where the config file was found.
"""

from __future__ import annotations

import math
import os
import re
import stat
import tempfile
from dataclasses import replace
from enum import Enum
from pathlib import Path
from typing import Any

from medre.adapter_registry import iter_adapter_specs, registered_transports
from medre.adapter_spec import AdapterSpec
from medre.config._yaml import StrictYAMLError, parse_yaml_config
from medre.config.errors import (
    ConfigFileError,
    ConfigNotFoundError,
    ConfigValidationError,
)
from medre.config.model import (
    CEILING_SWEEP_DEFAULT_INTERVAL_SECONDS,
    CEILING_SWEEP_DEFAULT_LIMIT,
    DEADLINE_SWEEP_DEFAULT_INTERVAL_SECONDS,
    DEADLINE_SWEEP_DEFAULT_LIMIT,
    AdapterConfigSet,
    AttachmentConfig,
    CeilingSweepConfig,
    ContentCeilingConfig,
    ContentRetentionConfig,
    DeadlineSweepConfig,
    GenericAdapterRuntimeConfig,
    LoggingConfig,
    RetryConfig,
    RuntimeConfig,
    RuntimeLimits,
    RuntimeOptions,
    StorageConfig,
)
from medre.config.paths import MedrePaths, MedrePathsError, resolve
from medre.config.routes import RouteConfigSet
from medre.core.observability.log_levels import VALID_LEVEL_NAMES

# ---------------------------------------------------------------------------
# Config source enum
# ---------------------------------------------------------------------------


class ConfigSource(Enum):
    """Indicates how the configuration file was located."""

    EXPLICIT = "explicit"  # --config CLI flag
    MEDRE_CONFIG = "MEDRE_CONFIG"  # $MEDRE_CONFIG env var
    MEDRE_HOME = "MEDRE_HOME"  # $MEDRE_HOME/config.yaml
    XDG = "xdg"  # XDG default config path
    LOCAL = "local"  # ./medre.yaml
    SELECTED = "selected"  # Explicitly remembered by medre config use


# ---------------------------------------------------------------------------
# Extension / format guards
# ---------------------------------------------------------------------------

#: File suffixes accepted as YAML config.
_SUPPORTED_YAML_SUFFIXES: frozenset[str] = frozenset({".yaml", ".yml"})

#: Unsupported TOML suffix that must produce a clear format error.
_TOML_SUFFIX = ".toml"

#: Exact message operators see when pointing at a TOML config file.
_TOML_NOT_SUPPORTED_MSG = (
    "TOML config files are no longer supported; use YAML (.yaml or .yml)."
)

#: Top-level keys accepted at the root of a MEDRE config file.
#: Matches :class:`medre.config.model.RuntimeConfig` sections. Any key not
#: in this set is rejected at load time so typos (e.g. ``roues:``) surface
#: as a :class:`ConfigValidationError` instead of silently being dropped.
_KNOWN_ROOT_KEYS: frozenset[str] = frozenset(
    {
        "runtime",
        "logging",
        "storage",
        "retry",
        "attachments",
        "content_retention",
        "content_ceiling",
        "adapters",
        "routes",
    }
)

#: Adapter transport group names accepted under ``adapters:``. Any key not
#: in this set (e.g. ``matrixx``) is rejected so a typo doesn't silently
#: load with no adapters configured.
_KNOWN_TRANSPORTS: frozenset[str] = frozenset(registered_transports())

#: Keys accepted in the top-level ``[retry]`` section (global retry policy).
#: Per-route retry sections have their own accepted-keys set in
#: :mod:`medre.config.routes`.
_GLOBAL_RETRY_KNOWN_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "interval_seconds",
        "batch_size",
        "max_attempts",
        "deadline_sweep",
        "ceiling_sweep",
    }
)

#: Keys accepted in the ``[retry.deadline_sweep]`` subsection.
_RETRY_DEADLINE_SWEEP_KNOWN_KEYS: frozenset[str] = frozenset(
    {"enabled", "limit", "interval_seconds"}
)

#: Keys accepted in the ``[retry.ceiling_sweep]`` subsection.
_RETRY_CEILING_SWEEP_KNOWN_KEYS: frozenset[str] = frozenset(
    {"enabled", "limit", "interval_seconds"}
)

#: Keys accepted in the top-level ``[runtime]`` section.
_RUNTIME_KNOWN_KEYS: frozenset[str] = frozenset(
    {"name", "shutdown_timeout_seconds", "adapter_start_timeout_seconds", "limits"}
)

#: Keys accepted in the ``[runtime.limits]`` subsection.
_RUNTIME_LIMITS_KNOWN_KEYS: frozenset[str] = frozenset(
    {
        "max_inflight_deliveries",
        "max_inflight_replay_events",
        "shutdown_drain_timeout_seconds",
        "delivery_acquire_timeout_seconds",
        "max_inflight_inbound_admissions",
        "inbound_admission_timeout_seconds",
    }
)

#: Keys accepted in the ``[logging]`` section.
_LOGGING_KNOWN_KEYS: frozenset[str] = frozenset({"level", "format", "overrides"})

#: Keys accepted in the top-level ``[attachments]`` section.
_ATTACHMENTS_KNOWN_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "max_attachment_bytes",
        "max_retained_bytes",
        "max_concurrent_transfers",
        "transfer_timeout_seconds",
    }
)

#: Keys accepted in the top-level ``[content_retention]`` section.
_CONTENT_RETENTION_KNOWN_KEYS: frozenset[str] = frozenset(
    {"enabled", "version", "mode", "interval_seconds", "batch_limit"}
)

#: Keys accepted in the top-level ``[content_ceiling]`` section.
_CONTENT_CEILING_KNOWN_KEYS: frozenset[str] = frozenset({"enabled", "max_age_seconds"})

#: Keys accepted in the ``[storage]`` section.
_STORAGE_KNOWN_KEYS: frozenset[str] = frozenset({"backend", "path"})


def _get_section_dict(
    data: dict[str, Any], key: str, *, section_path: str | None = None
) -> dict[str, Any]:
    """Return a config section as a dict, validating its type.

    A missing key or an explicit ``null`` both return ``{}`` (treated as
    an unset/empty section). Any non-mapping value (list, string, scalar)
    raises :class:`ConfigValidationError` so ``runtime: []`` surfaces as
    a clear error rather than a raw ``AttributeError`` downstream.
    """
    section = data.get(key)
    if section is None:
        return {}
    if not isinstance(section, dict):
        _path = section_path or key
        raise ConfigValidationError(
            f"{_path} must be a mapping (table), got {type(section).__name__}",
            section_path=_path,
        )
    return section


def _reject_unknown_keys(
    section: dict[str, Any],
    known: frozenset[str],
    *,
    section_path: str,
) -> None:
    """Raise :class:`ConfigValidationError` if *section* has unknown keys.

    Sorts the unknown key names by ``repr`` so the error message is
    deterministic. Only key names appear in the message — never values.
    """
    unknown = set(section) - known
    if unknown:
        msg = (
            f"{section_path}: unknown key(s) "
            f"{sorted(unknown, key=lambda k: repr(k))}. "
            f"Accepted keys: {sorted(known)}"
        )
        raise ConfigValidationError(msg, section_path=section_path)


def _validate_config_suffix(path: Path) -> None:
    """Ensure *path* has a supported YAML extension.

    Raises
    ------
    ConfigFileError
        If the suffix is ``.toml`` (with the dedicated unsupported-format message) or
        any other unsupported extension.
    """
    suffix = path.suffix.lower()
    if suffix in _SUPPORTED_YAML_SUFFIXES:
        return
    if suffix == _TOML_SUFFIX:
        raise ConfigFileError(f"{path}: {_TOML_NOT_SUPPORTED_MSG}")
    raise ConfigFileError(
        f"{path}: unsupported config file extension {suffix!r}; " f"use .yaml or .yml"
    )


def _discover_yaml(directory: Path, basename: str) -> Path | None:
    """Find ``{basename}.yaml`` or ``{basename}.yml`` in *directory*.

    ``.yaml`` is preferred over ``.yml``.  Returns ``None`` if neither
    file exists.
    """
    yaml_path = directory / f"{basename}.yaml"
    if yaml_path.is_file():
        return yaml_path
    yml_path = directory / f"{basename}.yml"
    if yml_path.is_file():
        return yml_path
    return None


def _raise_if_unsupported_toml(directory: Path) -> None:
    """Reject unsupported TOML configuration discovered in *directory*.

    A clear format error is preferable to silently reporting "not found" when
    YAML discovery misses. Both previously used basenames are checked.
    """
    for basename in ("config", "medre"):
        toml_path = directory / f"{basename}{_TOML_SUFFIX}"
        if toml_path.is_file():
            raise ConfigFileError(f"{toml_path}: {_TOML_NOT_SUPPORTED_MSG}")


def selected_config_path() -> Path:
    """Path to a private *pointer* to an explicitly chosen config, not its contents."""
    return resolve().config_file.parent / ".selected-config"


def clear_selected_config() -> None:
    """Remove only MEDRE's selection pointer; leave the actual YAML intact."""
    selected_config_path().unlink(missing_ok=True)


def remember_config(path: str | Path) -> Path:
    """Validate a YAML config and atomically remember its absolute location."""
    chosen, _ = find_config(path)
    config, _source, paths = load_config(chosen)
    from medre.config.env import apply_env_overrides

    apply_env_overrides(config, paths)
    if "\n" in str(chosen) or "\r" in str(chosen) or len(str(chosen).encode()) > 4094:
        raise ConfigFileError("Selected config path is too long or contains a newline")
    pointer = selected_config_path()
    pointer.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    name: str | None = None
    owned_fd: int | None = None
    try:
        fd, name = tempfile.mkstemp(prefix=".selected-", dir=pointer.parent)
        owned_fd = fd
        # newline="\n" keeps the pointer free of Windows CR translation; the
        # reader fails closed on any carriage return in the pointer value.
        file = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        owned_fd = None
        with file:
            # mkstemp creates a private file (0600 on POSIX); on Windows,
            # filesystem ACLs govern access to this path-only pointer.
            file.write(str(chosen) + "\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, pointer)
    finally:
        if owned_fd is not None:
            os.close(owned_fd)
        if name is not None and os.path.exists(name):
            os.unlink(name)
    return chosen


def _read_selected_config() -> Path | None:
    """Fail closed on broken/unsafe pointers; never guess an alternate bridge."""
    pointer = selected_config_path()
    try:
        st = pointer.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigFileError(
            f"Cannot read selected-config pointer: {pointer}"
        ) from exc
    if not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
        raise ConfigFileError(f"Invalid selected-config pointer: {pointer}")
    try:
        flags = (
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
        fd = os.open(pointer, flags)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ConfigFileError(f"Invalid selected-config pointer: {pointer}")
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ConfigFileError(f"Invalid selected-config pointer: {pointer}")
        value = raw.decode("utf-8").removesuffix("\n")
    except (OSError, UnicodeError) as exc:
        raise ConfigFileError(
            f"Cannot read selected-config pointer: {pointer}"
        ) from exc
    if not value or "\n" in value or "\r" in value or not Path(value).is_absolute():
        raise ConfigFileError(f"Invalid selected-config pointer: {pointer}")
    chosen = Path(value).resolve()
    if not chosen.is_file():
        raise ConfigFileError(
            f"Selected config is missing: {chosen}. "
            "Run 'medre config use PATH' or 'medre config unset'."
        )
    _validate_config_suffix(chosen)
    return chosen


# ---------------------------------------------------------------------------
# Config file discovery
# ---------------------------------------------------------------------------


def find_config(
    explicit_path: str | Path | None = None,
) -> tuple[Path, ConfigSource]:
    """Locate the MEDRE configuration file.

    Search order:

    1. *explicit_path* — if provided, must exist and have a supported
       YAML extension (``.yaml`` or ``.yml``).
    2. ``MEDRE_CONFIG`` environment variable.
    3. ``$MEDRE_HOME/config.yaml`` (or ``.yml``) — when ``MEDRE_HOME`` is
       set.
    4. Explicitly remembered default (``medre config use PATH``).
    5. XDG config path (``~/.config/medre/config.yaml`` by default).
    6. ``./medre.yaml`` (or ``./medre.yml``) — current working directory.

    ``.yaml`` is preferred over ``.yml`` in every auto-discovery step.
    A ``.toml`` file found via an explicit path, ``MEDRE_CONFIG``, or any
    of the auto-discovery locations (``MEDRE_HOME``, XDG config dir, local
    cwd) is rejected with :data:`_TOML_NOT_SUPPORTED_MSG`.

    Parameters
    ----------
    explicit_path:
        Path provided via ``--config`` CLI flag (or ``None``).

    Returns
    -------
    tuple[Path, ConfigSource]
        The resolved path and its origin.

    Raises
    ------
    ConfigNotFoundError
        If no configuration file could be found.
    ConfigFileError
        If *explicit_path* is provided but does not exist, or if any
        discovered path has an unsupported extension.
    """
    # 1. Explicit path
    if explicit_path is not None:
        p = Path(explicit_path).expanduser().resolve()
        if not p.is_file():
            raise ConfigFileError(f"Config file not found: {p} (specified explicitly)")
        _validate_config_suffix(p)
        return (p, ConfigSource.EXPLICIT)

    checked: list[str] = []

    # 2. MEDRE_CONFIG env var
    medre_config = os.environ.get("MEDRE_CONFIG", "").strip()
    if medre_config:
        p = Path(medre_config).expanduser().resolve()
        if p.is_file():
            _validate_config_suffix(p)
            return (p, ConfigSource.MEDRE_CONFIG)
        raise ConfigFileError(f"Config file not found: {p} (selected by MEDRE_CONFIG)")

    # 3. MEDRE_HOME/config.yaml (or .yml)
    medre_home = os.environ.get("MEDRE_HOME", "").strip()
    if medre_home:
        home = Path(medre_home).expanduser().resolve()
        found = _discover_yaml(home, "config")
        if found is not None:
            return (found, ConfigSource.MEDRE_HOME)
        _raise_if_unsupported_toml(home)
        checked.append(f"MEDRE_HOME config={home / 'config.yaml'}")

    # 4. User-selected default, deliberately below explicit/env/HOME config.
    selected = _read_selected_config()
    if selected is not None:
        return (selected, ConfigSource.SELECTED)

    # 5. XDG default
    paths = resolve()
    if paths.config_dir is not None:
        found = _discover_yaml(paths.config_dir, "config")
        if found is not None:
            return (found, ConfigSource.XDG)
        _raise_if_unsupported_toml(paths.config_dir)
    checked.append(f"XDG config={paths.config_file}")

    # 6. Local ./medre.yaml (or .yml)
    found = _discover_yaml(Path.cwd(), "medre")
    if found is not None:
        return (found, ConfigSource.LOCAL)
    _raise_if_unsupported_toml(Path.cwd())
    checked.append(f"local={Path.cwd() / 'medre.yaml'}")

    # Nothing found
    raise ConfigNotFoundError(
        "No MEDRE configuration file found. Searched:\n"
        + "\n".join(f"  - {desc}" for desc in checked)
        + "\nSelect an existing bridge with: medre config use PATH"
        + "\nGenerate a sample with: medre config sample"
    )


# ---------------------------------------------------------------------------
# Config loader
# ---------------------------------------------------------------------------


def load_config(
    config_path: str | Path | None = None,
) -> tuple[RuntimeConfig, ConfigSource, MedrePaths]:
    """Find, read, and parse the MEDRE YAML configuration.

    Parameters
    ----------
    config_path:
        Optional explicit path (e.g. from ``--config``).  When ``None``,
        :func:`find_config` searches the standard locations.

    Returns
    -------
    tuple[RuntimeConfig, ConfigSource, MedrePaths]
        The parsed configuration, its origin, and the resolved path layout.

    Raises
    ------
    ConfigNotFoundError
        No config file found.
    ConfigFileError
        Config file cannot be read or parsed as valid YAML, or the file
        has an unsupported extension (e.g. ``.toml``).
    """
    path, source = find_config(config_path)
    paths = replace(resolve(), config_file=path)

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigFileError(f"Cannot read config file {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        # read_text decodes the file as UTF-8; a non-UTF-8 config is wrapped
        # as ConfigFileError rather than leaking the raw codec error.
        raise ConfigFileError(f"Config file {path} is not valid UTF-8: {exc}") from exc

    try:
        data = parse_yaml_config(raw, str(path))
    except StrictYAMLError:
        # StrictYAMLError already inherits ConfigFileError and carries a
        # clean, secret-safe message.
        raise

    config = parse_runtime_config(data, paths)
    return (config, source, paths)


# ---------------------------------------------------------------------------
# Internal parsing helpers
# ---------------------------------------------------------------------------


def parse_runtime_config(data: dict[str, Any], paths: MedrePaths) -> RuntimeConfig:
    """Construct a :class:`RuntimeConfig` from a parsed YAML dict.

    The *data* argument is a plain ``dict`` produced by the strict YAML
    parser; the runtime config construction is format-agnostic and feeds
    plain dict/list/scalar values into the typed config dataclasses. This is
    also the authoring interface: callers validate an in-memory document with
    the same models as file loading, without writing a temporary configuration.
    Environment overrides are applied separately, as with ``load_config``.
    """
    # [runtime] section — validate type, then reject unknown keys before
    # reading individual fields so operators see typos first.
    runtime_data = _get_section_dict(data, "runtime")
    _reject_unknown_keys(runtime_data, _RUNTIME_KNOWN_KEYS, section_path="runtime")
    runtime = RuntimeOptions(
        name=runtime_data.get("name", "medre"),
        shutdown_timeout_seconds=runtime_data.get("shutdown_timeout_seconds", 10),
        adapter_start_timeout_seconds=runtime_data.get(
            "adapter_start_timeout_seconds", 60.0
        ),
    ).validate()

    # [runtime.limits] section (nested under [runtime]) — same pattern.
    limits_data = _get_section_dict(
        runtime_data, "limits", section_path="runtime.limits"
    )
    _reject_unknown_keys(
        limits_data, _RUNTIME_LIMITS_KNOWN_KEYS, section_path="runtime.limits"
    )
    limits = RuntimeLimits(
        max_inflight_deliveries=limits_data.get("max_inflight_deliveries", 100),
        max_inflight_replay_events=limits_data.get("max_inflight_replay_events", 100),
        shutdown_drain_timeout_seconds=limits_data.get(
            "shutdown_drain_timeout_seconds", 10
        ),
        delivery_acquire_timeout_seconds=limits_data.get(
            "delivery_acquire_timeout_seconds", 1.0
        ),
        max_inflight_inbound_admissions=limits_data.get(
            "max_inflight_inbound_admissions", 100
        ),
        inbound_admission_timeout_seconds=limits_data.get(
            "inbound_admission_timeout_seconds", 5.0
        ),
    ).validate()

    # [logging] section — validate raw data before constructing LoggingConfig
    log_data = _get_section_dict(data, "logging")
    _validate_logging_section(log_data)

    # Canonicalise level/format/overrides so downstream consumers always
    # receive normalised values regardless of source config casing.
    canonical_level = log_data.get("level", "INFO").upper()
    canonical_format = log_data.get("format", "text").lower()
    raw_overrides = log_data.get("overrides", {})
    canonical_overrides = (
        {k: v.upper() for k, v in raw_overrides.items()}
        if raw_overrides
        else raw_overrides
    )

    logging = LoggingConfig(
        level=canonical_level,
        format=canonical_format,
        overrides=canonical_overrides,
    )

    # [storage] section — expand path placeholders
    storage_data = _get_section_dict(data, "storage")
    _reject_unknown_keys(storage_data, _STORAGE_KNOWN_KEYS, section_path="storage")
    storage_path = storage_data.get("path")
    if storage_path:
        try:
            storage_path = str(paths.expand_placeholder(storage_path))
        except MedrePathsError as exc:
            raise ConfigFileError(
                f"Invalid path placeholder in config field 'storage.path': {exc}"
            ) from exc
    storage = StorageConfig(
        backend=storage_data.get("backend", "sqlite"),
        path=storage_path,
    )

    # [retry] section — validated for operator-friendly errors
    retry_data = _get_section_dict(data, "retry")
    _validate_retry_section(retry_data)
    # [retry.deadline_sweep] subsection (nested under [retry]) — same
    # pattern as [runtime.limits].
    sweep_data = _get_section_dict(
        retry_data, "deadline_sweep", section_path="retry.deadline_sweep"
    )
    _reject_unknown_keys(
        sweep_data,
        _RETRY_DEADLINE_SWEEP_KNOWN_KEYS,
        section_path="retry.deadline_sweep",
    )
    # [retry.ceiling_sweep] subsection — same bounded-sweep pattern.
    ceiling_sweep_data = _get_section_dict(
        retry_data, "ceiling_sweep", section_path="retry.ceiling_sweep"
    )
    _reject_unknown_keys(
        ceiling_sweep_data,
        _RETRY_CEILING_SWEEP_KNOWN_KEYS,
        section_path="retry.ceiling_sweep",
    )
    retry = RetryConfig(
        enabled=retry_data.get("enabled", False),
        interval_seconds=retry_data.get("interval_seconds", 10.0),
        batch_size=retry_data.get("batch_size", 20),
        max_attempts=retry_data.get("max_attempts", 3),
        deadline_sweep=DeadlineSweepConfig(
            enabled=sweep_data.get("enabled", False),
            limit=sweep_data.get("limit", DEADLINE_SWEEP_DEFAULT_LIMIT),
            interval_seconds=sweep_data.get(
                "interval_seconds", DEADLINE_SWEEP_DEFAULT_INTERVAL_SECONDS
            ),
        ),
        ceiling_sweep=CeilingSweepConfig(
            enabled=ceiling_sweep_data.get("enabled", False),
            limit=ceiling_sweep_data.get("limit", CEILING_SWEEP_DEFAULT_LIMIT),
            interval_seconds=ceiling_sweep_data.get(
                "interval_seconds", CEILING_SWEEP_DEFAULT_INTERVAL_SECONDS
            ),
        ),
    ).validate()

    # [adapters.*] sections — validate the type of the adapters section,
    # reject unknown transport group names (e.g. ``matrixx``), then parse
    # each known transport.
    adapters_data = _get_section_dict(data, "adapters")
    unknown_transports = set(adapters_data) - _KNOWN_TRANSPORTS
    if unknown_transports:
        from medre.adapter_registry import adapter_discovery_failures

        broken = [
            f for f in adapter_discovery_failures() if f.transport in unknown_transports
        ]
        if broken:
            raise ConfigValidationError(
                "Broken adapter provider(s): "
                + "; ".join(f"{f.transport}: {f.reason}" for f in broken)
                + ". Run medre adapters check to diagnose installation.",
                section_path="adapters",
            )
        msg = (
            f"adapters: unknown transport group(s): "
            f"{sorted(unknown_transports, key=lambda k: repr(k))}. "
            f"Accepted transports: {sorted(_KNOWN_TRANSPORTS)}. Transport "
            "groups come from installed adapter distributions: run "
            "`medre dev sync` for this checkout's SDK-free compatibility "
            "set, or `medre adapters install <transport>` for one."
        )
        raise ConfigValidationError(msg, section_path="adapters")
    adapter_groups = {
        spec.transport: _parse_adapter_section(adapters_data, spec, paths)
        for spec in iter_adapter_specs()
    }
    adapters = AdapterConfigSet(groups=adapter_groups)

    # Validate adapter config consistency (duplicate IDs, etc.)
    adapters.validate()

    # [routes.*] sections — validate the type of the routes section before
    # RouteConfigSet.from_dict reads it, so ``routes: []`` surfaces as a
    # ConfigValidationError instead of a raw AttributeError on ``.items()``.
    _get_section_dict(data, "routes")
    routes = RouteConfigSet.from_dict(data)
    routes.validate_destinations(
        {adapter_id: transport for transport, adapter_id, _ in adapters.all_configs()}
    )

    # [attachments] section — generic durable-attachment policy.
    attachments_data = _get_section_dict(data, "attachments")
    _reject_unknown_keys(
        attachments_data, _ATTACHMENTS_KNOWN_KEYS, section_path="attachments"
    )
    raw_enabled = attachments_data.get("enabled", False)
    if not isinstance(raw_enabled, bool):
        raise ConfigValidationError(
            "attachments.enabled must be a boolean, "
            f"got {type(raw_enabled).__name__}",
            section_path="attachments",
        )
    attachments = AttachmentConfig(
        enabled=raw_enabled,
        max_attachment_bytes=attachments_data.get("max_attachment_bytes", 10_485_760),
        max_retained_bytes=attachments_data.get("max_retained_bytes", 268_435_456),
        max_concurrent_transfers=attachments_data.get("max_concurrent_transfers", 2),
        transfer_timeout_seconds=attachments_data.get("transfer_timeout_seconds", 60.0),
    ).validate()

    # [content_retention] section — operator retention policy declaration.
    # Disabled by default: an omitted section means no collector and no
    # policy; relay-only additionally requires enabled (validated by the
    # typed dataclass).
    content_retention_data = _get_section_dict(data, "content_retention")
    _reject_unknown_keys(
        content_retention_data,
        _CONTENT_RETENTION_KNOWN_KEYS,
        section_path="content_retention",
    )
    raw_retention_enabled = content_retention_data.get("enabled", False)
    if not isinstance(raw_retention_enabled, bool):
        raise ConfigValidationError(
            "content_retention.enabled must be a boolean, "
            f"got {type(raw_retention_enabled).__name__}",
            section_path="content_retention",
        )
    content_retention = ContentRetentionConfig(
        enabled=raw_retention_enabled,
        version=content_retention_data.get("version", 1),
        mode=content_retention_data.get("mode", "retain"),
        interval_seconds=content_retention_data.get("interval_seconds", 300),
        batch_limit=content_retention_data.get("batch_limit", 25),
    ).validate()

    # [content_ceiling] section — operator hard content privacy ceiling
    # declaration. Enabled by default: an omitted section declares the
    # default 24-hour window (86400 seconds) at admission; an explicit
    # enabled: false opts out. An enabled declaration with an explicit
    # null window is refused (validated by the typed dataclass); an omitted
    # window takes the default 86400 seconds.
    content_ceiling_data = _get_section_dict(data, "content_ceiling")
    _reject_unknown_keys(
        content_ceiling_data,
        _CONTENT_CEILING_KNOWN_KEYS,
        section_path="content_ceiling",
    )
    if not content_ceiling_data:
        # Omitted section: the model declares the default enabled 24-hour
        # ceiling; no explicit keys are forwarded.
        content_ceiling = ContentCeilingConfig()
    else:
        if "enabled" in content_ceiling_data and not isinstance(
            content_ceiling_data["enabled"], bool
        ):
            raise ConfigValidationError(
                "content_ceiling.enabled must be a boolean, "
                f"got {type(content_ceiling_data['enabled']).__name__}",
                section_path="content_ceiling",
            )
        content_ceiling = ContentCeilingConfig(**content_ceiling_data).validate()

    # Reject unknown root-level keys so operator typos (e.g. ``roues:``)
    # surface as a clear error rather than silently dropping the section.
    # Matches ``additionalProperties: false`` on the JSON schemas.
    unknown_root = set(data) - _KNOWN_ROOT_KEYS
    if unknown_root:
        msg = (
            f"Unknown root config key(s): "
            f"{sorted(unknown_root, key=lambda k: (type(k).__name__, repr(k)))}. "
            f"Valid keys are: {sorted(_KNOWN_ROOT_KEYS)}."
        )
        raise ConfigValidationError(msg, section_path="<root>")

    return RuntimeConfig(
        runtime=runtime,
        logging=logging,
        storage=storage,
        limits=limits,
        retry=retry,
        attachments=attachments,
        content_retention=content_retention,
        content_ceiling=content_ceiling,
        adapters=adapters,
        routes=routes,
    )


def _validate_retry_section(retry_data: dict[str, Any]) -> None:
    """Validate [retry] section fields for type and range.

    Produces clean ``ConfigValidationError`` messages so operators get
    actionable feedback without reading source code.

    Unknown keys are rejected first (before any type/range validation)
    so operators see the typo before being confused by type errors on
    individual fields they never intended to set.
    """
    _reject_unknown_keys(retry_data, _GLOBAL_RETRY_KNOWN_KEYS, section_path="retry")

    _RETRY_INT_FIELDS: dict[str, tuple[str, float]] = {
        "batch_size": ("batch size", 1),
        "max_attempts": ("max attempts", 1),
    }
    _RETRY_FLOAT_FIELDS: dict[str, tuple[str, float]] = {
        "interval_seconds": ("polling interval", 0.0),
    }
    _RETRY_BOOL_FIELDS = {"enabled"}

    for field_name, (_label, min_val) in _RETRY_INT_FIELDS.items():
        raw = retry_data.get(field_name)
        if raw is None:
            continue
        if not isinstance(raw, int) or isinstance(raw, bool):
            raise ConfigValidationError(
                f"[retry] {field_name} must be an integer, got {type(raw).__name__} "
                f"{raw!r}",
                section_path="retry",
            )
        if raw < min_val:
            raise ConfigValidationError(
                f"[retry] {field_name} must be >= {min_val}, got {raw}",
                section_path="retry",
            )

    for field_name, (_label, min_val) in _RETRY_FLOAT_FIELDS.items():
        raw = retry_data.get(field_name)
        if raw is None:
            continue
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            raise ConfigValidationError(
                f"[retry] {field_name} must be a number, got {type(raw).__name__} "
                f"{raw!r}",
                section_path="retry",
            )
        try:
            finite = math.isfinite(raw)
        except (OverflowError, ValueError):
            finite = False
        if not finite:
            raise ConfigValidationError(
                f"[retry] {field_name} must be a finite number, got {raw!r}",
                section_path="retry",
            )
        if raw <= min_val:
            raise ConfigValidationError(
                f"[retry] {field_name} must be > {min_val}, got {raw}",
                section_path="retry",
            )

    for field_name in _RETRY_BOOL_FIELDS:
        raw = retry_data.get(field_name)
        if raw is None:
            continue
        if not isinstance(raw, bool):
            raise ConfigValidationError(
                f"[retry] {field_name} must be a boolean (true/false), "
                f"got {type(raw).__name__} {raw!r}",
                section_path="retry",
            )


def _validate_logging_section(log_data: dict[str, Any]) -> None:
    """Validate [logging] section types and values from raw config data.

    Validates that *level*, *format*, and *overrides* have correct types
    and permissible values **before** constructing :class:`LoggingConfig`,
    so that misconfiguration is caught at config-load time with clear
    :class:`ConfigValidationError` messages rather than deferred to
    :func:`setup_logging` or producing ``AttributeError``.

    Unknown keys are rejected first (before any type/value validation)
    so operators see the typo before being confused by errors on fields
    they never intended to set.
    """
    _VALID_FORMATS: frozenset[str] = frozenset({"text", "json"})

    if not isinstance(log_data, dict):
        raise ConfigValidationError(
            f"[logging] must be a table, got {type(log_data).__name__}",
            section_path="logging",
        )

    _reject_unknown_keys(log_data, _LOGGING_KNOWN_KEYS, section_path="logging")

    # --- level ---
    raw_level = log_data.get("level", "INFO")
    if not isinstance(raw_level, str):
        raise ConfigValidationError(
            f"[logging] level must be a string, "
            f"got {type(raw_level).__name__} {raw_level!r}",
            section_path="logging",
        )
    if raw_level.upper() not in VALID_LEVEL_NAMES:
        raise ConfigValidationError(
            f"[logging] level must be one of "
            f"{', '.join(sorted(VALID_LEVEL_NAMES))}, "
            f"got {raw_level!r}",
            section_path="logging",
        )

    # --- format ---
    raw_format = log_data.get("format", "text")
    if not isinstance(raw_format, str):
        raise ConfigValidationError(
            f"[logging] format must be a string, "
            f"got {type(raw_format).__name__} {raw_format!r}",
            section_path="logging",
        )
    if raw_format.lower() not in _VALID_FORMATS:
        raise ConfigValidationError(
            f"[logging] format must be one of "
            f"{', '.join(sorted(_VALID_FORMATS))}, "
            f"got {raw_format!r}",
            section_path="logging",
        )

    # --- overrides ---
    raw_overrides = log_data.get("overrides")
    if raw_overrides is not None:
        if not isinstance(raw_overrides, dict):
            raise ConfigValidationError(
                f"[logging] overrides must be a table, "
                f"got {type(raw_overrides).__name__}",
                section_path="logging",
            )
        for logger_name, level_val in raw_overrides.items():
            if not isinstance(logger_name, str) or not logger_name:
                raise ConfigValidationError(
                    f"[logging] overrides has invalid logger name "
                    f"{logger_name!r}. Keys must be non-empty strings.",
                    section_path="logging.overrides",
                )
            if (
                not isinstance(level_val, str)
                or level_val.upper() not in VALID_LEVEL_NAMES
            ):
                raise ConfigValidationError(
                    f"[logging] overrides[{logger_name!r}] has invalid level "
                    f"{level_val!r}. Must be one of: "
                    f"{', '.join(sorted(VALID_LEVEL_NAMES))}",
                    section_path=f"logging.overrides.{logger_name}",
                )


# ---------------------------------------------------------------------------
# Adapter section parsing helper
# ---------------------------------------------------------------------------


def _parse_adapter_section(
    data: dict[str, Any],
    spec: AdapterSpec,
    paths: MedrePaths,
) -> dict[str, GenericAdapterRuntimeConfig]:
    """Parse one registered ``adapters.<transport>`` section."""
    transport = spec.transport
    section = data.get(transport)
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise ConfigValidationError(
            f"adapters.{transport} must be a mapping (table of instances), "
            f"got {type(section).__name__}",
            section_path=f"adapters.{transport}",
        )

    # Dynamically loaded surface: when the spec declares a ``runtime_config``
    # symbol, ``load()`` yields the adapter-distribution-provided wrapper
    # class whose ``from_dict`` constructor is guaranteed by the registry
    # contract (``AdapterSpec.runtime_config``). Its static shape lives
    # outside this package, so the boundary is intentionally ``Any``.
    wrapper_cls: Any = (
        spec.runtime_config.load()
        if spec.runtime_config is not None
        else GenericAdapterRuntimeConfig
    )
    config_cls = spec.config.load()
    result: dict[str, GenericAdapterRuntimeConfig] = {}
    for instance_name, config_table in section.items():
        if not isinstance(config_table, dict):
            raise ConfigValidationError(
                f"adapters.{transport}.{instance_name} must be a mapping "
                f"(table of adapter fields), got {type(config_table).__name__}",
                section_path=f"adapters.{transport}.{instance_name}",
            )
        expanded = _expand_paths_in_dict(config_table, paths)
        if spec.runtime_config is not None:
            wrapper = wrapper_cls.from_dict(instance_name, expanded)
        else:
            wrapper = GenericAdapterRuntimeConfig.from_transport_dict(
                instance_name,
                expanded,
                transport=transport,
                config_cls=config_cls,
            )
        result[instance_name] = wrapper
    return result


_PATH_FIELD_SUFFIXES = ("_path", "_dir", "_file")
"""String fields whose names mark them as filesystem paths.

Values of such fields use the path-placeholder language exclusively
(``{state}``, ``{data}``, ...) and keep strict unknown-placeholder
validation.  Every other string field may also carry renderer template
syntax (``{sender}``, ``{origin_label}``, ...); there, known path
placeholders are still expanded, unknown ``{...}`` tokens belong to
the renderer and are passed through verbatim instead of failing config
load, but ``${ENV_VAR}`` references are rejected: the loader performs no
environment substitution (overrides use ``MEDRE_ADAPTER__*`` variables),
so a surviving ``${...}`` is an unexpanded example-config placeholder.
"""

_ENV_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _reject_env_placeholder(field: str, value: str) -> None:
    """Reject a ``${ENV_VAR}`` reference left in a non-path config value.

    Environment overrides use ``MEDRE_ADAPTER__<TOKEN>__<FIELD>`` style
    variables; the loader never substitutes ``${...}`` inside YAML values.
    A surviving reference is therefore an unexpanded placeholder (typically
    an example config loaded without its required environment) and must
    fail with a clean, operator-actionable error rather than leaking the
    literal string into adapter validation.
    """
    match = _ENV_PLACEHOLDER_RE.search(value)
    if match:
        var = match.group(1)
        raise ConfigFileError(
            f"Unresolved environment placeholder in config field {field!r}: "
            f"${{{var}}} is not expanded — replace it with a direct value "
            "or use the applicable MEDRE_ADAPTER__* override"
        )


def _expand_paths_in_dict(d: dict[str, Any], paths: MedrePaths) -> dict[str, Any]:
    """Recursively expand ``{placeholder}`` tokens in string values.

    Path-designated fields (``path``/``*_path``/``*_dir``/``*_file``) are expanded
    strictly: an unknown placeholder is a config error.  All other string
    fields expand known path placeholders leniently, leave non-path
    template tokens (renderer variables) untouched, and reject surviving
    ``${ENV_VAR}`` references with a config error.
    """
    result: dict[str, Any] = {}
    for k, v in d.items():
        is_path_field = isinstance(k, str) and (
            k == "path" or k.endswith(_PATH_FIELD_SUFFIXES)
        )
        if isinstance(v, str) and "{" in v:
            if is_path_field:
                try:
                    result[k] = str(paths.expand_placeholder(v))
                except MedrePathsError as exc:
                    raise ConfigFileError(
                        f"Invalid path placeholder in config field {k!r}: {exc}"
                    ) from exc
            else:
                expanded = paths.expand_known_placeholders(v)
                _reject_env_placeholder(k, expanded)
                result[k] = expanded
        elif isinstance(v, dict):
            result[k] = _expand_paths_in_dict(v, paths)
        elif isinstance(v, list):
            expanded_items: list[Any] = []
            for i, item in enumerate(v):
                if isinstance(item, dict):
                    expanded_items.append(_expand_paths_in_dict(item, paths))
                elif isinstance(item, str):
                    _reject_env_placeholder(f"{k}[{i}]", item)
                    expanded_items.append(item)
                else:
                    expanded_items.append(item)
            result[k] = expanded_items
        else:
            result[k] = v
    return result
