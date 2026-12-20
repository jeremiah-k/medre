"""MEDRE_ environment variable override layer.

This module reads ``MEDRE_*`` environment variables and applies them *on top*
of a :class:`~medre.config.model.RuntimeConfig` that was already loaded from
YAML.  The original config is **never mutated**; a new frozen instance is
returned.

Environment variables always win over YAML values.  Adapter overrides use
instance-scoped env vars of the form::

    MEDRE_ADAPTER__<TOKEN>__<FIELD>=<value>

where ``<TOKEN>`` is the uppercased form of the adapter's ``adapter_id``
with non-alphanumeric characters replaced with underscores
(see :func:`normalize_adapter_id`) and ``<FIELD>`` is
a field name on the adapter's config dataclass (or ``enabled``).

Route overrides use env vars of the form::

    MEDRE_ROUTE__<TOKEN>__<FIELD>=<value>

where ``<TOKEN>`` is the uppercased form of the route's ``route_id``
with underscores (non-alphanumeric characters are rejected with
an error).  Tokens may contain only letters, numbers, and underscores.
For new routes, ``source_adapters`` and ``dest_adapters`` are required.

Quick reference
---------------
Core:

* ``MEDRE_DB_PATH``   → ``config.storage.path``
* ``MEDRE_LOG_LEVEL`` → ``config.logging.level``
* ``MEDRE_STATUS_FILE`` → status heartbeat file selected by ``medre run``
  (when ``--status-file`` is omitted) and by ``medre probe``
* ``MEDRE_RUNTIME_MAX_INFLIGHT_DELIVERIES``, etc.

Adapter overrides (instance-scoped):

* ``MEDRE_ADAPTER__MATRIX_PRIMARY__HOMESERVER`` → overrides ``homeserver``
  on the adapter whose ``adapter_id`` normalizes to ``MATRIX_PRIMARY``
* ``MEDRE_ADAPTER__MESHTASTIC_RADIO_A__HOST`` → overrides ``host`` on the
  adapter whose ``adapter_id`` normalizes to ``MESHTASTIC_RADIO_A``

Route overrides:

* ``MEDRE_ROUTE__MATRIX_TO_MESH__SOURCE_ADAPTERS`` → overrides source adapters
  on the route whose ``route_id`` normalizes to ``MATRIX_TO_MESH``
* ``MEDRE_ROUTE__NEW_BRIDGE__SOURCE_ADAPTERS=matrix-primary`` → creates a new
  route with ``route_id`` ``new-bridge``
* ``MEDRE_ROUTE__NEW_BRIDGE__DEST_ADAPTERS=meshtastic-radio`` → required
  for new routes
"""

from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass, field, fields
from typing import Any, Self, cast, get_args, get_origin, get_type_hints

from medre.adapter_registry import get_adapter_spec, registered_transports
from medre.config.errors import ConfigValidationError
from medre.config.identifiers import adapter_id_problem
from medre.config.model import (
    AttachmentConfig,
    ContentCeilingConfig,
    ContentRetentionConfig,
    GenericAdapterRuntimeConfig,
    RetryConfig,
    RuntimeConfig,
)
from medre.config.routes import RouteConfig, RouteConfigSet, route_directionality
from medre.core.observability.log_levels import VALID_LEVEL_NAMES
from medre.core.observability.sanitization import (
    REDACTED_TOKEN,
    SECRET_FIELD_TOKENS,
)

__all__ = [
    "ATTACHMENTS_ENV_PREFIX",
    "CONTENT_CEILING_ENV_PREFIX",
    "CONTENT_RETENTION_ENV_PREFIX",
    "RETRY_ENV_PREFIX",
    "ROUTE_ENV_PREFIX",
    "ROUTE_ENV_NAMES",
    "apply_attachment_overrides",
    "apply_content_ceiling_overrides",
    "apply_content_retention_overrides",
    "apply_env_overrides",
    "apply_instance_env_overrides",
    "apply_retry_overrides",
    "apply_route_overrides",
    "detect_token_collisions",
    "MedreEnvConfig",
    "normalize_adapter_id",
    "ParsedAdapterEnvValue",
    "ProvenanceEntry",
]

# ---------------------------------------------------------------------------
# Env-var name constants (core only)
# ---------------------------------------------------------------------------

CORE_ENV_NAMES: frozenset[str] = frozenset(
    {
        "MEDRE_HOME",
        "MEDRE_CONFIG",
        "MEDRE_STATUS_FILE",
        "MEDRE_DB_PATH",
        "MEDRE_LOG_LEVEL",
        "MEDRE_RUNTIME_ADAPTER_START_TIMEOUT_SECONDS",
        "MEDRE_RUNTIME_MAX_INFLIGHT_DELIVERIES",
        "MEDRE_RUNTIME_MAX_INFLIGHT_REPLAY_EVENTS",
        "MEDRE_RUNTIME_SHUTDOWN_DRAIN_TIMEOUT_SECONDS",
        "MEDRE_RUNTIME_DELIVERY_ACQUIRE_TIMEOUT_SECONDS",
        "MEDRE_RUNTIME_MAX_INFLIGHT_INBOUND_ADMISSIONS",
        "MEDRE_RUNTIME_INBOUND_ADMISSION_TIMEOUT_SECONDS",
        "MEDRE_CONTENT_RETENTION__ENABLED",
        "MEDRE_CONTENT_RETENTION__VERSION",
        "MEDRE_CONTENT_RETENTION__MODE",
        "MEDRE_CONTENT_RETENTION__INTERVAL_SECONDS",
        "MEDRE_CONTENT_RETENTION__BATCH_LIMIT",
        "MEDRE_CONTENT_CEILING__ENABLED",
        "MEDRE_CONTENT_CEILING__MAX_AGE_SECONDS",
    }
)

ALL_RECOGNIZED_ENV_NAMES: frozenset[str] = CORE_ENV_NAMES

_ADAPTER_ENV_PREFIX = "MEDRE_ADAPTER__"

ROUTE_ENV_PREFIX = "MEDRE_ROUTE__"
ROUTE_ENV_NAMES: frozenset[str] = frozenset()

ATTACHMENTS_ENV_PREFIX = "MEDRE_ATTACHMENTS__"

RETRY_ENV_PREFIX = "MEDRE_RETRY__"

CONTENT_RETENTION_ENV_PREFIX = "MEDRE_CONTENT_RETENTION__"

CONTENT_CEILING_ENV_PREFIX = "MEDRE_CONTENT_CEILING__"

_ATTACHMENTS_FIELD_MAP: dict[str, str] = {
    "ENABLED": "enabled",
    "MAX_ATTACHMENT_BYTES": "max_attachment_bytes",
    "MAX_RETAINED_BYTES": "max_retained_bytes",
    "MAX_CONCURRENT_TRANSFERS": "max_concurrent_transfers",
    "TRANSFER_TIMEOUT_SECONDS": "transfer_timeout_seconds",
}

_CONTENT_RETENTION_FIELD_MAP: dict[str, str] = {
    "ENABLED": "enabled",
    "VERSION": "version",
    "MODE": "mode",
    "INTERVAL_SECONDS": "interval_seconds",
    "BATCH_LIMIT": "batch_limit",
}

_CONTENT_CEILING_FIELD_MAP: dict[str, str] = {
    "ENABLED": "enabled",
    "MAX_AGE_SECONDS": "max_age_seconds",
}

_REJECTED_TRANSPORT_PREFIXES: tuple[str, ...] = tuple(
    f"MEDRE_{transport.upper().replace('-', '_')}_"
    for transport in registered_transports()
)

# ---------------------------------------------------------------------------
# Type-coercion helpers
# ---------------------------------------------------------------------------

_TRUE_VALUES: frozenset[str] = frozenset({"1", "true", "yes"})
_FALSE_VALUES: frozenset[str] = frozenset({"0", "false", "no"})


def _unwrap_optional_type(hint: Any) -> Any:
    """Unwrap ``Optional[X]`` / ``X | None`` to the concrete type ``X``.

    Handles both ``typing.Optional[X]`` and PEP-604 ``X | None`` syntax.
    Returns *hint* unchanged if it is not an Optional wrapper.
    """
    args = get_args(hint)
    if args:
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1 and len(non_none) != len(args):
            return non_none[0]
    return hint


