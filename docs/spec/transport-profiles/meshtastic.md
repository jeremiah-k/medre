# Meshtastic Transport Profile

## Purpose and Role

The Meshtastic adapter is a **transport adapter** (`AdapterRole.TRANSPORT`) that connects to a Meshtastic radio node via TCP, serial, BLE, WebSocket, or a test fake. It bridges inbound radio packets into the MEDRE canonical event stream and enqueues outbound rendered payloads for paced delivery through an internal outbound queue.

The adapter delegates raw transport lifecycle to `MeshtasticSession`. The session owns the SDK client; the adapter owns semantic conversion (classification, codec decode, event publishing, queue management).

**Platform identifier:** `meshtastic`

---

## Configuration Fields

| Field                               | Type                                               | Default      | Description                                                                               |
| ----------------------------------- | -------------------------------------------------- | ------------ | ----------------------------------------------------------------------------------------- |
| `adapter_id`                        | `str`                                              | _(required)_ | Unique adapter instance identifier                                                        |
| `connection_type`                   | `Literal["fake","tcp","serial","ble","websocket"]` | `"fake"`     | Connection mode                                                                           |
| `host`                              | `str \| None`                                      | `None`       | Hostname/IP for TCP (required when `connection_type="tcp"`)                               |
| `port`                              | `int \| None`                                      | `None`       | Port for TCP (default 4403)                                                               |
| `serial_port`                       | `str \| None`                                      | `None`       | Serial device path (required when `connection_type="serial"`)                             |
| `ble_address`                       | `str \| None`                                      | `None`       | BLE MAC address (required when `connection_type="ble"`)                                   |
| `websocket_url`                     | `str \| None`                                      | `None`       | WebSocket endpoint URL (`ws://` or `wss://`; required when `connection_type="websocket"`) |
| `websocket_ca`                      | `str \| None`                                      | `None`       | Optional custom CA bundle path for `wss://` WebSocket connections                         |
| `origin_label`                      | `str`                                              | `""`         | Platform-neutral operator-defined source label for relay prefixes                         |
| `default_channel`                   | `int`                                              | `0`          | Default radio channel index for outbound                                                  |
| `channel_mapping`                   | `dict[int, str]`                                   | `{}`         | Display-label map (NOT a relay allowlist)                                                 |
| `message_delay_seconds`             | `float`                                            | `2.2`        | Minimum seconds between outbound messages                                                 |
| `startup_backlog_suppress_seconds`  | `float`                                            | `5.0`        | Stale `rxTime` tolerance behind each connection watermark                                 |
| `startup_packet_drain_seconds`      | `float`                                            | `15.0`       | Initial-connect relay packet drain; `0` also disables the reconnect bootstrap window      |
| `sync_timeout_ms`                   | `int`                                              | `30000`      | Initial wait budget and SDK phase timeout in milliseconds                                 |
| `relay_prefix`                      | `str \| None`                                      | `None`       | Automatic attribution; `""` disables or supply a template                                 |
| `max_text_bytes`                    | `int`                                              | `227`        | UTF-8 byte budget for final radio text                                                    |
| `queue_send_max_attempts`           | `int`                                              | `3`          | Max send attempts per queued item                                                         |
| `queue_max_size`                    | `int`                                              | `1024`       | Hard adapter-local outbound queue capacity                                                |
| `queue_warning_threshold_pct`       | `float`                                            | `75.0`       | Advisory queue-pressure threshold                                                         |
| `queue_critical_threshold_pct`      | `float`                                            | `90.0`       | Health-degrading queue-pressure threshold                                                 |
| `reconnect_backoff_initial_seconds` | `float`                                            | `10.0`       | Initial session-level reconnect delay                                                     |
| `reconnect_backoff_max_seconds`     | `float`                                            | `300.0`      | Maximum session-level reconnect delay                                                     |
| `tcp_liveness_interval_seconds`     | `float`                                            | `60.0`       | TCP round-trip probe interval; `0` disables                                               |
| `tcp_liveness_timeout_seconds`      | `float`                                            | `30.0`       | TCP round-trip probe timeout                                                              |
| `outbound_mode`                     | `Literal["enabled","listen_only"]`                 | `"enabled"`  | `"listen_only"` suppresses all radio sends                                                |

### Firmware pacing

The default outbound interval is 2.2 seconds. Current Meshtastic firmware rejects
phone-originated text sends less than two seconds apart with RATE_LIMIT_EXCEEDED;
the default leaves a scheduling margin. Operators MAY override the interval for
a separately qualified firmware or test setup. A local SDK handoff receipt MUST
NOT be interpreted as independent RF reception.

---

## Capabilities

Machine-readable capability declaration: [`meshtastic-capabilities.json`](meshtastic-capabilities.json)

> Capability levels map to the CapabilityLevel type alias (adapter-runtime.md §6.2):
> `"native"` = `TRUE`, `"fallback"` = degraded inline text, and
> `"unsupported"` = `FALSE`.

| Capability        | Value                      |
| ----------------- | -------------------------- |
| text              | `True`                     |
| threads           | `"fallback"`               |
| replies           | `"native"`                 |
| reactions         | `"native"`                 |
| edits             | `"unsupported"`            |
| deletes           | `"unsupported"`            |
| attachments       | `False`                    |
| metadata_fields   | `True`                     |
| store_and_forward | `False`                    |
| direct_messages   | `False`                    |
| channels          | `True`                     |
| mesh_routing      | `True`                     |
| max_text_bytes    | Configurable (default 227) |

