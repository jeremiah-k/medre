# Release Checklist

Cutting a MEDRE release publishes a core distribution, a container image, and
release notes that agree with each other. Work through these checks before
publishing the tag, and record the artifact identities in the release notes.
The [change process](change-process.md) describes how release notes are
assembled; the [versioning policy](versioning-policy.md) describes the
version identities a release touches.

## Before tagging

### Version and tag agree

`pyproject.toml` is the authority for the distribution version. The release
tag must encode `project.version` exactly — a public PEP 440 version in the
project's three-component namespace: a release segment with optional
`a`/`b`/`rc` pre-release, `.post`, or `.dev` suffixes, optionally prefixed
by `v` on the tag; local versions are refused — and
the Helm chart's `appVersion` must equal the same version in every release: the
publishing workflows validate the tag against both files and fail the
release on a mismatch, and the chart parity suite pins the equality in CI.
A release-prep change that bumps `project.version` therefore bumps
`deploy/helm/medre/Chart.yaml` in the same change. Validate all three
before tagging:

```bash
python scripts/ci/validate_release_version.py --tag <release-tag>
```

### Schema freeze digests pass

The 0.1.0 freeze manifest (`docs/schemas/v0.1.0.freeze.json`) pins the bytes
of every published schema, and the guard test re-verifies both the manifest
digest and each pinned file. Run it before tagging:

```bash
uv run --no-sync pytest tests/test_schema_freeze_010.py -q
```

Adding or changing an exported schema is a reviewed, additive decision: pin
the new file's digest in `POST_RELEASE_SCHEMA_FILES` in
`tests/test_schema_freeze_010.py` with a justification, and do not edit the
0.1.0 manifest itself. Changing a file already listed in the manifest
requires an explicit supported-version decision.

### Compatibility manifest names merged adapters

`.github/adapter-compatibility.json` must reference full commits that have
landed on each adapter repository's default branch, not candidate or branch
refs. The ancestry gate fails closed on unmerged refs:

```bash
python scripts/ci/adapter_matrix.py --check-merged
```

[Coordinated changes](coordinated-changes.md) owns the merge order: adapter
PRs merge first, core's manifest is updated to the landed commits, then core
merges. Review the manifest diff as part of the release.

### Documentation guards pass

The docs-surface tests keep the operator and developer pages honest and keep
the command reference aligned with the CLI. Run the guards CI runs:

```bash
uv run --no-sync pytest tests/test_docs_spec_structure.py \
  tests/test_docs_links.py tests/test_docs_navigation_contract.py \
  tests/test_docs_command_surface.py -q
```

### Release notes carry the facts

Generate release notes from the merged PRs and review them for missing
migration instructions, compatibility changes, and qualification limits (see
the [change process](change-process.md)). Fold useful unreleased notes from
`docs/changes/unreleased.md` into the versioned summary page under
`docs/changes/`, then clear the fragments. Record exact artifact identities:
the tag, the PyPI distribution version, and the container image tag and
digest.

## After publishing

### Container image provenance

The Docker image workflow builds and publishes `ghcr.io/jeremiah-k/medre`
from the release. Verify the published tag resolves and record its digest in
the release notes:

```bash
docker buildx imagetools inspect ghcr.io/jeremiah-k/medre:<tag>
```

Published images are `linux/amd64` only; [docker.md](../ops/docker.md)
carries the architecture note operators need. The Helm chart's probes run
`medre probe`, so an image built from a release that predates the probe
command cannot serve chart deployments; the
[Kubernetes guide](../ops/kubernetes.md) states the first usable tag.

### PyPI distribution

The PyPI workflow publishes on release publication through trusted (OIDC)
publishing, with the tag↔version validation as a gate. Confirm the
distribution resolves under the expected version before announcing the
release.

## Adapter releases

Adapters release independently of core. Before tagging an adapter:

- The adapter's `pyproject.toml` version equals its release tag, and any
  dependency on `medre` names the first core release that provides every
  field the adapter declares (see the
  [versioning policy](versioning-policy.md)).
- The adapter registration declares its adapter API version as a literal; an
  adapter that needs a newer core raises its minimum `medre` dependency
  rather than relying on the API version alone.
- Core's compatibility manifest is updated to the adapter's landed
  default-branch commit after its merge, following
  [coordinated changes](coordinated-changes.md).
- Qualification evidence for the transports the adapter claims is recorded
  with exact revisions, including the hardware, live, or soak lanes the
  adapter's documentation relies on.