def _coerce_bool(raw: str, env_name: str) -> bool:
    """Parse a boolean env-var value.

    Accepts ``1/true/yes`` and ``0/false/no`` (case-insensitive).
    Raises :class:`~medre.config.errors.ConfigValidationError` on invalid input.
    """
    normalised = raw.strip().lower()
    if normalised in _TRUE_VALUES:
        return True
    if normalised in _FALSE_VALUES:
        return False
    raise ConfigValidationError(
        f"Environment variable {env_name!r} must be a boolean "
        f"(1/true/yes or 0/false/no), got {raw!r}"
    )


def _coerce_int(raw: str, env_name: str) -> int:
    """Parse an integer env-var value.

    Raises :class:`~medre.config.errors.ConfigValidationError` on invalid input.
    """
    try:
        return int(raw.strip())
    except (ValueError, TypeError) as exc:
        raise ConfigValidationError(
            f"Environment variable {env_name!r} must be an integer, " f"got {raw!r}"
        ) from exc


def _coerce_float(raw: str, env_name: str) -> float:
    """Parse a float env-var value.

    Raises :class:`~medre.config.errors.ConfigValidationError` on invalid input.
    """
    try:
        return float(raw.strip())
    except (ValueError, TypeError) as exc:
        raise ConfigValidationError(
            f"Environment variable {env_name!r} must be a number, " f"got {raw!r}"
        ) from exc


def _coerce_set(raw: str) -> set[str]:
    """Parse a comma-separated env-var value into a ``set[str]``.

    Empty items after splitting are discarded; values are stripped of
    surrounding whitespace.
    """
    return {item.strip() for item in raw.split(",") if item.strip()}


# ---------------------------------------------------------------------------
# Heuristic secret detection
# ---------------------------------------------------------------------------
#
# Tokenization-based detector: split the lowercased field name on
# non-alphanumeric runs (so ``ble_address`` → ``{"ble", "address"}`` and
# ``enabled`` → ``{"enabled"}``) and check token membership against the
# canonical :data:`SECRET_FIELD_TOKENS` set exported from
# :mod:`medre.core.observability.sanitization`.  Replaces the previous
# substring regex which incorrectly matched ``enabled`` because it
# contains the substring ``ble``.


def _is_secret_field(field_name: str) -> bool:
    """Return ``True`` if any *field_name* token matches a known secret word.

    Whitespace, underscores, hyphens, and dots are all treated as
    token separators — operators may write any of these as the visual
    separator.  Tokens never include ``"ble"`` from the word
    ``"enabled"`` because that is one whole token.
    """
    if not isinstance(field_name, str) or not field_name:
        return False
    tokens = {tok for tok in re.split(r"[^a-z0-9]+", field_name.lower()) if tok}
    return bool(tokens & SECRET_FIELD_TOKENS)


# ---------------------------------------------------------------------------
# EnvProvenance
# ---------------------------------------------------------------------------


@dataclass
class ProvenanceEntry:
    """Structured metadata for a single env-var override."""

    env_var_name: str
    source_kind: str  # "core", "instance", or "route"
    raw_value: str = field(repr=False)
    target_adapter_token: str | None = None
    target_route_token: str | None = None
    target_transport: str | None = None
    target_field: str | None = None


class EnvProvenance:
    """Tracks which env vars were actually read and their raw values.

    Used for diagnostics / logging.  Secret values are redacted in repr.
    Each entry carries structured metadata (source kind, target adapter,
    transport, and field).
    """

    def __init__(self) -> None:
        self._entries: dict[str, ProvenanceEntry] = {}

    def record(
        self,
        name: str,
        value: str,
        *,
        source_kind: str = "core",
        target_adapter_token: str | None = None,
        target_route_token: str | None = None,
        target_transport: str | None = None,
        target_field: str | None = None,
    ) -> None:
        """Record that *name* was found in the environment with *value*."""
        self._entries[name] = ProvenanceEntry(
            env_var_name=name,
            source_kind=source_kind,
            raw_value=value,
            target_adapter_token=target_adapter_token,
            target_route_token=target_route_token,
            target_transport=target_transport,
            target_field=target_field,
        )

    def redacted_items(self) -> list[tuple[str, str]]:
        """Return recorded entries with secrets redacted.

        Secret detection is heuristic: any env var whose final segment
        (after the last ``__`` for adapter vars, or whose name for core
        vars) matches ``TOKEN|SECRET|PASSWORD|KEY|AUTH|CREDENTIAL|BLE|IDENTITY|MNEMONIC|PROXY``
        is redacted.
        """
        result: list[tuple[str, str]] = []
        for entry in self._entries.values():
            name = entry.env_var_name
            value = entry.raw_value
            # For MEDRE_ADAPTER__TOKEN__FIELD, extract FIELD.
            if name.startswith(_ADAPTER_ENV_PREFIX):
                parts = name.split("__", 2)
                field_part = parts[2] if len(parts) >= 3 else ""
                if _is_secret_field(field_part):
                    result.append((name, REDACTED_TOKEN))
                    continue
            # For MEDRE_ROUTE__TOKEN__FIELD, extract FIELD.
            if name.startswith(ROUTE_ENV_PREFIX):
                parts = name.split("__", 2)
                field_part = parts[2] if len(parts) >= 3 else ""
                if _is_secret_field(field_part):
                    result.append((name, REDACTED_TOKEN))
                    continue
            if _is_secret_field(name):
                result.append((name, REDACTED_TOKEN))
                continue
            result.append((name, value))
        return result

    @property
    def set_names(self) -> frozenset[str]:
        """Names of all env vars that were recorded."""
        return frozenset(self._entries.keys())

    @property
    def entries(self) -> list[ProvenanceEntry]:
        """All recorded provenance entries in insertion order."""
        return list(self._entries.values())

    def __repr__(self) -> str:
        items = dict(self.redacted_items())
        return f"EnvProvenance({items!r})"

    def __bool__(self) -> bool:
        return bool(self._entries)


# Mapping from core env var name → MedreEnvConfig dataclass field name.
_ENV_FIELD_MAP: dict[str, str] = {
    "MEDRE_HOME": "home",
    "MEDRE_CONFIG": "config_path",
    "MEDRE_STATUS_FILE": "status_file",
    "MEDRE_DB_PATH": "db_path",
    "MEDRE_LOG_LEVEL": "log_level",
    "MEDRE_RUNTIME_ADAPTER_START_TIMEOUT_SECONDS": "adapter_start_timeout_seconds",
    # Runtime limits
    "MEDRE_RUNTIME_MAX_INFLIGHT_DELIVERIES": "max_inflight_deliveries",
    "MEDRE_RUNTIME_MAX_INFLIGHT_REPLAY_EVENTS": "max_inflight_replay_events",
    "MEDRE_RUNTIME_SHUTDOWN_DRAIN_TIMEOUT_SECONDS": "shutdown_drain_timeout_seconds",
    "MEDRE_RUNTIME_DELIVERY_ACQUIRE_TIMEOUT_SECONDS": "delivery_acquire_timeout_seconds",
    "MEDRE_RUNTIME_MAX_INFLIGHT_INBOUND_ADMISSIONS": "max_inflight_inbound_admissions",
    "MEDRE_RUNTIME_INBOUND_ADMISSION_TIMEOUT_SECONDS": "inbound_admission_timeout_seconds",
}

_RETRY_FIELD_MAP: dict[str, str] = {
    "ENABLED": "enabled",
    "INTERVAL_SECONDS": "interval_seconds",
    "BATCH_SIZE": "batch_size",
    "MAX_ATTEMPTS": "max_attempts",
}

# ---------------------------------------------------------------------------
# Adapter-token normalization
# ---------------------------------------------------------------------------


def normalize_adapter_id(adapter_id: str) -> str:
    """Convert an adapter_id to an env token.

    Non-alphanumeric characters are replaced with ``_``, consecutive
    underscores are collapsed, leading/trailing underscores are stripped,
    and the result is uppercased.

    Examples::

        matrix-primary → MATRIX_PRIMARY
        matrix_primary → MATRIX_PRIMARY
        radio.a        → RADIO_A
        radio-a        → RADIO_A (token collision with radio.a — rejected
                        at validation time, not silently merged)

    Note that valid configured adapter IDs are already restricted by
    :mod:`medre.config.identifiers`; this function only derives the token,
    it does not validate the identifier.
    """
    token = re.sub(r"[^a-zA-Z0-9]", "_", adapter_id)
    token = re.sub(r"_+", "_", token)
    token = token.strip("_")
    return token.upper()


