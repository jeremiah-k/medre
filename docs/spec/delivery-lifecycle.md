# Delivery Lifecycle Authority Model

> **Status:** Active
> **Classification:** Normative
> **Authority:** Authoritative specification for the MEDRE delivery lifecycle authority hierarchy, vocabulary provenance, boundary definitions, replay/recovery constraints, and conformance rules.
> **Last reviewed:** 2026-08-21

This document defines the authority hierarchy governing the MEDRE delivery
lifecycle. It specifies which sources are authoritative, which are derived, and
what each layer MAY and MAY NOT do. It does not reproduce state-machine tables,
receipt schemas, or transition graphs — those are defined in their own normative
documents and are normatively referenced here.

The key words **MUST**, **MUST NOT**, **REQUIRED**, **SHALL**, **SHALL NOT**,
**SHOULD**, **SHOULD NOT**, **RECOMMENDED**, **MAY**, and **OPTIONAL** in this
document are to be interpreted as described in RFC 2119.

---

## 1. Authority Hierarchy

The MEDRE delivery lifecycle has a strict authority hierarchy. Each layer has
defined authority over lifecycle state, and lower layers MUST NOT override
decisions made by higher layers.

### 1.1 Authority Stack (highest to lowest)

| Role                 | Layer                                         | Responsibility                                                                                                                                         |
| -------------------- | --------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Internal code source | `delivery_state.py`                           | Defines closed status vocabularies, transition tables, classification sets. Executable authority for runtime status vocabularies and transition logic. |
| Normative spec       | [state-machines.md](state-machines.md)        | Human-readable normative specification of receipt and outbox state machines. Authoritative for understanding machine behavior and invariants.          |
| —                    | `delivery_receipts` table (SQLite)            | Append-only evidence trail. Immutable after creation. Authoritative record of what happened.                                                           |
| —                    | `delivery_outbox` table (SQLite)              | Mutable operational state. Tracks current work. Secondary to receipts for audit.                                                                       |
| —                    | Adapters                                      | Fact emitters. Report delivery outcomes to the pipeline. They do not own lifecycle state.                                                              |
| —                    | Projections, convergence diagnostics, reports | Derived views. Read-only computations over receipts and outbox. They do not define state.                                                              |

### 1.2 Authority Rules

1. `delivery_state.py` is the internal executable source for closed status vocabularies,
   terminal/claimable/accepted classification sets, and observed transition
   tables. No other module defines status strings independently. The runtime reads these
   constants at startup and enforces them at runtime.
2. [state-machines.md](state-machines.md) is the normative human-readable
   specification of the receipt and outbox state machines. When `delivery_state.py` and
   [state-machines.md](state-machines.md) conflict, that is a defect requiring
   reconciliation of both sources in the same change. Neither silently overrides the other.
3. The `delivery_receipts` table is the authoritative evidence trail. No
   component MAY rewrite, update, or delete a receipt row after creation.
4. The `delivery_outbox` table is mutable operational state for non-terminal rows. Terminal outbox rows (`sent`, `dead_lettered`, `cancelled`, `abandoned`) MUST NOT be transitioned or reclaimed. If future work needs another delivery after a terminal state, it must create new evidence / a new attempt / a new outbox row — it MUST NOT mutate the terminal row.
5. Adapters emit closed hand-off and feedback facts. Synchronous hand-off
   dispositions (`transport_handoff`, `deferred`) and asynchronous feedback
   variants are transport facts, not lifecycle statuses, and MUST NOT be
   treated as lifecycle authority.
6. Projections, views, convergence diagnostics, and report dicts are derived.
   They MUST NOT be treated as lifecycle authorities and MUST NOT be used to
   drive state transitions.
7. `DeliveryLifecycleService` is the runtime authority for delivery/outbox
   transition decisions. `RetryWorker` MAY poll, claim, acquire capacity, and
   emit operational events, but it MUST delegate abandonment, retry backoff,
   retry exhaustion/dead-letter, and retry-success outbox transitions to the
   lifecycle service rather than mutating those states directly.

---

## 2. Authoritative vs Derived Vocabularies

### 2.1 Authoritative Vocabularies

These vocabularies are defined in `delivery_state.py` (§4 of
[state-machines.md](state-machines.md)) and are the normative source:

| Vocabulary                    | Constant                        | Values                                                                                              |
| ----------------------------- | ------------------------------- | --------------------------------------------------------------------------------------------------- |
| Receipt statuses              | `RECEIPT_STATUSES`              | `queued`, `sent`, `failed`, `dead_lettered`, `cancelled`, `abandoned`, `suppressed`                 |
| Outbox statuses               | `OUTBOX_STATUSES`               | `pending`, `in_progress`, `queued`, `sent`, `retry_wait`, `dead_lettered`, `cancelled`, `abandoned` |
| Outcome statuses              | `OUTCOME_STATUSES`              | `success`, `queued`, `transient_failure`, `permanent_failure`, `skipped`                            |
| Terminal receipt statuses     | `TERMINAL_RECEIPT_STATUSES`     | `sent`, `dead_lettered`, `cancelled`, `abandoned`, `suppressed`                                     |
| Non-terminal receipt statuses | `NON_TERMINAL_RECEIPT_STATUSES` | `queued`, `failed`                                                                                  |
| Terminal outbox statuses      | `TERMINAL_OUTBOX_STATUSES`      | `sent`, `dead_lettered`, `cancelled`, `abandoned`                                                   |
| Non-terminal outbox statuses  | `NON_TERMINAL_OUTBOX_STATUSES`  | `pending`, `in_progress`, `queued`, `retry_wait`                                                    |
| Claimable outbox statuses     | `CLAIMABLE_OUTBOX_STATUSES`     | `pending`, `retry_wait`                                                                             |
| Accepted outcome statuses     | `ACCEPTED_OUTCOME_STATUSES`     | `success`, `queued`                                                                                 |

This specification introduces no new lifecycle states. All valid status strings
are drawn from the vocabularies above.

### 2.2 Derived Vocabularies

The following are derived from authoritative vocabularies at query or report
time. They do not introduce new states:

