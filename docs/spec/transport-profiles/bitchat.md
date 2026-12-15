# Bitchat Transport Profile

## Role and addressing

The Bitchat adapter bridges plain-text public broadcast messages over the
Bitchat BLE mesh through a headless LitChat backend spawned as a local
subprocess. One adapter instance serves exactly one public mesh room
(default `#mesh`); routes address that channel and nothing else. Backend
selection is explicit. The `fake` connection starts a bundled test backend,
and the `subprocess` connection starts an operator-supplied LitChat binary.
LitChat owns Bluetooth discovery and its node identity. The adapter requires a
backend handshake and reports degraded health if the backend's radio is unavailable.

## Capability contract

The values below bind directly to the [machine-readable capability declaration](bitchat-capabilities.json).

| Capability          | Value           |
| ------------------- | --------------- |
| text                | `True`          |
| title               | `False`         |
| replies             | `"unsupported"` |
| reactions           | `"unsupported"` |
| edits               | `"unsupported"` |
| deletes             | `"unsupported"` |
| attachments         | `False`         |
| metadata_fields     | `False`         |
| store_and_forward   | `False`         |
| direct_messages     | `False`         |
| channels            | `True`          |
| identity_encryption | `False`         |
| presence            | `False`         |
| topic_rooms         | `False`         |
| mesh_routing        | `True`          |
| priority_delivery   | `False`         |
| max_text_bytes      | `32768`         |
| max_text_chars      | `None`          |
| threads             | `"unsupported"` |
| typing              | `False`         |

The [machine-readable declaration](bitchat-capabilities.json) is checked
against the real adapter and SDK-free fake. Plain text on the single public
channel is supported. Replies, reactions, edits, deletes, typing, presence,
direct messages, and store-and-forward are unsupported. The backend's 32 KiB
public-body bound bounds the application text budget; the renderer truncates
within the configured budget before submission.

Attachments are declared `False` for the default instance, and that default
does not change: without file negotiation, the adapter relays public text only. Adapter
releases from 0.3.2 relay public files when the operator starts the backend
with `--headless-public-files` and the negotiated hello frame advertises a
file limit; core's `attachments.enabled` then retains and delivers the
content up to that advertised ceiling. The wire command carries no
author-caption field, so a captioned file requires a caption-capable
destination route. Stock-client file exchange and live Matrix-to-Bitchat
delivery remain pending qualification on the LitChat release.

The renderer composes cross-transport attribution from the shared relay
prefix variables, tagging foreign origins with their two-letter origin code.
Public broadcast carries no recipient acknowledgement, so nothing beyond a
completed local BLE handoff is ever claimed.

## Admission, recovery, and evidence

The adapter suppresses repeated native message keys in a bounded window and
publishes the same keys for core storage deduplication. If the backend
acknowledges queue admission and the terminal result outlives the synchronous
wait, the adapter returns a deferred handoff for the original attempt.
Terminal feedback resolves that attempt without another BLE submission.
When a submitted command has neither queue nor terminal evidence, automatic
replay is refused because the handoff is uncertain.

`identity_encryption` is false. A backend-reported nickname supplies a display
label. Local BLE handoff MUST NOT be promoted into remote recipient delivery
or read confirmation.

## Qualification limits

The core compatibility suite starts the real adapter with its bundled fake
backend. The adapter repository documents its
[tested LitChat revision and Android interoperability](https://github.com/jeremiah-k/medre-adapter-bitchat/blob/2dfd3a359f847f1d03b3c5942daf2c8301f02a2c/docs/BACKEND.md)
at the compatibility manifest pin.
Physical BLE recipient evidence applies to the specific builds and peers observed.

## Contract floor

These requirements apply to every MEDRE deployment of the Bitchat adapter.

### Native admission

The adapter serves exactly one public mesh room (`channel`, default `#mesh`);
every admitted event is a public broadcast on that room. The accepted native
input is a Witchat headless v1 `message` frame with `provenance="live"`,
non-empty UTF-8 text, and a backend stable key
`bitchat.pub.v1:<sender>:<timestamp_ms>:<sha256(body)>` whose sender and
timestamp match the frame. Frames that are malformed, carry an unknown type or
protocol version, report `provenance="gossip"` (not forwarded by default),
repeat the node's own `hello` peer id, carry empty text, or whose key disagrees
with the sender or timestamp MUST be refused or suppressed before decode and
MUST NOT enter the canonical stream. The native identity is the backend's
stable key used verbatim as the `NativeRef` message id and dedup key; the
adapter MUST NOT re-derive or truncate it. Repeated deliveries of the same
stable key are suppressed in a bounded adapter LRU (1024 entries, the backend
keeps 4096 recent keys) as a front line; core storage remains the durable
admission authority keyed by that native ref.

### Startup suppression

Backend startup consists of the `hello` handshake (which binds echo
suppression to the reported peer id) and a `radio_state` observation; neither
carries message history. The adapter keeps no checkpoint or baseline of prior
mesh traffic: message frames are admitted only as they arrive live after the
adapter is started. Historical or backlogged native facts MUST NOT bypass
classification, decode, or admission, and MUST NOT be replayed into the
canonical stream at startup. The pre-start callback capacity bound refuses
overflowing inbound publication without admission (no task, no dedup key), so
a repeated native key stays re-admittable once capacity frees.

### Destination and relation identity

Routes and rendered payloads address only the configured public room; a
payload bound to any other channel MUST be refused. Replies, reactions, edits,
deletes, and threads are `unsupported`: inbound public broadcast carries no
relation structure, the codec emits zero relations, and relation-bearing
events targeting this adapter MUST be suppressed at planning time rather than
degraded. A backend-reported nickname and the wire display name are labels
only; trusted targets MUST NOT be reconstructed from visible text or
metadata, and the single public room is never treated as a per-recipient
address.

### Cancellation, retry, and uncertain outcomes

Delivery waits for one terminal `send_result` within a bounded budget.
`no_link`, `no_radio`, and `overflow` establish that no local handoff
completed and MAY be retried within bounds before handoff. An observed
`queued` admission at budget expiry returns the deferred contract
(`disposition="deferred"`, `confirmation_level="local_queue"`) for the
original attempt; its terminal result resolves that exact attempt through the
delivery-feedback sink without another BLE submission. `partial`,
`uncertain`, or missing admission evidence after submission refuses automatic
replay — the handoff is uncertain and requires inspection, never a blind
resubmission. `too_large` and `invalid` are permanent refusals that never
entered the outbound lane. Attempt provenance and a feedback sink are required
before submission, and task cancellation propagates without being swallowed.

### Evidence ceiling

`sent_local` reports `disposition="transport_handoff"` with
`confirmation_level="local_transport"`: every frame completed a local write or
notify on at least one common link generation. Public broadcast carries no
recipient acknowledgement, so no receipt, delivery-to-peer, or read
confirmation MAY be claimed at any tier. The exercised evidence ceiling is the
completed local BLE (or opt-in file) handoff; radio readiness, backend, and
physical LitChat limits remain separate observations and MUST NOT be promoted
into MEDRE delivery evidence.