def detect_token_collisions(adapters_dict: dict[str, Any]) -> None:
    """Raise :class:`ConfigValidationError` if two adapter IDs normalize to
    the same token.

    Parameters
    ----------
    adapters_dict:
        Mapping of adapter_id → config (any value; only keys are inspected).
    """
    tokens: dict[str, list[str]] = {}
    for adapter_id in adapters_dict:
        token = normalize_adapter_id(adapter_id)
        tokens.setdefault(token, []).append(adapter_id)
    collisions = {t: ids for t, ids in tokens.items() if len(ids) > 1}
    if collisions:
        msgs: list[str] = []
        for _tok, ids in collisions.items():
            msgs.append(
                f"Adapter IDs {ids} both normalize to {_tok}; "
                f"rename one adapter_id."
            )
        raise ConfigValidationError("; ".join(msgs))


# ---------------------------------------------------------------------------
# Transport config-class resolution
# ---------------------------------------------------------------------------


def _transport_types(transport: str) -> tuple[type, type]:
    """Resolve the config and runtime-wrapper classes for *transport*."""
    spec = get_adapter_spec(transport)
    if spec is None:
        raise KeyError(transport)
    config_cls = spec.config.load()
    runtime_cls = (
        spec.runtime_config.load()
        if spec.runtime_config is not None
        else GenericAdapterRuntimeConfig
    )
    return config_cls, runtime_cls


def _valid_fields_for_transport(transport: str) -> frozenset[str]:
    """Return the set of valid field names for *transport*.

    Includes ``"enabled"`` (from the runtime wrapper) and all fields from
    the transport's config dataclass.
    """
    config_cls, _runtime_cls = _transport_types(transport)
    config_fields = frozenset(f.name for f in fields(config_cls))
    return config_fields | frozenset({"enabled"})


def _get_field_type(transport: str, field_name: str) -> type | None:
    """Return the Python type annotation for a field, or ``None``."""
    if field_name == "enabled":
        return bool
    config_cls, _runtime_cls = _transport_types(transport)
    hints = get_type_hints(config_cls)
    hint = hints.get(field_name)
    if hint is None:
        return None
    # Reflection boundary: the unwrapped annotation object is a type.
    return cast("type | None", _unwrap_optional_type(hint))


def _is_set_type(hint: type | None) -> bool:
    """Return ``True`` if *hint* looks like ``set[...]``."""
    if hint is None:
        return False
    unwrapped = _unwrap_optional_type(hint)
    origin = get_origin(unwrapped)
    if origin is set or origin is frozenset:
        return True
    args = get_args(unwrapped)
    if args:
        return any(_is_set_type(a) for a in args)
    return False


def _is_int_type(hint: type | None) -> bool:
    """Return ``True`` if *hint* is ``int`` (unwrapped)."""
    return _unwrap_optional_type(hint) is int


def _is_float_type(hint: type | None) -> bool:
    """Return ``True`` if *hint* is ``float`` (unwrapped)."""
    return _unwrap_optional_type(hint) is float


def _is_bool_type(hint: type | None) -> bool:
    """Return ``True`` if *hint* is ``bool`` (unwrapped)."""
    return _unwrap_optional_type(hint) is bool


def _coerce_field_value(
    raw: str,
    field_name: str,
    field_type: type | None,
    env_var_name: str,
) -> Any:
    """Coerce a raw env-var string to the expected Python type."""
    if _is_bool_type(field_type):
        return _coerce_bool(raw, env_var_name)
    if _is_int_type(field_type):
        return _coerce_int(raw, env_var_name)
    if _is_float_type(field_type):
        return _coerce_float(raw, env_var_name)
    if _is_set_type(field_type):
        return _coerce_set(raw)
    # Default: treat as string.
    return raw


# ---------------------------------------------------------------------------
# Adapter env-var parsing
# ---------------------------------------------------------------------------


@dataclass
class ParsedAdapterEnvValue:
    """A single parsed ``MEDRE_ADAPTER__<TOKEN>__<FIELD>`` value."""

    env_var_name: str
    raw_value: str = field(repr=False)


def _parse_adapter_env_vars(
    environ: dict[str, str] | os._Environ[str],
) -> dict[str, dict[str, ParsedAdapterEnvValue]]:
    """Parse ``MEDRE_ADAPTER__<TOKEN>__<FIELD>`` vars from *environ*.

    Returns a nested dict: ``{token: {field: ParsedAdapterEnvValue}}``.

    Raises :class:`~medre.config.errors.ConfigValidationError` if any
    ``MEDRE_ADAPTER__`` variable has a malformed shape (wrong number of
    segments, empty token, or empty field) or if duplicate normalized
    fields are found (same token+field from different env var names).
    """
    result: dict[str, dict[str, ParsedAdapterEnvValue]] = {}
    prefix = _ADAPTER_ENV_PREFIX
    malformed: list[str] = []
    duplicates: list[str] = []

    for name, value in environ.items():
        if not name.startswith(prefix):
            continue
        remainder = name[len(prefix) :]
        if not remainder:
            malformed.append(name)
            continue
        parts = remainder.split("__")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            malformed.append(name)
            continue
        token = parts[0].upper()
        field_name = parts[1].lower()
        parsed = ParsedAdapterEnvValue(env_var_name=name, raw_value=value)
        field_map = result.setdefault(token, {})
        if field_name in field_map:
            duplicates.append(
                f"{field_map[field_name].env_var_name} and {name} both "
                f"normalize to token={token!r} field={field_name!r}"
            )
        field_map[field_name] = parsed

    if malformed:
        raise ConfigValidationError(
            f"Malformed MEDRE_ADAPTER__ environment variable(s): "
            f"{sorted(malformed)}. Expected shape: "
            f"MEDRE_ADAPTER__<TOKEN>__<FIELD> with non-empty TOKEN and FIELD."
        )
    if duplicates:
        raise ConfigValidationError(
            f"Duplicate normalized adapter fields: {'; '.join(duplicates)}. "
            f"Each token/field combination must come from exactly one env var."
        )
    return result


# ---------------------------------------------------------------------------
# Route env-var parsing
# ---------------------------------------------------------------------------


def _parse_route_env_vars(
    environ: dict[str, str] | os._Environ[str],
) -> dict[str, dict[str, ParsedAdapterEnvValue]]:
    """Parse ``MEDRE_ROUTE__<TOKEN>__<FIELD>`` vars from *environ*.

    Returns a nested dict: ``{token: {field: ParsedAdapterEnvValue}}``.

    Field names are lowercased.  Route tokens may contain only letters,
    numbers, and underscores; non-alphanumeric characters are rejected.

    Raises :class:`~medre.config.errors.ConfigValidationError` if any
    ``MEDRE_ROUTE__`` variable has a malformed shape (wrong number of
    segments, empty token, or empty field) or if duplicate normalized
    fields are found.
    """
    result: dict[str, dict[str, ParsedAdapterEnvValue]] = {}
    prefix = ROUTE_ENV_PREFIX
    malformed: list[str] = []
    duplicates: list[str] = []

    for name, value in environ.items():
        if not name.startswith(prefix):
            continue
        remainder = name[len(prefix) :]
        if not remainder:
            malformed.append(name)
            continue
        parts = remainder.split("__")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            malformed.append(name)
            continue
        raw_token = parts[0]
        # Route tokens may contain only letters, numbers, and underscores.
        if not re.match(r"^[a-zA-Z0-9_]+$", raw_token):
            raise ConfigValidationError(
                f"Invalid route token in {name!r}: token {raw_token!r} contains "
                f"characters other than letters, digits, and underscores. "
                f"Route tokens may contain only letters, digits, and underscores "
                f"(no hyphens, dots, or spaces). "
                f"Expected shape: MEDRE_ROUTE__<TOKEN>__<FIELD> "
                f"where <TOKEN> uses letters, digits, and underscores."
            )
        token = raw_token.upper()
        field_name = parts[1].lower()
        parsed = ParsedAdapterEnvValue(env_var_name=name, raw_value=value)
        field_map = result.setdefault(token, {})
        if field_name in field_map:
            duplicates.append(
                f"{field_map[field_name].env_var_name} and {name} both "
                f"normalize to token={token!r} field={field_name!r}"
            )
        field_map[field_name] = parsed

    if malformed:
        raise ConfigValidationError(
            f"Malformed MEDRE_ROUTE__ environment variable(s): "
            f"{sorted(malformed)}. Expected shape: "
            f"MEDRE_ROUTE__<TOKEN>__<FIELD> with non-empty TOKEN and FIELD "
            f"(TOKEN: letters, numbers, underscores only)."
        )
    if duplicates:
        raise ConfigValidationError(
            f"Duplicate normalized route fields: {'; '.join(duplicates)}. "
            f"Each token/field combination must come from exactly one env var."
        )
    return result


