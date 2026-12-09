# Diagnostics and Evidence Specification

> **Status:** Active
> **Classification:** Normative
> **Authority:** Authoritative specification for diagnostics shape, runtime snapshots, evidence classification, and evidence collection
> **Last reviewed:** 2026-11-19

This document defines the normative contract for the MEDRE diagnostics subsystem, runtime snapshot layer, and operational evidence collection. Every runtime component, adapter, test harness, and operator tool that produces or consumes diagnostic data or evidence MUST conform to this specification.

The key words "MUST", "MUST NOT", "REQUIRED", "SHALL", "SHALL NOT", "SHOULD", "SHOULD NOT", "RECOMMENDED", "MAY", and "OPTIONAL" in this document are to be interpreted as described in RFC 2119.

## 1. Scope

This specification governs:

- Common and per-adapter diagnostic key shapes.
- The `RuntimeSnapshot` dataclass and its serialization contract.
- Health normalization vocabulary and provenance semantics.
- Evidence bundle structure, classification, and provenance levels.
- Sanitization guarantees for all diagnostic and evidence paths.
- Evidence boundary definitions (live, docker, hardware).
- Limitations of what evidence can and cannot prove.
- Contractual guarantees.

## Structured correlation and metric export

MEDRE-managed structured JSON logs inherit execution correlation from a task-local
context. Available fields include `trace_id`, `event_id`,
`conversation_id`, `route_id`, `delivery_plan_id`, `target_adapter`,
`outbox_id`, `receipt_id`, `source`, and `replay_run_id`. Nested target
fan-out scopes MUST restore their parent context and MUST NOT leak correlation
fields across asyncio tasks. Potentially sensitive/high-cardinality target channel
identifiers are not injected automatically.

Without `--format`, `medre diagnostics` and
`medre diagnostics --refresh-health` print a human-readable summary in the
readiness-report style: one line per section (lifecycle, adapters, build
failures, routes, capacity, outbox, replay, retry, and live health when
populated), typed statuses instead of error text, and ordered next steps.
The summary is a rendering of the same snapshot; it adds no observations
and carries no error text. Build route eligibility and startup route
readiness MUST remain separately labeled; neither is live delivery evidence.
Live health, when present for an adapter, supersedes its startup health for
next-step advice. Empty outbox counts do not establish whether a storage
refresh occurred. Follow-up commands MUST use the same configuration
selection; the human summary does not echo configuration paths.
Machine consumers MUST use `--format json`
(the full snapshot) or `--format prometheus` (the numeric exposition);
the human summary MUST NOT be parsed by scripts or treated as evidence.

`medre diagnostics --format prometheus` and
`medre diagnostics --refresh-health --format prometheus` expose the same runtime
snapshot as Prometheus text exposition. The CLI first projects the runtime
snapshot onto bounded aggregate sections, excluding per-adapter and per-route maps,
then emits only numeric and boolean leaves as gauges without Prometheus labels.
String-valued paths, identifiers, error text, lists, and `None` values are
omitted. Operators that need identifiers or diagnostic text MUST use JSON.
The Prometheus view also merges `MedreApp.diagnostic_snapshot()` under the
`runtime_diagnostics` prefix, exposing numeric durable-ingress and capacity
counters (including deferrals and forced shutdown cancellations) without changing
the JSON snapshot schema.

## 2. Common Diagnostic Keys

Every adapter exposes `health_check()` returning `AdapterInfo` and `diagnostics()` returning a plain dict. The normalized core projection SHALL retain the following eight keys for every
installed adapter. Adapters SHALL expose their observed common values through
`diagnostics()`, directly or in a session sub-dict:

| Key                           | Type           | Semantics                                                                                  |
| ----------------------------- | -------------- | ------------------------------------------------------------------------------------------ |
| `connected`                   | `bool or None` | Transport connection state. MAY appear directly or nested in a session sub-dict.           |
| `health`                      | `str or None`  | One of the six health vocabulary strings (see § 5).                                        |
| `mode`                        | `str or None`  | Transport mode such as `"fake"`, `"live"`, `"tcp"`, `"serial"`, `"ble"`, or `"reticulum"`. |
| `reconnecting`                | `bool or None` | `true` when an active reconnect loop is in progress.                                       |
| `reconnect_attempts`          | `int or None`  | Current consecutive reconnect attempt count; retry policy is transport-specific.           |
| `last_error`                  | `str or None`  | `str()` of the last exception encountered. `None` when no error has occurred.              |
| `transient_delivery_failures` | `int or None`  | Cumulative count of transient delivery failures since adapter start.                       |
| `permanent_delivery_failures` | `int or None`  | Cumulative count of permanent delivery failures since adapter start.                       |

**Matrix note:** `last_error` appears as `last_sync_error` within the session diagnostics dataclass.

**Meshtastic/MeshCore note:** Session-level diagnostics are exposed via a `session` sub-dict within the adapter-level diagnostics dict.

**MeshCore note:** The `health` key appears in the adapter-level diagnostics
dict (set by the last `health_check()` call) as well as in `health_check()`
returning `AdapterInfo`. The `session.sdk_contact_timeout_count` key is
aggregate-only — it exposes the number of contacts with cached SDK
`suggested_timeout` hints, never contact IDs, public keys, or timeout values.

**LXMF note:** Adapter-level diagnostics include classifier message counters
and `inbound_published`. The `session` sub-dict exposes LXMF session fields
(connected, router_running, known_path_count, propagation_enabled,
pending_delivery_count, announce counters, delivery failures, and last error).
All values are JSON-safe primitives.

Raw observations MAY appear at adapter level or in a session snapshot. Core
MUST use a same-named session observation when the adapter-level key is absent.
An explicit adapter-level value, including `None`, `False`, or zero, MUST take
precedence. Session mappings, dataclasses, msgspec structs and public-attribute
objects follow the same shape conversion as adapter-level snapshots. Safe
session details MUST remain in the transport-specific projection. Core
SHALL retain `None` when neither level supplies the common field.
Adapters SHALL publish known health and mode rather than hiding them only
under transport-specific aliases. Keys SHALL NOT be removed or have their
types changed without a version bump.

XMPP, Chatmail, and SimpleX expose retained native health under `health` and
preserve their adapter-specific state and counters. Their SDK-free fakes expose
`mode: "fake"`; native instances expose `mode: "live"`. Missing native connection
observations and uncounted statistics SHALL remain `None`, not inferred success
or zero failures. A cumulative `reconnects` count SHALL NOT be relabeled as the
consecutive `reconnect_attempts` count. Health SHALL NOT establish remote peer
reachability or delivery evidence.

## 3. Per-Adapter Diagnostic Keys

Adapter-specific keys convey transport-unique state beyond the common set. Shape and keys vary by adapter transport. New transport-specific diagnostic keys MAY be added. Existing keys SHALL NOT be removed or have their types changed without a version bump.

> **Note:** Transport profiles define the complete per-adapter diagnostic key set. The tables below show the minimum contractual keys present in all adapter implementations. Key counts may differ from transport profiles, which define additional transport-specific keys.

### 3.1 Matrix (minimum operational keys)

| Key                                 | Type            | Semantics                                                      |
| ----------------------------------- | --------------- | -------------------------------------------------------------- |
| `logged_in`                         | `bool`          | nio login restoration state                                    |
| `sync_task_running`                 | `bool`          | Background sync loop alive                                     |
| `store_path_configured`             | `bool`          | E2EE crypto store path present                                 |
| `device_id_configured`              | `bool`          | E2EE device ID present                                         |
| `encryption_mode`                   | `str`           | One of: `"plaintext"`, `"e2ee_optional"`, `"e2ee_required"`    |
| `crypto_enabled`                    | `bool`          | vodozemac loaded and crypto active                             |
| `last_crypto_error`                 | `str or None`   | Last E2EE failure reason                                       |
| `encrypted_room_seen`               | `bool`          | At least one encrypted room encountered                        |
| `undecryptable_event_count`         | `int`           | Messages that failed decryption                                |
| `megolm_recovery_attempts`          | `int`           | Missing-room-key to-device send attempts                       |
| `megolm_recovery_successes`         | `int`           | Missing-room-key requests accepted by the transport            |
| `megolm_recovery_failures`          | `int`           | Terminal missing-room-key request failures                     |
| `megolm_recovery_rate_limited`      | `int`           | Missing-room-key attempts refused by the rolling network limit |
| `megolm_recovery_inflight_rejected` | `int`           | Recovery campaigns refused by the concurrent-task cap          |
| `megolm_recovery_inflight`          | `int`           | Missing-room-key recovery tasks currently in flight            |
| `stale_sync_recoveries`             | `int`           | Matrix sync loops successfully recycled after stale detection  |
| `last_stale_sync_at`                | `float or None` | Monotonic time of the most recent stale-progress detection     |
| `sync_running`                      | `bool`          | Sync loop state                                                |
| `last_successful_sync`              | `float or None` | Monotonic time of last successful sync                         |
| `crypto_store_loaded`               | `bool`          | Crypto database loaded (olm and store both present)            |
| `encrypted_room_count`              | `int`           | Count only. No room IDs exposed.                               |
| `plaintext_room_count`              | `int`           | Count only. No room IDs exposed.                               |
| `olm_loaded`                        | `bool`          | nio Olm machine is initialized                                 |
| `store_loaded`                      | `bool`          | nio SQLite crypto store is loaded                              |
| `device_keys_uploaded`              | `bool`          | `should_upload_keys` is False (keys present on server)         |
| `key_query_needed`                  | `bool`          | Outstanding device key queries pending                         |
| `device_id_in_use`                  | `str or None`   | Actual device_id in use (for identity verification)            |
| `store_path_exists`                 | `bool`          | Store directory exists on disk                                 |
| `initial_sync_completed`            | `bool`          | First successful full_state sync completed                     |

### 3.2 Meshtastic (adapter-level and session sub-dict)

Adapter-level keys:

| Key                  | Type  | Semantics                                                |
| -------------------- | ----- | -------------------------------------------------------- |
| `adapter_id`         | `str` | Adapter identifier                                       |
| `platform`           | `str` | Always `"meshtastic"`                                    |
| `connection_type`    | `str` | `"fake"`, `"tcp"`, `"serial"`, `"ble"`, or `"websocket"` |
| `queue_pending`      | `int` | Current outbound queue depth                             |
| `queue_total_sent`   | `int` | Lifetime successful sends via queue                      |
| `queue_total_failed` | `int` | Lifetime failures via queue                              |
| `background_tasks`   | `int` | Tracked asyncio tasks                                    |

Session sub-dict keys (`session.*`):

| Key                                  | Type            | Semantics                                          |
| ------------------------------------ | --------------- | -------------------------------------------------- |
| `session.node_id`                    | `str or None`   | Local node number                                  |
| `session.channel_count`              | `int`           | Configured channels                                |
| `session.last_packet_time`           | `float or None` | Monotonic time of last received packet             |
| `session.stale_receive_callbacks`    | `int`           | Packet callbacks ignored from replaced SDK clients |
| `session.stale_disconnect_callbacks` | `int`           | Disconnect callbacks ignored from replaced clients |

### 3.3 MeshCore (adapter-level: 17 keys; session sub-dict: 17 keys)

All 8 common keys are present. The `health` key is reported via the adapter-level diagnostics dict as well as via `health_check()`.

Adapter-level keys:

| Key                                     | Type          | Semantics                                    |
| --------------------------------------- | ------------- | -------------------------------------------- |
| `adapter_id`                            | `str`         | Adapter identifier                           |
| `platform`                              | `str`         | Always `"meshcore"`                          |
| `started`                               | `bool`        | Adapter lifecycle state                      |
| `mode`                                  | `str`         | `"fake"`, `"tcp"`, `"serial"`, or `"ble"`    |
| `health`                                | `str or None` | One of the six health vocabulary strings     |
| `health_lifecycle_epoch`                | `int`         | Monotonically incrementing lifecycle counter |
| `classifier_packets_seen`               | `int`         | Total packets classified                     |
| `classifier_packets_relayed`            | `int`         | Packets relayed (published inbound)          |
| `classifier_packets_ignored`            | `int`         | Packets ignored (non-relay classification)   |
| `classifier_packets_dropped`            | `int`         | Packets dropped (malformed, encrypted, etc.) |
| `classifier_packets_deferred`           | `int`         | Packets deferred (unknown portnum, etc.)     |
| `classifier_packets_ack_ignored`        | `int`         | ACK packets ignored                          |
| `classifier_packets_empty_text_ignored` | `int`         | Empty-text packets ignored                   |
| `classifier_packets_unknown_deferred`   | `int`         | Unknown-category packets deferred            |
| `classifier_packets_dm_relayed`         | `int`         | DM packets relayed                           |
| `classifier_packets_malformed`          | `int`         | Malformed packets seen                       |
| `inbound_published`                     | `int`         | Inbound canonical events published           |

Session sub-dict keys (`session.*`):

| Key                                   | Type            | Semantics                                                                                                                              |
| ------------------------------------- | --------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `session.connected`                   | `bool`          | Transport connection state                                                                                                             |
| `session.reconnecting`                | `bool`          | Active reconnect loop in progress                                                                                                      |
| `session.reconnect_attempts`          | `int`           | Current reconnect attempt count                                                                                                        |
| `session.last_error`                  | `str or None`   | Last exception string                                                                                                                  |
| `session.transient_delivery_failures` | `int`           | Cumulative transient delivery failures                                                                                                 |
| `session.permanent_delivery_failures` | `int`           | Cumulative permanent delivery failures                                                                                                 |
| `session.last_message_time`           | `str or None`   | ISO 8601 timestamp                                                                                                                     |
| `session.device_name`                 | `str or None`   | Device name from appstart (default `None`)                                                                                             |
| `session.public_key_prefix`           | `str or None`   | Public key hex prefix, max 12 hex chars (default `None`)                                                                               |
| `session.radio_freq`                  | `float or None` | Radio frequency in MHz (default `None`)                                                                                                |
| `session.mode`                        | `str`           | Config connection type (`"fake"`, `"tcp"`, `"serial"`, or `"ble"`)                                                                     |
| `session.sdk_suggested_timeouts_used` | `int`           | Count of SDK `suggested_timeout` hints consumed                                                                                        |
| `session.sdk_contact_timeout_count`   | `int`           | Aggregate-only count of contacts with cached SDK `suggested_timeout` hints. Never exposes contact IDs, public keys, or timeout values. |
| `session.known_contact_count`         | `int`           | Known contacts from CONTACTS events (diagnostics only)                                                                                 |
| `session.last_contact_update_time`    | `str or None`   | ISO 8601 timestamp of last CONTACTS event                                                                                              |

### 3.4 LXMF (6 keys)

| Key                      | Type           | Semantics                            |
| ------------------------ | -------------- | ------------------------------------ |
| `router_running`         | `bool`         | LXMRouter is active                  |
| `last_message_time`      | `str or None`  | ISO 8601 timestamp                   |
| `known_path_count`       | `int or None`  | Reticulum path table entries         |
| `propagation_enabled`    | `bool or None` | Local LXMF propagation-server state  |
| `pending_delivery_count` | `int or None`  | Outbound deliveries not yet terminal |
| `mode`                   | `str`          | `"fake"` or `"reticulum"`            |

## 4. RuntimeSnapshot Dataclass

The `RuntimeSnapshot` frozen dataclass aggregates runtime state into an immutable, JSON-safe snapshot. It is constructed by the `capture_runtime_snapshot()` pure function.

### 4.1 Fields (9)