---

## Relay Attribution Prefix

The Meshtastic renderer prepends a human-readable relay attribution prefix to
outbound radio text when `relay_prefix` is enabled on the target
adapter's `MeshtasticConfig`. The prefix is applied for plain text messages
and replies, and uses the same sender labels for descriptive reactions. It
MUST NOT remove spaces from sender labels based on event kind. Structured native
reactions (`emoji=1`) MUST NOT receive an added text prefix.

**Configuration:** `relay_prefix` (`str | None`, default `None`). An omitted or
null value selects the composed `[{origin_code}] {sender5}/{origin_label}: `
prefix for foreign origins, `[{origin_code}] {sender5}: ` without a resolved
label, and the generic `{sender_short}: ` template for the same transport and
unknown origins. Explicit `""` disables prefixing.
Constrained-display labels `sender`, `sender_short`, and `origin_label`
accept `{nameN}` truncation by Unicode code points for N >= 1; undeclared
variables and zero suffixes are rejected in configuration.

**Template syntax:** `{placeholder}` variables resolved by the shared core
formatter (`format_relay_prefix`) against `RelayAttribution` extracted from
the source event. `{origin_label}` is resolved through a precedence chain:
route-level `source_origin_label` (or `dest_origin_label` for reverse legs)
from the matched route's expansion context takes priority, followed by the
supplied presentation snapshot label and the source adapter's `origin_label`
config. An explicit empty route or snapshot label overrides lower tiers;
when no source provides a label, the variable resolves to empty string.
Event envelope identifiers remain authoritative.

### Supported Template Variables

The shared prefix formatter (`format_relay_prefix` in
`src/medre/core/rendering/attribution.py`) defines all available template
variables available to adapter renderers.

**Canonical fields** (from `RelayAttribution`):

| Variable                          | Source                                                         |
| --------------------------------- | -------------------------------------------------------------- |
| `{source_adapter_id}`             | Adapter instance ID                                            |
| `{source_platform}`               | Platform name (`matrix`, `meshtastic`, etc.)                   |
| `{source_transport}`              | Transport identifier                                           |
| `{source_sender_id}`              | Native sender ID (MXID, node ID, pubkey, hash)                 |
| `{source_sender_label}`           | Primary human-readable sender label                            |
| `{source_sender_short_label}`     | Abbreviated sender label                                       |
| `{source_sender_label_raw}`       | Raw sender label, falling back to the primary label            |
| `{source_sender_short_label_raw}` | Raw short label, falling back to the abbreviated label         |
| `{source_sender_verification}`    | Sender verification status, defaulting to `unknown`            |
| `{source_sender_handle}`          | Sender handle or address                                       |
| `{source_room_or_channel}`        | Room or channel ID from source                                 |
| `{source_origin_label}`           | Source adapter origin label (from source-attribution registry) |
| `{source_native_message_id}`      | Native message ID from source                                  |
| `{source_native_channel_id}`      | Native channel ID from source                                  |
| `{route_id}`                      | Route identifier                                               |

**Preferred aliases** (short names for common use in templates):

| Alias                   | Canonical field                 |
| ----------------------- | ------------------------------- |
| `{sender}`              | `source_sender_label`           |
| `{sender_short}`        | `source_sender_short_label`     |
| `{sender_id}`           | `source_sender_id`              |
| `{sender_handle}`       | `source_sender_handle`          |
| `{sender_raw}`          | `source_sender_label_raw`       |
| `{sender_short_raw}`    | `source_sender_short_label_raw` |
| `{sender_verification}` | `source_sender_verification`    |
| `{platform}`            | `source_platform`               |
| `{route_id}`            | `route_id`                      |
| `{channel}`             | `source_room_or_channel`        |
| `{origin_label}`        | `source_origin_label`           |

#### Derived variables

| Variable           | Source                                                      |
| ------------------ | ----------------------------------------------------------- |
| `{origin_code}`    | Two-letter source transport code, empty for unknown origins |
| `{sender_compact}` | First five code points of the raw sender label              |

### Formatting Rules

- **None/missing values** format as empty strings. The literal text
  `"None"` is never rendered.
- **Unknown placeholders** (not in the tables above) are left unchanged in
  the diagnostic formatter result and recorded in `unknown_variables` with
  `formatting_error` set. Configuration validation and rendering reject them.
- **Deterministic:** Same inputs always produce the same output.
- **Never raises:** All internal errors are captured in `formatting_error`.

### Truncation

The prefix is prepended **before** UTF-8 byte-budget truncation
(`max_text_bytes`, default 227). The rendered prefix counts toward the byte
budget. Multi-byte UTF-8 codepoints are never split. Operators should
consider prefix length when setting `max_text_bytes` — long prefixes reduce
space for message content.

### Metadata Keys

When a prefix is rendered, the following diagnostic keys are set on the
`RenderingResult.metadata` (normalized keys, consistent across all renderers):

