# IRC Transport Profile

## Purpose and Role

The IRC adapter is a **session-backed adapter** that connects to one TLS IRC
network through the pinned pydle 1.2.0 client and bridges configured channel
text into the MEDRE canonical event stream. It delivers outbound rendered
payloads as one paced `PRIVMSG` wire line per delivery and reports remote-service
confirmation only from a correlated server echo; every other outcome stays local
transport evidence or a transient failure, never an invented identity.

The adapter delegates the wire client lifecycle to its session; the adapter owns
semantic conversion (tag decode, admission, event publishing) and configuration
validation. Only the client module may import pydle: the session, fakes, and
shared modules run SDK-free.

**Platform identifier:** `irc`

**Delivery boundary:** A server echo that carries the write's correlation tag
and a `msgid` upgrades the handoff to `remote_service` with that `msgid`. A
matched echo without a `msgid`, or an echo window that expires on a live
connection, reports `local_transport` with a note that recipient delivery is
unconfirmed. A socket loss before any correlated echo reports a transient
failure so core retries a line the server may have missed or already
processed. This is an at-least-once duplicate risk, not evidence of a
definitive pre-write refusal. See the contract-floor gap below.

---

## Configuration Fields

| Field                         | Type             | Default      | Description                                                                     |
| ----------------------------- | ---------------- | ------------ | ------------------------------------------------------------------------------- |
| `adapter_id`                  | `str`            | _(required)_ | Unique adapter instance identifier                                              |
| `server`                      | `str`            | _(required)_ | IRC server hostname; TLS is always on                                           |
| `channels`                    | `tuple[str,...]` | _(required)_ | Exact configured channel spellings; the only routable destinations              |
| `port`                        | `int`            | `6697`       | TLS server port                                                                 |
| `nickname`                    | `str`            | `"medre"`    | Bot nickname; a refused nickname without an accepted fallback stops the adapter |
| `fallback_nicknames`          | `tuple[str,...]` | `()`         | Ordered fallbacks tried before the nickname is reported exhausted               |
| `sasl_mechanism`              | `str`            | `"PLAIN"`    | `PLAIN` (username and password) or `EXTERNAL` (TLS client certificate)          |
| `sasl_username`               | `str`            | `""`         | SASL PLAIN account; sensitive deployment state                                  |
| `sasl_password`               | `str`            | `""`         | SASL PLAIN password; sensitive — supply through an environment override         |
| `tls_client_cert`             | `str`            | `""`         | Client certificate path; required together with `tls_client_key` for `EXTERNAL` |
| `tls_client_key`              | `str`            | `""`         | Client key path; sensitive — never exposed in diagnostics/logs/errors           |
| `connect_timeout_seconds`     | `float`          | `30.0`       | Bounded startup time for the connection, SASL, and the first channel joins      |
| `reconnect_delay_seconds`     | `float`          | `5.0`        | Base delay of the bounded reconnect and join-retry backoff                      |
| `reconnect_max_delay_seconds` | `float`          | `60.0`       | Backoff ceiling                                                                 |
| `send_timeout_seconds`        | `float`          | `8.0`        | Bound for a pace slot and the write; the echo window is separate                |
| `send_pace_seconds`           | `float`          | `1.0`        | Minimum spacing between outbound wire lines                                     |
| `echo_window_seconds`         | `float`          | `5.0`        | How long a write waits for its correlated echo                                  |
| `max_text_bytes`              | `int`            | `400`        | UTF-8 byte budget for outbound bodies inside the 512-byte wire line             |
| `inbound_queue_size`          | `int`            | `100`        | Bounded ingress queue depth; overflow drops with a counted warning              |
| `origin_label`                | `str`            | `""`         | Platform-neutral operator-defined source label for relay prefixes               |
| `relay_prefix`                | `str \| None`    | `None`       | Composed attribution by default, empty to disable, or a strict custom template  |

