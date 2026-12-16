# Development priorities

MEDRE's delivery foundation has durable fanout, scoped native references,
generation-bound ownership, restart recovery and conservative confirmation
semantics. Build visible messenger features and usable recovery on that
foundation. Keep protocol details in adapters and delivery authority in core.
A capability declaration is an implemented and qualified contract, rather than a
list of upstream protocol possibilities. The
[contract gap register](contract-gap-status.md) tracks the status of each gap
this program advances.

## Coordinated work program

The next presentation increment verifies sender fidelity through installed
provider registration, configured routes, and destination rendering. Use the
result to promote adapter pins and reconcile the current schemas and samples.
Release the common default formatter before providers depend on it. Qualify
mesh-only routes, restart with a completed sibling, and attachment fallback
against an explicitly recorded lab selection.

The [compatibility manifest](../../.github/adapter-compatibility.json) records
the selected adapter source revisions. Released wheels must satisfy their own
declared dependencies. Record the lab and backend commits and independent
receiver evidence for each tested configuration in the
[native evidence index](native-evidence-index.json).

| Order | Work package                                    | User-visible outcome                                                                                             | Acceptance boundary                                                                                                                                                                 |
| ----- | ----------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1     | Current recovery guidance                       | Explain whether each destination is waiting, active, uncertain or finished, and offer a scoped preview.          | Shared authority for recover/evidence, admitted-before-receipt work, no native resend, schema and SQLite/CLI regressions.                                                           |
| 2     | Content lifecycle and expiry                    | Choose relay-only, recent-context or history retention without losing retry ownership.                           | Explicit persisted content identity/availability, delivery and reply holds, bounded optional/plugin grants, hard privacy ceiling, metadata-only preview before collection.          |
| 3     | Exact-destination recovery preview              | Recover one failed conversation without including completed sibling channels.                                    | Typed destination selection used identically by preview and delivery; fail closed on ambiguous or changed plans; generation and named-run identity retained.                        |
| 4     | SimpleX native reply vertical                   | Display a real quote in a destination client while retaining sender/origin text.                                 | Immutable profile/user/conversation/item target in ledger, pinned native lookup/send contracts, fallback and budget checks, restart fence, independent peer proof before promotion. |
| 5     | Guided first-run and presentation               | Connect two conversations without reading deployment or protocol internals first.                                | Short install/check/connect/route/run journey, linked deployment reference, honest storage notice, runnable fake presentation example and explicit supported/extension boundaries.  |
| 6     | Recovery decisions for uncertain handoffs       | Record a deliberate operator resolution with an inspectable audit trail.                                         | Proof-specific decision model, compare-and-swap against exact observed generation, stale decision refusal, no inferred non-acceptance and no implicit resend.                       |
| 7     | Principal-aware Matrix application services     | Distinguish bot display attribution from authorized virtual-user or account sends.                               | Persist the selected principal before native dispatch, scope references/crypto to it, prove restart and mutation authorization with real peers.                                     |
| 8     | Bounded operational readiness and qualification | Understand encrypted-room behavior, context fidelity, sustained fanout, backlogs, shutdown and storage pressure. | Feature-specific independent peers, mixed-workload measurements, bounded queues and secret-free diagnostics; retain the existing all-pairs baseline.                                |