| Key                              | Value                                                              |
| -------------------------------- | ------------------------------------------------------------------ |
| `relay_prefix_template`          | The raw template string from adapter config                        |
| `relay_prefix_rendered`          | The fully resolved prefix after variable substitution              |
| `relay_prefix_variables_used`    | Variables that were resolved from event context                    |
| `relay_prefix_missing_variables` | Variables whose source values were `None`, absent, or empty string |
| `relay_prefix_unknown_variables` | Placeholders not recognized by the formatter                       |
| `relay_prefix_formatting_error`  | Non-`None` when a formatting exception occurred                    |

### Matrix-Bound Prefix

When the Meshtastic adapter is the **source** of a relay to a Matrix target,
the Matrix renderer resolves the prefix template. The preferred path is
`MatrixConfig.relay_prefix` (target-local, default `None`). When omitted or
`None`, the Matrix renderer supplies automatic sender attribution; an explicit
`""` disables the prefix. Matrix prefix is target-local only — there is no
`matrix_relay_prefix` on MeshtasticConfig.

For cross-platform prefix templates, operators SHOULD prefer `{origin_label}`
— the MEDRE-generic source label populated on all adapter configs. `{origin_label}` is resolved
through a precedence chain: route-level `source_origin_label` (or
`dest_origin_label` for reverse legs), then the supplied presentation snapshot,
then the source adapter's configured `origin_label`. An explicit empty label
at either earlier tier suppresses the configured fallback.

The same shared variable table applies. The Matrix renderer has no
constrained radio byte budget — prefix length is unconstrained in the
renderer, though Matrix homeservers impose their own event size limits.

### Attribution Caveat

The prefix is human-readable attribution only. It does not constitute
delivery evidence. The MEDRE metadata namespace remains the authoritative
source for machine-readable provenance. Local queue acceptance does not
confirm Meshtastic RF transmission.

---

## Sender Identity Projection