| Derived artifact                                        | Source                                                        | Defined in                                               |
| ------------------------------------------------------- | ------------------------------------------------------------- | -------------------------------------------------------- |
| `delivery_status` SQL view                              | Latest authoritative receipt per event-scoped delivery target | [routing-delivery.md](routing-delivery.md) §9            |
| Convergence severity (`safe`/`degraded`/`inconsistent`) | Cross-reference of outbox + receipt statuses                  | [diagnostics-evidence.md](diagnostics-evidence.md) §21   |
| Recovery ownership statuses                             | Classification of outbox items at startup                     | [diagnostics-evidence.md](diagnostics-evidence.md) §22   |
| Health vocabulary (`healthy`/`degraded`/etc.)           | Adapter diagnostics projection                                | [diagnostics-evidence.md](diagnostics-evidence.md) §5    |
| Report dict enrichment fields                           | Parsed from receipt `error` and `rendering_evidence`          | [diagnostics-evidence.md](diagnostics-evidence.md) §17.2 |
| Delivery outcome ledger                                 | Grouped projection over receipts and outbox                   | [diagnostics-evidence.md](diagnostics-evidence.md) §19   |
| Lifecycle convergence findings                          | Detection-only analysis of receipt/outbox contradictions      | [diagnostics-evidence.md](diagnostics-evidence.md) §23   |

### 2.3 Closure Constraint

No MEDRE component responsible for delivery lifecycle state transitions MAY define, produce, or consume a **delivery lifecycle status string** that does not appear in one of the authoritative vocabularies in §2.1. The authoritative delivery lifecycle statuses are:

- receipt statuses
- outbox statuses
- outcome statuses

Derived/report/operator vocabularies (such as convergence severity, health status, operator status, retry_state display labels, report enrichment fields, and recovery ownership classifications) are allowed when they are documented as non-authoritative and MUST NOT be used to drive lifecycle state transitions.

If a new delivery lifecycle status is needed, it MUST be added to `delivery_state.py` first, then reflected in [state-machines.md](state-machines.md), and then surfaced in consuming code.

---

## 3. Adapter Boundary

### 3.1 Adapters Emit Facts

Adapters are fact emitters, not lifecycle authorities. A successful
`deliver()` call returns one `AdapterHandoffResult`; later asynchronous facts,
when the transport has them, arrive through the single `DeliveryFeedback`
sink. The adapter does not directly mutate outbox state or append receipts —
core maps those transport facts into durable lifecycle evidence.

### 3.2 No Lifecycle Authority

Adapters MUST NOT be treated as authoritative sources for lifecycle state.
The pipeline owns the lifecycle transitions. Adapters report transport-layer
outcomes; the pipeline classifies them, persists evidence, and transitions
operational state.

### 3.3 Honest Recording

Core records the adapter's transport fact honestly without promoting its
meaning. `transport_handoff` maps to a `sent` attempt receipt because the
configured transport boundary accepted the work; it does **not** imply recipient
delivery. `deferred` maps to `queued` attempt evidence until an exact
`DeferredHandoffCompleted` or `DeferredHandoffFailed` fact arrives. Existing
receipt rows remain immutable. See [routing-delivery.md](routing-delivery.md)
§13.3.

### 3.4 Deferred Hand-off Correlation

An adapter that accepts work locally but has not yet reached its external
transport boundary returns `AdapterHandoffResult(disposition="deferred")`.
Meshtastic's local outbound queue is the first built-in example, but the
contract is deliberately queue-neutral: a future transport SDK, HTTP job, or
other asynchronous platform can use the same disposition. Core records a
`queued` attempt receipt and keeps the outbox non-terminal.

Before adapter hand-off, `TargetDeliveryService` creates one immutable
`DeliveryAttemptProvenance` envelope while the exact durable dispatch context is
known. It contains the event-scoped delivery identity (event, plan, adapter,
normalized route channel), `outbox_id`, effective `attempt_number`, dispatch
`source` (`live`, `replay`, or `retry`), and optional named `replay_run_id`. For
a durable deferred hand-off, the adapter stores that same envelope beside its
local work item. It is framework metadata and MUST NOT enter the transport
payload.

Every asynchronous adapter fact crosses one
`AdapterContext.report_delivery_feedback` sink as exactly one member of the
closed `DeliveryFeedback` union:

- `DeferredHandoffCompleted` — deferred work reached the external transport
  boundary and carries the resulting `AdapterHandoffResult`;
- `DeferredHandoffFailed` — deferred work terminated before transport hand-off
  with a closed failure outcome;
- `PostHandoffObservation` — append-only transport evidence observed after a
  successful transport hand-off.

For either deferred terminal variant, the sink returns `committed`, `rejected`,
or `unconfirmed` as defined in the [adapter runtime contract](adapter-runtime.md#92-asynchronous-feedback).
The same immutable feedback may be retried when the store reports an error.
Every attempt uses the same outbox generation and transactional guard. A retry
of evidence never dispatches transport work.

Each feedback variant carries the `DeliveryAttemptProvenance` envelope exactly
once. It does not duplicate event/plan/adapter/outbox/attempt scalar mirrors.
The envelope is the asynchronous lineage authority. Core validates it against
the durable outbox row and immutable receipt history before accepting evidence:

1. event/plan/adapter/route-channel identity and `outbox_id` MUST match the row;
2. `attempt_number` MUST match the row's effective generation (`active_attempt`
   while reserved, otherwise the finalized attempt number);
3. the row's durable dispatch `source` and named `replay_run_id`, when present
   on the row, MUST agree with the envelope. The row's `dispatch_source` is the
   generation's durable origin class; the envelope's `source` is the dispatch
   lane of that exact attempt. They agree directly except for one legitimate
   divergence: a replay-origin row keeps `source="replay"` across retry-lane
   reservations (see §3.4.1), and the retry lane's `source="retry"` envelope is
   the valid lineage for that row's later attempts. Every other disagreement
   refuses fail-closed — a `retry` or `live` row never admits a `live` or
   `replay` envelope it did not originate. The radio checkpoint fence obeys the
   same directional rule at its boundary, admitting a `retry`-lane checkpoint
   over a replay-origin row only while it binds the row's exact active
   reservation; and
4. every already-persisted receipt for that exact `outbox_id`/generation MUST
   agree with the envelope's full delivery identity, dispatch source, and replay
   origin. Receipt-history validation MUST be scoped by `outbox_id` before those
   fields are checked so corrupt identity evidence cannot disappear through the
   query used to validate it.

