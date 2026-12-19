# Family version level guard

The medre family ships one distribution level at a time. The family level is
the major.minor of core's own `project.version`, and no adapter pinned in
`.github/adapter-compatibility.json` may announce a version outside that
level. The guard is mechanical: `scripts/ci/check_family_versions.py` reads
each pinned adapter's `pyproject.toml` at exactly the manifest's full commit
SHA through the GitHub contents API, compares the levels against core's, and
fails listing every violation. Nothing is cached between runs and no moving
ref is consulted; the manifest pins are the only source of truth.

## The rule

- With no train marker present, every pinned adapter's version must match
  core's major.minor exactly.
- An adapter above core's level is an unauthorized family bump: it fails
  unless the train marker authorizes that level, and even then it may not
  exceed the authorized level.
- An adapter below core's level is a straggler outside the family contract
  and fails the same check.
- A train marker whose authorized level does not exceed core's own level is
  stale and fails the check; the owner removes the consumed marker file once
  core reaches the authorized level.

## The train marker

The marker is `.github/family-train-marker.json`:

```json
{
  "authorized_level": "0.4",
  "authorized_by": "jeremiah-k",
  "date": "2027-01-15"
}
```

All three fields are required and no others are accepted. `authorized_level`
is a bare `major.minor` level; `authorized_by` names the authorizing owner;
`date` is the calendar date of the authorization. The marker file is written
by the owner at train authorization, reviewed like any other change to core,
and deleted when core's own version reaches the authorized level. No code
path in any family repository creates, updates, or deletes it; scripts only
read it, and an absent file means strict level equality.

## Where it runs

- CI: the `adapter-merge-gate` job of `.github/workflows/test-and-coverage.yml`
  runs the guard on every push to `main` and every pull request targeting
  `main` or a `**-review` branch, so an unauthorized family bump fails red
  before review concludes.
- Locally, as a lane gate:

  ```bash
  uv run --no-project --python 3.13 python scripts/ci/check_family_versions.py
  ```

  The command needs an authenticated `gh` (`GH_TOKEN` in CI) and nothing
  else; it performs one read per pinned adapter and exits nonzero with
  `::error::` diagnostics on any violation.
