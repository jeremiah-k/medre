# Installation sources and provenance

A package version, a source choice, and a qualified stack are different facts.
Core and adapters can all report a released version while editable and Git installations
contain changes beyond that release. Keep requested sources and resolved
provenance separate when reporting a run.

## Supported source choices

| Choice                | Existing mechanism                           | Reproducibility                                                  |
| --------------------- | -------------------------------------------- | ---------------------------------------------------------------- |
| Released packages     | Named index requirements in a source catalog | Exact versions plus a deployment lockfile and artifact hashes    |
| Upstream development  | Git requirements on `main`                   | Moving intent; record the resolved full commit                   |
| Candidate or fork     | A Git URL with a full commit, tag, or branch | Exact commits are reproducible; branches move                    |
| Local development     | `medre dev sync --editable ALIAS=PATH`       | Working tree, commit, dirty state and interpreter matter         |
| Curated compatibility | Committed adapter compatibility manifest     | Reviewed merged adapter commits against the selected core commit |

The [package manager](../ops/package-management.md#choose-your-own-sources)
already accepts index, Git and local requirements. A source catalog can set an
explicit core requirement; only an explicit `upgrade --sync-sources` applies it.
Adapter installation uses the selected catalog requirement. Editing a catalog
does not change an environment until an installation command applies it.

For source development, core stays editable at the checkout used by `medre dev
sync`. A local profile can point adapters at arbitrary sibling or fork
checkouts. These selections do not edit CI compatibility pins. See the
[development environment](environment.md) for profile and test commands.

## Released packages and development sources

> [!NOTE]
> Released pins can lag `main` between releases. To test the latest changes
> across core and all adapters before they ship, switch sources to the default
> branches with `medre sources main`, and back to the released packages with
> `medre sources pypi`. Releases remain the supported path for normal
> operation.

New first-party adapter requests use index packages, with PyPI as uv's default
index. Existing source catalogs
are preserved and may explicitly retain Git.
The legacy `adapters reset` command deliberately selects upstream Git `main`;
it is not a stable-release selector.

Git is required for the development installation. The Matrix adapter in this
example requires Python 3.12 or later.

```bash
uv tool install --python 3.12 'git+https://github.com/jeremiah-k/medre.git@main'
medre adapters install 'matrix[e2e]'
medre sources show --json
medre sources switch --all --from index --dry-run
medre sources switch core --from git --ref main --dry-run
medre sources switch core --from local --path /work/medre --editable --dry-run
```

Use index, Git and local checkout as source kinds; a version or Git revision is
a separate selection. `pypi` is a convenience alias for index, respecting uv's
index configuration. A fork is an explicit Git URL, not a separate channel.
A local checkout can be an installed snapshot or editable. See
[source switching](../ops/package-management.md#switch-installed-package-sources)
for execution, scopes and complete examples.

## Hand an in-development stack to a tester

Produce an overlay file from the developer's installation, edit the entries
under test, and hand it to the tester. A full capture names all explicit
requirements; it can therefore move packages on a tester whose installation
differs. For a narrow test, remove entries that should remain at the tester's
installed sources.

Developer:

```bash
medre sources capture --output overlay-baseline.yaml
# Edit only the entries under test; remove other entries for a narrow overlay.
```

Tester: before applying an overlay that names core, save the original
installer request separately. A replacement core may predate the source-state
commands; if it does not provide `sources restore`, replay the original
request using the original installer.

```bash
medre sources overlay overlay-baseline.yaml --dry-run
medre sources overlay overlay-baseline.yaml
medre sources show
medre sources restore
```

`capture` pins Git requirements to their installed commits. Applying an
unedited file is a no-op on its originating installation, not necessarily
on another host. Inspect the preview before applying. Named local paths
require the corresponding files on the tester's host. On a uv tool install
the receipt stays authoritative; pipx and supported plain virtual
environments use uv with MEDRE's installation-bound record. For a plain
venv, pass `--allow-in-place` on state-changing commands and previews,
including restore, after confirming it is not owned by a deployment project. Windows
source-state mutations are unsupported. See
[the operator procedure](../ops/package-management.md#releases-main-or-an-overlay).

## Recorded install sources

For a supported uv tool installation, MEDRE records Git adapter source intent
beside the tool environment. For example, a tool prefix of
`~/.local/share/uv/tools/medre` uses
`~/.local/share/uv/tools/.medre.medre-install-sources.json`. The record is
independent of `MEDRE_HOME` and is not a source catalog or a deployment lockfile.
It carries the environment identity, source mode, redacted repository (including
any package subdirectory), requested revision, last observed commit, UTC
resolution time and, for a pin, the preceding tracking revision.

- `track` (default): uv resolves the requested branch, tag or default branch on
  install and update; MEDRE records the observed resolution when corroborated.
- `pinned`: the uv request contains a full commit SHA. The recorded tracking
  revision is retained so that unpinning can restore it, rather than assuming
  the repository uses `main`.

`medre sources show` compares intent with the current uv receipt and installed
`direct_url.json` metadata, without importing adapter SDKs. A receipt can omit
its resolved commit fragment; the installed metadata supplies the commit and
must corroborate the requested repository and revision. The policy state is
`current`, `stale` or `unknown`; manifest agreement is `match`, `different` or
`unknown`. Agreement is informational, not a compatibility judgment. The
`medre adapters sources` YAML remains a reusable configured catalog; readiness
and diagnostics formats are unchanged.

- `medre adapters install NAME --pin REF` resolves a Git branch or tag once and
  installs the resulting full commit. An exact SHA does not need remote ref
  resolution. A bare first-party catalog name can select its default repository;
  explicit index versions and local paths cannot be pinned.
- `medre adapters pin NAME` reinstalls the corroborated installed Git commit as
  an exact request. `--to REF` selects a different commit. An annotated tag uses
  its peeled commit. Ambiguous branch/tag names require a qualified ref.
- `medre adapters update NAME --to REF` moves an existing pin explicitly. A
  plain scoped update or install refuses to move a pin. A bulk update retains
  exact pinned requests, and reset skips pinned adapters. Source switches,
  catalog synchronization, overlays and restore also refuse requests that would
  replace or remove a pin. Explicit removal is allowed.
- `medre adapters unpin NAME` reinstalls the original tracking revision on the
  same repository, preserving extras and package subdirectory. A missing
  tracking revision means the repository default branch. Use `--dry-run` to
  inspect a planned transition without writing policy or changing packages.

Managed mutations share the source-state lock outside the replaceable tool
prefix; the POSIX installer inherits the lock descriptors. Direct uv or pip
operations do not participate and can cause drift. An unreadable, malformed or
foreign policy is refused rather than silently discarded. A missing policy
means no recorded intent; deleting it does not change an already exact uv
request. Windows previews are supported, but running-tool mutations are refused.

After a successful installer exit MEDRE re-reads the receipt and installed
metadata, verifies exact pins, and atomically publishes the reconciled policy.
An unsuccessful installer does not publish a new policy. If verification or
policy publication fails after installation, MEDRE reports that packages may
have changed and retains the previous record; it cannot promise rollback across
uv and the policy file. Inspect `medre sources show` and explicitly reconcile
before continuing. No background process changes policy.

## Requested intent and resolved state

Source catalogs configure aliases and explicit synchronization preferences.
A switch preserves them and delegates the installed request to uv's receipt.
Explicit source changes reinstall the selected packages so a matching version
cannot keep the previous source artifact. Plain upgrades retain the receipt;
installing from a catalog or requesting `--sync-sources` applies catalog intent. A successful switch is
not an update to deployment lockfiles or CI compatibility pins.

`medre sources show` distinguishes configured choices, the supported tool
receipt's requested requirements, and installed metadata. It works without a
managed tool receipt, imports no adapters and performs no index query. For Git
installs, direct-source metadata exposes the resolved commit. For local
editables, the directory remains live and its contents can change after
installation; a source location is not proof of clean or qualified bytes.

Qualification must independently record requested requirements, installed
versions, resolved Git commits or index artifact hashes, editable working-tree
commit and dirty state, interpreter, SDK versions and the deployment lockfile.
A source label alone is not qualification evidence. Core's curated compatibility
manifest continues to contain merged Git revisions; it is not a list of
released wheels. uv owns locking for deployment projects, and MEDRE neither
writes `uv.lock` nor implements a second resolver or version-availability service.