Receipt-history read failures fail closed. While the outbox is still
`in_progress`, absence of current-attempt receipt evidence is a valid
feedback-before-receipt race: core may finalize from the validated immutable
envelope and outbox generation without reconstructing lineage from timing or
mutable row fallbacks. Once the outbox has committed `queued`, the matching
queued attempt receipt is required; its absence is an integrity failure and the
feedback is rejected. A queued receipt, when present, supplies immutable
parent/retry/rendering linkage; it never overrides the feedback envelope's
source or replay origin. If completion wins the pre-receipt race, the sent
receipt links directly to the outbox's prior receipt authority and queue-only
retry/rendering fields remain absent rather than being guessed. If terminal
failure wins the same race, its new attempt/lifecycle evidence likewise links
from the outbox's prior receipt authority when one exists; missing queue-only
retry/rendering fields are not invented.

Outbox-less/direct sends have no durable attempt envelope. They MAY complete
transport work synchronously, but built-in adapters MUST NOT later emit durable
`DeliveryFeedback` for such work because core has no durable attempt identity to
which that fact could safely be attributed.

`native_channel_id` belongs to transport evidence and is intentionally distinct
from route-level `target_channel`. An adapter may resolve an unspecified route
channel to a configured native default or translate an alias. Correlation is
therefore based on provenance/outbox identity, not equality between the native
channel and the route channel.

Renderer output identity is validated before every adapter hand-off, including
direct/outbox-less delivery. A renderer result whose event ID, target adapter,
or normalized target channel contradicts the requested delivery is a renderer
failure and MUST NOT reach the adapter.

For `DeferredHandoffCompleted`, storage receives one validated
`DeferredHandoffFinalization` command. The completed hand-off may or may not
carry a native message ID: some transports can prove local transport acceptance
without assigning one. When a native ID exists, its `NativeMessageRef` is
committed atomically with the immutable `sent` receipt and outbox transition;
when it does not, the receipt/outbox transition remains valid without fabricating
a reference. Storage re-checks the full durable attempt identity and generation
before committing. If the guard is stale or any write fails, none of the
finalization writes commit. The unavoidable external-send-to-database boundary
remains an ambiguity boundary; MEDRE does not claim exactly-once transport
delivery.

`DeferredHandoffFailed` is mapped by core into canonical failure evidence and a
guarded terminal/retry transition. `PostHandoffObservation` is append-only
evidence and cannot rewrite receipt or outbox lifecycle state. Thus the unified
feedback channel simplifies adapter integration without merging distinct
authorities.

### 3.4.1 Attempt Identity Reservation

Attempt identity for callbacks is durably reserved when dispatch begins, not
when the retry worker claims the row. The outbox row carries a nullable
`active_attempt` column: when set, it is the in-flight attempt; when null,
the row's `attempt_number` is the live identity and also the last finalized
attempt.

- The retry worker reserves `attempt_number + 1` via a guarded storage
  update immediately before invoking the transport, after claim
  reconciliation and after the adapter-availability and capacity gates. A
  deferral before dispatch (unavailable adapter, capacity rejection)
  therefore consumes no attempt and leaves no reservation.
- The reservation is guarded on the claiming worker owning the `in_progress`
  row with no existing reservation, and on no sibling row for the same
  event-scoped delivery identity already representing that generation or a
  newer one. This closes the retry/replay allocation race in both write
  orderings. A worker that lost its claim (lease theft or reclaim), or whose
  next generation was superseded by replay, cannot reserve and MUST NOT invoke
  the transport.
- The reservation commits dispatch provenance atomically with the reserved
  generation, and that provenance preserves the row's durable origin: a
  replay-origin row keeps `dispatch_source="replay"`, the first reservation
  from attempt zero records `"live"`, and any other reservation records
  `"retry"`. The origin marker is load-bearing authority — a replay
  generation adopts no target-scoped content dependency and dispatches on the
  still-live source admission hold, which the content-authority check
  recognizes only by this column — so rewriting a replay origin to `"retry"`
  would dead-letter a deliverable message with `content_authority_denied` on
  the recovery redispatch. Preservation never widens authority: a live-origin
  row's retry lane stays `"retry"` and still requires its own adopted
  dependency, and preserved replay origin still fails closed once the source
  admission hold expires or is released.
- While the reserved dispatch runs, the worker renews the claimed row's
  lease: one awaited renewal immediately after the reservation — aborting
  transport when the claim is already lost and starting the dispatch on a
  fresh lease — then periodic renewal at half the poll interval for the
  claim's lease duration. A live worker's slow transport therefore does not
  outlive its claim; lease expiry during a dispatch implies worker death or
  a renewal/storage failure, and the fences below remain the authority for
  anything a superseded worker still commits.
- From the reservation commit onward, every asynchronous feedback validator —
  deferred completion, deferred terminal failure, and post-handoff observation —
  admits the reserved attempt number and rejects earlier attempts.
- Finalization consumes the reservation atomically with its outcome
  transition: `attempt_number` advances to the reserved attempt and
  `active_attempt` clears in the same guarded statement. Explicit-attempt
  commits are fenced in both reservation states: a live reservation must
  match exactly, and an unreserved row rejects any explicit attempt lower
  than its already-finalized `attempt_number`. Retry-worker transitions are
  also fenced to the current claim owner. Live-pipeline finalization is
  likewise fenced to the pipeline worker that owns the row, so a pipeline
  result returning after lease expiry cannot clear or overwrite a retry worker
  that reclaimed the row. A worker finalizing after its lease expired therefore
  cannot consume another worker's reservation, release its claim, or regress
  finalized attempt identity. A rejected guard is reported to lifecycle code as
  an uncommitted transition; runtime observability MUST NOT project it as
  durable success, retry, or dead-letter state. Terminal
  transitions that pass no attempt number (abandonment, cancellation)
  consume a live reservation too, recording the reserved attempt as
  final.
- A dispatch creates one immutable `DeliveryAttemptProvenance` containing the
  reserved number, exact delivery identity, dispatch source, and optional replay
  run. The rendered result, deferred work item, and asynchronous feedback variants
  carry that same envelope, so feedback echoes exactly the identity/provenance the
  outbox will admit. The envelope's `source` records the dispatch lane — the
  retry worker dispatches every reserved generation with `source="retry"`,
  including generations whose row keeps a preserved `replay` origin. Receipt
  lineage (`parent_receipt_id`) is independent and
  still derives from immutable prior/queued receipt evidence when available.

