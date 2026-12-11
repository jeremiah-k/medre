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
from typing import Any

from medre import install_lock
from medre.tool_management import (
    _NAME,
    GIT_SOURCES,
    NotToolInstallation,
    SourceCatalog,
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


def _preload_reconciliation_modules() -> None:
    """Import modules the post-install publication path needs before uv runs.

    An installer that replaces core swaps site-packages while this process
    keeps executing its pre-install code. A lazy import after a successful
    installer would then load the replacement's modules, which may predate
    this build's symbols, and a completed mutation would crash instead of
    publishing policy. Importing eagerly here binds the modules this process
    will keep using for reconciliation, planning and reporting.
    """
    import medre.package_sources
    import medre.self_upgrade  # noqa: F401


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
    records = (
        install_lock.load_install_sources(environment=installation.prefix)
        if kind == "uv tool"
        else {}
    )
    policy_request = plan.state.get("request") if plan.state is not None else None
    if records:
        install_lock.validate_pins(
            records,
            (
                policy_request
                if isinstance(policy_request, list)
                else installation.requirements()
            ),
            current=installation.requirements(),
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
            _complete_source_state(installation, plan.state, records)
            if args.source_action == "restore":
                print(
                    "Restore complete. The overlay is no longer active; run "
                    "'medre sources show' to inspect sources."
                )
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
        _preload_reconciliation_modules()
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
    completed = _complete_source_state(installation, plan.state, records)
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


def _complete_source_state(
    installation: object,
    state: dict[str, object],
    records: dict[str, install_lock.InstallSource],
) -> dict[str, object]:
    """Publish policy before consuming the pending replay or restore point."""
    from medre.source_overlay import completed_overlay_record, save_overlay_state

    completed = completed_overlay_record(state)
    desired = state.get("request")
    if isinstance(installation, ToolInstallation):
        assert isinstance(desired, list)  # validated by the source-state planner
        _record_results(installation, records, desired=desired, pins={}, explicit=set())
    try:
        save_overlay_state(completed)
    except ToolManagementError as exc:
        raise ToolManagementError(f"Packages changed; {exc}") from None
    return completed


# ---------------------------------------------------------------------------
# Install source lockfile: recorded resolutions and mode transitions
# ---------------------------------------------------------------------------


def _catalog_sources(args: argparse.Namespace) -> dict[str, str]:
    """Load the adapter source catalog an install command resolves through."""
    return load_sources(Path(args.sources) if args.sources else None)


def _environment_of(installation: ToolInstallation) -> Path:
    """The tool environment whose policy and receipt a command operates on."""
    return Path(installation.prefix)


def _install_intent(
    args: argparse.Namespace, sources: dict[str, str]
) -> tuple[str, str]:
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
            defaults = {package_name(raw): raw for raw in GIT_SOURCES.values()}
            default = defaults.get(name)
            if default is None:
                raise ToolManagementError(
                    f"Only Git sources can be pinned; {name} resolves to an "
                    "index or local source."
                )
            repository = default.split(" @ git+", 1)[1].rsplit("@", 1)[0]
        # Validate the source shape before consulting the remote.
        pinned_requirement(name, requirement, ref=args.pin)
        sha = install_lock.resolve_ref(repository, args.pin)
        requirement = pinned_requirement(name, requirement, ref=sha)
    return name, requirement


def _selected_adapters(
    selections: list[str], catalog: SourceCatalog, prefix: Path
) -> tuple[str, ...]:
    from medre.self_upgrade import selected_adapters

    return selected_adapters(selections, catalog, prefix=prefix)


def _print_pinned_notes(
    records: dict[str, install_lock.InstallSource], installation: ToolInstallation
) -> None:
    """Name the pinned sources a bulk update leaves untouched."""
    requested = {package_name(raw) for raw in installation.requested_requirements()}
    pinned = [
        (
            f"{name} @ {install_lock.short_commit(record.ref) or record.ref}"
            if record.ref
            else name
        )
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
    catalog: SourceCatalog,
) -> tuple[str, str, list[str]]:
    """Build the request that enforces a pin: the exact commit, not a moving ref.

    ``pin NAME`` enforces the commit currently installed; ``pin NAME --to REF``
    resolves REF once — a full SHA passes through, a tag resolves to its peeled
    commit — and installs exactly that.
    """
    from medre.package_sources import git_source, pinned_requirement

    name = _selected_adapters(args.packages, catalog, installation.prefix)[0]
    record = records.get(name)
    if args.action in {"update", "upgrade"} and (
        record is None or record.mode != install_lock.PINNED
    ):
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
    if (
        record is not None
        and record.mode == install_lock.PINNED
        and not install_lock.same_repository(parsed[0][4:], record.url)
    ):
        raise ToolManagementError(
            f"{name} is installed from a different repository than its recorded pin. "
            "Restore the pinned repository first; changing where a package is installed "
            "from is not a pin move."
        )
    if args.to is not None:
        # Check the URL before passing it to Git for ref resolution.
        pinned_requirement(name, current, ref=args.to)
        enforced = install_lock.resolve_ref(parsed[0][4:], args.to)
    else:
        artifact = install_lock.installed_sources(
            [name], prefix=_environment_of(installation)
        ).get(name)
        if (
            artifact is None
            or not artifact.consistent
            or not install_lock.is_immutable_ref(artifact.resolved)
        ):
            raise ToolManagementError(
                f"Cannot determine the installed commit for {name}; pin an explicit "
                f"revision with 'medre adapters pin {args.packages[0]} --to REF'."
            )
        assert artifact.resolved is not None
        enforced = artifact.resolved
    desired = {**requested, name: pinned_requirement(name, current, ref=enforced)}
    return name, enforced, list(desired.values())


def _unpin_command(
    args: argparse.Namespace,
    installation: ToolInstallation,
    records: dict[str, install_lock.InstallSource],
    catalog: SourceCatalog,
) -> tuple[str, list[str]]:
    """Restore the tracked ref on the same repository and subdirectory."""
    from medre.package_sources import git_source, pinned_requirement

    name = _selected_adapters(args.packages, catalog, installation.prefix)[0]
    record = records.get(name)
    if record is None or record.mode != install_lock.PINNED:
        raise ToolManagementError(f"{name} is not pinned.")
    requested = {package_name(raw): raw for raw in installation.requirements()}
    current = requested.get(name)
    parsed = git_source(current) if current is not None else None
    if parsed is None or not install_lock.same_repository(parsed[0][4:], record.url):
        raise ToolManagementError(
            f"The request for {name} no longer names its pinned repository. Restore the pin explicitly before unpinning."
        )
    assert current is not None
    requested[name] = pinned_requirement(name, current, ref=record.tracking_ref)
    return name, list(requested.values())


def _pin_record(
    requirement: str, tracking_ref: str | None
) -> install_lock.InstallSource:
    from medre.package_sources import git_source

    parsed = git_source(requirement)
    assert parsed is not None and install_lock.is_immutable_ref(parsed[1])
    return install_lock.InstallSource(
        install_lock.PINNED,
        redact_source(parsed[0][4:]),
        parsed[1],
        tracking_ref=tracking_ref,
    )


def _tracking_ref(
    requirement: str,
    previous: install_lock.InstallSource | None,
    *,
    pin_requirement: str | None = None,
) -> str | None:
    from medre.package_sources import git_source

    parsed = git_source(requirement)
    effective = git_source(pin_requirement) if pin_requirement is not None else parsed
    if (
        previous is not None
        and effective is not None
        and install_lock.same_repository(effective[0], previous.url)
    ):
        if previous.mode == install_lock.PINNED:
            return previous.tracking_ref
        # A retry that completes a partially published pin sees the exact
        # commit in the receipt, but tracking resumes at the revision the
        # previous policy recorded, not at that commit.
        if pin_requirement is not None or (
            parsed is not None and install_lock.is_immutable_ref(parsed[1])
        ):
            return previous.ref
    return "main" if parsed is None else parsed[1]


def _remember_tracking_intent(
    installation: ToolInstallation,
    records: dict[str, install_lock.InstallSource],
    pins: dict[str, install_lock.InstallSource],
) -> dict[str, install_lock.InstallSource]:
    """Retain tracking intent before the first pin replaces the uv request."""
    from medre.package_sources import git_source

    tracked = dict(records)
    for raw in installation.requested_requirements():
        name = package_name(raw)
        if name in pins and name not in records:
            parsed = git_source(raw)
            if parsed is not None and install_lock.same_repository(
                parsed[0], pins[name].url
            ):
                tracked[name] = install_lock.InstallSource(
                    install_lock.TRACK, pins[name].url, pins[name].tracking_ref
                )
    if tracked != records:
        install_lock.save_install_sources(tracked, environment=installation.prefix)
    return tracked


def _record_results(
    installation: ToolInstallation,
    records: dict[str, install_lock.InstallSource],
    *,
    desired: list[str] | None,
    pins: dict[str, install_lock.InstallSource],
    explicit: set[str],
) -> None:
    """Verify the completed request, then replace policy in one publication.

    A failed verification never silently adopts a different pin. The
    installer may already have changed packages; retain previous intent and
    report that fact, rather than promising a rollback uv did not perform.
    """
    from medre.package_sources import git_source
    from medre.self_upgrade import installed_adapters

    prefix = installation.prefix
    try:
        completed = ToolInstallation.from_receipt(prefix)
        try:
            observed = {
                package_name(raw): raw for raw in completed.requested_requirements()
            }
        except ToolManagementError:
            if (
                desired is None
                and installation.has_custom_settings()
                and not any(
                    record.mode == install_lock.PINNED for record in records.values()
                )
            ):
                print(
                    "Install policy not reconciled: cannot read the completed request for this native upgrade with custom uv settings.",
                    file=sys.stderr,
                )
                return
            raise
        expected = (
            {package_name(raw): raw for raw in desired} if desired is not None else None
        )
        if expected is not None and expected.keys() != observed.keys():
            raise ToolManagementError(
                "The completed installer request differs from the planned distributions; previous policy retained."
            )
        missing_pins = {
            name
            for name, record in records.items()
            if record.mode == install_lock.PINNED
            and name not in observed
            and name not in explicit
        }
        if missing_pins:
            before = {
                package_name(raw) for raw in installation.requested_requirements()
            }
            if before & missing_pins:
                raise ToolManagementError(
                    "The completed installer request omitted a pinned adapter; previous policy retained."
                )
        # Existing policy and fresh adapter entry points (not arbitrary SDKs)
        # define the inventory. Never import a provider to learn its name.
        names = (
            set(records) | set(pins) | explicit | set(installed_adapters(prefix=prefix))
        )
        artifacts = install_lock.installed_sources(names, prefix=prefix)
        result = dict(records)
        for name in sorted(names):
            previous = records.get(name)
            pin = pins.get(name)
            if (
                pin is None
                and name not in explicit
                and previous is not None
                and previous.mode == install_lock.PINNED
            ):
                pin = previous
            artifact = artifacts.get(name)
            if pin is not None:
                if name not in observed and name not in explicit:
                    continue  # externally removed; retain the stale policy for inspection
                install_lock.verify_pin(name, pin, artifact)
                if previous != pin:
                    assert artifact is not None
                    result = install_lock.record_installed(
                        result,
                        name,
                        mode=install_lock.PINNED,
                        url=pin.url,
                        ref=pin.ref,
                        resolved=artifact.resolved,
                        tracking_ref=pin.tracking_ref,
                    )
                continue
            raw = observed.get(name)
            parsed = git_source(raw) if raw is not None else None
            if expected is not None and raw is not None:
                expected_git = git_source(expected[name])
                if (parsed is None) != (expected_git is None) or (
                    parsed is not None
                    and expected_git is not None
                    and (
                        not install_lock.same_ref(parsed[1], expected_git[1])
                        or not install_lock.same_repository(parsed[0], expected_git[0])
                    )
                ):
                    raise ToolManagementError(
                        f"The completed source for {name} differs from the planned request; previous policy retained."
                    )
            if parsed is None:
                result.pop(name, None)
                continue
            if artifact is None or not artifact.consistent:
                if name in explicit:
                    raise ToolManagementError(
                        f"Cannot verify the completed source for {name}; previous policy retained."
                    )
                continue
            if (
                previous is not None
                and previous.mode == install_lock.TRACK
                and install_lock.policy_state(previous, artifact) == "current"
            ):
                continue
            result = install_lock.record_installed(
                result,
                name,
                mode=install_lock.TRACK,
                url=parsed[0][4:],
                ref=parsed[1],
                resolved=artifact.resolved,
            )
        if result != records:
            install_lock.save_install_sources(result, environment=prefix)
    except ToolManagementError as exc:
        raise ToolManagementError(f"Packages changed; {exc}") from None


def _print_install_policy(policy: dict[str, Any]) -> None:
    """Print the recorded install policy next to what the environment ran."""
    if policy.get("status") == "unreadable":
        print(
            "Install policy: unreadable; repair it before changing packages.",
            file=sys.stderr,
        )
        return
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
        from medre.source_overlay import source_state_lock

        installation = ToolInstallation.inspect()
        mutate = not args.dry_run and _source_mutation_supported()
        with (
            source_state_lock(installation.prefix) if mutate else nullcontext(())
        ) as lock_fds:
            # Inspect again under the lock; planning must never use a receipt
            # from before another process completed its mutation.
            if mutate:
                fresh = ToolInstallation.inspect()
                if fresh.prefix.resolve() != installation.prefix.resolve():
                    raise ToolManagementError(
                        "Tool environment changed during ownership discovery."
                    )
                installation = fresh
            _execute_tool_operation(
                args,
                installation,
                lock_fds=lock_fds,
                switching=switching,
                upgrading=upgrading,
                resetting=resetting,
                catalog=catalog if switching else None,
                sources=(
                    sources
                    if args.command == "adapters" and not (upgrading or resetting)
                    else None
                ),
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


def _execute_tool_operation(
    args: argparse.Namespace,
    installation: ToolInstallation,
    *,
    lock_fds: tuple[int, ...],
    switching: bool,
    upgrading: bool,
    resetting: bool,
    catalog: SourceCatalog | None,
    sources: dict[str, str] | None,
) -> None:
    from medre.self_upgrade import _verify_scoped_sources

    records = install_lock.load_install_sources(environment=installation.prefix)
    managed_receipt = (installation.prefix / "uv-receipt.toml").is_file()
    desired: list[str] | None = None
    pins: dict[str, install_lock.InstallSource] = {}
    explicit: set[str] = set()
    if switching:
        assert catalog is not None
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
        desired = list(plan.requirements or ())
    elif resetting:
        from medre.self_upgrade import plan_adapter_reset

        plan = plan_adapter_reset(
            installation,
            selections=tuple(args.packages),
            include_core=args.include_core,
            pinned={
                name
                for name, record in records.items()
                if record.mode == install_lock.PINNED
            },
        )
        print(f"Tool environment: {installation.prefix}")
        for note in plan.notes:
            print(note)
        if not plan.command:
            return
        print("Reset package sources: " + ", ".join(plan.packages))
        command = list(plan.command)
        desired = list(plan.requirements or ())
    elif upgrading:
        upgrade_catalog = (
            load_source_catalog(Path(args.sources) if args.sources else None)
            if args.packages or args.sync_sources or getattr(args, "to", None)
            else None
        )
        if getattr(args, "to", None) is not None:
            assert upgrade_catalog is not None
            name, enforced, desired = _pin_command(
                args, installation, records, upgrade_catalog
            )
            # A pinned move replays the whole request, exactly like a scoped
            # update: unselected moving Git or local sources must still be
            # preserved rather than silently refreshed by the installer.
            current = next(
                raw for raw in installation.requirements() if package_name(raw) == name
            )
            pins[name] = _pin_record(
                next(raw for raw in desired if package_name(raw) == name),
                _tracking_ref(current, records.get(name)),
            )
            explicit.add(name)
            _verify_scoped_sources(installation, [name])
            command = installation.install_request(desired, reinstall=[name])
            print(f"Tool environment: {installation.prefix}")
            print(
                f"Update: {name} @ {install_lock.short_commit(enforced)} (stays pinned)"
            )
        else:
            from medre.self_upgrade import plan_upgrade

            if args.packages and upgrade_catalog is not None:
                for name in _selected_adapters(
                    args.packages, upgrade_catalog, installation.prefix
                ):
                    if name in records and records[name].mode == install_lock.PINNED:
                        raise ToolManagementError(
                            f"{name} is pinned; use update --to REF or unpin first."
                        )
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
            desired = list(plan.requirements) if plan.requirements is not None else None
    else:
        pin_catalog = load_source_catalog(Path(args.sources) if args.sources else None)
        if args.action == "pin":
            name, enforced, desired = _pin_command(
                args, installation, records, pin_catalog
            )
            current = next(
                raw for raw in installation.requirements() if package_name(raw) == name
            )
            pins[name] = _pin_record(
                next(raw for raw in desired if package_name(raw) == name),
                _tracking_ref(current, records.get(name)),
            )
            explicit.add(name)
            _verify_scoped_sources(installation, [name])
            command = installation.install_request(desired, reinstall=[name])
            print(f"Pin: {name} @ {install_lock.short_commit(enforced)}")
        elif args.action == "unpin":
            name, desired = _unpin_command(args, installation, records, pin_catalog)
            explicit.add(name)
            _verify_scoped_sources(installation, [name])
            command = installation.install_request(desired, reinstall=[name])
            print(f"Unpin: {name}; reinstalls its tracked source")
        elif args.action == "install":
            assert sources is not None
            overrides = None
            if args.pin is not None:
                name, requirement = _install_intent(args, sources)
                _, selected = selected_source(args.packages[0], sources)
                previous = records.get(name)
                if previous is None:
                    from medre.package_sources import git_source

                    for raw in installation.requested_requirements():
                        if (
                            package_name(raw) == name
                            and (parsed := git_source(raw)) is not None
                            and not install_lock.is_immutable_ref(parsed[1])
                        ):
                            # A branch request without policy already names
                            # the revision this source tracked. An exact
                            # request may instead be an earlier pin attempt,
                            # so tracking falls back to the catalog source.
                            previous = install_lock.InstallSource(
                                install_lock.TRACK, parsed[0], parsed[1]
                            )
                            break
                pins[name] = _pin_record(
                    requirement,
                    _tracking_ref(selected, previous, pin_requirement=requirement),
                )
                _verify_scoped_sources(installation, [name])
                explicit.add(name)
                overrides = {name: requirement}
            else:
                for selection in args.packages:
                    name, _ = selected_source(selection, sources)
                    if name in records and records[name].mode == install_lock.PINNED:
                        raise ToolManagementError(
                            f"{name} is pinned; install with --pin REF or unpin first."
                        )
            desired, reinstall = installation.adapter_request(
                args.packages, sources, overrides=overrides
            )
            explicit.update(reinstall)
            command = installation.install_request(desired, reinstall=reinstall)
        else:
            assert sources is not None
            requested = {package_name(raw) for raw in installation.requirements()}
            remaining = []
            for selection in args.packages:
                name = package_name(selection) if re.fullmatch(_NAME, selection) else ""
                if name not in requested and name not in records:
                    name, _ = selected_source(selection, sources)
                if name in records and name not in requested:
                    explicit.add(name)
                else:
                    remaining.append(selection)
            if not remaining:
                if args.dry_run:
                    print(
                        "The selected packages are already absent; only their install policy would be cleared."
                    )
                    return
                if not _source_mutation_supported():
                    raise ToolManagementError(
                        "Managed install policy changes are unsupported on Windows. No packages changed."
                    )
                install_lock.save_install_sources(
                    {
                        name: record
                        for name, record in records.items()
                        if name not in explicit
                    },
                    environment=installation.prefix,
                )
                print(
                    "The selected packages were already absent. Their install policy was cleared."
                )
                return
            desired, reinstall = installation.adapter_request(
                remaining, sources, remove=True
            )
            explicit.update(
                {package_name(raw) for raw in installation.requirements()}
                - {package_name(raw) for raw in desired}
            )
            command = installation.install_request(desired, reinstall=reinstall)
    if any(record.mode == install_lock.PINNED for record in records.values()):
        current_request = installation.requested_requirements()
        install_lock.validate_pins(
            records,
            desired if desired is not None else current_request,
            explicit=explicit,
            current=current_request,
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
    unsupported_pin = not _source_mutation_supported() and (
        bool(pins) or (args.command == "adapters" and args.action == "unpin")
    )
    if unsupported_pin:
        message = (
            "Managed pin transitions are unsupported on Windows. "
            "Direct uv execution does not update MEDRE install policy. No packages changed."
        )
        if not args.dry_run:
            raise ToolManagementError(message)
        print(message, file=sys.stderr)
    if args.dry_run:
        return
    if not _source_mutation_supported():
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
    if pins:
        records = _remember_tracking_intent(installation, records, pins)
    _preload_reconciliation_modules()
    result = subprocess.run(command, check=False, pass_fds=lock_fds)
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
    if managed_receipt or records:
        _record_results(
            installation, records, desired=desired, pins=pins, explicit=explicit
        )
    print(
        f"{'Upgrade' if upgrading else 'Installation'} complete. Run 'medre adapters' to inspect providers, then 'medre config check --config PATH' before restarting your bridge."
    )