# ---------------------------------------------------------------------------
# Retry env-var parsing
# ---------------------------------------------------------------------------


def _parse_section_env_vars(
    environ: dict[str, str] | os._Environ[str],
    *,
    prefix: str,
    field_map: dict[str, str],
    label: str,
) -> dict[str, ParsedAdapterEnvValue]:
    """Parse ``<prefix><FIELD>`` variables for one single-level config section.

    Returns a mapping of field name → ParsedAdapterEnvValue. Raises
    ConfigValidationError for malformed, unsupported, or duplicate fields;
    every message names the prefix and the section label so each section's
    errors stay self-identifying.
    """
    result: dict[str, ParsedAdapterEnvValue] = {}
    malformed: list[str] = []
    unsupported: list[str] = []
    duplicates: list[str] = []

    for name, value in environ.items():
        if not name.startswith(prefix):
            continue
        remainder = name[len(prefix) :]
        if not remainder or "__" in remainder:
            malformed.append(name)
            continue
        field_upper = remainder.upper()
        if field_upper not in field_map:
            unsupported.append(name)
            continue
        field_name = field_map[field_upper]
        parsed = ParsedAdapterEnvValue(env_var_name=name, raw_value=value)
        if field_name in result:
            duplicates.append(
                f"{result[field_name].env_var_name} and {name} both normalize "
                f"to {label} field {field_name!r}"
            )
            continue
        result[field_name] = parsed

    if malformed:
        raise ConfigValidationError(
            f"Malformed {prefix} environment variable(s): "
            f"{sorted(malformed)}. Expected shape: "
            f"{prefix}<FIELD> with a single, non-empty field name."
        )
    if unsupported:
        raise ConfigValidationError(
            f"Unsupported {prefix} field(s): "
            f"{sorted(unsupported)}. Supported fields: "
            f"{sorted(field_map.keys())}"
        )
    if duplicates:
        raise ConfigValidationError(
            f"Duplicate normalized {label} fields: {'; '.join(duplicates)}. "
            f"Each {label} field must come from exactly one env var."
        )
    return result


def _parse_retry_env_vars(
    environ: dict[str, str] | os._Environ[str],
) -> dict[str, ParsedAdapterEnvValue]:
    """Parse ``MEDRE_RETRY__<FIELD>`` vars from *environ*.

    Returns a mapping of field name → ParsedAdapterEnvValue.
    Raises ConfigValidationError for malformed, unsupported, or duplicate fields.
    """
    return _parse_section_env_vars(
        environ,
        prefix=RETRY_ENV_PREFIX,
        field_map=_RETRY_FIELD_MAP,
        label="retry",
    )


def _parse_attachment_env_vars(
    environ: dict[str, str] | os._Environ[str],
) -> dict[str, ParsedAdapterEnvValue]:
    """Parse ``MEDRE_ATTACHMENTS__<FIELD>`` vars from *environ*.

    Returns a mapping of field name → ParsedAdapterEnvValue.
    Raises ConfigValidationError for malformed, unsupported, or duplicate
    fields.
    """
    return _parse_section_env_vars(
        environ,
        prefix=ATTACHMENTS_ENV_PREFIX,
        field_map=_ATTACHMENTS_FIELD_MAP,
        label="attachments",
    )


def _parse_content_retention_env_vars(
    environ: dict[str, str] | os._Environ[str],
) -> dict[str, ParsedAdapterEnvValue]:
    """Parse ``MEDRE_CONTENT_RETENTION__<FIELD>`` vars from *environ*.

    Returns a mapping of field name → ParsedAdapterEnvValue.
    Raises ConfigValidationError for malformed, unsupported, or duplicate
    fields.
    """
    return _parse_section_env_vars(
        environ,
        prefix=CONTENT_RETENTION_ENV_PREFIX,
        field_map=_CONTENT_RETENTION_FIELD_MAP,
        label="content_retention",
    )


def _parse_content_ceiling_env_vars(
    environ: dict[str, str] | os._Environ[str],
) -> dict[str, ParsedAdapterEnvValue]:
    """Parse ``MEDRE_CONTENT_CEILING__<FIELD>`` vars from *environ*.

    Returns a mapping of field name → ParsedAdapterEnvValue.
    Raises ConfigValidationError for malformed, unsupported, or duplicate
    fields.
    """
    return _parse_section_env_vars(
        environ,
        prefix=CONTENT_CEILING_ENV_PREFIX,
        field_map=_CONTENT_CEILING_FIELD_MAP,
        label="content_ceiling",
    )


# ---------------------------------------------------------------------------
# MedreEnvConfig
# ---------------------------------------------------------------------------


@dataclass
class MedreEnvConfig:
    """Collected ``MEDRE_*`` environment variables with source tracking.

    Core fields are ``None`` when the corresponding env var is not set.
    Adapter-instance overrides are stored in ``instance_overrides`` as
    ``{token: {field: raw_value}}``.
    """

    provenance: EnvProvenance = field(default_factory=EnvProvenance)

    # -- Core --
    home: str | None = None
    config_path: str | None = None
    # Keyword-only so positional construction keeps the fourth positional
    # argument mapped to db_path.
    status_file: str | None = field(default=None, kw_only=True)
    db_path: str | None = None
    log_level: str | None = None
    adapter_start_timeout_seconds: str | None = None

    # -- Runtime limits --
    max_inflight_deliveries: str | None = None
    max_inflight_replay_events: str | None = None
    shutdown_drain_timeout_seconds: str | None = None
    delivery_acquire_timeout_seconds: str | None = None
    max_inflight_inbound_admissions: str | None = None
    inbound_admission_timeout_seconds: str | None = None

    # -- Attachments policy overrides --
    attachments_overrides: dict[str, str] = field(default_factory=dict)

    # -- Content retention policy overrides --
    content_retention_overrides: dict[str, str] = field(default_factory=dict)

    # -- Content ceiling policy overrides --
    content_ceiling_overrides: dict[str, str] = field(default_factory=dict)

    # -- Instance-scoped adapter overrides --
    instance_overrides: dict[str, dict[str, ParsedAdapterEnvValue]] = field(
        default_factory=dict
    )

    # -- Route overrides --
    route_overrides: dict[str, dict[str, ParsedAdapterEnvValue]] = field(
        default_factory=dict
    )

    # -- Retry overrides --
    retry_overrides: dict[str, str] = field(default_factory=dict)

    # -- Construction -------------------------------------------------------

    @classmethod
    def from_environ(
        cls,
        environ: dict[str, str] | None = None,
    ) -> Self:
        """Build from *environ* (defaults to ``os.environ``).

        Core ``MEDRE_*`` variables are captured into typed fields.
        ``MEDRE_ADAPTER__<TOKEN>__<FIELD>`` variables are parsed into
        ``instance_overrides``.
        """
        source = environ if environ is not None else os.environ
        instance = cls()
        provenance = EnvProvenance()

        # Reject unsupported transport-specific env var prefixes.
        rejected_found: list[str] = []
        for key in source:
            if key.startswith(_ADAPTER_ENV_PREFIX):
                continue
            if key.startswith(ROUTE_ENV_PREFIX):
                continue
            if key.startswith(RETRY_ENV_PREFIX):
                continue
            for prefix in _REJECTED_TRANSPORT_PREFIXES:
                if key.startswith(prefix):
                    rejected_found.append(key)
                    break
        if rejected_found:
            raise ConfigValidationError(
                f"Unsupported transport env variable(s) detected: "
                f"{sorted(rejected_found)}. "
                f"These are no longer supported. Use instance-scoped "
                f"MEDRE_ADAPTER__<TOKEN>__<FIELD> variables instead."
            )

        # Core env vars.
        for env_name, field_name in _ENV_FIELD_MAP.items():
            value = source.get(env_name)
            if value is not None:
                object.__setattr__(instance, field_name, value)
                provenance.record(env_name, value, source_kind="core")

        # Instance-scoped adapter overrides.
        adapter_overrides = _parse_adapter_env_vars(source)
        if adapter_overrides:
            object.__setattr__(instance, "instance_overrides", adapter_overrides)
            for token, field_map in adapter_overrides.items():
                for field_name, parsed in field_map.items():
                    provenance.record(
                        parsed.env_var_name,
                        parsed.raw_value,
                        source_kind="instance",
                        target_adapter_token=token,
                        target_field=field_name,
                    )

        # Route overrides.
        route_overrides = _parse_route_env_vars(source)
        if route_overrides:
            object.__setattr__(instance, "route_overrides", route_overrides)
            for token, field_map in route_overrides.items():
                for field_name, parsed in field_map.items():
                    provenance.record(
                        parsed.env_var_name,
                        parsed.raw_value,
                        source_kind="route",
                        target_route_token=token,
                        target_field=field_name,
                    )

        # Retry overrides.
        retry_overrides = _parse_retry_env_vars(source)
        if retry_overrides:
            object.__setattr__(
                instance,
                "retry_overrides",
                {
                    field_name: parsed.raw_value
                    for field_name, parsed in retry_overrides.items()
                },
            )
            for field_name, parsed in retry_overrides.items():
                provenance.record(
                    parsed.env_var_name,
                    parsed.raw_value,
                    source_kind="retry",
                    target_field=field_name,
                )

        # Attachments policy overrides.
        attachments_overrides = _parse_attachment_env_vars(source)
        if attachments_overrides:
            object.__setattr__(
                instance,
                "attachments_overrides",
                {
                    field_name: parsed.raw_value
                    for field_name, parsed in attachments_overrides.items()
                },
            )
            for field_name, parsed in attachments_overrides.items():
                provenance.record(
                    parsed.env_var_name,
                    parsed.raw_value,
                    source_kind="attachments",
                    target_field=field_name,
                )

        # Content retention policy overrides.
        content_retention_overrides = _parse_content_retention_env_vars(source)
        if content_retention_overrides:
            object.__setattr__(
                instance,
                "content_retention_overrides",
                {
                    field_name: parsed.raw_value
                    for field_name, parsed in content_retention_overrides.items()
                },
            )
            for field_name, parsed in content_retention_overrides.items():
                provenance.record(
                    parsed.env_var_name,
                    parsed.raw_value,
                    source_kind="content_retention",
                    target_field=field_name,
                )

        # Content ceiling policy overrides.
        content_ceiling_overrides = _parse_content_ceiling_env_vars(source)
        if content_ceiling_overrides:
            object.__setattr__(
                instance,
                "content_ceiling_overrides",
                {
                    field_name: parsed.raw_value
                    for field_name, parsed in content_ceiling_overrides.items()
                },
            )
            for field_name, parsed in content_ceiling_overrides.items():
                provenance.record(
                    parsed.env_var_name,
                    parsed.raw_value,
                    source_kind="content_ceiling",
                    target_field=field_name,
                )

        object.__setattr__(instance, "provenance", provenance)
        return instance

    # -- Queries ------------------------------------------------------------

    def has_any_set(self) -> bool:
        """Return ``True`` if any recognised env var is present."""
        return bool(self.provenance)

    # -- Display ------------------------------------------------------------

    def redacted_repr(self) -> str:
        """Return a string representation with secrets redacted."""
        parts: list[str] = []
        for env_name, value in self.provenance.redacted_items():
            field_name = _ENV_FIELD_MAP.get(env_name, env_name)
            parts.append(f"{field_name}={value!r}")
        inner = ", ".join(parts)
        return f"MedreEnvConfig({inner})"

    def to_dict(self) -> dict[str, str]:
        """Return dict of all set env vars (raw values, for diagnostics).

        Secret values are included unredacted — this is intended for
        programmatic use, not for logging.
        """
        return {e.env_var_name: e.raw_value for e in self.provenance.entries}


