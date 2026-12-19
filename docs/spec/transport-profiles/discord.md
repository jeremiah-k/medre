# Discord Transport Profile

## Role and addressing

The Discord adapter bridges plain-text guild channel messages through the
pinned official hikari gateway client. MEDRE owns one bot token per adapter
instance, supplied through the bridge environment. Routes use an exact quoted
guild channel ID as a decimal channel string. Only allowlisted guild channels
are routable.

Bot creation, Message Content Intent, and channel permissions (View Channel
and Send Messages) are explicit operator actions documented by the adapter's
setup guide. Startup does not create bots or channels.

## Capability contract

The values below bind directly to the [machine-readable capability declaration](discord-capabilities.json).

| Capability          | Value           |
| ------------------- | --------------- |
| text                | `True`          |
| title               | `False`         |
| replies             | `"native"`      |
| reactions           | `"native"`      |
| edits               | `"native"`      |
| deletes             | `"native"`      |
| attachments         | `False`         |
| metadata_fields     | `False`         |
| store_and_forward   | `False`         |
| direct_messages     | `False`         |
| channels            | `True`          |
| identity_encryption | `False`         |
| presence            | `False`         |
| topic_rooms         | `False`         |
| mesh_routing        | `False`         |
| priority_delivery   | `False`         |
| max_text_bytes      | `None`          |
| max_text_chars      | `2000`          |
| threads             | `"unsupported"` |
| typing              | `True`          |

The [machine-readable declaration](discord-capabilities.json) is checked
against the real adapter and SDK-free fake. Plain text in allowed guild
channels is supported, and reply relations deliver as native replies with a
destination-scoped fallback. Reactions, edits, deletes, and typing are
native; direct messages, attachments, presence, store-and-forward, and
threads are unsupported. Discord's documented 2,000-character message
budget is enforced before native submission.

The renderer uses [composed source attribution](../routing-delivery.md#1754-renderer-lookup)
when `relay_prefix` is unset. An empty string disables the prefix, and a
nonempty template overrides it. Custom templates may truncate
`sender`, `sender_short`, and `origin_label` by Unicode code point,
for example with `{sender5}`. The renderer binds sends to the
allowlisted channel address. Platform IDs stay in native metadata and
correlation references rather than being inferred from visible text.

## Admission, recovery, and evidence

Fresh ordinary text messages pass through canonical admission; embeds,
attachments, and non-message gateway events do not masquerade as text. The
gateway reconnect resumes pending work and deduplicates inbound events by
native identity. Delivery feedback reports native send acceptance or failure
with the original attempt identity.

`identity_encryption` is false; Discord's native transport does not expose a
MEDRE-verified peer identity. Native acceptance MUST NOT be promoted into
remote recipient delivery or read confirmation.

## Qualification limits

The adapter's owned unit contracts cover SDK-free configuration, addressing,
and fake routing; its pinned-SDK tier covers the hikari client surface.
Independent native peer qualification has not been executed for this adapter.

## Contract floor

These requirements apply to every MEDRE deployment bridging Discord; they
pin admission, suppression, identity, and evidence behavior exactly as the
adapter implements it.

### Native admission

- Ingress accepts only fresh ordinary text `GuildMessageCreateEvent`
  facts. An event is built only when the gateway is ready, the message's
  channel is an allowlisted guild channel, the author is neither a bot nor
  a webhook, and the message content is present; embeds, attachments, and
  non-message gateway events do not masquerade as text.
- An event whose timestamp predates the adapter's start is dropped at
  ingress and never admitted.
- Admission is durable through a bounded ingress queue: the adapter
  retries a deferred durable seam inside a bounded budget and completes
  `admit_inbound`; queue overflow or an event that never admits is
  dropped and counted instead of acknowledged. The native identity
  (adapter, channel, message ID) is the durable idempotency key; a
  duplicate is recorded and dropped.

### Startup suppression

- Readiness is filtered: the adapter marks ingress ready only after the
  gateway start event and a startup validation that every allowlisted
  channel is a guild text channel, and events observed before readiness
  settles are filtered. A startup validation failure is permanent.
- The gateway client owns resume and reconnect; the adapter's watcher
  retires readiness and reports failed health when the gateway
  connection ends abnormally. Discord's gateway does not redeliver
  pre-start channel history, and the adapter declares no store-and-
  forward capability; resumed or replayed gateway facts MUST re-enter
  canonical admission, where the native identity deduplicates them, and
  MUST NOT bypass admission or be replayed outside it.

### Destination and relation identity

- A routable destination is exactly one allowlisted guild channel ID as a
  quoted decimal string. The renderer binds sends to that address, and
  the send response MUST confirm the requested channel before any native
  identity is reported.
- The canonical event's `source_channel_id` is the allowlisted channel
  ID, and `source_native_ref` carries that channel and the native
  message ID with no thread identity; the adapter never reconstructs a
  destination from visible text, mention metadata, or member names.
- Replies, reactions, edits, deletes, and typing are native; native edits
  and deletes require a destination-scoped `bound_owned` target fact.
  Admitted reply relations render as native replies and degrade to the
  destination-scoped fallback when the target is missing. Attachments,
  presence, and store-and-forward are `false`, and threads are
  `"unsupported"`.

### Cancellation, retry, and uncertain outcomes

- Sends run under the 8-second REST deadline and retry once for a
  retryable transport failure (a 5xx response or an underlying timeout or
  connection error). The retry reuses the same nonce, and the nonce is
  derived from the adapter, channel, canonical event ID, delivery plan,
  and rendered text, so a planned send keeps one attempt identity across
  attempts and a changed payload cannot return its predecessor's
  identity.
- A send cancelled after submission reports the original attempt identity
  through the exact-attempt feedback seam with an acceptance-unknown
  outcome and re-raises the cancellation; the attempt MUST NOT be
  replayed blind.
- A rate-limit answer surfaces a transient send error carrying the retry
  delay; a client refusal surfaces a permanent send error; every other
  send failure reports that acceptance is unknown and MUST be inspected
  before replay. The adapter never fabricates a native message ID: a
  response that does not confirm the requested channel fails permanently
  instead of producing an identity.

### Evidence ceiling

- `remote_service` confirmation means Discord's REST API accepted the
  message for the requested guild channel and returned the native
  message ID. It MUST NOT be promoted into recipient delivery or read
  confirmation; the adapter observes no read receipts and reports no
  delivery or read evidence beyond this acceptance.
