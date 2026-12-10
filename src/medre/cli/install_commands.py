"""Operator-facing package management, separate from runtime configuration."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path

from medre import install_lock
from medre.tool_management import (
    GIT_SOURCES,
    _NAME,
    NotToolInstallation,
    ToolInstallation,
    ToolManagementError,
    initialize_sources,
    load_source_catalog,
    load_sources,
    package_name,
    redact_source,
    selected_source,
    sources_path,
)


def register_source_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register source inspection and explicit uv-owned source switching."""
    sources_p = subparsers.add_parser(
        "sources",
        help="Inspect installed package sources or switch an owned tool installation",
    )
    source_actions = sources_p.add_subparsers(dest="source_action", required=True)
    show_sources = source_actions.add_parser(
        "show",
        help="Show the source state and configured, requested, installed sources",
    )
    show_sources.add_argument(
        "--sources", metavar="PATH", help="Source catalog override"
    )
    show_sources.add_argument(
        "--json", action="store_true", help="Print machine-readable source inventory"
    )
    show_sources.add_argument(
        "--full",
        action="store_true",
        help="Print the complete recorded source URLs instead of compact labels",
    )
    pypi_sources = source_actions.add_parser(
        "pypi",
        help="Switch core and installed first-party adapters to index releases",
        description=(
            "Switch the whole tool environment to released packages: core and"
            " every installed first-party adapter become index requirements"
            " with installed extras retained. Other explicit requests are"
            " replayed; moving ones are refreshed and disclosed."
        ),
    )
    pypi_sources.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the per-package plan and uv request without changing anything",
    )
    main_sources = source_actions.add_parser(
        "main",
        help="Switch core and installed first-party adapters to their main branches",
        description=(
            "Switch the whole tool environment to development sources: core"
            " and every installed first-party adapter track their built-in"
            " main branches with installed extras retained. Other explicit"
            " requests are replayed; moving ones are refreshed and disclosed."
        ),
    )
    main_sources.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the per-package plan and uv request without changing anything",
    )
    for parser in (pypi_sources, main_sources):
        parser.add_argument(
            "--drop-requirement",
            action="append",
            default=[],
            metavar="DIST",
            help="Drop an explicit non-MEDRE distribution request during the switch (repeatable)",
        )
    overlay_sources = source_actions.add_parser(
        "overlay",
        help="Apply a source catalog file as a restorable test overlay",
        description=(
            "Apply a source catalog to the installed tool: packages the file"
            " names take its requirements (catalog-only distributions are"
            " added), every other explicit package is frozen at its installed"
            " commit or version, and the first pre-overlay request is saved so 'medre sources"
            " restore' returns to it."
        ),
    )
    overlay_sources.add_argument(
        "catalog", metavar="FILE", help="Source catalog naming the packages under test"
    )
    overlay_sources.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the per-package plan and uv request without changing anything",
    )
    # 'apply' is a hidden alias for 'overlay': same arguments, same handler.
    # argparse renders help=SUPPRESS for subparsers literally, so drop the
    # listing's pseudo-action instead of relying on it.
    source_actions.add_parser("apply", help="Alias of 'overlay'")
    apply_parser = source_actions.choices["apply"]
    apply_parser.add_argument("catalog", metavar="FILE", help="Source catalog file")
    apply_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the per-package plan without changing anything",
    )
    source_actions._choices_actions = [
        action for action in source_actions._choices_actions if action.dest != "apply"
    ]
    restore_sources = source_actions.add_parser(
        "restore",
        help="Return to the request saved before the first active overlay",
        description=(
            "Replay the request saved before the first active overlay"
            " and clear the restore point. Refuses when no restore point"
            " exists."
        ),
    )
    restore_sources.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the restore request without changing anything",
    )
    for parser in (
        pypi_sources,
        main_sources,
        overlay_sources,
        apply_parser,
        restore_sources,
    ):
        parser.add_argument(
            "--allow-in-place",
            action="store_true",
            help="Confirm this plain virtual environment is not owned by a deployment project",
        )
    capture_sources = source_actions.add_parser(
        "capture",
        help="Write a source catalog reproducing the current tool request",
        description=(
            "Write an overlay catalog with one entry per explicit request,"
            " pinned to the installed commits for Git sources. Edit the lines"
            " under test and hand the file to testers."
        ),
    )
    capture_sources.add_argument(
        "--output",
        metavar="PATH",
        help="Catalog path (default: sources-overlay.yaml beside the MEDRE config)",
    )
    switch_sources = source_actions.add_parser(
        "switch", help="Switch installed core or adapter sources through uv"
    )
    switch_sources.add_argument(
        "packages",
        nargs="*",
        help="core, adapter aliases or installed distribution names, optionally with extras",
    )
    switch_sources.add_argument(
        "--all",
        dest="all_packages",
        action="store_true",
        help="Select core and installed first-party adapters; retain community packages",
    )
    source_choice = switch_sources.add_mutually_exclusive_group(required=True)
    source_choice.add_argument(
        "--from",
        dest="source_kind",
        choices=("index", "pypi", "git", "local"),
        help="Index (PyPI by default), Git or local checkout; pypi is an alias for index",
    )
    source_choice.add_argument(
        "--requirement",
        help="Explicit named Python requirement, including ranges or direct URLs",
    )
    switch_sources.add_argument("--version", help="Exact index version for one package")
    switch_sources.add_argument(
        "--git-url", help="Fork or community Git repository URL"
    )
    switch_sources.add_argument(
        "--ref",
        help="Git branch, tag or full commit; default main for built-in repositories, remote HEAD for custom URLs",
    )
    switch_sources.add_argument("--path", help="Local project directory")
    switch_sources.add_argument(
        "--allow-refresh",
        action="store_true",
        help="Explicitly allow uv to refresh unselected moving Git/local sources",
    )
    switch_sources.add_argument(
        "--editable",
        action="store_true",
        help="Use the local checkout directly instead of installing a snapshot",
    )
    switch_sources.add_argument(
        "--sources", metavar="PATH", help="Source catalog used to resolve aliases"
    )
    switch_sources.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the complete request without changing packages or catalogs",
    )


