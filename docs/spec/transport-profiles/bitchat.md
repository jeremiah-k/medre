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
channel is supported. Replies, reactions, edits, deletes, attachments,
typing, presence, direct messages, and store-and-forward are unsupported.
The backend's 32 KiB public-body bound bounds the application text budget;
the renderer truncates within the configured budget before submission.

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
[tested LitChat revision and Android interoperability](https://github.com/jeremiah-k/medre-adapter-bitchat/blob/88f8789690de3318259e9bd50aa87857095f7726/docs/BACKEND.md).
Physical BLE recipient evidence applies to the specific builds and peers observed.