The Meshtastic adapter projects Meshtastic-native sender identity into
the generic `RelayAttribution` sender fields (see
[Routing and Delivery §17.5.9](../routing-delivery.md#1759-generic-sender-identity-semantics)).
Projection is owned by `project_meshtastic_attribution`; core rendering
consumes only the generic fields.

At ingress, each packet carries a numeric `from` node identifier
(`fromId`) and a `channel` index. Text packets carry no packet-level
name field; sender names live in the SDK node database, populated by
`NODEINFO_APP` packets.

### Node-Database Enrichment

The enrichment pipeline runs end-to-end at ingress, reading only in-memory SDK
state (no network call):

1. `adapter._enrich_with_node_info(packet)` calls
   `session.get_node_info(from_id)`, which reads the SDK client's `nodes` dict.
2. `codec.decode(packet, node_info=...)` stores the resulting identity and packet
   descriptors inside `metadata.native.data["meshtastic"]` with
   `schema_version=1`.

The canonical native object contains packet identity, channel/port information,
node labels, reply/reaction descriptors, JSON-safe packet/decoded snapshots, and
the classifier result. Flat and dotted Meshtastic keys are not alternate
canonical representations.

### Platform Detection

`_attribution_dispatch.detect_source_platform` recognizes any positively
versioned `native.meshtastic` object. Current field projection remains strict to
the schema version implemented by `meshtastic_namespace`. An explicit
`platform_hint` or adapter-ID heuristic still takes precedence over native-shape
detection.

### Projection Rules

| Generic field               | Source                                                                  |
| --------------------------- | ----------------------------------------------------------------------- |
| `source_sender_id`          | `native.meshtastic.from_id`, else canonical `source_transport_id`       |
| `source_sender_label`       | `longname`, then `shortname`, then `source_sender_id`                   |
| `source_sender_short_label` | `shortname`, then compact(`longname`), then compact(`source_sender_id`) |
| `source_sender_handle`      | Not produced                                                            |

"Compact" means removing spaces from the selected string. Node-database names
win when available because they are the only human-readable Meshtastic labels
stored in the current native object.

### Enrichment Best-Effort

Sender labels are populated from the local SDK node database. When a node
is unknown to the local database (no `NODEINFO_APP` exchange observed),
only the numeric node ID is available and the label fields fall back to
that ID. Node-database contents are populated by the SDK and may be
incomplete.

Identity labels may appear in rendered messages and renderer-local
metadata; enrichment is observational and is not delivery evidence.
Diagnostics expose no secrets and no raw protobuf or SDK objects. See
[Routing and Delivery §17.5.10](../routing-delivery.md#17510-identity-enrichment-diagnostics-and-privacy)
for the cross-transport policy.

---

The packet classifier (`MeshtasticPacketClassifier`) applies a 10-step conservative policy:

| Priority | Condition                             | Action       | Reason                                    |
| -------- | ------------------------------------- | ------------ | ----------------------------------------- |
| 1        | Encrypted packet                      | **drop**     | `"encrypted packet"`                      |
| 2        | Malformed / no decoded payload        | **drop**     | `"malformed or missing decoded payload"`  |
| 3        | Detection sensor portnum              | **deferred** | `"detection sensor packets are deferred"` |
| 4        | ACK / admin                           | **ignore**   | `"ack/admin/system message"`              |
| 5        | Unknown / custom portnum              | **deferred** | `"unknown or custom portnum"`             |
| 6        | Telemetry / position / nodeinfo       | **ignore**   | `"non-chat message type"`                 |
| 7        | Direct message (non-broadcast `toId`) | **ignore**   | `"direct message to specific node"`       |
| 8        | Plugin-only portnum                   | **deferred** | `"plugin_only packets are deferred"`      |
| 9        | Empty text body                       | **ignore**   | `"empty text"`                            |
| 10       | Valid text message                    | **relay**    | `"text message"`                          |

Relayed packets are decoded by `MeshtasticCodec` into:

- **`MESSAGE_CREATED`** — regular text messages and replies (`replyId` without `emoji`).
- **`MESSAGE_REACTED`** — reaction messages (`replyId` with `emoji == 1`).

---

## Supported Outbound Event Kinds

The Meshtastic renderer (`MeshtasticRenderer`) produces:

- **Plain text** — body text with configurable `relay_prefix` (see §Relay Attribution Prefix), UTF-8 byte-budget truncation.
- **Native reply** — `reply_id` (int) set from relation's Meshtastic native ref; plain text body.
- **Native reaction** — `reply_id` + `emoji=1` for Meshtastic-originated tapbacks; text is the emoji key.
- **Cross-platform descriptive reaction** — MMRelay-style text `"reacted {emoji} to \"{text}\""` with `reply_id` but NO `emoji=1`.
- **UTF-8 truncation** — Applied after all rendering; multi-byte codepoints never split.

---

## Canonical Native Metadata

Inbound Meshtastic events persist one versioned object at
`metadata.native.data["meshtastic"]`. The normative machine contract is
[`meshtastic-native-metadata.schema.json`](https://github.com/jeremiah-k/medre-adapter-meshtastic/blob/main/docs/schemas/meshtastic-native-metadata.schema.json),
and the representative payload is
[`meshtastic-native-metadata-example.json`](https://github.com/jeremiah-k/medre-adapter-meshtastic/blob/main/docs/schemas/examples/meshtastic-native-metadata-example.json).
The codec builder in `medre.adapters.meshtastic.event_shape` is the source
implementation authority.

## Native Reference Format

- **Inbound native ref:** `NativeRef(adapter=<id>, native_channel_id=<str(channel)>, native_message_id=<str(packet_id)>)`
- **Synchronous hand-off:** `AdapterHandoffResult(disposition="deferred", confirmation_level="local_queue")`; no native message ID is claimed before RF send.
- **Outbound native ref (sent):** `_process_queue` emits `DeferredHandoffCompleted` when `send_one()` returns; its hand-off fact carries any real SDK packet ID, and core persists the native ref atomically with deferred finalization.

---

## Delivery Semantics

**Local acceptance:** `deliver()` enqueues the payload into `MeshtasticOutboundQueue` and returns `AdapterHandoffResult(disposition="deferred")`. This confirms local queue acceptance only — it does NOT imply RF transmission.

**Actual send:** A background `_process_queue` task drains the queue at `message_delay_seconds` pace via `session.send()`. The session sends via the SDK (`sendText` or structured `_sendPacket`) with bounded retry (3 attempts, linear backoff 0.1 s × attempt).

**Queue semantics:**

- Bounded queue (`queue_max_size`, default 1024); rejects with `MeshtasticSendError(transient=True)` when full.
- Queue pressure is classified before rejection: `warning` at `queue_warning_threshold_pct`, `critical` at `queue_critical_threshold_pct`, and `full` at capacity. Warning is advisory; critical/full pressure degrades adapter health until the queue drains below the threshold.
- Queue diagnostics retain peak depth and current pressure without exposing payload content.
- Transient send failures: item is **front-requeued** up to `queue_send_max_attempts`; then reported as terminal (`exhausted`) as `DeferredHandoffFailed` through `report_delivery_feedback`.
- Permanent failures: reported as terminal (`permanent_failed`) immediately as `DeferredHandoffFailed` through `report_delivery_feedback`.
- `asyncio.CancelledError` during send: in-flight item stored for cancellation reporting; remaining queue items reported as `abandoned`.
- Adapter stop: when an in-flight cancelled item exists (evidence the drain task was actively processing), remaining queued items are drained and reported as `abandoned`. When no in-flight item exists, remaining items are left in the in-memory queue to survive across the stop boundary for the next `start()` cycle.
- Terminal outcomes produce durable receipts and outbox transitions; there is no silent drop.
- `listen_only` mode: `deliver()` raises `AdapterPermanentError` before enqueue.

**Correlation:** Each queued item carries an internal `outbox_id` and `attempt_number` from the pipeline. These are stored in queue item metadata (never in the wire payload sent to the radio). When the delayed callback arrives, these keys enable exact outbox-level correlation with stale-callback protection.

**Startup packet drain:** The session arms a content-independent monotonic
window immediately before enabling receive callbacks for the first connected
client of each adapter start. A degraded startup does not spend this window
while the connection is pending; failed initial callback setup arms a fresh
window on retry. During `startup_packet_drain_seconds` (float, default 15.0;
`0` disables), relay-classified packets reaching the started adapter are dropped
before `rxTime` evaluation, decode, staging or publication. A real message
arriving during this interval is also lost; there is no replay or retry of
these drained packets. This is a heuristic, not proof that the node's FROMRADIO
queue is empty. BLE, serial and TCP connections can deliver queued mesh packets
without `rxTime` or with an unsynchronized clock. Non-relay classification,
node information and native routing correlation are not gated by the drain.
Packets delivered before the adapter has started are still rejected by its
lifecycle guard and are not counted as drain drops.

Each drain drop logs at DEBUG. The first subsequent relay-classified packet
at or after expiry closes the window and emits one INFO summary with the
recorded dropped count. A transparent reconnect retires any remaining initial
drain without re-arming it; an idle, stopped or replaced connection need not
emit a completion summary.
The `packet relayed` classification log occurs only after the ingress gates;
it is not confirmation of admission or remote delivery. Classifier action
counts still include suppressed packets. The startup counters reset on adapter
restart and remain cumulative across initial connection recovery attempts.

**Startup backlog suppression:** The separate `rxTime` gate drops packets whose
valid timestamp predates the receive-ready watermark of the packet's own
connection generation minus `startup_backlog_suppress_seconds`
(default 5.0; `0` disables). For this adapter, `adapter_start_epoch` records
the initial receive-ready connection rather than the return of degraded
`start()`; it is unset while the first native attempt is pending and remains
the fallback baseline for generations without a recorded watermark (fake mode,
direct test injection, or pruned history). Every receive-ready installation —
the first connection and every transparent reconnect alike — records a fresh
watermark before the installed client can subscribe or dispatch a packet, so
queue backlog drained by a reconnected radio is judged against that reconnect
instead of the original startup. The cutoff persists for the generation;
expiry of the reconnect bootstrap does not weaken this filter. A timestamp
exactly at the cutoff is eligible. Future timestamps are never suppressed: an
ahead-of-host radio clock reads as skew, not stale backlog, so queue backlog
on a sufficiently ahead-skewed radio is indistinguishable from live traffic
by `rxTime`. A radio clock trailing the host by more than the tolerance can
suppress genuinely fresh packets; the tolerance doubles as the skew
allowance, and the same failure class exists at the initial connection.

**Reconnect receive bootstrap window:** Every activation after successful
initial setup arms a fixed five-second monotonic window scoped to its
connection generation. Failed initial subscription retries still arm the
initial drain, not the reconnect window. A failed activation may leave a
watermark for a retired generation; it is not evidence of a live connection.
While the window is open, relay-classified packets on that generation without a usable `rxTime` are dropped: they cannot prove they
are not pre-reconnect queue backlog. Packets with a usable `rxTime` are never
dropped by this window — the `rxTime` gate owns their decision — so a
reconnect never spends a blind content-independent drain on live packets,
even if reconnect completes before the initial drain's deadline. All packets
remain subject to ordinary admission and connection-generation ownership.
The first packet of the owning generation that reaches this gate at or after
expiry emits one INFO completion line with the window's drop count; idle or
replaced generations need not emit this summary. Afterwards missing and
malformed timestamps relay as before, because their age cannot be judged. Repeated reconnects record fresh watermarks and arm
fresh windows per generation, bounding unprovable-case loss per episode.
The window shares the startup drain's operator opt-out:
`startup_packet_drain_seconds: 0` disables both connect-window drop
families, and no additional configuration key exists.

---

## Session Lifecycle

1. **Disconnected** — Initial state; `_client=None`.
2. **Connecting** — `session.start()` constructs the SDK client off-loop and
   waits at most sync_timeout_ms (default 30000) for the initial attempt.
   The same positive integer supplies SDK phase timeouts. A connected client
   subscribes to the `meshtastic.receive` pubsub callback.
3. **Connected** — Client created and subscribed; inbound packets flow via
   `_on_receive` → `_on_packet`. When the SDK exposes `isConnected.is_set()`, that
   live SDK state is authoritative for the session's `connected` property.
4. **Supervising (TCP only)** — after startup, a background task periodically issues a bounded local-device metadata request through mtjk. The probe uses mtjk's `Node._send_admin` seam rather than raw `MeshInterface.sendData`, preserving mtjk ownership of admin-channel selection, PKI encryption, session-passkey attachment, and response matching. Cached node state and `isConnected` alone are not accepted as proof that a half-open TCP path is alive. Probe callbacks are connection-generation guarded, and timed-out mtjk response handlers are retired explicitly.
5. **Reconnecting** — `notify_connection_lost()` triggers exponential backoff using `reconnect_backoff_initial_seconds` and `reconnect_backoff_max_seconds` with ±25 % jitter bounded by the configured initial delay and cap. Defaults are 10 seconds initially and 300 seconds at the cap. MEDRE recreates the complete mtjk client until recovery succeeds or adapter shutdown begins; there is no finite session-level attempt ceiling. This policy sits above mtjk's own low-level transport recovery rather than replacing it. A health check that observes `isConnected` cleared enters the same boundary as a backup for a missed pubsub disconnect callback.
6. **Stopped** — `stop()` sets `_stop_requested`, cancels liveness and reconnect tasks, unsubscribes pubsub, then closes the client. Idempotent.

**Offline startup:** Initial transport failure or expiry of the async wait MUST
leave the adapter started and degraded with recovery active, preserving routes
while other adapters proceed. Expiry MUST retain the same pending constructor;
it MUST NOT launch a competing connection. Once that attempt fails, capped
lifetime retries apply. Configuration and dependency failures remain startup
failures. Live health MUST reflect disconnection and later recovery without a
runtime restart.

Cancellation and shutdown MUST dispose late or completed-but-unadopted clients
and retrieve late constructor errors. Python cannot forcibly stop blocking SDK
threads: the async deadline bounds startup waiting, while native phase limits
bound ordinary SDK calls. A dependency ignoring those limits can delay process
teardown. Startup remains sequential, with a budget per Meshtastic instance.
Recovery does not establish RF receipt or exactly-once delivery.

**Callback ownership:** Meshtastic pubsub callbacks identify the interface that emitted
the event. A packet or disconnect callback from an interface replaced by reconnect is
stale and is ignored. Interface validation and generation capture are serialized with
client replacement; callback dispatch runs outside that lock. The adapter MUST carry
the validated session and generation through ingress staging and revalidate both before
publication. Disconnect-reconnect work MUST likewise revalidate its captured generation
when the event-loop task begins. An already retired interface cannot update packet
timestamps or authorize new ingress or reconnect work. This fence does not revoke
admission already underway before retirement.

**Thread bridging:** `_on_packet` is called from the Meshtastic SDK reader thread. The
adapter uses `asyncio.run_coroutine_threadsafe` to bridge onto the event loop; futures
are tracked and cancelled on stop. Connection-loss callbacks use
`loop.call_soon_threadsafe` and carry the connection generation before creating reconnect
tasks.

---

## Diagnostics Keys

`adapter.diagnostics()` returns (no secrets, no raw protobuf):

| Key                                     | Type            | Description                                     |
| --------------------------------------- | --------------- | ----------------------------------------------- |
| `adapter_id`                            | `str`           | Adapter identifier                              |
| `started`                               | `bool`          | Adapter started flag                            |
| `connection_type`                       | `str`           | Config connection mode                          |
| `queue_pending`                         | `int`           | Items in outbound queue                         |
| `queue_total_sent`                      | `int`           | Successfully sent items                         |
| `queue_total_failed`                    | `int`           | Terminal failures                               |
| `queue_total_enqueued`                  | `int`           | Total enqueue successes                         |
| `queue_total_dequeued`                  | `int`           | Total dequeue operations                        |
| `queue_total_rejected`                  | `int`           | Enqueue rejections (full queue)                 |
| `queue_total_requeued`                  | `int`           | Transient-failure front-requeues                |
| `queue_total_exhausted`                 | `int`           | Items dropped after max attempts                |
| `queue_total_permanent_failed`          | `int`           | Items dropped for permanent errors              |
| `queue_utilization_pct`                 | `float`         | Queue fullness percentage                       |
| `queue_pressure_state`                  | `str`           | `normal`/`warning`/`critical`/`full`            |
| `queue_warning_threshold_pct`           | `float`         | Advisory pressure threshold                     |
| `queue_critical_threshold_pct`          | `float`         | Health-degrading pressure threshold             |
| `queue_peak_depth`                      | `int`           | Maximum observed pending depth                  |
| `drain_task_running`                    | `bool`          | Background drain task alive                     |
| `classifier_packets_seen`               | `int`           | Total classified                                |
| `classifier_packets_relayed`            | `int`           | Relay action count                              |
| `classifier_packets_ignored`            | `int`           | Ignore action count                             |
| `classifier_packets_dropped`            | `int`           | Drop action count                               |
| `classifier_packets_deferred`           | `int`           | Deferred action count                           |
| `classifier_packets_encrypted_dropped`  | `int`           | Encrypted drop sub-counter                      |
| `classifier_packets_dm_ignored`         | `int`           | DM ignore sub-counter                           |
| `classifier_packets_empty_text_ignored` | `int`           | Empty text sub-counter                          |
| `inbound_published`                     | `int`           | Events published inbound                        |
| `startup_backlog_packets_seen`          | `int`           | Relay packets evaluated by the `rxTime` gate    |
| `startup_backlog_packets_suppressed`    | `int`           | Stale backlog suppressions                      |
| `startup_backlog_suppress_seconds`      | `float`         | Configured stale timestamp tolerance            |
| `adapter_start_epoch`                   | `float \| None` | First receive-ready wall-clock baseline         |
| `startup_packet_drain_seconds`          | `float`         | Configured initial monotonic window             |
| `startup_drain_packets_dropped`         | `int`           | Relay packets dropped by the initial drain      |
| `receive_ready_generation`              | `int \| None`   | Latest recorded activation watermark generation |
| `reconnect_backlog_packets_dropped`     | `int`           | Age-unprovable drops in reconnect windows       |
| `reconnect_receive_bootstrap_seconds`   | `float`         | Fixed reconnect bootstrap window length         |
| `outbound_mode`                         | `str`           | Current outbound mode                           |
| `outbound_gate_suppressed`              | `int`           | Listen-only suppressions                        |
| `session.connected`                     | `bool`          | Session connected                               |
| `session.reconnecting`                  | `bool`          | Reconnect in progress                           |
| `session.reconnect_attempts`            | `int`           | Consecutive reconnect attempts                  |
| `session.reconnect_total_attempts`      | `int`           | Lifetime reconnect attempts this start          |
| `session.liveness_enabled`              | `bool`          | Active TCP round-trip supervision               |
| `session.liveness_probe_successes`      | `int`           | Successful TCP probes                           |
| `session.liveness_probe_failures`       | `int`           | Failed TCP probes                               |
| `session.liveness_consecutive_failures` | `int`           | Current consecutive probe failures              |
| `session.last_liveness_probe_time`      | `float?`        | Last probe monotonic timestamp                  |
| `session.last_liveness_success_time`    | `float?`        | Last successful probe timestamp                 |
| `session.last_liveness_error`           | `str?`          | Last probe failure text                         |
| `session.transient_delivery_failures`   | `int`           | Transient send errors                           |
| `session.permanent_delivery_failures`   | `int`           | Permanent send errors                           |
| `session.stale_receive_callbacks`       | `int`           | Packets ignored from old interfaces             |
| `session.stale_disconnect_callbacks`    | `int`           | Disconnects ignored from old interfaces         |

---

## Relation Degradation Behavior

Meshtastic is a transport adapter with selective native relation support. The Meshtastic renderer handles all rendering within its native format.

| Relation type | Capability level | Strategy        | Rendering path                                                                                 |
| ------------- | ---------------- | --------------- | ---------------------------------------------------------------------------------------------- |
| Replies       | `"native"`       | `direct`        | `reply_id` (int) set from relation's Meshtastic native ref; plain text body                    |
| Reactions     | `"native"`       | `direct`        | `reply_id` + `emoji=1` for Meshtastic-originated tapbacks; descriptive text for cross-platform |
| Edits         | `"unsupported"`  | `skip`          | No delivery. Edit events targeting this adapter are suppressed.                                |
| Deletes       | `"unsupported"`  | `skip`          | No delivery. Delete events targeting this adapter are suppressed.                              |
| Threads       | `"fallback"`     | `fallback_text` | Deterministic inline thread context; native thread emission is not advertised.                 |

Meshtastic declares `threads="fallback"`; unsupported relation types remain
planning-time skips. Thread relations therefore select `fallback_text` in normal
live planning.

When `fallback_text` is supplied for a relation, the Meshtastic renderer produces its
native payload format with the relation context embedded as inline text. This is a
renderer contract, not a test-only quirk; any code path that populates
`fallback_text` on a routed relation triggers the same inline-text rendering path.

**Thread capability:** Meshtastic has no native thread primitive; thread relations are
deterministically degraded to inline fallback text.

**Cross-platform reaction note:** When a reaction originates from a non-Meshtastic source, the Meshtastic renderer produces a descriptive text reaction (`"reacted {emoji} to \"{text}\""`) with `reply_id` but without `emoji=1`. This is still a native Meshtastic payload, not a fallback text payload. The renderer operates within its native format.

**Payload requirement:** The Meshtastic renderer produces Meshtastic-native payloads (text body with optional `reply_id`/`emoji` fields, truncated to `max_text_bytes`). The adapter enqueues these payloads via `MeshtasticOutboundQueue` without modification.

---

## Known Limitations

- **No delivery confirmation.** Meshtastic `sendText` returns a packet object but does not guarantee the recipient received it. There is no ACK-based confirmation in the current implementation.
- **Duplicate-send risk from queue retry.** Transient failures are retried; if the first attempt actually transmitted but the ACK was lost, the message will be sent again.
- **No DM support.** `direct_messages=False`; inbound DMs are ignored by the classifier.
- **No edits, deletes, or attachments.** Declared unsupported in capabilities.
- **Structured send uses internal `_sendPacket`.** Relies on protobuf `MeshPacket` construction and the `_sendPacket` SDK method, which is not part of the public API and may break across SDK versions.
- **Channel mapping is display-only.** `channel_mapping` is NOT a relay allowlist; the classifier does not gate on channel membership.
- **Node info enrichment is best-effort.** Sender labels (`source_sender_label`, `source_sender_short_label`) are populated from the SDK `nodes` dict. When node info is missing, the label fields fall back to the numeric node ID (`source_sender_id`); see §Sender Identity Projection for the fallback chain.

---

## Duplicate-Send Risk Level

**High.** Queue-based retry with front-requeue can produce duplicates when the first attempt succeeded at the radio level but the response was lost. The SDK does not provide idempotent send IDs. The paced queue (`message_delay_seconds`) does not deduplicate. Consumers must be tolerant of duplicates.

---

## Validation Status

- Config validation enforces: non-empty `adapter_id`, valid `connection_type`, connection-type-specific required fields, non-negative `max_text_bytes` (int, not bool), positive queue capacity/retry limits, ordered queue pressure thresholds, positive/capped reconnect delays, valid TCP liveness interval/timeout, non-negative finite numeric `startup_packet_drain_seconds` (bool rejected), and valid `outbound_mode`.
- Classifier tests cover all 10 policy branches.
- Codec tests cover text, reply, and reaction decode.
- Renderer tests cover prefix, reply, native/cross-platform reaction, UTF-8 truncation.
- Queue tests cover enqueue/dequeue, front-requeue, bounded capacity rejection, exhaustion.

---

## Reference Libraries

| Library               | Purpose                                                                                                                              | Optional                                                                                       |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------- |
| `meshtastic` / `mtjk` | Meshtastic Python SDK (TCP, serial, BLE, and WebSocket interfaces; WebSocket is lazily imported and requires client-library support) | Yes (`medre-adapter-meshtastic`; the WebSocket transport ships with the `mtjk` client library) |
| `pubsub` (pypubsub)   | Meshtastic SDK callback subscription                                                                                                 | Yes (via `meshtastic` dependency)                                                              |
| `meshtastic.protobuf` | Protobuf `MeshPacket` / `Data` for structured send                                                                                   | Yes (via `meshtastic` dependency)                                                              |

## Configuration schema selection

The [current adapter configuration schema](../../schemas/current/adapter-config.schema.json)
includes `startup_packet_drain_seconds` as well as the `websocket` connection
type and its `websocket_url` / `websocket_ca` fields. The frozen top-level 0.1.0
schema remains the released baseline and does not accept those fields. These
optional configuration additions change no canonical envelope or native metadata
shape. When `connection_type="websocket"` is selected, the adapter lazily
imports the WebSocket interface and treats an installed client library without
WebSocket transport support as a broken installation, raising an actionable
error that directs an upgrade or reinstall of the client library.

## Contract floor

Meshtastic contract-floor requirements apply to every MEDRE deployment that
runs the Meshtastic adapter.

### Native admission

- Ingress accepts only relay-classified broadcast text: the 10-step
  classifier drops encrypted and malformed packets and ignores ACK/admin,
  telemetry/position/nodeinfo, direct messages addressed to a specific node,
  plugin-only and unknown portnums, and empty bodies. Radio channel labels
  (`channel_mapping`) are display metadata, NOT an admission allowlist, and
  the classifier MUST NOT gate on them.
- Node identity is the numeric `from`/`fromId`; sender labels read from the
  local SDK node database are best-effort, observational enrichment and MUST
  NOT be treated as trusted identity or delivery authority.
- Admission revalidates the captured session and connection generation
  before publication; a packet from a retired interface MUST NOT update
  timestamps or authorize ingress, and a publication failure leaves the
  packet unadmitted rather than silently dropped.

### Startup suppression

- The initial connect arms a content-independent monotonic drain
  (`startup_packet_drain_seconds`, default 15; `0` also disables the
  reconnect window) that drops relay-classified packets before `rxTime`
  evaluation, decode, staging, or publication. A real message arriving in
  that window is lost, and there is no replay or retry of drained packets.
- The `rxTime` gate drops packets whose valid timestamp predates the
  receive-ready watermark of the packet's own connection generation minus
  `startup_backlog_suppress_seconds` (default 5; `0` disables). A timestamp
  exactly at the cutoff is eligible; future timestamps are never suppressed,
  so an ahead-of-host radio clock reads as skew, not stale backlog, and a
  trailing clock beyond the tolerance can suppress genuinely fresh packets.
- Every receive-ready activation — initial connection and every transparent
  reconnect — records a fresh watermark and arms a fixed five-second window
  that drops only relay-classified packets without a usable `rxTime`;
  backlogged radio queue content MUST NOT bypass admission or be replayed
  past these gates.

### Destination and relation identity

- Outbound targets are radio channel indices (`default_channel`); native
  replies set `reply_id` from the relation's Meshtastic native ref, native
  reactions set `reply_id` with `emoji=1`, and cross-platform reactions
  render descriptive text with `reply_id` without `emoji=1`. Thread
  relations degrade deterministically to inline fallback text, and edits and
  deletes are unsupported planning-time skips; no relation target MAY be
  reconstructed from message text or node-database labels.
- Inbound native refs carry the channel index and packet ID as strings
  (`NativeRef(adapter, str(channel), str(packet_id))`), and outbound handoff
  claims no native message ID before the RF send: the real SDK packet ID is
  persisted atomically only with deferred finalization.

### Cancellation, retry, and uncertain outcomes

- The outbound queue is bounded (`queue_max_size`, default 1024) and rejects
  when full; transient send failures front-requeue up to
  `queue_send_max_attempts` and then report terminal `exhausted`, permanent
  failures report terminal immediately, and cancellation reports the
  in-flight item and abandons remaining items — there is no silent drop.
- A stop with no in-flight item leaves unclaimed queue items in memory for
  the next start; the paced drain (`message_delay_seconds`, default 2.2,
  above the firmware two-second limit) does not deduplicate, and duplicate
  RF sends remain possible because the SDK provides no idempotent send IDs,
  so consumers MUST tolerate duplicates and no send MAY be blind-replayed
  past its attempt identity.
- `listen_only` mode MUST refuse delivery permanently before enqueue.

### Evidence ceiling

- `deliver()` confirms local queue acceptance only
  (`local_queue`/`deferred`); it is not RF transmission, mesh reception, or
  recipient observation. `send_one()` completion is a local radio handoff
  fact carrying any real SDK packet ID — never independent RF reception.
- Meshtastic provides no ACK-based delivery confirmation in this adapter; no
  delivery, presence, or read claim MAY be made beyond the exercised tier,
  and serial/TCP/WebSocket evidence stays separately labeled from physical
  BLE evidence.
- No hardware qualification claim is made: physical radio behavior remains
  owner-gated evidence distinct from SDK and local-queue facts.
