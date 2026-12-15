# Transport contract floor

This appendix defines the shared contract floor for MEDRE transport
providers. It applies to every MEDRE deployment, for every published and
prototype provider, before broad capability expansion. The floor states the
minimum behavior every provider MUST satisfy; transport profiles remain
the per-provider authority for exact values. More specific profile facts
may identify an implementation gap rather than an exemption from the
shared requirements. A documented requirement does not establish its
implementation or native qualification.

The five pillars are: native admission, startup suppression, exact
destination and relation identity, cancellation/retry/uncertain outcomes,
and evidence ceilings. Requirements use RFC 2119 keywords with the meanings
defined in [conformance.md §2](../conformance.md#2-rfc-2119-keywords). Facts
are derived from the current profiles, core contracts, and adapter
limitations; behavior no document or test establishes is not claimed here.

---

## 1. Native admission

Durable admission is the boundary at which an inbound native fact becomes a
MEDRE-owned fact.

1. Every storage-backed inbound crossing — `publish_inbound` and
   `admit_inbound` alike — MUST atomically create the canonical event with
   its inline relations, the inbound native message reference when the
   transport provides one, and the durable ingress-work marker, as defined
   in [durable-ingress.md](../durable-ingress.md).
2. The native message identity is the idempotency key when present.
   Re-admitting a known native identity MUST return the original canonical
   event identity and MUST NOT create a second event or work item.
3. Malformed, unsupported, non-chat, self-generated, and control traffic
   MUST NOT masquerade as canonical text. Each provider's documented
   classifier policy governs which native shapes are relayed, ignored,
   deferred, or dropped.
4. A transport cursor or checkpoint MUST NOT advance past a routable event
   until durable admission succeeds. Explicitly filtered native records may
   be settled according to the provider's classifier and startup policy;
   durably suppressed events still require their documented admission record.
   A rejected or deferred admission MUST leave the native event retryable
   where the transport can retain or redispatch it.
5. Inbound admission capacity is bounded. A gate refusal MUST NOT be reported
   as durable admission. Report pressure at the boundary actually observed;
   a local counter is not a durable record unless it was persisted. No
   adapter-side queue or admission path may bypass the gate.
6. Admission means MEDRE has retained the ingress fact and that downstream
   work remains. It MUST NOT be presented as external delivery.

## 2. Startup suppression

Historical and backlogged native facts MUST NOT bypass admission or be
routed as fresh traffic.

1. Each provider MUST apply its documented startup mechanism: a timestamp
   watermark or content-independent drain, a first-use history baseline, a
   durable checkpoint resumed only after admission, or an explicit
   structural absence (no history retrieval exists to suppress).
2. A mechanism's documented absence is part of the floor. Where a provider
   has no history or store-and-forward source, no suppression is claimed,
   and connect-time device buffers stay inside the provider's documented
   bounds.
3. Protocol-level provenance (`live`, `recovered`, `history`) takes
   precedence over generic adapter-start timestamp heuristics. Proven
   continuity recovery MUST NOT be discarded merely because its server
   timestamp predates process startup.
4. Historical facts that do cross admission MUST be retained or baselined
   under the provider's documented semantics and MUST NOT be replayed into
   routing as fresh, admitted-but-unattributed, or invented traffic.

## 3. Destination and relation identity

Destinations and relation targets are exact native identities bound by
configuration; they are never reconstructed from visible content.

1. A destination is the provider's exact native address form (room ID,
   guild channel ID, chat or topic ID, bare JID, Reticulum destination
   hash, profile-local conversation ID, mesh channel or contact reference,
   or the configured mesh room). Only configured or allowlisted
   conversations are routable, and each provider's documented address rules
   (quoting, case folding, profile scoping, migration handling) MUST hold.
2. Routing MUST NOT infer, guess, or reconstruct a trusted destination from
   visible message text, sender labels, or metadata. Platform identifiers
   stay in native metadata and correlation references.
