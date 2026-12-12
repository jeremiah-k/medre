# External Reference Implementations

This document summarizes external reference implementations that informed
MEDRE's design. It records conceptual patterns worth understanding and
explicit boundaries on what should not be copied.

## MMRelay (meshtastic-matrix-relay)

MMRelay is a Meshtastic-to-Matrix bridge that served as a conceptual reference
for MEDRE's architecture. Last audited 2026-09-21 against MMRelay 1.4.0 (`a81a28ea`).

### What to use conceptually

These patterns from MMRelay informed MEDRE's design:

**Relay architecture.** The basic Matrix-to-Meshtastic bridge pattern:
event arrives on one transport, gets classified, formatted, and sent to
the other transport.

**Message flow and prefix formatting.** MMRelay formats a prefix with sender
display name and mesh name (`{display5}[M]:` using first 5 chars of the
display name). MEDRE's renderers follow a similar conceptual approach but
with different formatting conventions.

**Outbound queue pacing.** MMRelay applies a delay between consecutive sends
to respect radio duty cycle constraints. MEDRE's `MeshtasticOutboundQueue`
uses a deque-based architecture with configurable `message_delay_seconds`
pacing. The concept is shared; the implementation is independent.

**UTF-8 byte truncation.** MMRelay defines `DEFAULT_MESSAGE_TRUNCATE_BYTES = 227`.
After assembling the final radio text, it encodes to UTF-8 bytes, slices to
the byte budget, and decodes back with `errors="ignore"` to avoid splitting
multi-byte codepoints. MEDRE implements this conceptually in the Meshtastic
renderer as `_truncate_utf8_bytes(text, max_bytes)`. The default
`max_text_bytes` in `MeshtasticConfig` is `227`, informed by MMRelay's
constant. The MEDRE implementation is independent code following the same
conceptual approach.

**Auth sidecar credentials.** MMRelay stores Matrix credentials in a JSON file
alongside its YAML config. MEDRE uses environment-variable overrides
(`MEDRE_ADAPTER__<TOKEN>__ACCESS_TOKEN`) and its own credential sidecar
module (`medre.config.adapters.matrix_credentials`).

**Message-map reply/reaction correlation.** MMRelay maintains an in-memory
mapping between Meshtastic packet IDs and Matrix event IDs for cross-transport
reply correlation. MEDRE uses a different architecture: `NativeMessageRef`
storage in SQLite is the authoritative mapping, and the `RelationResolver`
resolves `target_native_ref` to `target_event_id`.

**Startup stale/backlog suppression.** MMRelay drops packets received within
`STARTUP_PACKET_DRAIN_SECS` of first connect and drops packets whose `rxTime`
is older than the relay start time (adjusted for clock skew). MEDRE
implements startup backlog suppression: the Meshtastic adapter delegates
cutoff comparison to the transport-neutral helper
`medre.core.policies.startup_backlog_suppress.should_suppress_startup_backlog`.

**Packet classification.** MMRelay classifies packets into RELAY / PLUGIN_ONLY
/ DROP. MEDRE uses a 4-action model (relay / ignore / drop / deferred).
See the Meshtastic transport profile
([spec/transport-profiles/meshtastic.md](../spec/transport-profiles/meshtastic.md))
for the normative classification contract.

**Matrix stable transaction-id retry.** MMRelay uses `txn_id` on Matrix
`room_send` calls for homeserver deduplication. MEDRE's Matrix adapter uses
a deterministic transaction ID derived from a hash of event and target
metadata, prefixed with `medre_`. Both projects use the same `txn_id`
mechanism independently.

**Matrix connection supervision.** MMRelay 1.4.0 runs
`sync_forever()` under an application-level loop that retries transient
failures until shutdown and configures `max_timeouts=0` so timeout retry is
not hidden inside nio. MEDRE adopts that connection-lifetime behavior while
retaining its durable batch checkpoint, stale-progress
watchdog, and fail-closed single-owner guarantee.

### What not to copy

- Do not copy MMRelay code line-for-line into MEDRE.
- Do not import, vendor, merge, or cherry-pick MMRelay files.
- Do not use MMRelay class/module/type names in MEDRE source.
- Do not treat MMRelay as an authoritative protocol specification. The
  Meshtastic protobuf definitions and firmware are authoritative.
- Do not assume MMRelay behavior is correct; verify against the installed
  `mtjk` package and firmware.

### Packet classification differences

MMRelay classifies each inbound Meshtastic packet into one of three
dispositions. MEDRE uses four actions:

| MMRelay         | MEDRE equivalent  | Key difference                                 |
| --------------- | ----------------- | ---------------------------------------------- |
| `RELAY`         | `relay`           | Same concept                                   |
| `PLUGIN_ONLY`   | `deferred`        | MEDRE has no plugin system yet                 |
| `DROP`          | `drop` / `ignore` | MEDRE splits into malformed (drop) vs valid    |
| (no equivalent) | `ignore`          | Valid packets that don't need relay (ACKs, DM) |

Key design differences:

1. MEDRE has explicit reason strings on every classification.
2. MEDRE tracks per-action and per-reason diagnostic counters.
3. MEDRE uses a frozen `ClassificationResult` dataclass, not dicts.
4. MEDRE's classification policy is a coded decision tree, not a config DSL.
5. MEDRE explicitly handles empty text and malformed packets at the
   classification layer.
6. MEDRE's encrypted packets get `drop` (no decryption infrastructure),
   while MMRelay gives them `PLUGIN_ONLY`.

### Queue semantics differences

MMRelay's outbound queue silently evicts the oldest item when at capacity.
MEDRE's `MeshtasticOutboundQueue` raises `MeshtasticSendError(transient=True)`
instead. This explicit rejection allows the pipeline to classify the failure
as `ADAPTER_TRANSIENT` and retry the delivery.

Queue stats (depth, max size, enqueued, sent, failed, rejected) are visible
in adapter diagnostics. "Queued" does not mean "RF-delivered".

## mindroom-nio

The [Matrix adapter](https://github.com/jeremiah-k/medre-adapter-matrix)
declares the supported mindroom-nio range in its own `pyproject.toml`. For a
specific core revision, look up the Matrix commit in the
[compatibility manifest](../../.github/adapter-compatibility.json) and inspect
that checkout's metadata and the SDK version resolved in the job log.

The adapter now uses `nio.durable.open_durable_sync()`. The SDK owns the
upstream cursor and crypto store. The adapter acknowledges a batch after
MEDRE accepts the records and checkpoints its evidence. The earlier 0.40
Classic Sync audit describes the historical MMRelay comparison.

## LitChat

LitChat is the fork of [BarefootJoey/witchat](https://github.com/BarefootJoey/witchat)
published at [jeremiah-k/witchat](https://github.com/jeremiah-k/witchat), renamed
LitChat, that exposes the headless `--headless-mesh` NDJSON backend the Bitchat
adapter drives. Audited 2026-12-10 against the `litchat-v0.2.0` release; the
adapter's qualification record pins backend revision
[`f96e736`](https://github.com/jeremiah-k/witchat/tree/f96e7366ca0e3d4c94a65e8815796942cf7bacfc).

### What to reuse from LitChat

**Headless backend seam.** LitChat runs as a local subprocess speaking a
newline-delimited JSON contract with documented payload, backlog, in-flight,
and shutdown bounds. The Bitchat adapter treats that contract as the backend
seam and keeps admission, routing, and evidence behavior on the MEDRE side.

**Operator-owned backend binary.** The adapter's `subprocess` connection takes
the executable through `backend_command`, mirroring how MEDRE treats radio
daemons: the operator owns the binary, MEDRE owns contract tests against its
bundled fake backend.

### LitChat boundaries

- Do not vendor LitChat code into MEDRE or import its modules.
- Do not treat LitChat's wire bounds as a general MEDRE transport contract;
  they belong to the Bitchat adapter and its transport profile.
- Do not derive upstream Bitchat protocol behavior from LitChat; the BLE
  protocol and the stock Android app remain the interoperability authority.

## MEDRE canonical design is authoritative

MEDRE's canonical design documents override any behavioral observations
recorded from external references:

- **Canonical events** (`CanonicalEvent`) are MEDRE's internal representation
- **Adapter contracts** (`AdapterContract`, `AdapterCapabilities`) are MEDRE's
  abstraction layer
- **Native refs** (`NativeRef`, `NativeMessageRef`) are MEDRE's correlation
  model
- **Rendering pipeline** is MEDRE's architecture
- **Delivery receipts** and the evidence/receipt model are MEDRE's design
- **Route engine** and route configuration are MEDRE's routing layer
- **Evidence reports** and diagnostics are MEDRE's observability model

## Stale branches are not source material

Stale MEDRE branches (e.g., `mclub/*`, old feature branches) are not source
material for development. They may contain outdated or abandoned code. Only
the current branch state and the MMRelay reference are considered.
