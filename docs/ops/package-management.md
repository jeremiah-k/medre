# Manage MEDRE and adapter packages

Use the `sources` commands to inspect and switch installed packages. Fresh
index-only installations need uv; Git is also required for Git-backed requests,
including requests retained when upgrading an existing installation.
If your installed CLI does not recognize a command, update the original
installation or use native uv to manage it; `medre version` reports the installed
core and `medre sources show` reports package provenance.

Install one persistent command, then select the adapters you need. Matrix
requires Python 3.12 or later:

```bash
uv tool install --python 3.12 medre
medre init
medre adapters sources
medre adapters install matrix meshtastic
medre adapters
medre config bridge --output bridge.yaml
```

These commands use uv's isolated tool environment. New adapter requests default
to package-index requirements (PyPI unless uv is configured otherwise). uv selects
published versions; no fallback to Git occurs if a package cannot resolve.
Existing catalogs and installed source requests remain intact. If `medre` is
unavailable after installation, run `uv tool update-shell` and follow its guidance.

Use an exact index requirement or reviewed Git commit when pinning a deployment.
Inspect source choices separately from installed provenance:

```bash
medre sources show
medre sources show --json
```

The inventory reads package metadata without importing adapters or contacting
an index. It separates configured catalog requirements, uv's saved request, the
installed version, and direct-source metadata such as a resolved Git commit or
editable directory. Outside a persistent tool environment it reports the
available metadata and explains the missing tool receipt. An index installation
without direct-source metadata does not independently establish which index
served it. The inventory is not a qualification record or lockfile.

## Add, change, or remove adapters

```bash
medre adapters install 'matrix[e2e]' --dry-run
medre adapters install 'matrix[e2e]'
medre adapters remove meshtastic
```

`install` adds or replaces an explicit adapter requirement and its extras.
Installing `matrix` after `matrix[e2e]` requests Matrix without the E2EE extra.
An explicit Python request is preserved; otherwise the running minor version is
requested without pinning a patch-specific interpreter path.
Other explicitly requested packages, extras, markers, and the MEDRE source
remain in the tool request. `remove` drops the selected explicit requirement;
uv retains packages another installed distribution still depends on.

`--dry-run` displays the uv request without changing files or packages. MEDRE
redacts URL userinfo and query strings from its own output; a redacted preview
is not a copyable command. Use credential helpers or native uv management if
necessary.

uv streams its own output; do not embed secrets in requirements.
Package-changing commands stream uv's progress and return its failure status.
On Windows, they print the uv preview and exit 2 without changing packages; run
an unredacted command in PowerShell after `medre.exe` exits so its executable
is not locked. If the preview is redacted, manage the request with uv directly.
`--dry-run` remains a successful preview on every platform.

Stop running bridges before changing packages and restart them afterward. An
empty `medre adapters` inventory explains the active environment and points to
source inspection and installation before generating a sample. Adapter
discovery is fixed for the lifetime of a MEDRE process. Check `medre adapters`
and `medre config check --config bridge.yaml` before restarting.

The helpers verify that the executing MEDRE belongs to the persistent tool
named `medre` in `uv tool dir`. A project virtualenv, pip installation, or
transient `uvx` invocation receives guidance instead of modifying another
installation. Use `uv add`, `uv remove`, and `uv sync --locked` for deployment
projects; see [Getting Started](getting-started.md).

## Switch installed package sources

Use **index**, **Git**, or **local checkout** to describe where a package comes
from. `pypi` is accepted as an alias for `index`; it respects uv's configured
indexes rather than overriding private-index policy. Source kind and release
version are separate choices. Git branches, tags, immutable commits and forks
use the same Git source kind.

Switch an entire installed first-party stack between main and your configured
index. Add `--dry-run` to preview either operation.

```bash
medre sources switch --all --from git
medre sources show
medre sources switch --all --from pypi
medre sources show
```

Use `--all` when every selected package is available from the destination
source. If you installed a Git-only adapter just for testing, remove that
request before switching the entire stack back. Otherwise switch only the
published packages by name.

```bash
# Switch selected adapters while retaining the saved core request.
medre sources switch matrix meshcore --from git
medre sources switch matrix meshcore --from pypi

# Fork branch; omit --ref to follow a custom repository's default HEAD.
medre sources switch core --from git --git-url https://github.com/EXAMPLE/medre.git --ref feature/source-work --dry-run

# Edit a checkout directly, or omit --editable for an installed snapshot.
medre sources switch core --from local --path /work/medre --editable --dry-run
medre sources switch matrix --from local --path /work/matrix --editable --dry-run

# Standard named requirements retain ranges and direct archive URLs.
medre sources switch core --requirement 'medre>=0.1,<0.2' --dry-run
```