Claim reconciliation uses the reservation as the discriminator for crash
recovery: a claimed row with a live reservation and persisted receipt evidence
for that attempt commits the missing outbox transition (the transport is not
invoked again). A reservation without receipt evidence is ambiguous: the prior
process may have died before transport invocation, or the transport may have
accepted the send while receipt persistence was lost. Recovery therefore
**consumes** the reserved identity as an `adapter_transient` failed attempt and
moves the row to `retry_wait`, or `dead_lettered` when the retry budget is
exhausted. A later dispatch reserves a strictly newer number. Reserved attempt
identities are never reused.

Deferred delivery feedback can win a narrow race after a retry dispatch returns
a `queued` receipt but before the retry worker commits its own queued outbox
transition. If that CAS is rejected, lifecycle MAY re-read the authoritative
outbox row and project an already-committed outcome only when the row is
terminal at the exact same attempt number with no live reservation. This is
unambiguous because reserved attempt identities are never reused for another
dispatch. A different attempt or a still-reserved row remains superseded and
MUST NOT be reclassified by runtime code.

### 3.4.2 Uncertain-Native-Handoff Remediation

An uncertain native handoff — a crash mid-send, a lost adapter
acknowledgement, or process death between the grant fence and receipt
persistence — is classified and conservatively accounted by the rules above,
and recovery MUST additionally attempt to _resolve_ it from evidence the
system already holds before consuming the reserved identity. When claim
reconciliation encounters a reserved attempt whose receipts do not settle the
attempt, an optional bounded, read-only evidence pass (the uncertain-native-
handoff resolver; backends without the evidence-read surfaces leave recovery
on the ambiguous path unchanged) decides one verdict of a closed vocabulary:

- `delivered_with_evidence` — a retained radio checkpoint shows the whole
  plan handed off (every part accepted under its fenced handoff reference),
  or adapter-reported delivery observations prove transport-side acceptance
  of the whole message at `remote_service` or `end_to_end` confirmation for
  the exact reclaimed attempt. The obligation settles `sent` through the
  existing guarded terminal transition. No receipt is fabricated: the
  checkpoint and observation rows remain the evidence, the settled row
  carries no receipt pointer when none existed, and any stale receipt
  pointer left by an earlier attempt is cleared in the same transaction as
  the settlement. A newer receipt-less settlement supersedes an older
  failure for the same delivery identity in unresolved-delivery queries.
  Outbox-backed generations are ordered by the outbox allocator. Outbox-less
  receipts have independent attempt counters and are compared against the
  receipt append watermark committed atomically with the sent settlement.
  Rows lacking this watermark cannot establish that an outbox-less receipt
  preceded their settlement.
- `definitively_not_submitted` — a retained radio checkpoint whose grant
  fence is wholly empty proves the transport was never authorized for any
  packet of this attempt. Normal retry semantics follow: the attempt is
  consumed and the row moves to `retry_wait` (or `dead_lettered` when
  exhausted), recorded with the evidence-backed `handoff_not_submitted`
  detail rather than the ambiguity wording.
- `unresolved` — everything else. The attempt is consumed conservatively
  exactly as the ambiguous rule prescribes, and the row records the explicit
  `uncertain_native_handoff` detail with the reason and any known part counts.
  This includes a first evidence read that finds nothing. When the backend
  lacks an evidence resolver, reconciliation keeps `dispatch_outcome_unknown`
  and the pre-dispatch evidence recheck is unavailable.

Honesty boundaries of the pass:

- Resolution claims evidence; it never guesses. Absence of evidence never
  proves rejection, a post-handoff negative transport report never proves
  non-acceptance, and conflicting positive/negative reports keep the result
  held (`unresolved`) — including a whole-message failure report that
  contradicts a fully accepted checkpoint.
- The pass is pure and read-only. Every settlement commits through an
  existing guarded compare-and-set transition fenced to the reclaiming
  worker; a stale or superseded worker's settlement is refused and reported
  as an uncommitted transition. Every verdict with a readable exact-attempt
  observation count (including zero) fences its settlement to that count
  in the same write, even when an unresolved attempt has exhausted its
  budget. The read also records whether a checkpoint exists (and its revision)
  and whether an exact-attempt receipt has appeared. The guarded write MUST
  reject a new observation, receipt, or checkpoint revision atomically, leaving
  the reservation for a later reclaim. A failed or undecodable evidence read
  supplies no count and MUST NOT authorize an unfenced terminal transition or
  new dispatch; the existing claim remains eligible on ordinary lease expiry.
- Unreadable evidence is held, never decisive: an observation record that
  fails to decode, or a packet-scoped claim whose metadata is invalid or
  does not correlate exactly leaves the verdict `unresolved`. Filter by
  outbox and attempt before decoding observations. A radio checkpoint must
  provide a decodable handoff reference for each accepted part. A packet
  observation must match the accepted original part. Transport acceptance
  contradicting any unsent part leaves the attempt unresolved. Qualifying
  whole-message acceptance can settle a plan with no unsent parts even
  when its final granted part remains locally uncertain; it must not
  rewrite any local packet state.
- Identity is validated exactly: an incomplete delivery identity, a zero-part
  checkpoint, or a checkpoint whose lineage contradicts the attempted delivery
  MUST NOT settle. The current row's `dispatch_source` constrains the current
  attempt but cannot rewrite a historical checkpoint's source after a newer
  attempt is reserved. A checkpoint from a different replay run is incoherent;
  cross-attempt source comparisons MUST use that attempt's retained provenance
  rather than a mutable current-row lane. A replay-origin row can carry a checkpoint
  from its retry-lane dispatch, as can a live-origin row on its first
  reserved attempt (see §5.3). Observations for other outboxes or attempts
  are ignored, but an observation with the exact outbox/attempt keys and
  contradictory delivery identity is unreadable evidence. Packet-specific
  admission requires a retained original acceptance; ordinary observation
  storage does not enforce that packet correlation. The resolver MUST
  refuse an uncorrelated stored claim. An uncertain radio part cannot be
  upgraded from a packet observation; an adapter-side capability to attest
  uncertain parts is a separate follow-up, not an assumption of this contract.
- Dispatch provenance is never rewritten: a `live` or replay-lineage
  (`replay_run_id`) obligation settles on its own row only, with its source
  and run lineage intact, and sibling destinations are unaffected.
