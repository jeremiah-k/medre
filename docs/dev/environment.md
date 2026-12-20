# Development Environment

Use uv for source checkouts and CI. The project keeps standard Python package
metadata and a setuptools build backend, so pip installs and built wheels remain
supported. Install uv using the [official installation guide](https://docs.astral.sh/uv/getting-started/installation/).

## Set Up a Checkout

From the repository root:

```bash
uv sync --locked --extra dev
uv run --no-sync medre version
uv run --no-sync pytest tests/test_core_independence.py -q
```

uv creates `.venv` and installs MEDRE in editable mode. An existing compatible
Python can be used; uv can also provision one. Choose an interpreter explicitly
with `uv sync --locked --extra dev --python 3.13` when reproducing a CI leg.
CI tests core on CPython 3.11–3.15 without installed adapters and pins its uv
version in `.tool-versions`.
`pyproject.toml` declares the minimum supported uv version.

Core supports Python 3.11+. Adapters can require a newer interpreter: the Matrix
adapter requires Python 3.12+ for its durable mindroom-nio sync backend. CI records
adapter minimum minor versions as `python_requires` (for example, `>=3.12`) in
the compatibility snapshot, and selects only supported adapter/interpreter pairs.
Full cross-adapter tests use interpreters supported by every adapter in the
snapshot. Individual adapters qualify the widest range their dependencies support.
Package metadata governs actual installation. On Python 3.11, select a compatible
subset with a command such as `medre dev sync meshtastic meshcore`. The full
development selection currently needs Python 3.13 or newer because of XMPP.

MEDRE's `dev` dependencies are an optional extra, not a dependency group.
Use `--extra dev`; `--dev` alone does not select those tools. This preserves the
existing `pip install -e ".[dev]"` interface.

Commands following a successful sync use `uv run --no-sync` to run in that
environment without changing its packages or lockfile. After pulling dependency
changes, sync again before using `--no-sync`. Alternatively, activate the
environment with `source .venv/bin/activate` and invoke `medre`, `python`, or
`pytest` directly. An editable install and pytest's configured source path make
manual `PYTHONPATH=src` unnecessary.

If sync fails or is interrupted, rerun it with the same required extras and wait
for a successful exit before using `--no-sync` or the activated environment.
Finish synchronization before running commands in that environment; do not sync
and execute against the same `.venv` concurrently. Separate worktrees or projects
should use separate environments.

## Format and lint

Use the executable launcher committed in this repository. Trunk installs its own
pinned tool runtimes; no manually installed Black or Ruff is required.

```bash
.trunk/trunk check --fix --all
.trunk/trunk check --all --no-fix --ci
```

The second command is also the required CI quality gate. Use `--all`, not a
literal `all` path. Run `.trunk/trunk upgrade` only for an intentional toolchain
refresh. Review the resulting pin diff, apply fixes, and rerun the gate before
committing. Black's
Python target, Ruff rules, and import sorting policy live in `pyproject.toml`;
`.trunk/trunk.yaml` owns tool versions. Renovate reads the inline upstream-source
annotations on external pins; preserve them when updating the toolchain.
Avoid invoking a different formatter
version manually. Strict mypy runs separately in the locked development
environment because it needs the installed project dependency graph.

Frozen schema bytes are excluded from formatting and verified by the schema
freeze suite. The committed launcher is an upstream artifact, also excluded
from reformatting. Local `.zcode/`, `.core/`, tool caches, and quality reports
are ignored; shared configuration and the executable launcher stay tracked.

See [installation sources](installation-sources.md) for released packages,
Git revisions, fork checkouts, and the source-channel plan.

## Install external adapters for development

After the initial core sync, use one command for the SDK-free compatibility set:

```bash
uv run --no-sync medre dev sync
uv run --no-sync medre dev check
uv run --no-sync pytest -q
uv run --no-sync medre smoke --json
```

`medre dev sync` first syncs locked core `dev` dependencies, then installs the
adapter commits from the checkout's CI compatibility snapshot without native SDK
runtime dependencies. It targets this checkout's `.venv` explicitly, regardless
of an activated environment or `UV_PROJECT_ENVIRONMENT`. Use a standalone
checkout outside a parent uv workspace, whose shared lock/environment ownership
is deliberately refused. When running printed uv commands manually, unset
`UV_PROJECT_ENVIRONMENT` and `UV_PROJECT` first. No adapter clones are
needed. Running the same command again restores the selection after a core sync.
It does not edit `pyproject.toml`, `uv.lock`, or compatibility pins. It also
removes the untracked build residue the editable installs leave in the
checkout tree: the `*.egg-info` directories setuptools writes beside the
packages it builds (that in-tree metadata duplicates the environment's
installed `.dist-info`) and the `__pycache__` bytecode that importing the
editable checkout scatters through `src`. Pinned qualification checkouts
refuse both as non-inputs.

`dev sync` asks uv for a Python version that meets the highest minimum in the
selected snapshot entries. Editable adapters use their own declared minimum when
it is a simple `>=3.N` requirement. Pass `--python` to select a specific interpreter
or when a custom source needs a different Python version. uv can replace the
checkout environment when its Python is too old. From a fresh worktree, you can
bootstrap with `uv run --no-project --with-editable '.[dev]' medre dev sync --project .`
from the worktree root.

Run `dev check` before compatibility tests, with the same adapter selection or
profile you intend to test. It checks the locked development dependencies, the
interpreter floor, the editable core checkout, installed adapter sources, and
usable provider entry points without installing packages. The default snapshot
check accepts a Git install at the recorded commit or a clean editable
checkout at that commit. An explicit `--editable` selection checks the checkout
path and allows local changes. Readiness also checks each active adapter's
installed Python requirement. For other catalog sources the check verifies the
installed distribution and provider. Run SDK contract tests to qualify native
dependencies.

If `dev check` fails, run its restore command and check again. The command uses an
independent uv process and carries the checkout, selection, profile, and catalog
paths so it can also repair a missing environment.
Plain `uv sync --locked --extra dev` can remove the adapters because they are
outside the core lock. Give each worktree its own `.venv` and sync from that
worktree so test setup cannot repoint another checkout's editable installs.

Choose a subset, an interpreter, or native SDKs explicitly:

```bash
uv run --no-sync medre dev sync matrix meshcore --python 3.13
uv run --no-sync medre dev sync --sdk 'matrix[e2e]' meshcore
uv run --no-sync medre dev sync --dry-run
```

Adapter SDK CI recipes can generate `sdk-constraints.txt` and
`sdk-requirements.txt` in their `.core` checkout. These disposable install
inputs derive from `uv.lock` and adapter package metadata; they are ignored
at the checkout root and must not be committed as dependency authorities.

SDK mode exports constraints from the locked core graph before installing the
adapters and their declared dependencies. A conflicting SDK/core requirement
fails resolution instead of replacing the editable core or its pinned shared
dependencies. SDK-free mode omits adapter runtime dependencies; installing SDKs
and then requesting an SDK-free sync removes them through uv's exact core sync.
Stop tests and bridges using this environment before syncing. A failed or
interrupted installation can leave a partial environment; correct the cause and
repeat the same sync before testing. On Windows, a command running from the target
`.venv` prints the commands for execution after `medre.exe` exits.

### Work on adapters at any location

Use `--editable ALIAS=PATH` to replace a selected Git source with a local checkout:

```bash
uv run --no-sync medre dev sync matrix --editable matrix=/work/providers/matrix
uv run --no-sync medre dev test --editable matrix=/work/providers/matrix matrix -- -q
```

`dev test` uses the core environment's Python and runs pytest from the adapter
checkout, preserving that repository's pytest configuration and helpers. Put
MEDRE options before the adapter name; arguments after `--` belong to pytest.
Before pytest runs, it verifies the installed core and adapter are editable at
the selected paths; a stale or different installation requires repeating `dev sync`.
It does not install packages. Select SDKs with `dev sync --sdk` before running SDK
contracts; for the SDK-only Matrix selection, use
`dev test matrix -- -m "matrix_sdk and not local_integration and not soak and not live and not hardware and not docker" -v`.

For bench evidence, use `dev test --evidence-dir /private/run ALIAS -- ...` to
record that adapter's Git path, commit, binary dirty diff and working-tree status
before pytest starts. The destination can contain other stage artifacts; adapter
evidence files are exclusively created, so use a new `--evidence-dir` for a new
run. The binary dirty diff is capped at 1 MiB; a larger diff ends with an explicit
truncation marker. Git lookup failures stop execution; probe timeouts exit 124.
Keep untracked source files separately if the status lists them.

To remember a selection, create `.medre-dev.yaml` in the core checkout; Git ignores
this local profile. Paths inside it are relative to the profile, so different
repository layouts do not affect commands:

```yaml
adapters: [matrix, meshcore]
sdk: false
editable:
  matrix: /work/providers/matrix
  meshcore: /another/location/meshcore
# sources: /private/dev-sources.yaml
```

On Windows, use forward slashes such as `C:/work/providers/matrix`, or
single-quote backslash paths in YAML so backslashes are not parsed as escapes.

Then run `uv run --no-sync medre dev sync` and
`uv run --no-sync medre dev test matrix -- -q`. CLI selections override the
profile's adapter list; `--sdk` / `--no-sdk` override its mode, and `--editable`
overrides its paths. `adapters: []` selects a core-only environment. A standalone
uv-tool installation can also run `medre dev sync --project /work/medre`; the
checkout environment is separate from the tool environment. `--profile PATH`
selects a profile outside the checkout; the default local profile is never
created implicitly. The profile shape is published in
[dev-environment.schema.json](../schemas/dev-environment.schema.json).

For custom Git revisions or third-party adapters, pass `--sources PATH` (or set
`sources` in the profile) using the [source catalog format](../ops/package-management.md#choose-your-own-sources).
Only this explicitly selected catalog overrides the CI snapshot defaults;
operator source preferences do not silently affect compatibility tests. A null
alias removes it. Full SHAs retain repeatability; candidate branches and local
edits are experiments, not evidence for the committed CI pair. Every editable
checkout is validated against its selected distribution before synchronization.

For a reproducible bridge deployment, use a separate
[locked deployment project](../ops/adapter-installation.md). `dev sync` does not
create a combined adapter lock. Adapter metadata declares eligible SDK versions.
Capture the resolved SDK versions separately when recording qualification evidence.
Use the coordinated-change policy below to qualify and land exact candidate pairs.

## Change Dependencies

For changes spanning core and adapters, follow
[coordinated changes](coordinated-changes.md): qualify candidate pairs with
explicit SHAs, land compatible dependencies first, then refresh the committed
snapshot and run `python scripts/ci/adapter_matrix.py --check-merged`.

Declare core dependencies in MEDRE and SDK requirements in each adapter's
`pyproject.toml`. An adapter can publish a compatibility range bounded by its
qualified floor and release series. Exercise the floor and the default
resolution when qualifying a new range.
`uv.lock` records the resolved graph and artifacts. Commit metadata and lockfile
changes together:

```bash
# After editing a dependency requirement in pyproject.toml
uv lock
uv lock --check
uv sync --locked --extra dev
uv run --no-sync medre dev sync --sdk lxmf
```

For an intentional transitive update, use `uv lock --upgrade-package <package>`
and inspect the resulting graph. Avoid a blanket upgrade as part of an unrelated
change. Update the declared requirement when the supported SDK versions change.
Run that SDK's contract tests and
the affected behavioral tests; see [testing.md](testing.md).

CI uses `uv sync --locked` to reject stale or missing lockfiles. `--frozen` skips
the freshness check and is not the CI installation policy. `uv pip install`
uses uv's pip-compatible interface and does not consume the project lockfile.
See uv's [locking and syncing documentation](https://docs.astral.sh/uv/concepts/projects/sync/)
for those distinctions.

## Build and Verify Packages

```bash
uv sync --locked --extra dev
uv build
uv run --no-sync python scripts/check_installed_package.py
```

To reuse a built wheel, pass its path to `scripts/check_installed_package.py`
with `--wheel`.

`uv build` uses the declared setuptools backend; it does not change the package
format. The proof helper uses the pinned build frontend/backend in the developer
environment, then installs only the wheel and core dependencies with pip into a
separate temporary environment. Keeping that consumer path independent of uv
checks that the package works outside its checkout and that optional SDKs do not
leak into a core install. The proof requires network access.

### Qualify released-artifact continuity

`scripts/verify_released_artifact_continuity.py` qualifies released artifacts
against the current build: an actual medre 0.1.0-created stopped database is
reopened by a clean candidate wheel with stable event, reference, receipt and
delivery identities, and the published Meshtastic 0.1.1 adapter wheel is
bridged at the core floor read from its own wheel metadata. It consumes
sha256-pinned published wheels from a local cache:

```bash
mkdir -p ~/.cache/medre-review-venvs/slice3-d/artifacts
python -m pip download --no-deps \
    -d ~/.cache/medre-review-venvs/slice3-d/artifacts medre==0.1.0
python -m pip download --no-deps \
    -d ~/.cache/medre-review-venvs/slice3-d/artifacts medre-adapter-meshtastic==0.1.1
python scripts/verify_released_artifact_continuity.py --require-artifacts
```

`pytest tests/test_released_artifact_continuity.py` runs the same scenarios and
skips cleanly while the cache is absent; a populated cache makes every run a
real qualification, and a cached file whose digest differs from the pinned
published artifact fails instead of passing. Throwaway installs need network
access; no credentials or radio state participate. The report records the
candidate Git revision and dirty-worktree flag (not a digest of unpublished
changes), plus the built wheel digest. D-0 compares persisted state and
catalog stamps; it does not instrument migration-function invocation. D-1
installs the two released wheels together and runs `pip check` before probing
the installed package.

## Existing pip Environments

An activated pip virtual environment can continue to use:

```bash
python -m pip install -e ".[dev]" -e /path/to/lxmf-provider
cd /path/to/lxmf-provider
python -m pytest tests/test_lxmf_sdk_contract.py -m lxmf_sdk -v
```

pip uses package requirements, not `uv.lock`, so transitive versions can differ
from the locked checkout workflow. When switching an existing environment to uv,
let `uv sync --locked` reconcile `.venv` and select the dev extra, then install the required adapter distributions. Keep
unrelated applications in their own environments.

## Independent test ownership

Run protocol and SDK tests from the owning adapter checkout with the same
Python environment. Each repository has its own pytest settings and helpers.
Core keeps cross-adapter routing/lifecycle checks. See
[external adapters](external-adapters.md) for the CI compatibility snapshot.
The installed-package proof defaults to core alone. Supply repeated
`--adapter-wheel PATH` arguments, including Matrix and Meshtastic wheels, to
also exercise the sample bridge entirely from installed artifacts.

## Qualify coordinated adapter candidates

The Tests and Coverage and Docker Integration workflows accept an optional
`adapter_refs` JSON object through manual dispatch. Supply every transport in
`.github/adapter-compatibility.json`, each mapped to its exact candidate commit
SHA. The selected workflow ref supplies the core revision. The workflow logs the
resolved snapshot before installing adapters; adapter repositories and tier
selection still come from the compatibility manifest.

This input selects a temporary qualification snapshot. It does not edit the
compatibility manifest, its packaged copy, or the merged-pin guard. Candidate
refs cannot be combined with merged/local verification or pin promotion.
Normal pull-request and push runs continue to qualify the committed pins.
After coordinated changes land, promote their actual merged adapter commits
and rerun qualification against those committed pins.

For a qualification decision, pass `--require-artifacts` to the released-artifact
continuity driver. Without it a missing local cache reports `skipped`, not a
qualified result. The two scenarios use separate fresh child directories; do
not reuse a populated sandbox. The reopen verdict compares persisted state
and schema stamps, not an instrumented count of migration function calls.