def _print_source_state(summary: dict[str, object]) -> None:
    """Name the current source state in one line, with the way back."""
    if summary.get("record_error"):
        print(f"Source record unavailable: {summary['record_error']}", file=sys.stderr)
    state = str(summary.get("state", "custom"))
    if state == "overlay":
        detail = ""
        stale = summary.get("stale")
        if stale is True:
            detail = "changed since apply; "
        if summary.get("pending"):
            detail = "apply not completed; " + detail
        catalog = summary.get("catalog")
        recorded = summary.get("recorded")
        if catalog or recorded:
            detail += f"recorded from {catalog or '(unknown file)'} at {recorded or '(unknown time)'}"
        suffix = f" ({detail})" if detail else ""
        print(
            f"State: overlay{suffix}; return with "
            f"'{summary.get('restore_command', 'medre sources restore')}'"
        )
        return
    label = {
        "releases": "releases (index releases for core and first-party adapters)",
        "main": "main (first-party adapters track their main branches)",
    }.get(state, "custom (mixed or non-default sources)")
    if summary.get("pending"):
        label += " (previous switch not completed; retry or inspect the original installer request)"
    consent = " --allow-in-place" if summary.get("install") == "venv" else ""
    print(
        f"State: {label}; switch with 'medre sources pypi{consent}' or 'medre sources main{consent}'"
    )


def _source_mutation_supported() -> bool:
    return sys.platform != "win32"


def _switch_source_state(args: argparse.Namespace) -> None:
    """Keep ownership discovery, planning, installation and journaling together."""
    from medre.source_overlay import source_state_lock
    from medre.tool_management import install_kind

    kind = install_kind()
    has_receipt = (Path(sys.prefix) / "uv-receipt.toml").is_file()
    mutate = (
        args.source_action != "capture"
        and not args.dry_run
        and _source_mutation_supported()
        and (
            has_receipt
            or kind not in {"system", "checkout", "uv project", "venv"}
            or (kind == "venv" and args.allow_in_place)
        )
    )
    with source_state_lock() if mutate else nullcontext() as descriptors:
        _run_source_state(args, lock_fds=descriptors or ())


def _print_leftovers(leftovers: list[tuple[str, str]]) -> None:
    for name, source in leftovers:
        print(
            f"Leftover: {name} is still installed from the overlay source {source}; it is no longer requested."
        )
    if leftovers:
        print(
            "The installer retained the overlay artifact. Inspect the remaining requirements and manage the package with the original installer if needed."
        )