# ---------------------------------------------------------------------------
# Instance-scoped env override application
# ---------------------------------------------------------------------------


def _iter_configured_adapters(
    config: RuntimeConfig,
) -> list[tuple[str, str, str, Any]]:
    """Return ``(transport, key, adapter_id, runtime_config)`` for all adapters."""
    result: list[tuple[str, str, str, Any]] = []
    for transport, group in config.adapters.groups():
        for key, rtc in group.items():
            result.append((transport, key, rtc.adapter_id, rtc))
    return result


def _collect_configured_adapter_refs(
    config: RuntimeConfig,
) -> list[tuple[str, str, str]]:
    """Return list of (transport, adapter_key, adapter_id) for all configured adapters."""
    refs: list[tuple[str, str, str]] = []
    for transport, group in config.adapters.groups():
        for key, rtc in group.items():
            refs.append((transport, key, rtc.adapter_id))
    return refs


def _check_token_collisions(refs: list[tuple[str, str, str]]) -> str | None:
    """Check for duplicate normalized tokens. Returns error message or None."""
    token_groups: dict[str, list[tuple[str, str, str]]] = {}
    for transport, key, adapter_id in refs:
        token = normalize_adapter_id(adapter_id)
        token_groups.setdefault(token, []).append((transport, key, adapter_id))
    for token, adapters in token_groups.items():
        if len(adapters) > 1:
            details = "; ".join(f"{t}.{k} adapter_id={a!r}" for t, k, a in adapters)
            return (
                f"Adapter env token collision for {token}: {details}. "
                f"Rename one adapter_id."
            )
    return None


