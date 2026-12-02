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
| mesh_routing        | `False`         |
| priority_delivery   | `False`         |
| max_text_bytes      | `None`          |
| max_text_chars      | `2000`          |
| threads             | `"unsupported"` |
| typing              | `False`         |

The [machine-readable declaration](discord-capabilities.json) is checked
against the real adapter and SDK-free fake. Plain text in allowed guild
channels is supported. Replies, reactions, edits, deletes, direct messages,
attachments, typing, presence, and store-and-forward are unsupported.
Discord's documented 2,000-character message budget is enforced before native
submission.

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