| Field                    | Type                         | Default                     | Semantics                                        |
| ------------------------ | ---------------------------- | --------------------------- | ------------------------------------------------ |
| `adapters`               | `tuple[dict[str, Any], ...]` | —                           | Sorted list of normalized adapter health dicts   |
| `renderer_registry`      | `dict[str, Any]`             | —                           | Status summary from the rendering pipeline       |
| `event_bus_status`       | `dict[str, Any]`             | —                           | Status summary from the event bus                |
| `storage_backend_status` | `dict[str, Any]`             | —                           | Storage backend status or unavailable sentinel   |
| `replay_backend_status`  | `dict[str, Any]`             | —                           | Replay backend status or unavailable sentinel    |
| `route_topology`         | `dict[str, Any]`             | `{"status": "unavailable"}` | Topology-aware route diagnostics from the Router |
| `queue_status`           | `dict[str, str]`             | `{"status": "unavailable"}` | Queue subsystem status                           |
| `backpressure_status`    | `dict[str, str]`             | `{"status": "unavailable"}` | Backpressure subsystem status                    |
| `task_status`            | `dict[str, str]`             | `{"status": "unavailable"}` | Task subsystem status                            |

### 4.2 Construction Contract

`capture_runtime_snapshot()` is a pure function. It SHALL NOT:

- Start polls or health checks.
- Trigger state changes in any supplied object.
- Perform I/O or call async methods.
- Modify any supplied object.

Adapter entries are sorted by `adapter_id` before inclusion. Subsystems that are not provided or unavailable receive `{"status": "unavailable"}` sentinel values.

### 4.3 Snapshot Scope

The `build_runtime_snapshot()` function in the runtime snapshot builder extends the diagnostics snapshot into a comprehensive 17-section shape. The top-level `snapshot_scope` field indicates capture context:

| Value     | Meaning                                                                                    |
| --------- | ------------------------------------------------------------------------------------------ |
| `"build"` | Build-time snapshot. Runtime was built and possibly started for diagnostics, then stopped. |
| `"live"`  | Live-started runtime. `refresh_live_health()` was called to poll current adapter state.    |

## 5. Health Normalization Vocabulary

`normalize_adapter_health()` projects `AdapterInfo` and optional `AdapterState` into a JSON-safe dict. The `health` field is constrained to exactly six strings:

| Value      | Semantics                                                     |
| ---------- | ------------------------------------------------------------- |
| `healthy`  | Adapter is connected and operating normally.                  |
| `degraded` | Adapter is connected but experiencing transient errors.       |
| `failed`   | Adapter is in a non-recoverable failure state. Not connected. |
| `unknown`  | Health state has not been determined.                         |
| `starting` | Adapter is in the process of starting up.                     |
| `stopping` | Adapter is in the process of shutting down.                   |

This is a read-only projection. The normalization layer SHALL NOT add health polling, circuit breakers, or auto-degrade logic.

The normalized output dict contains `adapter_id`, `platform`, `health`, `mode`, and optionally `capabilities` and `details`.

## 6. Deterministic Serialization Contract

### 6.1 Recursive Key Sorting

Every dict in the snapshot — top-level, section internals, adapter entries, route entries, event details, nested sub-dicts — MUST have keys in alphabetical sorted order. This is enforced by `_sorted_dict()` at every level.

`json.dumps(snapshot, sort_keys=True)` MUST produce identical output for identical runtime state with identical clock inputs.

### 6.2 Adapter-Level Serialization

Adapters that return plain dicts from `diagnostics()` (Matrix, Meshtastic, MeshCore) do not enforce key ordering themselves. Deterministic ordering is the responsibility of the `RuntimeSnapshot.to_dict()` layer when adapter diagnostics are aggregated. Individual adapter `diagnostics()` output MAY have arbitrary key order.

### 6.3 JSON-Safety

Every value in the snapshot and evidence output MUST be one of: `dict`, `list`, `str`, `int`, `float`, `bool`, `None`. No SDK objects, no custom types, no secrets. `json.dumps()` MUST succeed without a custom encoder.

### 6.4 Boundedness

Collections in the snapshot are capped:

| Collection           | Cap            |
| -------------------- | -------------- |
| Adapter entries      | 256            |
| Route entries        | 1024           |
| Build failures       | 64             |
| Error strings        | 512 characters |
| Event detail strings | 256 characters |
| Runtime events       | 256 entries    |

When a collection exceeds its cap, entries beyond the cap (sorted for adapters/routes, FIFO for events) are silently excluded.

## 7. Evidence Bundle Structure

The `collect_evidence_bundle()` function assembles a comprehensive evidence bundle with the following top-level shape:

