# Contributing

Read [AGENTS.md](AGENTS.md) first: it describes the repository layout, the
build and test commands, the coding style, and the testing guidelines that
reviews enforce. Development setup lives in
[docs/dev/environment.md](docs/dev/environment.md), and the documentation
style guide in [docs/dev/documentation-style.md](docs/dev/documentation-style.md).

## Branches and commits

- Work on a short, lowercase, hyphenated branch named after its concern, for
  example `fix/lxmf-replay-keys` or `docs/spec-index`.
- One concern per commit. Write subjects as scoped conventional summaries in
  lowercase imperative form, for example `feat(adapters): ...` or
  `refactor(diagnostics): ...`. No ticket numbers in subjects.
- Commit bodies state the behavior, the evidence, and the why, wrapped near
  72 characters. Describe the code's standing behavior rather than the
  journey to it.
- A runtime behavior change brings its `docs/spec` page, schema updates where
  applicable, and tests in the same commit, respecting the published schema
  freeze; see the [release checklist](docs/dev/release-checklist.md) for the
  freeze mechanics.

## Local checks

Run the checks for the code you touched rather than the whole suite; CI runs
the full matrix on every pull request.

- `uv sync --locked --extra dev` once per checkout, then
  `uv run --no-sync pytest <file or -k selection> -q` for the targeted tests.
- `uv run --no-sync python -m compileall -q src tests` when module layout or
  packaging changed.
- `.trunk/trunk check --fix` for formatting and supported lint fixes; CI runs
  `.trunk/trunk check --all --no-fix --ci` as the gate.
- `uv run --no-sync medre smoke --json` for CLI-visible changes.

Pull requests describe the behavior change, list the tests run, and call out
the gated tiers (live, docker, hardware, soak) that were not run. Avoid fixed
sleeps in tests; use deterministic hooks or
`tests/helpers/async_utils.py::wait_until`.

## Adding an adapter

[docs/dev/adapter-authoring.md](docs/dev/adapter-authoring.md) is the guide.
In short: build the SDK-free fake first, declare capabilities honestly in the
transport profile's `*-capabilities.json`, register the adapter through the
`medre.adapters` entry point with a literal API version declaration
([adapter-registration.md](docs/dev/adapter-registration.md)), document the
transport under `docs/spec/transport-profiles/`, and add the repository to
`.github/adapter-compatibility.json` only after its merge onto the default
branch ([coordinated changes](docs/dev/coordinated-changes.md)).

## Proposing a contract change

Contracts are the normative pages under `docs/spec/`, the JSON Schemas under
`docs/schemas/`, and the compatibility manifest. Propose changes through a
pull request that updates the specification page, the schema, and the tests
together (see the [change process](docs/dev/change-process.md)). Frozen
artifacts from the published 0.1.0 baseline are not rewritten; post-release
schema exports go through the reviewed digest pin described in the
[release checklist](docs/dev/release-checklist.md). Breaking interface
changes require a coordinated adapter API version change and qualifying
adapters, per the [versioning policy](docs/dev/versioning-policy.md).
