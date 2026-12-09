"""Lightweight, stdlib-only ``medre probe`` CLI subcommand.

Evaluates a ``medre.runtime-status.v1`` heartbeat file for container
``startup``, ``readiness``, and ``liveness`` checks without loading adapter
providers, SDKs, configuration, secrets, or storage.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

from medre.runtime.status_probe import (
    DEFAULT_MAX_AGE_SECONDS,
    DEFAULT_MAX_FUTURE_SKEW_SECONDS,
    STATUS_FILE_ENV_VAR,
    ProbeMode,
    ProbeResult,
    probe_status_file,
    resolve_status_file_path,
)

from .exit_codes import EXIT_CONFIG, EXIT_FAILED
from .help_navigation import CommandHelpFormatter

_PROBE_MODES: tuple[ProbeMode, ...] = ("startup", "readiness", "liveness")


def _positive_finite_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {value!r}") from None
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise argparse.ArgumentTypeError(
            f"must be a positive finite number, got {value!r}"
        )
    return parsed


def _nonnegative_finite_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {value!r}") from None
    if not math.isfinite(parsed) or parsed < 0.0:
        raise argparse.ArgumentTypeError(
            f"must be a non-negative finite number, got {value!r}"
        )
    return parsed


def _add_probe_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "probe_mode",
        nargs="?",
        choices=_PROBE_MODES,
        default=None,
        help="Probe kind: startup, readiness, or liveness (shorthand for --mode)",
    )
    parser.add_argument(
        "--mode",
        dest="mode_flag",
        choices=_PROBE_MODES,
        default=None,
        help="Probe kind: startup, readiness, or liveness",
    )
    parser.add_argument(
        "--status-file",
        default=None,
        metavar="PATH",
        help=(
            f"Path to runtime status JSON file "
            f"(default: {STATUS_FILE_ENV_VAR} environment variable)"
        ),
    )
    parser.add_argument(
        "--max-age",
        type=_positive_finite_float,
        default=None,
        metavar="SECONDS",
        help=(
            "Maximum heartbeat age in seconds "
            f"(default: {int(DEFAULT_MAX_AGE_SECONDS['startup'])}s startup/readiness, "
            f"{int(DEFAULT_MAX_AGE_SECONDS['liveness'])}s liveness)"
        ),
    )
    parser.add_argument(
        "--max-future-skew",
        type=_nonnegative_finite_float,
        default=DEFAULT_MAX_FUTURE_SKEW_SECONDS,
        metavar="SECONDS",
        help=(
            "Maximum tolerated future timestamp skew in seconds "
            f"(default: {int(DEFAULT_MAX_FUTURE_SKEW_SECONDS)}s)"
        ),
    )
    parser.add_argument(
        "--require-healthy",
        action="store_true",
        default=False,
        help=(
            "Readiness only: require runtime_health='healthy' "
            "(reject degraded health in addition to failed health)"
        ),
    )
    parser.add_argument(
        "--max-health-age",
        type=_positive_finite_float,
        default=None,
        metavar="SECONDS",
        help=(
            "Readiness only: require retained adapter health with "
            "health_observed_at no older than SECONDS"
        ),
    )
    parser.add_argument(
        "--no-process-check",
        action="store_true",
        default=False,
        help=(
            "Skip local PID and PID 1 container-lifetime verification against /proc "
            "(for offline or cross-namespace inspection)"
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Output probe result as deterministic JSON",
    )


def register_probe_parser(
    subparsers: Any,
) -> argparse.ArgumentParser:
    """Register the ``probe`` subcommand on the root MEDRE argument parser."""
    probe_p: argparse.ArgumentParser = subparsers.add_parser(
        "probe",
        help="Evaluate a runtime status heartbeat file (read-only, stdlib-only)",
        description=(
            "Evaluate a medre.runtime-status.v1 heartbeat file for startup, "
            "readiness, or liveness checks without loading adapters, SDKs, or storage."
        ),
        formatter_class=CommandHelpFormatter,
    )
    _add_probe_arguments(probe_p)
    return probe_p


def build_probe_parser() -> argparse.ArgumentParser:
    """Build a standalone parser for fast-path ``medre probe`` execution."""
    parser = argparse.ArgumentParser(
        prog="medre probe",
        description=(
            "Evaluate a medre.runtime-status.v1 heartbeat file for startup, "
            "readiness, or liveness checks without loading adapters, SDKs, or storage."
        ),
        formatter_class=CommandHelpFormatter,
        allow_abbrev=False,
    )
    _add_probe_arguments(parser)
    return parser


def _format_human(result: ProbeResult) -> str:
    details: list[str] = []
    if result.phase is not None:
        details.append(f"phase={result.phase}")
    if result.runtime_health is not None:
        details.append(f"health={result.runtime_health}")
    if result.health_scope is not None:
        details.append(f"scope={result.health_scope}")
    if result.adapters_started is not None:
        details.append(f"adapters_started={result.adapters_started}")
    if result.startup_routes_registered is not None:
        if result.startup_routes_blocked is not None:
            usable = max(
                0, result.startup_routes_registered - result.startup_routes_blocked
            )
            route_text = f"{usable}/{result.startup_routes_registered}"
            if result.startup_routes_blocked > 0:
                route_text += f" ({result.startup_routes_blocked} blocked)"
            details.append(f"startup_routes={route_text}")
        else:
            details.append(
                f"startup_routes_registered={result.startup_routes_registered}"
            )
    if result.age_seconds is not None:
        details.append(f"age={result.age_seconds:.1f}s")
    if result.health_age_seconds is not None:
        details.append(f"health_age={result.health_age_seconds:.1f}s")

    suffix = f" ({', '.join(details)})" if details else ""
    if result.ok:
        return f"probe {result.mode} ok: {result.reason}{suffix}"
    return f"probe {result.mode} failed [{result.code}]: {result.reason}{suffix}"


def _resolve_mode(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> ProbeMode:
    if args.probe_mode is not None and args.mode_flag is not None:
        parser.error("probe: choose either positional MODE or --mode")
    selected = args.probe_mode or args.mode_flag
    if selected is None:
        parser.error(
            "probe: specify startup, readiness, or liveness (positional or --mode)"
        )
    mode: ProbeMode = selected
    if mode != "readiness" and (
        args.require_healthy or args.max_health_age is not None
    ):
        parser.error(
            "--require-healthy and --max-health-age are supported only for readiness probes"
        )
    return mode


def show_probe_help() -> None:
    """Print the standalone probe parser's help without building the root parser.

    Help-only forms (`medre help probe`, `medre --help probe`) stay on the
    lightweight path: the root parser imports the storage backend before it
    can render the same help.
    """
    build_probe_parser().print_help()


def _resolve_probe_path(explicit: str) -> Path:
    """Normalize *explicit* without consulting the system account database.

    Only the ``HOME`` environment variable expands a leading ``~``: the
    probe's stdlib-only I/O scope permits no password-database lookup, so
    ``~user`` forms are usage errors, and ``HOME``-less ``~`` forms stay
    usage errors too.
    """
    try:
        path = Path(explicit)
        parts = path.parts
        first = parts[0] if parts else ""
        if first == "~":
            home = os.environ.get("HOME", "")
            if not home:
                print(
                    "Probe configuration error: cannot resolve the requested "
                    "status file path: HOME is not set",
                    file=sys.stderr,
                )
                raise SystemExit(EXIT_CONFIG) from None
            path = Path(home) if len(parts) == 1 else Path(home).joinpath(*parts[1:])
        elif first.startswith("~"):
            print(
                "Probe configuration error: the requested status file path "
                "uses a ~user form the probe cannot resolve",
                file=sys.stderr,
            )
            raise SystemExit(EXIT_CONFIG) from None
        return path.absolute()
    except (RuntimeError, OSError, ValueError):
        print(
            "Probe configuration error: cannot resolve the requested status file path",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CONFIG) from None


def _probe(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    mode = _resolve_mode(args, parser)
    resolved = resolve_status_file_path(args.status_file)
    if resolved is None or not resolved.strip():
        print(
            f"Probe configuration error: specify --status-file or set {STATUS_FILE_ENV_VAR}",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_CONFIG)

    result = probe_status_file(
        _resolve_probe_path(resolved),
        mode=mode,
        max_age_seconds=args.max_age,
        max_future_skew_seconds=args.max_future_skew,
        require_healthy=args.require_healthy,
        max_health_age_seconds=args.max_health_age,
        check_process_lifetime=not args.no_process_check,
    )
    if args.json:
        print(json.dumps(result.to_dict(), sort_keys=True, indent=2))
    else:
        stream = sys.stdout if result.ok else sys.stderr
        print(_format_human(result), file=stream)
    if not result.ok:
        raise SystemExit(EXIT_FAILED)


def run_probe_cli(argv: list[str]) -> None:
    """Parse ``medre probe`` arguments and execute without loading heavy modules."""
    parser = build_probe_parser()
    args = parser.parse_args(argv)
    _probe(args, parser)
