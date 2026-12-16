# Testing Guide

For end-to-end bench messages across every installed adapter, use the
[cross-adapter campaign](live-validation/adapter-campaign.md). It combines
native peer commands, durable MEDRE evidence, and independent far-side receipt
for the campaign's seven transports, with an explicit partial-run option for
smaller labs.

This guide covers testing patterns, rules, and conventions for the MEDRE
project. It is the authoritative reference for how tests are written, what
each test tier proves, and how to run the suite.

Adapter packages may supply a fake adapter that exercises the full pipeline. The
default marker policy excludes live, Docker, hardware, optional SDK, local
integration, and soak tiers. The full default suite can exceed ten minutes;
use affected files during development and CI for broad verification. Collection
reports the selected and deselected counts for the checkout being tested.
Set up the [development environment](environment.md) before using the commands
below. See the [README](../../README.md) for project context and the
[Operator Workflows](../ops/operator-workflows.md) for bridge-specific test
commands.

For real devices, follow the [short hardware iteration sequence](live-validation/short-iterations.md).
It records independent RF observations separately from durable admission and
SDK acceptance, with focused repeats before endurance runs.

Native adapter suites live in their independent repositories. Configure local
checkout paths in `.medre-dev.yaml`, then run
`uv run --no-sync medre dev test ALIAS -- PYTEST_ARGUMENTS` from core. This uses
the adapter's pytest configuration without assuming sibling checkouts; see the
[development environment](environment.md#work-on-adapters-at-any-location).
Core retains cross-adapter, lifecycle, routing, and Docker integration suites.
See [adapter installation](../ops/adapter-installation.md) for deployment sources
and [short hardware iterations](live-validation/short-iterations.md)
for coordinated bench setup.

## Adapter-free and compatibility ownership

`uv run --no-sync pytest tests/ --core-only -q` runs all adapter-free modules.
CI uses a core-only environment for this tier on Linux, macOS, and Windows.
There is no positive file allowlist: new modules belong to this tier by default.
A module requiring installed adapters declares
`# medre-test-tier: compatibility` within its first ten lines. A containing
`conftest.py` can declare an entire adapter-dependent suite before pytest
imports that conftest. Mixed modules should be split when practical so generic
contracts can run in the core tier.

A static import walk follows local test helpers and rejects undeclared imports
of adapter-owned MEDRE modules before collection. It also recognizes relative helper imports and literal
dynamic imports. Adapter fixtures, native source audits, metadata assertions,
and source-example smoke sessions require explicit compatibility ownership;
these dependencies cannot all be inferred from imports. The compatibility job
still runs the complete suite with its resolved adapter snapshot. No tests are
removed from that job.

### Core-only CI sharding

The Windows core-only job uses eight independent, zero-based test shards; Linux
and macOS run one complete shard. The tests themselves are unchanged. Each job
collects the adapter-free tier normally and then assigns complete test modules
using largest-first balancing by collected test count. Tests are never selected
by a hardcoded allowlist, and each collected test is assigned to exactly one
shard. Platform-specific collection is handled per runner; an empty shard
fails explicitly rather than silently passing.

For local debugging or reproducing one Windows job:

```bash
uv run --no-sync python -m pytest tests/ --core-only \
  --core-shard 3 --core-shards 8 -q -ra
```

`--core-shard` and `--core-shards` must be provided together and require
`--core-only`; without them, the full suite runs as before. The compatibility
matrix still runs unsharded with the exact pinned adapters. Only shard zero
repeats the installed-wheel proof because its result is independent of which
tests the other shards execute.

This reduces **wall-clock latency** for Windows without removing tests or
pretending that disk-backed SQLite setup is mocked. Long fixture setup on a
particular runner should still be diagnosed using `--durations=20` and Windows
filesystem/process profiling. The core-only job has a 10-minute safety limit;
all shards must pass for the matrix to pass.

The compatibility manifest owns distribution identity and SDK extras for core
contracts, Docker integration, and standalone adapter SDK CI. Standalone adapter
jobs report the exact core/adapter SHA pair they tested. Core CI's pinned pair
is authoritative; an adapter's green test against a moving core baseline does
not qualify a different pair.

## File Size Limits

> **Agent responsibility**: Before adding tests to any file, check its current
> line count (`wc -l <file>`). If the file is anywhere near 1,500 lines, create
> a new file instead. Anything over 1,500 lines causes CI to fail
> (`test_no_file_exceeds_1500_lines`). When in doubt, start a new file.

**Target: < 1,200 lines per test file.** Hard ceiling: 1,500 lines unless
explicitly justified in the file and in this guide.

Split files by behavioral domain, not by "coverage" or "misc". When a domain
file approaches the target, split it by subdomain following the procedure in
the [Splitting procedure](#splitting-procedure) section below.

### Size enforcement

There is **no oversized-test allowlist**. Every `test_*.py` file stays at
or below **1,500 lines** (`MAX_LINES`). The target remains below 1,200 lines.
If a file approaches the hard cap, split it by behavioral domain following
the procedure in the [Splitting procedure](#splitting-procedure) section.
Past splits are recoverable from Git history; deleted monoliths are tracked
by `DELETED_MONOLITHS` in `tests/test_test_suite_structure.py`.

### Splitting procedure

1. Identify distinct subdomains in the file (e.g., delivery vs. failure
   taxonomy vs. fanout for pipeline tests).
2. Create new `test_<module>_<subdomain>.py` files.
3. Move the relevant test functions, fixtures, and imports. Keep shared
   helpers in `tests/helpers/` if needed by multiple files.
4. Run `uv run --no-sync pytest tests/test_<module>_<subdomain>.py -q` to
   confirm the split tests pass.
5. Delete the moved code from the original file.
6. Run the full suite to confirm nothing is broken:
   `uv run --no-sync pytest -q`.

## Test Style

### Use pytest function style for new tests

New tests use pytest function style (module-level `async def` or `def`),
not `unittest.TestCase`. Existing `TestCase` classes are acceptable as-is
but should not be extended with new test methods.

```python
# Preferred: pytest async function
async def test_adapter_delivers_event(fake_adapter, canonical_event):
    result = await fake_adapter.deliver(canonical_event)
    assert result.status == "success"


# Existing pattern: TestCase classes (do not extend with new methods)
class TestLegacyStorage(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStorage()
```

### Keep tests executable

Every collected test should exercise an executable contract. Do not use
`pass`/ellipsis-only test functions as placeholders for future, manual, or
hardware work. Record unexecuted work in the known-limitations authority and
add the test when there is an executable path to assert.

### Use pytest fixtures over setUp/tearDown

Prefer pytest fixtures for test setup and teardown. Fixtures are composable,
support async natively, and have explicit scoping.

```python
@pytest.fixture
async def storage(tmp_path):
    store = SqliteStorage(db_path=tmp_path / "test.db")
    await store.start()
    yield store
    await store.stop()


async def test_event_round_trip(storage):
    event = make_test_event()
    await storage.put(event)
    retrieved = await storage.get(event.event_id)
    assert retrieved is not None
```

### asyncio_mode = "auto"

The project uses `asyncio_mode = "auto"` in `pyproject.toml`. Most async test
functions do not need an explicit `@pytest.mark.asyncio` decorator. Add the
decorator only when the auto-detection fails (rare, usually with parametrized
generators).

## Avoiding Fixed Sleeps

Never use fixed sleeps directly in tests; use `wait_until()` or deterministic
hooks (`asyncio.Event`, mock callbacks).

### Use `wait_until()` for polling conditions

`wait_until()` (from `tests/helpers/async_utils.py`) polls a condition with a
short interval and a bounded timeout. It fails loudly if the condition is not
met within the timeout, rather than silently passing.

```python
from tests.helpers.async_utils import wait_until

# CORRECT: deterministic polling
async def test_delivery_propagates(adapter, event):
    await adapter.simulate_inbound(event)
    await wait_until(lambda: len(adapter.delivered_payloads) >= 1)
    assert adapter.delivered_payloads[0].text == "expected"

# WRONG: fixed sleep
async def test_delivery_propagates_bad(adapter, event):
    await adapter.simulate_inbound(event)
    await asyncio.sleep(0.3)  # nondeterministic, slow, fragile
    assert len(adapter.delivered_payloads) >= 1
```

### Use deterministic hooks where possible

For conditions that can be triggered by side effects, prefer mocking the side
effect or using `asyncio.Event` over polling:

```python
async def test_pipeline_processes_event(pipeline, event):
    processed = asyncio.Event()

    original_handle = pipeline.handle_ingress

    async def tracking_handle(*args, **kwargs):
        result = await original_handle(*args, **kwargs)
        processed.set()
        return result

    pipeline.handle_ingress = tracking_handle
    await pipeline.submit(event)
    await asyncio.wait_for(processed.wait(), timeout=2.0)
```

## Async Mocking Rules

Using the wrong mock type is the most common source of `RuntimeWarning:
coroutine was never awaited` and `ResourceWarning` noise in the test suite.

### Rule: match the mock type to the production call shape

| Production call                     | Mock type                         | Example                                   |
| ----------------------------------- | --------------------------------- | ----------------------------------------- |
| `await client.close()`              | `AsyncMock`                       | `client.close = AsyncMock()`              |
| `client.add_event_callback(fn)`     | `MagicMock` (never awaited)       | `client.add_event_callback = MagicMock()` |
| `await session.start()`             | `AsyncMock`                       | `session.start = AsyncMock()`             |
| `session.config` (attribute access) | Plain attribute or `PropertyMock` | `session.config = test_config`            |

If production code `await`s the callable, use `AsyncMock`. For everything
else, use `Mock` or `MagicMock`.

### Coroutine leak prevention in scheduler fakes

When faking scheduler submission helpers (`_submit_coro`,
`run_coroutine_threadsafe`, etc.), close passed coroutines before returning.
This prevents "coroutine was never awaited" warnings:

```python
from concurrent.futures import Future
import asyncio

def _submit_done(coro, loop=None):
    """Fake scheduler submit that closes the coroutine immediately."""
    if asyncio.iscoroutine(coro):
        coro.close()
    fut = Future()
    fut.set_result(None)
    return fut
```

### CancelledError handling in async fakes

Async fakes that simulate cancellation raise `asyncio.CancelledError`,
not return a value or raise a different exception. Tests that exercise
cancellation paths catch `CancelledError` explicitly:

```python
async def _cancel_immediately(*args, **kwargs):
    raise asyncio.CancelledError()
```

## Adapter/Bridge Test Tiers

Tests are classified into seven tiers based on what they honestly prove. Never
overclaim the evidence level of a test. If a test uses fake adapters, call it
"fake pipeline", not "docker" or "live".

| Tier | Label                   | What it proves                                                                         | How to test                                                                           |
| ---- | ----------------------- | -------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| 1    | `fake_pipeline`         | `PipelineRunner.handle_ingress()` works with direct `CanonicalEvent` injection         | Import `CanonicalEvent`, construct it, call `runner.handle_ingress()` directly        |
| 2    | `fake_adapter_callback` | `adapter.publish_inbound()` produces the same results as direct injection              | Use canonical callback injection; compare output with direct injection                |
| 3    | `wrapper_callback`      | Real adapter SDK callback (e.g., `_on_room_message`) bridges to fake target            | Mock the SDK, test the wrapper callback through the pipeline to a fake target adapter |
| 4    | `sdk_contract`          | Exact pinned optional SDK exposes the constructors, enums and callbacks MEDRE consumes | Dedicated `*_sdk` marker/job with the adapter extra installed                         |
| 5    | `local_integration`     | Real pinned SDK and MEDRE session run together against a deterministic local endpoint  | `@pytest.mark.local_integration` plus the adapter's `*_sdk` marker                    |
| 6    | `docker_sdk_boundary`   | Real SDK code paths work against containerized services (Synapse, meshtasticd)         | Docker Compose tests, gated by `@pytest.mark.docker`                                  |
| 7    | `live_network`          | Real adapter against real endpoint or hardware                                         | `@pytest.mark.live`; physical radios additionally use `@pytest.mark.hardware`         |

### Honest evidence reporting

- Installed-SDK contract tests validate package surfaces without claiming a
  network/service integration result.
- If a test uses Docker but not real hardware, label it **docker_sdk_boundary**
  (tier 6), not "live".
- If a test uses fake adapters but a real pipeline, label it **fake_pipeline**
  (tier 1) or **fake_adapter_callback** (tier 2), not "docker".
- If a test uses a real SDK but routes to a fake outbound target, label it
  **sdk_contract bridge smoke** (tier 4), not "live bridge". Reserve
  **local_integration** (tier 5) for a deterministic local endpoint and
  **docker_sdk_boundary** (tier 6) for tests that actually use a containerized
  service.

The `medre smoke --json` report includes an `evidence_level` field set to
`fake_bridge`. This is intentional. It does not overclaim.

### Soak is an endurance dimension

`soak` is intentionally **not** another evidence tier. It describes duration and
repetition at one of the tiers above. A soak test therefore needs to carry the
marker for the layer it exercises as well as `pytest.mark.soak`. Examples:

- `local_integration + meshcore_sdk + soak` means repeated real-SDK/local-node
  lifecycle and traffic without hardware.
- `hardware + live + meshtastic_sdk + soak` means repeated MEDRE lifecycle
  against a physical radio.
- A fake-only soak remains synthetic evidence regardless of duration.

The default suite excludes `local_integration` and `soak`. Pull requests run the
deterministic local-integration layer separately; local-integration soak jobs are
manual (`workflow_dispatch`) so they can be extended without making the normal
feedback loop unbounded.

## Storage Tests

### Persistent SQLite vs. in-memory behavior

Tests verify that SQLite and in-memory storage backends behave
consistently for core operations (put, get, list, delete) and that SQLite
persists across restarts while in-memory does not.

```python
async def test_sqlite_persists_across_restarts(tmp_path):
    db_path = tmp_path / "test.db"
    store = SqliteStorage(db_path=db_path)
    await store.start()
    await store.put(event)
    await store.stop()

    store2 = SqliteStorage(db_path=db_path)
    await store2.start()
    retrieved = await store2.get(event.event_id)
    assert retrieved is not None
    await store2.stop()
```

### Read-only inspect behavior

`medre inspect` commands are read-only. They open the database, query data,
print it, and close. They never modify the database. Tests for inspect
subcommands assert that the database content is unchanged after the
command runs.

### Schema version

The schema version (`_EXPECTED_SCHEMA_VERSION`) is 1. The tagged 0.1.0 SQL
snapshot identifies the released baseline; the version stamp alone is not a
compatibility proof. Tests cover exact catalog validation, the declared additive
predecessors, and refusal of unsupported layouts. Published storage changes need
the compatibility review described in the [versioning policy](versioning-policy.md).

The schema stamp is not a compatibility proof; column-shape and complete catalog validation guard against unsupported databases. Tests verify that:

- A fresh database starts with `schema_version == 1` in `_medre_schema_meta`.
- A database that reports the correct version but is missing required columns (unsupported catalog) raises `PreReleaseSchemaMismatchError`, not a generic `StorageInitializationError` (tested in `test_prerelease_storage_reset.py`).
- Column-shape validation reports the affected table and all missing columns in the error (tested in `test_prerelease_storage_reset.py`).

Test strict catalog rejection for layouts outside the additive policy and each
explicitly allowlisted predecessor migration for upgrade, idempotent reopen,
and preserved row counts and foreign-key integrity (tested in
`test_prerelease_schema_migration.py`). The released baseline is the 0.1.0
tagged catalog; each future explicit forward-only migration requires tests for
upgrade, interruption/rollback and restart. No migration path is required for
abandoned unpublished development shapes.

## Operator/CLI Tests

### Normalized JSON shape assertions

Smoke, drill, evidence, trace, and recover commands produce structured JSON
output. Tests assert the normalized shape inline, field by field, so a shape
change surfaces as a test failure instead of a silent consumer; see
`tests/test_smoke_cli.py` for the smoke report fields. Bridge and delivery
tests share focused helpers in `tests/helpers/assertions.py` for receipt
status, receipt target sets, and accounting counters:

```python
from tests.helpers.assertions import snap_value

def test_loop_prevented_once(accounting):
    assert snap_value(accounting, "loop_prevented") == 1
```

### CLI test style

CLI tests use module-level functions, not `unittest.TestCase` classes. This
allows proper pytest fixture injection and parametrization.

```python
async def test_config_check_valid_config(tmp_path):
    config_path = write_test_config(tmp_path)
    result = await runner.invoke(["config", "check", "--config", str(config_path)])
    assert result.exit_code == 0
```

## Patch Target Policy

Patch the canonical module where the object is **looked up**, not where it is
**defined**. This ensures the patch intercepts the actual import path used by
the code under test.

```python
# CORRECT: patch at the lookup site
@patch("medre.adapters.matrix.adapter.HAS_NIO")
async def test_matrix_adapter_without_nio(mock_has_nio):
    mock_has_nio.return_value = False
    ...

# WRONG: patch at the definition site (may not intercept the import)
@patch("medre.adapters.matrix.HAS_NIO")
async def test_matrix_adapter_without_nio_bad(mock_has_nio):
    ...
```

### Patching adapter modules

Adapter package root `__init__.py` files are lightweight package markers and
should not be used as patch targets. Patch the concrete definition/use site
instead:

```python
# Correct: patch the actual module where the symbol is defined/used
from unittest.mock import patch
with patch("medre.adapters.matrix.compat.HAS_NIO", False):
    ...  # tests that need HAS_NIO=False run here

# Wrong: adapter package roots are docstring-only with no re-exports
# from medre.adapters.matrix import HAS_NIO  # This will not work
```

## Compatibility

### No compatibility shims in tests

Tests must not contain compatibility shims, version detection branches, or
environment-specific workarounds (e.g., `if os.getenv("MEDRE_TESTING")`).
Test and production code paths are identical.

### Warnings are bugs

Treat warnings as bugs where practical. `ResourceWarning` and
`RuntimeWarning` about unawaited coroutines indicate real issues (leaked
coroutines, unclosed resources) that will cause problems in production.
Every test must pass under strict `ResourceWarning` promotion:

```bash
uv run --no-sync pytest -W error::ResourceWarning -q
```

This is not enforced by default (some third-party libraries produce noisy
warnings), but failures from this flag must be fixed, never silenced with
`filterwarnings` suppressions. A test that passes but emits `ResourceWarning`
is a broken test; the leaked resource can cascade into later failures
(descriptor exhaustion, sqlite lock contention, event-loop pollution).

### sqlite3 connection hygiene

Python 3.13 emits `ResourceWarning` for `sqlite3.Connection` objects garbage
collected without an explicit `.close()`. Two rules keep this green:

1. **Raw `sqlite3.connect()`**: guarantee `.close()` on every exit path.
   `sqlite3.connect` is not a context manager for connection lifetime — the
   `with` statement only manages transactions. Wrap with
   `contextlib.closing()` or use `try/finally`.
2. **`SQLiteStorage`**: the caller that successfully calls `initialize()`
   (or `open_readonly()`) owns the obligation to call `close()`. `close()` is
   idempotent and guards a `None` connection, so calling it unconditionally
   in `finally` is always correct. Prefer a yield fixture so teardown is
   centralized:

```python
@pytest.fixture
async def storage(tmp_path):
    store = SQLiteStorage(db_path=tmp_path / "test.db")
    await store.initialize()
    yield store
    await store.close()
```

Fixture teardown runs in reverse dependency order, so storage tears down
after adapters that may need it during their own stop.

### CLI SystemExit and storage cleanup

CLI code must not `sys.exit()` while storage cleanup is pending: return a
status instead and let `main()` exit, so cleanup stays in `finally`. When a
library raises `SystemExit` unavoidably, catch it in the test and close
storage in `finally`.

### App lifecycle cleanup

Tests that build a `MedreApp` clean up according to what was built:

- **Built but not started**: stop each adapter, then
  `pipeline_runner.stop()` (safe if never started), then `storage.close()`.
- **Started**: use `app.stop()`. It is a no-op for `INITIALIZED` and already
  clean for `STOPPED`.

The full shutdown sequence is owned by
[resource-lifecycle.md](resource-lifecycle.md).

### Coroutine leak prevention

Using the wrong mock type is the most common source of unawaited-coroutine
warnings (see [Async Mocking Rules](#async-mocking-rules) for the decision
table). Additional rules:

- Close coroutines passed to scheduler fakes before returning (see the
  `_submit_done` example above).
- When mocking `asyncio.wait_for` to raise `TimeoutError`, close the
  awaitable first.
- `patch("module.async_fn")` defaults to `AsyncMock`, which creates coroutine
  objects on call; if the code under test passes that coroutine to a mocked
  scheduler that raises early, the coroutine leaks. Use an explicit sync
  `Mock(...)` when no await is needed.
- Do not call `asyncio.run()` inside a test running under pytest-asyncio's
  loop management; write `async def` tests and await directly
  (`asyncio_mode` is `auto`).

## Live Test Harness

Live tests exercise real adapters against real endpoints (Matrix
homeservers, Meshtastic radios). They are opt-in, never run in CI without
explicit credentials, and follow the evidence-tier rules in
[Adapter/Bridge Test Tiers](#adapterbridge-test-tiers).

### Gating

Every live test carries `@pytest.mark.live`; tests needing physical hardware
additionally carry `@pytest.mark.hardware` (a strict subset — every file
using `hardware` must also use `live`, enforced by boundary tests). On top of
the marker, each module guards itself with a `pytest.importorskip`/`skipif`
check for its required environment variables via
`tests.helpers.live_harness` (`LiveRequirement`, `live_env_status`), so a
machine with the `live` marker enabled but no credentials still skips
cleanly.

When hardware or an endpoint is unavailable, produce a `not_executed`
artifact via `not_executed_result()` rather than skipping silently or
fabricating a pass.

### Environment variables

Adapter overrides in live tests use the runtime instance-scoped form
`MEDRE_ADAPTER__<TOKEN>__<FIELD>` (see
[ops/configuration](../ops/configuration.md)). Unprefixed convenience
variables such as `MATRIX_HOMESERVER` are test-only fixture inputs, never
read by the runtime config loader. A second Matrix identity for simulating
non-bot inbound users is available through `MATRIX_SECOND_USER_ID` /
`MATRIX_SECOND_ACCESS_TOKEN` (check with
`matrix_second_user_env_set()` from `tests.helpers.live_config`; the helper
never prints token values).

Artifacts (results, logs, evidence) persist under
`MEDRE_LIVE_ARTIFACT_DIR` (default
`.ci-artifacts/live-evidence/<timestamp>`), created automatically.

### Bounded async operations

Every async operation in a live test is bounded — no unbounded awaits. Wrap
start/stop/deliver calls with `bounded()` from `tests.helpers.live_harness`
and module-level named timeout constants (`_ADAPTER_START_TIMEOUT`,
`_DELIVER_TIMEOUT`, …); never inline magic numbers into `wait_for`. If a
test times out consistently, treat the timeout as a symptom of a bug before
raising the constant.

### Cleanup and secrets

- Use `try/finally` so every started adapter is stopped; with multiple
  resources, nest so the outermost resource tears down last. Live adapters
  are expensive to start, so module-scoped fixtures are acceptable for
  related tests; if you use fixtures, teardown must be robust.
- Never print secrets (tokens, passwords, API keys, token-bearing URLs) or
  put them in assertion messages. Use the redaction helpers in
  `tests/helpers/`; after capturing serialisable output, run
  `assert_no_secret_leak()` with the raw secret values. Output must stay
  safe to paste into issues without manual redaction.
- Radio / network transmissions require an explicit per-transport opt-in
  so development runs cannot transmit accidentally:

  - `MESHTASTIC_LIVE_SEND=1` — Meshtastic RF transmission (see
    `tests/test_meshtastic_live.py` in the meshtastic adapter repository).
  - `MESHCORE_LIVE_SEND=1` — MeshCore node send (see
    `tests/test_meshcore_live.py` in the meshcore adapter repository).
  - `LXMF_LIVE_SEND=1` — LXMF / Reticulum outbound send (see
    `tests/test_lxmf_live.py` in the lxmf adapter repository).

  Without the corresponding flag, live-send tests in that module are
  skipped. Other live and hardware opt-ins (e.g. the `docker` marker,
  `MEDRE_LIVE_HARDWARE_*`) are unchanged.

- Keep `tests/helpers/live_harness.py` SDK-free; transport-specific SDK
  imports belong in the per-transport test module. Import directly from
  `tests.helpers.live_harness` — no package-root facades.

For operator bring-up walkthroughs, see
[live-validation](../ops/live-validation/).

### Local Synapse homeserver for Matrix testing

Matrix live tests and manual adapter bring-up need a reachable homeserver;
Docker-marked tests start their own disposable containers. To run a local
server for testing, install Synapse into a dedicated environment, separate
from MEDRE's `.venv`. This service installation is independent of the
checkout lockfile.

```bash
python3 -m venv /tmp/medre-synapse-venv
source /tmp/medre-synapse-venv/bin/activate
python -m pip install matrix-synapse

python -m synapse.app.homeserver \
  --server-name localhost \
  --config-path homeserver.yaml \
  --generate-config \
  --report-stats=no

python -m synapse.app.homeserver --config-path homeserver.yaml
```

Synapse starts on port 8008 by default. Run MEDRE and the tests from a
separate shell with their own environment activated.

Register a test bot user with the Synapse registration tool and fetch its
token with the login API. Operator-side bring-up should prefer
`medre adapter matrix auth login`; the raw fetch stays here because the live
harness passes the token through an environment variable rather than the
credentials sidecar:

```bash
register_new_matrix_user \
  -c homeserver.yaml \
  -u bot -p secret \
  http://localhost:8008

curl -s -X POST \
  -d '{"type":"m.login.password","user":"bot","password":"secret"}' \
  http://localhost:8008/_matrix/client/v3/login
```

The response JSON includes an `access_token` field. Do not commit or log the
token; pass it to the live harness through the environment variables above.

Conduit is a lightweight alternative: download a binary from conduit.rs or
build from source. Conduit starts on port 6167 by default.

To run Synapse under Docker instead, run it as your own unprivileged user and
create its data directory first so the container never needs root:

```bash
mkdir -m 700 -p synapse-data
# Generate the initial homeserver config into the host-owned directory.
docker run --rm --user "$(id -u):$(id -g)" \
  -e SYNAPSE_SERVER_NAME=localhost \
  -e SYNAPSE_REPORT_STATS=no \
  -v "$PWD/synapse-data:/data" \
  matrixdotorg/synapse:latest generate

docker run -d --name synapse -p 127.0.0.1:8008:8008 \
  --user "$(id -u):$(id -g)" \
  -e SYNAPSE_SERVER_NAME=localhost \
  -e SYNAPSE_REPORT_STATS=no \
  -v "$PWD/synapse-data:/data" \
  matrixdotorg/synapse:latest
```

## Docker Tests

Docker tests exercise real SDK code paths against containerized services
(Synapse, meshtasticd). They are **opt-in** and excluded from default runs.

### Gating with the `docker` marker

All Docker tests use the `@pytest.mark.docker` decorator:

```python
import pytest

@pytest.mark.docker
async def test_synapse_connectivity():
    """Test real Matrix SDK against containerized Synapse."""
    ...
```

### Default exclusion

`pyproject.toml` excludes Docker and live tests from default runs:

```toml
[tool.pytest.ini_options]
addopts = "-m 'not live and not docker and not hardware and not local_integration and not soak and not matrix_sdk and not lxmf_sdk and not meshtastic_sdk and not meshcore_sdk'"
```

The excluded markers gate the following tiers (see `pyproject.toml` `markers`):

| Marker              | What it gates                                                            |
| ------------------- | ------------------------------------------------------------------------ |
| `live`              | Tests connecting to a real service or hardware (skipped by default).     |
| `docker`            | Tests requiring Docker services such as Synapse or meshtasticd.          |
| `hardware`          | Tests requiring physical hardware (serial/BLE Meshtastic radios, etc.).  |
| `local_integration` | Real pinned SDK plus deterministic local endpoint (no external service). |
| `soak`              | Extended-duration or repeated-cycle transport endurance tests.           |
| `matrix_sdk`        | Tests requiring the pinned `mindroom-nio` Matrix SDK.                    |
| `lxmf_sdk`          | Tests requiring the pinned LXMF/RNS SDKs.                                |
| `meshtastic_sdk`    | Tests requiring the pinned `mtjk` Meshtastic SDK.                        |
| `meshcore_sdk`      | Tests requiring the pinned `meshcore` SDK.                               |

### Running Docker tests

```bash
# Prerequisites: Docker daemon running, SDK extras installed
uv run --no-sync medre dev sync --sdk matrix meshtastic

# All Docker integration tests
uv run --no-sync pytest tests/integration/ -m docker -v

# Matrix (Synapse) only
uv run --no-sync pytest tests/integration/test_synapse_connectivity.py -m docker -v

# Meshtastic (meshtasticd) only
uv run --no-sync pytest tests/integration/test_meshtasticd_connectivity.py -m docker -v
```

## Type Safety

### Fix type issues with better fakes

When a type checker reports a false positive in a test, fix it by improving
the mock or fake to have the correct type, not by suppressing the warning.

### No broad type ignores

Broad `# type: ignore` or `# pyright: ignore` comments at module level are not
acceptable in tests. Specific line-level ignores are acceptable only with a
comment explaining why:

```python
adapter._client.send_response = MagicMock()  # type: ignore[assignment]  # fake does not implement full protocol
```

When editing a test file that already has type-ignores, remove any that the
edit makes unnecessary.

## Running Tests

### Standard suite (no network, no hardware)

```bash
uv run --no-sync pytest -q
# Collection reports the counts for this checkout.
# The full suite can exceed ten minutes; use prefix slices
# during development (see slow-suite partition strategy below).
```

This runs all default-selected tests. During development, run affected files
first. Optional SDKs, external services, credentials, and hardware are not
required; some unit tests use local loopback sockets and subprocesses.

### Docker integration tests

```bash
uv run --no-sync pytest -m docker -v
# Requires: Docker daemon running, SDK extras installed
```

### Live network tests

```bash
uv run --no-sync pytest -m live -v --tb=short
# Requires: hardware, credentials, environment variables
```

### Compile check

```bash
uv run --no-sync python -m compileall -q src tests
# Expected: no output (all files compile cleanly)
```

### Full verification

CI runs the default suite on every supported Python version, SDK contracts,
local integration, Docker boundaries, and the installed-wheel proof. During
development, run the affected tiers and report which gated tiers were not run.
Live hardware and credentialed tests need their own prerequisites; extended
soak jobs are opt-in. To reproduce broad verification locally, use the commands
below or [partition the default suite](#slow-suite-partition-strategy):

```bash
# 1. Compile check (fast, catches syntax/import errors)
uv run --no-sync python -m compileall -q src tests

# 2. Collection check (fast, catches fixture/conftest errors)
uv run --no-sync python -m pytest --collect-only -q

# 3. Default suite in prefix slices (see partition commands above)
uv run --no-sync pytest -q tests/test_trace*.py
uv run --no-sync pytest -q tests/test_startup*.py
# ... continue through all prefix groups ...

# 4. Docker integration tests (requires Docker)
uv run --no-sync pytest -m docker -v

# 5. Live network tests (requires hardware/credentials)
uv run --no-sync pytest -m live -v --tb=short
```

Coverage is collected on the Python 3.14 compatibility leg only. The pinned
`coverage` 7.17.5 can use its fast `sys.monitoring` core on Python 3.14 and
later; on 3.12 and 3.13 `sys.monitoring` cannot report the branch data
`.coveragerc` requires, so coverage falls back to the slower C tracer and
pays the full tracing tax. The 3.14 leg runs the same suite, the same
`--cov` selection, and the same XML report that Codecov consumes; only the
interpreter that measures it differs.

### Targeted runs during development

```bash
# Single test file
uv run --no-sync pytest tests/test_pipeline_delivery.py -v

# Files matching a prefix
uv run --no-sync medre dev test matrix -- -k matrix_session -v

# Keyword match
uv run --no-sync pytest -k "test_delivery" -v

# Operator smoke command (Docker-free bridge validation; needs the
# SDK-free adapter set from `uv run --no-sync medre dev sync`)
uv run --no-sync medre smoke
uv run --no-sync medre smoke --json
```

### Identifying hanging tests

When the full suite hangs, use this per-file timeout loop to isolate which test
file is blocking:

```bash
# Run from the repository root
set -o pipefail
rg --files tests -g 'test_*.py' | sort | while read -r f; do
  echo -n "$(basename "$f"): "
  out="$(uv run --no-sync timeout 90 python -m pytest -q "$f" 2>&1)"
  status=$?
  printf '%s\n' "$out"
  if [ "$status" -eq 124 ]; then
    echo "TIMEOUT (124)"
  fi
done
```

Each file gets a 90-second timeout. Files that hang will report timeout exit code
`124`. Note that ordering/pollution across files can mask the real hang, so
always re-run suspect files in isolation to confirm.

### Test-execution discipline for agents

> **Agent responsibility**: These rules prevent timeout-tuning loops, output
> truncation, and retry storms. Violating them wastes time and hides real
> failures. Follow them exactly.

1. **No `timeout` wrappers for routine pytest runs.** Run `pytest` directly.
   The shell `timeout` command is reserved for the diagnostic loop above, not
   for routine validation or failure collection.

2. **No `tail`, `head`, grep-piping, or output truncation.** Capture full
   pytest output. Piping through `tail`, `head`, or `grep` hides failure
   context (tracebacks, fixture teardown errors, import failures). If the
   output is large, save it to a file or scroll it — never truncate it.

3. **No broad suite after scoped validation passes.** Once a targeted file or
   keyword run passes, do not escalate to the full suite "just to be sure"
   unless explicitly requested. The full suite is for pre-merge verification,
   not iterative debugging.

4. **If a test hangs or times out once, stop.** Do not rerun it with a longer
   or different timeout. A hang is the test telling you something is wrong
   (deadlock, missing cleanup, infinite loop). Longer timeouts do not fix the
   underlying issue — they just waste time before the same hang.

5. **Capture full pytest output once for a failure.** When a test fails, the
   first run's output is the evidence. Read it completely before taking any
   other action.

6. **Static-read the failing test and its source before any rerun.** Before
   rerunning a failing test, use the Read tool to examine both the test file
   and the source module it exercises. Identify the likely cause from the
   code, not from repeated execution.

7. **Rerun at most once after a concrete suspected fix.** Only rerun after
   making an edit that addresses a specific, identified cause. If the rerun
   still fails, stop and investigate further — do not loop on runs.

8. **Report blockers instead of looping.** If the test still hangs or fails
   after one fix-attempt rerun, stop and report the issue with: the full
   pytest output, the test file path, the source path, and what was tried.
   Do not continue running the test with variations.

9. **Do not repeatedly run hanging tests with varying timeouts.** This is
   worth stating twice: a test that hangs at 30 s will also hang at 60 s,
   90 s, and 300 s. Varying the timeout does not diagnose or fix the hang.

10. **Do not use shell pipes to filter pytest output during debugging.**
    Pipes hide information. If you need specific lines, use the Grep or Read
    tool on saved output, not shell-level truncation.

### Agent verification sequence

> **Agent responsibility**: When verifying changes, follow this sequence. Do not
> skip steps or escalate to broader runs before scoped validation passes.

1. **Compile check** — catches syntax errors and import-time failures:

   ```bash
   uv run --no-sync python -m compileall -q src tests
   ```

   Expected: no output. Any output is a blocker.

2. **Collection check** — catches collection errors (broken fixtures, bad
   imports, conftest issues) without running any tests:

   ```bash
   uv run --no-sync python -m pytest --collect-only -q
   ```

   Expected: no collection errors; the summary reports the checkout's selected
   and deselected counts. Collection timing varies by host.

3. **Targeted files for changed modules** — run only the test files that
   exercise the code you changed. Use file paths, not `-k` keyword filters,
   for precision:

   ```bash
   # Example: changed src/medre/core/routing/
   uv run --no-sync pytest tests/test_route*.py tests/test_routing.py tests/test_routes.py -q
   ```

4. **Do not run the full suite during scoped validation.** See rule 3 in the
   [Test-execution discipline](#test-execution-discipline-for-agents) section.

### Slow-suite partition strategy

The full default suite can exceed short command windows. Use directory/prefix
slicing when broad local verification is required. Time slices on the host
being used; do not treat historical timings as test deadlines. Stop and
investigate a hanging slice before continuing.

#### Test volume by prefix group

Use collection rather than a copied count table. Parametrization expands test
functions into cases, and optional SDK installation can affect collection:

```bash
# Selected/deselected counts under the default marker policy
uv run --no-sync pytest --collect-only -q

# Every tier, collected without running services or touching hardware
uv run --no-sync pytest --collect-only -q -o addopts=''

# A candidate slice before running it
uv run --no-sync pytest --collect-only -q tests/test_runtime*.py
```

The command summary belongs with the commit and environment being validated.
Do not carry a count from an earlier checkout into a validation report.

#### Soak/longrun group — slowest per test

The `test_soak*.py`, `test_longrun*.py`, and `test_extended_longrun*.py` files
exercise repeated lifecycle and timing behavior and can take longer per case
than ordinary unit tests. Some are default-selected deterministic tests; the
`soak` marker gates extended transport endurance jobs. Collect the slice to
check its selection, and run it when the affected stability behavior is in scope.

#### Partition commands

Run prefix groups one at a time. Use `timeout` only for diagnostics, not for
routine validation (see rule 1 in the discipline section above).

```bash
# Lifecycle and evidence groups
uv run --no-sync pytest -q tests/test_trace*.py
uv run --no-sync pytest -q tests/test_startup*.py
uv run --no-sync pytest -q tests/test_shutdown*.py
uv run --no-sync pytest -q tests/test_retry*.py

# Pipeline, persistence, transport, and CLI groups
uv run --no-sync pytest -q tests/test_pipeline*.py
uv run --no-sync pytest -q tests/test_storage*.py
uv run --no-sync pytest -q tests/test_matrix*.py
uv run --no-sync pytest -q tests/test_meshcore*.py
uv run --no-sync pytest -q tests/test_lxmf*.py
uv run --no-sync pytest -q tests/test_runtime*.py
uv run --no-sync pytest -q tests/test_meshtastic*.py
uv run --no-sync pytest -q tests/test_replay*.py
uv run --no-sync pytest -q tests/test_cli*.py

# Repeated lifecycle and stability behavior
uv run --no-sync pytest -q tests/test_soak*.py tests/test_longrun*.py tests/test_extended_longrun*.py

# Subdirectories
uv run --no-sync pytest -q tests/conformance/
uv run --no-sync pytest -q tests/lifecycle/
uv run --no-sync pytest -q tests/operational/

# Remaining "other" files (boundary, architecture, docs, etc.)
uv run --no-sync pytest -q tests/test_architecture*.py tests/test_boundary*.py \
  tests/test_docs*.py tests/test_capability*.py tests/test_evidence*.py \
  tests/test_delivery*.py tests/test_config*.py tests/test_canonical*.py \
  tests/test_rendering*.py tests/test_drill*.py tests/test_snapshot*.py \
  tests/test_example*.py tests/test_scope*.py tests/test_failure*.py
```

### Identifying slow or hanging groups

The per-file timeout loop in [Identifying hanging tests](#identifying-hanging-tests)
above isolates individual hanging files. For broader diagnostics, use
collection-based slicing and `pytest-timeout` per-test timeouts:

```bash
# Step 1: Confirm collection works without executing tests
uv run --no-sync python -m pytest --collect-only -q

# Step 2: Run prefix groups with a per-test timeout to surface slow individual
# tests without hanging the entire suite. Requires pytest-timeout (in dev deps).
uv run --no-sync pytest -q --timeout=30 tests/test_soak*.py tests/test_longrun*.py

# The repository intentionally leaves pytest-timeout's method unset. On POSIX
# the plugin uses SIGALRM, avoiding a timer thread per test; on platforms where
# SIGALRM is unavailable it falls back to its thread method. For a targeted
# hang investigation, a one-off early traceback can still be requested with:
uv run --no-sync pytest -q -o faulthandler_timeout=20 --timeout=30 tests/test_suspect.py

# Step 3: If a prefix group hangs, bisect it. Run half the files:
uv run --no-sync pytest -q tests/test_longrun_soak.py tests/test_longrun_stability_v3.py
# If that passes, the hang is in the other half.
```

When the full suite hangs at low progress (e.g., 6 % at 600 s), the cause is
typically one of:

1. **A single test that deadlocks or loops** — isolated with the per-file
   timeout loop or `--timeout=30` per-test cap.
2. **Cumulative resource leaks** (unclosed sqlite connections, dangling event
   loops) that slow later tests — detected by running groups in reverse
   alphabetical order and comparing timings.
3. **Fixture ordering pollution** — a test that leaves global state (env vars,
   sys.modules patches, working directory) that poisons a later test. Run the
   suspect file in isolation to confirm.

Do not mask these with longer timeouts, `filterwarnings` suppressions, or
`-x` (fail-fast). Diagnose the root cause.

### Failure interpretation

| Symptom                                             | Likely cause                          | Action                                                                        |
| --------------------------------------------------- | ------------------------------------- | ----------------------------------------------------------------------------- |
| Docker tests skip with "Docker not available"       | Docker daemon not running             | `docker info`                                                                 |
| Docker tests skip with "mtjk not installed"         | Meshtastic SDK not installed          | `uv run --no-sync medre dev sync --sdk matrix meshtastic`                     |
| Docker tests skip with "mindroom-nio not installed" | Matrix SDK not installed              | `uv run --no-sync medre dev sync --sdk matrix meshtastic`                     |
| Live tests skip                                     | Missing environment variables         | Set required `MATRIX_*` or `MESHTASTIC_*` env vars                            |
| Compile check produces output                       | Syntax error or import issue          | Fix the reported file                                                         |
| `ResourceWarning` in test output                    | Unclosed resource or leaked coroutine | Fix the mock or add cleanup (see [Async Mocking Rules](#async-mocking-rules)) |

## See also

- [Adapter authoring guide](adapter-authoring.md) -- writing a new transport adapter and its fake
- [Adapter SDK parity](adapter-sdk-parity.md) -- installed-SDK contract tiers and open parity gaps
- [Resource lifecycle](resource-lifecycle.md) -- runtime resource ownership and shutdown sequence
- [Operator workflows](../ops/operator-workflows.md) -- operator commands for bridge testing

## External adapter suites

Single-transport protocol tests, pinned SDK contracts, and deterministic local
integration live in their owning adapter repositories. MEDRE retains the
cross-adapter compatibility suite. The adapter-free core job runs separately
on Linux, macOS, and Windows. The compatibility manifest and resolved CI
snapshot are documented in [external adapters](external-adapters.md).

## Multi-source fake smoke coverage

`medre smoke` is **one event from one source**, not a proof that every
configured route works. The JSON report now lists `source_candidates` and
`coverage_scope: single_source`. When checking a multi-adapter deployment,
run each listed **adapter instance ID** separately, with a separate SQLite evidence path. The IDs below assume the default fake samples; use the IDs from your own report:

```bash
medre smoke --config bridge.yaml --source-adapter matrix_1 --storage-path matrix-smoke.sqlite --json
medre smoke --config bridge.yaml --source-adapter meshtastic_1 --storage-path meshtastic-smoke.sqlite --json
```

`--source-adapter` rejects unknown, disabled or unrouted sources instead of
silently injecting through a different adapter. Smoke now fails when **any**
selected source's fanout target returns a non-success outcome, even if a different
target succeeds. Targets lost during construction or startup also fail the smoke;
the report compares delivery evidence with the configured routes. Eligible
sources must have started and provide the optional `make_event` helper. This remains fake direct-pipeline evidence, not live transport
or SDK callback coverage. Use separate hardware/live tests for those contracts.

With sibling source repos, run `python scripts/ci/adapter_matrix.py --check-local`
before treating local cross-adapter tests as evidence for the pinned CI snapshot.

## Synthetic lifecycle drill coverage

`bad_route_config`, `all_adapters_build_fail`, `partial_degraded_startup`, and
`all_adapters_start_fail` construct neutral instance IDs using one installed fake
adapter. Their explicit `adapter_transports` map and
`coverage_scope: synthetic_adapter_instances` disclose the scope of the proof.
The three-instance startup drill still constructs three different objects with
one adapter; adapter-instance counts do not imply a count of transport types.
Cross-transport coverage belongs to the compatibility suite. No installed
adapter produces a failed report with an installation reason.

The bounded regressions live in `tests/test_drill_transport_assignments.py` and
validate `docs/schemas/lifecycle-drill-report.schema.json` alongside the actual
startup and cleanup results.
