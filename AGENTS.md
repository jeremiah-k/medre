# Repository Guidelines

## Project Structure & Module Organization

MEDRE is a Python 3.11+ package under `src/medre`. Core routing, storage,
planning, lifecycle, evidence, and replay code is in `src/medre/core`; runtime
assembly is in `src/medre/runtime`; CLI commands are in `src/medre/cli`;
adapters are in `src/medre/adapters`; configuration is in `src/medre/config`.
Tests live in `tests/`, with helpers in `tests/helpers`, fixtures in
`tests/fixtures`, Docker tests in `tests/integration`, and domain
suites in `tests/conformance`, `tests/lifecycle`, and `tests/operational`.
Docs are split into `docs/spec`, `docs/ops`, `docs/dev`, `docs/schemas`, and
`docs/changes`. Example configs are in `examples/configs`.

## Repository Skills

- Draft, review, or troubleshoot operator routes with [medre-configure](skills/medre-configure/SKILL.md).
- Change core behavior or shared contracts with [medre-core-development](skills/medre-core-development/SKILL.md).

## Build, Test, and Development Commands

- `.trunk/trunk check --fix --all`: format and apply supported lint fixes.
- `.trunk/trunk check --all --no-fix --ci`: run the same quality gate as CI.
- `.trunk/trunk upgrade`: intentional tool refresh only; review pin changes,
  then fix and check before committing.
- `uv sync --locked --extra dev`: install the editable package with pytest and dev
  dependencies.
- Before compatibility tests, run `uv run --no-sync medre dev check` in the
  checkout under test. Restore failures with `medre dev sync` using the same
  selection. See [worktree setup](docs/dev/environment.md#install-external-adapters-for-development).
- `uv run --no-sync pytest -q`: run the default suite; service, hardware, optional
  SDK, local integration, and soak tiers are deselected by default.
- `uv run --no-sync pytest tests/test_pipeline_delivery.py -v`: run a targeted
  file while developing.
- `uv run --no-sync python -m compileall -q src tests`: verify Python files compile.
- `uv run --no-sync medre smoke --json`: run the Docker-free smoke path through
  the CLI.
- `uv run --no-sync pytest -m docker -v` or `-m live -v --tb=short`: run gated
  tiers when prerequisites exist.

When changing dependencies, extras, or packaging, read
`docs/dev/environment.md`. Select all required extras on each sync; keep
`pyproject.toml` and `uv.lock` changes in the same commit. After pulling dependency
changes, sync before using `--no-sync`.

## Coding Style & Naming Conventions

Use 4-space indentation, type annotations for public surfaces, and nearby
dataclass/msgspec-style models where they already exist. Modules, functions,
fixtures, and variables use `snake_case`; classes use `PascalCase`; constants
use `UPPER_SNAKE_CASE`. Keep docs in ATX Markdown, wrap prose near 88 columns
where practical, and reserve RFC 2119 terms for `docs/spec`. Black targets Python 3.11; Python lint and formatting policy lives in
`pyproject.toml`, and tool versions live in `.trunk/trunk.yaml`. Use the committed
launcher so local runs and CI use the same tools. Preserve frozen schema bytes.

## Testing Guidelines

Use pytest function style for new tests; `asyncio_mode` is `auto`, so async
decorators are usually unnecessary. Name files `test_*.py` and split by
behavioral domain. Keep test files below the 1,500-line hard ceiling and prefer
a new file before extending one near 1,200 lines. Avoid fixed sleeps; use
deterministic hooks or `tests/helpers/async_utils.py::wait_until`.

## Commit & Pull Request Guidelines

Recent history uses short imperative summaries, often with scoped prefixes such
as `feat(adapters): ...` or `refactor(diagnostics): ...`. Keep commits focused.
Runtime semantic changes require the relevant `docs/spec` page, schema updates
in `docs/schemas` where applicable, and tests in the same change. Respect the
published schema freeze. PR descriptions carry behavior and release impact;
optional operator or coordinated-release notes use descriptive filenames. PRs
should describe behavior, list tests run, call out gated tests not run, and
include CLI output when operator-facing behavior changes.

## Security & Configuration Tips

Never commit Matrix tokens, radio identity files, private keys, SQLite state, or
local environment files. Use `MEDRE_ADAPTER__<TOKEN>__<FIELD>` environment
overrides for runtime secrets and keep generated configs outside version
control unless they are sanitized examples.