| Key                            | Type           | Semantics                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ------------------------------ | -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schema_version`               | `int`          | Currently `1`; frozen as part of the published 0.1.0 baseline.                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `status`                       | `str`          | Overall status: `"passed"`, `"partial"`, or `"error"`.                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `sections`                     | `dict`         | Per-section evidence data (see § 7.1).                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `errors`                       | `list[str]`    | Accumulated error strings from section collection.                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `limitations`                  | `list[str]`    | Fixed list of evidence limitations (see § 7.3).                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `collected_at`                 | `str`          | ISO 8601 timestamp of collection.                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `generated_at`                 | `str`          | ISO 8601 timestamp of bundle generation.                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `command`                      | `str`          | Always `"evidence"`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `config_source`                | `str or None`  | Config discovery source. `None` when config loading fails.                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `medre_version`                | `str`          | MEDRE package version string.                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `runtime_started`              | `bool`         | Whether the runtime was started during evidence collection.                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `evidence_tier`                | `str`          | Machine-readable evidence provenance tier (see § 8). One of `"synthetic"`, `"conformance"`, `"docker"`, `"live_service"`, `"hardware"`.                                                                                                                                                                                                                                                                                                                                                                 |
| `adapter_status`               | `list or None` | Per-adapter status evidence derived from runtime snapshot (see § 18). `None` when storage-only mode.                                                                                                                                                                                                                                                                                                                                                                                                    |
| `shutdown_evidence`            | `dict or None` | Shutdown state evidence derived from runtime snapshot. `None` when storage-only mode.                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `convergence_summary`          | `dict or None` | Convergence diagnostics summary derived from delivery receipts and outbox items (see § 21). When collected with an `event_id`, event-scoped; without, the global view across all delivery targets. Global convergence is bounded at 10 000 receipts and 10 000 outbox rows; when the cap is reached the storage section status is `"partial"` and data includes `convergence_truncated_warning`. `None` when the storage section is absent, the database is empty, or no data matches the scoped query. |
| `orphan_report`                | `dict or None` | Orphan/invalid-lineage report derived from delivery receipts and outbox items (see § 21.8). When collected with an `event_id`, event-scoped; without, the global view across all delivery targets. `None` when the storage section is absent, the database is empty, or no data matches the scoped query.                                                                                                                                                                                               |
| `recovery_summary`             | `dict or None` | Startup-scoped recovery ownership summary hoisted from `sections.recovery.data.recovery_summary` (see § 22).                                                                                                                                                                                                                                                                                                                                                                                            |
| `recovery_ledger`              | `dict or None` | Startup-scoped recovery ledger hoisted from `sections.recovery.data.recovery_ledger` (see § 22).                                                                                                                                                                                                                                                                                                                                                                                                        |
| `lifecycle_convergence_report` | `dict or None` | Lifecycle delivery convergence findings (receipt/outbox mismatches, retry anomalies, stalled plans) (see § 23). When collected with an `event_id`, event-scoped; without, the global view across all delivery targets. `None` when the storage section is absent, the database is empty, or no data matches the scoped query.                                                                                                                                                                           |

The five diagnostics fields fall into two groups with different scoping rules:

- **Event-scoped (storage-derived):** `convergence_summary`, `orphan_report`, `lifecycle_convergence_report` are hoisted from `sections.storage.data`. When the bundle is collected with an `event_id`, the hoisted values are per-event (a single target set, single event's lineage). When collected without an `event_id` (e.g. `medre evidence` without `--event`), they carry the global view across all delivery targets in the storage backend. They are `None` when the storage section is absent or could not be collected (e.g. config-error path, missing database), or when `_collect_storage_data_from_backend()` finds no relevant receipts/outbox items for the scoped query (e.g. empty database, non-matching event_id). Global convergence queries are bounded at 10 000 receipts and 10 000 outbox rows; when either cap is reached the storage section reports `"partial"` status and includes a `convergence_truncated_warning` string in the section data. Capped global evidence MUST be treated as incomplete.

- **Startup-scoped (recovery-derived):** `recovery_summary`, `recovery_ledger` are hoisted from `sections.recovery.data`. These describe the outcome of the most recent startup recovery pass — they are not event-scoped. They are `None` when the recovery section is absent (e.g. config-error path or storage-only mode) or when `sections.recovery.data` is present but skipped/empty (e.g. a skipped backend).

The dual-location pattern exists for operator convenience — the top-level keys provide direct access without drilling into sections. When both locations are present, the top-level value is reference-identical to the corresponding field in `sections.storage.data` or `sections.recovery.data`.

### 7.1 Sections

Each section uses a closed machine envelope. The only envelope keys are
`status`, `error`, `data`, and the skipped-only `note`. `passed` sections MUST
carry object `data` and `error=null`; `error` sections MUST carry `data=null` and
a string `error`; `skipped` sections MUST carry `data=null`, `error=null`, and a
non-empty `note`; `partial` sections MUST carry a string `error` and MAY retain
partial object data or use `null`. Extra envelope fields are invalid.

| Section                | Statuses                                        | Semantics                                                                                        |
| ---------------------- | ----------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `config_summary`       | `"passed"`, `"error"`, `"skipped"`              | Loaded config metadata, adapter counts, route counts.                                            |
| `route_validation`     | `"passed"`, `"partial"`, `"error"`, `"skipped"` | Route eligibility validation results.                                                            |
| `diagnostics_snapshot` | `"passed"`, `"error"`, `"skipped"`              | Build-time diagnostics snapshot (no runtime start).                                              |
| `live_health`          | `"passed"`, `"partial"`, `"skipped"`            | Live adapter health after `refresh_live_health()`. Skipped unless requested.                     |
| `storage`              | `"passed"`, `"partial"`, `"error"`, `"skipped"` | Storage backend evidence: receipts, post-handoff observations, incident summaries, outbox state. |
| `recovery`             | `"passed"`, `"partial"`, `"error"`, `"skipped"` | Startup recovery ownership diagnostics and ledger data.                                          |

Status computation:

- All sections `"passed"` or `"skipped"` → overall `"passed"`.
- Any section `"partial"` or mixed `"error"`/`"skipped"` → overall `"partial"`.

### 7.2 Machine schema and payload closure

`docs/schemas/evidence-bundle.schema.json` is the normative machine schema for
the runtime `medre evidence` dict. The schema closes the section envelopes and
the top-level payload shapes for `config_summary`, `route_validation`,
`storage`, and `recovery`. Nested domain reports keep their dedicated schemas or
model contracts. The schema example and runtime-generated config-backed,
storage-path, and config-error bundles MUST validate against the same schema.

The machine schema is independent of the per-event core `EvidenceBundle` model
in §16. The two surfaces serve different consumers; changing one MUST NOT
silently reinterpret the other. `schema_version` is frozen at `1` in the
published 0.1.0 baseline; incompatible machine-contract changes update the
schema, example, and tests in the same change and follow the versioning
policy for the frozen baseline.

### 7.3 Fixed Limitations

The evidence bundle always includes these limitation statements:

1. Evidence is a point-in-time snapshot, not continuous monitoring.
2. Diagnostics snapshot reflects build-time state; config-backed Python collection may explicitly request a separate live-health section with `include_refresh_health=True`. The storage-only CLI never starts adapters.
3. Storage section requires an existing initialized database.
4. Fake adapters report synthetic health, not real transport connectivity.
5. No sustained throughput, reconnection resilience, or load evidence.
6. Global convergence (no `event_id`) queries are bounded at 10 000 receipts and 10 000 outbox rows per call. When either cap is reached the storage section status is `"partial"` and the data includes `convergence_truncated_warning`. Operators working with larger databases should use explicit pagination via `limit` and `offset` parameters on the underlying storage API.

For event-scoped collection, `sections.storage.data` also includes
`delivery_observations_for_event` and the storage-wide
`delivery_observation_count`. Observation entries are append-only transport
evidence tied to exact delivery attempts. They are shown in the unified event
timeline as `entry_type="delivery_observation"` and do not replace or mutate
delivery receipts.

## 8. Evidence Classification and Provenance Levels

All operational evidence MUST be classified into exactly one of five runtime evidence tiers. An additional archival label, historical, is recognised for documentation of prior test runs. The tier determines what claims MAY be derived from the evidence.

### 8.1 Tier Definitions

| Tier             | Label        | Semantics                                                                                                                   | Allowed Claims                                                                                       |
| ---------------- | ------------ | --------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| **historical**   | Historical   | _Archival documentation label._ Recorded during a prior development phase. Not a runtime evidence_tier value.               | "On date D, behavior X was observed." No claim about current behavior.                               |
| **conformance**  | Conformance  | Recorded against the current codebase. Reproducible by re-running the same command at the same commit.                      | "At commit H, behavior X is confirmed."                                                              |
| **synthetic**    | Synthetic    | Recorded using `FakeAdapter`, mock objects, or simulated transport. No real network or hardware involved.                   | "The adapter's internal logic produces X when given input Y." No claim about real endpoint behavior. |
| **docker**       | Docker       | Recorded against a local Docker container with real SDK dependencies. No external network, federation, or hardware.         | "SDK integration and adapter wiring work in a containerized environment."                            |
| **live_service** | Live Service | Recorded against a real external transport service with real network connectivity. Requires real credentials and endpoints. | "Against real endpoint E, behavior X was observed under conditions Y."                               |
| **hardware**     | Hardware     | Recorded against a physical radio device connected via serial, TCP, or BLE. Requires physical hardware and firmware.        | "Against physical device D, behavior X was observed under conditions Y."                             |

### 8.2 Classification Rules

1. Every evidence table entry MUST include a `tier` field with one of the five
   runtime tier labels, or the archival `historical` label for prior-run
   documentation.
2. Historical evidence MUST include the original recording date. It MUST NOT be presented as current.
3. Synthetic evidence MUST NOT be used to support claims about real transport behavior.
4. Docker evidence validates SDK integration and adapter wiring. It MUST NOT be used to support claims about external network behavior, federation, hardware operation, or real-world rate limits. Docker is not hardware.
5. Only `live_service` and `hardware` tiers support claims about production-adjacent behavior. Both require actual execution against real endpoints or devices.
6. `NOT EXECUTED` (or `not_executed`) is not a tier. It is an explicit statement that no evidence of any tier exists. Every `NOT EXECUTED` entry MUST include a `reason` field.
7. Storage-only evidence (receipts and outbox rows persisted in SQLite) proves what was recorded, not what was validated against a real endpoint. Storage contents alone do not constitute `live_service` or `hardware` tier evidence.

### 8.3 Tier Transitions

Historical evidence (`historical`, archival documentation label, not a runtime evidence_tier value) MAY be upgraded to `conformance`, `live_service`, or `hardware` by re-running the corresponding test at the current commit. The upgrade MUST include the new date, commit, and full evidence fields.

Synthetic evidence (`synthetic`) SHALL NOT be upgraded to `docker`, `live_service`, or `hardware` without a real endpoint or device run.

Docker evidence (`docker`) SHALL NOT be upgraded to `live_service` or `hardware` without testing against an external service or physical device respectively.

### 8.4 Provenance Metadata

Each section in the runtime snapshot carries explicit provenance:

| Field          | Values                                              | Semantics                                             |
| -------------- | --------------------------------------------------- | ----------------------------------------------------- |
| `scope`        | `"build"`, `"startup"`, `"process_local"`, `"live"` | When the data was captured or computed.               |
| `live_refresh` | `bool`                                              | Whether MEDRE actively polled external adapter state. |

Scope semantics:

- **`build`**: Computed once during `MedreApp.build()`. Frozen after build.
- **`startup`**: Computed once during `MedreApp.start()`. Frozen after startup.
- **`process_local`**: In-memory state at snapshot time. Not persisted across restarts.
- **`live`**: Actively polled from external adapters via `health_check()`.

## 9. Sanitization Guarantees

### 9.1 No Secret Leakage

No adapter, snapshot, or evidence path SHALL expose access tokens, private keys, identity material, authentication credentials, device keys, crypto material, or session keys through any diagnostic or evidence path. This applies to all log levels, including DEBUG.

| Adapter    | Guarantee                                                                    | Mechanism                                                                  |
| ---------- | ---------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| Matrix     | No secrets, access tokens, keys, or private device material                  | Frozen dataclass; token/key fields never included; room names/IDs excluded |
| Meshtastic | No secrets, private keys, raw protobuf dumps, or sensitive radio identifiers | Frozen dataclass; node_id is public info; no packet payloads               |
| MeshCore   | No secrets, private keys, or raw SDK internals                               | Plain dict copy; no full pubkey material (first 12 hex chars only)         |
| LXMF       | No secrets, private keys, identity material, or unsafe peer dumps            | Frozen dataclass; identity hashes not included; mode is string             |

The process-local runtime diagnostics also expose `durable_ingress` with
`worker_running`, `processed`, and `failures`. These values describe the current
worker generation only; persisted `durable_ingress_work` rows remain authoritative
across restarts. Matrix recovery-abandonment diagnostics expose only room counts and
cause counts. Native Matrix room IDs may be retained in internal durable checkpoint
metadata but MUST NOT be emitted through adapter diagnostics or evidence bundles.

### 9.2 No SDK Object Leakage

No adapter SHALL expose the underlying SDK client object, connection handle, or crypto material through diagnostics. Specifically prohibited: protobuf objects, `LXMessage` instances, nio client references, `Event` objects, RNS Identity/Link/Destination object representations.

### 9.3 No Binary Wire Formats

All exceptions MUST be converted to `str()` before inclusion. All complex objects MUST be reduced to plain dicts with JSON-safe types.

### 9.4 Sanitization Enforcement

Error strings in the snapshot are passed through `_sanitize_error()` which truncates at 512 characters and strips secret patterns (tokens, API keys, passwords). Adapter configs are never introspected. Sanitization applies uniformly across all snapshot and evidence output paths.

## 10. Evidence Boundaries

### 10.1 Live Service Boundary

Live service evidence (`live_service` tier) is collected against real external transport endpoints with real network connectivity. This boundary requires:

- Running transport infrastructure (Matrix homeserver on the network, Reticulum LXMF router).
- Valid authentication credentials (not recorded in evidence).
- SDK dependencies installed and functional.
- Network connectivity to the external service.

Live service evidence supports claims about protocol compliance and connectivity to real endpoints. It does not require physical radio hardware. It is process-scoped and reflects observations made by the local MEDRE process.

### 10.2 Docker/Container Boundary

Container boundary evidence (`docker` tier) validates deployment isolation and SDK integration. It confirms that:

- Deployment helpers have no SDK imports or instantiation.
- CLI modules have no top-level SDK imports and use dynamic probing only.
- Snapshot and export modules have no transport SDK coupling.
- Clean-env test files import no transport SDKs.
- Fake-only test files have no SDK imports; live test files carry appropriate markers.
- Live tests are excluded from default test execution.

Docker evidence uses real SDK dependencies in a containerized environment. It validates SDK integration and adapter wiring. Docker evidence does not require external network connectivity, real hardware, or federation. Docker is not hardware.

### 10.3 Hardware Boundary

Hardware evidence (`hardware` tier) is collected when a physical radio device is connected (Meshtastic node, MeshCore node). It requires:

- Physical device connected via serial, TCP, or BLE.
- Appropriate firmware version on the device.
- Device-specific configuration (channel index, channel name, etc.).

Hardware evidence captures hardware/firmware snapshots, connection establishment times, and send/receive behavior against the physical radio. No hardware evidence exists when no physical device is available. Hardware evidence is the highest-fidelity tier for radio transports.

### 10.4 Synthetic Boundary

Synthetic evidence (`synthetic` tier) uses `FakeAdapter` and simulated transport. It validates internal logic without any network or hardware dependency. Synthetic evidence MUST NOT be used to support claims about real transport behavior, SDK integration, or hardware operation.

### 10.5 Conformance Boundary

Conformance evidence (`conformance` tier) is recorded against the current codebase using deterministic fixtures and real codecs/renderers/services. It validates behavioral contracts (ingress, rendering, capability decisions, delivery lifecycle, replay) using fixed JSON inputs. Conformance evidence proves that the current code satisfies the specification contracts, not that it works against real endpoints.

## 11. What Evidence Cannot Prove

The following claims are prohibited without explicit `live_service` or `hardware` tier evidence:

1. **Reliability:** "Transport X reliably delivers messages." Requires
   `live_service` or `hardware` sustained-operation evidence.
2. **Failure recovery:** "Transport X recovers from network failures." Requires
   `live_service` or `hardware` reconnect evidence.
3. **E2EE security:** E2EE security is an upstream nio/vodozemac property. It is not a MEDRE claim regardless of evidence tier.
4. **Production readiness:** No transport qualifies as production-ready. This claim is prohibited.
5. **Ordering:** "Messages are delivered in order." No evidence supports ordering claims.
6. **Latency bounds:** "Delivery latency is bounded by X ms." Requires
   `live_service` or `hardware` evidence with timing measurements.
7. **Start/stop safety:** "Repeated start/stop is safe in production." Requires
   `live_service` or `hardware` start/stop-cycle evidence.
8. **Boundedness under load:** "Boundedness guarantees hold under load." Requires
   `live_service` or `hardware` sustained-operation evidence.

Additionally, delivery evidence has explicit non-guarantees:

- **Matrix `tx_id`** reduces duplicate retries but is not exactly-once. The homeserver may have already processed and lost a prior attempt, or the deduplication window may have expired.
- **Meshtastic queue acceptance** is not RF confirmation. A `queued` or `sent` receipt means the local node accepted the packet. No remote node acknowledgement is available.
- **Meshtastic classifier counters** are aggregate, not per-packet records. They do not persist a log of every individual ignored, dropped, or deferred packet. They reset on adapter restart.

## 12. Observational-Only Caveat

**Diagnostics are snapshot observations, not authoritative state.**

This applies to all diagnostic paths: adapter `diagnostics()`, session diagnostics dataclasses, `RuntimeSnapshot`, and evidence bundle sections. The implications:

1. `connected: true` does not guarantee the next operation will succeed. The transport MAY disconnect between the snapshot and the next operation.
2. `reconnect_attempts: 0` does not mean the connection is stable. It means no reconnect loop is currently running.
3. Delivery failure counters are cumulative since adapter start, not per-message receipts. The delivery receipt pipeline is the authoritative source for delivery state.
4. Diagnostics are not a substitute for delivery receipts. They serve operational monitoring and debugging only.
5. The `RuntimeSnapshot` is frozen at capture time. It SHALL NOT update if underlying state changes after construction.
6. Startup-derived health values (`adapters.{id}.health`, `startup.startup_health`) do not reflect post-startup state changes. If an adapter crashes after startup, these values will still show the startup-time state.
7. Runtime event buffers are in-memory only and not persisted across restarts.

**Planning authority boundary for diagnostics and evidence.** Diagnostics and evidence are derived-only consumers of `DeliveryPlan` fields (`capability_level`, `capability_field`, `capability_reason`, `primary_strategy`). Delivery receipts persist those planning facts as structured fields, and operator reporting reads those structured fields directly. Human-readable capability reasons are display text, not a machine-readable encoding. Diagnostics observe and record what the planning pipeline decided; they do not re-decide capability or strategy. The one exception is replay execution (§ 14.5): replay intentionally re-runs planning against current capabilities and configuration rather than reusing the original live `DeliveryPlan`. This is by design — replay produces its own `DeliveryPlan` instances and dispatches them through the delivery pipeline with `source="replay"`, so replay outcomes reflect current transport reality, not stale historical planning state. Replay planning uses the same `CapabilityDecisionResolver` as live delivery (see Routing and Delivery Specification, § 6.3.8).

## 13. Contractual Guarantees

The following six guarantees are contractual:

1. **No secret leakage through any diagnostic path.** Frozen dataclasses and explicit sanitization enforce this. Turning up log verbosity MUST NOT leak secrets.

2. **No SDK object leakage.** Required across all installed adapters. No protobuf objects, no `LXMessage` instances, no nio client references, no `Event` objects leak through any diagnostic or evidence path.

3. **Deterministic serialization when consumed through `RuntimeSnapshot.to_dict()`.** Recursive key sorting and adapter_id ordering guarantee stable JSON output for identical state and clock inputs.

4. **Observational-only semantics.** Calling `diagnostics()`, `capture_runtime_snapshot()`, or `build_runtime_snapshot()` SHALL NOT initiate native I/O, health checks, or change adapter state. `collect_evidence_bundle()` is an orchestration operation, not a pure snapshot function: config-backed collection reads configuration and storage, constructs and cleans up a diagnostic runtime, and, only when `include_refresh_health=True`, starts a runtime and requests live health. Storage-path mode reads the existing database without constructing a runtime. That opt-in lifecycle can perform native I/O and change adapter state. Evidence queries themselves are read-only; derived reports do not authorize delivery, repair, or modification of historical evidence. Runtime lifecycle effects are governed by the normal runtime contracts.

5. **Stable common keys.** The eight common keys listed in § 2 are contractual and SHALL NOT be removed without a version bump.

6. **Adapter-specific keys may grow.** New transport-specific diagnostic keys MAY be added. Existing keys SHALL NOT be removed or have their types changed without a version bump.

## 14. Rendering Evidence

### 14.1 Purpose

Rendering evidence is the structured record that explains why a rendering pass produced its output. It lets operators inspect what happened during rendering: whether fallback was applied, whether content was truncated, and what constraints drove the decision. Rendering evidence is about **rendering decisions**, not about replaying those decisions.

### 14.2 Source: RenderingContext and RenderingResult

Rendering evidence is derived from two frozen dataclasses produced by the rendering pipeline (defined in the Adapter Runtime Specification, § 10):

**RenderingContext** records the input constraints that governed the render call:

| Field               | Evidence role                                                                                                                                                                                                                                                                    |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `delivery_strategy` | Which strategy was selected: `"direct"`, `"fallback_text"`, etc.                                                                                                                                                                                                                 |
| `target_adapter`    | Which adapter the render targets.                                                                                                                                                                                                                                                |
| `target_platform`   | Platform of the target adapter.                                                                                                                                                                                                                                                  |
| `max_text_chars`    | Character budget, or `None` for unlimited.                                                                                                                                                                                                                                       |
| `max_text_bytes`    | UTF-8 byte budget, or `None` for unlimited.                                                                                                                                                                                                                                      |
| `capability_level`  | Capability level for the event's relation type, populated from the `CapabilityDecision` resolved by `CapabilityDecisionResolver`. Reflects the same decision used by Phase 2.5 capability suppression, `FallbackResolver` strategy resolution, and replay BEST_EFFORT filtering. |

**RenderingResult** records the output decisions:

| Field              | Evidence role                                                                                                                   |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------- |
| `truncated`        | `True` when the rendered content exceeded a budget and was shortened.                                                           |
| `fallback_applied` | Which fallback strategy was applied: `"strategy_fallback_text"`, `"relation_reply"`, etc., or `None` when no fallback occurred. |
| `payload`          | The rendered content itself. This is the adapter-ready payload, not evidence.                                                   |
| `metadata`         | Additional rendering metadata (format hints, truncation details).                                                               |

Together, these two dataclasses answer the question: "Given these constraints (context), the renderer produced this output (result) with these adjustments (truncated, fallback_applied)."

### 14.3 Payload vs Evidence Distinction

The **payload** is the rendered content intended for adapter delivery. It is the what: the formatted text, the structured message body, the platform-native representation.

**Rendering evidence** is the why: the constraints, decisions, and adjustments that produced that payload. Evidence does not duplicate the payload. It explains the rendering decision.

| Aspect  | Payload                            | Evidence                                                     |
| ------- | ---------------------------------- | ------------------------------------------------------------ |
| Purpose | Content delivered to the transport | Explanation of how and why content was shaped                |
| Carried | `RenderingResult.payload`          | `RenderingContext` fields + `truncated` + `fallback_applied` |
| Size    | Variable, transport-dependent      | Fixed-structure, small                                       |
| Use     | Adapter transports it as-is        | Operator inspects it for debugging and auditing              |

The `RenderingResult.metadata` dict sits between these two: it MAY carry rendering hints (format, truncation byte counts) that are useful for evidence without being the payload itself. Metadata fields are informational and consumers MUST NOT parse them for control-flow decisions.

### 14.4 Durable Receipt Attachment

Rendering evidence becomes durable through attachment to delivery-attempt receipt
history. The `DeliveryReceipt` dataclass carries a `rendering_evidence` field (see
Routing and Delivery Specification, § 8.1) that stores the structured rendering
record.

The attachment flow:

1. The rendering pipeline produces a `RenderingResult` with `truncated` and
   `fallback_applied` fields.
2. The delivery pipeline records the hand-off result and creates the attempt receipt.
3. The attempt's `sent` (immediate) or `queued` (deferred) receipt stores the
   rendering evidence, making it durable and queryable.
4. Operators inspecting the receipt chain can determine: was content truncated, was
   fallback applied, what strategy was used.

A validated deferred completion can arrive while its outbox is still `in_progress`,
before the `queued` receipt has been appended. In that intentional race, the early
`sent` row omits queue-only rendering/retry fields rather than reconstructing them
from timing; the later immutable `queued` row retains the rendering evidence.
Evidence consumers therefore inspect the attempt's receipt history when they need
rendering context instead of assuming the lifecycle-authoritative row always carries
it. See Delivery Lifecycle Specification §3.4.

The `FallbackApplied` literal vocabulary (`"relation_reply"`, `"relation_reaction"`, `"relation_edit"`, `"relation_delete"`, `"relation_thread"`, `"strategy_fallback_text"`) provides a closed set of fallback reasons.

### 14.4.1 Separated Diagnostic Text Ownership

Free-form diagnostic wording on delivery evidence — receipt `error`,
`capability_reason`, and `rendering_evidence`, outbox `failure_kind_detail`
and `error_summary`, observation `error`, and ingress-work `last_error` — is
display and debugging content with a content lifetime. It is separated from
the durable delivery facts at write time: storage writes the text only to the
append-only `delivery_evidence_diagnostics` side table in the parent row's
transaction, and the evidence tables carry no inline diagnostic columns
(storage specification § 4.10.1; see Routing and Delivery Specification
§ 8.3.2 for the delivery-family contract).

Diagnostics and evidence consumers read every diagnostic value from the side
table. Outbox lookups are attempt-scoped: a superseded outbox failure never
surfaces on a later settled attempt. Transitions to `queued` or `sent`
append explicit clears for failures on the committed attempt, so later transitions
cannot surface that stale text. Terminal failures may retain their own
error summary; attempt scoping excludes only diagnostics belonging to a
different attempt. Appended side-table rows
are never rewritten, backfilled, or erased, so previously collected evidence
reads unchanged. Structured adapter metadata (the `metadata`
columns) is NOT part of this separation: it stays inline, content-classified,
and conservative, and operator reporting continues to treat it as unreviewed
adapter-owned data.

### 14.5 Replay-Readiness

Rendering evidence is structured to support replay inspection. The frozen, deterministic nature of `RenderingContext` and `RenderingResult` means the same inputs produce the same outputs.

**Current status:** Replay execution **is** implemented as an operator-initiated,
in-memory runtime operation (see `medre.core.engine.replay`). Replay re-processes
stored canonical events through selected pipeline stages via the `ReplayEngine`. It is
**not** a durable job system — there is no automatic replay-request resume or
separate replay job queue, and no exactly-once delivery guarantee. For a non-empty
run ID, each dispatchable target atomically persists the run ID on its normal outbox
generation before dispatch; normal retry/recovery can therefore finish already-admitted
work after a crash. Replay receipts carry `replay_run_id` for audit traceability
(initial dispatches use `source="replay"`; later replay-origin retries use
`source="retry"`). `RenderingEvidence` on delivery receipts strengthens post-hoc
diagnostics but does not itself replay payloads.

**What replay execution provides:**

- Operator-initiated re-processing of historical canonical events through the pipeline.
- Five behavioural modes: `STRICT`, `RE_RENDER`, `RE_ROUTE`, `BEST_EFFORT`, `DRY_RUN`.
- `BEST_EFFORT` mode delivers to adapters through the normal delivery spine (`PipelineRunner` → `TargetDeliveryService` → `DeliveryLifecycleService`), producing real initial delivery receipts tagged `source="replay"` plus `replay_run_id`; any later RetryWorker attempts use `source="retry"` and preserve that run ID.
- Deterministic loop prevention and replay route attribution.
- In-memory request iteration: no durable replay job queue or automatic request resume after crash; already-admitted delivery targets remain in the normal durable outbox.

**What replay execution does _not_ provide:**

- Reconstruction when no valid persisted rendering evidence exists for the event.
  `RE_RENDER` requires at least one such receipt; once evidence exists, it restores
  the available context and uses defined fallbacks for missing optional evidence fields.
- Cross-process or cross-restart replay-job recovery.
- An exactly-once transport-delivery guarantee. A non-empty run ID atomically
  claims one target generation in durable storage, but different/empty run IDs and
  ambiguous transport attempts later retried/recovered may redeliver.

Evidence completeness for post-hoc inspection and deterministic re-rendering given identical context are supported by the frozen nature of the data structures. Replay-origin evidence is identified by `replay_run_id`; `source` independently records the dispatch mechanism (`replay` initially, `retry` on later replay-origin retries).

### 14.6 Evidence Signals Summary

| Signal              | Source             | Meaning                                                           |
| ------------------- | ------------------ | ----------------------------------------------------------------- |
| `truncated=True`    | `RenderingResult`  | Content was shortened to fit adapter text budgets.                |
| `fallback_applied`  | `RenderingResult`  | A specific fallback strategy was applied. Value identifies which. |
| `delivery_strategy` | `RenderingContext` | The strategy that governed the render call.                       |
| `max_text_bytes`    | `RenderingContext` | The byte budget that may have caused truncation.                  |
| `max_text_chars`    | `RenderingContext` | The character budget that may have caused truncation.             |

An operator inspecting these signals can answer: "Why was this message truncated?" (check `max_text_bytes`/`max_text_chars`), "Why does this message have inline text instead of a native reply?" (check `fallback_applied="relation_reply"`), and "What strategy was active?" (check `delivery_strategy`).

### 14.7 Normative Requirements

1. Renderers MUST set `truncated=True` when content is shortened to fit a budget.
2. Renderers MUST set `fallback_applied` to the appropriate `FallbackApplied` literal when fallback rendering is performed.
3. `fallback_applied` MUST be `None` when no fallback occurred.
4. The `RenderingContext` passed to the renderer MUST accurately reflect the delivery strategy and adapter constraints.
5. Rendering evidence MUST NOT duplicate the payload content.
6. Rendering evidence is observational. It explains decisions; it does not control them.

## 14.8 Capability Evidence in Report Dicts

The `delivery_receipt_to_report_dict()` helper in `medre.runtime.reporting` exposes capability evidence from the structured fields persisted on each `DeliveryReceipt`. Receipts store `capability_level`, `capability_field`, `capability_reason`, and `delivery_strategy` directly; human-readable reason text is display evidence rather than a machine encoding. The shared helper in `medre.core.evidence.capability` passes the structured fields through and derives only the operator-facing `suppression_reason` display text; nothing parses reason or error wording to recover structure.

### 14.8.1 Evidence Fields

| Field                | Current source                                                                                                                               |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `suppression_reason` | `capability_reason` for capability suppression when present; otherwise the sanitized suppression `error` with its `<kind>:` prefix stripped. |
| `capability_field`   | Structured `DeliveryReceipt.capability_field`.                                                                                               |
| `capability_level`   | Structured `DeliveryReceipt.capability_level` (`"native"`, `"fallback"`, or `"unsupported"`).                                                |
| `delivery_strategy`  | Structured `DeliveryReceipt.delivery_strategy` (`"direct"`, `"fallback_text"`, `"skip"`, etc.).                                              |

Resolution order:

1. Structured receipt fields are authoritative whenever present.
2. Any field that is `None` on the receipt is `None` in the report; no text-derived recovery exists.

### 14.8.2 delivery_state_by_target Enrichment

The incident summary's `delivery_state_by_target` dict uses the full
current-delivery identity `(event_id, delivery_plan_id, target_adapter,
target_channel)`. Empty-string and absent channels are one identity, matching
SQLite persistence semantics. `route_id`, `source`, and `replay_run_id` are
provenance rather than grouping dimensions. The target view is a compatibility
projection of the shared delivery outcome ledger, so it never performs an
independent authority selection. For an outbox-backed delivery its lifecycle,
attempt number, dispatch source, replay origin, failure, and message evidence all
come from the same current execution generation. Older authoritative receipts
remain history and cannot donate fields to a newer receipt-less generation.
Outbox-less delivery uses immutable receipt authority.
Each target entry includes the capability-evidence fields from § 14.8.1, plus
`source`, `replay_run_id`, `suppression_reason`, and `error`.

| Field                | Present? | Source                             |
| -------------------- | -------- | ---------------------------------- |
| `source`             | Yes      | Current-generation dispatch source |
| `replay_run_id`      | Yes      | Current-generation replay origin   |
| `suppression_reason` | Yes      | Derived per § 14.8.1               |
| `capability_field`   | Yes      | Derived per § 14.8.1               |
| `capability_level`   | Yes      | Derived per § 14.8.1               |
| `delivery_strategy`  | Yes      | Derived per § 14.8.1               |
| `error`              | Yes      | Sanitized receipt `error` field    |

## 14.9 Rendering Budget Enforcement and Evidence

The LXMF renderer enforces `max_text_chars` (default 16384) from `RenderingContext.max_text_chars`. When the rendered text exceeds the budget, the renderer truncates it and sets `truncated=True` on the `RenderingResult`. The original character length is recorded in `RenderingResult.metadata["original_length"]` for evidence without duplicating the payload.

The `RenderingEvidence` snapshot captures the budget constraints (`max_text_chars`, `max_text_bytes`) and the outcome (`truncated`, `rendered_text_chars`, `rendered_text_bytes`, `original_text_chars`, `original_text_bytes`). Evidence metrics are bounded and payload-free: only character and byte counts are recorded, never the rendered text itself.

> **Known gap.** The rendering budget enforcement is tested at the `synthetic` tier
> (fake adapters and unit tests). No `live_service` or `hardware` evidence
> exists for budget enforcement
> against a live LXMF router with real Reticulum transport. `RE_RENDER` reconstructs
> the target rendering context from persisted receipt evidence, including historical
> budgets, strategy, capability level, platform, and source-origin label. Older
> receipts may lack individual context fields, so reconstruction falls back where
> evidence is unavailable.

## 15. Deferred Hand-off Correlation Evidence

### 15.1 Purpose

Adapters may return `AdapterHandoffResult(disposition="deferred")` when local
work acceptance precedes the external transport boundary. Core records queued
attempt evidence and later maps `DeferredHandoffCompleted` or
`DeferredHandoffFailed` into durable lifecycle evidence. Multiple attempts can
overlap in time, so attempt identity and dispatch provenance must survive the
asynchronous boundary without inference.

### 15.2 Immutable attempt provenance

`TargetDeliveryService` creates `DeliveryAttemptProvenance` before adapter
hand-off, containing the complete delivery identity, `outbox_id`, effective
`attempt_number`, dispatch `source`, and optional `replay_run_id`. Built-in
asynchronous adapters carry that object outside the wire payload and echo it in
their `DeliveryFeedback` value.

Core validates the envelope against durable outbox identity/generation and every
immutable receipt already carrying that exact `outbox_id`/attempt generation.
Receipt history is read by `outbox_id` before identity/source validation so a
malformed receipt cannot disappear through pre-filtering. A queued receipt is
then used for immutable parent, retry, and rendering linkage. Retry policy is
copied forward into terminal attempt/lifecycle evidence; rendering evidence
stays on the queued parent and remains reachable through that parent chain. If completion races ahead of queued-receipt persistence while the outbox is
still `in_progress`, it does not lose source/run identity because those facts
come from the envelope, not receipt timing. Once the outbox has committed
`queued`, missing matching queued evidence is an integrity failure.

Every asynchronous `DeliveryFeedback` variant requires the envelope; there is no
envelope-less feedback form. Outbox-less direct hand-off emits no durable
post-handoff feedback because no durable attempt authority exists to attribute
it to.

### 15.3 Evidence Signals

| Signal                                   | Meaning                                                                                                           |
| ---------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| Supplemental `sent` receipt              | `DeferredHandoffCompleted` matched the exact outbox generation and full-identity storage fence.                   |
| Terminal attempt/lifecycle receipt       | `DeferredHandoffFailed` carried an envelope matching durable outbox authority.                                    |
| Feedback before queued receipt           | While the outbox is `in_progress`, the valid envelope remains authoritative and no source/run lineage is guessed. |
| Envelope/row contradiction               | Feedback is rejected; no lifecycle mutation is committed.                                                         |
| Envelope/immutable-receipt contradiction | Feedback is rejected rather than selecting a preferred lineage.                                                   |
| Missing `attempt_provenance`             | No asynchronous `DeliveryFeedback` variant can be constructed without it.                                         |
| Stale generation                         | Feedback is rejected against the outbox effective generation.                                                     |

### 15.4 Normative Requirements

1. The pipeline MUST create attempt provenance while exact dispatch context is
   known, before asynchronous adapter hand-off.
2. Built-in asynchronous adapters MUST carry the envelope outside transport
   payloads and MUST echo it unchanged in every `DeliveryFeedback` value.
3. Core MUST validate delivery identity, outbox ID, effective generation,
   dispatch source, and named replay run against durable authority.
4. Every asynchronous `DeliveryFeedback` variant MUST require
   `attempt_provenance` at construction.
5. Existing receipts for the exact outbox generation are immutable validation
   evidence and MUST NOT override callback provenance. Queued receipts
   additionally provide parent/retry/rendering linkage.
6. Missing queued-receipt evidence MUST NOT cause source/replay provenance to be
   reconstructed from the mutable row or from timing.
7. Contradictory feedback/row/receipt provenance MUST fail closed.
8. Receipt-history reads used to validate feedback provenance MUST be scoped by
   exact `outbox_id` before validating event/plan/adapter/channel identity,
   generation, dispatch source, and replay origin.
9. Storage MUST retain its full `(event, plan, adapter, channel, outbox,
attempt)` atomic finalization fence after feedback validation.
10. Local queue/transport acceptance remains local evidence only; it does not
    imply end-to-end recipient delivery.

## 16. Evidence Bundle Model

### 16.1 Purpose

The `EvidenceBundle` is a first-class, frozen, read-only model that aggregates all stored evidence for a single event into a deterministic, JSON-safe structure. It is assembled by the `EvidenceCollector` without mutating storage or runtime state.

### 16.2 Contents

| Field                          | Type                       | Semantics                                                                                                                         |
| ------------------------------ | -------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `schema_version`               | `int`                      | Currently `1`; frozen as part of the published 0.1.0 baseline.                                                                    |
| `event_id`                     | `str`                      | The canonical event ID this bundle covers.                                                                                        |
| `event_summary`                | `dict or None`             | Summary of the canonical event (kind, source, relation count, payload keys). `None` if event not found.                           |
| `delivery_receipts`            | `tuple[ReceiptSummary, …]` | Ordered by `sequence` (append order). (`to_dict()` produces a JSON array.)                                                        |
| `native_refs`                  | `tuple[dict, …]`           | Ordered by `created_at`, then `id`. (`to_dict()` produces a JSON array.)                                                          |
| `outbox_items`                 | `tuple[dict, …]`           | Ordered by `created_at`, then `outbox_id`. (`to_dict()` produces a JSON array.)                                                   |
| `replay_run_ids`               | `tuple[str, …]`            | Sorted distinct durable `replay_run_id` values from receipts or admitted outbox generations. (`to_dict()` produces a JSON array.) |
| `sources_seen`                 | `tuple[str, …]`            | Sorted distinct `source` values from receipts. (`to_dict()` produces a JSON array.)                                               |
| `warnings`                     | `tuple[str, …]`            | Deterministic insertion-order warnings collected during assembly. (`to_dict()` produces a JSON array.)                            |
| `generated_at`                 | `str`                      | ISO 8601 timestamp of bundle generation.                                                                                          |
| `evidence_tier`                | `str`                      | Machine-readable evidence provenance tier (see § 8). Default `"synthetic"`.                                                       |
| `delivery_outcome_ledger`      | `dict or None`             | Per-target delivery outcome ledger grouped by composite key (see § 19).                                                           |
| `retry_outbox_summary`         | `dict or None`             | Retry/outbox accountability summary with aggregate counts and per-item details (see § 20).                                        |
| `convergence_summary`          | `dict or None`             | Per-event convergence diagnostics summary derived from receipts and outbox items (see § 21).                                      |
| `orphan_report`                | `dict or None`             | Per-event orphan/invalid-lineage report merged with recovery convergence findings (see § 21.8).                                   |
| `recovery_summary`             | `dict or None`             | Per-event recovery ownership summary derived from outbox state (see § 22).                                                        |
| `recovery_ledger`              | `dict or None`             | Per-event startup recovery ledger with ownership actions (see § 22).                                                              |
| `lifecycle_convergence_report` | `dict or None`             | Per-event lifecycle delivery convergence findings (see § 23).                                                                     |

### 16.3 ReceiptSummary

Each delivery receipt is represented as a `ReceiptSummary` containing receipt ID, sequence, target adapter/channel, status, attempt number, source, replay run ID, failure kind, error, the structured capability fields (`capability_level`, `capability_field`, `capability_reason`, `delivery_strategy`), parsed rendering evidence, and created_at timestamp. Full payloads are excluded.

### 16.4 JSON Safety and Deterministic Ordering

1. `to_dict()` returns a plain dict with only JSON-safe types (`dict`, `list`, `str`, `int`, `float`, `bool`, `None`). `json.dumps()` MUST succeed without a custom encoder.
2. `to_json(sort_keys=True)` produces deterministic output for identical inputs.
3. Ordering guarantees:
   - Receipts by `sequence` ascending.
   - Native refs by `created_at ASC, id ASC`.
   - Outbox items by `created_at ASC, outbox_id ASC`.
   - Replay run IDs sorted lexicographically.
   - Warnings in deterministic insertion order.

### 16.5 Invalid Rendering Evidence Handling

`DeliveryReceipt.rendering_evidence` is stored as a string. The collector parses it defensively:

- `None` → `None`, no warning.
- Valid JSON object → parsed `dict`, no warning.
- Valid non-object JSON → `None`, warning with receipt_id/event_id context.
- Invalid JSON → `None`, warning with receipt_id/event_id context and raw length.

The collector MUST NOT crash on invalid JSON.

### 16.6 Replay/Source Aggregation

Replay origin and dispatch-source information come from distinct durable facts:

- `replay_run_ids`: sorted distinct non-empty `replay_run_id` values across receipts and admitted outbox generations.
- `sources_seen`: sorted distinct `source` values across all receipts.

### 16.7 Graceful Degradation

- If the event is missing but receipts/native refs/outbox items exist, the bundle is still produced with `event_summary=None` and a warning.
- If no event and no related records exist, the bundle has a warning noting no data was found.
- Missing storage capabilities (e.g. `list_outbox_items_for_event` not implemented) degrade with a warning, not a crash.

### 16.8 Limitations

The evidence bundle is:

- **Not a tracing backend.** It is a point-in-time read-only snapshot.
- **Not a replay job system.** It does not queue or execute replays.
- **Not a crash recovery mechanism.** It reads from current storage state only.
- **Not an idempotency guarantee.** Multiple collections at different times may produce different bundles if storage state changed between calls.
- **Read-only.** Collection MUST NOT mutate storage or runtime state.

## 17. Operator Diagnostics Traceability

An operator inspecting an :class:`EvidenceBundle` or a report dict from :func:`delivery_receipt_to_report_dict` can answer the following traceability questions from evidence alone, without consulting logs or source code:

| Question                                  | Evidence source                                        | Key fields                                                                                                   |
| ----------------------------------------- | ------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| Was this event processed?                 | `event_summary` in :class:`EvidenceBundle`             | `event_id`, `event_kind`, `source_adapter`                                                                   |
| Which route matched?                      | `delivery_state_by_target` entry or receipt            | `route_id`                                                                                                   |
| Which target was selected?                | `delivery_state_by_target` composite key               | `target_adapter`, `target_channel`, `target_identity` (via `delivery_plan_id`)                               |
| What plan ID was assigned?                | `delivery_state_by_target` entry or receipt            | `delivery_plan_id` (deterministic via :func:`stable_delivery_plan_id`)                                       |
| What strategy was chosen?                 | Structured receipt field or `delivery_state_by_target` | `delivery_strategy` (`"direct"`, `"fallback_text"`, `"skip"`)                                                |
| What capability field drove the decision? | Structured receipt field or `delivery_state_by_target` | `capability_field` (e.g. `reactions`, `replies`, `text`) or `None` for loop/policy suppression               |
| What is the delivery status?              | Receipt                                                | `status` (`"sent"`, `"queued"`, `"failed"`, `"suppressed"`, `"dead_lettered"`, `"cancelled"`, `"abandoned"`) |
| Why did delivery fail?                    | Receipt and enrichment                                 | `failure_kind`, `failure_kind_detail`, `error`, `suppression_reason`                                         |
| Was this live, retry, or replay evidence? | Receipt                                                | `source` (`"live"`, `"retry"`, or `"replay"`), `replay_run_id`                                               |
| How many retry attempts occurred?         | Receipt chain                                          | `attempt_number`, `parent_receipt_id` (links in chain), `next_retry_at` (`None` for exhausted)               |

### 17.1 Evidence Completeness Per Pipeline Stage

The evidence bundle covers all five pipeline stages for a single event:

| Pipeline stage | Evidence captured                                  | Key fields in bundle                                                        |
| -------------- | -------------------------------------------------- | --------------------------------------------------------------------------- |
| Store          | Event persisted in storage                         | `event_summary` with `event_id`, `event_kind`, `source_adapter`             |
| Route          | Route matched and route ID assigned                | `route_id` on receipt, in `delivery_state_by_target`                        |
| Plan           | Delivery plan constructed with deterministic ID    | `delivery_plan_id` on receipt, in `delivery_state_by_target`                |
| Render         | Rendering strategy and capability level captured   | Structured receipt fields plus observational `rendering_evidence` JSON      |
| Deliver        | Delivery outcome status and failure classification | `status`, `failure_kind`, `error` on receipt, in `delivery_state_by_target` |

A single evidence bundle for a fully-processed event contains data from all five stages simultaneously.

### 17.2 Report Dict Enrichment

:func:`delivery_receipt_to_report_dict` exposes the structured capability fields persisted on receipts and derives only display text at report time.

| Field                 | Current source                                                                                                       |
| --------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `suppression_reason`  | Structured `capability_reason` for capability suppression when available; otherwise sanitized suppression `error`.   |
| `capability_field`    | Structured `DeliveryReceipt.capability_field`.                                                                       |
| `capability_level`    | Structured `DeliveryReceipt.capability_level`.                                                                       |
| `delivery_strategy`   | Structured `DeliveryReceipt.delivery_strategy`.                                                                      |
| `failure_kind_detail` | More specific classification derived from error patterns (e.g. `"e2ee_blocked"`, `"queue_rejected"`).                |
| `retryable`           | Derived from `status`, `failure_kind`, and `next_retry_at`. `True` only for transient failures or scheduled retries. |

### 17.3 delivery_state_by_target Enrichment

Failure-detail classification **MUST** use one shared, pure implementation for
runtime reports and offline evidence. Queue details use the transport-neutral
labels `queue_rejected`, `outbound_suppressed`, and `queue_drain_cancelled`.
Error text **MUST NOT** assign an adapter identity or transport-specific label.
SDK-specific vocabulary alone does not establish generic encryption failure;
adapters describe such failures using transport-neutral error context.

The incident summary's `delivery_state_by_target` dict is a compatibility
projection of the delivery outcome ledger grouped by the full event-scoped
identity `(event_id, delivery_plan_id, target_adapter, target_channel)`.
Empty-string and absent channels normalize to the same identity. `route_id`,
`source`, and `replay_run_id` are current-generation provenance and do not
partition lifecycle authority. Outbox-backed delivery uses the current mutable
generation plus its exact attempt evidence; outbox-less delivery uses immutable
receipt authority. Each target entry includes:

| Field                 | Source                             |
| --------------------- | ---------------------------------- |
| `source`              | Current-generation dispatch source |
| `replay_run_id`       | Current-generation replay origin   |
| `suppression_reason`  | Derived per § 17.2                 |
| `capability_field`    | Derived per § 17.2                 |
| `capability_level`    | Derived per § 17.2                 |
| `delivery_strategy`   | Derived per § 17.2                 |
| `error`               | Current-generation error evidence  |
| `failure_kind`        | Current-generation failure kind    |
| `failure_kind_detail` | Derived per § 17.2                 |
| `retryable`           | Derived per § 17.2                 |
| `next_retry_at`       | Current-generation retry schedule  |
| `attempt_number`      | Current effective generation       |

When live, retry, and replay receipts exist for the same target, they share one
`delivery_state_by_target` entry. If an outbox exists, the entry reports the
current outbox generation even before that generation has produced a receipt;
older receipt fields are never mixed into it. Without an outbox, immutable
receipt authority supplies the view. `source` is the current dispatch mechanism
and `replay_run_id` is orthogonal replay-origin provenance.

## 18. Adapter Status Lifecycle

### 18.1 Operator Evidence Statuses

Adapters present one of the following operator-facing evidence statuses, derived from configuration, runtime state, and health check results. These statuses are not a state machine enforced in code. They are evidence labels that operators can observe through diagnostics and snapshot output.

| Status           | Derivation                                             | Meaning                                                                   |
| ---------------- | ------------------------------------------------------ | ------------------------------------------------------------------------- |
| `disabled`       | Config: `enabled = false`                              | Adapter is present in config but intentionally excluded from the runtime. |
| `not_configured` | Config: no adapter entry for this transport/id         | No adapter configuration exists. No adapter object is constructed.        |
| `configured`     | Config: valid entry, not yet started                   | Adapter has a valid config entry. Build has not been attempted.           |
| `starting`       | Runtime: `start()` in progress                         | Adapter is between `build()` and `start()` completion. Transient.         |
| `connected`      | Runtime: lifecycle state `READY`                       | Adapter is connected to its transport and operating normally.             |
| `degraded`       | Runtime: lifecycle state `DEGRADED` or `BACKPRESSURED` | Adapter is connected but experiencing transient errors or backpressure.   |
| `unavailable`    | Runtime: lifecycle state `DISCONNECTED`                | Adapter exists but the transport endpoint is not reachable.               |
| `stopping`       | Runtime: lifecycle state `STOPPING`                    | Adapter is shutting down gracefully. Transient.                           |
| `failed`         | Runtime: lifecycle state `FAILED`                      | Adapter encountered a non-recoverable failure. Not connected.             |
| `stopped`        | Runtime: lifecycle state `STOPPED`                     | Adapter was running and has been stopped. Clean termination.              |

### 18.2 Derivation Rules

1. `disabled` and `not_configured` are determined purely from config analysis, before any runtime interaction.
2. `starting` is transient: it exists only between `build()` and `start()` calls.
3. `connected`, `unavailable`, `failed`, and `degraded` are derived from the adapter's `health_check()` output and `diagnostics()` keys.
4. `stopped` is terminal for a runtime session: it means the adapter was explicitly stopped via `stop()`.
5. An adapter MAY transition from `failed` to `connected` across runtime restarts (if the underlying cause is resolved).

### 18.3 Status Evidence in Snapshots

The `normalize_adapter_health()` function projects adapter state into a normalized dict (see §5). The `health` field in that dict carries the health vocabulary value. Operators mapping to evidence statuses should use the derivations above.

The runtime snapshot's `startup.boot_summary` section carries the startup classification (`full`, `partial`, `total_failure`) and lists of started, failed, and skipped adapter IDs.

## 19. Delivery Outcome Ledger

### 19.1 Purpose

The delivery outcome ledger provides a per-event, per-target accounting of delivery status. It answers the question: for this event, what happened at each delivery target?

### 19.2 Derived from Existing Storage

The ledger is not a new storage schema. It is derived at query/report time from existing receipt and outbox data:

- Receipt rows in `delivery_receipts` table (append-only).
- Outbox rows for in-progress or pending deliveries.
- Event rows in `canonical_events`.

The derivation logic uses the shared event-scoped delivery identity
`(event_id, delivery_plan_id, target_adapter, target_channel)`. Empty and absent
channels normalize to one identity. Route ID, source, and replay run ID are
provenance on the selected evidence; they never split lifecycle identity.

`DeliveryAuthorityResolver` resolves each identity to one
`ResolvedDeliverySnapshot`: outbox-backed receipts are eligible only when a
matching outbox generation commits their `receipt_id`; multiple committed
outbox generations are ordered by dispatch generation; outbox-less receipts
retain append-order authority. The same snapshot exposes current mutable outbox
state, latest immutable dispatch-attempt evidence, and loaded causative evidence,
so the ledger does not independently rebuild those joins.

### 19.3 Ledger Fields

Each ledger entry contains:

| Field                        | Source                                     | Semantics                                                                                      |
| ---------------------------- | ------------------------------------------ | ---------------------------------------------------------------------------------------------- |
| `delivery_plan_id`           | Delivery identity                          | Plan component of the event-scoped delivery identity.                                          |
| `event_id`                   | Delivery identity                          | Canonical event component; plan IDs never identify a delivery alone.                           |
| `route_id`                   | Selected receipt/outbox provenance         | Route that produced the selected evidence; not lifecycle identity.                             |
| `target_adapter`             | Delivery identity                          | Target adapter.                                                                                |
| `target_channel`             | Delivery identity                          | Normalized target channel (`null` for no channel).                                             |
| `lifecycle_status`           | Current outbox, else authoritative receipt | Current MEDRE-owned lifecycle state.                                                           |
| `outbox_status`              | Current outbox generation                  | Mutable operational state, or `null` when no outbox exists.                                    |
| `authoritative_receipt_id`   | Authority resolver                         | Receipt currently allowed to represent immutable lifecycle evidence.                           |
| `authoritative_receipt_kind` | Authoritative receipt                      | `attempt` or `lifecycle`.                                                                      |
| `current_receipt_id`         | Current outbox generation                  | Exact receipt committed by the current mutable generation, or `null` when none is committed.   |
| `current_receipt_kind`       | Current outbox generation                  | `attempt` or `lifecycle` for the exact current-generation receipt, otherwise `null`.           |
| `current_receipt_status`     | Current outbox generation                  | Status of the exact current-generation receipt, otherwise `null`.                              |
| `causative_receipt_id`       | Lifecycle receipt                          | Parent attempt that caused a lifecycle transition, otherwise `null`.                           |
| `current_attempt_receipt_id` | Current outbox generation                  | Attempt receipt for the current generation, or `null` before that generation emits evidence.   |
| `current_attempt_status`     | Current outbox generation                  | Dispatch status for the current generation, or `null` before its first receipt.                |
| `current_attempt_number`     | Current generation                         | Effective current generation (`active_attempt` while reserved, otherwise finalized attempt).   |
| `latest_attempt_status`      | Immutable attempt history                  | Result/status of the greatest dispatch attempt generation, independent of lifecycle authority. |
| `latest_attempt_number`      | Immutable attempt history                  | Greatest actual dispatch attempt number; lifecycle transitions never fabricate one.            |
| `ambiguous_outcome`          | Outbox failure detail                      | `true` when recovery consumed a dispatch whose external outcome was unknown.                   |
| `delivery_strategy`          | Structured receipt                         | Strategy used (`direct`, `fallback_text`, `skip`) when available.                              |
| `capability_field`           | Structured receipt                         | Capability field that drove the decision, or `null`.                                           |
| `capability_level`           | Structured receipt                         | Capability decision when available.                                                            |
| `suppression_reason`         | Structured reason / sanitized error        | Human-readable suppression reason, if applicable.                                              |
| `retry_state`                | Lifecycle/retry metadata                   | Derived display label only; not mutable authority.                                             |
| `failure_kind`               | Current attempt / outbox                   | Current-generation failure classification, if applicable.                                      |
| `failure_taxon`              | `resolve_taxon()`                          | Resolved failure taxon, or `null`.                                                             |
| `failure_taxon_category`     | `taxon_category()`                         | Category of the resolved taxon, or `null`.                                                     |
| `source`                     | Current generation                         | Dispatch mechanism: `live`, `retry`, or `replay`; not lifecycle identity.                      |
| `replay_run_id`              | Current generation                         | Replay-origin run identifier; it may accompany `source="replay"` or a later `source="retry"`.  |
| `receipt_ids`                | Full identity receipt history              | Sorted receipt IDs, including historical/non-authoritative evidence.                           |
| `outbox_id`                  | Current outbox generation                  | Current operational row ID, if present.                                                        |
| `adapter_message_id`         | Current attempt receipt                    | Transport/native message ID for the current generation, when available.                        |
| `next_retry_at`              | Current attempt/outbox scheduling metadata | Scheduled retry timestamp, or `null`.                                                          |
| `error`                      | Current attempt/outbox                     | Current-generation error summary, or `null`.                                                   |

### 19.4 No Additional Storage Required

The ledger is a read-only projection. It does not create tables, modify schema, or write additional data. Operators can reconstruct the ledger at any time by querying `delivery_receipts`, `delivery_outbox`, and `canonical_events`; outbox-backed authority depends on the committed outbox receipt pointer and generation.

## 20. Retry and Outbox Accountability

### 20.1 Retry Accountability

When retry is enabled (via `[retry] enabled = true` and per-route retry configuration), the delivery pipeline produces an auditable retry chain:

1. Initial delivery failure creates a receipt with `status="failed"`, `failure_kind="adapter_transient"`, and `next_retry_at` set to the scheduled retry time.
2. The `RetryWorker` claims due durable outbox rows via `claim_due_outbox_items()` and re-attempts delivery. Receipts are immutable attempt evidence, not scheduling authority.
3. Each retry attempt appends a new receipt row with incremented `attempt_number` and `parent_receipt_id` linking to the previous attempt.
4. When retries are exhausted, the final receipt has `status="dead_lettered"` with `next_retry_at=NULL`.
5. A transient adapter may provide `retry_after_seconds`; the adapter-provided hint
   is clamped to a 30-day scheduling maximum, then persisted `next_retry_at` uses
   the larger of policy backoff and that bounded hint. The hint is scheduling input
   only and is not a separate durable authority.

The retry chain is fully durable in SQLite. Operators can trace the complete retry history for any delivery by following `parent_receipt_id` links.

At worker startup, MEDRE also captures the count of durable outbox rows already
in `in_progress` before the new retry-worker generation begins. A positive
`retry.previous_run_in_progress` value and the corresponding
`retry_unfinished_work_detected` runtime event mean that unfinished work was
present before this worker generation. This is diagnostic evidence only: it does
not prove that the prior worker was abandoned, does not mutate the row, and
does not bypass lease/staleness rules in `claim_due_outbox_items()`. The
current-process `retry.abandoned` snapshot field remains separate and reports
whether this worker generation itself was abandoned during bounded shutdown.

### 20.2 Outbox Accountability

The outbox tracks in-progress deliveries:

- When a delivery starts, an outbox row is created with status `in_progress` and an expiration lease.
- When the delivery completes (success or failure), the outbox row is finalized.
- On crash recovery, expired `in_progress` outbox rows are reclaimable by
  `claim_due_outbox_items()`.

The startup retry snapshot distinguishes observation from reclamation:

- `previous_run_in_progress = None` means the startup outbox-count read failed
  or was unavailable.
- `previous_run_in_progress = 0` means the read succeeded and no pre-existing
  `in_progress` rows were observed.
- A positive value records how many such rows predated this worker generation;
  each row is still reclaimed only when normal storage claim rules allow it.

The process-local retry snapshot MUST include `deadline_sweep_runs`,
`deadline_sweep_errors`, and `deadline_retired` as nonnegative integer counters.
They are zero when the sweep is disabled, and the corresponding run-session and
shutdown evidence projections use the same names. These counters record
completed storage transitions and sweep failures, not adapter attempts or
recipient receipts; they do not establish a bounded SQLite write-lock latency.

### 20.3 Resumable Shutdown Policy

Graceful shutdown does not cancel pending outbox items or scheduled retries.
Non-terminal outbox rows (`pending`, `retry_wait`, `in_progress`, `queued`)
survive in SQLite and are processed on next startup:

- Never-dispatched initial obligations (attempt zero) are claimed independently
  of retry configuration. Staged work is not transport acceptance.
- Due `retry_wait` outbox rows (with `next_attempt_at` due) are claimed
  and processed by the `RetryWorker` (if enabled). Failed receipts remain
  immutable evidence.
- Expired `in_progress` outbox rows are reclaimed by
  `claim_due_outbox_items()`.
- Stale `queued` outbox rows are reclaimed after the configured grace period.

This is an intentional design choice. Automatic cancellation of resumable
outbox work is not performed. Cancellation (`cancelled`) is a distinct
terminal state requiring explicit operator action; it is not applied
implicitly during shutdown.

### 20.4 ShutdownEvidence Model

The `ShutdownEvidence` frozen dataclass (defined in
`medre.core.evidence.shutdown`) records structured shutdown evidence. It is
built by `build_shutdown_evidence()`, a pure function with no I/O or side
effects. The function is dict/object tolerant: it accepts both dataclass
instances and plain dict values for all inputs.

Key fields:

| Field                    | Type          | Semantics                                                                                                                                                           |
| ------------------------ | ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `shutdown_status`        | `str`         | Canonical shutdown classification. One of: `running`, `graceful_stop`, `cancellation`, `adapter_failure`, `drain_timeout`, `shutdown_pending`, `stopped`, `failed`. |
| `resume_expected`        | `bool`        | `True` when non-terminal outbox work exists and runtime is in `stopped`/`stopping` state. Indicates pending work survives for restart recovery.                     |
| `outbox_shutdown_policy` | `str or None` | `"resumable"` when outbox data was provided, indicating non-terminal rows were intentionally preserved. `None` when no outbox data was available.                   |

Pending outbox rows (`pending`, `retry_wait`, expired `in_progress`) are discovered through
`claim_due_outbox_items()` on next startup. `queued` rows hold the
confirmation-pending disposition and are never claimed; they leave only
through evidence-driven settlement or explicit operator resolution. The
RetryWorker claims due retry
work from that outbox path; receipts remain immutable evidence and are not a
separate processing or scheduling authority.

| `pending_outbox_counts` | `dict or None` | Per-status counts of non-terminal outbox items at shutdown time. `None` when no outbox data was provided. |
| `pending_retry_work_total` | `int or None` | Total count of non-terminal outbox items across all statuses. `None` when no outbox data was provided. |
| `drain_timeout_detected` | `bool` | Whether drain timeout was detected from runtime events or shutdown reason. |
| `in_flight_count` | `int or None` | In-flight delivery count from capacity controller at shutdown time. |
| `tasks_cancelled` | `int or None` | Count of tasks cancelled during shutdown, extracted from runtime events. |
| `evidence_flush_status` | `str or None` | Caller-supplied status of evidence persistence at shutdown. |

### 20.5 OutboxShutdownClassification

The `classify_outbox_shutdown_policy()` function classifies each outbox
status for graceful-shutdown policy. It returns an
`OutboxShutdownClassification` frozen dataclass with:

| Field               | Semantics                                                        |
| ------------------- | ---------------------------------------------------------------- |
| `status`            | Original outbox status string.                                   |
| `classification`    | Policy label (e.g. `resumable_pending`, `terminal_sent`).        |
| `mutate_outbox`     | Always `False` for graceful shutdown. No outbox mutation occurs. |
| `append_receipt`    | Always `False` for graceful shutdown. No receipt append occurs.  |
| `resume_on_restart` | `True` for non-terminal statuses, `False` for terminal statuses. |
| `evidence_reason`   | Human-readable explanation of the classification.                |

Classification rules:

- **Resumable** (`pending`, `retry_wait`, `in_progress`, `queued`):
  `resume_on_restart=True`. The item is preserved for restart recovery.
- **Terminal** (`sent`, `dead_lettered`, `cancelled`, `abandoned`):
  `resume_on_restart=False`. The item is already final.

## 21. Recovery Convergence Diagnostics

### 21.1 Purpose

Recovery convergence diagnostics classify the state of every delivery target by cross-referencing persisted outbox item statuses against delivery receipt statuses. The diagnostics model is **pure** and **read-only**: no storage I/O, no state mutation, no side effects. It is a detection-only system. It does not repair corrupted lineage, does not block startup, and does not write corrective state.

### 21.2 Persisted State Machines

The persisted state machines for convergence diagnostics are the **outbox items** and **delivery receipts** already stored in SQLite. Convergence diagnostics introduce no new storage schema. They derive their results from existing outbox and receipt rows at query time.

### 21.3 Convergence Severity Values

Every delivery target is classified into exactly one of three severity levels:

| Severity       | Semantics                                                                                                                                                             |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `safe`         | Outbox and current receipt agree on a terminal state, or only one source exists and is terminal.                                                                      |
| `degraded`     | Non-terminal outbox with a `failed` receipt (work stalled, retry expected), or mid-flight state.                                                                      |
| `inconsistent` | Terminal outbox with non-terminal receipt, or non-terminal outbox with terminal receipt `sent`/`suppressed`. Status mismatch that cannot be explained by normal flow. |

Severity ordering: `safe` < `degraded` < `inconsistent`. The `worst_severity` field on the aggregate summary reflects the highest severity across all targets.

### 21.4 Classification Rules

Targets are grouped by `(event_id, delivery_plan_id, target_adapter, target_channel)`. `event_id` is required for storage-wide convergence because plan IDs are not globally unique across events.
Convergence diagnostics consume the same `ResolvedDeliverySnapshot` read model
as the delivery ledger. Outbox-backed receipts are eligible only when their exact
outbox generation commits that `receipt_id`; committed generations are ranked
from mutable outbox attempt state rather than from receipt claims. Outbox-less
evidence retains durable append ordering. After each authority class chooses one
candidate, append order determines which class most recently changed observable
lifecycle state. A later receipt whose guarded outbox transition was rejected
remains historical evidence.

**`safe`** classification:

1. Both outbox and receipt terminal with matching statuses.
2. Both outbox and receipt terminal with different statuses (both agree work is done, warning emitted).
3. Receipt-only terminal evidence (explicit warning emitted).
4. Terminal outbox without receipt (e.g. `cancelled`, `abandoned`).
5. No outbox, no receipt, no `delivery_plan_id` (trivial case).

**`degraded`** classification:

1. Non-terminal outbox (`pending`, `retry_wait`) with a `failed` receipt (work stalled, retry expected).
2. `in_progress`/`queued` outbox without any receipt (mid-flight, receipt not yet written).
3. Missing `delivery_plan_id` with outbox or receipt data present.
4. Non-terminal outbox with `dead_lettered` receipt (outbox retry may produce a different outcome).
5. Non-terminal outbox with `queued` receipt (in flight).
6. Receipt-only non-terminal with no outbox.

**`inconsistent`** classification:

1. Terminal outbox but current receipt is non-terminal.
2. Non-terminal outbox but current receipt is terminal `sent` or `suppressed`.

### 21.5 Detection-Only Policy

The convergence diagnostics system is detection-only. It MUST NOT:

1. Repair or mutate outbox items or receipts.
2. Block or delay runtime startup.
3. Write corrective state to storage.
4. Perform automatic remediation of any kind.

Operators use convergence diagnostics output to identify and manually address state discrepancies.

### 21.6 Public Data Models

**`ConvergenceSummary`**: Aggregate summary across the supplied delivery targets. Event-scoped evidence contains one event; storage-wide evidence may contain many events.

| Field                 | Type              | Semantics                                                                                                                                  |
| --------------------- | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| `severity_counts`     | `dict[str, int]`  | Count of targets per severity (`safe`, `degraded`, `inconsistent`).                                                                        |
| `targets`             | `tuple[DTConv,…]` | Per-target convergence results, sorted by group key.                                                                                       |
| `total_targets`       | `int`             | Total unique delivery targets examined.                                                                                                    |
| `worst_severity`      | `str or None`     | Worst severity across all targets, or `None` if no targets.                                                                                |
| `warnings`            | `tuple[str, …]`   | Aggregate diagnostic messages.                                                                                                             |
| `orphan_count`        | `int or None`     | Count of orphan/invalid-lineage findings. `None` until populated by EvidenceCollector; populated value equals OrphanReport.total_findings. |
| `evidence_bundle_ref` | `str or None`     | Reserved. `None` until cross-reference integration.                                                                                        |

**`DeliveryTargetConvergence`**: Per-target convergence result.

| Field                    | Type            | Semantics                                                                                                 |
| ------------------------ | --------------- | --------------------------------------------------------------------------------------------------------- |
| `event_id`               | `str`           | Canonical event grouping key. Empty string when absent.                                                   |
| `delivery_plan_id`       | `str`           | Grouping key. Empty string when absent.                                                                   |
| `target_adapter`         | `str`           | Adapter name.                                                                                             |
| `target_channel`         | `str or None`   | Channel identifier.                                                                                       |
| `outbox_status`          | `str or None`   | Outbox item status, or `None` if no outbox item.                                                          |
| `current_receipt_status` | `str or None`   | Receipt status committed by the current outbox generation; with no outbox, current immutable authority.   |
| `current_receipt_id`     | `str or None`   | Receipt ID under the same current-generation rule; `null` before a fresh generation commits evidence.     |
| `current_attempt_number` | `int or None`   | Attempt number of `current_receipt_id`, or `null` before the current generation commits receipt evidence. |
| `severity`               | `str`           | One of `safe`, `degraded`, `inconsistent`.                                                                |
| `warnings`               | `tuple[str, …]` | Per-target diagnostic messages.                                                                           |
| `outbox_id`              | `str or None`   | Outbox item ID.                                                                                           |

### 21.7 Per-Event Convergence in Evidence Bundles

The `EvidenceCollector` includes a `convergence_summary` field on each per-event `EvidenceBundle`. This field is derived from the event's receipts and outbox items using `build_convergence_summary()`. The field is `None` when no convergence data is available. The JSON schema for `EvidenceBundle` defines this as an optional `ConvergenceSummary` (see `evidence-bundle.schema.json`).

### 21.8 Orphan and Invalid-Lineage Detection

The `build_orphan_report()` function detects orphaned and invalid-lineage records from receipt and outbox snapshots. Like convergence diagnostics, it is pure and read-only.

**Finding kinds:**

| Kind                               | Severity       | Record type | Condition                                                                                                                             |
| ---------------------------------- | -------------- | ----------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `orphaned_outbox`                  | `inconsistent` | outbox      | Non-terminal outbox item whose `event_id` is absent from supplied `known_event_ids`.                                                  |
| `orphaned_parent_receipt`          | `inconsistent` | receipt     | Receipt with `parent_receipt_id` that does not exist in the receipt set.                                                              |
| `cross_plan_parent`                | `inconsistent` | receipt     | Receipt whose parent belongs to a different `delivery_plan_id`.                                                                       |
| `cross_event_parent`               | `inconsistent` | receipt     | Receipt whose parent belongs to a different `event_id`.                                                                               |
| `missing_delivery_plan_id`         | `degraded`     | receipt     | Retry-source receipt (`source="retry"`) with empty or `None` `delivery_plan_id`.                                                      |
| `dead_lettered_retryable_mismatch` | `degraded`     | outbox      | `dead_lettered` outbox item whose current receipt is non-terminal (`failed` or `queued`), suggesting the item may still be retryable. |

Findings are sorted deterministically by `(kind, record_id)`.

**`OrphanReport`** aggregate fields:

| Field             | Type             | Semantics                                      |
| ----------------- | ---------------- | ---------------------------------------------- |
| `findings`        | `tuple[OF, …]`   | Individual findings, sorted deterministically. |
| `total_findings`  | `int`            | Total findings.                                |
| `severity_counts` | `dict[str, int]` | Count per severity.                            |
| `worst_severity`  | `str or None`    | Worst severity, or `None` if empty.            |
| `summary`         | `str`            | Human-readable one-line summary.               |

### 21.9 Normative Requirements

1. The `build_convergence_summary()` function MUST be pure: no I/O, no state mutation, no storage access.
2. The `build_orphan_report()` function MUST be pure: no I/O, no state mutation, no storage access.
3. Convergence severity values MUST be exactly `safe`, `degraded`, `inconsistent`. No other values are valid.
4. Orphan finding kinds MUST be exactly the six kinds listed in §21.8.
5. The diagnostics system MUST NOT repair, mutate, or block startup based on convergence findings.
6. The `convergence_summary` field on `EvidenceBundle` MUST be populated from the event's receipts and outbox items during collection.
7. Convergence results MUST be JSON-safe and deterministic for identical inputs.

## 22. Recovery Ownership Evidence

### 22.1 Purpose

Recovery ownership evidence makes startup recovery behavior deterministic, observable, and provably race-safe. It answers: at startup, what work was recovered, who recovered it, and why.

Recovery ownership is an accountability mechanism. It does not introduce fake execution guarantees. Recovery actions document outbox transitions, not delivery confirmations.

### 22.2 Recovery Ownership Statuses

Every outbox item is classified into exactly one recovery ownership status:

| Status                 | Semantics                                                                                                           |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `recoverable`          | Outbox item is non-terminal and not yet claimed for recovery.                                                       |
| `claimed_for_recovery` | Outbox item was moved to `in_progress` with a recovery context (lease set, worker identity assigned).               |
| `reclaimed`            | Outbox item was previously in a resumable state (`pending` or `retry_wait`) and has been reclaimed.                 |
| `abandoned`            | Outbox item was previously `in_progress` but recovery was abandoned (e.g. drain timeout).                           |
| `unrecoverable`        | Outbox item is in a terminal status and does not require recovery.                                                  |
| `skipped`              | Item is retry-eligible (e.g. future next_attempt_at) or in_progress with active lease; deferred, not yet reclaimed. |

### 22.3 Recovery Sources

Every recovery or diagnostic ownership classification carries a `recovery_source` identifying which subsystem reclaimed ownership:

| Source                  | Semantics                                                                                                                                |
| ----------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `startup_recovery`      | Outbox item reclaimed during runtime startup via the `RetryWorker` at boot.                                                              |
| `retry_worker_recovery` | Outbox item reclaimed during steady-state retry polling by the `RetryWorker`.                                                            |
| `snapshot_diagnostics`  | Diagnostic classification from stored outbox/receipt snapshots — no runtime startup occurred, no retry worker performed actual recovery. |
| `replay_execution`      | Reserved for future replay recovery ownership actions. Not currently produced.                                                           |

### 22.3.1 Recovery Evidence Semantic Tiers

Recovery evidence exists at three distinct semantic levels. These MUST NOT be conflated:

1. **Actual startup recovery**: Tied to a runtime startup cycle. Uses a real `recovery_run_id` from `BootSummary`. Produced by the runtime recovery path during boot. This is the only evidence path that reflects genuine startup reclamation.

2. **Runtime evidence-bundle snapshot diagnostics**: Built from a storage snapshot at collection time. Uses a snapshot-scoped `recovery_run_id`. This is a diagnostic reconstruction, not proof that a startup recovery cycle occurred. The snapshot reflects outbox state as observed, not a live recovery transaction.

3. **Per-event recovery diagnostics**: Built from an event-scoped outbox snapshot by the `EvidenceCollector`. Uses `recovery_run_id=None` because the per-event collector has no `BootSummary` access (see § 22.10). This is classification only, not proof of startup recovery.

Evidence collection does not perform actual startup recovery. It produces diagnostic bundle snapshots from stored state, not append-only recovery records.

### 22.4 Startup Reclamation Classification

Outbox items discovered at startup are classified into one of six diagnostic labels:

| Label                   | Condition                                                                  |
| ----------------------- | -------------------------------------------------------------------------- |
| `immediately_claimable` | `status IN (pending, retry_wait)` AND `next_attempt_at IS NULL OR <= now`. |
| `retry_eligible`        | `status == retry_wait` AND `next_attempt_at > now` (not yet due).          |
| `stale`                 | `status == in_progress` with expired lease, or `queued` past grace period. |
| `orphaned`              | Non-terminal AND `event_id` absent from known event catalogue.             |
| `terminal`              | `status IN (sent, dead_lettered, cancelled, abandoned)`.                   |
| `inconsistent`          | Unrecognised status or contradictory fields.                               |

Classification is **read-only**. It does not mutate outbox items, write corrective state, or trigger recovery actions.

### 22.5 Recovery Ownership Action

A `RecoveryOwnershipAction` is a frozen dataclass capturing a single recovery decision:

| Field               | Type          | Semantics                                                                                                                |
| ------------------- | ------------- | ------------------------------------------------------------------------------------------------------------------------ |
| `recovery_run_id`   | `str or None` | UUID binding all actions to a single runtime startup. `None` for per-event diagnostics.                                  |
| `startup_timestamp` | `str or None` | ISO-8601 startup timestamp. `None` when unavailable.                                                                     |
| `outbox_id`         | `str`         | Affected outbox item ID.                                                                                                 |
| `prior_status`      | `str`         | Outbox status at the time recovery analysis began.                                                                       |
| `observed_status`   | `str`         | Observed outbox status at analysis time. In snapshot diagnostics this equals `prior_status`; no storage mutation occurs. |
| `ownership_action`  | `str`         | `RecoveryOwnershipStatus` value.                                                                                         |
| `reason`            | `str`         | Human-readable explanation.                                                                                              |
| `worker_identity`   | `str or None` | Worker identity, if known.                                                                                               |
| `recovery_source`   | `str`         | `RecoverySource` value identifying the subsystem performing recovery/diagnostics.                                        |
| `replay_run_id`     | `str or None` | Durable replay-origin run ID from the outbox generation, orthogonal to `recovery_source`.                                |
| `timestamp`         | `str`         | ISO-8601 when the action was recorded.                                                                                   |
| `delivery_plan_id`  | `str`         | Delivery plan this outbox item targets.                                                                                  |
| `event_id`          | `str`         | Canonical event this outbox item delivers.                                                                               |

### 22.6 Startup Recovery Ledger

The `StartupRecoveryLedger` is a frozen dataclass containing all recovery/diagnostic ownership classifications for a startup cycle. Actions are deterministically ordered by `(outbox_id, timestamp)`. The ledger is JSON-safe and carries `recovery_run_id`, `startup_timestamp`, and `generated_at`. The ledger is built as a bundle snapshot from stored state at construction time, not as an append-only log of live recovery transactions.

### 22.7 Recovery Summary

The `RecoverySummary` aggregates counts from the ledger and validates the consistency invariant:

| Field                 | Type            | Semantics                                                               |
| --------------------- | --------------- | ----------------------------------------------------------------------- |
| `recoverable_items`   | `int`           | Count classified as `recoverable`.                                      |
| `claimed_items`       | `int`           | Count classified as `claimed_for_recovery`.                             |
| `reclaimed_items`     | `int`           | Count classified as `reclaimed`.                                        |
| `skipped_items`       | `int`           | Count intentionally deferred (retry_eligible with future next_attempt). |
| `abandoned_items`     | `int`           | Count classified as `abandoned`.                                        |
| `unrecoverable_items` | `int`           | Count classified as `unrecoverable`.                                    |
| `total_items`         | `int`           | Total items examined. MUST equal sum of all categories.                 |
| `consistency_valid`   | `bool`          | `True` when `total_items == sum(...)`.                                  |
| `by_source`           | `dict[str,int]` | Count per `RecoverySource` value.                                       |
| `recovery_run_id`     | `str or None`   | Recovery run ID scoping this summary.                                   |

### 22.8 Recovery Convergence Findings

Four recovery-specific finding kinds extend the convergence diagnostics system. They are produced by `build_recovery_convergence_findings()` and merged into the `OrphanReport`:

| Finding Kind               | Severity       | Condition                                                                                      |
| -------------------------- | -------------- | ---------------------------------------------------------------------------------------------- |
| `recovered_not_progressed` | `degraded`     | Outbox item was recovered but current receipt hasn't progressed since the previous shutdown.   |
| `repeatedly_reclaimed`     | `degraded`     | Same outbox item appears in multiple recovery ledgers with different `recovery_run_id` values. |
| `reclaimed_then_terminal`  | `inconsistent` | Outbox item is terminal but current receipt is non-terminal.                                   |
| `reclaimed_then_orphaned`  | `inconsistent` | Outbox item was recovered but its `event_id` is absent from the known event catalogue.         |

### 22.9 Normative Requirements

1. The `classify_startup_reclamation()` function MUST be pure: no I/O, no state mutation, no storage access.
2. The `build_startup_recovery_ledger()` function MUST be pure: no I/O, no state mutation, no storage access.
3. The `build_recovery_summary()` function MUST be pure: no I/O, no state mutation, no storage access.
4. Recovery ownership statuses MUST be exactly the six values listed in § 22.2.
5. Recovery sources MUST be exactly the four values listed in § 22.3.
6. Recovery diagnostic classifiers MUST NOT mutate outbox items or receipts.
7. The `StartupRecoveryLedger` is immutable after construction: actions SHALL NOT be removed or modified once the ledger is built.
8. Recovery evidence MUST be JSON-safe and deterministic for identical inputs.
9. Startup recovery SHALL NOT block on recovery diagnostics.
10. Recovery actions SHALL NOT be presented as proof of delivery.

### 22.10 Known Gaps

1. **No live_service or hardware tier validation**: All recovery evidence is synthetic/conformance tier. No real restart cycles with real adapters have been validated.
2. **Per-event collector has no BootSummary access**: The per-event `EvidenceCollector` cannot access `BootSummary.recovery_run_id` or `startup_timestamp`. Recovery evidence from the per-event collector is limited to classification without full startup context. Full startup-scoped recovery evidence is available through the runtime evidence bundle's `recovery` section.
3. **Recovery source inference defaults to snapshot_diagnostics**: Without an explicit `recovery_source` or `startup_timestamp`, the builder infers `snapshot_diagnostics`. Callers that need `retry_worker_recovery` must provide it explicitly via the `recovery_source` parameter. This is correct for diagnostic purposes but requires callers to be aware of the default.
4. **Replay origin is provenance, not recovery ownership**: Named replay origin is durable on admitted outbox generations and is copied to each recovery action as `replay_run_id`. Startup/retry recovery keep their actual `recovery_source`; `recovery_source="replay_execution"` remains reserved for a future subsystem that itself performs replay-specific recovery ownership actions (see § 22.3).

## 23. Lifecycle Delivery Convergence Diagnostics

### 23.1 Purpose

Lifecycle delivery convergence diagnostics detect inconsistencies between outbox item states and delivery receipt states for the same delivery target, retry metadata anomalies, stalled delivery plans, attempt count regressions, and receipt sequence gaps. These checks are finer-grained than the convergence summary (§21), which classifies overall target state. Lifecycle convergence findings pinpoint specific contradictions within and across the two persisted state machines (outbox and receipts).

The lifecycle convergence diagnostics model is **pure** and **read-only**: no storage I/O, no state mutation, no side effects. It does not repair corrupted state, does not block startup, does not change retry scheduling, and does not write corrective state to storage. It does not change worker behavior. Diagnostics observe and report; operators act.

### 23.2 Relationship to Other Convergence Reports

The `EvidenceBundle` carries three distinct convergence/diagnostic surfaces for each event:

| Field                          | Section | Scope                                                                                                   |
| ------------------------------ | ------- | ------------------------------------------------------------------------------------------------------- |
| `convergence_summary`          | §21     | Per-target overall state classification (safe/degraded/inconsistent).                                   |
| `orphan_report`                | §21.8   | Orphaned records, invalid lineage, and recovery convergence findings.                                   |
| `lifecycle_convergence_report` | §23     | Per-target lifecycle detail findings: status mismatches, retry anomalies, sequence gaps, stalled plans. |

The convergence summary answers "is this target healthy?" The orphan report answers "are there broken lineages or recovery anomalies?" The lifecycle convergence report answers "what specific lifecycle contradictions exist within or between the outbox and receipt state machines?"

### 23.3 Deterministic and Read-Only Guarantees

The `build_lifecycle_convergence_findings()` function is deterministic and read-only. It:

1. MUST NOT perform storage I/O or state mutation.
2. MUST NOT change retry scheduling, worker behavior, or delivery state.
3. MUST NOT write to storage under any circumstances.
4. Produces identical output for identical inputs (including the `now_fn` clock).
5. Sorts findings deterministically by `(kind, record_id)`.

### 23.4 Finding Kinds

A conforming implementation detects exactly nine lifecycle finding kinds. No other finding kinds are valid for lifecycle convergence.

| Kind                                  | Severity       | Record type | Condition                                                                                                                                        |
| ------------------------------------- | -------------- | ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `receipt_outbox_mismatch`             | `degraded`     | outbox      | Both receipt and outbox present for a target but their statuses contradict normal flow without being a terminal/non-terminal mismatch (§23.5.C). |
| `terminal_receipt_nonterminal_outbox` | `degraded`     | outbox      | Current receipt is terminal (`sent`, `suppressed`, `dead_lettered`) but the outbox for the same target is still non-terminal.                    |
| `terminal_outbox_nonterminal_receipt` | `inconsistent` | outbox      | Outbox has reached a terminal status but the current receipt for the same target is still non-terminal.                                          |
| `retry_wait_missing_next_retry`       | `inconsistent` | outbox      | Outbox is in `retry_wait` state with missing, empty, or unparsable `next_attempt_at` timestamp.                                                  |
| `next_retry_in_past`                  | `degraded`     | outbox      | Outbox is in `retry_wait` state but `next_attempt_at` is in the past relative to the current time.                                               |
| `retryable_without_retry_metadata`    | `degraded`     | receipt     | Receipt is `failed` and appears retryable (transient failure or matching non-terminal outbox) but is missing retry scheduling metadata.          |
| `stalled_delivery_plan`               | `degraded`     | outbox      | Non-terminal outbox item whose `updated_at` is older than the stall threshold (default 3600 seconds).                                            |
| `attempt_count_regression`            | `inconsistent` | receipt     | Within the same target, a later receipt has a lower `attempt_number` than an earlier receipt.                                                    |
| `receipt_sequence_gap`                | `degraded`     | receipt     | Within the same target, receipt sequences skip by more than 1 when sequences are positive integers.                                              |

### 23.5 Severity Rationale

**`inconsistent`** findings indicate impossible or data-integrity contradictions: a terminal outbox paired with a non-terminal receipt, a `retry_wait` outbox without a valid next retry timestamp, or an attempt count that decreases over time. These cannot arise from normal operation and suggest a bug, crash, or data corruption.

**`degraded`** findings indicate stale, timing-artifact, or progress anomalies: a terminal receipt paired with a non-terminal outbox (the outbox may simply not have caught up), status combinations that contradict normal flow but do not represent impossible states, retry timestamps in the past, missing retry metadata on retryable receipts, stalled delivery plans, or sequence gaps. These may resolve with time or indicate transient issues.

### 23.6 Per-Target Status Mismatch Checks

For each delivery target that has both an outbox item and at least one receipt, the diagnostics perform three ordered checks:

**A. Terminal receipt, non-terminal outbox** (`terminal_receipt_nonterminal_outbox`): The current receipt is terminal (`sent`, `suppressed`, `dead_lettered`) but the outbox status is non-terminal. Severity: `degraded`.

**B. Terminal outbox, non-terminal receipt** (`terminal_outbox_nonterminal_receipt`): The outbox has reached a terminal status but the current receipt is non-terminal. Severity: `inconsistent`. This check is skipped if check A already fired for the same target.

**C. Receipt/outbox status mismatch** (`receipt_outbox_mismatch`): Both receipt and outbox are present, their statuses contradict normal delivery flow, and the contradiction is not covered by checks A or B. Examples: both terminal but with different statuses, or both non-terminal in an abnormal combination. Severity: `degraded`. This check is skipped if either A or B fired for the same target.

Normal non-terminal combos that do not trigger finding C include: `(retry_wait, failed)`, `(retry_wait, queued)`, `(queued, queued)`, `(pending, queued)`, `(in_progress, queued)`, `(in_progress, failed)`.

### 23.7 Retry Wait Checks

For every outbox item in `retry_wait` status:

**D. Missing next retry** (`retry_wait_missing_next_retry`): `next_attempt_at` is missing, empty, or unparsable. Severity: `inconsistent`.

**E. Next retry in past** (`next_retry_in_past`): `next_attempt_at` parses successfully but is in the past relative to the provided clock. Severity: `degraded`. This check is skipped when D fires.

### 23.8 Retry Metadata Check

For every receipt with `status == "failed"` that appears retryable (transient failure kind or matching non-terminal outbox):

**F. Retryable without retry metadata** (`retryable_without_retry_metadata`): The receipt is missing `next_retry_at` or retry policy fields (`retry_max_attempts`, `retry_backoff_base`, `retry_max_delay`, `retry_jitter`). Severity: `degraded`.

### 23.9 Stalled Delivery Plan Check

For every non-terminal outbox item with a parseable `updated_at`:

**G. Stalled delivery plan** (`stalled_delivery_plan`): The `updated_at` timestamp is older than `stall_threshold_seconds` (default 3600 seconds, configurable via parameter). Severity: `degraded`.

### 23.10 Attempt Count Regression Check

For each target with two or more receipts, sorted by `(sequence, created_at, receipt_id)`:

**H. Attempt count regression** (`attempt_count_regression`): A later receipt has a lower `attempt_number` than an earlier receipt. Severity: `inconsistent`.

### 23.11 Receipt Sequence Gap Check

For each target with two or more receipts with positive integer sequences, sorted by sequence value:

**I. Receipt sequence gap** (`receipt_sequence_gap`): The sequence value jumps by more than 1 between consecutive receipts. Severity: `degraded`.

### 23.12 Evidence Surfaces

**Core evidence surface**: `EvidenceBundle.lifecycle_convergence_report` (see §16.2). This field is populated by the `EvidenceCollector` during per-event bundle assembly. It is `None` when no lifecycle convergence data is available.

**Runtime storage section**: The storage section of the runtime evidence bundle (collected via `medre evidence` or `medre inspect event --evidence`) includes `lifecycle_convergence_report` within its data payload. This is populated by `_collect_storage_data_from_backend()` from the same `build_lifecycle_convergence_findings()` function.

**JSON schema**: The `lifecycle_convergence_report` field is defined in `evidence-bundle.schema.json` as `LifecycleConvergenceReport`, containing `findings`, `total_findings`, `severity_counts`, and `worst_severity`. Each finding follows the `LifecycleConvergenceFinding` schema with `kind`, `severity`, `record_id`, `record_type`, `details`, and `extra`.

### 23.13 Report Structure

The `lifecycle_convergence_report` dict has the following shape:

| Field             | Type             | Semantics                                                                                                 |
| ----------------- | ---------------- | --------------------------------------------------------------------------------------------------------- |
| `findings`        | `list[dict]`     | Individual findings, sorted by `(kind, record_id)`.                                                       |
| `total_findings`  | `int`            | Total number of findings.                                                                                 |
| `severity_counts` | `dict[str, int]` | Count per severity (`safe`, `degraded`, `inconsistent`). Always includes `safe: 0` for structural parity. |
| `worst_severity`  | `str or None`    | Worst severity among findings, or `None` if empty.                                                        |

### 23.14 Normative Requirements

1. The `build_lifecycle_convergence_findings()` function MUST be pure: no I/O, no state mutation, no storage access, no side effects.
2. Lifecycle convergence finding kinds MUST be exactly the nine kinds listed in §23.4.
3. The diagnostics system MUST NOT repair, mutate, or block startup based on lifecycle convergence findings.
4. The diagnostics system MUST NOT change retry scheduling, worker behavior, or delivery state.
5. The `lifecycle_convergence_report` field on `EvidenceBundle` MUST be populated from the event's receipts and outbox items during collection.
6. Lifecycle convergence results MUST be JSON-safe and deterministic for identical inputs and clock values.
7. Findings MUST be sorted deterministically by `(kind, record_id)`.
8. The `severity_counts` dict MUST always include `safe`, `degraded`, and `inconsistent` keys for structural parity with `ConvergenceSummary.severity_counts`.

### 23.15 Known Gaps

1. **No live_service or hardware tier validation**: All lifecycle convergence diagnostics are synthetic/conformance tier. No real restart cycles or real adapter state have been validated.
2. **Stall threshold is fixed at collection time**: The `stall_threshold_seconds` parameter defaults to 3600 seconds. Per-adapter or per-route stall thresholds are not supported.
3. **No cross-event correlation**: Lifecycle convergence findings are scoped to a single event when an `event_id` is provided, or to the global dataset when not. Cross-event patterns (e.g., systematic attempt count regression across many events) are not detected.
4. **Sequence gap detection limited to positive integers**: Receipts with `sequence == 0` or negative sequence values are excluded from sequence gap detection.

## 24. Delayed Native-Ref Visibility Limitations

### 24.1 Purpose

This section documents the survivability and visibility characteristics of transport-native identifiers ("native refs") across the four adapter families. Native refs are the protocol-level message identifiers returned by each transport after a send operation. They are the strongest available correlation handle between MEDRE delivery records and the external transport, but their availability depends on timing, persistence, and adapter behavior that is not fully under MEDRE's control.

### 24.2 Native-Ref Characteristics by Transport

| Transport      | Native ref                                           | When available                                                                                                     | Persistence dependency                                                                                                           |
| -------------- | ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------- |
| Matrix         | Homeserver-assigned `event_id` (e.g. `$xxx:server`)  | Returned synchronously in the nio send response                                                                    | Persisted with the immediate `sent` hand-off receipt                                                                             |
| Meshtastic     | Packet ID assigned by the local radio node           | Returned after deferred queue admission when RF send completes                                                     | Carried by `DeferredHandoffCompleted` and persisted atomically with deferred finalization                                        |
| MeshCore       | Native message ID from the mesh protocol             | Returned by the synchronous adapter hand-off when the underlying MeshCore send exposes one                         | Persisted with the immediate `sent/local_transport` hand-off receipt                                                             |
| LXMF/Reticulum | LXMF message hash / Reticulum destination identifier | Available when the message is signed and handed to the local LXMRouter; later transport state remains asynchronous | Message hash is persisted with the immediate `sent/local_queue` hand-off; later states are append-only post-handoff observations |

### 24.3 Scenarios Where Native Refs May Be Unavailable or Lost

Native refs are not guaranteed to be present on every delivery receipt. The following conditions can cause a native ref to be absent from persisted evidence:

1. **Deferred feedback race.** Meshtastic admits work locally before RF send. If evidence is collected before `DeferredHandoffCompleted` arrives, no packet ID is available yet and the durable attempt may still be represented by a `queued` receipt.

2. **Adapter queue not drained.** When Meshtastic's outbound queue has pending items at evidence-collection time, native refs for those items have not been produced by the transport. This is normal queue behavior (§ 15) and does not by itself indicate a failed delivery.

3. **Storage write failure.** If a native ref is obtained from a transport but the subsequent atomic or immediate persistence step fails due to a database error, disk-full condition, or constraint violation, the external transport fact may not survive process exit.

4. **Adapter or runtime crash before persistence.** If the process crashes between obtaining a native ref and committing its receipt/native-ref evidence, that correlation handle can be lost. MEDRE does not maintain a separate write-ahead log for native refs outside delivery evidence persistence.

5. **Deferred completion or transport observation never arrives.** A deferred transport can disconnect or fail before it reports completion, and a transport such as LXMF may never emit a later state update. MEDRE does not invent a native ref or transport state that was never observed. For deferred delivery the outbox can therefore remain queued until normal recovery/retry policy acts; for an already-completed hand-off, absence of a later transport observation does not reopen the terminal outbox state.

### 24.4 Operator Guidance

When a native ref is absent from persisted evidence, operators should:

- Inspect persisted receipts and outbox items for the delivery target. A `queued` receipt without a subsequent `sent` receipt indicates the native ref was never produced by the transport, not that delivery failed.
- Inspect `native_message_refs` storage directly if available, as native refs may have been persisted independently of the receipt chain.
- Treat missing native refs as **correlation gaps**, not as evidence of delivery success or failure. Absence of a native ref means the delivery outcome cannot be correlated to the transport's own records; it does not mean the message was or was not delivered.
- Use `outbox_id` correlation (§ 15.2) to link queued and sent receipts when native refs are unavailable. `delivery_plan_id` is a validation field only (see § 15.2).

## Current health after native recovery

The [live health schema](../schemas/live-health.schema.json) describes current
health observations. `health.live_health` MAY be populated by completed native health notifications
or an explicit manual refresh. Its `source` MUST distinguish `manual` from
`adapter_notification`. The `poll_count` remains the number of completed manual
poll cycles; native notifications MUST NOT increment it. Per-adapter observation
timestamps MUST retain the freshness of each adapter's actual observation.
Refresh event details MUST describe the retained observations after freshness
comparison; a superseded probe error MUST NOT label a recovered adapter failed.

Startup outcomes and `startup.startup_health` remain historical. Live recovery
MUST clear degraded current health when the adapter reports a confirmed usable
connection. Native health reports MUST NOT create receipts, grant native calls
or modify the authority of uncertain deliveries.

## Current delivery recovery guidance

`medre recover --event` and the evidence incident summary MUST derive
`delivery_actions` from the same `DeliveryAuthorityResolver` snapshots. Each
entry follows the [recovery action schema](../schemas/recovery-action.schema.json)
and identifies the event, plan, adapter, channel, route, effective attempt,
current outbox and its committed receipt. A generation admitted before its first
receipt MUST remain visible; an older receipt MUST NOT decide its remedy.

Pending, active, queued and scheduled-retry work MUST retain its existing owner.
Abandoned work MUST require native inspection rather than recommend a resend.
A committed handoff MUST NOT be described as recipient delivery. Missing retry
deadlines and unknown mutable states MUST require operator investigation.

The persisted `sent` outbox state MUST produce a completed action even when no
receipt is available; `completed` is the **guidance disposition**, not a stored
outbox status. The standalone recovery-action schema and the embedded evidence
schema MUST describe the same action shape, including JSON arrays for commands.
The runbook and evidence summary MUST share command aggregation and provide
read-only inspection when no actionable targets remain or no targets exist.

Guidance commands MUST be read-only inspection or dry-run replay previews.
Previews MUST select the failed adapter and its route when known. These filters
do not isolate channels; the report MUST state that limitation for channel
recovery. Operators MUST inspect all preview destinations before choosing a
side-effecting replay. Guidance itself MUST NOT reserve, cancel, replay, mutate
storage, or authorize an uncertain native operation.

Generated command arguments MUST preserve opaque identifiers and paths through
shell quoting and CLI option parsing. Failure classification remains based on
persisted failure kinds; error wording MUST NOT become retry authority.

## Exact-destination recovery inspection (read-only candidate)

`medre recover --event EVENT --storage-path PATH --exact-plan-id PLAN
--exact-adapter ADAPTER --exact-channel CHANNEL` (or `--exact-no-channel`)
MUST select exactly one full persisted `(event, plan, adapter, channel)`
identity, including the explicit no-channel case. Absent or ambiguous
identities MUST be refused; a channel filter MUST NOT silently widen to an
adapter or route. The result includes the observed outbox/receipt authority,
effective attempt generation and a deterministic observation fingerprint.

This command MUST remain read-only. The fingerprint is **not** an execution
permission, compare-and-swap token, or immutable route-plan fingerprint. It
MUST NOT be passed to the existing broad BEST_EFFORT replay as proof of safe
selection. A separate transactional generation/plan check is required before
any future exact-target write path can exist. Other event siblings MUST NOT
appear in the exact preview's action recommendations. Both top-level and
per-action command lists MUST be empty in exact mode.

The JSON result MUST conform to `exact-recovery-preview.schema.json`; the
selected action retains the shared recovery-action schema with empty commands.

Invalid exact-selector arguments MUST retain configuration exit status `2`.
An absent exact destination MUST return not-found exit status `5`. Only typed
exact-preview refusals may be classified this way; unrelated storage or data
errors MUST retain their original failure authority.

A separate [storage cancellation authority](operator-exact-resolution.md) binds
operator decisions to unreserved obligations. Its write contract does not turn
the diagnostic fingerprint into authorization and does not expose a CLI action.
The typed [exact-target recovery observation contract](exact-target-recovery.md)
freezes the selection key, the closed category vocabulary and the raw
generation semantics shared by every exact-target observation surface; it
remains an observation with no execution authority.

## Offline support-bundle schema discovery

The offline operator support bundle MUST report schema metadata from the source
tree when available, then from installed `medre/_schemas` package resources.
Its `schema_source` MUST distinguish `source-tree`, `package-data`, and
`not-packaged`. A missing example-config validator script MUST NOT imply that
packaged schema resources are absent. Missing or malformed schema entries MUST
retain the existing four-key failure shape without starting adapter SDKs.

### Process heartbeat

An explicitly requested runtime status file is a derived observation only.
It MUST contain only lifecycle, aggregate retained-health and startup-route
facts, not native identifiers, event content, configuration, or credentials.
The heartbeat timestamp MUST NOT be interpreted as a health sample timestamp.
Publication MUST NOT initiate transport operations or authorize delivery.
Consumers MUST treat stale or unsupported documents as unavailable.
Publication replaces the document atomically. On Windows a reader that
holds the document open prevents its replacement; such a publication MUST
retain the last good document and log once, and the publication after the
reader closes the document MUST succeed. Consumers MUST open, read, and
close the document rather than hold it open across publications.

The [runtime-status schema](../schemas/runtime-status.schema.json) defines the
additive observation document. Startup health has no retained observation
timestamp; the heartbeat MUST NOT initiate sampling to populate it. Known
startup route counts remain available during stopping and terminal phases.
The registered count is available as soon as route registration completes.
The blocked count requires a startup readiness result.

### Status-file probe consumers

`medre probe` is the reference read-only consumer of a runtime status file.
It MUST remain stdlib-only: evaluating a status file MUST NOT import adapter
providers, SDKs, configuration loading, secrets, or storage, and MUST NOT
open, poll, or write anything other than the selected status file and the
read-only kernel process metadata the lifetime fence requires
(`/proc/1/stat`, `/proc/<pid>/stat`, and the `/proc/uptime` clock fallback).
Consumers MUST open, read, and close the status file in one bounded step.

The evaluator MUST reject, fail-closed, and treat as unavailable:

1. Missing, symlinked, non-regular, oversized, unreadable, or malformed
   (non-UTF-8, non-JSON, duplicate object members, NaN/Infinity) documents.
2. Documents whose `schema` is not exactly `medre.runtime-status.v1`, whose
   key set differs from the frozen schema, or whose values violate any frozen
   schema invariant, including the `health_scope` conditional rules.
3. Documents where `startup_routes_blocked` exceeds
   `startup_routes_registered`. The frozen schema validates each count
   independently and accepts such a document; this relationship is an
   additional consumer check, not a schema invariant.
4. Heartbeats older than the consumer's freshness budget or dated more than a
   small tolerated skew ahead of the local clock.
5. Observations that predate the current container's PID 1 start time or the
   heartbeat `process_id`'s current kernel process start time when `/proc`
   exposes them, and heartbeat process IDs that no longer exist on POSIX
   hosts. When the kernel hides a process's metadata, a signal-0 existence
   check decides liveness with an unknown start time, and the corresponding
   start-time comparison is skipped. When neither `/proc` nor the signal-0
   check can answer the existence question on a POSIX host, the evaluator
   MUST fail closed with an unavailable process check instead of treating
   the heartbeat as if the fence passed; unsupported platforms have no
   process fence and skip it. On Linux containers with `/proc`, this
   fence prevents a restarted container from qualifying on its predecessor's
   surviving status file even when the directory persists across container
   restarts.

Probe modes MUST measure distinct operator signals and MUST NOT be merged:

- **Liveness** measures process progress: a fresh heartbeat in the `running`
  or `stopping` phase. It MUST NOT fail on `runtime_health` values, blocked
  startup routes, or unavailable route counts, so an upstream outage or
  degraded adapter never triggers a restart loop.
- **Startup** waits for a fresh `running` heartbeat with at least one started
  adapter. A progressing `starting` heartbeat is diagnostic evidence during
  the bounded startup interval, not success.
- **Readiness** confirms a usable running bridge: the liveness-eligible
  `running` phase plus at least one started adapter, non-`failed` runtime
  health, and startup route counts that are known and show routes registered
  with none blocked. Unknown route counts, zero registered routes, any
  blocked routes, or unavailable runtime health fail readiness while
  liveness stays green. An operator opt-in MAY additionally require
  `runtime_health == "healthy"` and/or retained adapter health observed
  within its own freshness limit; retained-health freshness applies only to
  the `retained` scope and its observations MUST also satisfy the
  process-lifetime fence.

The startup route counts are startup-derived expanded-route counts. They
describe registration-time eligibility, not current per-route delivery
health; readiness MUST present them with that scope.

`medre run` and `medre probe` MAY select the status file through the
`MEDRE_STATUS_FILE` environment variable when `--status-file` is omitted;
an explicit `--status-file` value always wins. The variable selects an
output or observation path only: it is discovery, not a config-field
override, and MUST NOT alter parsed configuration values. Empty or
whitespace-only values select nothing.