Remove `--dry-run` to execute a reviewed command. A preview validates the
selection and prints the request (redacting URL credentials and query strings);
it does not resolve versions or promise that a package is available.

Select core as `core` or `medre`; select adapters by catalog alias or explicit
installed distribution name (an exact installed name takes precedence over a
conflicting alias). Optional extras such as `matrix[e2e]` are retained and can
be added. Switching never installs an absent distribution; use
`adapters install` first.

Inline index constraints in the form `ALIAS[EXTRAS]==VERSION` override the
alias's source and select the chosen released version. Replace `VERSION` with
the version you intend to deploy. For source switching, `--version` selects an
exact release; use it only when deliberately pinning that package.

`--all` selects core and explicitly installed first-party adapters, retaining
community and unrelated requests. Repository, ref, version, path and explicit
requirement options select exactly one package. For a community Git adapter,
supply its repository explicitly; MEDRE does not invent an upstream URL.

An explicit switch reinstalls the selected packages, including when a Git
build and a published wheel report the same version. Verify installed
provenance with `medre sources show`. uv stores successful choices in its
tool receipt. Ordinary `medre upgrade` retains them. Catalog files are not edited: a later `adapters install ALIAS` or
explicit `--sync-sources` deliberately applies that catalog's choice instead.
Use `sources show` to see both authorities. Existing catalog overrides are not
automatically migrated to index defaults.

Switching preserves installed extras, conditional selection and unrelated
requests. Scoped changes refuse unselected moving Git or local sources that uv
could refresh. Switch those packages together or select immutable unselected
sources first. For a deliberate mixed development environment, pass
`--allow-refresh` to explicitly permit unselected moving sources to refresh;
the preview states that permission. This preserves requested sources, not the
previously resolved working-tree bytes or commits.

Unsupported custom receipt settings are refused rather than discarded. Editable
mode survives supported request replay, and an explicit switch away from
editable mode removes it. Source switching does not roll back databases; check
state compatibility before downgrading.

Windows prints a preview for execution after MEDRE exits; manage redacted
requests using uv directly. A core release predating these commands also
removes their CLI surface when selected. Use uv directly if that older CLI
cannot perform the next switch; uv's tool receipt retains the installed request
independently of CLI version.

For project deployments, use `uv add`, `[tool.uv.sources]`, `uv lock`, and
`uv sync --locked`; these helpers manage persistent uv tools only. For core
source development, `medre dev sync` keeps the selected checkout editable.

## Choose your own sources

`medre adapters sources` prints the effective source catalog as YAML, with a
comment showing the default override path. URLs containing userinfo or query
strings are redacted; edit the original catalog rather than copying a redacted
display. The default is `sources.yaml` next
to MEDRE's runtime config: `$XDG_CONFIG_HOME/medre/sources.yaml` (falling back
to `~/.config/medre/sources.yaml`), or `$MEDRE_HOME/sources.yaml`.

Run `medre init` to create that file, then edit it, or pass `--sources PATH` to
`init`, `sources`, `install`, or `remove`. Initialization keeps an existing valid
catalog and never installs packages or generates a runtime bridge configuration.
Ordinary upgrades use uv's recorded core source. An optional core requirement in
this catalog is applied only by an explicit --sync-sources upgrade. Ordinary
commands do not create source files automatically.
Overrides merge with the first-party package-index defaults. Set an alias to `null` to remove it from the catalog.

```yaml
# Optional: deliberately choose this core source with upgrade --sync-sources.
core: medre @ git+https://github.com/jeremiah-k/medre.git@main
adapters:
  matrix: medre-adapter-matrix[e2e] @ git+https://github.com/jeremiah-k/medre-adapter-matrix.git@FULL_COMMIT_SHA
  meshtastic: medre-adapter-meshtastic==0.1.0
  community: community-radio @ git+ssh://git@example.org/radio.git@stable
  local: my-radio @ file:///absolute/path/to/radio
  meshcore: null
```

The index example requires that version to be published on your configured
index. Requirements must include the distribution name; aliases are convenience
names, independent of runtime transport names and Python import paths. To change
a source, edit the catalog and run `medre adapters install ALIAS` again. Removing
an adapter matches its distribution name, so retain the alias's distribution
until removal completes. Additional aliases may name any trusted adapter;
this catalog is not a discovery allowlist.

