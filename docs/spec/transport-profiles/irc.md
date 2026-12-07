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
failure so core retries a line the server may have missed.

---

## Configuration Fields

| Field                       | Type             | Default      | Description                                                                          |
| --------------------------- | ---------------- | ------------ | ------------------------------------------------------------------------------------ |
| `adapter_id`                | `str`            | _(required)_ | Unique adapter instance identifier                                                    |
| `server`                    | `str`            | _(required)_ | IRC server hostname; TLS is always on                                                 |
| `channels`                  | `tuple[str,...]` | _(required)_ | Exact configured channel spellings; the only routable destinations                    |
| `port`                      | `int`            | `6697`       | TLS server port                                                                       |
| `nickname`                  | `str`            | `"medre"`    | Bot nickname; a refused nickname without an accepted fallback stops the adapter       |
| `fallback_nicknames`        | `tuple[str,...]` | `()`         | Ordered fallbacks tried before the nickname is reported exhausted                     |
| `sasl_mechanism`            | `str`            | `"PLAIN"`    | `PLAIN` (username and password) or `EXTERNAL` (TLS client certificate)                |
| `sasl_username`             | `str`            | `""`         | SASL PLAIN account; sensitive deployment state                                        |
| `sasl_password`             | `str`            | `""`         | SASL PLAIN password; sensitive — supply through an environment override               |
| `tls_client_cert`           | `str`            | `""`         | Client certificate path; required together with `tls_client_key` for `EXTERNAL`       |
| `tls_client_key`            | `str`            | `""`         | Client key path; sensitive — never exposed in diagnostics/logs/errors                 |
| `connect_timeout_seconds`   | `float`          | `30.0`       | Bounded startup time for the connection, SASL, and the first channel joins            |
| `reconnect_delay_seconds`   | `float`          | `5.0`        | Base delay of the bounded reconnect and join-retry backoff                            |
| `reconnect_max_delay_seconds` | `float`        | `60.0`       | Backoff ceiling                                                                       |
| `send_timeout_seconds`      | `float`          | `8.0`        | Bound for a pace slot and the write; the echo window is separate                      |
| `send_pace_seconds`         | `float`          | `1.0`        | Minimum spacing between outbound wire lines                                           |
| `echo_window_seconds`       | `float`          | `5.0`        | How long a write waits for its correlated echo                                        |
| `max_text_bytes`            | `int`            | `440`        | UTF-8 byte budget for outbound bodies inside the 512-byte wire line                   |
| `inbound_queue_size`        | `int`            | `100`        | Bounded ingress queue depth; overflow drops with a counted warning                    |
| `origin_label`              | `str`            | `""`         | Platform-neutral operator-defined source label for relay prefixes                     |
| `relay_prefix`              | `str \| None`    | `None`       | Composed attribution by default, empty to disable, or a strict custom template        |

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

The configured `max_text_bytes` budget is exposed to planning and health; the
declared value describes the default instance.

Machine-readable capability declaration: [`irc-capabilities.json`](irc-capabilities.json)

> Capability levels map to the CapabilityLevel type alias (adapter-runtime.md §6.2):
> `"native"` = `TRUE`, `"fallback"` = degraded inline text, and
> `"unsupported"` = `FALSE`.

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

---

The configured default text budget is 440 UTF-8 bytes inside the IRC line
limit. The capability profile describes that default instance budget; an
explicit configuration override is reflected in runtime capabilities.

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

The adapter package is unreleased: its distribution is not on any package
index, and no `medre adapters install` alias exists for it yet. Install it
from its repository checkout alongside core. The adapter's owned suites cover
SDK-free configuration and contract behavior plus the pinned pydle 1.2.0
surface against the adapter's in-repo fake IRC server, and the released-core
route lane qualifies both directions against that fake. Qualification against
a real TLS IRC service with an independent recipient is a release requirement
that has not been executed.