def apply_instance_env_overrides(
    config: RuntimeConfig,
    instance_overrides: dict[str, dict[str, ParsedAdapterEnvValue]],
    provenance: EnvProvenance | None = None,
) -> RuntimeConfig:
    """Apply ``MEDRE_ADAPTER__<TOKEN>__<FIELD>`` overrides to *config*.

    For tokens that match an existing configured adapter, field values are
    overridden in-place.  For tokens with **no** matching adapter but
    with a ``TRANSPORT`` field, a brand-new adapter instance is created
    from environment variables alone (env-first creation).

    Parameters
    ----------
    config:
        The base configuration.
    instance_overrides:
        Parsed adapter env vars as ``{token: {field: ParsedAdapterEnvValue}}``.
    provenance:
        Optional provenance tracker.  When provided, *target_transport*
        is back-filled on provenance entries for newly created adapters.

    Returns
    -------
    RuntimeConfig
        A new frozen config with adapter overrides applied.

    Raises
    ------
    ConfigValidationError
        If a token doesn't match any adapter and has no ``TRANSPORT``,
        a field is unsupported, type coercion fails, two adapters
        normalize to the same token, or adapter IDs collide after
        creation.
    """
    refs = _collect_configured_adapter_refs(config)
    collision_err = _check_token_collisions(refs)
    if collision_err:
        raise ConfigValidationError(collision_err)

    if not instance_overrides:
        return config

    # Build global mapping: token → (transport, adapter_key).
    token_to_adapter: dict[str, tuple[str, str]] = {}
    for transport, adapter_key, adapter_id, _rtc in _iter_configured_adapters(config):
        token = normalize_adapter_id(adapter_id)
        token_to_adapter[token] = (transport, adapter_key)

    # Separate tokens into matched (existing adapter) and new (has TRANSPORT).
    transport_overrides: dict[str, dict[str, dict[str, ParsedAdapterEnvValue]]] = {}
    created_tokens: dict[str, dict[str, ParsedAdapterEnvValue]] = {}
    unknown_tokens: list[str] = []

    for token, field_map in instance_overrides.items():
        match = token_to_adapter.get(token)
        if match is not None:
            transport, adapter_key = match
            transport_overrides.setdefault(transport, {})[adapter_key] = field_map
        elif "transport" in field_map:
            created_tokens[token] = field_map
        else:
            unknown_tokens.append(token)

    if unknown_tokens:
        known = sorted(token_to_adapter.keys())
        msgs = [
            f"Unknown adapter token {t!r}: no adapter found and no TRANSPORT specified. "
            f"Set MEDRE_ADAPTER__{t}__TRANSPORT=<transport> to create one."
            for t in sorted(unknown_tokens)
        ]
        raise ConfigValidationError(f"{'; '.join(msgs)}. Known tokens: {known}")

    # Prepare mutable transport dicts from the authoritative registry-backed
    # adapter collection.
    transport_dicts: dict[str, dict[str, Any]] = {
        transport: dict(group) for transport, group in config.adapters.groups()
    }

    # -- Apply overrides to matched (existing) tokens ----------------------

    for transport, adapter_overrides in transport_overrides.items():
        valid_fields = _valid_fields_for_transport(transport)
        config_cls, runtime_cls = _transport_types(transport)
        transport_dict = transport_dicts[transport]

        for adapter_key, field_map in adapter_overrides.items():
            # Validate field names.
            unsupported = set(field_map.keys()) - valid_fields
            if unsupported:
                raise ConfigValidationError(
                    f"Unsupported fields for {transport} adapter "
                    f"{adapter_key!r}: {sorted(unsupported)}. "
                    f"Valid fields: {sorted(valid_fields)}"
                )

            # Reject adapter_id overrides — cannot be changed through env.
            if "adapter_id" in field_map:
                raise ConfigValidationError(
                    "adapter_id cannot be changed through env; "
                    "rename the adapter in the YAML config."
                )

            existing = transport_dict.get(adapter_key)
            if existing is None:
                raise ConfigValidationError(
                    f"Adapter {adapter_key!r} not found in {transport} config. "
                    f"Env overrides can only modify adapters defined in the config file."
                )

            new_enabled = existing.enabled
            new_config = existing.config
            new_adapter_id = existing.adapter_id
            new_adapter_kind = existing.adapter_kind

            # Separate enabled override from config-field overrides
            # so we can build config_kwargs once.
            if "enabled" in field_map:
                parsed = field_map["enabled"]
                new_enabled = _coerce_bool(parsed.raw_value, parsed.env_var_name)

            # Apply config-field overrides (fields other than enabled).
            config_field_names = {k for k in field_map if k != "enabled"}
            if config_field_names:
                # Start from existing config values.
                config_kwargs = {
                    f.name: getattr(new_config, f.name) for f in fields(config_cls)
                }

                for field_name in config_field_names:
                    parsed = field_map[field_name]
                    field_type = _get_field_type(transport, field_name)

                    # Reject dict/tuple fields — they cannot be set via env.
                    unwrapped = (
                        _unwrap_optional_type(field_type) if field_type else None
                    )
                    origin = get_origin(unwrapped) if unwrapped else None
                    if unwrapped in (dict, tuple) or origin in (dict, tuple):
                        raise ConfigValidationError(
                            f"Field {field_name!r} has type "
                            f"{'dict' if (unwrapped is dict or origin is dict) else 'tuple'}"
                            f" and cannot be set through env; "
                            f"configure it in YAML."
                        )

                    coerced = _coerce_field_value(
                        parsed.raw_value, field_name, field_type, parsed.env_var_name
                    )
                    config_kwargs[field_name] = coerced
                new_config = config_cls(**config_kwargs).validate()

            new_rtc = runtime_cls(
                adapter_id=new_adapter_id,
                enabled=new_enabled,
                adapter_kind=new_adapter_kind,
                config=new_config,
            )
            transport_dict[adapter_key] = new_rtc

    # -- Create new adapters from env tokens with TRANSPORT ----------------

    for token, field_map in created_tokens.items():
        transport_raw = field_map["transport"].raw_value.strip()
        if get_adapter_spec(transport_raw) is None:
            supported = sorted(registered_transports())
            raise ConfigValidationError(
                f"Invalid TRANSPORT {transport_raw!r} for token {token!r}. "
                f"Supported transports: {supported}"
            )

        transport = transport_raw
        config_cls, runtime_cls = _transport_types(transport)
        valid_fields = _valid_fields_for_transport(transport)

        # Determine adapter_id (explicit or default).  The explicit value is
        # used verbatim — never silently stripped or renamed — and both
        # sources must satisfy the configured-identifier contract so the
        # derived state directory is safe on every host.
        id_env_name = f"MEDRE_ADAPTER__{token}__ADAPTER_ID"
        if "adapter_id" in field_map:
            adapter_id = field_map["adapter_id"].raw_value
        else:
            adapter_id = token.lower().replace("_", "-")
        id_problem = adapter_id_problem(adapter_id)
        if id_problem is not None:
            raise ConfigValidationError(f"{id_env_name}: {id_problem}.")

        # Determine enabled (defaults to True).
        enabled = True
        if "enabled" in field_map:
            enabled = _coerce_bool(
                field_map["enabled"].raw_value,
                field_map["enabled"].env_var_name,
            )

        # Determine adapter_kind (defaults to "real").
        adapter_kind = "real"
        if "adapter_kind" in field_map:
            adapter_kind = field_map["adapter_kind"].raw_value.strip()
            if adapter_kind not in ("real", "fake"):
                raise ConfigValidationError(
                    f"ADAPTER_KIND for token {token!r} must be 'real' or 'fake', "
                    f"got {adapter_kind!r}"
                )

        # Build config kwargs from remaining fields (excluding meta-fields).
        meta_fields = {"transport", "adapter_id", "enabled", "adapter_kind"}
        config_field_names = {k for k in field_map if k not in meta_fields}

        # Validate field names against transport's config class.
        unsupported = config_field_names - valid_fields
        if unsupported:
            raise ConfigValidationError(
                f"Unsupported fields for new {transport} adapter {token!r}: "
                f"{sorted(unsupported)}. Valid fields: {sorted(valid_fields)}"
            )

        # Coerce each config field from its env-var string value.
        config_kwargs = {}
        for field_name in config_field_names:
            parsed = field_map[field_name]
            field_type = _get_field_type(transport, field_name)

            # Reject dict/tuple fields.
            unwrapped = _unwrap_optional_type(field_type) if field_type else None
            origin = get_origin(unwrapped) if unwrapped else None
            if unwrapped in (dict, tuple) or origin in (dict, tuple):
                raise ConfigValidationError(
                    f"Field {field_name!r} has type "
                    f"{'dict' if (unwrapped is dict or origin is dict) else 'tuple'}"
                    f" and cannot be set through env; "
                    f"configure it in YAML."
                )

            coerced = _coerce_field_value(
                parsed.raw_value, field_name, field_type, parsed.env_var_name
            )
            config_kwargs[field_name] = coerced

        config_kwargs["adapter_id"] = adapter_id
        try:
            new_config = config_cls(**config_kwargs).validate()
        except TypeError as exc:
            raise ConfigValidationError(
                f"Invalid {transport} adapter config for token {token!r}: {exc}"
            ) from exc

        new_rtc = runtime_cls(
            adapter_id=adapter_id,
            enabled=enabled,
            adapter_kind=adapter_kind,
            config=new_config,
        )
        if adapter_id in transport_dicts[transport]:
            raise ConfigValidationError(
                f"Adapter ID {adapter_id!r} already exists in {transport} adapters; "
                f"cannot create duplicate via env"
            )
        transport_dicts[transport][adapter_id] = new_rtc

        # Back-fill target_transport on provenance entries for this token.
        if provenance is not None:
            for _, parsed in field_map.items():
                entry = provenance._entries.get(parsed.env_var_name)
                if entry is not None and entry.target_transport is None:
                    entry.target_transport = transport

    # -- Normalized-token collision check (existing + newly created) --------

    all_refs = [
        (t, k, rtc.adapter_id)
        for t, tdict in transport_dicts.items()
        for k, rtc in tdict.items()
    ]
    collision_err = _check_token_collisions(all_refs)
    if collision_err:
        raise ConfigValidationError(collision_err)

    from medre.config.model import AdapterConfigSet

    new_adapters = AdapterConfigSet(groups=transport_dicts)

    # Re-run the full configured-identifier validation on the merged set so
    # the post-override configuration obeys exactly the same contract as a
    # YAML-only load (invalid identifiers, duplicates, token collisions).
    new_adapters.validate()

    return dataclasses.replace(config, adapters=new_adapters)


# ---------------------------------------------------------------------------
# Route env-var override application
# ---------------------------------------------------------------------------