Use SSH agents, credential helpers, and uv's own index configuration for private
sources. Keep credentials out of requirement URLs. The source file is deployment
configuration, separate from bridge YAML, and is read only by explicit management
commands. Loading a bridge config or starting MEDRE never installs packages.

## Releases, main, or an overlay

The whole tool environment has one named source state at a time, and each is
one command from any other:

```bash
medre sources pypi            # released packages for core and first-party adapters
medre sources main            # core and first-party adapters track their main branches
medre sources overlay FILE    # apply a catalog file as a restorable test overlay
medre sources restore         # back to the request saved before the first active overlay
medre sources show            # names the current state in one line
```

`pypi` and `main` keep every installed extra (such as Matrix `[e2e]`), replay
other explicit requests exactly, and tell you which moving requests uv
will refresh. Repeating `medre sources main` checks the latest main commit
for core and each installed first-party adapter. When an overlay is active, `pypi` and `main` undo it in the
same request: what the overlay added is dropped, and the packages it moved
return to the saved pre-overlay request before applying the named destination.
`restore` alone replays the original sources; `pypi` and `main` then select
index or main-branch requirements for core and the first-party adapters.
`medre upgrade` keeps frozen overlay
packages frozen until `restore`, `pypi`, or `main`.

Before an actual switch, uv checks the complete request. If the check
fails, the installation and source-state record are left as they were.
Look for the retained explicit requests in the plan. An SDK pinned to a
test fork can conflict with a newer adapter even if the current bridge
runs successfully. To let the adapter select its SDK again, explicitly
remove that distribution request in the same switch:

```bash
medre sources main --drop-requirement meshcore --dry-run
medre sources main --drop-requirement meshcore
```

Here `meshcore` is the SDK distribution name. The MEDRE adapter stays in
the request as `medre-adapter-meshcore`. The option works with `pypi` too,
and can be repeated for other explicit dependencies. Keep a
`medre sources capture` file if you may want to reinstall the fork later.

### Test an in-development change (the tester hand-off)

A developer captures the current sources, edits the lines under test, and
hands the file over. The tester applies it, runs the bridge, and restores:

```bash
medre sources overlay adapter-test.yaml --dry-run   # see exactly what changes
medre sources overlay adapter-test.yaml             # apply; run the bridge now
medre sources show                                     # names the overlay and how to leave it
medre sources restore                                  # back to the previous sources
```

A `--dry-run` labels every package `moved`, `added`, `frozen`,
`unchanged`, or `inactive`, shows the current and resulting requirement, and prints the
complete uv request. This is a real capture from a tool installed from four
moving Git branches, with a catalog naming only the meshcore adapter and a
plain SDK distribution:

```text
medre: frozen
  current: medre @ git+…/core@feat/sources-apply-restore (installed 89a3c81a)
  result:  medre @ git+…/core@89a3c81a2f62575d8a58f92a9cf3a288bdd0cee5
medre-adapter-matrix: frozen
  current: medre-adapter-matrix @ git+…/medre-adapter-matrix@main (installed 7ea5b824)
  result:  medre-adapter-matrix @ git+…/medre-adapter-matrix@7ea5b8245a87933ea24894e6c33ebd247c16bba2
medre-adapter-meshtastic: frozen
  current: medre-adapter-meshtastic @ git+…/medre-adapter-meshtastic@main (installed 2de711dd)
  result:  medre-adapter-meshtastic @ git+…/medre-adapter-meshtastic@2de711dd6db778cb696259045919f8523ecef7ae
medre-adapter-meshcore: moved
  current: medre-adapter-meshcore @ git+…/medre-adapter-meshcore@main (installed 5bee9a62)
  result:  medre-adapter-meshcore @ git+…/medre-adapter-meshcore@4d8e3578215d7feaf2357d0ce13486e2aebafc45
meshcore-sdk: added
  current: not installed
  result:  meshcore-sdk @ git+…/meshcore-sdk@4a0ab545c4369b5430820c0516b0d5488cb07dc3
Unnamed active Git and index sources freeze at their installed commits and versions until the saved request is restored. Inactive requests are preserved.
The previous request is recorded before installation; the overlay is marked complete only after success.
uv tool install --python 3.12 --with 'medre-adapter-matrix @ git+…@7ea5b824…' --with 'medre-adapter-meshtastic @ git+…@2de711dd…' --with 'medre-adapter-meshcore @ git+…@4d8e3578…' --with 'meshcore-sdk @ git+…@4a0ab545…' --reinstall-package medre-adapter-meshcore --reinstall-package meshcore-sdk 'medre @ git+…/core@89a3c81a…'
```

