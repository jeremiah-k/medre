# Explicit package management

MEDRE's package-management CLI is a deployment surface separate from runtime
configuration, adapter discovery, and adapter contracts.

## Ownership and execution

Tool-only package-changing helpers MUST verify that `sys.prefix` identifies the persistent
`medre` environment beneath `uv tool dir`. They MUST NOT mutate a project,
ordinary virtual environment, pip installation, or temporary uvx environment.
The whole-environment source-state commands below are the explicit exception
for supported pipx and plain virtual-environment installations. A failed or
ambiguous uv ownership check MUST NOT authorize in-place installation.
They MUST invoke uv through an argument vector without a shell, stream its
output, and report unsuccessful execution without reporting success. On Windows,
helpers MUST instead print a preview and exit 2 without changing packages;
the operator runs the command after the MEDRE executable exits to release its
Windows file lock. For the source-state commands, a bare installer handoff
MUST NOT be represented as equivalent to the journaled workflow; mutation is
unsupported on Windows, and the operator must save and replay the original
installer request directly. If URL credentials or query strings are redacted, the preview
MUST NOT be represented as copyable; use direct uv management instead. A dry-run preview MUST exit successfully on every platform.
`--dry-run` MUST perform no package or configuration writes.

Adapter changes MUST preserve the core requirement unless the operator explicitly
selects core through `sources switch` or `adapters reset --include-core`
(see below). They MUST preserve every
unrelated explicit requirement from uv's receipt, including supported extras, markers, source refs,
and version constraints. Unsupported receipt settings MUST cause refusal before
installation rather than silent loss. A URL source with an existing fragment and
a separately recorded subdirectory MUST be refused; two fragments can change
archive hash and installer semantics. MEDRE MUST NOT write uv's receipt itself.
Bulk updates MUST delegate to `uv tool upgrade medre`, retaining uv's recorded
source constraints and installer settings. `upgrade` and `update` MUST be aliases.
Scoped updates MUST replay the complete supported request through `uv tool install`
with `--upgrade-package` for selected distributions. The whole-environment state
commands (`sources pypi`, `sources main`, `sources overlay`) replay through the
owning installer's complete install: `uv tool install` for a uv tool
environment, one `uv pip install --python` per request for supported in-place
environments. They MUST NOT use the bulk
upgrade operation to claim selective behavior, mutate site-packages directly,
or persist temporary version/source pins. Resolution MAY adjust shared dependencies
for compatibility. Scoped updates MUST refuse unselected mutable Git, local
file, and directory requests that uv would re-resolve; they MUST NOT silently
advance them or leave synthetic overrides in the receipt. Unsupported saved
settings MUST cause scoped
or source-changing operations to refuse before mutation; native bulk updates
remain available.

Adapter updates MUST select only installed adapter distributions using entry-point
metadata without loading their implementations. Explicit selections MUST NOT
silently install another package. No installed adapters MUST produce a successful
no-op for adapter-only updates. Package-management dispatch MUST bypass adapter CLI
imports so a broken adapter can be updated or removed. Package changes require
a process restart before adapter discovery reflects them.

Pin and unpin transitions MUST use the scoped-source safeguards. A preview on
Windows does not execute a managed pin transition. Direct uv execution changes
the installer request without publishing MEDRE's install policy. An inline
HTTPS credential in a saved request is not supported for a managed pin
transition. Use a Git credential helper, or manage the original request with uv.

## Source catalog

The catalog conforms to [the source schema](../schemas/package-sources.schema.json).
It is separate from bridge YAML. `sources.yaml` resolves beside MEDRE's config
file, honoring MEDRE_HOME and XDG paths, with an explicit `--sources` override.
Absent default files use built-in package-index requirements for first-party
adapters. Existing catalogs MUST NOT be migrated or overwritten implicitly.
An unresolved index request MUST fail through uv, not fall back to Git. Missing explicit files,
unknown top-level fields, and duplicate YAML keys MUST be rejected.