3. Relation targets bind to exact native references
   (`target_native_ref`). Relation support is capability-driven: a provider
   delivers natively, degrades to deterministic inline fallback text, or
   suppresses, exactly as its capability declaration states. Unknown
   relation types fail closed.
4. Fallback text is the sole relation carrier when `fallback_text` is
   selected; a fallback delivery MUST NOT duplicate relations as structured
   envelope data. A suppressed relation MUST NOT produce a fabricated
   ordinary message or a guessed native target; it produces suppression
   evidence.
5. Mutation relations (native edits and deletes) additionally require a
   destination-scoped binding proof. Unresolved, ambiguous, out-of-scope,
   unauthorized, or unavailable bindings MUST suppress the mutation and
   never approximate the target.

## 4. Cancellation, retry, and uncertain outcomes

Delivery remains at-least-once with explicit uncertainty; MEDRE never
converts an unknown outcome into an invented one.

1. Cancellation and shutdown are bounded and cooperative. Stopping the
   scheduler MUST NOT be reported as release of native ownership while a
   dispatch is active, and cancellation without accepted evidence MUST
   preserve the durable attempt reservation.
2. A retryable failure before transport hand-off may be retried within the
   provider's bounded retry budget. A definitive permanent refusal is not
   retryable merely because it precedes hand-off. Preserve delivery identity
   — event, plan, route, target, outbox attempt — across the retry chain.
3. After transport hand-off, later transport facts are append-only
   observations. They MUST NOT rewrite receipts, outbox state, or attempt
   numbering, and a late observation arriving for a superseded attempt does
   not validate that attempt.