The file under test moved the meshcore adapter to the developer's commit and
added the SDK distribution as an explicit requirement; the three unselected
packages stayed at their installed commits, so uv could not advance them.
`medre sources show` during the test says the state and the way back:

```text
State: overlay (recorded from adapter-test.yaml at 2026-12-05T09:15:00+00:00); return with 'medre sources restore'
```

Afterwards `medre sources restore` returns the receipt to the original request
text, tracking `@main` again, and drops the added SDK requirement. Because the
adapter still depends on the SDK at an equal version, uv would keep the
overlay's build installed — so the dropped distribution is reinstalled from the
build the restored request resolves, and `medre sources show` (and the restore
output itself) names any overlay-added package that is still installed from its
overlay source instead of claiming completion.

A second `restore` refuses because nothing is recorded any more. Re-applying
the same or a second file keeps the original restore point, so the pre-overlay
state stays reachable until one successful restore. The restore point is
written before the installer runs and marked as not completed until it
succeeds, so a failed or interrupted install leaves the previous request
reachable, not necessarily the packages untouched.

Inspect `sources show` and replay the restore point. A record write failure
after successful installation exits non-zero and names the record path.
Restore points belong to the interpreter prefix that created them; use a
separate `MEDRE_HOME` for each installation.

State-changing commands are serialized using a lock beside the environment
prefix and another beside the state record. The prefix's parent must be
writable, and these lock files must not be removed while an operation is
running. The installer inherits both locks, so a replacement process cannot
begin a MEDRE source-state replay while the installer is still running even if
the initiating MEDRE process exits. Other installers do not honor these locks;
do not run them against the same environment during a replay.

When an overlay changes core, save the original installer request separately
before applying it. The replacement core may predate the source-state CLI;
if `sources restore` is unavailable, replay the saved request with the
original installer. This is manual recovery, not a MEDRE-managed restore.

To start an overlay file, capture the current request and edit the lines
under test:

```bash
medre sources capture
```

writes `sources-overlay.yaml` beside MEDRE's config (or pass `--output PATH`)
with one entry per explicit request (active Git sources at their installed
commits) — then edit the lines under test and hand the file over. Applying an
unedited captured file on the originating installation changes nothing. For a
narrow hand-off, remove entries that should remain at the tester's installed
sources; a named local path must exist on the recipient host and is not an
immutable artifact. Capture reads the tool receipt or installed metadata and
works without uv.

Installers that keep no explicit request (pipx, a plain virtual environment)
get the same commands: the first state command records the installed medre and
`medre-adapter-*` packages as the baseline — Git requirements at their
installed commits, index requirements at their installed versions, so a replay
never moves untouched packages to newer releases — extras cannot be discovered
and are recorded as none (capture, edit, re-apply to add them), and every
change prints which environment was changed and that the installer's own record
was not updated. `medre sources restore` returns to a saved overlay request
only while one exists. A system interpreter, a deployment project, and a
developer checkout are refused before anything changes.

`medre adapters reset` remains available to return selected first-party
adapters (and, with `--include-core`, core) to their built-in main branches
while dropping the `integration` extra. Until a release carrying these commands
reaches the configured index, `medre sources main` and `medre sources pypi` can
replace this build with a core that does not have them. Before switching, save
the complete original installer request (including extras, editable modes and
source refs), for example from the uv tool receipt. Reinstall it using the
original installer if the destination CLI lacks these commands.

A plain `pypi` or `main` switch creates no overlay restore point. On Windows,
source-state changes are preview-only: save and replay the original installer
request directly after MEDRE exits. Running the displayed command does not
create or complete a MEDRE restore point.

`medre upgrade matrix meshcore --sync-sources` still applies catalog
requirements to selected installed packages, but it refuses when an
unselected package follows a moving source; use the overlay for a whole
replayable test environment, or `sources switch` for one deliberate source
change. Returning to the configured index for selected adapters is still
`medre sources switch matrix meshcore --from pypi`.

## Upgrade core and adapters

```bash
medre upgrade --dry-run
medre upgrade                      # Core, installed adapters and tool dependencies.
medre update                       # The same command.
medre upgrade --core-only
medre upgrade --adapters-only
medre adapters upgrade             # Same as --adapters-only.
medre adapters update matrix       # Upgrade an installed adapter.
medre upgrade matrix meshcore      # Select adapters by alias or distribution name.
```