Operator aliases override built-in aliases; null removes an alias. Aliases name
Python distribution requirements, not runtime transport names. Core MUST NOT be
selectable as an adapter. The catalog MUST NOT limit adapter discovery, trigger
network access at startup, or be populated from CI's compatibility snapshot.
Ordinary updates MUST retain installed source intent. `--sync-sources` MUST be
explicit to apply catalog requirements to selected installed packages, retaining
installed extras and every unrelated explicit request. Optional `core` MUST name
the medre distribution and MUST NOT affect adapter-only operations. Conflicting
aliases for a selected distribution MUST be rejected. Catalog-only adapters MUST
NOT be installed implicitly, and removed aliases MUST NOT uninstall packages.
The explicit exception is a testing overlay: `sources overlay FILE` installs
exactly the distributions the operator's file names.
Removal by explicit installed distribution name MUST remain possible when its
alias is absent. No runtime YAML changes or automatic service restart are implied
by package updates.

## Explicit source reset

`adapters reset [SELECTION ...]` MUST restore only selected installed first-party
adapters to built-in main sources. Without selections it MUST select all installed
first-party adapters except adapters pinned to an exact revision, and it MUST name
the pinned adapters it skipped. Explicitly selecting a pinned adapter MUST fail
before execution and direct the operator to unpin it or move the pin instead. It
MUST remove only the `integration` extra and preserve other selected-adapter
extras. Saved catalogs MUST remain unchanged; reset MUST NOT consult them. Unknown
and community selections MUST fail before execution.

`--include-core` MUST be accepted only with `adapters reset`. It MUST explicitly
replace the saved core requirement with MEDRE's built-in main source, preserving
core extras and unrelated requests. This opt-in MUST work without installed
first-party adapters. Without it, reset MUST preserve the recorded core source,
including a retired branch; a failed reset MUST report the explicit recovery
command without retrying or rewriting uv's request. Both forms MUST retain uv's
failure exit status (negative subprocess statuses map to 1), dry-run behavior,
and Windows executable handoff. Neither form guarantees that unselected mutable
sources remain at their previously resolved commits.

## Explicit source switching and inspection

`sources switch` MUST select only explicitly installed distributions from the
owned tool request. It MUST accept core independently of adapter discovery,
resolve adapter aliases through the catalog, and preserve selected extras,
conditional selection and all unrelated explicit requests. `--all` MUST select
core and explicitly requested first-party adapters, leaving community requests
unchanged. Missing packages, duplicate selections and incompatible selector
options MUST fail before installation. Per-project source options MUST select
exactly one distribution.

Index sources MUST delegate version selection and availability to uv. `pypi`
is an alias for index and MUST NOT override uv's configured index policy.
Git sources MUST support an explicit repository and revision; only built-in
first-party distributions may infer an upstream repository. Local sources MUST
support explicit snapshot or editable installation. Supported editable receipt
entries MUST retain their mode during unchanged request replay; an explicit
source replacement MUST NOT silently retain unwanted editable mode.

Successful switches MUST let uv record the installed request. MEDRE MUST NOT
rewrite source catalogs, uv receipts, project lockfiles, compatibility pins or
runtime configuration as a side effect. Reinstalling an alias or requesting
`--sync-sources` MAY deliberately reapply catalog choices. Source switching
MUST retain the ownership, scoped-source, failure, dry-run and Windows rules
above. Only an explicit `sources switch --allow-refresh` MAY permit uv to
refresh unselected moving sources; its preview MUST disclose that permission.
This opt-in MUST NOT bypass receipt-shape or ownership checks. A source change
MUST NOT be described as persisted-state rollback.

