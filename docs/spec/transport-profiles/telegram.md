# Telegram Transport Profile

## Role and addressing

The Telegram adapter bridges plain-text chat and forum-topic messages through
the pinned official aiogram long poller. MEDRE owns one bot token per adapter
instance, supplied through the bridge environment. Routes use an exact quoted
chat ID as a decimal channel string, or `CHAT_ID/TOPIC_ID` for a forum topic.
Only allowlisted chats and topics are routable; group migrations to a
supergroup require replacing the address before further sends.

Bot creation with BotFather and chat discovery are explicit operator actions
documented by the adapter's setup guide. Startup does not create bots or
webhooks; one long poller serves one bot token.

## Capability contract

The values below bind directly to the [machine-readable capability declaration](telegram-capabilities.json).

| Capability          | Value           |
| ------------------- | --------------- |
| text                | `True`          |
| title               | `False`         |
| replies             | `"native"`      |
| reactions           | `"native"`      |
| edits               | `"fallback"`    |
| deletes             | `"unsupported"` |
| attachments         | `True`          |
| metadata_fields     | `False`         |
| store_and_forward   | `False`         |
| direct_messages     | `True`          |
| channels            | `True`          |
| identity_encryption | `False`         |
| presence            | `False`         |
| topic_rooms         | `True`          |
| mesh_routing        | `False`         |
| priority_delivery   | `False`         |
| max_text_bytes      | `None`          |
| max_text_chars      | `4096`          |
| threads             | `"unsupported"` |
| typing              | `True`          |

The [machine-readable declaration](telegram-capabilities.json) is checked
against the real adapter and SDK-free fake. Plain text in allowed chats and
forum topics is supported. Replies and reactions relay natively, edits relay
as inline fallback text, and the typing sink relays transient activity;
deletes, presence, and store-and-forward are unsupported. Telegram's
documented 4,096-character message budget is enforced before native
submission.

`attachments: True` means Telegram participates in the generic durable
attachment relay: a photo, video, animation, audio, voice, video note, or
document admits as a `message.file` event, and the Bot API download of its
bytes runs under the runtime attachment budgets
([configuration.md §2.6](../configuration.md#26-attachmentconfig),
[event-model.md §5.5](../event-model.md#55-messagefile-attachment-descriptor)).
Outbound media sends the retained bytes as a photo or document. The Bot
API's own 20 MB `getFile` download ceiling surfaces as the honest
`oversized` descriptor, a caption is budgeted to the documented 1,024
characters, and album members arrive as one event each, sharing the native
media-group id. With the feature disabled, media carries honest unavailable
descriptors and no bytes are fetched or sent.

The renderer uses [composed source attribution](../routing-delivery.md#1754-renderer-lookup)
when `relay_prefix` is unset. An empty string disables the prefix, and a
nonempty template overrides it. Custom templates may truncate
`sender`, `sender_short`, and `origin_label` by Unicode code point,
for example with `{sender5}`. The renderer binds sends to the
allowlisted chat or topic address. Platform IDs stay in native metadata and
correlation references rather than being inferred from visible text.

## Admission, recovery, and evidence

Fresh ordinary text and media messages pass through canonical admission;
service updates do not masquerade as either. A media message admits as a
`message.file` event carrying its caption and declared descriptor. Telegram
retains pending updates for up to 24 hours, so restart receives retained
updates again and deduplicates them by native identity. Delivery feedback
reports native send acceptance or failure with the original attempt identity.

`identity_encryption` is false; Telegram's native chat encryption metadata
does not establish a MEDRE-verified peer identity. Native acceptance MUST NOT
be promoted into remote recipient delivery or read confirmation.

## Qualification limits

The adapter's owned unit contracts cover SDK-free configuration, addressing,
and fake routing; its pinned-SDK tier covers the aiogram client surface.
Independent native peer qualification has not been executed for this adapter.

## Contract floor

These requirements apply to every MEDRE deployment bridging Telegram; they
pin admission, suppression, identity, and evidence behavior exactly as the
adapter implements it.

### Native admission

- The long poller subscribes to `message` updates alone. An update is
  admitted only when it carries a `Message` with chat type `private`,
  `group`, or `supergroup`, a human sender that is neither a bot nor the
  bridged bot itself, and either a present `text` field or a decodable
  primary media item; service updates do not masquerade as either. A media
  message admits as a `message.file` event with the declared descriptor and
  its caption, and an album member keeps its native media-group id.
- The message address — `CHAT_ID` or `CHAT_ID/TOPIC_ID` in canonical
  decimal form — MUST match the configured allowlist exactly; a message
  outside the allowlist is ignored and never becomes a canonical event. A
  topic message without a usable topic identity is not admitted.
- Admission is durable: the ingress callback completes `admit_inbound`
  before the poller advances its confirmation offset, so an interrupted
  lifecycle leaves the update pending on Telegram's servers instead of
  losing it. The native identity (adapter, chat, message ID) is the
  durable idempotency key; a duplicate raises `DuplicateEventError`,
  which the adapter drops.

### Startup suppression

- No poll offset checkpoint persists across restarts. Telegram retains
  pending updates server-side (up to 24 hours), so startup receives
  retained updates again and every one of them MUST re-enter the same
  canonical admission path; backlogged native facts MUST NOT bypass
  admission or be replayed outside it.
- A retained update whose timestamp predates the adapter's start is
  admitted with recovered provenance for continuity and still
  deduplicates by native identity, so a replay cannot create a second
  event, a second work item, or duplicate routing.

### Destination and relation identity

- A routable destination is exactly one allowlisted address: `CHAT_ID` as
  a decimal string, or `CHAT_ID/TOPIC_ID` for a forum topic. The renderer
  binds sends to that address, and the send response MUST confirm the
  requested chat and topic before any native identity is reported.
- The canonical event's `source_channel_id` is the allowlisted address
  form, and `source_native_ref` carries the chat as `native_channel_id`,
  the native message ID as `native_message_id`, and, for a forum topic,
  the topic as `native_thread_id`; the adapter never reconstructs a
  destination from visible text or sender metadata.
- Replies, reactions, and edits are admitted as canonical relations: an
  inbound reply carries its native reply target, an edited message
  publishes a `message.edited` event with an `edit` relation, and a
  reaction publishes its reaction event. Deletes stay capability-gated
  off (`"unsupported"`), and a media message admits as a `message.file`
  event whose bytes are retained only while the runtime attachment
  policy is enabled.
- The typing sink relays transient chat actions (`typing` is `true`).

### Cancellation, retry, and uncertain outcomes

- Cancellation is cooperative and bounded: lifecycle stop runs under its
  stop timeout, and every send runs under the 8-second send deadline.
- A send cancelled after submission reports the original attempt identity
  through the exact-attempt feedback seam with an acceptance-unknown
  outcome and re-raises the cancellation; the attempt MUST NOT be
  replayed blind.
- Telegram's `RetryAfter` answer surfaces a transient send error carrying
  the requested delay; a rejected message surfaces a permanent error; a
  group migration surfaces a permanent error naming the replacement chat
  ID. Every other send failure reports that acceptance is unknown and
  MUST be inspected before replay.
- The adapter never fabricates a native message ID: a response that does
  not confirm the requested chat or topic fails permanently instead of
  producing an identity.

### Evidence ceiling

- `remote_service` confirmation means the Bot API accepted the send for
  the requested chat or topic and returned the native message ID. It MUST
  NOT be promoted into recipient delivery or read confirmation; the
  adapter observes no read receipts and reports no delivery or read
  evidence beyond this acceptance.
