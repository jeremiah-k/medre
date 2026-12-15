# Matrix Transport Profile

## Purpose and Role

The Matrix adapter is a **presentation adapter** (`AdapterRole.PRESENTATION`) that connects to a Matrix homeserver via the `mindroom-nio` async client library. It bridges inbound Matrix room messages into the MEDRE canonical event stream and delivers outbound rendered payloads back to Matrix rooms.

The adapter delegates all client lifecycle (creation, login, sync, teardown) to `MatrixSession`. Semantic conversion (codec decode/encode, event classification) is owned by the adapter itself.

**Platform identifier:** `matrix`

---

## Configuration Fields

| Field                                      | Type                                                   | Default           | Description                                                                                                                                                                                                                                      |
| ------------------------------------------ | ------------------------------------------------------ | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `adapter_id`                               | `str`                                                  | _(required)_      | Unique adapter instance identifier                                                                                                                                                                                                               |
| `homeserver`                               | `str`                                                  | _(required)_      | Matrix homeserver URL (`https://…` or `http://…`)                                                                                                                                                                                                |
| `user_id`                                  | `str`                                                  | _(required)_      | Fully-qualified Matrix user ID (must start with `@`)                                                                                                                                                                                             |
| `device_id`                                | `str \| None`                                          | `None`            | Internal — discovered via `whoami()` when needed                                                                                                                                                                                                 |
| `access_token`                             | `str`                                                  | `""`              | Access token for authentication; sidecar fallback supported                                                                                                                                                                                      |
| `room_allowlist`                           | `set[str] \| None`                                     | `None`            | Optional set of room IDs to accept; `None` = all rooms                                                                                                                                                                                           |
| `trusted_relays`                           | `tuple[str, ...]`                                      | `()`              | Exact peer Matrix user IDs permitted to carry coherent MEDRE envelopes; empty trusts no peer                                                                                                                                                     |
| `metadata_embedding_mode`                  | `str`                                                  | `"safe"`          | How metadata is embedded in messages                                                                                                                                                                                                             |
| `store_path`                               | `str \| None`                                          | `None`            | Internal — derived under `{state}/adapters/{id}/matrix/store`                                                                                                                                                                                    |
| `sync_timeout_ms`                          | `int`                                                  | `30000`           | Long-polling sync timeout in milliseconds                                                                                                                                                                                                        |
| `initial_sync_timeout_seconds`             | `float`                                                | `45.0`            | Startup wait for acknowledged sync after room joins; `0` disables waiting                                                                                                                                                                        |
| `sync_stale_timeout_seconds`               | `float`                                                | `300.0`           | Max durable-sync silence before active loop recycle; `0` disables watchdog                                                                                                                                                                       |
| `startup_backlog_suppress_seconds`         | `float`                                                | `60.0`            | Tolerance before the start baseline; older events never forward on any ingress path; `0` disables                                                                                                                                                |
| `megolm_key_request_rate_limit_per_minute` | `int`                                                  | `30`              | Max missing-room-key to-device attempts per rolling minute                                                                                                                                                                                       |
| `megolm_key_request_max_inflight`          | `int`                                                  | `4`               | Max concurrent detached missing-room-key recovery tasks                                                                                                                                                                                          |
| `encryption_mode`                          | `Literal["plaintext","e2ee_required","e2ee_optional"]` | `"e2ee_required"` | E2EE policy; unencrypted rooms remain operable unless `require_encrypted_rooms` is `True`                                                                                                                                                        |
| `verification_policy`                      | `Literal["permissive","strict"]`                       | `"permissive"`    | Local recipient-device trust gate for encrypted sends; strict requires affirmative nio-store verification                                                                                                                                        |
| `require_encrypted_rooms`                  | `bool`                                                 | `False`           | If `True`, reject plaintext rooms; invalid with `encryption_mode="plaintext"`                                                                                                                                                                    |
| `auto_join_rooms`                          | `tuple[str, ...]`                                      | `()`              | Opaque room IDs (`!localpart:server` or domainless `!opaque_id`) to auto-join on startup and via invite                                                                                                                                          |
| `origin_label`                             | `str`                                                  | `""`              | Platform-neutral operator-defined source label for relay prefixes                                                                                                                                                                                |
| `relay_prefix`                             | `str \| None`                                          | `None`            | Target-local prefix template for Matrix outbound body text (`None` = composed `[{origin_code}] {sender}/{origin_label}: ` or `[{origin_code}] {sender}: ` attribution for foreign origins, `{sender}: ` for the same transport, `""` = disabled) |

---

## Capabilities

Machine-readable capability declaration: [`matrix-capabilities.json`](matrix-capabilities.json)

> Capability levels map to the CapabilityLevel type alias (adapter-runtime.md §6.2):
> `"native"` = `TRUE`, `"fallback"` = degraded inline text, and
> `"unsupported"` = `FALSE`.

| Capability        | Value        |
| ----------------- | ------------ |
| text              | `True`       |
| threads           | `"native"`   |
| replies           | `"native"`   |
| reactions         | `"fallback"` |
| edits             | `"native"`   |
| deletes           | `"native"`   |
| attachments       | `True`       |
| store_and_forward | `False`      |
| direct_messages   | `True`       |
| channels          | `True`       |
| topic_rooms       | `True`       |