Channel names occupy at most 50 UTF-8 bytes. A body that no longer fits the
512-byte wire line is refused before any write; the renderer truncates to the
configured budget first, so only mis-sized raw deliveries hit that refusal.

---

## Conversation Contexts

Inbound and outbound contexts are the configured channels, compared through
RFC 1459 case folding. The adapter accepts servers advertising `rfc1459` or
`ascii` case mapping in ISUPPORT and refuses any other advertised mapping at
registration; identity always folds with RFC 1459 rules — the conservative
choice, since RFC 1459 merges at least as much as ASCII, so two distinct
server-side channels on an ASCII network can alias into one adapter-side
channel but one server-side channel can never split. Configuration validation
refuses two allowlist entries that fold to one identity, and an outbound
write keeps the configured spelling of the matched channel, so an aliased
twin can only supply inbound text under the configured channel's identity.
Outbound delivery is gated per destination: a refused or kicked channel is
retried at a bounded rate while channels that are still joined keep relaying,
and a delivery aimed at the unjoined channel is refused transiently. Only
joined channels supply ingress, and only channel `PRIVMSG` facts in the
configured list are admitted.

---

## Capabilities

The renderer and delivery gate use the configured `max_text_bytes` budget.
The adapter declares that effective configured budget in its capability and
health result (400 UTF-8 bytes by default), bounded by the 440-byte hard wire
ceiling.

Machine-readable capability declaration: [`irc-capabilities.json`](irc-capabilities.json)

> Capability levels map to the CapabilityLevel type alias (adapter-runtime.md §6.2):
> `"native"` = `TRUE`, `"fallback"` = degraded inline text, and
> `"unsupported"` = `FALSE`.

| Capability          | Value           |
| ------------------- | --------------- |
| text                | `True`          |
| title               | `False`         |
| replies             | `"fallback"`    |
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
| max_text_bytes      | `400`           |
| max_text_chars      | `None`          |
| threads             | `"unsupported"` |
| typing              | `False`         |

---

The configured default text budget is 400 UTF-8 bytes; the hard body ceiling
is 440 bytes inside the IRC line limit. Capability and health results report
the effective configured budget within that ceiling.

## Protocol Boundaries

TLS with system-trust verification is unconditional on every connection.
Authentication is SASL PLAIN or SASL EXTERNAL; an authentication or TLS
identity failure is terminal — no replacement, health `failed`, and start
raises the operator-facing reason. The adapter accumulates multi-line
`CAP LS 302` listings before requesting capabilities, re-requests SASL alone
when a combined capability request is refused, and never lets a refused
optional capability stop startup; `sasl` is the only required capability.

Every wire line is bounded: channel lines enter a bounded queue that drops
with a counted warning instead of applying backpressure to the socket, and a
slow durable seam can only fill that queue. Own lines and CTCP payloads
(including `ACTION`) are filtered before admission and never consume queue
capacity. A present but unusable `server-time` tag is counted in diagnostics
while the line is admitted on the session clock; pre-start server-timestamped
history is durably suppressed rather than routed. Replayed identities — a
server `msgid`, or the same wire line under a usable server timestamp — are
dropped and counted; without either fact a fresh identity is allocated and
replay deduplication is not guaranteed.

A kick triggers exactly one immediate rejoin; a refusal hands the channel to
the bounded join retries. If the server refuses every configured channel
before startup completes, the adapter fails the open permanently instead of
entering the degraded retry state. The bridge never relays its own lines back,
and private messages, attachments, edits, reactions, CTCP, and history
catch-up stay outside this release.

## Status and qualification limits

The adapter package is published as `medre-adapter-irc` 0.3.1 on the package
index, and `medre adapters install irc` resolves it like the other adapters.
The adapter's owned suites cover SDK-free configuration and contract behavior
plus the pinned pydle 1.2.0 surface against the adapter's in-repo fake IRC
server, and the released-core route lane qualifies both directions against
that fake. Qualification against a real TLS IRC service with an independent
recipient is a release requirement that has not been executed.

