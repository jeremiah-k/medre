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
| replies             | `"unsupported"` |
| reactions           | `"unsupported"` |
| edits               | `"unsupported"` |
| deletes             | `"unsupported"` |
| attachments         | `False`         |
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
| typing              | `False`         |

The [machine-readable declaration](telegram-capabilities.json) is checked
against the real adapter and SDK-free fake. Plain text in allowed chats and
forum topics is supported. Replies, reactions, edits, deletes, attachments,
typing, presence, and store-and-forward are unsupported. Telegram's documented
4,096-character message budget is enforced before native submission.

The renderer uses [composed source attribution](../routing-delivery.md#1754-renderer-lookup)
when `relay_prefix` is unset. An empty string disables the prefix, and a
nonempty template overrides it. Custom templates may truncate
`sender`, `sender_short`, and `origin_label` by Unicode code point,
for example with `{sender5}`. The renderer binds sends to the
allowlisted chat or topic address. Platform IDs stay in native metadata and
correlation references rather than being inferred from visible text.

## Admission, recovery, and evidence

Fresh ordinary text messages pass through canonical admission; captions,
media, and service updates do not masquerade as text. Telegram retains pending
updates for up to 24 hours, so restart receives retained updates again and
deduplicates them by native identity. Delivery feedback reports native send
acceptance or failure with the original attempt identity.

`identity_encryption` is false; Telegram's native chat encryption metadata
does not establish a MEDRE-verified peer identity. Native acceptance MUST NOT
be promoted into remote recipient delivery or read confirmation.

## Qualification limits

The adapter's owned unit contracts cover SDK-free configuration, addressing,
and fake routing; its pinned-SDK tier covers the aiogram client surface.
Independent native peer qualification has not been executed for this adapter.