`sources show` MUST distinguish configured requirements, requested tool sources
and installed versions/direct-source metadata without importing adapters or
contacting an index. It MUST name the current source state in one line —
`releases`, `main`, `overlay` (with the recorded catalog and the restore
command), or `custom` — and MUST say when an overlay is active and how to
restore it. The human-readable inventory MUST render each installed
source with the same compact provenance label as the startup summary; the
`--full` view MUST instead print the complete recorded source URL with the
full commit revision and editable marker, for hosts and layouts the compact
label abbreviates; the
`--json` inventory MUST retain the structured direct-source record for
scripts. `sources show` MUST remain usable outside an owned tool environment
and explain unavailable receipt evidence. An index installation without direct
source metadata MUST NOT imply independently verified index provenance.
A displayed Git commit or local path MUST NOT imply native qualification or
working-tree cleanliness. URL credentials and query secrets MUST be redacted
from the source inventory, catalog display, MEDRE-generated plan notes and
command previews. Redaction MUST NOT alter the arguments supplied to uv. uv
output is owned by uv; operators SHOULD use credential helpers rather than
embedding secrets in requirements. Installed adapter metadata MUST be included
even when no catalog alias or supported tool receipt exists; an unreadable
adapter metadata inventory MUST be reported without discarding known catalog
and receipt rows. An explicit installed distribution name takes precedence
over a conflicting catalog alias during source switching.

## Source states and testing overlays

The `sources` state commands name three target states for the whole tool
environment, each one explicit request away from any other: `sources pypi`
(index releases for core and every installed first-party adapter), `sources
main` (the built-in main branches for the same set), and `sources overlay
FILE` (a catalog naming the packages under test). `sources restore` returns
to the request saved before the first active overlay. `sources switch` keeps its
scoped semantics and the scoped mutable-source guard; the state commands are
whole-environment requests and MUST NOT be refused by that guard.

`sources overlay FILE` MUST replay one complete request in which every
receipt requirement the catalog names (by distribution name) takes the
catalog requirement with installed extras retained, every catalog-only
distribution is added because the file names it, and every other explicit
requirement is frozen for this application: immutable sources stay verbatim;
a moving Git source is pinned to the installed commit read from that
distribution's `direct_url.json` only when the VCS, repository and subdirectory
match the request; a mutable index request MUST be pinned to its installed
version. Inactive marker-qualified requests MUST be retained without looking
up an installed artifact. A local or editable source that cannot be
pinned that way MUST make the whole overlay refuse before any change, and a
commit MUST never be guessed. A catalog requirement naming exactly the
installed Git commit of a branch-tracking request is already satisfied and
MUST NOT rewrite that tracking intent if the whole operation is a no-op.
If another package requires a replay, the matching named commit MUST be
kept pinned. Applying an unedited capture on its originating installation
therefore changes nothing.

The overlay MUST persist a restore point in MEDRE's state location — an
installer-independent, versioned file storing requirement strings and the
detected install kind, installation prefix, editable modes and additions —
and MUST do so before the installer runs, with the
restore point marked as not completed. For a uv tool, completion MUST follow
both a successful install and install policy reconciliation. A failed or
interrupted operation leaves the previous request reachable and the record
says the overlay may not have completed;
it does not guarantee that installed packages are unchanged. A record for
another installation or an unusable record MUST NOT be replayed or replaced.
Source-state writers MUST serialize inspection, installation and journal
completion for the owning installation and shared record. The installer MUST
inherit both locks so an exited parent cannot admit another source-state
writer while its installer is still running.
`restore` MUST work from such a record and MUST disclose that state. A
record write failure after the installer succeeded MUST exit non-zero, name
the record path, and state that packages changed. If policy reconciliation
fails after uv succeeds, the pending operation remains retryable. The record
MUST NOT store a requirement whose URL carries credentials or a query secret; such an
installation MUST refuse instead. An active overlay MUST keep the original
pre-overlay restore point: re-applying or applying a second file must not
make the pre-overlay state unreachable, and a replay that already matches
the entire planned request in a verified uv receipt MAY finalize a pending
overlay record without running the installer. In-place pending operations
MUST replay because the record alone cannot prove installed artifacts. A
preview MUST NOT finalize a record. Applying a catalog that already matches the installed request MUST be
a no-op. `sources restore` MUST replay the saved request, disclose when the
installation drifted from the recorded overlay result, refuse when no
restore point exists, and clear the overlay from the record only after the
installer succeeds. `--dry-run`, Windows handoff, and installer-failure
rules follow the ownership section above.