- The pass never invokes a transport and never widens native authority.
  An `unresolved` outcome keeps the conservative accounting, but it is not
  an unconditional no-resend guarantee: normal retry can still dispatch a
  newer attempt while evidence stays unresolved. The retained radio
  checkpoint continues to fence replay of any accepted or uncertain prefix
  exactly as before.

Bounded pre-dispatch evidence recheck: when a reclaimed row is about to
dispatch a NEW attempt and its last finalized attempt carries the
`uncertain_native_handoff` detail, the read-only verdict is re-run once on
that attempt's retained evidence before the dispatch reservation commits.
Evidence that has become readable and settles the attempt commits the
settlement instead of dispatching; a verdict that now proves the grant fence
wholly empty records the `handoff_not_submitted` determination and returns
the row to `retry_wait` without dispatching; an unresolved verdict with a
readable observation count MUST fence reservation of the next attempt to that
count atomically, together with the checkpoint revision and absence of a new
exact-attempt receipt. If evidence changes before reservation, no attempt is
reserved or dispatched; a later claim rechecks the same attempt. An unknown
count does not authorize a new attempt: reclaim MUST obtain a readable revision
first. An older receipt pointer does
not disqualify an explicitly uncertain finalized attempt. An operational
deferral without consuming an attempt preserves the uncertainty diagnostic.
While that marker names the row's finalized attempt in `retry_wait`, a delayed
whole-message observation for exactly that attempt MAY still be admitted;
this does not reopen unrelated attempts, grant native packet authority, or
make a terminal row mutable.
Failed settlement writes and refused reservations leave the unreserved claim
eligible on ordinary lease expiry; a committed terminal row is not reclaimed.
This is a bounded recheck of the last receipt-less ambiguous attempt — never
a durable hold, never a loop over older attempts, and never a transport
invocation. Evidence appended after a new reservation is outside this fence;
normal retry is not an unconditional no-resend guarantee. An operational
content-denied abandonment after a pre-dispatch recheck MUST use the same
atomic observation, receipt, and checkpoint-revision guards.

### 3.5 Stale Feedback Protection

Stale feedback is an asynchronous adapter fact that arrives after the outbox
item it refers to has been reclaimed by a retry or reached a terminal state.
Stale feedback MUST NOT finalize a different delivery attempt.

Attempt correlation in every feedback path compares against the outbox row's
effective attempt — `active_attempt` while a dispatch reservation is live,
otherwise the stored `attempt_number` — so a superseded attempt becomes
stale the moment the next dispatch reserves its identity, and the reserved
attempt stays admissible for the whole handoff.

When `finalize_deferred_handoff` receives completion feedback whose outbox item
has a status other than `queued` or `in_progress`, the feedback is rejected: a
warning is logged and no supplemental receipt is created. This prevents stale
in-memory adapter work from corrupting a
newly retried delivery attempt.

### 3.6 Deferred Hand-off Failure Reporting

When deferred adapter work cannot reach transport hand-off, the adapter reports
a terminal fact through the unified `DeliveryFeedback` sink using
`DeferredHandoffFailed` with one of four outcomes:

| Outcome            | Meaning                                                 |
| ------------------ | ------------------------------------------------------- |
| `exhausted`        | Local retry budget exhausted after transient failures   |
| `permanent_failed` | Permanent send failure; no retry attempted              |
| `cancelled`        | Item cancelled while in-flight (e.g. task cancellation) |
| `abandoned`        | Adapter shutdown with unsent queued items remaining     |

The pipeline maps adapter-reported facts to distinct evidence layers:

- `exhausted` / `permanent_failed`: append a `failed` **attempt** receipt, then
  a linked `dead_lettered` **lifecycle** receipt at the same attempt number;
- `cancelled`: append `cancelled` lifecycle evidence linked to the queued
  attempt;
- `abandoned`: append `abandoned` lifecycle evidence linked to the queued
  attempt.

For outbox-backed callbacks, any newly proven failed-attempt receipt, the
terminal lifecycle receipt, and the terminal outbox transition MUST commit in
one guarded storage transaction. A stale callback therefore commits none of
those writes.

That transaction crosses the storage boundary as one validated
`TerminalOutboxFinalization` command. The lifecycle receipt carries the exact
delivery identity and generation being terminalized; status, identity, attempt,
failure kind, and the bounded mutable outbox error summary are derived from it
rather than repeated as independently mutable storage arguments. This keeps
orchestration evidence and storage authority structurally incapable of
disagreeing before the compare-and-set guard is evaluated.

Adapters MUST NOT directly mutate outbox state. They report facts; the
pipeline decides lifecycle transitions.

### 3.7 Structured Execution Evidence

The target-delivery → coordinator → lifecycle boundary carries one immutable
`DeliveryExecutionEvidence` value rather than independent receipt and failure
parameters. It contains an optional attempt receipt, an optional lifecycle
authority receipt, the canonical failure kind, and the error summary. When both
receipts are present, construction MUST reject mismatched event, plan, adapter,
channel, outbox, attempt, or parent lineage.

`TargetDeliveryService` produces this evidence, `DeliveryCoordinator` transports
it without interpreting lifecycle ownership, and `DeliveryLifecycleService`
decides which evidence may become mutable outbox authority. Compatibility
entry points that return a primary receipt MAY unwrap the structured value, but
MUST NOT recreate lifecycle interpretation outside the lifecycle layer.

---

### 3.8 Health-Aware Delivery Admission

The runtime retains per-adapter current-health observations (native health
reports and manual refreshes). Health is operational evidence, not lifecycle
authority: it gates whether a new native submission may start, and MUST NOT
rewrite, classify, or retract any existing attempt evidence.

1. Before invoking a target adapter's `deliver()`, the delivery pipeline MUST
   consult the runtime's current health observation for that target. When the
   target is observed as not healthy (`degraded`, `failed`, `unknown`,
   `starting`, or `stopping`), the pipeline MUST NOT invoke `deliver()`.
   Deliveries into an adapter the runtime already knows is unhealthy are
   expected transient failures and MUST be prevented, not attempted and
   failed.

