# Installing external adapters: PyPI, Git, and local sources

For a first installation, follow [Getting Started](getting-started.md).
For a persistent CLI with `medre adapters install` and `medre update`, see
[package management](package-management.md). This reference covers source choices,
reproducibility, and adapter ownership.

**Adapter discovery is source-agnostic.** MEDRE loads installed Python
`medre.adapters` entry points. An adapter does not need to be on PyPI, hosted
on GitHub, or maintained by the MEDRE organization. Any trusted distribution
that installs a valid entry point is eligible.

MEDRE **does not** clone repositories, run a package manager, or install
third-party code while loading a configuration or starting the runtime. Explicit
package-management commands delegate installation to uv.
Package installation is an explicit **deployment** operation, separate from
runtime YAML. This is intentional: unattended installations would run arbitrary
build code with the operator's permissions and change a running environment.

## Recommended: one locked deployment project per bridge

Declare the core and the adapters your bridge needs in a deployment
`pyproject.toml` and commit that file **and its `uv.lock`**. The distribution
name belongs in dependencies; the source belongs in `tool.uv.sources`.

A bridge using MEDRE, Matrix, and MeshCore directly from Git can use
(replace example commits with real **full commit SHAs**):

Matrix requires Python 3.12+ for its durable sync backend. Core and adapters
whose package metadata permits it can run on Python 3.11.

```toml
[project]
name = "my-medre-bridge"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
  "medre",
  "medre-adapter-matrix[e2e]",
  "medre-adapter-meshcore",
]

[tool.uv.sources]
medre = { git = "https://github.com/jeremiah-k/medre.git", rev = "FULL_MEDRE_COMMIT_SHA" }
medre-adapter-matrix = { git = "https://github.com/jeremiah-k/medre-adapter-matrix.git", rev = "FULL_MATRIX_COMMIT_SHA" }
medre-adapter-meshcore = { git = "https://github.com/jeremiah-k/medre-adapter-meshcore.git", rev = "FULL_MESHCORE_COMMIT_SHA" }
```

When an adapter is published on an index, omit its entry from
`tool.uv.sources` to use that index. Keep the entry when testing a pre-release
Git revision; an index package cannot be assumed to exist.

To use a locally checked-out adapter instead, replace the Matrix line
**inside the existing `tool.uv.sources` table** (do not add a second table):

```toml
medre-adapter-matrix = { path = "/path/to/matrix-provider", editable = true }
```

Run `uv lock` to resolve the complete dependency graph, then `uv sync --locked`
for reproducible installs. From the project directory, validate the adapters
and configuration without starting a native connection:

```bash
uv run --locked medre adapters check --config bridge.yaml
uv run --locked medre config check --config bridge.yaml
```

For a private Git repository, uv also accepts authenticated SSH Git URLs;
use your SSH agent or credential helper, not credentials embedded in committed
URLs. Avoid moving branches or tags as reproducibility boundaries: pin a full
commit SHA, review it, and commit the resolved `uv.lock`.

`uv sync` manages the deployment environment. Avoid following it with ad hoc
`pip install` or `uv pip install` commands: a later sync can remove unmanaged
packages. Developer checkouts may use `uv` editable path sources.

## Standard pip / existing virtual environments

