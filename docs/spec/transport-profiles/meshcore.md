# MeshCore Transport Profile

## Purpose and Role

The MeshCore adapter is a **transport adapter** (`AdapterRole.TRANSPORT`) that connects to a MeshCore node via TCP, serial, BLE, or a test fake. It bridges inbound event payloads into the MEDRE canonical event stream and delivers outbound rendered payloads directly via the session for local acceptance.

The adapter delegates SDK client lifecycle to `MeshCoreSession`. The session owns the `MeshCore` SDK instance; the adapter owns semantic conversion (classification, codec decode, event publishing).

**Platform identifier:** `meshcore`

**Delivery boundary:** Delivery status reflects local acceptance only. Supported channel messages have no qualified recipient-ACK producer; this does not describe every acknowledgment feature of the native protocol.

---

## Configuration Fields

| Field                   | Type                                   | Default      | Description                                                                                                                                                        |
| ----------------------- | -------------------------------------- | ------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `adapter_id`            | `str`                                  | _(required)_ | Unique adapter instance identifier                                                                                                                                 |
| `connection_type`       | `Literal["fake","tcp","serial","ble"]` | `"fake"`     | Connection mode                                                                                                                                                    |
| `host`                  | `str \| None`                          | `None`       | Hostname/IP for TCP (required when `connection_type="tcp"`)                                                                                                        |
| `port`                  | `int \| None`                          | `4000`       | Port for TCP (defaults to 4000 when `connection_type="tcp"`)                                                                                                       |
| `serial_port`           | `str \| None`                          | `None`       | Serial device path (required when `connection_type="serial"`)                                                                                                      |
| `serial_baudrate`       | `int`                                  | `115200`     | Baud rate for serial                                                                                                                                               |
| `ble_address`           | `str \| None`                          | `None`       | BLE MAC address (required when `connection_type="ble"`)                                                                                                            |
| `ble_pin`               | `str \| None`                          | `None`       | Optional BLE pairing PIN (used only for BLE); forwarded to MeshCore.create_ble(pin=...) only when configured; sensitive — never exposed in diagnostics/logs/errors |
| `origin_label`          | `str`                                  | `""`         | Platform-neutral operator-defined source label for relay prefixes                                                                                                  |
| `default_channel`       | `int`                                  | `0`          | Default channel index for outbound                                                                                                                                 |
| `message_delay_seconds` | `float`                                | `0.5`        | Minimum delay between outbound messages                                                                                                                            |
| `identity`              | `str \| None`                          | `None`       | Optional node identity string                                                                                                                                      |
| `pubkey`                | `str \| None`                          | `None`       | Optional public key (hex string)                                                                                                                                   |
| `node_config`           | `dict[str, object]`                    | `{}`         | Opaque node settings; must not contain secret keys                                                                                                                 |
| `max_text_bytes`        | `int`                                  | `160`        | UTF-8 byte budget for rendered radio text                                                                                                                          |
| `relay_prefix`          | `str \| None`                          | null         | Relay prefix template for outbound text (empty = no prefix; see §Relay Attribution Prefix)                                                                         |

---

## Capabilities

Machine-readable capability declaration: [`meshcore-capabilities.json`](meshcore-capabilities.json)

> Capability levels map to the CapabilityLevel type alias (adapter-runtime.md §6.2):
> `"native"` = `TRUE`, `"fallback"` = degraded inline text, and
> `"unsupported"` = `FALSE`.

| Capability        | Value                                      |
| ----------------- | ------------------------------------------ |
| text              | `True`                                     |
| title             | `False`                                    |
| threads           | `"fallback"`                               |
| replies           | `"fallback"`                               |
| reactions         | `"unsupported"`                            |
| edits             | `"unsupported"`                            |
| deletes           | `"unsupported"`                            |
| attachments       | `False`                                    |
| metadata_fields   | `False`                                    |
| store_and_forward | `False`                                    |
| direct_messages   | `False` (outbound; inbound PRIV relayed)   |
| channels          | `True`                                     |
| mesh_routing      | `True`                                     |
| max_text_bytes    | Prefix-aware (127 before device handshake) |