## Contract floor

These requirements apply to every MEDRE deployment bridging IRC; they pin
admission, suppression, identity, and evidence behavior exactly as the
adapter implements it.

### Native admission

- Only channel `PRIVMSG` facts whose target folds (RFC 1459) onto exactly
  one configured channel and whose channel the adapter has joined are
  admitted; private messages and unjoined or unconfigured targets never
  become canonical events.
- Own lines and CTCP payloads (including `ACTION`) are filtered before the
  bounded ingress queue and re-checked at the admission boundary; they
  never consume queue capacity, and the bridge never relays its own lines
  back.
- A present but unusable `server-time` tag is counted in diagnostics while
  the line is admitted on the session clock.
- Admission is durable through the bounded queue, which drops with a
  counted warning instead of applying backpressure to the socket. The
  native identity (adapter, channel, message ID) is the durable
  idempotency key: a replayed identity is dropped and counted, never
  admitted twice.

### Startup suppression

- A server-timestamped fact whose timestamp predates the adapter's start —
  for example pre-start channel history the server replays around
  registration — is durably suppressed rather than routed: it is recorded
  with `history` provenance and a suppressed work status, and it MUST NOT
  reach routing.
- A replayed line is dropped and counted when it carries a server `msgid`
  or when the same wire line recurs under a usable server timestamp, which
  derives a deterministic identity from the channel, nick, text, and
  timestamp. Without either fact the adapter allocates a fresh identity, so
  replay deduplication is not guaranteed. Backlogged native facts MUST NOT
  bypass admission or be replayed outside it.

### Destination and relation identity

- A routable destination is exactly one configured channel spelling;
  configuration refuses two entries that fold to the same identity, and an
  outbound write keeps the configured spelling of the matched channel, so
  an aliased twin channel can only supply inbound text under the
  configured channel's identity.
- The canonical event's `source_channel_id` is the configured spelling, and
  `source_native_ref` carries that channel and the line's native message
  identity — the server `msgid` when present — with no thread identity; the
  adapter never reconstructs a destination from visible text or prefix
  parsing.
- Inbound IRC text carries no relations. Outbound replies render as
  inline text (`"fallback"`), not native IRC replies. Reactions, edits,
  deletes, attachments, and typing remain unsupported.
- Delivery is gated per destination: an unjoined configured channel is
  refused transiently while joined channels keep relaying.

### Cancellation, retry, and uncertain outcomes

- Cancellation is cooperative and bounded: lifecycle stop runs under its
  stop timeout, a pace slot plus write under `send_timeout_seconds`, and
  the echo wait under `echo_window_seconds`.
- A correlated server echo carrying a `msgid` upgrades the handoff to
  `remote_service` with that `msgid`; a matched echo without a `msgid`, or
  an echo window that expires on a live connection, reports
  `local_transport` with a note that recipient delivery is unconfirmed; a
  socket loss before any correlated echo reports a transient failure so
  core retries a line the server may have missed or already processed.
  A drain failure after a transport write is also currently retryable.
  These paths do not establish native idempotency and are a known gap
  against the shared requirement to fence uncertain handoffs.
- A send cancelled after the transport write reports an exact-attempt
  checkpoint carrying whatever echo evidence was observed — a correlated
  `msgid` when present, local-transport evidence otherwise — and re-raises
  the cancellation; an observed write MUST NOT be represented as definitely
  unsent. The cancellation checkpoint is distinct from the uncertain
  transport-failure paths described above.
- The adapter never invents a native identity: only a correlated echo
  yields a native message ID.

### Evidence ceiling

- `remote_service` means the server echoed the write with a `msgid`;
  `local_transport` means only that the write reached the transport.
  Neither level reports recipient delivery, per-recipient read state, or
  channel history, and the adapter states unconfirmed recipient delivery
  whenever the echo carries no `msgid`. Evidence beyond this tier — a real
  TLS IRC service with an independent recipient — stays outside the
  exercised evidence.