No uv-specific feature is needed to install a Git adapter. Python installers
accept [direct URL requirements](https://pip.pypa.io/en/stable/topics/vcs-support/):

```bash
python -m pip install \
  'medre @ git+https://github.com/jeremiah-k/medre.git@FULL_MEDRE_COMMIT_SHA' \
  'medre-adapter-matrix[e2e] @ git+https://github.com/jeremiah-k/medre-adapter-matrix.git@FULL_MATRIX_COMMIT_SHA'
```

Or from a local checkout:

```bash
python -m pip install -e /path/to/medre -e /path/to/matrix-provider
```

Published distributions, such as `medre-adapter-matrix`, install from an index
like any other Python package. Git direct URLs, local checkouts, other indexes
and wheel files remain supported. For pip deployments, use a reviewed, pinned requirements
file with a constraints/lock workflow appropriate for your deployment.

The named adapter must be installed **in the same Python environment as
MEDRE**. Restart MEDRE after changing installed distributions; adapter
discovery is process-static. This is ordinary Python packaging, not a MEDRE
repository-download protocol.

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

## Configuration and preflight

Runtime YAML declares **transport types and instances**, not package URLs:

```yaml
adapters:
  matrix:
    bot:
      enabled: true
      # ... Matrix credentials and options ...
  meshcore:
    radio:
      enabled: true
      # ... radio connection options ...
```

In a live configuration, the transport name selects the adapter and
`connection_type`, where available, selects how it connects, such as TCP, serial,
or Bluetooth. Set `adapter_kind: fake` only for a simulated adapter.

`medre config sample` builds an offline demo from installed adapters that
provide fake samples. With one contribution it creates two sample connections.
With none it prints an empty, valid config and explains how to add a sample.
For a live bridge, follow the [transport setup guides](transport-setup/README.md)
and use `medre config native` where guided setup is available.

Broken entry points are reported as `broken`, separately from `missing`,
including the actual adapter distribution name and entry-point reference.
Repair or uninstall those distributions and restart MEDRE. Help and unrelated
healthy adapters remain usable; configuring a broken adapter fails with a
configuration error.

Optional CLI contribution errors appear as `broken CLI contribution`. Core
omits the failed command tree while preserving help, version, healthy adapter
commands, and runtime discovery. Preflight exits 2 until the contribution is
repaired; `medre adapters` also displays the registration error.

MEDRE does not assume that the `meshcore` transport comes from a PyPI package
named `medre-adapter-meshcore`: the adapter author chooses their distribution
name and advertises the `meshcore` entry point. This also supports community
adapters without a first-party allowlist or source registry.

```bash
medre adapters check --config bridge.yaml   # installed entry-point preflight
medre config check --config bridge.yaml     # full runtime config validation
medre run --config bridge.yaml              # no downloads at startup
```

The adapter preflight inspects declared transport groups, including disabled
instances (they still need config models from their adapter). It does **not** validate
credentials, SDK availability, or the remainder of the YAML configuration.
Use `medre adapters` to inspect the available adapter-owned SDK dependency
probes. An installed adapter can still report its SDK as unavailable (for
example, LXMF needs both the `LXMF` and `RNS` modules). `medre config check`
validates runtime configuration, and adapter startup verifies the live service.
A missing adapter is reported without loading any transport SDK or fetching a
package. Invalid config is reported separately from an absent config without
echoing config values in the adapter inventory.

## Offline readiness report

`medre readiness` composes the checks above into one read-only report:

```bash
medre readiness --config bridge.yaml          # short human summary
medre readiness --config bridge.yaml --json   # machine-readable report
```

Per compatibility-snapshot adapter it lists the pinned repository revision,
the declared distribution, and whether that distribution is installed and
registered — every adapter appears, installed or not. Per configured adapter
it reports the adapter and SDK distribution states, whether the configuration
is valid, and whether the offline preflight passed, with typed reasons when
something is blocked. The command contacts nothing and writes nothing; it
exits 0 whenever it produces a report, so an installation with zero adapters
installed is a report, not an error.

Offline results never establish runtime readiness, native acceptance, or
recipient verification: the report states this boundary in its own output.
Install or repair adapters with the guidance in this document, validate with
`medre config check`, preview routing with `medre routes plan`, and qualify
native delivery separately.

## Adapter author contract

A third-party Python distribution must declare:

```toml
[project]
name = "community-radio-adapter"
version = "0.1.0"
dependencies = ["medre>=0.1.0"]

[project.entry-points."medre.adapters"]
community_radio = "community_radio.plugin:adapter_spec"
```

`adapter_spec()` is a zero-argument factory returning MEDRE's `AdapterSpec`
with `transport="community_radio"`. Only the entry-point name must match the
runtime transport name; repository names, import names, and distributions are
independent. No global registry edit is needed. See
[adapter authoring](../dev/adapter-authoring.md) for the lifecycle and event
contracts. Adapters are executable third-party code: install only packages
and revisions you trust.

## Why this differs from MMRelay community plugins

MMRelay historically clones configured repositories, validates refs, installs
requirements, keeps an install-state cache, and loads modules from plugin
folders during the startup workflow. MEDRE intentionally delegates that entire
dependency-management problem to mature Python tooling (`uv`, `pip`, package
metadata and lockfiles), then uses entry points for discovery. This avoids
inventing a second Git/package resolver and supports private Git servers,
package indexes, local workspaces, and community distribution conventions.

## Package ownership

MEDRE core has no transport SDK extras. Install adapter distributions from
PyPI, Git revisions, or local paths in a deployment project, then lock the
complete environment with uv. The adapter package's own dependencies bring
in its SDK. Matrix includes its crypto backend; `medre-adapter-matrix[e2e]`
remains a compatible install spelling. Configure encryption policy separately.

For development, install adapter repos as editable packages with a local
`pyproject.toml` deployment manifest or run `uv pip install -e` for each after
`uv sync` of MEDRE's core `dev` dependencies. SDK-free fakes belong to the
corresponding adapter distribution and are not a feature of a core-only install.