`max_text_bytes` is an operator upper bound (default 160). MeshCore firmware
limits the complete group text to 160 UTF-8 bytes, including its own advertised
name and `": "` prefix. The adapter MUST reserve that space: 127 bytes before the
device name is known, then `min(configured limit, 160 - name bytes - 2)` using
live device information. A later name change MUST update the planning budget.

Rendering MUST truncate at UTF-8 boundaries and record the effective budget and
truncation in delivery evidence. The session MUST reject oversized native sends
permanently before SDK I/O; it MUST NOT let firmware silently clip text or retry
an intrinsically oversized companion frame. `max_text_parts > 1` opts long
ordinary messages into exact numbered packets under the shared
[radio text plan](../radio-text-planning.md); inbound reassembly is not provided.
Native short and clipped messages MUST also use a one-packet durable plan. A
granted packet MUST make at most one SDK command; timeout, disconnect or
cancellation after the grant MUST retain uncertainty instead of resubmitting.
Empty final native text, including a zero-byte effective budget, MUST fail before
dispatch. Direct unbound session calls retain legacy retry behavior outside this
core-delivery guarantee.

---

## Supported Inbound Event Kinds

The packet classifier (`MeshCorePacketClassifier`) applies a structured policy:

| Condition                             | Action       | Category         | Reason                  |
| ------------------------------------- | ------------ | ---------------- | ----------------------- |
| `code` field present                  | **ignore**   | `ack`            | `"ack_packet"`          |
| Non-empty text + `type="PRIV"`        | **relay**    | `direct_message` | `"direct_text_packet"`  |
| Non-empty text + `type="CHAN"`        | **relay**    | `text`           | `"channel_text_packet"` |
| Non-empty text + unknown/missing type | **relay**    | `text`           | `"channel_text_packet"` |
| Empty/whitespace text                 | **ignore**   | (preserved)      | `"empty_text_packet"`   |
| Unrecognised type (not PRIV/CHAN)     | **deferred** | `unknown`        | `"unknown_packet"`      |
| No text, no code                      | **drop**     | `malformed`      | `"malformed_packet"`    |

Relayed packets are decoded by `MeshCoreCodec` into:

- **`MESSAGE_CREATED`** — all text-shaped packets (channel and direct message).

---

## Supported Outbound Event Kinds

The MeshCore renderer (`MeshCoreRenderer`) produces:

- **Plain text** — body text with optional `relay_prefix`, UTF-8 byte-budget truncation.
- **Channel messages** — `channel_index` determines target channel; sends via `session.send_text(channel_index=…)`.
- **Direct messages** — `contact_id` (pubkey prefix) determines recipient; sends via `session.send_text(contact_id=…)`.

No reply or reaction rendering — capabilities declare both as `"unsupported"`.

---

## Relay Attribution Prefix

The target's `relay_prefix` accepts a string or null. Omit it or use null
to compose `[CODE] sender5/origin: ` for known foreign sources. The sender
uses at most five Unicode code points and the slash and label appear only
when the label is usable. Same-transport and unknown sources use the short
sender when available. An empty string disables the prefix.

**Template syntax:** `{placeholder}` variables resolved by the shared core
formatter (`format_checked_relay_prefix`) against `RelayAttribution` extracted from
the source event. Operators SHOULD prefer `{origin_label}` for
cross-platform prefix templates — `origin_label` is the MEDRE-generic source
label. `{origin_label}` uses the expanded route label (`source_origin_label`
or `dest_origin_label` for reverse legs), then a supplied presentation
snapshot label, then the source adapter's configured `origin_label`. An
explicit empty route or snapshot label overrides lower tiers. Event envelope
identifiers remain authoritative. See the
Meshtastic Transport Profile §Relay Attribution Prefix for the authoritative
list of supported template variables.

The prefix counts toward the effective firmware-clamped UTF-8 budget.
A custom template may use a numeric suffix on `sender`, `sender_short`,
and `origin_label` to select the first N Unicode code points (N ≥ 1).
An empty prepared body or a packet budget that leaves no complete body
code point fails before dispatch.