def _build_route_data_from_env_fields(
    field_map: dict[str, ParsedAdapterEnvValue],
    route_id: str,
    existing: RouteConfig | None = None,
) -> RouteConfig:
    """Convert env field map to a config-shaped dict, then validate via from_dict.

    For override mode (existing is not None), starts from existing route data.
    For creation mode, builds from scratch.

    Returns a validated RouteConfig.
    """
    # Start from existing or empty.
    if existing is not None:
        route_data: dict[str, Any] = {
            "source_adapters": list(existing.source_adapters),
            "dest_adapters": list(existing.dest_adapters),
            "directionality": route_directionality(existing).value,
            "priority": existing.priority,
            "ownership": existing.ownership,
            "forward_typing": existing.forward_typing,
            "typing_only": existing.typing_only,
            "enabled": existing.enabled,
            "source_channel": existing.source_channel,
            "dest_channel": existing.dest_channel,
            "source_room": existing.source_room,
            "dest_room": existing.dest_room,
        }
        # Preserve complex fields that cannot be set via single env vars.
        # These would be silently dropped if not carried through the
        # round-trip inside from_dict.  This includes the direction-aware
        # origin labels (source_origin_label / dest_origin_label), which are
        # not in the env-settable field list and must survive the override
        # round-trip so existing relay-prefix attribution is not dropped.
        if existing.context_map is not None:
            # ``existing.context_map`` uses the sole supported in-memory
            # shape: ``dict[str, ContextMapEntry]``. Re-serialize entries —
            # including nested structured destinations — before validating
            # the override result.
            route_data["context_map"] = {
                key: dataclasses.asdict(entry)
                for key, entry in existing.context_map.items()
            }
        if existing.policy is not None:
            route_data["policy"] = dataclasses.asdict(existing.policy)
        if existing.retry is not None:
            route_data["retry"] = dataclasses.asdict(existing.retry)
        if existing.dest_destination is not None:
            route_data["dest_destination"] = dataclasses.asdict(
                existing.dest_destination
            )
        if existing.source_origin_label is not None:
            route_data["source_origin_label"] = existing.source_origin_label
        if existing.dest_origin_label is not None:
            route_data["dest_origin_label"] = existing.dest_origin_label
    else:
        route_data = {}

    for fname, parsed in field_map.items():
        if fname == "route_id":
            if existing is not None:
                raise ConfigValidationError(
                    f"route_id cannot be changed through env for existing "
                    f"route {existing.route_id!r}. Rename the route in the YAML config."
                )
            route_id = parsed.raw_value.strip()
        elif fname == "source_adapters":
            route_data["source_adapters"] = [
                s.strip() for s in parsed.raw_value.split(",") if s.strip()
            ]
        elif fname == "dest_adapters":
            route_data["dest_adapters"] = [
                s.strip() for s in parsed.raw_value.split(",") if s.strip()
            ]
        elif fname == "directionality":
            route_data["directionality"] = parsed.raw_value.strip().lower()
        elif fname == "priority":
            route_data["priority"] = _coerce_int(parsed.raw_value, parsed.env_var_name)
        elif fname == "ownership":
            route_data["ownership"] = parsed.raw_value.strip().lower()
        elif fname in {"enabled", "forward_typing", "typing_only"}:
            route_data[fname] = _coerce_bool(parsed.raw_value, parsed.env_var_name)
        elif fname in (
            "source_channel",
            "dest_channel",
            "source_room",
            "dest_room",
        ):
            route_data[fname] = parsed.raw_value.strip()
        else:
            extra = ", route_id" if existing is None else ""
            raise ConfigValidationError(
                f"Unsupported route field {fname!r} in "
                f"{parsed.env_var_name!r}. Supported fields: "
                f"source_adapters, dest_adapters, directionality, priority, "
                f"ownership, enabled, forward_typing, typing_only, "
                f"source_channel, dest_channel, source_room, dest_room{extra}."
            )

    # Room and channel are alias twins: route validation aliases room into
    # channel and rejects a pair whose members differ. An existing route
    # carries both twins through the override round-trip, so overriding one
    # member collides with the seeded sibling. Drop the seeded sibling when
    # exactly one member of a pair is overridden: the override value stands
    # and validation re-aliases the pair. Overriding both members keeps both
    # and validation still rejects differing values.
    if existing is not None:
        for channel_field, room_field in (
            ("source_channel", "source_room"),
            ("dest_channel", "dest_room"),
        ):
            channel_set = channel_field in field_map
            room_set = room_field in field_map
            if channel_set != room_set:
                route_data.pop(room_field if channel_set else channel_field)

    # Validate via from_dict which catches:
    # - empty source/dest adapters
    # - room/channel alias conflicts
    # - invalid directionality
    # - missing required fields
    # - unknown keys
    return RouteConfig.from_dict(route_id, route_data)


def apply_route_overrides(
    config: RuntimeConfig,
    route_overrides: dict[str, dict[str, ParsedAdapterEnvValue]],
) -> RuntimeConfig:
    """Apply ``MEDRE_ROUTE__<TOKEN>__<FIELD>`` overrides to *config*.

    For tokens that match an existing route (by normalizing the route_id),
    fields are overridden on the existing route.  For tokens with **no**
    matching route, a brand-new route is created from environment variables
    (env-first creation).

    Both override and creation modes route through
    :meth:`RouteConfig.from_dict` for full validation.

    Parameters
    ----------
    config:
        The base configuration.
    route_overrides:
        Parsed route env vars as ``{token: {field: ParsedAdapterEnvValue}}``.

    Returns
    -------
    RuntimeConfig
        A new frozen config with route overrides applied.

    Raises
    ------
    ConfigValidationError
        If a new route is missing required fields, a field is unsupported,
        type coercion fails, or route IDs collide after creation.
    """
    if not route_overrides:
        return config

    existing_routes = list(config.routes.routes)

    # Build mapping: normalized_token → index in existing_routes.
    token_to_idx: dict[str, int] = {}
    for i, route in enumerate(existing_routes):
        norm = normalize_adapter_id(route.route_id)
        token_to_idx[norm] = i

    replacements: dict[int, RouteConfig] = {}
    additions: list[RouteConfig] = []

    for token, field_map in route_overrides.items():
        match_idx = token_to_idx.get(token)

        if match_idx is not None:
            # Override mode.
            existing = existing_routes[match_idx]
            route = _build_route_data_from_env_fields(
                field_map,
                existing.route_id,
                existing=existing,
            )
            replacements[match_idx] = route
        else:
            # Creation mode.
            route_id = token.lower().replace("_", "-")
            route = _build_route_data_from_env_fields(
                field_map,
                route_id,
                existing=None,
            )
            additions.append(route)

    # -- Build final route list --------------------------------------------
    final_routes: list[RouteConfig] = []
    for i, route in enumerate(existing_routes):
        final_routes.append(replacements.get(i, route))
    final_routes.extend(additions)

    # -- Route-ID collision check ------------------------------------------
    seen_ids: dict[str, str] = {}
    for route in final_routes:
        if route.route_id in seen_ids:
            raise ConfigValidationError(
                f"Duplicate route ID {route.route_id!r} after applying env "
                f"route overrides (conflicts with existing route "
                f"{seen_ids[route.route_id]!r})."
            )
        seen_ids[route.route_id] = route.route_id

    # -- Normalized-token collision check ----------------------------------
    token_groups: dict[str, list[str]] = {}
    for route in final_routes:
        norm = normalize_adapter_id(route.route_id)
        token_groups.setdefault(norm, []).append(route.route_id)
    collisions = {t: ids for t, ids in token_groups.items() if len(ids) > 1}
    if collisions:
        msgs: list[str] = []
        for _tok, ids in collisions.items():
            msgs.append(
                f"Route IDs {ids} both normalize to {_tok}; " f"rename one route_id."
            )
        raise ConfigValidationError("; ".join(msgs))

    new_route_set = RouteConfigSet(routes=tuple(final_routes))
    new_route_set.validate()

    return dataclasses.replace(config, routes=new_route_set)


# ---------------------------------------------------------------------------
# Retry env-var override application
# ---------------------------------------------------------------------------


def _apply_section_env_overrides(
    config: RuntimeConfig,
    overrides: dict[str, str],
    *,
    section_attr: str,
    label: str,
    env_prefix: str,
    section_class: type[Any],
) -> RuntimeConfig:
    """Apply one section's ``<env_prefix><FIELD>`` overrides to *config*.

    Coerces each value against the section's type hints, revalidates the
    section as a whole (cross-field rules included), and returns a new
    RuntimeConfig with only that section replaced. Raises
    ConfigValidationError if a value fails type coercion or validation.
    """
    if not overrides:
        return config

    current = getattr(config, section_attr)
    kwargs: dict[str, Any] = {f.name: getattr(current, f.name) for f in fields(current)}

    hints = get_type_hints(section_class)
    for field_name, raw_value in overrides.items():
        if field_name not in kwargs:
            raise ConfigValidationError(f"Unknown {label} field {field_name!r}")
        field_type = hints.get(field_name)
        coerced = _coerce_field_value(
            raw_value,
            field_name,
            field_type,
            f"{env_prefix}{field_name.upper()}",
        )
        kwargs[field_name] = coerced

    new_section = section_class(**kwargs).validate()
    return dataclasses.replace(config, **{section_attr: new_section})


