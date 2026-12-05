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

Produce the overlay file from whatever is installed, edit the lines under
test, and hand the file over; the tester applies it, runs the bridge, and
restores. Nothing else about the tester's installation changes.

```bash
medre sources capture --output overlay-baseline.yaml
# Edit the captured file: point the packages under test at your branches or
# commits, and add any extra distribution to test (for example an SDK). The
# unedited file is a no-op when applied, so diffs stay honest.
medre sources overlay overlay-baseline.yaml --dry-run
medre sources overlay overlay-baseline.yaml
# Tester side:
medre sources show      # State: overlay (...); return with 'medre sources restore'
medre sources restore
```

`capture` pins Git requirements to their installed commits, so applying the
unedited file changes nothing and the tester's diff shows exactly what you
are testing. On a uv tool install the receipt stays authoritative; from pipx
or a plain virtual environment the same commands manage the environment in
place through uv, with MEDRE's own state record as the request. The overlay
contract, including what happens to packages the file does not name, is in
[the operator procedure](../ops/package-management.md#releases-main-or-an-overlay).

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
