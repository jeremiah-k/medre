"""Operator-facing package management, separate from runtime configuration."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from medre.tool_management import (
    ToolInstallation,
    ToolManagementError,
    initialize_sources,
    load_source_catalog,
    load_sources,
    redact_source,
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
    overlay_sources = source_actions.add_parser(
        "overlay",
        help="Apply a source catalog file as a restorable test overlay",
        description=(
            "Apply a source catalog to the installed tool: packages the file"
            " names take its requirements (catalog-only distributions are"
            " added), every other explicit package is frozen at its installed"
            " commit, and the previous request is saved so 'medre sources"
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
        help="Return the tool to the request saved before the last overlay",
        description=(
            "Replay the request recorded by the last 'medre sources overlay'"
            " and clear the restore point. Refuses when no restore point"
            " exists."
        ),
    )
    restore_sources.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview the restore request without changing anything",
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
    print(f"State: {label}; switch with 'medre sources pypi' or 'medre sources main'")


def _switch_source_state(args: argparse.Namespace) -> None:
    """Run the state commands: pypi, main, overlay, restore, capture."""
    from medre.source_overlay import (
        PackageBackend,
        capture_catalog,
        capture_requirements,
        overlay_leftovers,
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
    except ToolManagementError:
        kind = install_kind()
        if kind in {"pipx", "venv"}:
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
        if not getattr(args, "catalog", None):
            print(
                "Installation error: the overlay command requires the catalog FILE argument.",
                file=sys.stderr,
            )
            raise SystemExit(2)
        path = Path(args.catalog)
        catalog = load_source_catalog(path, defaults={})
        plan = plan_overlay_apply(
            installation, catalog, catalog_path=str(path), install=kind
        )
    elif args.source_action == "restore":
        plan = plan_overlay_restore(installation)
    else:
        plan = plan_state_switch(installation, target=args.source_action)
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
        if plan.state is not None:
            # An interrupted earlier apply leaves a pending record; the
            # matching replay finalizes it.
            save_overlay_state(plan.state)
        print("No packages changed.")
        return
    from .command_display import _command_example

    preview = [redact_source(value) for value in plan.command]
    redacted = preview != list(plan.command)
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
    if getattr(installation, "validate_with_dry_run", False):
        # In-place installers resolve without a receipt; let uv validate the
        # whole request before touching the environment.
        probe = subprocess.run([*plan.command, "--dry-run"], check=False)
        if probe.returncode:
            raise SystemExit(probe.returncode if probe.returncode > 0 else 1)
    # Write-ahead: the restore point is on disk before the installer runs,
    # so a failed or interrupted install leaves the previous request
    # reachable and the record says the overlay may not have completed.
    if plan.pre_state is not None:
        save_overlay_state(plan.pre_state)
    result = subprocess.run(list(plan.command), check=False)
    if result.returncode:
        if plan.pre_state is not None:
            print(
                "The overlay record marks an unfinished overlay; "
                "'medre sources restore' returns to the saved request.",
                file=sys.stderr,
            )
        raise SystemExit(result.returncode if result.returncode > 0 else 1)
    assert plan.state is not None  # every executed replay records its request
    save_overlay_state(plan.state)
    leftovers = overlay_leftovers(plan.state, None)
    if leftovers:
        for name, source in leftovers:
            print(
                f"Leftover: {name} is still installed from the overlay "
                f"source {source}; it is no longer requested."
            )
        print(
            "A requested package still depends on it and an equal version "
            "kept the request satisfied. Replace it with 'medre sources "
            "pypi' or 'medre sources main', or manage it with uv directly."
        )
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
        print(
            f"Changed environment: {installation.prefix}. The original "
            "installer's own record was not updated; run 'medre sources "
            "restore' rather than your installer's upgrade command until "
            "restored."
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
            )
            print(f"Tool environment: {installation.prefix}")
            for note in plan.notes:
                print(note)
            if not plan.command:
                return
            print("Reset package sources: " + ", ".join(plan.packages))
            command = list(plan.command)
        elif upgrading:
            from medre.self_upgrade import plan_upgrade

            upgrade_catalog = (
                load_source_catalog(Path(args.sources) if args.sources else None)
                if args.packages or args.sync_sources
                else None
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
            command = list(plan.command)
        else:
            command = installation.change_adapters(
                args.packages, sources, remove=args.action == "remove"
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
