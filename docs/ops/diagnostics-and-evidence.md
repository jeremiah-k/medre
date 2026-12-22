# Diagnostics and Evidence

Commands assume an activated MEDRE environment; see [installation](install.md).
For checkout tests, sync core with `--extra dev`, then install the selected
adapter distributions. Core has no transport extras;
see [environment setup](../dev/environment.md) for sync behavior.

How to collect, interpret, and reason about MEDRE pipeline evidence before and after a run.

## Evidence is Derived, Not Authoritative State

All reports, bundles, snapshots, and diagnostic output are derived views built by querying SQLite and reading in-memory counters. They are convenient summaries for operator investigation, but they are not authoritative lifecycle state. The authoritative record of what happened lives in the SQLite tables: `canonical_events`, `delivery_receipts`, `delivery_outbox`, and `native_message_refs`. If a report output contradicts the receipt chain, the receipts are the authority.

## Evidence Provenance

Bridge behavior is validated at six fidelity levels. Each level adds constraints and reduces the gap between test and production:

| Level               | Environment                  | Transport        | What it proves                                                                                                      |
| ------------------- | ---------------------------- | ---------------- | ------------------------------------------------------------------------------------------------------------------- |
| **Synthetic**       | In-memory, fake adapters     | Simulated        | Pipeline routing, rendering, receipts, accounting, loop prevention                                                  |
| **Conformance**     | Deterministic fixtures       | Real codecs      | Behavioral contracts with real codecs/renderers/services using fixed JSON inputs                                    |
| **Adapter-wrapper** | Unit test, real adapter code | Mocked transport | Adapter codec, renderer, session logic                                                                              |
| **Docker**          | Container, real deps         | Loopback         | Dependency resolution, config loading, adapter lifecycle, real SDK boundary, pipeline routing through real adapters |
| **Live service**    | Real endpoints               | Real transport   | Actual connectivity, protocol compliance against a real external service                                            |
| **Hardware**        | Physical device              | Real RF          | Physical radio operation, firmware interaction, send/receive against actual hardware                                |

Do not treat Docker evidence as equivalent to live service or hardware evidence. Docker validates SDK integration and adapter wiring. Live service validates network connectivity and real server behavior. Hardware validates physical radio operation. Each boundary validates different properties.

Storage-only evidence (receipts and outbox rows in SQLite) records what the runtime observed and stored. Stored data alone does not constitute live service or hardware validation.

## Transport Evidence Coverage

Core does not publish a per-transport, per-tier evidence matrix. Released
adapters outnumber the transports core can exercise in its own suites, so a
core-owned matrix would either go stale or claim coverage core cannot check.
Each adapter repository owns the evidence claims for its transport and records
them against the six-level ladder above; the normative capability surface for
every transport lives in the
[transport profiles](../spec/transport-profiles/README.md).

Per-transport evidence lives in three places:

- The adapter's live-validation documentation, for example
  [Matrix](https://github.com/jeremiah-k/medre-adapter-matrix/blob/main/docs/dev/live-validation.md),
  which states what that adapter has proven at each tier and what remains
  unproven.
- The adapter's conformance and integration suites in its repository, which
  pin the behavioral contracts behind those claims.
- Core's [native evidence index](../dev/native-evidence-index.json), which
  records dated native qualification runs with exact source revisions.

Tier boundaries stay the same regardless of transport. Docker validation
demonstrates SDK/container integration. Docker validation is not live-service
evidence. Docker validation is not hardware evidence. Conformance tests
validate pipeline behavioral contracts using deterministic fixtures and real
codec implementations, and the resulting conformance evidence applies to all
transports equally.

Two refinements keep adapter claims honest. First, adapters run a
deterministic local-integration tier — the pinned real SDK against a local
loopback endpoint, exercised in CI (see each adapter's live-validation page,
such as [MeshCore](https://github.com/jeremiah-k/medre-adapter-meshcore/blob/main/docs/dev/live-validation.md)
and [LXMF](https://github.com/jeremiah-k/medre-adapter-lxmf/blob/main/docs/dev/live-validation.md)).
It proves SDK framing
and adapter behavior, not RF propagation or external-peer reachability.
Second, evidence records are current-tree claims only. Dated records of past
runs, such as the MeshCore Bluetooth bridge of June 2026 and the Meshtastic
serial capture of May 2026, live in the adapter repositories and repository
history, and are not re-claimed as current proof.

## Quick Bundle Collection

Run these commands in order. Each writes JSON to stdout. Redirect to files for the bundle archive.

### Default Smoke (report file; configuration-selected storage)

```bash
medre smoke --json > bundle-smoke.json
# Exit code: 0 = passed, 1 = failed
```

### Persistent Smoke (inspectable after exit)

Use a sample-contributing adapter and choose a SQLite file with
`--storage-path`; no config edit is needed:

```bash
medre config sample > /tmp/medre-smoke.yaml
medre smoke --config /tmp/medre-smoke.yaml \
  --storage-path /tmp/medre-smoke.db --json > bundle-smoke-persist.json
```

Ordinary fake smoke injects a canonical event directly into the core pipeline.
It validates local routing, rendering, receipts, and persistence, **not** native
inbound codec decoding, transport callbacks, or recipient reception. Repeat
with `--source-adapter INSTANCE_ID` and, for mapped contexts,
`--source-context CONTEXT` to exercise other eligible sources.

### Failure Drills (all available drills)

```bash
for drill in renderer_failure adapter_permanent_failure \
  adapter_transient_failure capacity_rejection shutdown_rejection \
  replay_duplicate_risk degraded_live_health; do
  medre smoke --drill "$drill" \
    --config /tmp/medre-smoke.yaml --json \
    >> bundle-drills.jsonl
done
```

### Pre-Runtime Drills (config and startup failures)

```bash
for drill in bad_route_config all_adapters_build_fail \
  partial_degraded_startup all_adapters_start_fail; do
  medre smoke --drill "$drill" \
    --config /tmp/medre-smoke.yaml --json \
    >> bundle-preruntime.jsonl
done
```

### Evidence Command (single-command bundle)

```bash
# Basic bundle: config summary + route validation + diagnostics snapshot + storage
medre evidence --storage-path /path/to/medre.db --json > bundle-full.json

# Targeted: bundle for a specific event
medre evidence --storage-path /path/to/medre.db --event <event_id> --json > bundle-event.json
```

The CLI exposes only the storage-path read-only mode. Config-path bundle
collection (`collect_evidence_bundle(config_path)`) is a library entry point
consumed by `medre support bundle`, not by `medre evidence`. Bundle redaction
runs a dedicated secret-key walker; error strings are additionally sanitized
through `sanitize_error()` before entering logs or reports.

## Post-Run Inspection

For day-to-day investigation, start with `medre inspect` (the preferred operator path).

```bash
# Using --storage-path (read-only, no config needed):
medre inspect event <event_id> --storage-path /tmp/medre-smoke.db
medre inspect receipts --event <event_id> --storage-path /tmp/medre-smoke.db

# Inspect with timeline:
medre inspect event <event_id> --timeline --storage-path /tmp/medre-smoke.db

# Inspect with evidence:
medre inspect event <event_id> --evidence --storage-path /tmp/medre-smoke.db

# Inspect with recovery guidance:
medre inspect event <event_id> --recovery --storage-path /tmp/medre-smoke.db

# Other inspect subcommands:
medre inspect native-ref --adapter <name> --message <native_id> --storage-path /tmp/medre-smoke.db
medre inspect receipts --replay-run <run_id> --storage-path /tmp/medre-smoke.db
```

All `inspect` subcommands (`event`, `receipts`, `native-ref`, `pressure`, `replay`, and `receipts --replay-run`) require `--storage-path` for direct read-only access to a SQLite database. No config file is needed — `inspect` opens the database directly from the provided path.

The `replay` command requires `--config`; `recover` requires `--storage-path` (read-only). Use `inspect` as your first investigation step.

## Command Reference

| Command                                                                        | Storage           | Starts adapters    | Output                           | Exit codes                              |
| ------------------------------------------------------------------------------ | ----------------- | ------------------ | -------------------------------- | --------------------------------------- |
| `medre smoke --json`                                                           | Config-determined | Fake only          | passed/failed JSON               | 0=passed, 1=failed                      |
| `medre smoke --config <cfg> --storage-path <db> --json`                        | SQLite            | Fake only          | passed/failed JSON + DB          | 0=passed, 1=failed                      |
| `medre smoke --drill <name> --json`                                            | Config-determined | Fake only          | Drill report JSON                | 0=passed, 1=failed                      |
| `medre smoke --drill <name> --config <sqlite-cfg> --json`                      | SQLite            | Fake only          | Drill report JSON + DB           | 0=passed, 1=failed                      |
| `medre evidence --storage-path <db> --json`                                    | SQLite (RO)       | No                 | Full bundle JSON                 | 0=passed/partial, 2=storage error       |
| `medre evidence --storage-path <db> --event <id> --json`                       | SQLite (RO)       | No                 | Bundle with event/receipt lookup | 0=passed/partial, 2=storage error       |
| `medre inspect event <id> --storage-path <db>`                                 | Opens SQLite (RO) | No                 | Event JSON                       | 0=found, 2=no SQLite                    |
| `medre inspect receipts --event <id> --storage-path <db>`                      | Opens SQLite (RO) | No                 | Receipt array JSON               | 0=found, 2=no SQLite                    |
| `medre inspect receipts --replay-run <id> --storage-path <db>`                 | Opens SQLite (RO) | No                 | Receipt array JSON               | 0=found, 2=no SQLite                    |
| `medre inspect native-ref --adapter <name> --message <id> --storage-path <db>` | Opens SQLite (RO) | No                 | Ref JSON                         | 0=found, 2=no SQLite                    |
| `medre inspect pressure [--source <id>] [--limit <n>] --storage-path <db>`     | Opens SQLite (RO) | No                 | Pressure aggregate JSON          | 0=success, 2=no SQLite                  |
| `medre diagnostics --config <path>`                                            | None              | No                 | Build-time snapshot JSON         | 0=success, 2=config, 3=build            |
| `medre diagnostics --config <path> --format prometheus`                        | None              | No                 | Numeric/boolean gauges           | 0=success, 2=config, 3=build            |
| `medre diagnostics --refresh-health --config <path>`                           | None              | Yes (real or fake) | Live health snapshot JSON        | 0=success, 2=config, 3=build, 4=startup |
| `medre diagnostics --refresh-health --config <path> --format prometheus`       | None              | Yes (real or fake) | Live numeric/boolean gauges      | 0=success, 2=config, 3=build, 4=startup |

## Report Shapes

### Smoke Report

```json
{
  "status": "passed",
  "evidence_level": "fake_bridge",
  "scenario_category": "smoke",
  "simulated": true,
  "command": "smoke",
  "commands_text": "medre smoke --json",
  "timestamp": "2026-05-14T10:30:00+00:00",
  "config_source": "default",
  "storage_backend": "memory",
  "preflight": {
    "config_valid": true,
    "routes_valid": true
  },
  "source_adapter": "bot",
  "target_adapters": ["radio"],
  "event_id": "evt_abc123",
  "route_ids": ["bot-to-radio"],
  "delivery_receipts": [
    {
      "receipt_id": "rcpt_001",
      "target_adapter": "radio",
      "status": "sent",
      "source": "live",
      "route_id": "bot-to-radio"
    }
  ],
  "accounting": {
    "inbound_accepted": 1,
    "outbound_attempts": 1,
    "outbound_delivered": 1,
    "outbound_failed": 0
  },
  "route_stats": {
    "bot-to-radio": { "delivered": 1, "failed": 0, "skipped": 0 }
  },
  "limitations": [
    "Fake adapters only — no real transport connectivity proven",
    "In-memory storage — no persistence or crash-recovery proof",
    "No live delivery acknowledgement or recipient receipt proven"
  ]
}
```

When smoke **fails**, the report adds a `fail_reasons` array:

```json
{
  "status": "failed",
  "fail_reasons": [
    "No receipt with status 'sent'",
    "Accounting outbound_delivered < 1"
  ]
}
```

### Smoke PASSED Criteria

All four conditions below are required for a passed smoke report:

1. Event stored in storage (`storage.get(event_id)` returns non-None).
2. At least one `DeliveryOutcome` with `status == "success"`.
3. At least one `DeliveryReceipt` with `status == "sent"`.
4. `accounting.outbound_delivered >= 1`.

### Drill Report

```json
{
  "status": "passed",
  "evidence_level": "drill",
  "scenario_category": "drill",
  "simulated": true,
  "simulation_method": "failure_injection",
  "drill_name": "renderer_failure",
  "drill_steps": [
    { "step": "inject_unrenderable_event", "result": "ok" },
    { "step": "assert_renderer_failure_receipt", "result": "ok" }
  ],
  "limitations": [
    "Drill uses fake adapters — no real transport failure proven",
    "Failure injection is synchronous and deterministic"
  ]
}
```

A step whose storage read fails reports `result: "storage_error"` with the
redacted error text in a `storage_error` field, and the drill report is `failed`. A
storage fault is never reported as a missing-receipt or count-based verdict.

### Evidence Bundle Report

The `medre evidence` command produces a structured bundle with per-section status. Each section has its own `status` (`"passed"`, `"partial"`, `"error"`, `"skipped"`), `error` (string or null), and `data` (section-specific payload).

**Top-level fields:**

| Field             | Type        | Description                                                |
| ----------------- | ----------- | ---------------------------------------------------------- |
| `schema_version`  | `int`       | Bundle schema version                                      |
| `status`          | `str`       | Overall: `"passed"`, `"partial"`, or `"error"`             |
| `collected_at`    | `str`       | ISO-8601 UTC timestamp                                     |
| `medre_version`   | `str`       | Installed package version                                  |
| `config_source`   | `str`       | How the config file was found (`"cli_arg"`, `"xdg"`, etc.) |
| `runtime_started` | `bool`      | Always `false` via the storage-only CLI                    |
| `sections`        | `dict`      | Grouped evidence, each with its own status                 |
| `errors`          | `list[str]` | Flat list of error strings across all sections             |
| `limitations`     | `list[str]` | What the evidence does not prove                           |

**Sections:**

| Section                | Populated when                                       | Key data fields                                                                     |
| ---------------------- | ---------------------------------------------------- | ----------------------------------------------------------------------------------- |
| `config_summary`       | Config-backed Python collection only                 | `adapters`, `routes`, `limits`, `storage_backend`, `storage_path`                   |
| `route_validation`     | Config-backed Python collection only                 | `route_count`, `valid`, `route_errors`                                              |
| `diagnostics_snapshot` | Config-backed Python collection only                 | Full `build_runtime_snapshot` output                                                |
| `live_health`          | Python collection with `include_refresh_health=True` | Full runtime snapshot with `health.live_health` populated                           |
| `storage`              | Existing SQLite database                             | `db_exists`, `event_count`, `receipt_count`, `event`, `trace_event`, `trace_replay` |

## Interpreting the Bundle

### Status Values

| Status             | Meaning                                                      | Operator action                                        |
| ------------------ | ------------------------------------------------------------ | ------------------------------------------------------ |
| `passed`           | All criteria met at the reported evidence level              | Proceed to live runtime with caution                   |
| `partial`          | Some adapters/routes/drills failed but the runtime stayed up | Inspect `fail_reasons` and per-adapter `.error` fields |
| `error` / `failed` | A required criterion was not met                             | Do not proceed. Fix config or environment, re-collect  |

### What `sent` Means Per Transport

| Transport  | `sent` means                                       | Remote receipt              |
| ---------- | -------------------------------------------------- | --------------------------- |
| Matrix     | Homeserver accepted the event (event_id returned)  | Not confirmed per-recipient |
| Meshtastic | Local node queued the packet for LoRa transmission | Unknown. Fire-and-forget.   |
| MeshCore   | Local node queued the packet                       | Unknown. Fire-and-forget.   |
| LXMF       | Local LXMRouter accepted for propagation           | Eventual, seconds to hours. |

### Why `medre evidence` Never Starts Adapters

The `medre evidence --storage-path` command is **read-only**: it inspects an
existing SQLite database without building the runtime or starting adapters.
Consequently, `runtime_started` is always `false` and live health is not
collected via the CLI.

The `--include-refresh-health` flag does **not** exist on the `evidence`
command. On the CLI, request live health through
`medre diagnostics --refresh-health --config PATH`, which does build the
runtime, start all enabled adapters, poll each adapter's `health_check()`
once, capture the snapshot, and then stop the runtime cleanly. With real
adapters, this opens real connections (Matrix TCP to homeserver, Meshtastic
serial/TCP to local node, etc.).

Use `--format prometheus` for scraper-friendly gauges. Prometheus output
contains no labels and emits only numeric/boolean leaves from a bounded
aggregate projection. Per-adapter and per-route maps are excluded before export,
so configured identifiers do not become metric-name segments. Use the default JSON
output when identifiers or diagnostic text are required.

The Prometheus view also merges `MedreApp.diagnostic_snapshot()` under the
`runtime_diagnostics` prefix, exposing numeric durable-ingress and capacity
counters (including deferrals and forced shutdown cancellations) without changing
the JSON snapshot schema.

### Inspect Output Interpretation

| `medre inspect` output                                               | What to look for                                                                                                                               |
| -------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `event` — source_adapter, event_kind, payload                        | Event was stored correctly before delivery                                                                                                     |
| `receipts` — status, failure_kind, attempt_number, parent_receipt_id | Full delivery lifecycle. `attempt_number > 1` with `parent_receipt_id` chain indicates retry.                                                  |
| `receipts` — route_id                                                | Which route triggered the delivery                                                                                                             |
| `native-ref` — native_message_id, resolves_to                        | Maps transport-native IDs to canonical events                                                                                                  |
| `receipts --replay-run` — replay_run_id                              | Groups one replay-origin lineage, including later `source="retry"` attempts. Different run IDs identify distinct named best_effort executions. |

## Fake Bridge Smoke: Running the Tests

```bash
# Full fake bridge test suite (no network, no hardware)
uv run --no-sync pytest tests/test_fake_bridge_smoke.py -v
# Expected: 30+ passed in under 30 seconds

# Specific test class
uv run --no-sync pytest tests/test_fake_bridge_smoke.py::TestMatrixToMeshtastic -v
```

### Test Coverage Matrix

| Test Class                       | Flow                            | Key Assertions                                                                        |
| -------------------------------- | ------------------------------- | ------------------------------------------------------------------------------------- |
| `TestMatrixToMeshtastic`         | Matrix -> Meshtastic            | Event stored, receipt sent, native ref, accounting, route stats, no duplicate         |
| `TestMeshtasticToMatrix`         | Meshtastic -> Matrix            | Event stored, receipt sent, inbound native ref, outbound native ref, accounting       |
| `TestBidirectionalBridge`        | Matrix <-> Meshtastic           | Both directions deliver, no cross-contamination, two receipts                         |
| `TestFanoutDelivery`             | Matrix -> Meshtastic + MeshCore | Both targets receive delivery, two receipts, two native refs, error isolation         |
| `TestLoopPrevention`             | Self-loop                       | Delivery skipped, loop_prevented counter incremented, `suppressed` receipt persisted  |
| `TestReplyRelationPreservation`  | Reply event bridge              | Relations preserved in storage, fallback text rendered correctly                      |
| `TestRenderingContract`          | Various                         | RenderingResult shape, empty payload handling, unsupported kind = failure, truncation |
| `TestSnapshotReflectsBridgeFlow` | After delivery                  | Accounting counters, route stats, JSON-safe snapshot                                  |
| `TestRouteConfigThroughRuntime`  | Config -> Routes                | Config route registers, bidirectional expands, policy filters, disabled skipped       |

### Operator Smoke Command

```bash
# Default: uses shipped fake-bridge-smoke.yaml
medre smoke

# JSON report (machine-readable)
medre smoke --json

# Explicit config
medre smoke --config examples/configs/fake-bridge-smoke.yaml

# Custom message text
medre smoke --message "operator check $(date -Iseconds)"

# Run a specific scenario (choices: happy_path, renderer_failure,
# adapter_permanent_failure, adapter_transient_failure, capacity_rejection,
# degraded_live_health)
medre smoke --run-session --scenario <name> --json
```

The three execution modes are mutually exclusive: normal smoke accepts a custom
`--message` or source selector, drills use `--drill`, and session scenarios use
`--run-session --scenario`. Options from another mode are rejected rather
than silently ignored. All three accept `--config`, `--storage-path`, and `--json`.

### Smoke Persistence Caveat

Happy-path `medre smoke --run-session` checks every configured route/target pair
for every injected event, in both ingress modes. A surviving fanout target or a
later successful message cannot conceal a missing delivery. Failure reasons name
the affected event, route, and adapter. Callback sessions wait for complete
receipt evidence up to their polling deadline. Their fake receipts prove local
pipeline handoff; they do not prove recipient delivery on a live platform.

Without a config override, normal smoke uses the shipped in-memory fixture.
In-memory evidence disappears when the process exits; retain its JSON report
if you need to compare results later. For durable evidence, either configure
`storage.backend: sqlite` and a path in YAML, or use `--storage-path DB` to
select a SQLite file without rewriting the config.

`medre inspect` opens a SQLite database directly via `--storage-path`; it
does not accept a bridge configuration or select its storage backend. An
in-memory smoke run leaves no durable data to inspect. If the configuration
selects SQLite, use its resolved storage path; if you passed `--storage-path`
to smoke, inspect **that same file** after the process exits:

```bash
medre inspect event <event_id> --storage-path /tmp/medre-smoke.db
```

To persist smoke evidence to SQLite without editing the config, use `--storage-path`:

```bash
medre smoke --storage-path /tmp/medre-smoke.db --json
```

A successful fake smoke requires evidence for **every** configured route/target
pair matched by the single injected source event: successful outcomes,
persisted `sent` receipts, consistent delivery accounting, and a stopped
runtime confirmed by its final snapshot. If a receipt is missing, shutdown
fails, or the snapshot cannot establish the final state, the report fails.
This does not prove live SDK behavior or cover other route sources; run smoke
separately for each eligible source as needed.

## Docker SDK-Boundary Tests

```bash
# Prerequisites: Docker daemon running, SDK extras installed
# Install matrix, meshtastic in the MEDRE environment; see [installation](install.md)

# All Docker integration tests
uv run --no-sync pytest tests/integration/ -m docker -v

# Matrix (Synapse) only
uv run --no-sync pytest tests/integration/test_synapse_connectivity.py -m docker -v

# Meshtastic (meshtasticd) only
uv run --no-sync pytest tests/integration/test_meshtasticd_connectivity.py -m docker -v

# Synapse bridge smoke (full pipeline: real Matrix SDK -> PipelineRunner -> FakeMatrixAdapter)
uv run --no-sync pytest tests/integration/test_synapse_bridge_smoke.py -m docker -v
```

Docker tests are deselected by the default marker policy in `pyproject.toml`.
Select `-m docker` explicitly after installing the SDK and developer extras and
starting Docker. See [testing](../dev/testing.md) for the complete tier policy.

```bash
# Default: Docker tests collected but not run
uv run --no-sync pytest -q

# Explicitly skip Docker
MEDRE_SKIP_DOCKER=1 uv run --no-sync pytest tests/integration/ -v

# Run everything including Docker + live
uv run --no-sync pytest -m "" -v
```

### Failure Interpretation

| Symptom                                             | Likely cause                    | Action                                                                              |
| --------------------------------------------------- | ------------------------------- | ----------------------------------------------------------------------------------- |
| Docker tests skip with "Docker not available"       | Docker daemon not running       | Start Docker: `docker info`                                                         |
| Docker tests skip with "mtjk not installed"         | Meshtastic SDK not installed    | Install matrix, meshtastic in the MEDRE environment; see [installation](install.md) |
| Docker tests skip with "mindroom-nio not installed" | Matrix SDK not installed        | Install matrix, meshtastic in the MEDRE environment; see [installation](install.md) |
| Config validation exits 2                           | YAML syntax or credential error | `medre config check --config <path>`                                                |
| Routes validate exits 2                             | Unknown adapter ref in route    | Check adapter IDs in routes match adapters section                                  |

## Diagnostics Commands

```bash
# Build-time snapshot (no adapter start, no I/O)
medre diagnostics --config examples/configs/fake-bridge-smoke.yaml

# Live health refresh (starts adapters, polls health, stops)
medre diagnostics --refresh-health --config examples/configs/fake-multi-adapter.yaml
```

### Storage Path in Diagnostics

Use `medre paths` to inspect resolved locations and `medre storage status` to
assess a database's catalog compatibility with the same exact validation
storage startup applies. Storage-only CLI evidence does
not populate the config-backed `config_summary` section.

```bash
medre paths
medre storage status --storage-path /path/to/medre.db
```

The storage path is derived from `MedrePaths.database_path` (see [storage spec](../spec/storage.md) Section 2.3). In XDG mode, it resolves to `~/.local/state/medre/medre.sqlite`. In `MEDRE_HOME` mode, it resolves to `$MEDRE_HOME/state/medre.sqlite`. When diagnosing schema mismatches between core builds, stop the runtime and preserve
the SQLite database **and its WAL sidecars** before considering a reset. See
[stale storage reset](operator-workflows.md#stale-storage-reset).

## Evidence Assertion Criteria

### Unidirectional Bridge (A -> B)

Required assertions:

1. **Inbound event persisted**: `storage.get(event_id)` returns the canonical event with correct `source_adapter`, `event_kind`, and payload.
2. **Route selected**: The pipeline outcome has `route_id` matching the configured route. `route_stats.snapshot()` shows `delivered >= 1`.
3. **Rendered outbound payload**: Target adapter's `delivered_payloads` contains a `RenderingResult` with `target_adapter` matching the target.
4. **DeliveryReceipt persisted**: `storage.list_receipts_for_event(event_id)` returns at least one receipt with `status == "sent"`, `target_adapter` matching, `route_id` matching, `source == "live"`.
5. **NativeMessageRef persisted**: `storage.resolve_native_ref(adapter, channel, native_id)` returns the canonical `event_id`. Only when the adapter returns a `native_message_id`.
6. **Runtime accounting**: `accounting.snapshot()` shows `inbound_accepted == 1`, `outbound_attempts >= 1`, `outbound_delivered >= 1`.
7. **No duplicate delivery**: `len(target_adapter.delivered_payloads) == 1` exactly.

### Bidirectional Bridge (A <-> B)

In addition to unidirectional criteria for each direction:

1. **Config expansion**: Bidirectional `RouteConfig` produces exactly two registered `Route` objects (forward + reverse).
2. **Both directions deliver**: Events from A deliver to B, and events from B deliver to A, without cross-contamination.
3. **Independent receipts**: Each direction produces its own receipt with the correct `target_adapter`.
4. **Accounting reflects both**: `inbound_accepted == 2`, `outbound_delivered == 2` after one event in each direction.

### Fanout (A -> B, C)

1. **All targets receive**: Each target adapter has `len(delivered_payloads) == 1`.
2. **Multiple receipts**: `storage.list_receipts_for_event(event_id)` returns one receipt per target.
3. **Multiple native refs**: One `NativeMessageRef` per target that returns a native ID.
4. **Accounting**: `outbound_attempts == N`, `outbound_delivered == N`.
5. **Error isolation**: When one target fails, other targets still receive delivery.

### Loop Prevention

1. **Self-loop guard**: When `target_adapter == source_adapter`, the pipeline returns `outcome.status == "skipped"` with error containing "loop_prevented".
2. **No delivery**: The target adapter has zero delivered payloads.
3. **Suppressed receipt**: A `DeliveryReceipt` with `status="suppressed"` is persisted.
4. **Accounting**: `loop_prevented >= 1`.
5. **Event still stored**: The inbound event is persisted even though delivery was skipped.

## Available Drills

### Runtime Failure Drills

| Drill name                  | What it proves                                                                                                                         |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `renderer_failure`          | Unhandled event kind produces `RENDERER_FAILURE` receipt, no retry                                                                     |
| `adapter_permanent_failure` | Non-recoverable adapter error produces `ADAPTER_PERMANENT` receipt, no retry                                                           |
| `adapter_transient_failure` | Transient error triggers retry with `ADAPTER_TRANSIENT` receipt chain                                                                  |
| `capacity_rejection`        | Delivery capacity exhaustion produces `delivery_capacity_exceeded`                                                                     |
| `shutdown_rejection`        | In-flight deliveries during shutdown produce `shutdown_rejection` with either `shutdown_drain_timeout` or `delivery_rejected_shutdown` |
| `replay_duplicate_risk`     | best_effort replay produces duplicate receipts per run                                                                                 |
| `degraded_live_health`      | Adapters can report degraded/failed health without runtime exit                                                                        |

### Pre-Runtime Drills

| Drill name                 | What it proves                                                           |
| -------------------------- | ------------------------------------------------------------------------ |
| `bad_route_config`         | Unknown adapter ref in route causes `RouteValidationError`               |
| `all_adapters_build_fail`  | Total build failure causes all adapters to fail construction             |
| `partial_degraded_startup` | Partial adapter start allows runtime to enter READY with degraded health |
| `all_adapters_start_fail`  | Total startup failure prevents READY state                               |

Run pre-runtime drills with:

```bash
medre smoke --drill DRILL_NAME --config /tmp/medre-smoke.yaml --json
```

These four programmatic drills use synthetic instances of one installed fake
adapter. Their JSON includes `adapter_transports` (instance ID to actual
transport) and `coverage_scope: synthetic_adapter_instances`. The bad-route
fixture uses the neutral instance ID `source`. Startup totals count independent
instances, so a three-instance drill can run with one adapter installed; it
proves generic lifecycle supervision. Cross-transport behavior has its own
compatibility tests. With no adapter installed, the drill fails with an
installation reason and an empty assignment map.

Each drill **exits 0** when the expected failure is correctly observed. The drill report documents what exit code and error the runtime would produce if run independently.

## Bug Report Artifacts

When filing a bug against MEDRE evidence, delivery, or runtime behavior, attach:

1. **`medre evidence --storage-path <db> --json`** output.
2. **`medre inspect` outputs** showing the specific receipt, event, or ref in question.
3. **Config file** with secrets redacted.
4. **`medre version`** output.
5. **`medre paths`** output (for path-related issues).

Name files descriptively: `bundle-<date>.json`, `bundle-health-<date>.json`, `inspect-receipts-<event_id>.json`.

## Operator Traceability Questions

The evidence bundle and report dicts answer common operator questions without needing to read source code or logs. Here is a reference for what to look for:

### "Was this event processed?"

Check `event_summary` in the evidence bundle. If present, the event was stored. If `None`, the event was not found in storage.

```bash
medre inspect event <event_id> --storage-path /path/to/medre.sqlite
```

### "Which route matched?"

Check `route_id` on the receipt or in the `delivery_state_by_target` entry. The `route_id` identifies which route configuration rule triggered the delivery.

### "Which target was selected?"

Check `event_id`, `delivery_plan_id`, `target_adapter`, and `target_channel` in the receipt. The composite key `(event_id, delivery_plan_id, target_adapter, target_channel)` identifies the event-scoped delivery target. `route_id` is provenance describing which route produced that delivery; it is not part of lifecycle identity.

### "What plan ID was assigned?"

Check `delivery_plan_id` on the receipt. Plan IDs are deterministic — the same event with the same route configuration produces the same plan ID regardless of whether it was a live delivery or a replay run. This means repeated replays produce predictable plan IDs.

### "What strategy was chosen?"

Check `delivery_strategy` in the report dict. Receipts persist this as a
structured planning field; receipts constructed without a plan carry `None`.
Common values are `"direct"`
(native delivery), `"fallback_text"` (degraded rendering), and `"skip"`
(suppressed before delivery); transport-specific strategies such as LXMF
delivery methods may also appear.

### "What capability field drove the decision?"

Check `capability_field` in the report dict. This is copied from the persisted
receipt capability decision and identifies which adapter capability field (for
example `reactions`, `replies`, or `text`) caused the strategy decision. It is
`None` for loop-suppressed or policy-suppressed deliveries because those guards
are not capability decisions, and for receipts constructed without a plan.

### "What is the delivery status?"

Check `status` on the receipt:

| Status          | Kind      | Meaning                                                               |
| --------------- | --------- | --------------------------------------------------------------------- |
| `sent`          | attempt   | Adapter accepted the delivery.                                        |
| `queued`        | attempt   | Delivery enqueued, awaiting adapter confirmation.                     |
| `failed`        | attempt   | Dispatch failed and may be retryable.                                 |
| `suppressed`    | lifecycle | Core/runtime suppressed delivery without recording transport success. |
| `dead_lettered` | lifecycle | Retry budget exhausted or delivery became permanently undeliverable.  |
| `cancelled`     | lifecycle | Delivery was explicitly cancelled.                                    |
| `abandoned`     | lifecycle | Durable execution was abandoned and must not be redispatched.         |

Lifecycle receipts do not represent additional transport sends. In the common guard-suppression case, `suppressed` means a guard fired before the adapter was called. A `failed` receipt records dispatch-attempt evidence; `dead_lettered`, `cancelled`, and `abandoned` describe lifecycle decisions rather than additional sends.

### "Why did delivery fail?"

Check these fields together:

- `failure_kind` — the high-level category (e.g. `capability_suppressed`, `loop_suppressed`, `adapter_transient`)
- `failure_kind_detail` — more specific (e.g. `e2ee_blocked`, `queue_rejected`)
- `suppression_reason` — human-readable display reason (`capability_reason`
  when the receipt carries one; otherwise the sanitized suppression `error`)
- `error` — the raw error message

### "Was this live, replay, or a retry from replay?"

Read `source` and `replay_run_id` independently. `source` is the dispatch mechanism (`"live"`, `"replay"`, or `"retry"`). A non-null `replay_run_id` records replay origin and is preserved on later retry attempts, so a replay-origin retry has `source="retry"` plus the original run ID.

### "How many retry attempts occurred?"

Check `latest_attempt_number` / `latest_attempt_status` in the delivery ledger,
or inspect attempt receipts directly. Each actual retry dispatch increments the
attempt number. A linked lifecycle `dead_lettered` receipt keeps the same
causative attempt number and records the terminal transition without inventing
another send. `lifecycle_status` is the current MEDRE-owned state.

```sql
SELECT receipt_id, receipt_kind, status, attempt_number, parent_receipt_id,
       failure_kind, next_retry_at
FROM delivery_receipts
WHERE event_id = '<event_id>'
  AND delivery_plan_id = '<plan_id>'
ORDER BY attempt_number, sequence;
```

### "Were suppressed deliveries retried?"

No. Suppressed deliveries (status `suppressed`) do not create retryable outbox work. Their `next_retry_at` is always `None`, and the durable outbox does not return them to `retry_wait`. Suppression indicates a guard prevented delivery entirely — it is not a transient condition that retrying would resolve.

## Adapter Status Lifecycle

Adapters present one of the following operator-visible statuses, derived from configuration, runtime state, and health checks:

| Status           | When you see it                                                 | What it means                                                       |
| ---------------- | --------------------------------------------------------------- | ------------------------------------------------------------------- |
| `disabled`       | Config has `enabled = false`                                    | Adapter is present in config but intentionally excluded.            |
| `not_configured` | No adapter entry for this transport/ID in config                | No configuration exists. No adapter object is constructed.          |
| `configured`     | Valid config entry exists, runtime has not started              | Config is valid but the adapter has not been built or started.      |
| `starting`       | Runtime is in the startup phase                                 | The adapter is between build and start. Transient, visible in logs. |
| `connected`      | Health check reports `connected == True`, health OK             | Adapter is connected and operating normally.                        |
| `unavailable`    | Health check reports `connected == False`, no error             | Transport endpoint is not reachable right now.                      |
| `failed`         | Health check reports `health == "failed"`, or build/start error | Non-recoverable failure. Adapter is not connected.                  |
| `stopped`        | Runtime shutdown completed                                      | Adapter was running and has been stopped cleanly.                   |
| `degraded`       | Health check reports `health == "degraded"`                     | Adapter is connected but experiencing transient errors.             |

These statuses are not a state machine enforced in code. They are evidence labels that operators can observe through `medre diagnostics`, snapshot output, and log entries. An adapter can go from `failed` to `connected` across a runtime restart if the underlying cause is resolved.

Check adapter status at any time:

```bash
# Build-time snapshot (no adapter start)
medre diagnostics --config my-bridge.yaml

# Live health refresh (starts and polls adapters)
medre diagnostics --refresh-health --config my-bridge.yaml
```

## Shutdown Delivery Evidence

When the runtime shuts down, the delivery evidence system records what happened to in-flight work:

| Scenario                                           | Evidence produced                                                                             |
| -------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| In-flight delivery completes during drain period   | Normal receipt with final status (`sent` or `failed`)                                         |
| In-flight delivery abandoned after drain timeout   | Suppressed receipt with failure_kind `shutdown_rejection`, error `shutdown_drain_timeout`     |
| New delivery rejected because shutdown is underway | Suppressed receipt with failure_kind `shutdown_rejection`, error `delivery_rejected_shutdown` |
| Retry receipt evidence at shutdown                 | No change; receipt remains immutable evidence                                                 |
| Pending outbox item at shutdown                    | No change; outbox row remains resumable work for next startup                                 |

Non-terminal outbox items are not cancelled during shutdown. They survive in SQLite and are processed on next startup through `claim_due_outbox_items()` by the RetryWorker or the normal dispatch/reclaim paths. Receipts remain immutable evidence and are not scheduling work. This is an intentional design choice: non-terminal outbox work is preserved as resumable work, not implicitly transitioned to a cancelled state. The `ShutdownEvidence` record (in the evidence bundle) reports `resume_expected=True` when pending work was left at shutdown, and `outbox_shutdown_policy="resumable"` signals the resumable policy is active. Operators can inspect `pending_outbox_counts` in the shutdown evidence to see exactly which statuses and counts were preserved.

Use `--snapshot-on-shutdown PATH` to capture the final runtime state including counters, route stats, and the bounded event buffer:

```bash
medre run --config my-bridge.yaml --snapshot-on-shutdown /tmp/shutdown-snapshot.json
```

## Live Validation Boundaries

MEDRE distinguishes three levels of real-endpoint validation. Each level validates different properties:

| Boundary     | Validates                                        | Does not validate                                           |
| ------------ | ------------------------------------------------ | ----------------------------------------------------------- |
| Docker       | SDK integration, adapter wiring, config loading  | External network, federation, hardware, real-world rates    |
| Live service | Network connectivity, protocol compliance, auth  | Hardware, RF behavior, physical device interaction          |
| Hardware     | Physical radio operation, firmware, send/receive | Network federation, server-side behavior, multi-device mesh |

Docker evidence is not hardware evidence. A Docker container running Synapse
proves the Matrix SDK works; it does not prove the adapter can talk to a real
homeserver over the internet. A physical Meshtastic radio connected via serial
proves hardware interaction; it does not prove the Matrix integration.

No Matrix transport beyond Docker localhost has been validated. No Meshtastic,
MeshCore, or LXMF hardware validation is claimed for the current tree — the dated
historical records in the adapter repositories are history, not current proof.
See "What Remains Unproven" below for the complete list.

## What Remains Unproven

| Capability                                     | Status     | Notes                                                                                                                                                                                       |
| ---------------------------------------------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Live external Matrix (beyond Docker localhost) | Not proven | Docker tests use loopback Synapse only                                                                                                                                                      |
| Real radio hardware (Meshtastic/MeshCore/LXMF) | Not proven | No current-tree hardware validation; dated history only (MeshCore BLE bridge June 2026, Meshtastic serial CLI capture May 2026). Meshtastic inbound live bridge test remains hardware-gated |
| Final delivery ACK / remote receipt            | Not proven | Radio is fire-and-forget; Matrix is server-level only                                                                                                                                       |
| Replay deduplication                           | Not proven | Replay produces duplicates by design                                                                                                                                                        |
| Active restart / supervision                   | Not proven | No per-adapter restart, no auto-remediation                                                                                                                                                 |
| Background health polling                      | Not proven | Manual `--refresh-health` only; the `--status-file` heartbeat republishes the last observation and does not poll adapters                                                                   |
| Sustained throughput                           | Not proven | All tests are smoke tests, not load tests                                                                                                                                                   |
| Network resilience / reconnection              | Not proven | No live failure/reconnect test                                                                                                                                                              |
| Cross-instance loop prevention                 | Not proven | Loop prevention is local-process only                                                                                                                                                       |
| Third-party Matrix inbound                     | Not proven | Bridge smoke uses HTTP API sender, not a second Matrix client                                                                                                                               |
| Full cross-transport relay                     | Not proven | Bridge smoke routes real Matrix to fake outbound                                                                                                                                            |

## Convergence Diagnostics

The evidence bundle includes a `convergence_summary` that classifies every delivery target's state by cross-referencing outbox and receipt statuses. When collected with an `event_id`, the summary is event-scoped; without, it provides the global view across all delivery targets. Global convergence is bounded at 10 000 receipts and 10 000 outbox rows. When either cap is reached, the storage section status is `"partial"` and the section data includes a `convergence_truncated_warning` string. Treat capped global evidence as incomplete — some delivery targets may be missing from the analysis.

### Reading Convergence Output

The convergence summary has three fields to check first:

| Field             | What to look for                                                                   |
| ----------------- | ---------------------------------------------------------------------------------- |
| `worst_severity`  | If `"inconsistent"`, investigate the targets with that severity.                   |
| `severity_counts` | How many targets at each level. Any non-zero `inconsistent` count needs attention. |
| `targets`         | Per-target details with `outbox_status`, `current_receipt_status`, and `warnings`. |

### Per-Target Details

Each target in the convergence summary includes:

- `event_id`, `delivery_plan_id`, `target_adapter`, `target_channel`: identifies the logical delivery target; event identity matters in global summaries because plan IDs are not globally unique.
- `outbox_status`: the outbox item status (or `null` if no outbox item).
- `current_receipt_status`: the receipt committed by the current outbox generation; when no outbox exists, the current immutable authority (or `null` if neither exists).
- `severity`: `safe`, `degraded`, or `inconsistent`.
- `warnings`: human-readable messages explaining why this severity was assigned.

### Operator Actions by Severity

#### `safe`

No action needed. Outbox and receipts agree on the delivery state.

#### `degraded`

Work is stalled or mid-flight. This is normal for recent events during startup recovery. If degraded persists well after startup, check whether:

- The RetryWorker is enabled and processing due outbox work.
- `claim_due_outbox_items()` is reclaiming expired-lease `in_progress` rows; `queued` rows are the durable confirmation-pending disposition and are never reclaimed (see [Confirmation-pending recovery](confirmation-pending-recovery.md)).
- The adapter is connected and accepting deliveries.

For a live runtime snapshot, also check `retry.previous_run_in_progress` and
the runtime event buffer. A positive value, paired with
`retry_unfinished_work_detected`, means the process started while durable
`in_progress` rows already existed. Those rows predate the current worker
generation, but the signal does **not** prove a prior RetryWorker abandonment:
an unexpired lease can legitimately delay reclamation. `retry.abandoned`
instead describes abandonment of the current in-memory worker generation.

#### `inconsistent`

State mismatch that cannot be explained by normal flow. Investigate the specific target:

1. Check the event-scoped receipt chain:

   ```sql
   SELECT receipt_id, receipt_kind, status, attempt_number, parent_receipt_id,
          failure_kind, created_at
   FROM delivery_receipts
   WHERE event_id = '<event_id>'
     AND delivery_plan_id = '<plan_id>'
   ORDER BY sequence;
   ```

2. Check the event-scoped outbox item status:

   ```sql
   SELECT outbox_id, status, attempt_number, updated_at
   FROM delivery_outbox
   WHERE event_id = '<event_id>'
     AND delivery_plan_id = '<plan_id>';
   ```

3. Determine whether the outbox or receipt is the stale record. The outbox is the operational authority for current state; receipts are the immutable evidence trail.

4. If the outbox is stale (terminal but receipt shows non-terminal), consider replaying the event after resolving the underlying cause.

5. If the receipt is stale (non-terminal but outbox is terminal), the delivery likely completed successfully and the receipt chain may be incomplete.

### Orphan and Lineage Findings

The convergence system also detects orphaned and invalid-lineage records when supplied with an event catalogue:

| Finding kind                       | What it means                                                | What to do                                                                                      |
| ---------------------------------- | ------------------------------------------------------------ | ----------------------------------------------------------------------------------------------- |
| `orphaned_outbox`                  | Outbox item references an event that no longer exists.       | Cancel or abandon the orphaned outbox row if the event was intentionally deleted.               |
| `orphaned_parent_receipt`          | Receipt references a parent receipt that does not exist.     | Check for data loss. The receipt lineage is broken.                                             |
| `cross_plan_parent`                | Receipt's parent belongs to a different delivery plan.       | Retry lineage crossed plan boundaries. Investigate the delivery chain.                          |
| `cross_event_parent`               | Receipt's parent belongs to a different event.               | Retry lineage crossed event boundaries. Investigate the delivery chain.                         |
| `missing_delivery_plan_id`         | Retry receipt has no delivery plan ID.                       | The retry may resolve on its own. Check the original delivery.                                  |
| `dead_lettered_retryable_mismatch` | Outbox is dead-lettered but current receipt is non-terminal. | The item might still be retryable. Consider replay if the underlying failure cause is resolved. |

All findings are detection-only. No automatic repair occurs.

## Lifecycle Convergence Findings

The evidence bundle also includes a `lifecycle_convergence_report`. When collected with an `event_id`, the report is event-scoped; without, it provides the global view across all delivery targets. This report contains specific findings about contradictions between outbox and receipt state machines, retry metadata problems, stalled plans, and sequence anomalies. It is separate from the `convergence_summary` (which gives overall target health) and the `orphan_report` (which detects broken lineage).

### Reading Lifecycle Convergence Output

The lifecycle convergence report has three fields to check first:

| Field             | What to look for                                                                      |
| ----------------- | ------------------------------------------------------------------------------------- |
| `worst_severity`  | If `"inconsistent"`, there are data-integrity contradictions that need investigation. |
| `severity_counts` | How many findings at each level. Any non-zero `inconsistent` count needs attention.   |
| `findings`        | Individual findings with `kind`, `record_id`, `details`, and `extra` context.         |

### Finding Kinds and Operator Actions

All findings are detection-only; the closed `kind` enum is normative in
[spec/diagnostics-evidence.md](../spec/diagnostics-evidence.md) §23.

| Kind                                  | Severity     | Meaning and action                                                                                            |
| ------------------------------------- | ------------ | ------------------------------------------------------------------------------------------------------------- |
| `terminal_receipt_nonterminal_outbox` | degraded     | Receipt finished, outbox still non-terminal. Usually a timing artifact; persistent cases = stale outbox row.  |
| `terminal_outbox_nonterminal_receipt` | inconsistent | Outbox terminal but current receipt non-terminal. Delivery likely completed; receipt chain may be incomplete. |
| `retry_wait_missing_next_retry`       | inconsistent | `retry_wait` without valid `next_attempt_at`. Scheduler cannot retry; replay or correct the value.            |
| `receipt_outbox_mismatch`             | degraded     | Statuses contradict normal flow beyond a terminal/non-terminal mismatch. Check for in-progress transition.    |
| `next_retry_in_past`                  | degraded     | `next_attempt_at` overdue. RetryWorker behind or bad timestamp; check the worker is processing.               |
| `retryable_without_retry_metadata`    | degraded     | Retryable receipt missing scheduling fields. If retry is enabled it may never be picked up; replay.           |
| `stalled_delivery_plan`               | degraded     | Non-terminal outbox untouched past the stall threshold (default 1 h). Check claiming worker health.           |
| `attempt_count_regression`            | inconsistent | Later receipt has a lower attempt number. Audit the receipt chain for the delivery target.                    |
| `receipt_sequence_gap`                | degraded     | Receipt sequence numbers skip. Possible lost receipts or concurrent attempts.                                 |

Shared drill-down for any finding on a specific target:

```sql
SELECT outbox_id, status, attempt_number, next_attempt_at, updated_at
FROM delivery_outbox
WHERE event_id = '<event_id>' AND delivery_plan_id = '<plan_id>';
SELECT receipt_id, receipt_kind, status, attempt_number, parent_receipt_id,
       sequence, failure_kind, created_at
FROM delivery_receipts
WHERE event_id = '<event_id>' AND delivery_plan_id = '<plan_id>'
ORDER BY sequence;
```

Determine which record is stale: the outbox is the operational authority for
current state; receipts are the immutable evidence trail. If the outbox is
stale (terminal receipt, non-terminal outbox), the delivery completed and the
row may need operator attention if it does not converge via reclaim. If the
receipt is stale, the chain may be incomplete — check whether the adapter
callback arrived and a supplemental receipt should exist.

### Important Constraints

- Lifecycle convergence diagnostics are **deterministic and read-only**. They never change retry scheduling, worker behavior, or storage state.
- No automatic repair occurs. All findings are for operator inspection only.
- Findings follow the `LifecycleConvergenceFinding` JSON Schema type with a closed `kind` enum. Each finding includes `kind`, `severity`, `record_id`, `record_type`, `details`, and `extra` fields.

## Convergence Surfaces Overview

The evidence bundle exposes three distinct convergence/diagnostic surfaces. Each answers a different question:

| Surface                        | Answers                                                                     | Scope                                                                                                                           |
| ------------------------------ | --------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `convergence_summary`          | "Is this target healthy overall?"                                           | Per-target classification (safe / degraded / inconsistent) with `outbox_status` and current receipt status.                     |
| `orphan_report`                | "Are there broken lineages or recovery anomalies?"                          | Orphaned records, invalid parent chains, and four recovery-convergence finding kinds.                                           |
| `lifecycle_convergence_report` | "What specific lifecycle contradictions exist between outbox and receipts?" | Nine specific finding kinds covering status mismatches, retry anomalies, stalled plans, sequence gaps, and attempt regressions. |

These surfaces are complementary, not redundant. Start with `convergence_summary.worst_severity` to triage. If `inconsistent`, check `lifecycle_convergence_report.findings` for the specific contradiction. If `orphan_report.total_findings > 0`, check whether lineages or recovery ownership are broken.

All three surfaces are detection-only. None of them repair state, block startup, or change worker behavior.

## Recovery Ownership Evidence

The evidence bundle includes `recovery_summary` and `recovery_ledger` fields that document what happened to outbox items at startup recovery time. This is an accountability mechanism — it makes startup recovery behavior observable and provably race-safe.

### Recovery Ownership Statuses

Every outbox item is classified into exactly one recovery ownership status:

| Status                 | What it means                                                                                |
| ---------------------- | -------------------------------------------------------------------------------------------- |
| `recoverable`          | Non-terminal and not yet claimed for recovery.                                               |
| `claimed_for_recovery` | Moved to `in_progress` with a recovery context (lease set, worker identity assigned).        |
| `reclaimed`            | Previously in a resumable state (`pending` or `retry_wait`) and has been reclaimed.          |
| `abandoned`            | Previously `in_progress` but recovery was abandoned (e.g. drain timeout).                    |
| `unrecoverable`        | Terminal status — does not require recovery.                                                 |
| `skipped`              | Retry-eligible with future `next_attempt_at`, or `in_progress` with active lease — deferred. |

### Recovery Sources

Each ownership action carries a `recovery_source`:

| Source                  | When it fires                                                                                    |
| ----------------------- | ------------------------------------------------------------------------------------------------ |
| `startup_recovery`      | Outbox item reclaimed during runtime startup by the `RetryWorker` at boot.                       |
| `retry_worker_recovery` | Outbox item reclaimed during steady-state retry polling by the `RetryWorker`.                    |
| `snapshot_diagnostics`  | Diagnostic classification from stored snapshots — no runtime startup occurred, no live recovery. |
| `replay_execution`      | Reserved for future replay recovery. Not currently produced.                                     |

### Snapshot vs. Real Recovery — Important Distinction

Recovery evidence exists at three levels that operators must not conflate:
real startup recovery (a genuine boot cycle with a `BootSummary`-scoped
`recovery_run_id`), evidence-bundle snapshot diagnostics (a diagnostic
reconstruction from stored outbox state, using a snapshot-scoped run ID), and
per-event recovery diagnostics (classification only; the per-event collector
has no boot context and uses `recovery_run_id=None`). Do not interpret
snapshot-derived `recovery_summary`/`recovery_ledger` values as proof that
startup recovery ran — check `recovery_source`:
`snapshot_diagnostics` means reconstruction; `startup_recovery` and
`retry_worker_recovery` mean real runtime reclamation.

### Reading Recovery Evidence

The `recovery_summary` has these fields to check:

| Field                 | What to look for                                                                                           |
| --------------------- | ---------------------------------------------------------------------------------------------------------- |
| `total_items`         | Total outbox items examined.                                                                               |
| `consistency_valid`   | Must be `true` — invariants hold (sum of categories equals total).                                         |
| `by_source`           | Count per `recovery_source`. If all are `"snapshot_diagnostics"`, this is a snapshot, not a real recovery. |
| `recoverable_items`   | Items available for reclaim at next startup.                                                               |
| `unrecoverable_items` | Terminal items (no recovery needed).                                                                       |

The `recovery_ledger` provides per-item detail. Each action has `ownership_action`, `prior_status`, `observed_status`, `recovery_source`, and a human-readable `reason`.

### Recovery Convergence Findings

Four finding kinds extend the convergence diagnostics for recovery-specific anomalies. They appear in the `orphan_report`:

| Finding Kind               | Severity       | What it means                                                                                  |
| -------------------------- | -------------- | ---------------------------------------------------------------------------------------------- |
| `recovered_not_progressed` | `degraded`     | Outbox was recovered but the current receipt hasn't progressed since the previous shutdown.    |
| `repeatedly_reclaimed`     | `degraded`     | Same outbox item appears in multiple recovery ledgers with different `recovery_run_id` values. |
| `reclaimed_then_terminal`  | `inconsistent` | Outbox is terminal but current receipt is non-terminal.                                        |
| `reclaimed_then_orphaned`  | `inconsistent` | Outbox was recovered but its `event_id` is absent from the known event catalogue.              |

## See Also

- [recovery-and-replay.md](recovery-and-replay.md) — crash recovery, orphan detection, replay modes
- [troubleshooting.md](troubleshooting.md) — failure drill interpretation, routing diagnostics
- [Matrix adapter setup](https://github.com/jeremiah-k/medre-adapter-matrix/blob/main/docs/setup.md) and validation
- [Meshtastic adapter setup](https://github.com/jeremiah-k/medre-adapter-meshtastic/blob/main/docs/setup.md) and validation

### Optional process status heartbeat

`medre run --config bridge.yaml --status-file /private/runtime.json` publishes
an atomic, content-free JSON heartbeat every five seconds and on lifecycle
transitions. The parent directory must already exist; use a dedicated private
`.json` file with one writer. Existing unrelated files are rejected before
startup. The output is initialized after configuration loading and must not
coincide with the config, shutdown snapshot or configured SQLite database.
An abrupt termination leaves the last observation, which consumers must age
out (a suggested maximum age is 30 seconds). File publication failure after
startup does not stop message routing. The five-second heartbeat cadence is
not a health-polling cadence: adapter health is sampled at startup and during
explicit `--refresh-health` runs, and the heartbeat republishes the last
observation between samples.

The `medre.runtime-status.v1` document contains

- `run_id`,
- `process_id`,
- Unix `updated_at`,
- `phase` (`starting`, `running`, `stopping`, `stopped`, `failed`),
- `health_scope` (`unavailable`, `startup`, `retained`),
- `runtime_health`,
- `health_observed_at` (aggregate publication time, not each adapter's
  sampling time; null for startup and unavailable scopes),
- `adapters_started`,
- `startup_routes_registered`, and
- `startup_routes_blocked`.

Unknown values are null. The route counts are startup-derived expanded-route
counts, not current route health; retained after startup through shutdown when
known.

File writes use a single off-loop worker with a one-second wait budget. A
stalled filesystem may leave a stale observation, including at shutdown. On
Windows a reader that holds the file open blocks its replacement; the
publication then leaves the last good file and logs once, and the next
publication after the reader closes the file succeeds. Readers should open,
read, and close the file. Use a dedicated private directory on a local
filesystem.

The heartbeat never opens another adapter, polls a radio, queries storage,
exposes message content, or constitutes delivery evidence. A fresh heartbeat
is not proof of fresh health observations or recipient delivery.

### medre probe: health checks on the status file

`medre probe` reads the same heartbeat with a tiny stdlib-only evaluator and
answers one question per invocation. It never loads adapters, SDKs, config,
or storage, and it opens, reads, and closes the file in one step, so it is
safe to run as a frequent container health check.

Run the bridge in one shell (it stays in the foreground until shutdown) and
probe from another. On a plain host, create a user-owned status directory
first (`install -d -m 700 ~/.local/state/medre`); `medre run` fails before
starting when the directory is missing, and `/run/medre` itself needs root
privileges to create:

```bash
# Shell A: publishes the heartbeat until the bridge stops.
medre run --config bridge.yaml --status-file ~/.local/state/medre/runtime.json
```

```bash
# Shell B: while Shell A is running.
# Is the process making progress? (running or stopping phase, fresh file)
medre probe liveness --status-file ~/.local/state/medre/runtime.json

# Did startup finish? (running phase with at least one started adapter)
medre probe startup --status-file ~/.local/state/medre/runtime.json

# Is the bridge usable? (running, adapters started, health not failed,
# known startup route counts with none blocked)
medre probe readiness --status-file ~/.local/state/medre/runtime.json --json
```

Modes and defaults:

| Mode        | Passes when                                                                                            | Default max age |
| ----------- | ------------------------------------------------------------------------------------------------------ | --------------- |
| `liveness`  | Fresh heartbeat with phase `running` or `stopping`                                                     | 45s             |
| `startup`   | Fresh heartbeat with phase `running` and `adapters_started >= 1`                                       | 30s             |
| `readiness` | Startup conditions, known healthy or degraded health, and known startup route counts with none blocked | 30s             |

Readiness details:

- Degraded health passes readiness (MEDRE's intentional partial operation
  stays ready); failed or unavailable health fails it. Add `--require-healthy` to also
  reject degraded health.
- Zero registered startup routes, any blocked startup routes, or unknown
  route counts fail readiness. Liveness ignores those counts and adapter
  health while the process is running or stopping. If every adapter fails
  during startup, MEDRE exits and the container restart policy takes effect.
  Startup route counts describe registration, not current delivery health.
- `--max-health-age SECONDS` opts into requiring retained adapter health
  observed within that window; it fails when health scope is not `retained`
  or the observation is older than the window.

Every mode also rejects

- missing, symlinked, non-regular, oversized, or malformed files (including
  duplicate JSON members),
- unsupported schemas,
- stale heartbeats,
- timestamps far in the future, and — unless `--no-process-check` is passed —
  observations that predate the current container's PID 1 or the heartbeat
  PID's current process start time, or heartbeat PIDs that no longer exist.

This last fence is what lets a restarted container fail closed instead of
qualifying on its predecessor's surviving status file. The fence needs
readable process metadata for PID 1 and the heartbeat PID in the same PID
namespace: where the kernel hides it, the probe still verifies PID existence
but cannot date the process and skips that start-time comparison.

Use `--no-process-check` only for offline inspection where `/proc` lifetime
verification is impossible.

`--max-age SECONDS` and `--max-future-skew SECONDS` override the freshness
budgets. `--json` prints the structured result (`ok`, `mode`, `code`,
`reason`, plus observed fields) when the probe returns a verdict (exit 0
on pass or 1 on failure). Command-line usage errors return exit 2 with an
error on stderr.
Human output prints a one-line verdict to stdout on success and stderr on
failure.

### MEDRE_STATUS_FILE environment variable

`medre run` and `medre probe` both read `MEDRE_STATUS_FILE` when
`--status-file` is omitted; an explicit `--status-file` always wins. Empty
or whitespace-only values select nothing. Set it in every shell that runs
one of the two commands:

```bash
# Shell A: publishes the heartbeat there.
export MEDRE_STATUS_FILE=~/.local/state/medre/runtime.json
medre run --config bridge.yaml
```

```bash
# Shell B: reads the same file while Shell A runs.
export MEDRE_STATUS_FILE=~/.local/state/medre/runtime.json
medre probe readiness
```

The variable selects a file path only. It does not override any parsed
configuration field, so it is a discovery variable like `MEDRE_CONFIG`, not
a config override like `MEDRE_DB_PATH`.