def _run_source_state(
    args: argparse.Namespace, *, lock_fds: tuple[int, ...] = ()
) -> None:
    """Run the state commands within the source-state ownership boundary."""
    from medre.source_overlay import (
        PackageBackend,
        capture_catalog,
        capture_requirements,
        completed_overlay_record,
        overlay_leftovers,
        peek_overlay_state,
        plan_overlay_apply,
        plan_overlay_restore,
        plan_state_switch,
        save_overlay_state,
        venv_backend,
    )
    from medre.tool_management import install_kind

    # Capture reads the request and installed metadata only; it needs no
    # installer and no uv, on any supported installation.
    if args.source_action == "capture":
        requirements, capture_notes = capture_requirements()
        for note in capture_notes:
            print(note)
        target, document = capture_catalog(
            requirements, Path(args.output) if args.output else None
        )
        entries = document["adapters"]
        assert isinstance(entries, dict)
        print(f"Wrote {target} ({len(entries)} adapter entries plus core).")
        print("Edit the packages under test, then hand the file over:")
        print("  medre sources overlay FILE    # undo with 'medre sources restore'")
        return

    # The owned uv tool receipt is authoritative; only a non-tool interpreter
    # falls back to the in-place driver or the refusal below.
    try:
        installation: PackageBackend = ToolInstallation.inspect()
        kind = "uv tool"
    except NotToolInstallation:
        kind = install_kind()
        if kind in {"pipx", "venv"}:
            if kind == "venv" and not args.allow_in_place:
                raise ToolManagementError(
                    "Cannot establish ownership of this plain virtual environment. "
                    "If it is not managed by a deployment project, repeat with --allow-in-place. "
                    "No packages changed."
                ) from None
            installation = venv_backend(kind)
        else:
            guidance = (
                "Detected a deployment project or developer checkout; "
                "deployment locks and source checkouts are never edited by "
                "these commands."
                if kind in {"uv project", "checkout"}
                else "MEDRE is running on the system interpreter."
            )
            raise ToolManagementError(
                f"This MEDRE runs from a {kind} environment. {guidance} "
                "Create a virtual environment or use 'uv tool install' to "
                "manage package sources with 'medre sources pypi', 'main', "
                "'overlay' and 'restore'. No packages changed."
            ) from None

    if args.source_action in {"overlay", "apply"}:
        path = Path(args.catalog)
        catalog = load_source_catalog(path, defaults={})
        plan = plan_overlay_apply(
            installation, catalog, catalog_path=str(path), install=kind
        )
    elif args.source_action == "restore":
        plan = plan_overlay_restore(installation)
    else:
        plan = plan_state_switch(
            installation,
            target=args.source_action,
            drop_requirements=args.drop_requirement,
        )
    print(f"Tool environment: {installation.prefix}")
    for note in getattr(installation, "notes", ()):
        print(note)
    for change in plan.changes:
        print(f"{change.package}: {change.label}")
        print(f"  current: {change.current}")
        print(f"  result:  {change.result}")
    for note in plan.notes:
        print(note)
    if not plan.command:
        if plan.state is not None and not args.dry_run:
            if not _source_mutation_supported():
                raise ToolManagementError(
                    "Windows source-state changes are unsupported; no record was changed."
                )
            # Only a verified matching replay can complete a pending record.
            save_overlay_state(completed_overlay_record(plan.state))
        print("No packages changed.")
        record = plan.state if plan.state is not None else peek_overlay_state()
        if record is not None:
            _print_leftovers(overlay_leftovers(record, installation.requirements()))
        return
    from .command_display import _command_example

    preview = [redact_source(value) for value in plan.command]
    redacted = preview != list(plan.command)
    if redacted:
        print(
            "Source URLs are redacted; this preview is not a copyable command.",
            flush=True,
        )
    if not _source_mutation_supported():
        print(
            "Plan only: running this installer request directly does not save or complete a MEDRE restore point.",
            flush=True,
        )
    print(_command_example(*preview), flush=True)
    if kind != "uv tool":
        print(
            "In-place validation and installation run outside the current project, using uv's user and system configuration."
        )
    if args.dry_run:
        return
    if not _source_mutation_supported():
        raise ToolManagementError(
            "Windows source-state changes are unsupported because the running executable may be locked. "
            "No packages changed. Save the original installer request and manage packages directly after medre.exe exits; "
            "a direct installer command does not implement the MEDRE restore workflow."
        )
    print(
        "Stop running bridges before changing packages; restart them after this command completes.",
        flush=True,
    )
    # Resolve outside the current project while using the caller's uv index
    # settings. Hold both source-state locks through validation and install.
    with tempfile.TemporaryDirectory(prefix="medre-sources-") as workdir:
        directory = Path(workdir).resolve()
        if any(
            (parent / name).exists()
            for parent in directory.parents
            for name in ("uv.toml", "pyproject.toml")
        ):
            raise ToolManagementError(
                "Cannot isolate uv from project configuration; select a project-free temporary directory."
            )
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"UV_WORKING_DIR", "UV_PROJECT", "UV_PROJECT_ENVIRONMENT"}
        }
        probe = subprocess.run(
            [*plan.preflight, "--quiet"],
            check=False,
            cwd=directory,
            env=env,
            pass_fds=lock_fds,
        )
        if probe.returncode:
            print(
                "Source switch preflight failed. No packages or source-state record changed.",
                file=sys.stderr,
            )
            if args.source_action in {"main", "pypi"}:
                print(
                    "Check the retained explicit requests above. If a dependency pin is obsolete, "
                    "repeat with --drop-requirement DIST to let the remaining requests resolve it.",
                    file=sys.stderr,
                )
            raise SystemExit(probe.returncode if probe.returncode > 0 else 1)
        # The pending restore point and both locks survive the installer.
        if plan.pre_state is not None:
            save_overlay_state(plan.pre_state)
        result = subprocess.run(
            list(plan.command), check=False, cwd=directory, env=env, pass_fds=lock_fds
        )
    if result.returncode:
        if plan.pre_state is not None:
            if plan.pre_state.get("restore"):
                print(
                    "The overlay record marks an unfinished operation; "
                    "'medre sources restore' replays the saved request.",
                    file=sys.stderr,
                )
            else:
                print(
                    "The source-state record marks an unfinished switch; retry the switch or manage the original installer request directly.",
                    file=sys.stderr,
                )
        raise SystemExit(result.returncode if result.returncode > 0 else 1)
    assert plan.state is not None  # every executed replay records its request
    completed = completed_overlay_record(plan.state)
    try:
        save_overlay_state(completed)
    except ToolManagementError as exc:
        raise ToolManagementError(f"Packages changed; {exc}") from None
    leftovers = overlay_leftovers(completed, None)
    if leftovers:
        _print_leftovers(leftovers)
    elif args.source_action == "restore":
        print(
            "Restore complete. The overlay is no longer active; run "
            "'medre sources show' to inspect sources."
        )
    elif args.source_action in {"overlay", "apply"}:
        print(
            "Overlay applied. The previous request is saved; run "
            "'medre sources restore' to return to it."
        )
    elif plan.clear_state:
        print(
            "Switch complete. The overlay is no longer active; run "
            "'medre sources show' to inspect the new state."
        )
    else:
        print("Switch complete. Run 'medre sources show' to inspect the new state.")
    if kind in {"pipx", "venv"}:
        guidance = (
            (
                "Run 'medre sources restore"
                + (" --allow-in-place" if kind == "venv" else "")
                + "' to replay the saved request."
            )
            if plan.state.get("restore")
            else "Use the original installer request if you need to return to it."
        )
        print(
            f"Changed environment: {installation.prefix}. The original "
            f"installer's own record was not updated. {guidance}"
        )


