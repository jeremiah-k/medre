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

`medre adapters install` and `medre adapters update` record what they resolved
in an operator-state lockfile (`install-sources.json` under the state
directory; never committed to a repository). The record per Git-sourced
distribution holds the mode (`track` or `pinned`), a redacted repository URL,
the requested ref, the resolved full commit, and an UTC timestamp:

```json
{
  "version": 1,
  "sources": {
    "medre-adapter-matrix": {
      "mode": "track",
      "url": "https://github.com/jeremiah-k/medre-adapter-matrix.git",
      "ref": "main",
      "resolved": "42697444c6cda37c180a86b7bf8a6566236a0cb3",
      "resolved_at": "2026-12-10T04:12:00Z"
    }
  }
}
```

The resolved commit is read from the tool receipt's Git requirement fragment
(uv tool installations) or from installed `direct_url.json` metadata (other
in-place installs) without importing provider code. Index and local sources
have no Git revision and are not recorded. A source whose commit cannot be
observed records `resolved: null` rather than a guess.

Display redaction runs again at read time, so a record edited by hand cannot
leak credentials into `medre adapters sources`. Agreement with the
compatibility manifest is informational: `medre adapters sources` compares
each resolved commit with the qualified revision and warns when they differ,
because tracking main past what CI qualified is an allowed choice an operator
needs to see. The lockfile never gates an install, an update, or a config
check, and no background process refreshes it.

Pinning is an explicit choice per source, and it requires a Git source — an
index release or local path is already fixed, so there is nothing to pin.
`medre adapters install NAME --pin REF` records the source as `pinned` at
`REF` (a full commit SHA or a tag) and installs exactly that revision;
`medre adapters pin NAME --to REF` pins an already tracked source at a
revision and reinstalls it, and `medre adapters unpin NAME` returns to
tracking without running the package manager. Only an explicit command moves
a pinned source afterwards: `medre adapters update NAME --to REF` reinstalls
at a new revision while staying pinned, a plain update refuses, and a bulk
update refuses while a pinned ref is a branch or tag, because uv re-resolves
moving refs. A pinned record keeps its recorded revision even when the
installed artifact moves outside MEDRE's commands — the display shows both
facts, so the discrepancy stays visible instead of being rewritten away.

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