4. An uncertain outcome — timeout, lost response, cancellation after a
   granted send, expired observation window, ambiguous queue state — MUST
   be retained as uncertainty. An uncertain handoff MUST NOT authorize a
   fresh automatic replay. A provider may perform a bounded retry of the
   same operation only where its documented native idempotency contract
   covers that retry (for example, Matrix's transaction identity), the
   original attempt and operation identity are preserved, and no unresolved
   native ownership is bypassed. Otherwise fence the attempt and defer to
   explicit operator or workflow reconciliation. A later refusal alone does
   not disprove an earlier possibly accepted submission.
5. Attempt identity is preserved through retries and replay via
   `DeliveryAttemptProvenance`; replay does not mutate live recovery state,
   and same-run replay admission is idempotent per durable generation, not
   transport exactly-once.
6. Native message identifiers are optional real transport facts. Adapters
   MUST NOT fabricate a native ID; where the transport assigns none, no
   native reference is recorded and the provider's documented derived or
   canonical identity governs deduplication.

## 5. Evidence ceilings

Every delivery claim stays inside the boundary the evidence actually
exercised.

1. Hand-off `disposition` (`transport_handoff`, `deferred`) and
   `confirmation_level` (`unknown`, `local_queue`, `local_transport`,
   `remote_service`, `end_to_end`) are closed vocabularies. An adapter MUST
   report no stronger than the boundary it crossed, and `confirmation_level`
   is evidence, not lifecycle authority.
2. Local queue, local transport, and local router acceptance MUST NOT be
   promoted into server acceptance, transport service acceptance, recipient
   delivery, or read confirmation. Each stronger claim requires evidence at
   that boundary: an independent service observation, an independent peer,
   or a physical device as documented per provider.
3. Evidence tiers do not substitute for one another
   ([evidence-levels.md](evidence-levels.md),
   [native-evidence.md](../native-evidence.md)). A lower tier
   (`fake_pipeline`, `sdk_contract`, `local_integration`, `docker`) cannot
   establish claims beyond the exercised topology and boundary. A real
   service observation in a local or Docker test is evidence for that exact
   service and attempt, not a production, federation, radio, or hardware
   qualification. Conformance fixtures are SDK-free evidence and carry no
   transport-side claim at all.
4. `unresolved` and `not_observed` are real results. Absence of evidence
   never proves rejection or delivery, and neither result licenses a resend.
5. Attribution prefixes, embedded metadata envelopes and relay claims are
   not independent delivery evidence. Stored receipts record the specific
   hand-off boundary established by the adapter; they do not establish a
   stronger boundary or substitute for later observations. None may override
   native identity or relation-binding authority.

## 6. Core obligations

The floor reduces to five obligations every provider shares:

1. **Durable admission path.** Every admitted inbound event crosses the atomic
   durable admission boundary with native-identity idempotency.
2. **No history bypass.** Startup and backlogged native facts follow the
   provider's suppression, baseline, or checkpoint mechanism and are never
   replayed as fresh traffic.
3. **Exact identities.** Destinations and relation targets are exact native
   references bound by configuration; content never substitutes for
   identity.
4. **No blind replay, no invented IDs.** Uncertain outcomes stay uncertain
   with attempt identity preserved; native identifiers are never fabricated.
5. **Tier separation.** Claims never exceed the exercised evidence boundary,
   and each tier's result is reported as what it is.

## 7. Per-provider matrix

The matrix records the documented current behavior per provider at the
pinned compatibility revisions, including known gaps. It is factual, not
aspirational; cells name mechanisms, not qualified hardware or service
outcomes. The
[Session prototype](../transport-profiles/session.md) is unpublished and
provisional, sits outside the curated compatibility manifest, and carries no
release commitment.

| Provider            | Admission and dedup                                                                                                                                                                                                                                                                                                          | Startup suppression                                                                                                                                                                                                | Destination and relation identity                                                                                                                                                                                                                                         | Cancellation, retry, uncertainty                                                                                                                                                                                                                                                                                                                       | Evidence ceiling                                                                                                                                                                                                         |
| ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| bitchat             | Backend handshake required; repeated native message keys suppressed in a bounded window and published for core dedup                                                                                                                                                                                                         | None documented; store-and-forward is unsupported                                                                                                                                                                  | One public mesh room (default `#mesh`); routes address that channel and nothing else; no relation kinds (replies, reactions, edits, deletes unsupported)                                                                                                                  | Backend queue acknowledgment yields a deferred handoff; terminal feedback resolves the original attempt; a submission with neither queue nor terminal evidence is refused automatic replay                                                                                                                                                             | Local BLE handoff only; never promoted to recipient delivery or read confirmation                                                                                                                                        |
| chatmail            | Fresh ordinary text and native quote references pass canonical admission; controls, edits, and unsupported media are excluded; persistent checkpoints advance only after admission succeeds                                                                                                                                  | First use baselines existing history without relaying it; later starts resume from the last durably committed checkpoint                                                                                           | Decimal local chat IDs, profile-scoped; only configured chats routable; native quotes require unique destination-scoped binding validated against the active profile and exact chat                                                                                       | Outbound work defers while the native SMTP operation is pending; feedback carries the original attempt identity; restart-recovered unsent or uncertain work is abandoned for inspection before an explicit retry                                                                                                                                       | Native transport acceptance is not recipient delivery or reading; native encryption metadata establishes no MEDRE-verified peer identity                                                                                 |
| discord             | Fresh ordinary text passes canonical admission; embeds, attachments, and non-message gateway events are excluded; gateway reconnect resumes pending work and deduplicates by native identity                                                                                                                                 | No dedicated window documented; gateway replay after reconnect is deduplicated by native identity                                                                                                                  | Exact quoted guild channel ID as a decimal string; only allowlisted channels are routable; no relation kinds                                                                                                                                                              | Delivery feedback reports native send acceptance or failure with the original attempt identity                                                                                                                                                                                                                                                         | Native send acceptance only; no independent peer qualification is recorded                                                                                                                                               |
| irc                 | Only configured-channel PRIVMSG facts are admitted; own lines and CTCP are filtered before admission; a bounded ingress queue drops overflow with counted warnings; replayed identities (server `msgid`, or the same wire line under a usable server timestamp) are dropped and counted                                      | Pre-start server-timestamped history is durably suppressed rather than routed                                                                                                                                      | Configured channel spellings under RFC 1459 case folding; outbound keeps the configured spelling of the matched channel; an aliased twin can only supply inbound text under the configured channel identity                                                               | One paced wire line per delivery; a correlated echo carrying a `msgid` upgrades the handoff to `remote_service`, a matched echo without `msgid` or an expired echo window reports `local_transport` with recipient delivery unconfirmed, and socket loss before any echo reports a transient failure that may resend a line the server received        | `remote_service` only from a correlated echo with `msgid`; otherwise local transport or transient failure; identities are never invented                                                                                 |
| lxmf                | Content-based classification relays text-shaped packets only; attachment-only and unknown packets are not relayed; the LXMF message hash is the native idempotency key                                                                                                                                                       | Deferred — no reliable receive-time timestamps exist to judge backlog                                                                                                                                              | 16-byte Reticulum destination hash (32 hex) via the structured destination or `dest_channel`; an unresolvable recipient fails permanently rather than guessing; relations travel in the MEDRE `0xFD` envelope, native replies and threads are fallback                    | Local LXMRouter acceptance is a `transport_handoff` at `local_queue`; SDK state updates append post-handoff observations that never rewrite receipts; an uncertain router handoff is journaled with automatic resubmission suppressed pending reconciliation; an expired window with a nonterminal state is pending evidence, not a fabricated failure | Local router acceptance; a later `delivered` state stays `confirmation_level="unknown"` and is never upgraded to `end_to_end` by MEDRE                                                                                   |
| matrix              | `LIVE` and `RECOVERED` timeline events cross the durable admission boundary atomically; admission failure rejects the nio callback so the event stays replayable; `HISTORY` is durably recorded with routing suppressed; the (room, event id) pair is the native idempotency key                                             | Origin-server-timestamp baseline per adapter lifetime (`startup_backlog_suppress_seconds`, default 60 s) applied before decode on live, durable catch-up, and recovery paths; protocol provenance takes precedence | Room IDs under the optional room allowlist; replies, threads, and edits are native, reactions degrade to described emotes; mutations require a destination-scoped `bound_owned` target fact and any other binding status suppresses                                       | Sync supervision uses bounded backoff and fails closed on non-operational failures; `M_LIMIT_EXCEEDED` is transient; permanent errors refuse retry; shutdown shares one bounded drain deadline                                                                                                                                                         | `room_send` success is local homeserver acceptance only; the Docker second-client observation adds provider acceptance for the exact observed attempt; no federation or recipient claim                                  |
| meshcore            | Structured classifier relays CHAN/PRIV text, ignores ACK and empty text, defers unknown types, and drops malformed frames; a derived `mc1-` SHA-256 digest over identity-bearing fields is the dedup identity; packets without `sender_timestamp` claim no native identity and are never collapsed into a shared placeholder | Buffered — no store-and-forward; the pinned SDK drains a small device buffer at connect through a bounded 64-frame pre-start buffer with no age filter                                                             | `channel_index` for channel text and `contact_id` (pubkey prefix) for direct; outbound DM initiation is not advertised; replies and threads are inline fallback                                                                                                           | Bounded retry treats SDK timeout and no-event responses as transient uncertainty; a granted packet makes at most one SDK command, and timeout, disconnect, or cancellation after the grant retains uncertainty instead of resubmitting                                                                                                                 | Local acceptance only (`local_acceptance` metadata); no qualified recipient-ACK producer; channel `OK` responses assign no native message ID and none is manufactured                                                    |
| meshtastic          | Ten-step conservative classifier relays text packets only; encrypted, malformed, direct, non-chat, and plugin-only traffic is dropped, ignored, or deferred; the packet id is the native reference                                                                                                                           | Implemented — a monotonic initial-connect drain plus a per-connection-generation `rxTime` watermark (default 5 s tolerance) and a fixed age-unprovable reconnect window; future timestamps are never suppressed    | Radio channel index; `channel_mapping` is display-only, not an allowlist; replies and reactions bind to integer packet-id targets, threads are inline fallback                                                                                                            | The adapter-local outbound queue returns deferred handoffs with bounded front-requeue retry; sends never request acknowledgements, so a lost result can duplicate; no routing observation qualifies as remote or end-to-end delivery                                                                                                                   | Local radio acceptance only; a local SDK handoff receipt is never read as independent RF reception                                                                                                                       |
| session (prototype) | Provider-owned per-namespace peer and per-room Community checkpoints advance only after durable admission or an explicit skip supported by the native observation                                                                                                                                                            | Adapter-owned checkpoints; no separate suppression mechanism is documented for the prototype                                                                                                                       | The configured peer Session ID or Community invitation URL is `dest_channel`; no structured session or community destination kind is declared                                                                                                                             | Unknown send acceptance MUST NOT be blindly replayed                                                                                                                                                                                                                                                                                                   | Swarm storage and room-server acceptance are `remote_service` handoff evidence, never recipient receipt or read confirmation; the SDK lane uses direct storage-node RPCs and its transport-security limits stay explicit |
| simplexchat         | Per-profile admission cursors and bounded history pagination persist; rejected admission does not advance the durable cursor; echoes, control items, blocked members, file captions, live partials, and private support chats are excluded                                                                                   | First scan baselines history without replaying it; restart recovery re-walks retained native pages against a processed-ID ledger                                                                                   | Profile-local `group:ID` and `contact:ID` channel strings; both endpoints allowlisted; IDs from another profile are not interchangeable                                                                                                                                   | A persisted handoff ledger prevents duplicate native queue submission across restart; a conflicting attempt or uncertain native outcome refuses blind resubmission and requires profile inspection; a rejection before any command releases the unsent reservation, while a rejection after submission is not proof of no handoff                      | `local_queue` confirmation with the native item ID; transport acceptance, independent peer receipt, and read state are never claimed                                                                                     |
| telegram            | Fresh ordinary text passes canonical admission; captions, media, and service updates are excluded; retained server updates replayed after restart are deduplicated by native identity                                                                                                                                        | Telegram retains pending updates up to 24 hours; restart receives them again and deduplication by native identity is the admission mechanism; no separate suppression window                                       | Exact quoted chat ID as a decimal string, or `CHAT_ID/TOPIC_ID` for a forum topic; only allowlisted chats and topics are routable; a supergroup migration requires replacing the address                                                                                  | Delivery feedback reports native send acceptance or failure with the original attempt identity                                                                                                                                                                                                                                                         | Native send acceptance only; no independent peer qualification is recorded                                                                                                                                               |
| xmpp                | Exact bare-JID contexts only; room and peer sets are disjoint and must be pre-folded; XHTML, attachments, presence, read receipts, native mutations, OMEMO, archives, and edit/retract/reaction compatibility bodies stay outside ingress; bounded ingress queue                                                             | Excluded — MUC joins request zero history and no offline-message or archive recovery exists                                                                                                                        | Allowlisted room and peer bare JIDs; destinations outside the allowlist are rejected and rooms are never inferred from server names; oversized output is rejected without silent clipping; destination-scoped XEP-0461 replies with readable fallback for unknown targets | Bounded own-echo correlation retains native room identities; an unavailable echo leaves the reference absent without converting a successful handoff into a retry; shutdown uses one deadline, and failed native cleanup fences reconnect, reuse, and fresh ingress                                                                                    | Local TLS stream write acceptance only; server acceptance, recipient delivery, and read state stay separate                                                                                                              |

Publication and pin status follow the compatibility manifest and the
individual profiles; this matrix makes no hardware, service, or
release-status claim beyond what those documents record.
