# IRC Transport Profile

## Role and addressing

The IRC adapter bridges plain-text channel messages over one IRC network
through the pinned pydle client. MEDRE owns one network connection per
adapter instance, always encrypted with TLS (port 6697 when unset) and
authenticated through SASL: PLAIN with an account name and a password
supplied through the bridge environment, or EXTERNAL with a TLS client
certificate. Routes use exact IRC channel names (`#medre`) from the
configured channel list; nothing outside the list is routable, and channel
comparison folds case per RFC 1459 so two spellings cannot alias one
channel past routing. NickServ identification is not part of the contract;
operators register accounts themselves.

Network registration, channel invitation or registration, and credential
distribution are explicit operator actions documented by the adapter's
setup guide. Startup does not create accounts or join unconfigured
channels; one client connection serves one network.

## Capability contract

The values below bind directly to the [machine-readable capability declaration](irc-capabilities.json).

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
| max_text_bytes      | `440`           |
| max_text_chars      | `None`          |
| threads             | `"unsupported"` |
| typing              | `False`         |

The [machine-readable declaration](irc-capabilities.json) is checked
against the real adapter and SDK-free fake. Plain text in configured
channels is supported. Replies, reactions, edits, deletes, attachments,
typing, presence, direct messages, and store-and-forward are unsupported.
The adapter declares 440 body bytes as the ceiling on the line text the
bridge itself writes — the relay attribution prefix plus the message body
of one outbound message — so that the client tag, `PRIVMSG`, the longest
configured channel name, and the line terminator still fit IRC's 512-byte
wire budget. The service prepends the sending user's `nick!user@host`
prefix when it relays the line, so the relayed wire line is longer than
what the bridge wrote; the ceiling bounds the bridge's own writing, and
the renderer honors the configured `max_text_bytes` within it.

The renderer composes cross-transport attribution from the shared relay
prefix variables, tagging foreign origins with their two-letter origin
code, and prefers the server-provided timestamp when one is available.
The bridge never relays its own echoed lines back into the pipeline.

## Admission, recovery, and evidence

Ordinary channel text passes through canonical admission; notices, CTCP
messages, and history catch-up do not masquerade as text. IRC offers no
delivery receipts: a completed `PRIVMSG` submission is the only native
fact, and automatic reconnection with bounded backoff never replays
outbound text after a disconnect. An authentication failure stops the
adapter with an operator-facing reason instead of retrying.

`identity_encryption` is false; SASL authentication and TLS do not
establish a MEDRE-verified peer identity for channel traffic. Native
channel submission MUST NOT be promoted into remote recipient delivery or
read confirmation.

## Qualification limits

A chat-service qualification exercised the bridge against a real IRC
network service on loopback over TLS with SASL PLAIN, the service build
pinned by content digest. An independent pydle counterpart client — not
the bridge and not a fixture — observed plain text in both directions, the
handoff receipt carried by the server-assigned message reference tag on
the bridge's own echo, an unlisted channel staying unbridged, a restart
against the same store neither replaying nor duplicating delivered text,
and one bounded reconnect after the service tore the bridge's connection
down. At the declared byte ceiling the service relayed every byte the
bridge wrote, for a 400-byte and a 440-byte text, and it acknowledged
every capability the adapter requests. Every runtime stop ended cleanly,
and no credential reached the support bundle or anything the campaign
recorded.

The adapter's owned unit contracts cover SDK-free configuration,
addressing, and fake routing; the pinned-SDK tier covers the pydle client
surface against a local fake IRC server. A public network and sustained
operation remain outside the qualified scope.