`sources pypi` and `sources main` MUST switch core and every installed
first-party adapter in one complete request, retaining installed extras and
markers. When a restore point exists, its recorded effects MUST be undone
inside the same request whether or not the installed request still matches
the recorded overlay: overlay-added requirements are dropped, and moved or
frozen requirements return to the recorded restore point; a drift between
the installed request and the recorded overlay MUST be disclosed in the
plan notes, and the overlay is cleared from the record only after the
installer succeeds. Explicit requirements independently added after the overlay MUST be
preserved unless individually named by `--drop-requirement DIST`. The
option accepts explicit non-MEDRE distribution names only. A named
requirement MUST be removed from the replay, including when it would
otherwise return from the saved restore point. If it remains installed as
a dependency of the replay, it MUST be eligible for reinstall from the
remaining requirements. Every other explicit request MUST be replayed
exactly as recorded, and moving Git or local source refreshes MUST be
disclosed. Every executable `main` and `pypi` request MUST pass
`--upgrade-package` for the first-party set. `main` resolves the latest
branch tips, including for requests already tracking main. `pypi`
re-resolves the configured index and MUST disclose that newer releases
replace installed versions.

`sources restore` and a thawing `pypi` or `main` MUST pass the installer a
forced reinstall for every dropped overlay-added distribution that remains
installed: a remaining requested package may depend on it at an equal
version, and uv would otherwise keep the overlay's build running. A dropped
distribution MUST NOT be uninstalled outright. The record MUST retain planned additions before execution and accumulate
additions across overlays sharing a restore point. Historical leftovers MUST
NOT become ownership of a later unrelated overlay. Restore MUST drop only
overlay-owned additions. `sources show` and every state change MUST surface an
overlay-added distribution that is still installed from its overlay source
and no longer requested, with its installed source; the completion message
MUST NOT claim completion while one remains. An overlay-added distribution
that was replaced by the remaining request's resolution is not a leftover.
Archive hashes and local-source paths MUST be compared when available; local
path identity alone does not establish content identity. No-op state switches
MUST also disclose known leftovers.

`sources capture` MUST write a catalog in the existing schema that
reproduces the current explicit request: `core` plus one `adapters` entry
per other requirement, pinned to the installed commit for Git sources and
verbatim for index, archive, local and inactive marker-qualified sources. The output MUST load back
through the catalog loader, and applying it to the installation that
produced it MUST be a no-op if its request and artifacts are unchanged.
Named local sources retain their paths; capture does not make them portable. Existing catalog aliases MUST be reserved before allocating fallback aliases.
Capture MUST refuse to record a credential-bearing requirement. When
installed extras cannot be discovered, capture MUST say so rather than
guess them, including subsequent captures of that metadata-derived record. Capture reads the request and installed metadata only; it MUST
NOT require uv.

