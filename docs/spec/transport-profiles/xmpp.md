# XMPP Transport Profile

## Purpose and Role

The XMPP adapter is a **hybrid adapter** that connects to an XMPP server through Slixmpp and bridges direct conversations and multi-user chat rooms into the MEDRE canonical event stream. It delivers outbound rendered payloads as message bodies and reports local stream acceptance without claiming server or recipient delivery.

The adapter delegates the SDK client lifecycle to its session; the adapter owns semantic conversion (codec decode, admission, event publishing) and configuration validation.

Session phases track native ownership separately from health. Shutdown MUST use
one deadline for cleanup-lock acquisition and owned work. Failed native cleanup
MUST retain the connection and session, reject reconnect/reuse and fresh ingress,
and allow an explicit stop retry. Startup cancellation MUST propagate despite
cleanup failure; invalid stop budgets MUST leave health observation unchanged.
A callback already in progress remains owned until it settles, even when it
suppresses cancellation.

**Platform identifier:** `xmpp`

**Delivery boundary:** Delivery status reflects local stream handoff only; server acceptance, recipient delivery and read state are separate.

---

## Configuration Fields

| Field                     | Type             | Default      | Description                                                                 |
| ------------------------- | ---------------- | ------------ | --------------------------------------------------------------------------- |
| `adapter_id`              | `str`            | _(required)_ | Unique adapter instance identifier                                          |
| `jid`                     | `str`            | `""`         | Bot account JID (an optional resource suffix selects the bot's resource)    |
| `password`                | `str`            | `""`         | Account password; sensitive — never exposed in diagnostics/logs/errors      |
| `rooms`                   | `tuple[str,...]` | `()`         | Bare JIDs of multi-user chat rooms to join and relay                        |
| `peers`                   | `tuple[str,...]` | `()`         | Bare JIDs of direct conversations allowed to relay                          |
| `allowed_attachment_hosts` | `tuple[str,...]` | `()`         | Exact lowercase hosts allowed to serve inbound attachment references; empty keeps public hosts only |
| `nickname`                | `str`            | `"medre"`    | Room nickname used when joining                                             |
| `host`                    | `str \| None`    | `None`       | Server host override; supply `port` together with it, omit both for DNS SRV |
| `port`                    | `int \| None`    | `None`       | Server port for the host override                                           |
| `connect_timeout_seconds` | `float`          | `30.0`       | Bounded startup time for the connection and room joins                      |
| `reconnect_delay_seconds` | `float`          | `5.0`        | Positive delay between reconnection attempts                                |
| `max_text_bytes`          | `int`            | `16384`      | UTF-8 byte budget for outbound message bodies                               |
| `inbound_queue_size`      | `int`            | `100`        | Bounded ingress queue depth                                                 |
| `origin_label`            | `str`            | `""`         | Platform-neutral operator-defined source label for relay prefixes           |
| `metadata_embedding`      | `bool`           | `True`       | Carry structured MEDRE relay context where the native stanza permits it     |
| `relay_prefix`            | `str \| None`    | `None`       | Composed attribution by default, empty to disable, or a strict template     |

Configured room and peer JIDs must already be **case-folded** (RFC 7622 preparation): servers deliver prepared addresses, and validation rejects ASCII uppercase so a mixed-case conversation cannot silently drop inbound traffic.

---

## Conversation Contexts

Inbound source contexts are exact bare JIDs: a room's bare JID for multi-user chat (occupant identities are retained on the event), and a peer's bare JID for direct conversations. Room and peer sets must be disjoint. Outbound destinations use the same bare-JID form.

---

## Capabilities

Each instance exposes its configured `max_text_bytes` budget to planning and health.

Machine-readable capability declaration: [`xmpp-capabilities.json`](xmpp-capabilities.json)

> Capability levels map to the CapabilityLevel type alias (adapter-runtime.md §6.2):
> `"native"` = `TRUE`, `"fallback"` = degraded inline text, and
> `"unsupported"` = `FALSE`.

| Capability          | Value                                                                                      |
| ------------------- | ------------------------------------------------------------------------------------------ |
| text                | `True`                                                                                     |
| title               | `False`                                                                                    |
| replies             | `"native"` (destination-scoped XEP-0461 replies; unknown targets retain readable fallback) |
| threads             | `"fallback"`                                                                               |
| reactions           | `"unsupported"`                                                                            |
| edits               | `"unsupported"`                                                                            |
| deletes             | `"unsupported"`                                                                            |
| attachments         | `True`                                                                                     |
| metadata_fields     | `True`                                                                                     |
| store_and_forward   | `False`                                                                                    |
| direct_messages     | `True`                                                                                     |
| channels            | `True`                                                                                     |
| identity_encryption | `False`                                                                                    |
| typing              | `True`                                                                                     |
| presence            | `False`                                                                                    |
| topic_rooms         | `True`                                                                                     |
| mesh_routing        | `False`                                                                                    |
| priority_delivery   | `False`                                                                                    |

---

The configured default text budget is 16,384 UTF-8 bytes. The capability
profile describes that default instance budget; an explicit configuration
override is reflected in runtime capabilities.

## Protocol Boundaries

Room reply targets use trusted room-issued XEP-0359 IDs. Outbound room messages
use bounded own-echo correlation to retain that native identity; an unavailable
echo leaves the reference absent without changing successful local handoff into
a retry. XEP-0428 compatibility quotes use Unicode code-point ranges. Neither a
room echo nor native reply support establishes recipient delivery or threading.

XEP-0085 chat states are treated as ephemeral activity rather than durable messages.
Typing forwarding is explicitly opt-in through the bounded [transient activity
contract](../transient-typing.md), with negotiated direct peers and configured rooms. It
does not confer full presence or delivery evidence. The adapter does not forward read
receipts, OMEMO content, native edits or deletes, archives, or puppeting;
each of those requires its own negotiation, expiry, evidence and ownership decisions and
is out of scope for the text bridge.

Attachments ride bounded HTTP(S) transfers only. Inbound media is one
XEP-0066 out-of-band reference whose bytes fetch under the runtime
attachment budgets
([configuration.md §2.6](../configuration.md#26-attachmentconfig),
[event-model.md §5.5](../event-model.md#55-messagefile-attachment-descriptor)).
The reference's host must not be a forbidden-range IP literal, and an
`allowed_attachment_hosts` allowlist restricts it further to exact lowercase
hosts (empty keeps public hosts only, with bare hostnames resolved under the
same guard at fetch time); outbound retained bytes upload through the
XEP-0363 HTTP upload service
with the URL referenced out of band — recipient retrieval stays unconfirmed.
The URL is the only XMPP-visible handle, so the server's storage limits stay
outside MEDRE's transfer budgets. The file-message scope is deliberately
minimal: an outbound file message carries no caption or reply markup, and an
inbound attachment stanza's own body is dropped — the reference alone
decides the event.

## Contract floor

The XMPP contract floor states the admission, suppression, identity, retry, and
evidence requirements that apply to every MEDRE deployment of the XMPP adapter.

### Native admission

- Every admitted event MUST be a live `jabber:client` message stanza with a
  `type` of `chat`, `normal`, or `groupchat` that carries one readable text
  body or exactly one bounded out-of-band HTTP(S) file reference. Error and
  headline stanzas MUST NOT be admitted. The body-child-element restriction
  applies to text stanzas: a text stanza whose body carries child elements
  MUST NOT be admitted, while an out-of-band file reference stanza needs no
  body at all — the reference decides the event and any stanza body is
  dropped. Ambiguous or malformed references MUST NOT be admitted; a file
  reference's caption body, when present, is never relayed as text.
- A groupchat sender MUST be an occupant of a configured room: its bare JID
  MUST equal a configured room JID and its nickname MUST be non-empty and
  different from the adapter's own nickname. A direct sender's bare JID MUST
  equal a configured peer JID. The configured room and peer sets MUST be
  disjoint and MUST NOT repeat; validation MUST refuse a JID that appears in
  both.
- Stanzas carrying message correction, retraction (either namespace),
  fastening, or reaction elements MUST NOT be admitted, even when they include
  a compatibility body; a compatibility body alone MUST never become a fresh
  text message.
- Body text MUST be non-blank, XML-serializable, and within the configured
  UTF-8 budget; over-budget or malformed text MUST be rejected without
  truncation or rewriting.
- The durable-admission boundary is core's canonical admission. The codec is
  stateless per stanza and keeps no durable ingress record; event identity is
  derived deterministically from the adapter ID, conversation scope, and
  native reference where one exists, so a repeated stanza decodes to the same
  event identity.

### Startup suppression

- Room joins MUST request zero history (`maxstanzas=0`), and the adapter MUST
  NOT negotiate message archival replay: no archive extension is registered,
  and delayed stanzas (XEP-0203 `delay` or legacy `jabber:x:delay`) MUST NOT
  produce fresh admission.
- The adapter's own traffic MUST NOT be admitted: a sender whose bare JID
  equals the bot's bare JID, and a MUC occupant whose nickname equals the
  configured nickname, MUST be dropped as echoes.
- Offline archive recovery is absent by design: historical or backlogged
  native facts MUST NOT bypass admission or be replayed at startup. Only live
  stanza delivery reaches the codec.

### Destination and relation identity

- Inbound source contexts MUST be exact bare JIDs: the room's bare JID for MUC,
  with the occupant's full JID retained as transport identity and its nickname
  recorded in native metadata, and the peer's bare JID for direct
  conversations, so a peer changing resources keeps one conversation. Outbound
  destinations MUST use the same bare-JID form and MUST resolve only through
  the configured room and peer allowlists.
- MUC identity trust is room-scoped: a stanza ID is accepted as a room-issued
  XEP-0359 reference only when it is attributed to the room itself,
  unambiguous, and the room is trusted through advertised stanza-ID support;
  otherwise the room-issued reference is absent and the sender-supplied `id`
  stays diagnostic metadata only.
- Inbound XEP-0461 replies MUST target the exact native reference carried by
  the reply element, bound to the reply's own conversation, and are honored in
  a room only when that room is trusted. Reply fallback ranges MUST be removed
  using code-point offsets, and a reply whose body strips to nothing MUST NOT
  be admitted. The bridge MUST NOT reconstruct a trusted reply target from
  visible quote text.
- Replies are the only native relation; threads use readable text fallback;
  reactions, edits, and deletes stay unsupported and MUST NOT be promoted
  from stanza compatibility syntax. An attachment is one bounded
  out-of-band reference fetched under the runtime budgets: bytes that
  cannot be obtained admit with the matching honest descriptor
  (`oversized` or `fetch_exhausted`), never fabricated content.

### Cancellation, retry, and uncertain outcomes

- Startup cancellation MUST propagate even when cleanup fails; shutdown MUST
  use one deadline for cleanup-lock acquisition and owned work; failed native
  cleanup MUST retain the connection and session, refuse reconnect, reuse, and
  fresh ingress, and permit an explicit stop retry.
- Outbound delivery is one local stream write. Once the rendered XML is handed
  to the session, the result is a completed transport handoff: own-echo
  correlation is bounded, and an unavailable echo MUST leave the native
  reference absent without converting successful local handoff into a retry.
- There is no outbound journal and no native replay: a failed write surfaces
  as a send error for the caller's retry policy, and the adapter MUST NOT
  re-enqueue, replay, or invent native message IDs on its own authority.

### Evidence ceiling

- A successful send reports `transport_handoff` with `local_transport`
  confirmation: XML written to the local TLS transport stream. Server
  acceptance, MUC echo reflection, recipient delivery, and read state are
  separate evidence tiers and MUST NOT be claimed from that handoff.
- Typing is optional, explicitly opted-in, bounded transient activity for
  negotiated direct peers and configured rooms; it carries no durable message,
  presence, or delivery evidence, and chat states MUST never enter message
  admission.