Bulk upgrades delegate to uv's native tool upgrade, preserving saved installer
settings and requirements. Scoped upgrades rebuild the complete supported
request with uv's selective upgrade flags.

Other explicit requests, extras, markers and source constraints remain
present; uv can adjust shared dependencies to satisfy compatibility. uv can
also re-resolve unselected floating Git sources and local source directories or
archives. Scoped commands refuse those requests before changing anything: pin
unselected Git sources to full commits, replace mutable local sources with
immutable package requirements, or use a whole-tool upgrade.

This preserves the meaning of core-only/adapter-only without leaving hidden
pins in the receipt. Custom receipt settings that cannot be replayed cause
scoped updates to refuse with guidance to use uv directly or a native bulk
upgrade.

Adapters are identified from installed distribution metadata, including third-party
adapters, without importing their SDKs. A broken adapter can be updated or
removed without loading its CLI hooks. No installed adapters is a successful
adapter-only no-op. A selection never installs an absent adapter. Core-only
updates do not inspect adapter discovery metadata.

Existing pins stay pinned. Floating Git branches can advance; exact commits and
version constraints remain authoritative. Editing sources.yaml alone does not
change installed sources. To apply catalog changes deliberately:

```bash
medre upgrade --sync-sources --dry-run
medre upgrade --sync-sources
medre adapters upgrade matrix --sync-sources --sources /private/sources.yaml
```

An optional core requirement selects a different core repository, revision or
index constraint during source synchronization. Adapter-only commands retain the
installed core request. Catalog requirements apply to selected installed
packages with matching distribution names, preserving installed extras such as
Matrix E2EE. Unrelated requests remain unchanged. If an adapter changes its
distribution name, install the replacement explicitly and remove the previous
explicit requirement by its distribution name:

```bash
medre adapters install replacement
medre adapters remove previous-adapter
```

Distribution names still work after an alias is removed. A null alias never
uninstalls anything; update does not delete profiles or guess package replacements.

Preview commands without package/configuration writes using --dry-run. Real
updates stream uv's output and preserve failure exit status. Windows retains the
explicit command handoff described above. Source checkouts, uv deployment projects,
pipx and ordinary pip environments receive ownership-specific guidance instead of
having another installation modified. The updater never pulls a developer's Git
checkout, edits deployment locks, restarts services, or changes bridge YAML.

Tool installations do not provide a deployment uv.lock. For reproducible live
bridges, prefer the [locked deployment workflow](adapter-installation.md).
Back up persistent state before updating.

## Custom uv installations

The helper reads uv's receipt without modifying it. Adapter changes support
ordinary index, Git, URL, and absolute local-path requirements. They refuse
unsupported receipt shapes, ambiguous URL fragment/subdirectory combinations,
editable packages, extra exported executables, and custom saved resolver
settings or constraints rather than discarding them.
Use uv directly for those adapter changes. `medre update` delegates receipt
handling to uv and retains those settings.

uv owns package resolution and installation. Resolver failures leave the
helper without a success message; inspect uv's error and
`uv tool list --show-with` before retrying. The helper does not implement its
own resolver, environment backup, rollback, or automatic service restart.

For a pipx install or a plain virtual environment, `medre sources pypi`,
`main`, `overlay` and `restore` drive
`uv pip install --python <environment interpreter>` in place: the request is
validated with `--dry-run` first, MEDRE's own state record
(`source_overlay.json` in MEDRE's state directory) is the source of truth
because pip keeps no explicit request, and the installer's own record is left
untouched — use `medre sources restore` while an overlay restore point exists;
otherwise use the saved original installer request.

System interpreters (PEP 668), identified uv deployment projects, and
developer source checkouts are refused before any change. A plain virtual
environment has no reliable ownership marker when a deployment creates it
outside the project root. Confirm that the environment is not project-managed
with `--allow-in-place` on each state-changing command, including previews and
restore. This option is not an override for a detected project or checkout.
For example:

```bash
medre sources overlay test.yaml --allow-in-place --dry-run
medre sources overlay test.yaml --allow-in-place
medre sources restore --allow-in-place
```

Metadata-derived baselines cannot recover extras that were already unknown;
subsequent captures continue to disclose that limitation. `sources show`
uses the validated in-place request record for requested-package inventory.

See [uv's tool documentation](https://docs.astral.sh/uv/concepts/tools/) for
installation, upgrades, source constraints, and the distinction between tool
installations and temporary execution.