Current recovery guidance is implemented. Exact-destination inspection and
per-event content dependency counts establish read-only boundaries; neither
executes recovery nor authorizes expiry. The exact-cancellation authority is
available through the confirmed local-owner `medre resolve` command, with
read-only audit inspection through `medre inspect decisions`. A versioned
content policy preview provides the decision model. Canonical content identity,
transactional source/outbox dependencies, metadata-only event inspection,
source-held reply/replay reads and exact dispatch fences are implemented.
Guarded ingress completion and every terminal outbox transition settle their
content ownership in the same transaction
([terminal owner settlement](../spec/content-runtime-authority.md#terminal-owner-settlement-and-release-assessment)),
and the read-only release assessment classifies candidate copies, active
owners and unmeasured scopes without selecting bytes. Exact-event
isolated-content collection is available through the opt-in, relay-only
`medre storage collect` workflow, which defaults to retain mode
([guarded logical collection](../spec/content-collection-guard.md)).
Automatic periodic collection additionally exists behind the explicitly
enabled `relay-only` `content_retention` policy: the runtime's single
owner-fenced collection worker sweeps epoch-scoped candidates with
bounded batches and backoff (disabled by default; REPLAY scope excluded;
[content retention](../spec/content-retention.md)). The qualified vertical
is covered end to end by the automatic-collection qualification suites: the
clock and policy boundaries (duplicate activation, disable across restarts,
exact staleness and watermark equality, grant expiry and revocation, unknown
schema refusal, corrupt admission identity, empty versus absent body,
nonmonotonic event IDs), the transaction/race families driven through the
real worker and storage (pending siblings, queued native handoffs,
uncertain in-flight sends, guarded snapshot retirement, grant revocation
between page and collect, opaque metadata, shared attachments and radio
plans, restart after commit-before-bookkeeping, SQLite lock contention,
mid-scan cancellation, failed candidate reads, replay-scope exclusion with
live CLI activation, and the no-resend invariant), and the fake-adapter
mixed-workload sweep proving routing facts, delivery evidence, native
references, and conversation identity survive collection exactly. The
bounded mixed-workload measurement lives in
`scripts/measure_retention_workload.py`: two runs of the same seeded mix
with the collector disabled and enabled report phase throughput,
per-event collect duration percentiles, transient-lock occurrences, and
database/sidecar snapshots before and after storage close — measurements, not performance verdicts, with no
physical space recovery claim.

Chatmail native replies have passing dedicated two-profile GreenMail
qualification, including native quote and sender/origin presentation after
reconnect and restart. SimpleX declares native quote replies with thread and
plain-text fallbacks (#519). Adapter-owned peer and boundary campaigns recorded
independent recipient observations at their tested source pairs;
repeat qualification against changed pins remains tracked under G05/G08.
Privacy policy design and
optional plugin retention share the
[content lifecycle design](content-lifecycle.md); presentation alternatives
and application-service scope are described in the
[presentation guide](../ops/message-presentation.md).

## Storage development contract

Develop against one current schema and API contract. Preserve incompatible
databases for an explicit operator recovery or reset decision. Initialization applies only explicitly
allowlisted, structurally exact additive catalog changes in one SQLite write
transaction after validating the predecessor catalog exactly; the allowlist
is specified in
[storage](../spec/storage.md#10-database-compatibility-policy). Unrecognized transformations, including constraint narrowing, remain refused;
allowlisted constraint widenings follow the guarded additive policy. Changes to released catalog generations require explicit
forward migration and preservation, rollback and restart tests under the
[versioning policy](versioning-policy.md). Known predecessors migrate at
writable open; unsupported catalogs are preserved for recovery or deliberate
reset, not silently discarded.

## Architecture decisions

MEDRE remains independently installable. The supervisor, radio, and native
sender vary by deployment. Core owns canonical admission, configured routing,
retention, and durable work for each destination in all of them.

| Deployment         | Process and transport ownership                                                                                                              |
| ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------- |
| Standalone         | The operator's service manager supervises MEDRE. Each adapter uses the configured native account or device.                                  |
| Radio-only         | The service manager supervises MEDRE. Each selected radio endpoint owns its own link and identity.                                           |
| openHop-managed    | openHop supervises the MEDRE service and owns the companion and radio it provides. MEDRE connects through the existing MeshCore adapter.     |
| Shared Matrix room | Each bridge has its own supervisor and authenticated Matrix account. Each applies its own route policy and explicitly configured peer trust. |

Adapters interpret native handoffs. Independent receiver observations establish
recipient receipt. Recovery decisions remain scoped to the local owner and
the exact destination and generation.

- Continue qualifying the existing openHop managed service. Revisit a general
  MEDRE event-plugin host under [G04](contract-gap-status.md#register) when two
  independent deployments need the same transport-neutral decision and can
  specify its authority, failure policy, and restart behavior.
- Reuse `DeliveryAuthorityResolver` for present delivery state. Receipt append
  order remains historical evidence where a mutable generation owns the target.
- Keep guidance read-only. Execution requires a separate decision interface;
  avoid adding write flags to a diagnostic command or bypassing attempt fences.
- Model exact replay selection with typed destination identity rather than a
  string combining adapter, channel and plan. Preserve context kinds and native
  IDs; do not interpret transport addressing in core.
- Reuse core-computed relation target facts for native conversation features.
  Adapters validate their own native profile and conversation immediately before
  submission. Do not reconstruct trusted bindings from rendered text or metadata.
- Bind reply targets and fallback bytes to durable attempts. An accepted operation
  stays authoritative across renderer changes; uncertainty never becomes proof
  of non-acceptance merely because a worker or process restarted.
- Keep source author, display attribution and authenticated bridge account
  separate. Preserve readable attribution when a native feature falls back.
- Add shared interfaces after two real implementations establish a common need.
  Do not create a universal messenger or queue framework around hypothetical
  attachments, read markers, puppeting or upstream SDK features.
- Qualify properties with focused recipient observations. Preserve the existing
  42-direction baseline instead of repeating it for every adapter change.

## Execution and review

Reproducible native qualification now covers the executed LXMF core replay and
MeshCore companion-protocol replay with source/SDK/attempt-bound proof.
Core-rendered MeshCore single packets share the guarded multipart boundary and
its retained uncertainty checks. Companion conformance remains distinct from
RF or recipient acceptance.

The Docker-gated Meshtastic core-replay suite now covers selected and refused
native submissions through the pinned adapter. A separate observer is still
needed for native acceptance claims beyond local SDK submission.

Producer-side ingress pressure is measured and accounted on `main`. The
runtime-wide admission gate bounds admitted work with per-source fair shares;
Meshtastic and MeshCore also enforce separate adapter-local callback budgets.
The gate's refusal facts enter durable pressure accounting when storage is
available. Producer-side refusals pass through the content-free, bounded,
best-effort `ProducerPressureReport` sink: SDK reports that cannot be staged
or absorbed by the owner loop are absent from durable aggregates. Neither a
zero aggregate nor a missing pressure row proves there was no overload.
`medre inspect pressure` exposes persisted observations and outage gaps.
A deterministic sustained-contention suite qualifies simultaneous sources,
a blocked SQLite writer, and a sustained storage-failure window. Retained
gate-refusal evidence during an outage is bounded with saturating discard
accounting; recovery persists a durable accounting-gap record.
Process-lifetime qualification covers the producer pressure collector across
sequential adapter session binding and the shutdown fence. The
[durable ingress](../spec/durable-ingress.md) specification records these
boundaries at their evidence tiers. Keep any adapter changes separate from
new recovery authority.

Native reconciliation previews remain read-only. A send-capable resolution of
uncertain work still depends on scoped transport non-submission proof;
timeout, silence, restart and post-handoff rejection do not supply it. Deadline
sweep enablement, transport-owned retention and security-specific transport legs
retain their separate acceptance boundaries in the gap register.

Each work package needs an independently reviewable branch and atomic commits by
concern. Runtime changes include tests, specification, schema where applicable,
and release impact in its PR description. Adapter features qualify against an exact core revision;
core selects exact landed adapter revisions after their own CI passes.

Use targeted domain tests and pinned SDK contracts locally. Let CI run full
adapter/core suites and supported-Python matrices. Record real peer observations
separately from mock/SDK-shape contracts. Merge only the work that has met its
own acceptance boundary; unrelated qualification campaigns do not block progress
on independent packages.