2. A held delivery is a _deferral_, not a failure. A deferral MUST log exactly
   one INFO line naming the adapter, its health, and the event; MUST record a
   diagnostic under the `delivery_deferred` category, which is distinct from
   `adapter_failure` because no failure occurred; and MUST NOT append any
   attempt receipt, consume an attempt, or produce failure evidence. The
   line and diagnostic are per deferral episode: a re-admission of an
   obligation already inside its deferral episode (its own horizon still
   running) reschedules the durable row silently and MUST NOT emit a second
   deferral line or diagnostic for the same episode.

3. A deferral of durable work MUST express itself only through existing
   outbox fields: the row's `next_attempt_at` is pushed forward by a bounded
   horizon while `attempt_number` and the attempt count remain unchanged. No
   new outbox status, receipt status, or terminal state is authorized for
   deferral. The live owner releases only its exact unsubmitted reservation,
   without advancing the finalized attempt; the release MUST refuse after
   native-attempt evidence or a competing generation exists. A storage failure
   or refused release leaves the reservation for normal reconciliation and
   MUST NOT be reported as a committed deferral. A missing health observation (`None`) MUST NOT block delivery:
   adapters that never report health keep unblocked delivery, and adapters
   that never completed startup remain governed by the retry worker's
   availability gate.

4. While a target adapter's health is not healthy, the retry worker MUST skip
   that adapter's due obligations without claiming them and without burning
   attempts; they are not due for transport. The runtime MUST notify the
   retry worker on a degraded-to-healthy transition, and the worker MUST then
   redispatch that adapter's held obligations (bounded by their pushed
   `next_attempt_at`). Restart during deferral preserves the obligation:
   deferred work is durable outbox state, not in-memory state. Attempt
   accounting across a crash mid-deferral follows the existing
   reconciliation rules: a committed deferral survives the restart with its
   attempt unconsumed and the same attempt identity is re-reservable on the
   next dispatch, while a reservation that never committed and is reclaimed
   without durable evidence follows the ambiguous-dispatch rule and consumes
   that attempt before any later dispatch.

5. Safety net: an adapter that never recovers MUST NOT strand obligations
   silently. Each deferred obligation carries its own maximum deferral
   horizon, keyed by the durable outbox identity and measured on a
   process-local monotonic clock from that obligation's first blocked
   admission; later-arriving work in a continuously unhealthy lane starts a
   fresh horizon of its own instead of inheriting an adapter-wide episode.
   While every horizon on a lane is unexpired, the worker MUST keep skipping
   that lane's due obligations without claiming them. When the earliest
   horizon on the lane expires, that obligation's episode ends: the worker
   MUST resume normal claim/retry/retention rules for it — and for every
   later horizon that expires — so attempt burn, backoff, and dead-letter
   progression apply again, while siblings still inside their own horizons
   remain deferred through admission without new deferral records. An
   observed empty lane or healthy observation clears the episode. Held work
   this process never admitted (rows deferred before a restart, or a current
   queued row past the existing reclaim grace period when automatic retries
   are enabled) anchors a lane-level fallback horizon so its lane still
   reopens for evidence reconciliation; once that fallback expires, the lane
   remains open until health or a drained-lane observation clears it. The
   horizon is an operational bound and MUST NOT be treated as lifecycle
   authority: it gates scheduling only, never attempt numbering, and losing
   horizons to a restart is safe because each restarted process re-observes
   health and starts fresh episodes on the next blocked admission.

6. Typed transient adapter send failures (`AdapterSendError` with
   `transient=True` or an equivalent typed transient signal) are expected
   outcomes whose retry is already scheduled by the lifecycle authority.
   They MUST log exactly one WARN line carrying the exception message and
   event/adapter ids, and MUST NOT log a traceback. Traceback-level logging
   remains reserved for non-transient and unexpected exceptions.

The admission check is repeated after awaited preparation and immediately
before direct invocation or the radio-plan execution boundary. Once a radio
plan is bound, its existing packet grants and attempt-progress authority
remain in force; health admission does not retract an authorized packet or
rewrite retained progress. Each subsequent packet-start grant of the bound
plan samples blocking health for the same outbox obligation before submitting
its storage command. A degradation observed during that command applies at
the next grant boundary.
The accepted prefix and wholly unsent tail stay authoritative and the tail
resumes under the existing continuation rules on recovery. An explicitly
requested replay is refused before allocation if health already blocks
admission. Replay generation allocation is not an attempt-zero live
reservation; a later refusal without a releasable reservation MUST reconcile
the allocated generation as specified in §5.1.3 rather than silently
renumbering it or promising automatic redispatch.

## 4. Evidence Boundary

### 4.1 Receipts Are Append-Only Evidence

Every delivery attempt produces a new `DeliveryReceipt` row. Existing receipt
rows MUST NOT be updated or deleted after creation. The `DeliveryReceipt`
dataclass is `frozen=True`. Append order is historical evidence, not sufficient
current-state authority for outbox-backed delivery: the receipt becomes current
only when its guarded outbox transition commits and the outbox row points to its
`receipt_id`. A receipt appended by a stale worker after losing that transition
remains historical evidence. Outbox-less delivery continues to use latest
append order.

Receipts remain the authoritative immutable evidence trail for audit,
diagnostics, and operator inspection; the outbox pointer selects which receipt
is the current lifecycle projection. When one execution produces both a primary `failed` attempt receipt and linked
terminal lifecycle evidence, the delivery outcome MAY retain the failed receipt
as its attempt-facing result, but the guarded terminal outbox transition MUST
point at the lifecycle receipt. For outbox-backed terminalization the lifecycle
receipt and pointer transition commit atomically; the target-delivery layer does
not pre-append that authority receipt. This keeps attempt evidence distinct from mutable
lifecycle authority and prevents a terminal outbox from projecting the
preceding non-terminal failure as current. See
[state-machines.md](state-machines.md) §1.4.

### 4.2 Outbox Is Mutable Operational State

Outbox rows are mutable operational state. They track current work in progress
and MAY be transitioned through the statuses defined in
[state-machines.md](state-machines.md) §2. Outbox rows in terminal statuses
MUST NOT be transitioned or reclaimed; they are immutable for lifecycle purposes. The `delivery_receipts` table preserves the full
evidence trail independently of outbox lifecycle. See
[state-machines.md](state-machines.md) §2.4.

### 4.3 Causal Direction