def apply_retry_overrides(
    config: RuntimeConfig,
    retry_overrides: dict[str, str],
) -> RuntimeConfig:
    """Apply ``MEDRE_RETRY__<FIELD>`` overrides to *config*.

    Returns a new RuntimeConfig with retry overrides applied.
    Raises ConfigValidationError if values fail type coercion.
    """
    return _apply_section_env_overrides(
        config,
        retry_overrides,
        section_attr="retry",
        label="retry",
        env_prefix=RETRY_ENV_PREFIX,
        section_class=RetryConfig,
    )


def apply_attachment_overrides(
    config: RuntimeConfig,
    attachments_overrides: dict[str, str],
) -> RuntimeConfig:
    """Apply ``MEDRE_ATTACHMENTS__<FIELD>`` overrides to *config*.

    Returns a new RuntimeConfig with attachment overrides applied and
    revalidated as a whole (cross-field rules included).
    Raises ConfigValidationError if values fail type coercion or
    validation.
    """
    return _apply_section_env_overrides(
        config,
        attachments_overrides,
        section_attr="attachments",
        label="attachments",
        env_prefix=ATTACHMENTS_ENV_PREFIX,
        section_class=AttachmentConfig,
    )


def apply_content_retention_overrides(
    config: RuntimeConfig,
    content_retention_overrides: dict[str, str],
) -> RuntimeConfig:
    """Apply ``MEDRE_CONTENT_RETENTION__<FIELD>`` overrides to *config*.

    Returns a new RuntimeConfig with content-retention overrides applied and
    revalidated as a whole (cross-field rules included, so a relay-only mode
    without an explicit enabled=true fails here too).
    Raises ConfigValidationError if values fail type coercion or
    validation.
    """
    return _apply_section_env_overrides(
        config,
        content_retention_overrides,
        section_attr="content_retention",
        label="content_retention",
        env_prefix=CONTENT_RETENTION_ENV_PREFIX,
        section_class=ContentRetentionConfig,
    )


def apply_content_ceiling_overrides(
    config: RuntimeConfig,
    content_ceiling_overrides: dict[str, str],
) -> RuntimeConfig:
    """Apply ``MEDRE_CONTENT_CEILING__<FIELD>`` overrides to *config*.

    Returns a new RuntimeConfig with content-ceiling overrides applied and
    revalidated as a whole (cross-field rules included, so an enabled
    ceiling with an explicit null window fails here too).
    Raises ConfigValidationError if values fail type coercion or
    validation.
    """
    return _apply_section_env_overrides(
        config,
        content_ceiling_overrides,
        section_attr="content_ceiling",
        label="content_ceiling",
        env_prefix=CONTENT_CEILING_ENV_PREFIX,
        section_class=ContentCeilingConfig,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def apply_env_overrides(
    config: RuntimeConfig,
    paths: Any | None = None,
) -> RuntimeConfig:
    """Apply ``MEDRE_*`` env vars on top of a parsed :class:`RuntimeConfig`.

    Returns a **new** :class:`RuntimeConfig` with overridden values.  The
    original *config* is not mutated.

    Parameters
    ----------
    config:
        The base configuration (typically loaded from YAML).
    paths:
        Reserved for future use (e.g. resolving relative store paths).
        Currently unused.

    Returns
    -------
    RuntimeConfig
        A new frozen config instance with env-var overrides applied.
    """
    # Detect token collisions early — even before checking if any env vars
    # are set.  Two adapters normalizing to the same token is a config error
    # regardless of env overrides.
    refs = _collect_configured_adapter_refs(config)
    collision_err = _check_token_collisions(refs)
    if collision_err:
        raise ConfigValidationError(collision_err)

    env = MedreEnvConfig.from_environ()

    if not env.has_any_set():
        return config

    # ------------------------------------------------------------------
    # Core overrides
    # ------------------------------------------------------------------
    new_runtime = config.runtime
    if env.adapter_start_timeout_seconds is not None:
        new_runtime = dataclasses.replace(
            config.runtime,
            adapter_start_timeout_seconds=_coerce_float(
                env.adapter_start_timeout_seconds,
                "MEDRE_RUNTIME_ADAPTER_START_TIMEOUT_SECONDS",
            ),
        ).validate()

    new_logging = config.logging
    if env.log_level is not None:
        # Mirror loader._validate_logging_section: case-insensitive accept
        # but validate the uppercased form against the canonical level
        # set so ``MEDRE_LOG_LEVEL=garbage`` fails at load rather than
        # silently breaking logging setup at runtime.
        normalized_level = env.log_level.strip().upper()
        if normalized_level not in VALID_LEVEL_NAMES:
            raise ConfigValidationError(
                f"logging.level must be one of "
                f"{', '.join(sorted(VALID_LEVEL_NAMES))}, "
                f"got {env.log_level!r}"
            )
        new_logging = dataclasses.replace(config.logging, level=normalized_level)

    new_storage = config.storage
    if env.db_path is not None:
        new_storage = dataclasses.replace(config.storage, path=env.db_path)

    # ------------------------------------------------------------------
    # Runtime limits overrides
    # ------------------------------------------------------------------
    new_limits = config.limits
    has_limits_override = any(
        getattr(env, f) is not None
        for f in (
            "max_inflight_deliveries",
            "max_inflight_replay_events",
            "shutdown_drain_timeout_seconds",
            "delivery_acquire_timeout_seconds",
            "max_inflight_inbound_admissions",
            "inbound_admission_timeout_seconds",
        )
    )
    if has_limits_override:
        limits_kwargs: dict[str, Any] = {}
        if env.max_inflight_deliveries is not None:
            limits_kwargs["max_inflight_deliveries"] = _coerce_int(
                env.max_inflight_deliveries,
                "MEDRE_RUNTIME_MAX_INFLIGHT_DELIVERIES",
            )
        if env.max_inflight_replay_events is not None:
            limits_kwargs["max_inflight_replay_events"] = _coerce_int(
                env.max_inflight_replay_events,
                "MEDRE_RUNTIME_MAX_INFLIGHT_REPLAY_EVENTS",
            )
        if env.shutdown_drain_timeout_seconds is not None:
            limits_kwargs["shutdown_drain_timeout_seconds"] = _coerce_int(
                env.shutdown_drain_timeout_seconds,
                "MEDRE_RUNTIME_SHUTDOWN_DRAIN_TIMEOUT_SECONDS",
            )
        if env.delivery_acquire_timeout_seconds is not None:
            limits_kwargs["delivery_acquire_timeout_seconds"] = _coerce_float(
                env.delivery_acquire_timeout_seconds,
                "MEDRE_RUNTIME_DELIVERY_ACQUIRE_TIMEOUT_SECONDS",
            )
        if env.max_inflight_inbound_admissions is not None:
            limits_kwargs["max_inflight_inbound_admissions"] = _coerce_int(
                env.max_inflight_inbound_admissions,
                "MEDRE_RUNTIME_MAX_INFLIGHT_INBOUND_ADMISSIONS",
            )
        if env.inbound_admission_timeout_seconds is not None:
            limits_kwargs["inbound_admission_timeout_seconds"] = _coerce_float(
                env.inbound_admission_timeout_seconds,
                "MEDRE_RUNTIME_INBOUND_ADMISSION_TIMEOUT_SECONDS",
            )
        new_limits = dataclasses.replace(config.limits, **limits_kwargs).validate()

    # ------------------------------------------------------------------
    # Instance-scoped adapter overrides
    # ------------------------------------------------------------------
    config = dataclasses.replace(
        config,
        runtime=new_runtime,
        logging=new_logging,
        storage=new_storage,
        limits=new_limits,
    )

    config = apply_instance_env_overrides(
        config, env.instance_overrides, provenance=env.provenance
    )

    # ------------------------------------------------------------------
    # Route overrides
    # ------------------------------------------------------------------
    config = apply_route_overrides(config, env.route_overrides)

    # ------------------------------------------------------------------
    # Retry overrides
    # ------------------------------------------------------------------
    config = apply_retry_overrides(config, env.retry_overrides)

    # ------------------------------------------------------------------
    # Attachment policy overrides
    # ------------------------------------------------------------------
    config = apply_attachment_overrides(config, env.attachments_overrides)

    # ------------------------------------------------------------------
    # Content retention policy overrides
    # ------------------------------------------------------------------
    config = apply_content_retention_overrides(config, env.content_retention_overrides)

    # ------------------------------------------------------------------
    # Content ceiling policy overrides
    # ------------------------------------------------------------------
    config = apply_content_ceiling_overrides(config, env.content_ceiling_overrides)

    return config