See [relay-prefix metadata](../routing-delivery.md#1756-relay-prefix-metadata-keys)
for the diagnostic fields.

**Attribution caveat:** The prefix is human-readable attribution only. It does not constitute delivery evidence. The MEDRE metadata namespace remains the authoritative source for machine-readable provenance. Local send acceptance does not confirm MeshCore RF delivery.

---

## Sender Identity Projection

The MeshCore adapter projects MeshCore-native sender identity into the
generic `RelayAttribution` sender fields (see
[Routing and Delivery §17.5.9](../routing-delivery.md#1759-generic-sender-identity-semantics)).
Projection is owned by `project_meshcore_attribution`; core rendering
consumes only the generic fields.

At ingress, each event carries a sender public-key prefix (`pubkey_prefix`,
a 6-byte hex truncation of the Ed25519 public key) and a
`sender_timestamp`. MeshCore identity is always pubkey-based; there is no
numeric node ID.

### Contact-Label Enrichment

At ingress the adapter resolves a known contact's advertised name via
`session.resolve_contact_label(pubkey_prefix)`. The lookup uses the SDK's
in-memory contact state, issues no network call, and yields either a text label or
`None`. The codec stores the result as `contact_label` and
`contact_short_label` inside `metadata.native.data["meshcore"]`.

### Projection Rules

| Generic field               | Source                                                            |
| --------------------------- | ----------------------------------------------------------------- |
| `source_sender_id`          | `native.meshcore.pubkey_prefix`, then `native.meshcore.sender_id` |
| `source_sender_label`       | `native.meshcore.contact_label` only                              |
| `source_sender_short_label` | `contact_short_label`, else first token of `contact_label`        |
| `source_sender_handle`      | Not produced                                                      |

The dispatch detector recognizes any positively versioned `native.meshcore`
object; field projection interprets only the current schema version. An opaque
pubkey prefix is never promoted to a human-readable sender label.

### No Topology or Contact Canonical Events

The adapter emits no topology or contact canonical events and models no
contact reachability or RF delivery. Contact enrichment is limited to
the local SDK contact cache; there is no cross-transport
pubkey-to-name resolution.

Identity labels may appear in rendered messages and renderer-local
metadata; enrichment is observational and is not delivery evidence.
Diagnostics expose no secrets (including BLE pairing PINs) and no raw
SDK objects. See
[Routing and Delivery §17.5.10](../routing-delivery.md#17510-identity-enrichment-diagnostics-and-privacy)
for the cross-transport policy.

---

## Canonical Native Metadata

Inbound MeshCore events persist one versioned object at
`metadata.native.data["meshcore"]`. The normative machine contract is
[`meshcore-native-metadata.schema.json`](https://github.com/jeremiah-k/medre-adapter-meshcore/blob/main/docs/schemas/meshcore-native-metadata.schema.json),
and the representative payload is
[`meshcore-native-metadata-example.json`](https://github.com/jeremiah-k/medre-adapter-meshcore/blob/main/docs/schemas/examples/meshcore-native-metadata-example.json).
The codec builder in `medre.adapters.meshcore.event_shape` is the source
implementation authority.

## Native Reference Format

- **Inbound native ref:**
  `NativeRef(adapter=<id>, native_channel_id=<str(channel_idx)>,
native_message_id=<derived identity>)`
  - MeshCore received payloads carry **no native message identifier**. The
    declared pinned SDK exposes only a sender-assigned `sender_timestamp`
    (4-byte LE Unix seconds); the firmware relies on timestamp, text, and
    sender together to make the radio packet hash unique. The timestamp alone
    is not an ID.
  - `native_message_id` is a **MEDRE-derived identity**
    (`medre.adapters.meshcore.identity`): a full SHA-256 hexdigest prefixed
    `mc1-` over the identity-bearing fields — direct/channel flag,
    `pubkey_prefix`, `channel_idx`, `sender_timestamp`, `txt_type`, and `text`.
    Reception-volatile fields (`RSSI`, `SNR`, `recv_time`, `attempt`, `path`)
    are excluded so a genuine retransmission keeps one identity across repeated
    callbacks and process restarts.
  - The digest, scoped by adapter and channel, is the durable ingress
    idempotency key. Distinct same-second messages from one sender are admitted,
    persisted, and delivered independently; adapter-level inbound dedup uses
    the same identity, so both dedup authorities agree.
  - When `sender_timestamp` is absent, MEDRE claims no native identity: no
    native ref is recorded and no dedup key is derived. Such packets are
    admitted on canonical event identity and never collapse into a shared
    placeholder reference.
  - Residual ambiguity (protocol-inherent): two genuinely distinct messages
    with identical sender, channel, timestamp, sub-type, and text are
    indistinguishable on the wire; MEDRE treats the second as a retransmission
    of the first. This is not an exactly-once guarantee.
  - The raw `sender_timestamp` remains recorded in native metadata as
    `packet_id` (the `source_native_message_id` attribution field projects that
    native fact, not the derived digest).
  - `sender_id` is the `pubkey_prefix` (6-byte hex prefix of the sender's
    public key) when the SDK supplies it, including for channel broadcasts; it
    is absent only when the packet does not expose a `pubkey_prefix`.
- **Outbound native ref:** `native_message_id` is extracted from the SDK send
  result when available; `disposition="transport_handoff"` (default), with
  `metadata["meshcore"]["local_acceptance"]=True`.

---

## Delivery Semantics

**Local acceptance:** `deliver()` delegates to `session.send_text()`. The session
sends via the SDK with bounded retry (3 attempts). DM sends MAY use the
`suggested_timeout` value returned by the meshcore_py SDK for the target contact;
this value is in milliseconds from the SDK and is converted to seconds internally,
then clamped. `suggested_timeout` hints are cached per normalized contact. Channel
sends do not use DM `suggested_timeout` hints. The pinned SDK reports
command-response timeout/no-event conditions as `ERROR` events with reasons
`"timeout"` or `"no_event_received"`; MEDRE treats those two reasons as transient
transport uncertainty and keeps them on the bounded retry path. Other explicit SDK
`ERROR` responses remain permanent rejections. Local acceptance does not constitute
RF end-to-end delivery. Success returns a `native_message_id` (if the SDK provides
one). The `AdapterHandoffResult.note` varies by send type: channel sends report `"MeshCore:
channel send local-accepted only (no ACK protocol)"`; DM sends report `"MeshCore:
DM sent with expected_ack captured as native_id; delivery confirmation not tracked"`.

**No end-to-end confirmation.** The current MeshCore SDK does not provide delivery ACKs. The adapter reports `disposition="transport_handoff"` (the default adapter-level value) and carries `metadata["meshcore"]["local_acceptance"]=True` to indicate the message was accepted by the local SDK without network confirmation. Consumers MUST be tolerant of delivery uncertainty.

**Fake mode:** Returns a synthetic `AdapterHandoffResult` in fake mode.

---

## Session Lifecycle

1. **Disconnected** — Initial state; `_meshcore=None`.
2. **Connecting** — `session.start()` calls `_connect_real()` which uses SDK factory
   methods (`MeshCore.create_tcp`, `MeshCore.create_serial`,
   `MeshCore.create_ble`) with SDK auto-reconnect disabled. Each pinned-SDK factory
   performs the transport connect and required `APP_START` handshake before
   returning. MEDRE then subscribes to `CONTACT_MSG_RECV`, `CHANNEL_MSG_RECV`, and
   `DISCONNECTED`, reads the SDK-populated `self_info` into diagnostics
   (`device_name`, `public_key_prefix`, `radio_freq`), and starts auto-message
   fetching best-effort. MEDRE reconnect creates a fresh SDK client through the same
   factory path, so each transport connection receives exactly one SDK-owned
   `APP_START`.
3. **Connected** — Client created, subscribed, appstart succeeded, auto-fetch attempted (best-effort); `_diag.connected=True`. Inbound events flow via `_on_sdk_event` → `_message_callback`.
4. **Reconnecting** — SDK `DISCONNECTED` event triggers bounded exponential backoff (1 s → 2 s → 4 s → … capped at 30 s, ±25 % jitter, max 10 attempts). On success, re-subscribes.
5. **Stopped** — `stop()` sets `_stop_requested` and clears the inbound callback before any await, so no SDK event dispatched during teardown reaches the retired callback; it then stops auto-message-fetching (with bounded timeout), unsubscribes, disconnects the SDK client, and nulls references. Idempotent.

**Callback bridging:** SDK callbacks are async; the session invokes the adapter callback directly and awaits short callbacks inline. Long-running callbacks are scheduled as fire-and-forget tasks.

**Connect-time device-buffer drain:** the pinned SDK's auto-message fetching issues one `get_msg()` while `session.start()` is still awaiting inside adapter `start()`, so a frame buffered on the device can reach the adapter callback before the adapter marks itself started. The adapter buffers such payloads (bounded at 64, snapshotted, order-preserving) and flushes them through the normal inbound path once started; overflow drops are counted, and overflow drops and non-empty lifecycle discards are warned without content. The drained traffic itself forwards without an age filter — radio sender clocks do not establish a reliable cutoff. Callbacks a stopped or superseded session installed never enter a replacement lifecycle's buffer or admission path. A concurrent `start()` without an intervening `stop()` is rejected, and so is a `start()` while an earlier start's session remains installed, such as the partial session a cancelled start retains for rollback, until `stop()` retires it.

---

## Diagnostics Keys

`adapter.diagnostics()` returns (no secrets, no raw SDK objects):

| Key                                     | Type            | Description                                                        |
| --------------------------------------- | --------------- | ------------------------------------------------------------------ |
| `adapter_id`                            | `str`           | Adapter identifier                                                 |
| `started`                               | `bool`          | Adapter started flag                                               |
| `mode`                                  | `str`           | Config connection type                                             |
| `classifier_packets_seen`               | `int`           | Total classified                                                   |
| `classifier_packets_relayed`            | `int`           | Relay action count                                                 |
| `classifier_packets_ignored`            | `int`           | Ignore action count                                                |
| `classifier_packets_dropped`            | `int`           | Drop action count                                                  |
| `classifier_packets_deferred`           | `int`           | Deferred action count                                              |
| `classifier_packets_ack_ignored`        | `int`           | ACK sub-counter                                                    |
| `classifier_packets_empty_text_ignored` | `int`           | Empty text sub-counter                                             |
| `classifier_packets_unknown_deferred`   | `int`           | Unknown packet sub-counter                                         |
| `classifier_packets_dm_relayed`         | `int`           | DM relay sub-counter                                               |
| `classifier_packets_malformed`          | `int`           | Malformed sub-counter                                              |
| `inbound_published`                     | `int`           | Events published inbound                                           |
| `prestart_buffered`                     | `int`           | Payloads buffered while start was in flight                        |
| `prestart_flushed`                      | `int`           | Buffered payloads flushed through normal admission                 |
| `prestart_overflow_dropped`             | `int`           | Payloads refused because the pre-start buffer was at capacity      |
| `session.connected`                     | `bool`          | Session connected                                                  |
| `session.reconnecting`                  | `bool`          | Reconnect in progress                                              |
| `session.reconnect_attempts`            | `int`           | Consecutive reconnect attempts                                     |
| `session.last_error`                    | `str \| None`   | Last error description                                             |
| `session.last_message_time`             | `str \| None`   | ISO 8601 UTC timestamp of last inbound message (default `None`)    |
| `session.mode`                          | `str`           | Config connection type (`"fake"`, `"tcp"`, `"serial"`, or `"ble"`) |
| `session.transient_delivery_failures`   | `int`           | Transient send errors                                              |
| `session.permanent_delivery_failures`   | `int`           | Permanent send errors                                              |
| `session.device_name`                   | `str \| None`   | Device name from appstart (default `None`)                         |
| `session.public_key_prefix`             | `str \| None`   | Public key hex prefix (default `None`)                             |
| `session.radio_freq`                    | `float \| None` | Radio frequency in MHz (default `None`)                            |

---

## Relation Degradation Behavior

| Relation type | Capability level | Strategy        | Rendering path                                                                 |
| ------------- | ---------------- | --------------- | ------------------------------------------------------------------------------ |
| Replies       | `"fallback"`     | `fallback_text` | Deterministic inline reply context; no native reply operation.                 |
| Reactions     | `"unsupported"`  | `skip`          | No delivery. Reaction events targeting this adapter are suppressed.            |
| Edits         | `"unsupported"`  | `skip`          | No delivery. Edit events targeting this adapter are suppressed.                |
| Deletes       | `"unsupported"`  | `skip`          | No delivery. Delete events targeting this adapter are suppressed.              |
| Threads       | `"fallback"`     | `fallback_text` | Deterministic inline thread context; native thread emission is not advertised. |

MeshCore has no verified native relation support. Reactions, edits, and deletes remain unsupported planning-time skips, while
`replies="fallback"` and `threads="fallback"` select deterministic inline context during normal live planning. Plain
message kinds continue to deliver directly.

When `fallback_text` is supplied for a relation, the MeshCore renderer produces its
native payload format with the relation context embedded as inline text. This is a
renderer contract, not a test-only quirk; any code path that populates
`fallback_text` on a routed relation triggers the same inline-text rendering path.

**Thread capability:** MeshCore has no native thread primitive; thread relations
are deterministically degraded to inline fallback text.

**Payload requirement:** The MeshCore renderer produces MeshCore-native payloads (text body, truncated to `max_text_bytes`, with `channel_index` or `contact_id`). The adapter dispatches these payloads via `session.send_text` without modification.

---

## Known Limitations

- **No end-to-end delivery confirmation.** Supported channel sends report `disposition` `"transport_handoff"` (the adapter-level default) while `metadata["meshcore"]["local_acceptance"]` is `True`.
- **No reply or reaction support.** Capabilities declare both as `"unsupported"`. MeshCore has no built-in threading/reply mechanism.
- **Sender identity is a pubkey prefix.** The 6-byte hex prefix is stable per sender but not human-readable. The adapter resolves a human-readable label from the local SDK contact cache when the sender is a known contact (see §Sender Identity Projection); otherwise the label fields are empty and only the opaque prefix is exposed via `{sender_id}`.
- **Duplicate-send risk from retry.** The session retries transient send failures up to 3 times. If the first attempt was received by the remote node but the ACK was lost, the message will be sent again.
- **No outbound DM initiation in capabilities.** `direct_messages=False` means MEDRE does not model outbound DM targeting. Inbound PRIV messages are still relayed.
- **BLE mode is validated against real hardware.** Tested June 2026 with a real MeshCore BLE node on Linux BlueZ. BLE requires pre-pairing and is subject to BlueZ stack limitations.
- **Radio metadata (SNR/RSSI) only in V3 protocol messages.** Not available for all packet types.

---

## Duplicate-Send Risk Level

**Medium.** Session-level retry on transient failures can produce duplicates when the first attempt succeeded at the radio but the response was lost. There is no application-level dedup or idempotent send ID.

---

## Validation Status

- Config validation enforces: non-empty `adapter_id`, valid `connection_type`, connection-type-specific required fields, non-negative `max_text_bytes` (int, not bool), optional `identity`/`pubkey` format, `node_config` secret-key prohibition.
- Classifier tests cover all classification branches (ACK, text, DM, empty, unknown, malformed).
- Codec tests cover text and DM decode.
- Renderer tests cover text rendering and UTF-8 truncation.
- Session tests cover lifecycle, reconnect, send retry, and SDK timeout/no-response classification.
- Deterministic local integration drives the pinned SDK over TCP for APPSTART,
  inbound parsing, malformed-frame resynchronization, outbound send/reconnect,
  cancellation, serialization, and repeated lifecycle.

---

## Reference Libraries

| Library    | Purpose                                                           | Optional                       |
| ---------- | ----------------------------------------------------------------- | ------------------------------ |
| `meshcore` | MeshCore Python SDK (`MeshCore` factory, `EventType`, `commands`) | Yes (`medre-adapter-meshcore`) |

## Contract floor

These requirements apply to every MEDRE deployment of the MeshCore adapter.

### Native admission

The accepted native input is a `CHANNEL_MSG_RECV` (group) or
`CONTACT_MSG_RECV` (direct) payload dict carrying `text`, `type`
(`"CHAN"`/`"PRIV"`), `sender_timestamp`, `txt_type`, `channel_idx` (group) or
`pubkey_prefix`, decoded only when the classifier relays it: ACK packets
(`code` present), empty or whitespace text, unrecognised types, and malformed
packets are ignored, deferred, or dropped and MUST NOT enter the canonical
stream. There is no SDK message identifier: the native identity is the
MEDRE-derived `mc1-` SHA-256 digest over the identity-bearing fields (direct
flag, sender prefix, channel index, `sender_timestamp`, `txt_type`, text),
which deliberately excludes reception-volatile fields (`RSSI`, `SNR`,
`recv_time`, `attempt`, `path`) so a genuine retransmission keeps one
identity. A packet without `sender_timestamp` claims no native identity — no
native ref and no dedup key. The `pubkey_prefix` is a 6-byte hex truncation
and is not globally unique; the raw `sender_timestamp` stays recorded as
`packet_id` metadata, never as an invented message id. Core storage keyed by
the digest, scoped by adapter and channel, is the durable admission boundary.

### Startup suppression

The SDK's connect-time auto-fetch can deliver a device-buffered frame before
the adapter marks itself started; such payloads are held in a bounded (64),
snapshotted, order-preserving pre-start buffer and flushed through the normal
inbound path once started. The drain applies no age filter — radio sender
clocks do not establish a reliable cutoff — and buffered frames MUST NOT
bypass classification, decode, or admission. Overflow drops are counted and
warned without content, and callbacks installed by a stopped or superseded
session MUST NOT enter a replacement lifecycle's buffer or admission path.
The adapter keeps no checkpoint or replay of historical mesh traffic;
backlogged native facts MUST NOT be replayed into the canonical stream.

### Destination and relation identity

Group sends address the exact channel index; direct sends address the
contact's `pubkey_prefix` resolved through the session's local contact state.
A 6-byte prefix MUST NOT be treated as a globally unique identity, and
trusted targets MUST NOT be reconstructed from message text or metadata. The
firmware-embedded `"<name>: "` group prefix is lifted into attribution labels
only; removing a leading automatic address to the local node never infers a
reply relation. Replies and threads are `fallback` inline text; reactions,
edits, and deletes are `unsupported` planning-time skips, so relation-bearing
events beyond that degrade or suppress per capabilities and no native
relation capability is claimed.

### Cancellation, retry, and uncertain outcomes

Under the core-delivery plan a granted packet makes at most one SDK command;
timeout, disconnect, or cancellation after the grant MUST retain uncertainty
instead of resubmitting. Pre-handoff transient failures (SDK `timeout` and
`no_event_received` responses) stay on the bounded retry path (3 attempts);
oversized native sends are rejected permanently before SDK I/O, and an empty
effective budget fails before dispatch. Session-level retry cannot
distinguish a lost response from an undelivered first attempt, so duplicate
radio delivery remains possible and no application-level idempotent send ID
exists. `asyncio.CancelledError` propagates without being swallowed.

### Evidence ceiling

A successful send reports `disposition="transport_handoff"` with
`metadata["meshcore"]["local_acceptance"]=True`: acceptance by the local SDK
only. There is no qualified recipient-ACK producer for channel messages, and
a DM's `expected_ack` is captured as a native id without delivery-confirmation
tracking, so neither channel nor DM results MAY be reported as RF
end-to-end delivery or recipient read state. Radio metadata (`SNR`/`RSSI`)
exists only for V3 protocol messages and is observational, never delivery
evidence. The exercised evidence ceiling is local SDK handoff (with local TCP
integration coverage of the pinned SDK); physical RF propagation and hardware
qualification remain separate and outside any delivery claim.