The pipeline creates an outbox item before attempting adapter delivery. Attempt
evidence may be appended before mutable-state finalization, but terminal
lifecycle authority for an outbox-backed delivery MUST be committed atomically
with the terminal outbox transition. This prevents a crash from persisting a
terminal receipt that the outbox never selected, or terminal state with no
matching lifecycle receipt. See
[state-machines.md](state-machines.md) §3.1.

### 4.4 Projections Are Read-Only

`delivery_status` views, convergence diagnostics, recovery summaries, delivery
outcome ledgers, and report dict enrichment fields are read-only projections.
They MUST NOT drive state transitions, MUST NOT write to storage, and MUST NOT
be treated as evidence of what happened — only receipts and outbox state are
evidence.

All current-delivery projections MUST use the same event-scoped identity
`(event_id, delivery_plan_id, target_adapter, target_channel)` and the same
authority rule. Outbox-backed receipts are eligible only when a matching
outbox generation commits their `receipt_id`; outbox-less receipts remain
eligible by durable append order. `route_id`, receipt `source`, and
`replay_run_id` are provenance, not lifecycle-identity dimensions. The pure
`DeliveryAuthorityResolver` is the in-memory reference implementation; SQLite
projections MUST conform to the same vectors.

`ResolvedDeliverySnapshot` is the canonical in-memory read model for one full
`DeliveryIdentity`. It carries immutable receipt history, every loaded outbox
generation, the lifecycle-authoritative receipt, current operational outbox
generation, latest dispatch-attempt evidence, and the loaded causative receipt.
Diagnostics and operator projections consume this resolved value rather than
independently joining receipt authority, outbox state, and attempt history.

---

## 5. Replay Boundary

### 5.1 Replay Creates New Attempts

Replay re-processes stored canonical events through the pipeline. Accepted initial
replay delivery attempts produce receipt rows with `source="replay"`; named runs also
carry a `replay_run_id`, which later `source="retry"` attempts preserve. A non-empty
run ID durably claims one outbox generation for the full delivery identity, so
concurrent executions of that same run converge on one
dispatch generation. Within one runtime process, `DeliveryCoordinator` also serializes
the exact `(DeliveryIdentity, replay_run_id)` before capacity admission. That local gate
prevents an in-process duplicate from timing out on capacity and manufacturing an
outbox-less suppression receipt before the winning execution establishes durable state.
It is an ordering aid only: the outbox transaction remains the cross-process idempotency
authority. Before outbox admission, the lifecycle-authoritative receipt is used as the
fast-path proof that the same named run already resolved that target; raw historical
receipts are never idempotency authority. Different or empty run IDs remain repeatable.
A duplicate same-run execution returns a skipped outcome without appending a lifecycle
receipt because no new delivery generation was created. Preflight-only suppressions
that occur before named-run admission create no outbox generation and remain ordinary
lifecycle evidence.

### 5.1.1 Replay Attempt Identity

Replay asks storage to allocate and insert the outbox generation atomically as
`max(existing effective_attempt) + 1` across all outbox rows sharing the same
event-scoped delivery identity (`event_id`, `delivery_plan_id`,
`target_adapter`, normalized `target_channel`). `effective_attempt` is the
row's live `active_attempt` reservation when present, otherwise its finalized
`attempt_number`. SQLite computes this value while holding the same write
transaction that inserts the replay row. Replay therefore cannot allocate a
generation already reserved or finalized by a concurrent retry, cannot reclaim
a prior retry generation, and never mutates an existing live row. The same
ownership check that applies to live delivery also applies to replay after the
fresh row is created.

### 5.1.2 Live Ingress Replanning

Live ingress recovery does not allocate replay generations. If a fanout is
partially admitted, rerouting the durable ingress event MUST preserve each
target's existing outbox work, including retries that advanced or completed while
another target awaited admission. Creation MUST NOT clear scheduled backoff or
restart attempt numbering. The retry worker owns further dispatch of existing
work; live replanning may admit only targets whose requested generation has no
equal or newer existing row. See Storage Specification §9.3.

### 5.1.3 Replay Refusal Reconciliation

A replay generation allocated by the delivery coordinator can still be
refused before any native submission: post-allocation health admission
(which has no releasable reservation to defer against, because the
allocation is not an attempt-zero reservation), a content-authority denial,
or the final dispatch-start bound fence. Such a refusal is a decision, not
a failure: no `deliver()` call was made and no attempt evidence exists.

A refused replay generation MUST reach one deterministic terminal state and
MUST NOT remain as reclaimable outstanding work. When the refusal leaves
the generation non-terminal with no attempt evidence, the outbox authority
reconciles it: the generation transitions to terminal `cancelled` through
the guarded terminal transaction, which appends one `cancelled` lifecycle
receipt carrying the generation's delivery identity, attempt number,
`source="replay"`, and named `replay_run_id` in the same write. That write
MUST match the original owner and generation and MUST refuse an active
reservation or existing evidence for that attempt. The
reconciliation records one log line and never raises; if the guarded
transition does not commit (a competing transition won), the row keeps its
pre-existing semantics and the loss is logged once.

The reconciled generation is terminal, so recovery claims never select it
and a refused explicit replay is never auto-redispatched. Later replays of
the same obligation allocate the next generation above it and remain
unblocked. Refusals that already carry their own deterministic completion
— content-authority and dispatch-start bound denials finalize the
generation `dead_lettered`, adapter declines finalize through ordinary
attempt evidence and retry rules, and adapter-reported cancellation
follows the deferred-feedback transition — are unchanged by this
reconciliation. The refusal itself is surfaced once through the existing
diagnostics discipline; the reconciliation adds only its single record.

### 5.2 Replay Must Not Rewrite History

Replay MUST NOT update, delete, or modify existing receipt rows. Replay MUST
NOT alter existing outbox state for prior live generations. Replay origin is
distinguished by `replay_run_id`; `source` independently records whether a
particular attempt was dispatched by live delivery, replay execution, or the
RetryWorker.

### 5.3 Replay Isolation

Initial replay dispatches use `source="replay"` and persist `replay_run_id` on the
durable generation. Retry dispatches from that replay-origin outbox row use
`source="retry"` while preserving `replay_run_id`; replay origin is
provenance, not dispatch mechanism or lifecycle identity. The row's durable
`dispatch_source="replay"` marker is preserved across those retry-lane
reservations: a replay generation adopts no target-scoped content dependency,
so the content-authority check authorizes its redispatch — including the
recovery worker's read and the native-submission fence — only while the row
still carries that origin and the source admission hold is live. The retry
lane therefore never rewrites a replay origin, and a live-origin row's retry
lane never gains replay authority. Before asynchronous
hand-off, the pipeline freezes those facts together with exact delivery identity
and generation in `DeliveryAttemptProvenance`. Built-in callbacks echo that
envelope unchanged.

