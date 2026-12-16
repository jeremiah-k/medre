"""Private, offline connection authoring driven entirely by adapter metadata."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import warnings
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

from medre.adapter_registry import get_adapter_spec
from medre.adapter_spec import (
    AdapterSpec,
    NativeSetupField,
    NativeSetupInstructions,
    NativeSetupStep,
)
from medre.config._yaml import dump_yaml_config, parse_yaml_config
from medre.config.errors import ConfigValidationError
from medre.config.paths import resolve
from medre.runtime.bridge_setup import BridgeAuthoring

from .bridge_commands import _ask, _command_example, _error_detail, _write_new_config
from .exit_codes import EXIT_CONFIG, EXIT_FAILED


def _validate_native_fields(spec: AdapterSpec) -> None:
    """Refuse unsafe or stale provider declarations before accepting input."""
    available = {field.name for field in fields(spec.config.load())}
    prior: dict[str, NativeSetupField] = {}
    for field in spec.native_setup_fields:
        if not isinstance(field, NativeSetupField):
            raise ConfigValidationError("Malformed native setup field declaration")
        if (
            not isinstance(field.name, str)
            or field.name not in available
            or field.name in {"adapter_id", "adapter_kind", "enabled"}
        ):
            raise ConfigValidationError("Invalid native setup field name")
        if field.name in prior:
            raise ConfigValidationError(f"Repeated native setup field {field.name!r}")
        if not isinstance(field.label, str) or not field.label.strip():
            raise ConfigValidationError("Native setup labels must be non-empty strings")
        if any(
            type(value) is not bool
            for value in (field.required, field.secret, field.numeric)
        ):
            raise ConfigValidationError("Native setup flags must be booleans")
        if (
            not isinstance(field.choices, tuple)
            or any(
                not isinstance(choice, str) or not choice.strip()
                for choice in field.choices
            )
            or len(set(field.choices)) != len(field.choices)
            or (field.choices and (field.secret or field.numeric))
        ):
            raise ConfigValidationError(
                "Native setup choices must be unique plain text values"
            )
        if field.secret != (field.name in spec.support_secret_fields):
            raise ConfigValidationError(
                f"Native setup secret declaration for {field.name!r} must match provider redaction metadata"
            )
        condition = field.active_when
        if condition is not None:
            if (
                not isinstance(condition, tuple)
                or len(condition) != 2
                or any(not isinstance(value, str) for value in condition)
                or condition[0] not in prior
                or condition[1] not in prior[condition[0]].choices
            ):
                raise ConfigValidationError(
                    f"Conditional field {field.name!r} must reference a prior choice"
                )
        prior[field.name] = field


def _safe_informational_text(value: str) -> bool:
    """Reject control/terminal-direction characters in provider display text."""
    return bool(value.strip()) and not any(
        ord(char) < 32
        or 0x7F <= ord(char) <= 0x9F
        or ord(char) in {0x061C, 0x200E, 0x200F, 0x2028, 0x2029}
        or 0x202A <= ord(char) <= 0x202E
        or 0x2066 <= ord(char) <= 0x2069
        for char in value
    )


def _validate_setup_instructions(spec: AdapterSpec) -> NativeSetupInstructions:
    """Refuse malformed provider journey declarations before rendering.

    Validation is structural: truthfulness of the journey content (no
    secrets, no building-machine paths, no timestamps) remains a provider
    declaration obligation enforced by the provider contract and review.
    """
    instructions = spec.native_setup_instructions
    if not isinstance(instructions, NativeSetupInstructions):
        raise ConfigValidationError("Malformed native setup instructions declaration")
    if not isinstance(instructions.title, str) or not _safe_informational_text(
        instructions.title
    ):
        raise ConfigValidationError(
            "Native setup journey title must be a non-empty string"
        )
    if not isinstance(instructions.summary, str) or not _safe_informational_text(
        instructions.summary
    ):
        raise ConfigValidationError(
            "Native setup journey summary must be a non-empty string"
        )
    steps = instructions.steps
    if not isinstance(steps, tuple) or not steps:
        raise ConfigValidationError(
            "Native setup journey must declare at least one ordered step"
        )
    for step in steps:
        if not isinstance(step, NativeSetupStep):
            raise ConfigValidationError("Malformed native setup step declaration")
        for label, value in (
            ("command", step.command),
            ("purpose", step.purpose),
            ("evidence note", step.evidence_note),
        ):
            if not isinstance(value, str) or not _safe_informational_text(value):
                raise ConfigValidationError(
                    f"Native setup step {label} must be a non-empty string"
                )
    return instructions


def _render_setup_instructions(
    spec: AdapterSpec, instructions: NativeSetupInstructions
) -> None:
    """Print the provider-owned setup journey; informational only.

    Deterministic output from spec-declared content only: no clock, no
    paths, and no claim that provisioning occurred. Nothing is written and
    no provider command is invoked; those commands contact native services.
    """
    lines = [
        f"{spec.transport!r} declares no offline native setup form.",
        "",
        f"Provider setup journey: {instructions.title}",
        "",
        instructions.summary,
        "",
        "Provider commands use example adapter IDs. Replace any "
        "--adapter value with the intended configured provider instance "
        "before running them manually.",
        "",
    ]
    for index, step in enumerate(instructions.steps, start=1):
        lines.append(f"Step {index}: {step.purpose}")
        lines.append(f"  {step.command}")
        lines.append(f"  Evidence note: {step.evidence_note}")
        lines.append("")
    lines.extend(
        [
            "Classification: informational_only. These provider-owned commands "
            "are run manually by the operator; core never invokes them because "
            "they contact native services.",
            "Completing a step never proves relay acceptance, delivery, or read "
            "evidence and never grants send authority.",
            "No configuration file was written.",
        ]
    )
    print("\n".join(lines))


def _next_output_path(path: Path, suffix: str) -> Path:
    """Suggest a distinct unused file without claiming the name is reserved."""
    candidate = path.with_name(f"{path.stem}-{suffix}{path.suffix}")
    index = 2
    while os.path.lexists(candidate):
        candidate = path.with_name(f"{path.stem}-{suffix}-{index}{path.suffix}")
        index += 1
    return candidate


def _config_native(args: argparse.Namespace) -> None:
    """Collect provider-declared values, validate, and create a new private YAML."""
    document: dict[str, Any] = {}
    saved = False
    saving = False
    output: Path | None = Path(args.output) if args.output else None
    try:
        spec = get_adapter_spec(args.transport)
        if (
            spec is not None
            and not spec.native_setup_fields
            and spec.native_setup_instructions is not None
        ):
            # A form-less provider may declare a typed, informational setup
            # journey. Rendering is offline: no file is written, no provider
            # command is invoked, and the refusal to fabricate configuration
            # is explicit in the output. Rendering needs only the transport,
            # so the form flags stay optional at the parser.
            _render_setup_instructions(spec, _validate_setup_instructions(spec))
            return
        if spec is None or not spec.native_setup_fields:
            # The capability refusal precedes the terminal check so a caller
            # without a terminal gets the accurate reason; a refusal reads no
            # input and writes no file.
            raise ConfigValidationError(
                f"{args.transport!r} has no provider-declared native setup prompts; "
                "use its native configuration guide"
            )
        if not args.adapter_id or not args.output:
            raise ConfigValidationError(
                "Native setup requires --adapter-id and --output for this provider"
            )
        output = Path(args.output).expanduser().absolute()
        if not sys.stdin.isatty():
            raise ConfigValidationError("Native setup requires an interactive terminal")
        if output.suffix.lower() not in (".yaml", ".yml"):
            raise ConfigValidationError("Output must use .yaml or .yml")
        if os.path.lexists(output):
            raise FileExistsError(f"Output already exists: {output}")
        _validate_native_fields(spec)
        if args.config:
            source = Path(args.config).expanduser().absolute()
            document = parse_yaml_config(
                source.read_text(encoding="utf-8"), str(source)
            )
        else:
            # No sample instances, default routing, or implicit native permission.
            document = {"adapters": {}, "routes": {}}
        adapters = document.setdefault("adapters", {})
        if not isinstance(adapters, dict):
            raise ConfigValidationError("adapters must be a mapping")
        if any(
            args.adapter_id in group
            for group in adapters.values()
            if isinstance(group, dict)
        ):
            raise ConfigValidationError(
                f"Adapter instance {args.adapter_id!r} already exists"
            )
        print(
            f"New {args.transport} connection {args.adapter_id}. "
            "No SDK, account, or device will be contacted. Ctrl+C cancels.",
            file=sys.stderr,
        )
        values: dict[str, object] = {"adapter_kind": "real", "enabled": True}
        # Retain entered secrets for redaction even if a later prompt fails.
        group = adapters.setdefault(args.transport, {})
        if not isinstance(group, dict):
            raise ConfigValidationError("Adapter transport entries must be mappings")
        group[args.adapter_id] = values
        for field in spec.native_setup_fields:
            if (
                field.active_when
                and values.get(field.active_when[0]) != field.active_when[1]
            ):
                continue
            if field.secret:
                print(
                    f"{field.label} is sensitive: when entered, it is stored "
                    "in the private output file. Never commit this YAML.",
                    file=sys.stderr,
                )
            while True:
                if field.secret:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", getpass.GetPassWarning)
                        try:
                            entered = getpass.getpass(f"{field.label}: ")
                        except getpass.GetPassWarning:
                            raise ConfigValidationError(
                                "Hidden input is unavailable; use a terminal with echo control"
                            ) from None
                else:
                    entered = _ask(
                        f"{field.label}"
                        + (f" ({', '.join(field.choices)})" if field.choices else "")
                    )
                if not entered:
                    if field.required:
                        print(f"{field.label} is required; try again.", file=sys.stderr)
                        continue
                    break
                if field.choices and entered not in field.choices:
                    print("Choose one of: " + ", ".join(field.choices), file=sys.stderr)
                    continue
                if field.numeric:
                    try:
                        value: object = int(entered)
                    except ValueError:
                        print(f"{field.label} must be an integer.", file=sys.stderr)
                        continue
                elif field.secret:
                    value = entered
                elif field.choices:
                    # A provider-declared choice is stored verbatim even when
                    # it looks like JSON (for example "[1]"); dependent
                    # active_when comparisons match the declared choice text.
                    value = entered
                elif entered.lstrip().startswith("["):
                    # Providers may document a field (for example a backend
                    # command vector) as a JSON array. Store a valid array as
                    # a list; anything else stays verbatim text so literal
                    # bracketed values remain enterable, and a mistyped array
                    # is reported by the provider's validation at save time.
                    try:
                        value = json.loads(entered)
                    except ValueError:
                        value = entered
                else:
                    value = entered
                values[field.name] = value
                break
        yaml_text = dump_yaml_config(document)
        # Authoritative typed loader, runtime route plan, and provider-owned
        # pure preflight; never instantiate an adapter or import its SDK.
        BridgeAuthoring(yaml_text, paths=replace(resolve(), config_file=output))
        from .bridge_commands import _confirm_save

        if not _confirm_save(output):
            print("Cancelled; no configuration written.", file=sys.stderr)
            return
        saving = True
        _write_new_config(output, yaml_text)
        saved = True
        print(f"Saved {output}; no native runtime started.", file=sys.stderr)
        print("Next steps:", file=sys.stderr)
        print(
            "  "
            + _command_example("medre", "config", "check", "--config", str(output)),
            file=sys.stderr,
        )
        count = sum(len(group) for group in adapters.values())
        if count < 2:
            print(
                "  Add a second instance: "
                + _command_example(
                    "medre",
                    "config",
                    "native",
                    "--transport",
                    "PROVIDER",
                    "--adapter-id",
                    "NEW_ID",
                    "--config",
                    str(output),
                    "--output",
                    str(_next_output_path(output, "next")),
                ),
                file=sys.stderr,
            )
        else:
            print(
                "  "
                + _command_example(
                    "medre",
                    "config",
                    "bridge",
                    "--config",
                    str(output),
                    "--output",
                    str(_next_output_path(output, "bridge")),
                ),
                file=sys.stderr,
            )
    except (KeyboardInterrupt, EOFError):
        print(
            (
                f"Interrupted while saving; inspect {output}."
                if saving and not saved
                else "Cancelled; no configuration written."
            ),
            file=sys.stderr,
        )
        raise SystemExit(EXIT_FAILED) from None
    except Exception as exc:
        print(
            f"Native configuration error: {_error_detail(exc, document)}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CONFIG) from None