The uv tool receipt remains authoritative for a uv tool install. Before
installing or writing a pending record, source-state replay MUST validate
the whole request with uv's resolver-only install, including the same
explicit requirements, editable modes, and package upgrade options. A
failed check MUST preserve the existing receipt, installed packages and
source-state record. The installer still requires the write-ahead record
because branches, indexes or local sources may change after validation.
For a pipx
or plain virtual-environment install, where no installer record holds an
explicit request, MEDRE's own state record is the source of truth: the first
state-changing command builds it from installed metadata (medre and every
installed `medre-adapter-*` distribution, Git requirements pinned to their
installed commits and index requirements pinned to their installed
version), records that extras could not be discovered, and never guesses
them. In-place operations MUST validate the complete request with a
`--dry-run` install before changing anything or writing a pending record, MUST use the same request and
interpreter in both executions, exclude unrelated project configuration
without suppressing user or system configuration, MUST force a reinstall only for entries whose
artifact changes — a moved or restored source, or a dropped overlay
addition that a remaining requested package still depends on — and MUST
state after a change which environment was changed, that the original
installer's own record was not updated, and, while a restore point exists, that `sources restore` — not the
installer's upgrade command — returns to the saved request. A system
interpreter, an identified uv deployment project, and a developer source checkout MUST
be refused before any change with the install kind named. A plain virtual
environment without provable ownership MUST require `--allow-in-place` on
state changes and previews; known deployment environments cannot be overridden.
The in-place request record MUST populate `sources show` inventory. Missing uv on
PATH MUST be refused as well. A catalog requirement that names the
installed commit with a different URL fragment (a subdirectory) selects a
different build and MUST be applied, never treated as satisfied.

## Startup installation summary

`medre run` MUST report a best-effort installation summary at INFO in the
consolidated startup banner rendered after every adapter has settled,
between the config and state paths and the runtime limits. It includes the
core version and source, Python version/system/architecture,
and a deterministic list of installed adapter entry-point transport/distribution
pairs (not just configured or enabled adapter instances). Core-owned entries
MUST be excluded by normalized distribution name; nonstandard distribution names
MUST be shown in brackets. The summary MUST NOT load adapter implementations,
query an index, or change deployment state.

The source label reflects installed metadata only, as one compact token per
package: `pypi` means no direct URL record was found, `source` means core
distribution metadata is absent, Git labels name the recorded repository and
abbreviated commit (`github:owner/repo@`, `gitlab:group/subgroup/repo@` or
`git:host/path@` for non-forge hosts, `git:file:///path@` for local Git repositories), `hg:` and `svn:` show recorded
non-Git revisions, `editable:` shows a recorded local directory, `local:`
shows a recorded local snapshot, and `url:` shows a direct source location.
Invalid, inconsistent or unsupported metadata
MUST yield `unknown`; a missing, unreadable or unsafe-to-display version
MUST yield `?` independently. The source-tree core version fallback is not an installed version.
These labels establish neither index identity, source-tree cleanliness, exact
installed bytes, nor qualification. URL userinfo, query values and fragments
MUST NOT appear in the startup summary, including for non-HTTP schemes; Git
labels are derived from the validated URL's host and path only. Paths
and hostnames remain visible, so operators MUST NOT embed credentials in paths
and SHOULD review logs before sharing them. Invalid metadata MUST NOT be logged
verbatim or prevent startup; an incomplete adapter inventory MUST be indicated
without suppressing healthy entries already discovered. This text is not a
versioned evidence or snapshot schema.

`medre adapters` MUST list the same installed identities (transport, version
and provenance label) whenever adapter distributions are installed, alongside
the transport/SDK availability catalog. `medre version` MUST include the core
provenance label. `medre sources show` MUST use the same formatter, including
`unknown` for installed distributions whose direct source metadata is invalid
or unreadable. `--full` and `--json` MUST derive structured installed source
fields from the same validation and redaction boundary: no userinfo, query
values, fragments or unvalidated revisions, regardless of URL scheme. The
structured installed source is null when it cannot be validated; the compact
label remains `unknown`. An absent distribution retains a null label. All four
surfaces MUST NOT import adapter implementations or contact an index to
produce these identities.

`medre readiness` renders the compatibility snapshot's configured repository
pins through the same label grammar. The grammar is shared; the facts are
not: readiness labels describe the configured pin for this build, while the
surfaces above describe installed direct-source metadata. A mismatch between
the configured label and the installed label is the drift signal readiness
exists to surface, so neither surface MUST be derived from or corrected by
the other.
