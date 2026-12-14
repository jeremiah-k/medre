# Session transport profile (prototype)

Session is an unreleased provider, not part of the curated compatibility
snapshot. This profile describes its peer-only sample configuration, not a
claim of live qualification or distribution availability. The shared `SS`
origin code identifies Session as a source on builds containing the core
attribution change. Older core builds omit the unknown origin code; a
destination renderer must not substitute its own transport tag.

Machine-readable capability declaration: [`session-capabilities.json`](session-capabilities.json).

## Capabilities

| Capability        | Value           |
| ----------------- | --------------- |
| text              | `True`          |
| direct_messages   | `True`          |
| channels          | `False`         |
| topic_rooms       | `False`         |
| replies           | `"unsupported"` |
| threads           | `"unsupported"` |
| reactions         | `"unsupported"` |
| edits             | `"unsupported"` |
| deletes           | `"unsupported"` |
| attachments       | `False`         |
| store_and_forward | `True`          |
| max_text_bytes    | `8192`          |
| typing            | `False`         |

Configured Community rooms enable the channel and room capabilities. Peer-only
and room-only instances expose only their configured conversation kinds. The
reported UTF-8 budget follows `max_text_bytes`; the renderer includes relay
attribution in that bound. No richer relation, attachment, typing or recipient
read capability is implied by the native network.

## Admission and delivery

Routes use the configured peer Session ID or Community invitation URL as
`dest_channel`. The adapter does not declare a structured `session_id` or
`community` destination kind. The provider owns its per-namespace peer and
per-room Community checkpoints; they advance only after durable admission or
an explicit skip supported by the native observation. Swarm storage and room
server acceptance are `remote_service` handoff evidence, not recipient receipt
or read confirmation. Unknown send acceptance must not be blindly replayed.

## Qualification boundary

The Session SDK lane uses direct storage-node RPCs, not the official client's
onion-request transport. The pinned SDK's transport security limitations must
remain explicit; Community signing and server verification do not imply
anonymity or end-to-end bridge confidentiality. A released provider selection
requires exact SDK, configuration and native endpoint qualification. See the
provider's own setup and Communities documentation for deployment limits.