# ---------------------------------------------------------------------------
# Install source lockfile: recorded resolutions and mode transitions
# ---------------------------------------------------------------------------


def _catalog_sources(args: argparse.Namespace) -> dict[str, str]:
    """Load the adapter source catalog an install command resolves through."""
    return load_sources(Path(args.sources) if args.sources else None)


def _environment_of(installation: object) -> Path:
    """The tool environment whose policy and receipt a command operates on."""
    return Path(installation.prefix)


def _install_intent(args: argparse.Namespace, sources: dict[str, str]) -> tuple[str, str]:
    """Distribution name and exact requirement an install selection resolves to.

    A ``--pin`` ref resolves to a full commit first: the uv request must carry
    the exact revision, not a tag or branch that could move.
    """
    from medre.package_sources import git_source, pinned_requirement

    name, requirement = selected_source(args.packages[0], sources)
    if getattr(args, "pin", None) is not None:
        parsed = git_source(requirement)
        if parsed is not None:
            repository = parsed[0][4:]
        else:
            # The catalog request is an index name; a pin enforces the
            # first-party repository at the resolved commit.
            defaults = {
                package_name(raw): raw for raw in GIT_SOURCES.values()
            }
            default = defaults.get(name)
            if default is None:
                raise ToolManagementError(
                    f"Only Git sources can be pinned; {name} resolves to an "
                    "index or local source."
                )
            repository = default.split(" @ git+", 1)[1].rsplit("@", 1)[0]
        sha = install_lock.resolve_ref(repository, args.pin)
        requirement = pinned_requirement(name, requirement, ref=sha)
    return name, requirement


def _selected_adapters(
    selections: list[str], catalog: object
) -> tuple[str, ...]:
    from medre.self_upgrade import selected_adapters

    return selected_adapters(selections, catalog)


def _refuse_pinned_install(
    selections: list[str],
    sources: dict[str, str],
    records: dict[str, install_lock.InstallSource],
) -> None:
    """Installing the catalog source never silently moves a pinned revision."""
    if not records:
        return
    for selection in selections:
        name, _ = selected_source(selection, sources)
        record = records.get(name)
        if record is not None and record.mode == install_lock.PINNED:
            raise ToolManagementError(
                f"{name} is pinned at {record.ref}; installing the catalog source would "
                f"silently move it. Reinstall that revision with 'medre adapters install "
                f"{selection} --pin {record.ref}', choose another with --pin REF, or unpin "
                "it first. No packages changed."
            )


def _refuse_pinned_updates(
    selections: list[str],
    catalog: object,
    records: dict[str, install_lock.InstallSource],
) -> None:
    """A scoped update never silently advances a pinned source."""
    if not records:
        return
    for name in _selected_adapters(selections, catalog):
        record = records.get(name)
        if record is not None and record.mode == install_lock.PINNED:
            raise ToolManagementError(
                f"{name} is pinned at {record.ref}; move it with 'medre adapters update "
                f"{name} --to REF' or unpin it first. No packages changed."
            )


def _refuse_moving_pins(
    records: dict[str, install_lock.InstallSource], installation: object
) -> None:
    """A bulk update may not silently advance a pin that is not yet enforced.

    MEDRE writes every pin into the uv request as a full commit, so an
    enforced pin cannot move. A policy recorded as a moving ref — a
    hand-edited file — blocks the bulk update until the request carries the
    exact commit. A stale record for a removed distribution, or one whose
    installed source is no longer Git, blocks nothing.
    """
    if not records:
        return
    requested = {package_name(raw): raw for raw in installation.requirements()}
    artifacts = install_lock.installed_sources(
        set(requested) & set(records), prefix=_environment_of(installation)
    )
    for name, record in sorted(records.items()):
        artifact = artifacts.get(name)
        if (
            artifact is None
            or record.mode != install_lock.PINNED
            or artifact.ref != record.ref
            or install_lock.is_immutable_ref(record.ref)
        ):
            continue
        raise ToolManagementError(
            f"{name} is pinned at {record.ref}, but the uv request still resolves "
            "that moving ref and a bulk update would re-resolve it. Enforce the pin "
            f"with 'medre adapters pin {name} --to {record.ref}', unpin it, or update "
            "packages individually. No packages changed."
        )


