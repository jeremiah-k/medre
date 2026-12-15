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

## Contract floor

Session contract-floor requirements apply to every MEDRE deployment that runs
the Session adapter, prototype status included.

### Native admission

- Ingress accepts exactly two native shapes: one decrypted swarm text message
  (swarm `hash`, namespace, envelope `timestamp_ms`, wire `sender`, body)
  retrieved from a configured namespace on behalf of an allowlisted peer, and
  one signed Community post from a settled page of a configured invitation
  URL. Every other shape (typing indicators, receipts, unsends, request
  responses, non-text records) MUST be counted as observed, never admitted.
- The adapter MUST refuse to start without MEDRE durable ingress and
  checkpoint seams; no non-durable ingress mode exists for this adapter.
- The swarm message `hash` is the native identity: it is the only message
  component of the canonical event ID and the durable dedup key, so a
  redelivered or re-retrieved message MUST resolve to one admitted event.
- Each retrieved message MUST end admitted, counted as a duplicate, filtered,
  or observed before the namespace cursor may advance. Sync copies of this
  account's own sends, unallowlisted senders, empty bodies, and envelope
  timestamps outside the representable range MUST be counted as filtered
  observations and never admitted; an admission failure MUST leave the
  cursor untouched so the swarm re-delivers the batch.

### Startup suppression

- Session declares `store_and_forward`; the adapter intentionally applies no
  wall-clock startup baseline. Retrieval resumes at the adapter-owned durable
  per-namespace cursor, and the first settled window without one is admitted
  with `recovered` provenance.
- The durable checkpoint MUST advance only to the last observed hash of a
  settled batch (every message admitted, duplicated, filtered, or observed as
  non-text) and MUST record the account identity; room checkpoints MUST
  additionally bind the room origin and server key. A checkpoint bound to a
  different identity MUST be refused rather than resumed.
- A record the client cannot settle MUST stop the settled prefix: the window
  re-retrieves until the record expires from the swarm store, and no
  historical or backlogged native fact MAY bypass durable admission or be
  replayed past the dedup identity.

### Destination and relation identity

- `dest_channel` MUST be the exact configured peer Session ID or the
  configured Community invitation URL spelling. The adapter MUST NOT declare
  or accept a structured `session_id` or `community` destination kind, and
  MUST refuse delivery to an unallowlisted peer or unconfigured room as a
  permanent error.
- Durable event identity, `source_channel_id`, and the native channel
  reference MUST fold the peer Session ID (or Community origin, token, and
  server key) to one canonical lowercase key, so a case-only allowlist
  re-spelling cannot fork identity or double-admit replayed messages.
- Replies, threads, reactions, edits, and deletes are `unsupported`; the
  adapter MUST NOT fabricate relations, target references, or native IDs from
  message text, sender labels, or metadata.

### Cancellation, retry, and uncertain outcomes

- A send budget is bounded by `send_timeout_seconds`; once the worker claims
  a blocking submission it cannot be cancelled, so a wait that ends before
  settlement MUST be classified as an uncertain outcome, MUST NOT be
  transparently retried, and MUST surface as a non-transient send error.
- Cancellation MUST propagate with any settled receipt, and exact-attempt
  delivery feedback MUST persist the swarm-assigned hash or room post ID as
  acceptance, or record the outcome as explicitly unknown before replay is
  considered.
- A submission the worker retired before reaching MUST stay retryable,
  because nothing was sent; send receipts MUST carry the swarm-assigned or
  server-assigned native ID, and no native ID MAY be invented.

### Evidence ceiling

- Peer handoff confirmation is `remote_service`: the message is stored on the
  recipient's swarm store and the room server accepted the post. Neither is
  recipient delivery, presence, or read evidence, and no such claim MAY be
  derived from a settled send receipt.
- The SDK lane speaks direct storage-node RPCs, not the official client's
  onion-request transport, and Community signing and server verification do
  not imply anonymity or end-to-end bridge confidentiality; SDK-free
  conversion, SDK, service, and native-network observations MUST stay
  separately labeled.
- Session remains an unreleased prototype outside the curated compatibility
  manifest: no release, registration, or native qualification claim is made
  here.