Core validates the callback envelope against the authoritative outbox row for
status, event, adapter, plan, channel, attempt generation, dispatch source, and
named replay run. The row's `dispatch_source` is the durable origin class and
the envelope's `source` is the attempt lane: they agree directly except that
the retry lane's `source="retry"` envelope is valid lineage over a preserved
replay origin or a live-origin first attempt. The latter exception applies
only to attempt 1, since reservation from zero records `live`; later
live-origin retry reservations record `retry`. Every other disagreement
refuses fail-closed. Every immutable receipt already carrying the same
`outbox_id`/generation must also agree with the envelope. That history is loaded
by `outbox_id` before identity/source validation so malformed evidence cannot be
hidden by the read used to verify it. A queued receipt supplies
parent/render/retry linkage only. If deferred feedback wins the first attempt-receipt append race, the validated
envelope remains sufficient lineage authority; MEDRE does not infer
live/replay/retry origin from row state or receipt timing. A receipt-history read
failure still fails closed. Feedback that does not match the validated row —
stale attempts, contradictory provenance, terminal or reclaimed rows — is
rejected; replay isolation never overrides row
validation. See [diagnostics-evidence.md](diagnostics-evidence.md) §15 for the
full requirement set.

### 5.4 Replay Non-Guarantees

Replay is operator-initiated, in-memory, and non-durable. It is not a crash
recovery mechanism, not an exactly-once transport-delivery guarantee, and not a
substitute for live delivery. Different or empty run IDs MAY produce duplicate
sends. A non-empty run ID atomically owns one target generation in shared storage,
but an ambiguous transport handoff later retried/recovered can still redeliver.

---

## 6. Recovery Boundary

### 6.1 Recovery Classifies and Claims Work

Startup recovery classifies non-terminal outbox items and claims them for
re-processing. Recovery actions are documented outbox transitions — they are
not delivery confirmations.

### 6.2 Recovery Must Not Invent Success

Recovery MUST NOT fabricate successful delivery outcomes. Recovery moves
outbox items from resumable states (`pending`, `retry_wait`, `in_progress`,
`queued`) back into the delivery pipeline. The pipeline then attempts delivery
and records the honest outcome. Recovery does not skip this step and does not
assume prior success.

### 6.3 Recovery Must Not Block Startup

Recovery diagnostics are read-only projections. The runtime MUST NOT block,
delay, or modify startup sequencing based on convergence severity, recovery
ownership classifications, or lifecycle convergence findings. See
[state-machines.md](state-machines.md) §6.3 and
[diagnostics-evidence.md](diagnostics-evidence.md) §21.5.

### 6.4 Recovery Ownership Evidence

Recovery ownership evidence documents what work was recovered and why. It is
an accountability mechanism, not a correctness guarantee. Recovery actions
MUST NOT be presented as proof of delivery. See
[diagnostics-evidence.md](diagnostics-evidence.md) §22.

---

## 7. Conformance Rules

1. No component MAY define a status string not present in the authoritative
   vocabularies (§2.1). New statuses MUST be added to `delivery_state.py`
   first, then to [state-machines.md](state-machines.md).

2. Receipt rows MUST NOT be updated or deleted after creation. The append-only
   invariant is absolute. See [state-machines.md](state-machines.md) §1.4.

3. Outbox transitions MUST follow the legal transitions defined in
   [state-machines.md](state-machines.md) §2.3 and the `OUTBOX_TRANSITIONS`
   table in `delivery_state.py`.

4. Terminal statuses (`sent`, `dead_lettered`, `cancelled`, `abandoned`,
   `suppressed` for receipts; `sent`, `dead_lettered`, `cancelled`, `abandoned`
   for outbox) MUST NOT have outgoing transitions.

5. Adapters MUST NOT directly mutate outbox rows or append receipt rows. The
   pipeline owns lifecycle transitions.

6. Replay MUST NOT modify existing receipt rows or live-sourced outbox state.
   Replay creates new evidence; it does not rewrite history.

7. Recovery MUST NOT fabricate delivery outcomes. Recovery reclaims work for
   re-processing; it does not assume success.

8. Projections, views, convergence diagnostics, and report dicts MUST NOT
   drive state transitions or write to storage.

9. The `delivery_status` view is read-only. Status changes MUST be effected
   by appending new receipt rows. See [routing-delivery.md](routing-delivery.md)
   §9.

10. Convergence diagnostics and lifecycle convergence findings MUST NOT repair,
    mutate, or block startup. They are detection-only systems. See
    [diagnostics-evidence.md](diagnostics-evidence.md) §21.5 and §23.3.

11. Deliveries to a target adapter whose current runtime health observation
    is not healthy MUST be deferred (§3.8), not attempted and failed.

12. Typed transient send failures MUST NOT log tracebacks (§3.8 rule 6); they
    carry exactly one WARN line. Non-transient and unexpected exceptions keep
    traceback logging as the regression guard.

13. Health-deferred obligations MUST redispatch on adapter recovery and MUST
    NOT exhaust attempts while deferred (§3.8 rules 4-5). Deferral MUST be
    expressed through existing outbox fields plus the `delivery_deferred`
    diagnostic category; no new persisted status is authorized.

---

## 8. Cross-Reference Index

This document normatively references the following specifications. Conflicts
between this document and any referenced specification are defects requiring
reconciliation in the same change. Neither document silently overrides the other.

| Document                                           | Domain                                                                                       |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| [state-machines.md](state-machines.md)             | Receipt and outbox state machines, transition graphs, invariants                             |
| [routing-delivery.md](routing-delivery.md)         | Route model, fanout, retry semantics, receipt schema, delivery_status view, failure taxonomy |
| [diagnostics-evidence.md](diagnostics-evidence.md) | Convergence diagnostics, recovery evidence, lifecycle convergence, evidence bundles          |
| `src/medre/core/engine/pipeline/delivery_state.py` | Internal code source for status vocabularies and transition tables                           |