def _refuse_pinned_sync(
    args: argparse.Namespace,
    catalog: object,
    records: dict[str, install_lock.InstallSource],
) -> None:
    """--sync-sources applies catalog requirements over pinned revisions."""
    if not records or not getattr(args, "sync_sources", False):
        return
    if args.packages:
        targets = set(_selected_adapters(args.packages, catalog))
    elif catalog is not None:
        targets = {package_name(raw) for raw in catalog.adapters.values()}
    else:
        return
    pinned = {
        name for name, record in records.items() if record.mode == install_lock.PINNED
    }
    for name in sorted(targets & pinned):
        raise ToolManagementError(
            f"{name} is pinned at {records[name].ref}; --sync-sources would apply the "
            "catalog source over it. Unpin it first, or set an explicit revision with "
            f"'medre adapters update {name} --to REF'. No packages changed."
        )


def _print_pinned_notes(
    records: dict[str, install_lock.InstallSource], installation: object
) -> None:
    """Name the pinned sources a bulk update leaves untouched."""
    requested = {package_name(raw) for raw in installation.requirements()}
    pinned = [
        f"{name} @ {install_lock.short_commit(record.ref) or record.ref}"
        if record.ref
        else name
        for name, record in sorted(records.items())
        if record.mode == install_lock.PINNED and name in requested
    ]
    if pinned:
        print(
            "Pinned install sources are not advanced: "
            + ", ".join(pinned)
            + "; move one explicitly with 'medre adapters update NAME --to REF'."
        )


def _pin_command(
    args: argparse.Namespace,
    installation: ToolInstallation,
    records: dict[str, install_lock.InstallSource],
    catalog: object,
) -> tuple[str, str, list[str]]:
    """Build the request that enforces a pin: the exact commit, not a moving ref.

    ``pin NAME`` enforces the commit currently installed; ``pin NAME --to REF``
    resolves REF once — a full SHA passes through, a tag resolves to its peeled
    commit — and installs exactly that.
    """
    from medre.package_sources import git_source, pinned_requirement

    name = _selected_adapters(args.packages, catalog)[0]
    record = records.get(name)
    if args.action == "update" and (record is None or record.mode != install_lock.PINNED):
        raise ToolManagementError(
            f"{name} is not pinned; 'medre adapters update {args.packages[0]} --to REF' "
            "moves a pinned source. Tracked sources advance with a plain update."
        )
    if args.to is None and record is not None and record.mode == install_lock.PINNED:
        raise ToolManagementError(
            f"{name} is already pinned at {record.ref}; move it with "
            f"'medre adapters pin {args.packages[0]} --to REF'."
        )
    requirements = installation.requirements()
    requested = {package_name(raw): raw for raw in requirements}
    current = requested.get(name)
    if current is None:
        raise ToolManagementError(
            f"{name} is not installed; install it first with "
            f"'medre adapters install {args.packages[0]}' or --pin REF."
        )
    parsed = git_source(current)
    if parsed is None:
        raise ToolManagementError(
            f"Only Git sources can be pinned; {name} is installed from an index or local source."
        )
    if args.to is not None:
        enforced = install_lock.resolve_ref(parsed[0][4:], args.to)
    else:
        artifact = install_lock.installed_sources(
            [name], prefix=_environment_of(installation)
        ).get(name)
        if artifact is None or not install_lock.is_immutable_ref(artifact.resolved):
            raise ToolManagementError(
                f"Cannot determine the installed commit for {name}; pin an explicit "
                f"revision with 'medre adapters pin {args.packages[0]} --to REF'."
            )
        enforced = artifact.resolved
    desired = {**requested, name: pinned_requirement(name, current, ref=enforced)}
    command = installation.install_request(list(desired.values()), reinstall=[name])
    return name, enforced, command


def _unpin_command(
    args: argparse.Namespace,
    installation: ToolInstallation,
    records: dict[str, install_lock.InstallSource],
    catalog: object,
) -> tuple[str, list[str]]:
    """Restore the tracked request: unpinning rewrites the uv request too.

    A pinned source's request carries a full commit, so returning to tracking
    reinstalls the recorded repository's default branch; the next update
    advances it from there. Installed extras are retained.
    """
    from medre.self_upgrade import _retain_extras

    name = _selected_adapters(args.packages, catalog)[0]
    record = records.get(name)
    if record is None or record.mode != install_lock.PINNED:
        raise ToolManagementError(f"{name} is not pinned.")
    requested = {package_name(raw): raw for raw in installation.requirements()}
    current = requested.get(name)
    tracked = f"{name} @ git+{record.url}@main"
    if current is not None:
        tracked = _retain_extras(tracked, current)
    desired = {**requested, name: tracked}
    command = installation.install_request(list(desired.values()), reinstall=[name])
    return name, command