`attachments: True` means Matrix participates in the generic durable
attachment relay: inbound media bytes can be retained at admission and
outbound `message.file` events render as native media — both only while
`attachments.enabled` is `true` in the runtime configuration. With the
feature disabled, no bytes are fetched, stored, or transferred, and media
events carry honest unavailable descriptors
([configuration.md §2.6](../configuration.md#26-attachmentconfig),
[event-model.md §5.5](../event-model.md#55-messagefile-attachment-descriptor)).
Native edits remain text-only either way.

### Mutation eligibility (native edits and deletes)

Native `edits` and `deletes` are **mutation** operations: they act on a
previously delivered native event, so delivery requires a destination-scoped
binding proof, not merely the capability claim. Core relation binding computes
a `RelationTargetFact` per delivery target, and the renderer/adapter treat it
as the sole mutation authority:

| Fact status           | Edit/delete behavior                                                               |
| --------------------- | ---------------------------------------------------------------------------------- |
| `bound_owned`         | Delivered natively (`m.replace` edit / `redact_event` redaction).                  |
| `bound`               | Suppressed for mutations (referential relations still render); reason carries why. |
| `unresolved_target`   | Suppressed — the target canonical event is unknown or not stored.                  |
| `out_of_scope`        | Suppressed — target stored but zero native copies in this destination.             |
| `ambiguous`           | Suppressed — multiple distinct native targets match; MEDRE never guesses.          |
| `not_authorized`      | Suppressed — authorship/ownership proof failed (e.g. inbound-only copy).           |
| `binding_unavailable` | Suppressed — storage read failure; always fail closed.                             |

Suppressed mutation deliveries produce lifecycle receipts with
`status="suppressed"` / `failure_kind=CAPABILITY_SUPPRESSED` and a stable
`relation_target_not_bindable:<status>:<reason>` error string. No adapter call,
no fallback ordinary message, and no sent receipt/native ref is produced. Binding
is recomputed from current stored facts on every attempt (including replays),
so a previously-owned target that became ambiguous fails closed on retry.

Unresolved targets therefore degrade **silently-but-evidently** (suppression
with a machine-readable reason), never as fabricated messages or guessed
targets. The renderer additionally fails closed (raises) if a mutation ever
reaches native rendering without a `bound_owned` fact — defense-in-depth
against a missing core gate.

---

## Relay Attribution Prefix

The Matrix renderer prepends a human-readable relay attribution prefix to the
message body when a prefix template is available. The prefix template is
resolved from the target-local configuration:

1. **Target-local:** `MatrixConfig.relay_prefix` (`str | None`, default `None`). An omitted or null value selects the composed prefix — `[{origin_code}] {sender}/{origin_label}: ` when an origin label is available and the origin is foreign, `[{origin_code}] {sender}: ` without a label, and the untagged `{sender}: ` for the same transport and unknown origins. Explicit `""` disables prefixing; a non-empty string is a custom template applied to all Matrix outbound renders. This is the target-local prefix — it lives on the adapter that owns the rendering, not on the source adapter.

**Template syntax:** `{placeholder}` variables resolved by the shared core
formatter (`format_relay_prefix`) against `RelayAttribution` extracted from
the source event. Operators SHOULD prefer `{origin_label}` in cross-platform
prefix templates — `origin_label` is the MEDRE-generic source label available
on all adapter configs. See the Meshtastic Transport Profile
§Relay Attribution Prefix for the authoritative list of supported template
variables and formatting rules.

**Renderer lookup:** `{origin_label}` is resolved through a precedence chain:
route-level `source_origin_label` (or `dest_origin_label` for reverse legs)
from the matched route's expansion context takes priority, followed by the
supplied attribution snapshot and the source adapter's configured `origin_label`.
Explicit empty labels MUST suppress lower-precedence values. If all three
sources omit a label, the variable resolves to empty string.

**Application points:**

1. Direct and fallback text bodies, including native replies and threads.
2. Described reaction emote bodies and media captions.
3. Native edit replacement bodies, with one attribution in each visible form.

**When no prefix is found** (`MatrixConfig.relay_prefix` is empty), no prefix
is prepended.

**Text budgets:** When a `RenderingContext` character or UTF-8 byte budget is
active, the complete attributed body MUST fit it. Ordinary text, threads,
described reactions and captions MAY be truncated with rendering evidence.
Native edits MUST fit both the replacement and its `* ` fallback body and MUST
be rejected rather than clipped. Homeserver event-size limits remain separate.

**Metadata keys** (when prefix is configured):

| Key                              | Value                                  |
| -------------------------------- | -------------------------------------- |
| `relay_prefix_template`          | Original template string               |
| `relay_prefix_rendered`          | Rendered prefix string                 |
| `relay_prefix_variables_used`    | Tuple of template variables resolved   |
| `relay_prefix_missing_variables` | Tuple of variables that resolved empty |
| `relay_prefix_unknown_variables` | Tuple of unknown placeholder names     |
| `relay_prefix_formatting_error`  | Error string or `None`                 |

**Attribution caveat:** The prefix is human-readable attribution only. It
does not constitute delivery evidence. The MEDRE metadata envelope
(`medre.envelope`) remains the authoritative source for machine-readable
provenance. Matrix `room_send` success confirms local homeserver acceptance
only — it does not confirm remote delivery or federation fan-out.

---

## Sender Identity Projection

The Matrix adapter projects Matrix-native sender identity into the
generic `RelayAttribution` sender fields (see
[Routing and Delivery §17.5.9](../routing-delivery.md#1759-generic-sender-identity-semantics)).
Projection is owned by `project_matrix_attribution` in the Matrix
adapter package; core rendering consumes only the generic fields.

At ingress, the codec records Matrix-native identity under the versioned
`metadata.native.data["matrix"]` object. The sender MXID is stored as `sender`.
After codec decode, the adapter enriches `sender_display_name` from already-synced
homeserver member state. No extra network call is issued during enrichment. When
no member display name is available, the adapter records the MXID as the live
`sender_display_name` fallback.

| Generic field               | Source                                      |
| --------------------------- | ------------------------------------------- |
| `source_sender_id`          | `native.matrix.sender` (full MXID)          |
| `source_sender_handle`      | `native.matrix.sender` (full MXID)          |
| `source_sender_label`       | `native.matrix.sender_display_name` only    |
| `source_sender_short_label` | MXID localpart via `extract_mxid_localpart` |

The dispatch projection reads only the current Matrix native schema version. An
empty or absent display name leaves `source_sender_label` as `None`; the MXID
localpart is never substituted into that label by the projection itself.

`extract_mxid_localpart` is deterministic for malformed MXIDs. An empty localpart
after `@` (for example `@:domain`) returns `""` rather than including the colon
and domain. Empty or `None` display names stay `None`; the literal text `"None"`
is never rendered.

### Historical MMRelay Wire-Key Boundary

Matrix display names are never converted into MMRelay's historical
`KEY_LONGNAME`/`KEY_SHORTNAME` content keys by the codec. The codec ignores
all flat `meshtastic_*` keys rather than copying them into
`native.interop.mmrelay` (which does not exist in the frozen schema).
The sender's Matrix MXID/display name is Matrix-native metadata; the original
radio node identity, native references, and relation hints are represented in
generic MEDRE provenance and bounded `bridge_context`, subject to the Matrix
adapter's peer-relay gate. The gate checks every consumed MEDRE claim before
decoding, including outer and replacement content of recognized edits. It
rejects unlisted wire senders and malformed or unsupported envelopes from
listed peers. Ordinary messages without the namespace remain subject to the
normal ingress policy. The gate does not grant identity, relation-binding or
mutation authority. See the adapter-owned [peer-relay contract](https://github.com/jeremiah-k/medre-adapter-matrix/blob/main/docs/spec/peer-relays.md).

### mmrelay Packet-ID Resolution

`MatrixRenderer._resolve_mmrelay_packet_id` reads the current Meshtastic native
shape at `metadata.native.data["meshtastic"]["packet_id"]`. It does not read an
older flat or dotted MEDRE metadata representation.

### Display-Name Staleness

Matrix display names come from homeserver sync state held by the
`mindroom-nio` client. They converge with homeserver member state and
may lag profile changes on the homeserver. Display-name staleness is an
inherent property of homeserver member-state sync, not a MEDRE-managed
concern.

Identity labels may appear in rendered messages and renderer-local
metadata; enrichment is observational and is not delivery evidence.
Diagnostics expose no secrets (access tokens, credentials, session
material) and no SDK objects. See
[Routing and Delivery §17.5.10](../routing-delivery.md#17510-identity-enrichment-diagnostics-and-privacy)
for the cross-transport policy.

---

The Matrix codec (`MatrixCodec`) classifies native events and relations by the
[Matrix event shape](../matrix-event-shape.md), not by embedded relay claims.
A native reaction (`m.annotation` in `m.relates_to`) becomes `MESSAGE_REACTED`
with a reaction relation. Ordinary emotes carrying historical `meshtastic_*`
fields remain authored messages; the flat fields cannot classify a reaction.

---

## Supported Outbound Event Kinds

The Matrix renderer (`MatrixRenderer`) produces:

- **Plain text messages** — `m.room.message` with `m.text` msgtype, optional relay prefix, and MEDRE metadata envelope.
- **Native replies** — `m.relates_to.m.in_reply_to` with `event_id`.
- **Described reaction events** — a `message.reacted` event with one reaction
  relation becomes an `m.emote` room message carrying the reacting
  source user's attribution, the exact reaction key, and a bounded one-line
  preview of the target text (`an earlier message` when the target text is
  unresolvable). The preview comes from canonical relation enrichment's
  authorized quote read only — never the reaction's own body — and is
  available while the target's source hold is live or its admission-issued
  bounded `reply_quotes` grant is live (a ceiling-governed deployment);
  otherwise the body degrades honestly. Every delivered reaction crosses a
  network boundary through
  the bridge's own session identity, so reactions never annotate natively on
  the deliver path: a native annotation would carry the bridge identity
  instead of the reacting user and collapse same-key reactions from distinct
  source users into one event.
- **Native edits** — `m.replace` / `m.new_content` room messages with exactly one relay attribution and a `"* "` fallback body, targeted at the bound original copy.
- **Native deletes** — `redact_event` operations through the dedicated redaction endpoint, guarded by the mutation-eligibility rules above.
- **Reaction context on authored messages** — ordinary messages retain their
  authored body and describe the reaction inline. The single-relation reaction
  event shortcut MUST NOT discard authored message content. Mixed relations
  retain all unrepresented context under either delivery strategy.

---

## Native Reference Format

- **Inbound native ref:** `NativeRef(adapter=<id>, native_channel_id=<room_id>, native_message_id=<event_id>)`
- **Outbound native ref:** Returned from `deliver()` as `AdapterHandoffResult.native_message_id` (the Matrix `event_id` from `RoomSendResponse`).
- **Deterministic transaction ID:** `medre_<sha256[:32]>` computed from `result.event_id + target_adapter + target_channel + room_id`. The homeserver deduplicates within its transaction-ID window.

---

## Delivery Semantics

**Local acceptance:** `deliver()` awaits `room_send`. Exceptions after native
submission may be retried with the same transaction ID (up to 3 attempts,
500 ms then 1 s backoff with ±25 % jitter). Structured unconfirmed responses
instead defer to the durable scheduler. Acceptance requires a valid `event_id`
and HTTP 2xx transport evidence.

**Remote delivery:** The homeserver is responsible for fan-out. MEDRE treats a valid returned `event_id` with HTTP 2xx transport evidence
as confirmation of _local acceptance only_ — it does not track whether other federation servers or clients received the event.

**Rate-limit handling:** `M_LIMIT_EXCEEDED` / HTTP 429 raises
`AdapterSendError(transient=True)` immediately so the pipeline retry worker can
honour `retry_after_ms`. Media-upload HTTP 5xx responses and exhausted network
transport failures are also transient even when nio reports the generic
`M_UNKNOWN` errcode; the HTTP status/transport failure remains the classification
authority for retryable server/network failures.

**Definitive refusals:** non-rate-limited HTTP 4xx or definitive Matrix
error evidence may establish refusal; transport 5xx and unconfirmed response
shapes do not. A later refusal cannot establish that an earlier uncertain
submission was rejected. Known plaintext-policy violations and unavailable
required crypto can refuse before submission.

---

## Session Lifecycle

1. **Disconnected** — Initial state; `session=None`.
2. **Connecting** — `start()` creates `MatrixSession`, restores login, registers
   mindroom-nio admission/response callbacks, restores MEDRE's committed Classic
   Sync cursor, and starts the supervised sync task.
3. **Syncing** — mindroom-nio owns Classic Sync iteration, request execution,
   key sequencing, decryption, limited-timeline recovery, event provenance, and
   homeserver-directed 429 handling. Transport timeout retries are disabled so a
   timeout reaches MEDRE's owning boundary promptly; sync timeouts are handled by
   the outer session supervisor.
4. **Durable admission** — `LIVE` and `RECOVERED` timeline events are atomically
   admitted for routing; `HISTORY` is durably recorded with routing suppressed. An
   admission failure rejects the nio callback so the event remains replayable.
5. **Checkpoint commit** — after a successful response has no unaccepted relevant
   events, MEDRE persists `next_batch` and recovery-abandonment metadata, then calls
   `acknowledge_classic_sync()`. nio does not persist the Classic cursor.
6. **Supervising / reconnecting** — adapter health remains `degraded` until
   the first successful sync response; authentication alone is not Matrix
   readiness. `MatrixSession` then watches durable Classic Sync progress. If the
   configured stale-progress deadline expires, MEDRE asks nio to stop the current
   `sync_forever()` owner, cancels it, and verifies it terminated before the outer
   recovery path may start another loop. Retryable sync-loop failures use the same
   reset-to-committed-cursor path and continuous outer backoff (1 s → 2 s → 4 s →
   … with ±25 % jitter and every delay clamped to 60 s) until recovery or adapter
   shutdown. There is no finite transient-failure attempt ceiling. Unexpected
   non-operational exception classes fail closed rather than being retried forever.
   A stale loop that ignores cancellation, or a durable-state reset that cannot be
   completed safely, also fails closed; MEDRE never overlaps two sync owners on one
   client.
7. **Stopped** — `stop(timeout)` asks nio to stop `sync_forever()`, cancels
   MEDRE-owned Megolm recovery and room-join tasks, drains nio client-bound request
   tasks, and closes the client under one shared absolute timeout budget. Tasks that
   ignore cancellation past that budget are detached with terminal-result ownership
   so shutdown remains bounded without producing unobserved-task warnings. The
   session is then nulled. Idempotent. MEDRE MUST close the nio crypto-store
   database after transport close settles, including partial-start cleanup and
   optional-encryption fallback. Cancellation-resistant transport close retains
   the store until its drain settles; cleanup remains attached to the bounded
   close task. A cancelled shutdown caller MUST relinquish the client to that
   close task so a subsequent stop cannot cancel or restart its transport drain.
   Closing the store MUST NOT delete persisted crypto state.

### Classic Sync ownership and recovery

MEDRE uses application-owned Classic Sync checkpointing when the adapter is created
by the runtime with storage available. The pinned mindroom-nio client is configured with
`backfill_limited_timelines=True`, `store_sync_tokens=False`,
`backfill_persist_recovery=False`, and `max_timeouts=0`. This establishes one owner
per concern:

- mindroom-nio owns Matrix request execution, server-directed 429 handling,
  parsing/decryption, event ordering, limited-timeline walking, and
  `LIVE`/`RECOVERED`/`HISTORY` provenance;
- `MatrixSession` owns timeout-level retry, loop supervision, continuous capped
  restart backoff, and health;
- MEDRE storage owns canonical admission, deduplication, pending ingress work, and
  the committed Classic cursor; and
- MEDRE's core pipeline owns routing, outbox creation, and delivery retries.

A fresh SDK client MUST request full room state on its first successful sync,
even when resuming MEDRE's saved cursor. The cursor resumes event delivery; it
does not restore the client's in-memory membership and encryption state.
Subsequent syncs on the initialized client remain incremental. A process restart
MUST preserve display-name attribution and encrypted-room detection without
replaying previously admitted messages.

When storage is unavailable, the runtime MUST omit all three durable callbacks
(admission, checkpoint load, and checkpoint commit). In that non-durable mode,
limited-timeline recovery is disabled and mindroom-nio retains ordinary Classic
cursor ownership with `store_sync_tokens=True`; MEDRE MUST NOT advertise a partial
durability mode that cannot commit its cursor.

Protocol provenance is authoritative for recovery classification: the generic core
adapter-start timestamp filter does not override Matrix recovery evidence. `LIVE` and
`RECOVERED` events are routed; `HISTORY` events are persisted as `suppressed_history`
and are not routed. Recovery abandonment is persisted with the checkpoint and exposed
through diagnostics before the cursor advances. After MEDRE commits a Classic cursor,
it asks the pinned SDK to acknowledge that cursor. If the SDK reports its specific
staged-token mismatch while recovery work is still active, MEDRE defers that
acknowledgement instead of killing the sync loop; unrelated protocol errors still
propagate. The consecutive deferral count is exposed as `classic_ack_deferrals` and
resets after a successful ack.

Independently of provenance, each active adapter lifetime captures a wall-clock
baseline before its first sync. Events whose origin server timestamp predates that
baseline by more than `startup_backlog_suppress_seconds` (default 60 seconds; `0`
disables) are startup history: the adapter suppresses them before decode on live,
durable catch-up, and recovery paths alike, using the transport-neutral policy the
Meshtastic profile applies to radio packets. An event exactly at the cutoff, inside
the tolerance window, or future-dated is not classified as history, and missing or
unrepresentable timestamps decline classification without raising. Suppression is an
intentional filter counted under `inbound_suppressed_stale`, not failed durable
admission, so the batch can still acknowledge its cursor. Stop and failed startup
retire the baseline before another lifetime begins.

The durability guarantee is intentionally narrower than exactly-once delivery: once
Matrix ingress is accepted, MEDRE retains the canonical event and durable work state
needed to resume processing after a crash. External delivery can still be at-least-once
where a target transport cannot make send plus acknowledgement atomic.

**E2EE modes and identity policy:**

- `e2ee_required` (default) — Starts on the encrypted path when
  `encryption_mode` is omitted or set explicitly. Fails startup closed with an
  actionable diagnosis if `mindroom-nio[e2e]` is not installed or the Olm/store
  subsystem is broken, and MUST NOT fall back to unencrypted operation. Once
  crypto state loads, runtime performs non-destructive own-device cross-signing
  reconciliation. Unencrypted rooms remain operable unless
  `require_encrypted_rooms` is `True`.
- `e2ee_optional` — Attempts the same crypto + identity path; falls back to
  plaintext with `crypto_enabled=False` and degraded health only when crypto
  startup itself fails. A cross-signing mismatch is diagnostic state and does
  not downgrade transport encryption.
- `plaintext` — Explicit opt-out for deployments restricted to unencrypted
  rooms. No crypto; `ignore_unverified_devices=False`; no cross-signing
  reconciliation; MUST NOT decrypt encrypted-room content.

Cross-signing and peer-device trust are separate policies. MEDRE cross-signs its own
current device so other Matrix clients can authenticate the bot device. Encrypted
outbound sends default to `verification_policy: permissive`, retaining
`ignore_unverified_devices=True` without an additional MEDRE peer-trust scan or
trust-gap warnings. The opt-in `strict`
policy refuses sends until membership, device keys, and every recipient device's
local nio trust are complete and verified; nio's send-time fence remains
`ignore_unverified_devices=False`. Own-account sibling devices are recipients;
the current device is excluded. Plaintext sends and typing bypass this gate.
MEDRE provides no operator peer-verification workflow, and verification in another
client does not establish local nio trust. When the pinned SDK exposes
`replace_rotated_device_keys`,
MEDRE enables it for encrypted sessions so a peer device-key rotation does not wedge
the bot's permissive delivery policy. Neither setting verifies peer devices. Runtime
reconciliation has no password and cannot bootstrap or rotate master/self-signing
identity material.

When device discovery requires `whoami()`, MEDRE also checks a returned `user_id`
against the configured account and fails startup on mismatch instead of restoring an
access token under the wrong account identity.

A live undecryptable `MegolmEvent` is recorded but never forwarded into the canonical
event pipeline. If crypto, user ID, and device ID are available, MEDRE builds the
SDK's missing-room-key request in a tracked background task with at most three
attempts and a ten-second per-attempt timeout. The nio sync callback MUST return without
waiting for this recovery task. Retryable transport or explicit to-device failures use
2 s then 4 s backoff; cancellation propagates, and permanent Matrix errcodes terminate
recovery immediately. Startup-history events do not trigger recovery requests.

Recovery admission has two independent bounds: `megolm_key_request_max_inflight` caps
concurrent detached recovery tasks, while
`megolm_key_request_rate_limit_per_minute` caps actual outbound to-device request
attempts in a rolling minute, including retries. These are network-admission controls,
not logging controls. Live undecryptable warnings are separately deduplicated for 60
seconds by `(room_id, session_id)`; changing that warning window does not change the
request limiter. Raw Megolm session IDs MUST NOT appear in logs or diagnostics.

---

## Diagnostics Keys

`adapter.diagnostics()` returns a dict (no secrets):

| Key                                        | Type            | Description                                            |
| ------------------------------------------ | --------------- | ------------------------------------------------------ |
| `connected`                                | `bool`          | Session has active client                              |
| `logged_in`                                | `bool`          | Client reports authenticated                           |
| `sync_task_running`                        | `bool`          | Sync asyncio task alive                                |
| `last_sync_error`                          | `str \| None`   | Last sync failure message                              |
| `store_path_configured`                    | `bool`          | E2EE store path set                                    |
| `device_id_configured`                     | `bool`          | Device ID known                                        |
| `encryption_mode`                          | `str`           | Current E2EE mode                                      |
| `crypto_enabled`                           | `bool`          | Crypto subsystem active                                |
| `last_crypto_error`                        | `str \| None`   | Last crypto error                                      |
| `encrypted_room_seen`                      | `bool`          | At least one encrypted room detected                   |
| `undecryptable_event_count`                | `int`           | MegolmEvents that could not be decrypted               |
| `megolm_recovery_attempts`                 | `int`           | Missing-room-key to-device send attempts               |
| `megolm_recovery_successes`                | `int`           | Missing-room-key requests accepted by the transport    |
| `megolm_recovery_failures`                 | `int`           | Terminal missing-room-key request failures             |
| `megolm_recovery_rate_limited`             | `int`           | Outbound key-request attempts refused by rolling limit |
| `megolm_recovery_inflight_rejected`        | `int`           | Recovery campaigns refused by max-in-flight cap        |
| `megolm_recovery_inflight`                 | `int`           | Recovery tasks currently in flight                     |
| `sync_running`                             | `bool`          | Sync loop active                                       |
| `reconnecting`                             | `bool`          | Reconnect backoff in progress                          |
| `reconnect_attempts`                       | `int`           | Consecutive reconnect attempts                         |
| `stale_sync_recoveries`                    | `int`           | Sync loops successfully recycled after stale detection |
| `last_stale_sync_at`                       | `float \| None` | Monotonic time of last stale-progress detection        |
| `classic_ack_deferrals`                    | `int`           | Consecutive deferred Classic acknowledgements          |
| `last_successful_sync`                     | `float \| None` | Monotonic time of last good sync                       |
| `checkpoint_owned_by_medre`                | `bool`          | MEDRE owns the upstream Classic Sync cursor            |
| `committed_checkpoint_present`             | `bool`          | Committed application or Classic migration evidence    |
| `recovered_event_count`                    | `int`           | Recovered timeline events seen at admission            |
| `history_event_count`                      | `int`           | Cold-history timeline events seen at admission         |
| `recovery_abandoned_room_count`            | `int`           | Rooms with recorded unrecoverable history              |
| `recovery_last_abandonment`                | `str \| None`   | Identifier-free room/cause-count abandonment summary   |
| `crypto_store_loaded`                      | `bool`          | Olm/store initialised                                  |
| `olm_loaded`                               | `bool`          | Olm subsystem loaded                                   |
| `encrypted_room_count`                     | `int`           | Rooms tracked as encrypted                             |
| `plaintext_room_count`                     | `int`           | Rooms tracked as plaintext                             |
| `cross_signing_provider_supported`         | `bool`          | SDK exposes MEDRE's required cross-signing API         |
| `cross_signing_local_identity_present`     | `bool`          | Persisted local own-device identity is available       |
| `cross_signing_server_identity_present`    | `bool \| None`  | Homeserver exposes an own-account master identity      |
| `cross_signing_current_device_self_signed` | `bool \| None`  | Current device has expected self-signing signature     |
| `cross_signing_chain_status`               | `str`           | Secret-free server-visible identity-chain state        |
| `cross_signing_repair_required`            | `bool`          | Safe bootstrap/repair remains                          |
| `cross_signing_reset_required`             | `bool`          | Explicit authenticated identity recovery is required   |
| `cross_signing_last_failure_category`      | `str \| None`   | Secret-free reconciliation failure category            |
| `transient_delivery_failures`              | `int`           | Transient outbound errors                              |
| `permanent_delivery_failures`              | `int`           | Permanent outbound errors                              |
| `outbound_rate_limit_events`               | `int`           | Homeserver rate-limit responses observed               |
| `outbound_cooldown_deferrals`              | `int`           | Sends deferred locally during a shared cooldown        |
| `outbound_cooldown_remaining_seconds`      | `float`         | Remaining server-directed outbound cooldown            |
| `inbound_published`                        | `int`           | Events published inbound                               |
| `inbound_duplicate_admissions`             | `int`           | Duplicate durable admissions                           |
| `inbound_suppressed_self`                  | `int`           | Self-message suppressions                              |
| `inbound_suppressed_envelope`              | `int`           | MEDRE-origin loop hint suppressions                    |
| `inbound_filtered_allowlist`               | `int`           | Room allowlist rejections                              |
| `trusted_relay_count`                      | `int`           | Number of configured trusted relay IDs                 |
| `inbound_filtered_untrusted_relay`         | `int`           | Envelopes dropped from unlisted senders                |
| `inbound_filtered_invalid_relay_envelope`  | `int`           | Invalid envelopes dropped from listed senders          |
| `inbound_filtered_encryption_policy`       | `int`           | Events dropped by `require_encrypted_rooms` policy     |
| `inbound_suppressed_startup`               | `int`           | Backlog events before first live sync                  |
| `inbound_suppressed_stale`                 | `int`           | Events older than the startup history cutoff           |

The delivery-failure and inbound counters reset to zero each time the adapter
starts.

---

## Canonical Inbound Event Shape

Matrix ingress normalizes SDK events into the transport-neutral canonical model
before durable admission. Matrix-specific richness is retained under the
versioned `metadata.native.data["matrix"]` namespace rather than adding Matrix
fields to `CanonicalEvent`.

| Matrix fact                  | Canonical representation                                                       |
| ---------------------------- | ------------------------------------------------------------------------------ |
| Sender MXID                  | `source_transport_id`; repeated in `native.matrix.sender`                      |
| Room ID                      | `source_channel_id`; repeated in `native.matrix.room_id`                       |
| Matrix event ID              | `source_native_ref.native_message_id`; repeated in `native.matrix.event_id`    |
| Origin timestamp             | `timestamp`; original milliseconds in `native.matrix.origin_server_ts_ms`      |
| Reply                        | Generic `EventRelation(relation_type="reply")`                                 |
| Edit (`m.replace`)           | `message.edited` plus generic `edit` relation                                  |
| Reaction (`m.annotation`)    | `message.reacted` plus generic `reaction` relation                             |
| Thread (`m.thread`)          | Generic `thread` relation; thread root in `source_native_ref.native_thread_id` |
| Redaction                    | `message.deleted` plus generic `delete` relation                               |
| Image/audio/video/file       | `message.file`; descriptor in `native.matrix.media`                            |
| MEDRE relay envelope         | `native.matrix.relay.medre_envelope`                                           |
| Historical MMRelay flat keys | Not decoded into native metadata; no frozen `interop.mmrelay` namespace        |
| E2EE provenance              | Safe booleans in `native.matrix.encryption`                                    |

The normative projection is defined by
[matrix-event-shape.md](../matrix-event-shape.md). The native namespace has
`schema_version = 1` and a standalone machine-readable JSON Schema.
Raw Matrix content is not persisted in this namespace. Crypto sender keys,
Megolm session IDs, encrypted-media keys, IVs, and hashes are deliberately
excluded. The generic `metadata.transport.transport_encrypted` field records
whether the normalized event arrived through Matrix encryption; Matrix-specific
verification detail remains native.

Inbound edit, redaction, thread, and attachment normalization is the ingress
contract; the outbound capability profile below is authoritative for what
MEDRE renders back to Matrix. Native edits/deletes additionally require the
mutation-eligibility rules in [Capabilities](#capabilities).

---

## Relation Degradation Behavior

Matrix is a presentation adapter with rich native relation support. The Matrix renderer handles all rendering within its native format.

| Relation type | Capability level | Strategy        | Rendering path                                                                                                                        |
| ------------- | ---------------- | --------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| Replies       | `"native"`       | `direct`        | `m.in_reply_to` with `event_id` in `m.relates_to`                                                                                     |
| Reactions     | `"fallback"`     | `fallback_text` | Described `m.emote` room message (attribution, exact key, bounded target preview) rendered identically under either delivery strategy |
| Edits         | `"native"`       | `direct`        | `m.replace` / `m.new_content` — only for `bound_owned` targets; otherwise suppressed (see above)                                      |
| Deletes       | `"native"`       | `direct`        | `redact_event` — only for `bound_owned` targets; otherwise suppressed (see above)                                                     |
| Threads       | `"native"`       | `direct`        | `m.thread` with a bound destination root; otherwise a plain reply or message                                                          |

Every outbound render wraps its wire content in a closed
`_matrix_operation` envelope (`send_event` / `redact_event`); the adapter
validates the envelope strictly, pops it before transport, and dispatches on
its `kind`. The old `_matrix_event_type` magic key no longer exists.
Mutation deliveries additionally require a `bound_owned` target fact —
see [Mutation eligibility](#mutation-eligibility-native-edits-and-deletes).

Under the `fallback_text` delivery strategy, the renderer describes all
unrepresented relations before the authored body. In direct delivery, only
relations represented by native fields are omitted from that description;
supplying a fallback quote alone does not force native replies to degrade.
Matrix visible text and media captions MUST put unrepresented reply
descriptions before other relation descriptions so that an earlier reaction cannot consume the reply's budget.
Other descriptions retain their relative order. This presentation ordering
MUST NOT rewrite the canonical relation tuple.

Final text budgets apply after attribution and relation composition, including
media captions. Caption truncation MUST preserve attachment references and
filename metadata. Native edits MUST fit both the replacement body and the
`* ` fallback body; oversized edits MUST be rejected rather than clipped.
Multiple edit/delete targets MUST be rejected as ambiguous before a native
mutation is constructed.
Native mutation intent MUST match the event kind: edits require `message.edited`
and one edit relation; redactions require `message.deleted` and one delete
relation. Missing or mismatched mutation intent MUST fail closed before an
operation is constructed, even with an owned target. Explicit text fallback
continues to describe events without performing native mutations.

**Thread capability:** threads are native. The `m.relates_to` root is the bound
destination thread root; an explicit bound reply relation on the same event
becomes the parent with `is_falling_back=false`, otherwise the root itself is
the fallback parent with `is_falling_back=true`. Inbound fallback parents with
`is_falling_back=true` are compatibility metadata, not explicit reply intent,
and do not create a canonical `reply` relation. If the thread root is unbound
but an explicit reply parent is independently bound in the destination room,
the renderer degrades to a plain Matrix reply to that parent; only when both
targets are unbound does it emit an ordinary message without `m.relates_to`.
An explicit reply-in-thread (thread + reply relations inbound) inherits
plain-reply capability semantics downstream: a destination with
`replies="unsupported"` skips the delivery even though a thread-only event
would degrade to inline text there.

**Payload requirement:** The Matrix renderer produces closed outbound operation payloads. The adapter transports `send_event` wire content via `room_send` and `redact_event` operations via `room_redact` — nothing under `_matrix_operation` reaches the homeserver.

---

## Outbound Rate-Limit Coordination

Matrix delivery keeps durable retry scheduling in the core lifecycle. When the
homeserver returns a recognizable room-send `M_LIMIT_EXCEEDED` / HTTP 429, the
session intercepts that `RoomSendError` through mindroom-nio's filtered
response-callback boundary before the SDK sleeps/retries it. The response is then
classified by the adapter as a transient delivery failure.

If the response carries a valid `retry_after_ms`, the adapter converts it into the
generic `AdapterSendError.retry_after_seconds` hint. A positive value also extends
a shared monotonic cooldown for the adapter instance. While that window is active,
sibling deliveries fail fast without calling `room_send`; their retry hint is the
remaining cooldown.
The durable receipt/outbox scheduler uses
`max(policy_backoff, retry_after_seconds)` for `next_retry_at`. Missing or invalid
`retry_after_ms` values remain ordinary transient failures and do not create a
shared cooldown.

This is server-directed backpressure, not a second retry engine. MEDRE does not
change mindroom-nio's client-global 429 policy because that policy also covers sync,
join, and key-management requests; the interception is filtered to room-send and
room-redact error responses (`RoomSendError` and `RoomRedactError` are filtered
separately — redaction 429s reach MEDRE's retry owner exactly like sends, before
the SDK sleeps or retries). The adapter does not sleep through a MEDRE-owned cooldown, does not
consume additional Matrix transaction IDs, and does not override route retry limits.
Both the in-memory shared cooldown and durable hint scheduling are bounded to 30 days
so a hostile or broken value cannot park delivery indefinitely.

## Known Limitations

- **Mutations require proof, not just capability.** `edits="native"` and
  `deletes="native"` are gated by the destination-scoped `bound_owned`
  binding proof (see [Mutation eligibility](#mutation-eligibility-native-edits-and-deletes));
  unresolvable or unauthorized targets are suppressed with a stable reason,
  never guessed.
- **Native edits are text-only.** Media content never participates in native
  edits: an edit whose content is a media msgtype, or whose target is a
  stored media original, fails closed with the stable
  `attachment_edit_unsupported` reason; text edits render
  `m.replace`/`m.new_content`.
- **Duplicate-send risk.** The deterministic `tx_id` reduces duplicates within the
  homeserver's dedup window, but duplicates are still possible across restarts, replay,
  or changed delivery identity. Redactions use their own deterministic
  transaction ids (operation kind + target folded in), so a redaction never
  deduplicates against a send or a different redaction.
- **Peer-device trust is local.** `verification_policy` defaults to `permissive`;
  opt-in `strict` requires affirmative verification in MEDRE's own nio store.
  Own-device cross-signing does not verify peers, and no interactive operator
  peer-verification workflow is provided. The pinned SDK and Docker encrypted-room
  tests cover local refusal, verified delivery with peer decryption, trust reset,
  restart persistence, and permissive delivery; they do not qualify federation,
  external networks, or automatic cross-signing trust.
- **No room-key backup workflow.** MEDRE does not manage Matrix room-key
  backup/import/export or interactive verification ceremonies.
- **Outbound media requires retained bytes and an enabled policy.** Inbound
  image/audio/video/file events are normalized as `message.file` with safe
  native media descriptors. Outbound media renders a fresh destination
  upload from association-scoped retained bytes
  ([matrix-event-shape.md §9.5](../matrix-event-shape.md#95-media-send_media));
  with `attachments.enabled=false`, or for unavailable descriptors, media
  delivery fails closed with `attachment_unavailable:<reason>` instead of
  degrading to a text message.
- **Room-state tracking cap.** Maximum 10 000 rooms tracked in session `_room_states`; oldest evicted on overflow.
- **Self-message suppression** only matches `config.user_id`; bot-to-bot echoes from other Matrix users are not suppressed.

---

## Plaintext Event Types and E2EE

- **Edits encrypt like normal sends.** `m.replace` edits are `m.room.message`
  events and go through the same room-message encryption path as ordinary
  sends: in encrypted rooms `m.new_content` travels inside the encrypted
  payload and only `m.relates_to` stays cleartext (spec-mandated). No message
  text leaks in plaintext.
- **Redactions are protocol-plaintext by design.** `m.room.redaction` is sent
  through the dedicated redaction endpoint (never the encrypted room-message
  path) and carries no message content — only the `redacts` target and an
  optional neutral reason. There is nothing to encrypt and nothing to leak;
  MEDRE does not attempt to encrypt it.
- **Observed reactions are plaintext event types.** Inbound `m.reaction`
  annotation events are intentionally not encrypted (per the pinned SDK:
  "Reactions do not support encryption yet"); their content is only the
  annotation relationship and key. MEDRE emits no `m.reaction` events and
  surfaces no message content through them.
- Crypto secrets are never persisted: native metadata keeps only safe
  provenance booleans, and session diagnostics expose no tokens or keys.

---

## Duplicate-Send Risk Level

**Low–Medium.** Deterministic transaction IDs provide within-window dedup on the homeserver. Cross-restart replay or delivery identity changes can still produce duplicates. The adapter does not implement application-level dedup beyond `tx_id`.

---

## Validation Status

- Config validation enforces: non-empty `homeserver` (http/https), `user_id` starting
  with `@`, non-empty `access_token`, valid `encryption_mode`, valid `auto_join_rooms`
  entries (`!` followed by a non-empty opaque identifier). Room IDs MUST remain
  unchanged and case-sensitive; a domain suffix MUST NOT be required. Legacy
  `!localpart:server` IDs and room version 12 domainless `!opaque_id` IDs are
  supported. See the [Matrix room ID specification](https://spec.matrix.org/v1.19/appendices/#room-ids).
- Sidecar credential fallback from `~/.config/medre/credentials/matrix.json` when config
  fields are empty.
- Adapter unit tests cover messages, replies, reactions, edits, threads,
  redactions, media descriptors, renderer output, session lifecycle, delivery retry,
  E2EE mode guards, cross-signing policy/recovery, and auth bootstrap behavior.
- An SDK-contract test checks the currently pinned `mindroom-nio` cross-signing
  surface when the E2EE dependency is installed.

---

## Reference Libraries

| Library             | Purpose                                | Optional                          |
| ------------------- | -------------------------------------- | --------------------------------- |
| `mindroom-nio`      | Async Matrix client (sync, send, E2EE) | Yes (`medre-adapter-matrix`)      |
| `mindroom-nio[e2e]` | E2EE crypto (vodozemac + Olm)          | Yes (`medre-adapter-matrix[e2e]`) |

## Transient activity

The adapter supports explicitly permitted room typing through the bounded
[activity contract](../transient-typing.md). Complete native user lists replace
source membership, and outgoing updates use the relay account with finite
timeouts. Activity is unencrypted metadata even in encrypted rooms and MUST NOT
enter canonical history, durable delivery or replay. Native clearing is best
effort; typing does not imply full presence or original-user puppeting.

## Startup sync readiness

The adapter MUST keep ordinary first-sync latency inside startup for up to
`initial_sync_timeout_seconds` after authentication and configured room joins.
A sync acknowledged during joins MUST satisfy the same condition. Login alone
MUST NOT establish healthy readiness. Expiry MUST retain the running sync owner
and its actual degraded health; native failure or reconnect MUST end the wait
immediately. Acknowledged progress after startup MUST update current health
without rewriting frozen startup evidence.

The runtime's `adapter_start_timeout_seconds` remains the outer deadline for
login, joins and this wait together. Cancellation MUST close partial session
resources. Durable admission MUST remain active during the wait; readiness
MUST NOT bypass admission or acknowledge unaccepted work.

Stopping or replacing a pending startup MUST wake and retire its initial-sync
wait. A retired attempt MUST NOT publish readiness, mark itself started, or
clear or close the replacement's session.

## Contract floor

Matrix contract-floor requirements apply to every MEDRE deployment that runs
the Matrix adapter.

### Native admission

- Ingress accepts mindroom-nio sync timeline room events classified by the
  [Matrix event shape](../matrix-event-shape.md), never by embedded relay
  claims. When `room_allowlist` is configured, only its exact room IDs are
  admitted; room IDs are case-sensitive and MUST NOT be normalized. The
  peer-relay gate rejects unlisted wire senders and malformed or unsupported
  envelopes from listed senders, and ordinary messages without a namespace
  stay subject to the normal ingress policy.
- `LIVE` and `RECOVERED` timeline events MUST be durably admitted atomically
  before routing; an admission failure MUST reject the nio callback so the
  event stays replayable. `HISTORY` timeline events MUST be durably recorded
  with routing suppressed, never routed.

### Startup suppression

- Each active adapter lifetime captures a wall-clock baseline before its
  first sync. Events whose origin server timestamp predates the baseline by
  more than `startup_backlog_suppress_seconds` (default 60 seconds; `0`
  disables) MUST be suppressed before decode on live, durable catch-up, and
  recovery paths alike. An event exactly at the cutoff, inside the tolerance
  window, or future-dated is not history; missing or unrepresentable
  timestamps decline classification without raising.
- Startup suppression is an intentional filter counted under
  `inbound_suppressed_stale`, not failed durable admission, so the batch can
  still acknowledge its cursor. MEDRE-owned durable Classic Sync checkpoints
  (with recovery-abandonment metadata) commit only after a successful
  response has no unaccepted relevant events, and backlogged native facts
  MUST NOT bypass durable admission or replay past it.

### Destination and relation identity

- Destinations are exact Matrix room IDs; outbound handoff returns the
  homeserver-assigned `event_id` and a deterministic transaction ID, and no
  destination identifier MAY be reconstructed from message text, display
  names, or metadata.
- Replies and threads are native; reactions degrade to described `m.emote`
  text; native edits and deletes are mutation operations that MUST carry a
  destination-scoped `bound_owned` binding fact, and every other binding
  status (`bound`, `unresolved_target`, `out_of_scope`, `ambiguous`,
  `not_authorized`, `binding_unavailable`) MUST fail closed as a suppressed
  delivery with a stable reason — no adapter call, no fallback message, and
  no guessed target. Binding is recomputed from current stored facts on
  every attempt, including replays.

### Cancellation, retry, and uncertain outcomes

- Shutdown is cooperative and bounded by one shared absolute timeout budget;
  tasks that ignore cancellation past it are detached with terminal-result
  ownership, and MEDRE never overlaps two sync owners on one client.
- Room-send `M_LIMIT_EXCEEDED` responses classify as transient and feed the
  core retry scheduler with a server-directed `retry_after_ms` hint and a
  shared cooldown, both bounded to 30 days. Definitive refusal is distinguished
  from a transport failure or a later refusal after earlier uncertain handoff.
- The deterministic transaction ID deduplicates only within the homeserver's
  window; duplicates remain possible across restarts, replay, or changed
  delivery identity, and the adapter MUST NOT blind-replay a send whose
  acceptance is unknown.

### Evidence ceiling

- `room_send` success confirms local homeserver acceptance only. It is not
  remote delivery, federation fan-out, or recipient observation, and no such
  claim MAY be made beyond that tier.
- Delivered reactions always cross through the bridge's own session identity
  as described text; a native annotation is never produced on the deliver
  path, so no reaction claim attributes the reacting user natively.
- Device trust claims are exact: `verification_policy: permissive` retains
  `ignore_unverified_devices=True` with no MEDRE peer-trust scan; `strict`
  refuses sends until membership, device keys, and every recipient device's
  local nio trust are complete and verified. Neither setting verifies peer
  devices, no operator peer-verification workflow exists, and a live
  undecryptable Megolm event is never forwarded into the canonical pipeline.
- E2EE evidence comes from the pinned `mindroom-nio[e2e]` SDK lane; Docker
  encrypted-room tests do not qualify federation, external networks, or
  automatic cross-signing trust, and no room-key backup workflow exists.