def _record_results(args: argparse.Namespace, installation: object, catalog: object) -> None:
    """Reconcile the policy with what the completed operation resolved."""
    try:
        if args.command == "adapters" and args.action == "install":
            _record_target(args, installation, pinned=getattr(args, "pin", None) is not None)
        elif args.command == "adapters" and args.action == "pin":
            _record_target(args, installation, pinned=True)
        elif args.command == "adapters" and args.action == "unpin":
            _record_target(args, installation, pinned=False)
        elif args.command == "adapters" and args.action == "remove":
            _record_remove(args, installation)
        elif args.command in ("upgrade", "update") or (
            args.command == "adapters"
            and args.action in ("upgrade", "update", "reset")
        ):
            _record_reconcile(args, installation, catalog)
    except ToolManagementError as exc:
        raise ToolManagementError(f"Packages changed; {exc}") from None


def _record_target(args: argparse.Namespace, installation: object, *, pinned: bool) -> None:
    """Record what the completed install, pin, or unpin resolved."""
    if args.action in ("pin", "unpin"):
        catalog = load_source_catalog(Path(args.sources) if args.sources else None)
        name = _selected_adapters(args.packages, catalog)[0]
    else:
        name, _ = _install_intent(args, _catalog_sources(args))
    artifacts = install_lock.installed_sources(
        [name], prefix=_environment_of(installation)
    )
    artifact = artifacts.get(name)
    if artifact is None:
        return  # index and local sources have no Git revision to record
    if pinned and artifact.resolved != artifact.ref:
        print(
            f"WARNING: {name} installed {install_lock.short_commit(artifact.resolved)} "
            f"instead of the requested pin {install_lock.short_commit(artifact.ref)}; "
            "'medre sources show' reports the policy as stale.",
            file=sys.stderr,
        )
    with install_lock.policy_lock():
        records = install_lock.load_install_sources(
            environment=_environment_of(installation)
        )
        records = install_lock.record_installed(
            records,
            name,
            mode=install_lock.PINNED if pinned else install_lock.TRACK,
            url=artifact.url,
            ref=artifact.ref,
            resolved=artifact.resolved,
        )
        install_lock.save_install_sources(
            records, environment=_environment_of(installation)
        )


def _record_remove(args: argparse.Namespace, installation: object) -> None:
    with install_lock.policy_lock():
        records = install_lock.load_install_sources(
            environment=_environment_of(installation)
        )
        if not records:
            return
        requested = {package_name(raw) for raw in installation.requirements()}
        sources = _catalog_sources(args)
        for selection in args.packages:
            if re.fullmatch(_NAME, selection) and package_name(selection) in requested:
                name = package_name(selection)
            else:
                name = selected_source(selection, sources)[0]
            records = install_lock.remove_install_source(records, name)
        install_lock.save_install_sources(
            records, environment=_environment_of(installation)
        )


def _record_reconcile(args: argparse.Namespace, installation: object, catalog: object) -> None:
    """Reconcile the policy with the evidence for every Git-sourced target.

    The receipt and installed metadata are what actually ran. Records whose
    resolved commit still matches the evidence stay untouched; a changed
    resolution refreshes the record's evidence without rewriting its intent,
    so a contradiction stays visible in 'medre sources show'.
    """
    if getattr(args, "core_only", False):
        return  # core has no install source policy; adapters did not change
    requested = {package_name(raw): raw for raw in installation.requirements()}
    selections = tuple(args.packages)
    if selections:
        if catalog is None:
            catalog = load_source_catalog(Path(args.sources) if args.sources else None)
        targets = list(_selected_adapters(selections, catalog))
    else:
        targets = [name for name in requested if name != "medre"]
    artifacts = install_lock.installed_sources(
        targets, prefix=_environment_of(installation)
    )
    if not artifacts:
        return
    with install_lock.policy_lock():
        records = install_lock.load_install_sources(
            environment=_environment_of(installation)
        )
        changed = False
        for name, artifact in artifacts.items():
            previous = records.get(name)
            if previous is not None and previous.resolved == artifact.resolved:
                continue  # the environment still agrees with the record
            ref = artifact.ref
            if (
                previous is not None
                and previous.mode == install_lock.PINNED
                and previous.ref != artifact.ref
                and not install_lock.is_immutable_ref(artifact.ref)
            ):
                # Moving evidence cannot redefine a pin; the contradiction
                # stays visible instead of being rewritten away.
                ref = previous.ref
            records = install_lock.record_installed(
                records,
                name,
                mode=previous.mode if previous is not None else install_lock.TRACK,
                url=artifact.url,
                ref=ref,
                resolved=artifact.resolved,
            )
            changed = True
        if changed:
            install_lock.save_install_sources(
                records, environment=_environment_of(installation)
            )


def _print_install_policy(policy: dict[str, object]) -> None:
    """Print the recorded install policy next to what the environment ran."""
    if policy.get("status") != "recorded":
        return
    sources = policy.get("sources") or {}
    if not sources:
        return
    print(f"Install policy: {len(sources)} recorded")
    for name, row in sources.items():
        resolved = install_lock.short_commit(row["resolved"]) or "unknown"
        ref = row["ref"] or "(default branch)"
        agreement = {
            "match": "matches the qualified revision",
            "different": "differs from the qualified revision",
        }.get(row["manifest_match"], "manifest agreement unknown")
        print(
            f"  {name}: {row['mode']} @ {ref} -> {resolved}"
            f" ({row['state']}; {agreement})"
        )
    stale = [name for name, row in sources.items() if row["state"] == "stale"]
    if stale:
        print(
            "  " + ", ".join(stale) + " disagree with the recorded policy; "
            "the uv receipt and installed metadata are authoritative."
        )


def _manage_installation(args: argparse.Namespace) -> None:
    """Render source choices or execute a verified uv operation."""
    try:
        if args.command == "init":
            target = Path(args.sources) if args.sources else sources_path()
            try:
                target, created = initialize_sources(target)
            except OSError:
                raise ToolManagementError(
                    f"Cannot create source catalog at {target}; check the parent directory path and permissions."
                ) from None
            print(f"{'Created' if created else 'Kept existing catalog:'} {target}")
            print("Edit adapter sources here, then run 'medre adapters install ALIAS'.")
            print("Run 'medre upgrade' to update core and installed adapters.")
            print("Use --sync-sources to apply deliberate catalog changes.")
            return
        switching = args.command == "sources"
        if switching and args.source_action in {
            "pypi",
            "main",
            "overlay",
            "apply",
            "restore",
            "capture",
        }:
            _switch_source_state(args)
            return
        if switching:
            from medre.package_sources import source_inventory

            catalog = load_source_catalog(Path(args.sources) if args.sources else None)
            if args.source_action == "show":
                import json

                from medre.source_overlay import (
                    display_requirements,
                    overlay_summary,
                )

                report = source_inventory(catalog)
                report["overlay"] = overlay_summary(display_requirements())
                if args.json:
                    print(json.dumps(report, indent=2))
                else:
                    _print_source_state(report["overlay"])
                    for name, source in report["overlay"].get("leftovers") or []:
                        print(
                            f"Leftover: {name} is still installed from the "
                            f"overlay source {source}; it is no longer requested."
                        )
                    print(
                        "Configured catalog choices and actual installed sources are separate."
                    )
                    for row in report["packages"]:
                        version = row["installed_version"]
                        if version is None:
                            version = (
                                "installation unknown"
                                if row.get("provenance_error")
                                else "not installed"
                            )
                        print(f"{row['package']}: {version}")
                        print(
                            f"  configured: {'; '.join(row['configured']) or '(none)'}"
                        )
                        print(
                            f"  requested: {row['requested'] or '(no managed receipt)'}"
                        )
                        full_url = (row.get("source") or {}).get("url")
                        if args.full and full_url:
                            commit = (row.get("source") or {}).get("commit")
                            editable = (
                                " (editable)"
                                if (row.get("source") or {}).get("editable")
                                else ""
                            )
                            revision = f" @ {commit}" if commit else ""
                            print(f"  installed source: {full_url}{revision}{editable}")
                        elif row.get("source_label"):
                            print(f"  installed source: {row['source_label']}")
                        if row.get("provenance_error"):
                            print(f"  {row['provenance_error']}")
                    if report["receipt_error"]:
                        print(report["receipt_error"])
                    if report["provider_error"]:
                        print(report["provider_error"])
                    _print_install_policy(report["install_policy"])
                return
        upgrading = args.command in ("upgrade", "update") or (
            args.command == "adapters" and args.action in ("upgrade", "update")
        )
        resetting = args.command == "adapters" and args.action == "reset"
        if args.command == "adapters" and not (upgrading or resetting):
            if args.action == "sources":
                import yaml

                catalog = load_source_catalog(
                    Path(args.sources) if args.sources else None
                )
                adapters = {
                    alias: redact_source(raw) for alias, raw in catalog.adapters.items()
                }
                document: dict[str, object] = {"adapters": adapters}
                redacted = adapters != catalog.adapters
                if catalog.core is not None:
                    document["core"] = redact_source(catalog.core)
                    redacted |= document["core"] != catalog.core
                if redacted:
                    print(
                        "# Source URLs are redacted; edit the original catalog instead."
                    )
                print(
                    f"# Package sources; override in {args.sources or sources_path()}"
                )
                print(yaml.safe_dump(document, sort_keys=False), end="")
                return
            sources = load_sources(Path(args.sources) if args.sources else None)
        installation = ToolInstallation.inspect()
        if switching:
            from medre.package_sources import plan_source_switch

            plan = plan_source_switch(
                installation,
                catalog,
                tuple(args.packages),
                all_packages=args.all_packages,
                allow_refresh=args.allow_refresh,
                source=args.source_kind,
                version=args.version,
                git_url=args.git_url,
                ref=args.ref,
                path=args.path,
                editable=args.editable,
                requirement=args.requirement,
            )
            print(f"Tool environment: {installation.prefix}")
            for note in plan.notes:
                print(note)
            command = list(plan.command)
        elif resetting:
            from medre.self_upgrade import plan_adapter_reset

            plan = plan_adapter_reset(
                installation,
                selections=tuple(args.packages),
                include_core=args.include_core,
                pinned=install_lock.load_install_sources(
                    environment=_environment_of(installation)
                ),
            )
            print(f"Tool environment: {installation.prefix}")
            for note in plan.notes:
                print(note)
            if not plan.command:
                return
            print("Reset package sources: " + ", ".join(plan.packages))
            command = list(plan.command)
        elif upgrading:
            records = install_lock.load_install_sources(
                environment=_environment_of(installation)
            )
            upgrade_catalog = (
                load_source_catalog(Path(args.sources) if args.sources else None)
                if args.packages or args.sync_sources or getattr(args, "to", None)
                else None
            )
            if getattr(args, "to", None) is not None:
                name, enforced, command = _pin_command(
                    args, installation, records, upgrade_catalog
                )
                print(f"Tool environment: {installation.prefix}")
                print(f"Update: {name} @ {install_lock.short_commit(enforced)} (stays pinned)")
            else:
                from medre.self_upgrade import plan_upgrade

                if args.packages:
                    _refuse_pinned_updates(args.packages, upgrade_catalog, records)
                elif not getattr(args, "core_only", False):
                    _refuse_moving_pins(records, installation)
                if args.sync_sources:
                    _refuse_pinned_sync(args, upgrade_catalog, records)
                plan = plan_upgrade(
                    installation,
                    selections=tuple(args.packages),
                    core_only=getattr(args, "core_only", False),
                    adapters_only=args.command == "adapters"
                    or getattr(args, "adapters_only", False),
                    catalog=upgrade_catalog,
                    sync_sources=args.sync_sources,
                )
                print(f"Tool environment: {installation.prefix}")
                for note in plan.notes:
                    print(note)
                if not plan.command:
                    return
                print("Update: " + ", ".join(plan.packages))
                if not args.packages and not getattr(args, "core_only", False):
                    _print_pinned_notes(records, installation)
                command = list(plan.command)
        else:
            records = install_lock.load_install_sources(
                environment=_environment_of(installation)
            )
            pin_catalog = load_source_catalog(
                Path(args.sources) if args.sources else None
            )
            if args.action == "pin":
                name, enforced, command = _pin_command(
                    args, installation, records, pin_catalog
                )
                print(f"Pin: {name} @ {install_lock.short_commit(enforced)}")
            elif args.action == "unpin":
                name, command = _unpin_command(args, installation, records, pin_catalog)
                print(f"Unpin: {name}; reinstalls its tracked source")
            elif args.action == "install":
                overrides = None
                if args.pin is not None:
                    name, requirement = _install_intent(args, sources)
                    overrides = {name: requirement}
                else:
                    _refuse_pinned_install(args.packages, sources, records)
                command = installation.change_adapters(
                    args.packages, sources, remove=False, overrides=overrides
                )
            else:
                command = installation.change_adapters(
                    args.packages, sources, remove=True
                )
        from .command_display import _command_example

        if not (upgrading or resetting or switching):
            print(f"Tool environment: {installation.prefix}")
        preview = [redact_source(value) for value in command]
        redacted = preview != command
        if redacted:
            print(
                "Source URLs are redacted; this preview is not a copyable command.",
                flush=True,
            )
        print(_command_example(*preview), flush=True)
        if args.dry_run:
            return
        if sys.platform == "win32":
            message = (
                "No packages changed. Manage this request with uv directly after "
                "medre.exe exits; the preview contains redacted source URLs."
                if redacted
                else "No packages changed. Run the command above after medre.exe exits; Windows can lock its running executable."
            )
            print(message, file=sys.stderr)
            raise SystemExit(2)
        print(
            "Stop running bridges before changing packages; restart them after this command completes.",
            flush=True,
        )
        result = subprocess.run(command, check=False)
        if result.returncode:
            if resetting and not args.include_core:
                retry = _command_example(
                    "medre", "adapters", "reset", *args.packages, "--include-core"
                )
                print(
                    "Adapter reset retained the saved core source. If uv cannot fetch "
                    "a retired core ref, explicitly restore core to main with "
                    f"'{retry}'. Preview it first with --dry-run.",
                    file=sys.stderr,
                )
            raise SystemExit(result.returncode if result.returncode > 0 else 1)
        _record_results(args, installation, None)
        print(
            f"{'Upgrade' if upgrading else 'Installation'} complete. Run 'medre adapters' to inspect providers, then 'medre config check --config PATH' before restarting your bridge."
        )
    except ToolManagementError as exc:
        print(f"Installation error: {redact_source(str(exc))}", file=sys.stderr)
        raise SystemExit(2) from None
    except OSError:
        print(
            "Installation error: cannot execute uv; check its installation and permissions.",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    except KeyboardInterrupt:
        print(
            "Installation interrupted. Inspect 'uv tool list' before retrying.",
            file=sys.stderr,
        )
        raise SystemExit(130) from None
