# Architecture

System architecture, pipeline stages, module boundaries, and data flow
constraints.

See also: [principles.md](principles.md), [event-model.md](event-model.md),
[adapter-runtime.md](adapter-runtime.md),
[routing-delivery.md](routing-delivery.md).

---

## 1. Pipeline Overview

Events flow through a fixed sequence of stages. Each stage has a defined
responsibility and produces traceable output. The runtime implements
**six** top-level stages, defined by the `PipelinePhase` enum in
`src/medre/core/engine/phases.py`: `INGRESS`, `DEDUP`,
`RESOLVE_RELATIONS`, `STORE`, `ROUTE`, `DELIVER`. Ingress-time conversation
identity assignment happens inside `RESOLVE_RELATIONS` execution (see §2), while
current conversation ancestry is a separate rebuildable projection repaired after
storage facts change and overlaid before routing/rendering. Neither operation is a
separate `PipelinePhase`.

```text
[Adapters] --> ingress --> dedup --> resolve_relations --> store
                                                  |
                                            route
                                                  |
                                            deliver
                                                  |
                                     receipt (append-only)
```

## 2. Stage Descriptions

| Stage                 | Responsibility                                                                                                                                                                                                                                                                                                                                                        | Ends With                                                            |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| **Ingress**           | Validate required fields (`event_id`, `event_kind`, `source_adapter`) on inbound canonical events. Reject malformed events at the boundary.                                                                                                                                                                                                                           | Validated event in memory.                                           |
| **Dedup**             | Check the inbound native-message ref (`source_native_ref`) against persisted refs. Suppress duplicate native refs before storage to prevent echo loops.                                                                                                                                                                                                               | Duplicate suppressed (returns `[]`); or unique event.                |
| **Resolve Relations** | Resolve event-level relations by looking up `target_native_ref` → `target_event_id` mappings via `RelationResolver`. Preserve unresolved refs unchanged. Assign the **ingress-time** `root_event_id` / `conversation_id` snapshot via `ConversationGraphAuthority` using the first currently resolvable relation target.                                              | Event with the admission-time relation/identity snapshot populated.  |
| **Store**             | Persist the canonical event and inbound `NativeMessageRef` as immutable facts. Reconcile `conversation_membership` from the now-current event/relation/native-ref graph, and overlay current membership on the in-memory event before downstream work. Unresolved native relations may be re-resolved on that in-memory copy, never by updating stored relation rows. | Immutable facts durably stored; current derived membership repaired. |
| **Route**             | Match the stored event against registered routes via `Router.match`. Create a `DeliveryPlan` per target using `FallbackResolver`. Attach route-level retry policies.                                                                                                                                                                                                  | Ordered list of `(Route, DeliveryPlan)` pairs.                       |
| **Deliver**           | `PipelineRunner` fans out ordered target work to `DeliveryCoordinator`. For each target the coordinator sequences replay/loop/policy/capability preflight, capacity ownership, `OutboxManager`, runner-owned relation enrichment, `TargetDeliveryService`, and lifecycle finalization.                                                                                | `DeliveryOutcome` per target; receipt in storage.                    |

### Stage Invariants

1. **Ingress**: Events missing `event_id`, `event_kind`, or `source_adapter` raise `ValueError`.
2. **Dedup**: Suppressed duplicates produce no `DeliveryReceipt`. Evidence is recorded via `RuntimeAccounting` counters only.
3. **Resolve Relations**: Relation resolution and ingress identity assignment produce immutable in-memory copies. They never mutate an already stored event/relation row.
4. **Store**: Canonical events, relations, and native refs are immutable facts. `conversation_membership` is derived current state and MAY be updated idempotently. A late relation target affects routing/rendering only through an in-memory relation refresh plus the current conversation projection; historical rows are not rewritten.
5. **Route**: An event that matches zero routes produces no deliveries and no receipts. The pipeline returns an empty outcome list.
6. **Deliver**: Each target is independent — one target's failure does not prevent sibling deliveries. `DeliveryCoordinator` is orchestration only: it does not re-decide routing, rendering, retry policy, receipt lifecycle, or outbox transitions. Once a runtime delivery-capacity slot is acquired, that slot is released on every exit path, including cancellation during outbox creation and failure while finalizing the outbox. Every attempted adapter delivery produces append-only receipt evidence through the existing lifecycle authorities. Receipt and outbox state machines are defined in [state-machines.md](state-machines.md).

### Conversation Projection Convergence

`ConversationProjectionService` owns current relation ancestry independently of the
canonical ingress snapshot. The selected parent is the first stored relation, in relation
order, whose target currently resolves to an existing canonical event. Explicit
`target_event_id` values are authoritative; a missing explicit canonical target does not
fall back to the same relation's native reference.

When a canonical event or native-message mapping becomes available, the projection uses
reverse relation traversal to recompute dependent children and descendants. Incremental
repair/rebuild operations are serialized by the projection authority so an older
calculation cannot overwrite the result of a newer completed repair. Runtime startup
checks persisted projection revision/cleanliness **after storage initialization and
before pipeline workers or adapters start**. Dirty, interrupted, or older-revision state
triggers a deterministic paged rebuild; a clean current marker skips the full scan. This
makes interrupted incremental repair self-healing without mutation of evidence.

The projection is required to be idempotent and arrival-order convergent. The same final
set of immutable events, relation rows, and native refs must yield the same semantic
membership whether parents arrive before or after children.

### Future Extension Points

The following stages are reserved for future implementation and have no current
code path: **enrich**, **transform**, **event policy**.

These stages are described below for planning purposes only. They MUST NOT be
referenced as implemented behavior.

| Reserved Stage   | Intended Responsibility                                                                      | Insertion Point                    |
| ---------------- | -------------------------------------------------------------------------------------------- | ---------------------------------- |
| **Enrich**       | Attach supplementary data (identity resolution, geo lookups, radio metadata normalization).  | After **store**, before **route**  |
| **Transform**    | Convert enriched events into target event kinds. Each transform declares input/output kinds. | After **enrich**, before **route** |
| **Event Policy** | Rate limiting, content filtering, permission checks on transformed events.                   | After **transform**, before route  |

When implemented, each extension stage MUST produce derived events with
`parent_event_id` and lineage, and MUST NOT mutate the original stored event.

## 3. Data Flow Constraints

1. Events flow in one direction through the pipeline. No cycles.
2. Adapters never call other adapters directly.
3. All inter-adapter communication goes through the pipeline.
4. The canonical event log and relation/native-ref facts are the persistent historical record. `conversation_membership` is a rebuildable current-state projection, not additional event history.
5. Adapter state (connection status, queue depth) is tracked separately from events.

## 4. Module Boundaries

### 4.1 Package Layout

```text
src/medre/
  adapter_registry.py  lazy built-in adapter type/assembly metadata
  cli/            argument parsing, command dispatch, I/O formatting
  runtime/        builder, app, route engine, operational tooling
  core/           event model, storage, pipeline, routing, rendering
    contracts/    adapter protocol and contract types
    events/       bus, canonical event, schema, kinds
    storage/      backend, SQLite implementation
    engine/       pipeline runner, per-target delivery coordinator, replay
    routing/      models, router, stats
    planning/     delivery plan, fallback resolution, relation resolution
    rendering/    renderer pipeline, text renderer
    policies/     transport-neutral policy helpers
    identity/     actor model, resolver
    lifecycle/    states, manager
    observability/ logging, metrics, sanitization
    supervision/  capacity controller, health, diagnostics
    diagnostics/  replay metrics, snapshot
  adapters/       per-transport packages plus shared dispatch infrastructure
    fakes/        fake adapters for testing
  config/         loader, model, env overrides, paths, sample generation
    adapters/     per-transport config dataclasses and credential helpers
    routes/       route configuration models
  plugins/        scaffolding: Plugin protocol, PluginCapability enum
```

### 4.2 Import Rules

| Layer                 | May Import From                                                       | Must Not Import From                |
| --------------------- | --------------------------------------------------------------------- | ----------------------------------- |
| `adapter_registry.py` | stdlib only; concrete modules are lazy symbol strings                 | concrete adapter/config SDK imports |
| `core/`               | `core/` only                                                          | `adapters/`, `config/`, `runtime/`  |
| `config/`             | `config/`, `medre.adapter_registry`                                   | `adapters/`, `runtime/`             |
| `adapters/`           | `core.*`, `config.adapters.*`, `medre.adapter_registry`               | Other adapter packages, `runtime/`  |
| `runtime/`            | `core.*`, `config.*`, `medre.adapter_registry`; adapter assembly refs | —                                   |

### 4.3 Key Invariants

- **CLI commands never import adapter implementations directly.** The `run`
  command calls `RuntimeBuilder` which handles adapter construction.
- **Adapter assembly has one declarative source of truth.**
  `medre.adapter_registry` owns lazy built-in type metadata; `RuntimeBuilder`
  executes that metadata. Neither generic config nor runtime code enumerates
  concrete transports independently.
- **`core/` is transport-agnostic.** No module under `core/` imports from
  `adapters/` or `runtime/`.
- **Config package follows the same no-adapters, no-SDK rule as core.**

Import-time call analysis MUST distinguish lambda creation from invocation.
It examines eagerly evaluated defaults and decorators, skips deferred lambda
bodies, and includes immediately invoked lambda bodies exactly once.

## 5. Adapter Roles

| Role             | Description                                                               | Examples                            |
| ---------------- | ------------------------------------------------------------------------- | ----------------------------------- |
| **TRANSPORT**    | Moves data to/from a physical or logical transport layer.                 | Meshtastic, MeshCore, LXMF, Bitchat |
| **PRESENTATION** | Presents events to human users. Handles formatting, threading, reactions. | Matrix, Discord, Telegram, IRC      |
| **HYBRID**       | Both transports and presents simultaneously.                              | Chatmail, SimpleX Chat, XMPP        |

## 6. Cross-Transport Comparison

All separately installed adapters published in `.github/adapter-compatibility.json`
use the same core contracts. The roles below describe their native interface; they
do not determine support priority. See the [transport profiles](transport-profiles/README.md)
for capabilities and [delivery lifecycle](delivery-lifecycle.md) for confirmation
authority.

| Adapter      | Role         | Conversation address                   | Native handoff boundary                                                                                 |
| ------------ | ------------ | -------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| Bitchat      | Transport    | One public mesh room (default `#mesh`) | Local BLE handoff to the backend; public broadcast carries no recipient acknowledgement.                |
| Chatmail     | Hybrid       | Profile-local decimal chat ID          | Native local queue, followed by correlated SMTP acceptance feedback.                                    |
| Discord      | Presentation | Allowlisted guild channel ID           | Native send acceptance feedback; no recipient delivery or read evidence.                                |
| IRC          | Presentation | Configured channel                     | Paced `PRIVMSG` write; a correlated server echo carrying a `msgid` upgrades to remote-service evidence. |
| LXMF         | Transport    | Destination hash                       | Asynchronous SDK submission; later delivery observations retain destination scope.                      |
| Matrix       | Presentation | Room ID                                | Homeserver accepts an event; sync readiness is separate.                                                |
| MeshCore     | Transport    | Channel or configured contact          | SDK companion handoff; radio feedback has its own evidence scope.                                       |
| Meshtastic   | Transport    | Channel index                          | SDK radio handoff; packet observations do not prove recipient delivery.                                 |
| SimpleX Chat | Hybrid       | Profile-local group:ID or contact:ID   | Native local queue; no recipient confirmation is inferred.                                              |
| Telegram     | Presentation | Allowlisted chat ID or chat/topic pair | Native send acceptance feedback; no recipient delivery or read evidence.                                |
| XMPP         | Hybrid       | Bare room or peer JID                  | Local TLS transport write; an own-room echo is correlation evidence.                                    |

The [Session transport profile](transport-profiles/session.md) documents an
unreleased prototype adapter outside the curated compatibility snapshot; it is
not part of this comparison.

Payload budgets, encryption policies and relation support belong to each
adapter's declared capabilities and configuration. Mesh packet budgets are
byte limits, not universal character counts or recipient guarantees.

## 7. Runtime Orchestration

`MedreApp` (`src/medre/runtime/app.py`) owns process-level startup, shutdown,
and supervision order. `RuntimeBuilder` (`src/medre/runtime/builder.py`) is
the single assembly point that constructs the runtime and wires the capacity
controller. The sequences below are normative ownership invariants; state
vocabulary for individual transitions is owned by
[state-machines.md](state-machines.md) and shutdown handoff semantics by
[durable-ingress.md](durable-ingress.md).

### Process lifecycle transitions

The process-level `RuntimeState` graph is independent of the adapter's eight
states and the two **durable** delivery state machines. Runtime transitions
MUST follow `runtime_transition_allowed` in `runtime/app.py`:

- `INITIALIZED` → `STARTING` or `FAILED`.
- `STARTING` → `RUNNING` or `FAILED` (startup owns cancellation and rollback).
- `RUNNING` → `STOPPING` or `FAILED`.
- `STOPPING` → `STOPPED` or `FAILED`.
- `FAILED` → `STOPPING` only, for a cleanup attempt.
- `STOPPED` is terminal for this app instance.

Repeated assignment of the current state is idempotent. An illegal transition
MUST raise before mutating the state or emitting a runtime event. A late
asynchronous failure MUST NOT reopen a stopped runtime. These states remain
in-memory observations; they do not create or repair durable outbox work.

### 7.1 Startup Order

`MedreApp.start()` MUST bring up subsystems in this order:

1. Storage initialization (an unsupported schema catalog fails startup).
2. Conversation-projection rebuild/check — after storage facts exist and
   before any worker or adapter can consume stale pre-crash projection state.
3. Pipeline runner (which fans target work out to `DeliveryCoordinator`).
4. Durable-ingress worker construction — LIVE scope only — with processing
   deferred until adapter startup completes so cursor-owned adapters can
   admit work while delivery targets are still coming up.
5. Outbox dispatcher construction whenever storage is present (LIVE scope only).
   Initial dispatch MUST remain active independently of automatic retry policy.
6. Adapters, scheduled concurrently in sorted `adapter_id` order. Each start
   MUST receive a cooperative deadline from runtime.adapter_start_timeout_seconds
   (60 seconds by default). Expiry MUST cancel setup and retire partial resources
   before classifying that adapter as FAILED. An adapter's own timeout MUST retain
   its native diagnosis. Start failures MUST NOT abort sibling adapters. Adapter
   code MUST cooperate with cancellation; synchronous SDK threads require their
   own bounded embedding or worker-process boundary. A coroutine deadline does
   not terminate native threads or guarantee immediate process exit.
7. LIVE worker activation at the post-adapter boundary: after every
   adapter has reached its terminal startup state (READY or FAILED) and
   startup-derived route readiness has been computed, the retry worker
   and the durable-ingress worker start. A worker claim cycle MUST NOT
   dispatch due work into an adapter that is still starting: real
   adapters refuse delivery until started, so an early cycle would
   consume a transport attempt — permanently classifying durable work —
   purely from ordering rather than from any transport outcome.
   Construction (steps 4-5) and activation (this step) are deliberately
   different; construction does not imply activation. Startup-failure
   cleanup and shutdown already handle a constructed-but-not-started
   worker.

Startup outcomes: zero adapters started (including build failures) raises
`RuntimeStartupError` after core cleanup; partial adapter startup enters
`RUNNING` with degraded health; full startup enters `RUNNING` healthy.

### 7.1.1 Startup Scope

`start(scope=...)` selects one of two execution scopes:

- **LIVE** (default) is the full runtime: storage, projection, pipeline,
  adapters, and both workers (steps 4, 5, and 7).
- **REPLAY** starts the same delivery core (steps 1-3 and 6) for
  side-effect replay executions but constructs neither worker. Due
  `pending` / `retry_wait` outbox rows and pending durable-ingress rows
  belong to the live authority and stay untouched by a replay execution.
  Live ingress received by started adapters during replay still crosses
  the durable admission boundary: rows are admitted durably and
  processed by the next LIVE start — never dropped.

Scope also gates startup-derived route enforcement. Route readiness is
computed in both scopes from the adapter startup classification:

- A LIVE route whose every target failed startup is removed: planning
  into a never-started adapter would dead-letter every fresh delivery,
  so the route is unregistered instead of preserved to fail. This target
  safety condition takes precedence when the source also failed startup.
- A LIVE route whose startup failure is source-only is kept: routing a
  stored canonical event keys off the event's recorded source adapter,
  not a live connection, so already-recorded canonical work (including
  admitted durable ingress) must still reach its surviving targets.
  Fresh live ingress cannot arrive from an adapter that never started,
  so keeping the route plans nothing into the failed adapter.
- REPLAY removes no routes: replay selection executes stored events
  explicitly, and a pruned route would misreport the execution as "no
  routes matched" instead of delivering to surviving targets (or failing
  per-target, truthfully, when targets are down). The readiness report
  still records every skip.
- DEGRADED routes (some targets surviving) stay registered in every
  scope: partial target loss keeps honest per-target outcomes.

### Signal-driven CLI shutdown

A serviced CLI shutdown signal MUST wake the run loop without waiting for its
fallback poll. The app-side shutdown waiter MUST remain owned, and its failure
MUST surface through cleanup even when a signal completes concurrently. Repeated
signals MUST NOT interrupt native-owner retirement.

Signal receipt counts are a bounded observation. With an exclusively owned
wakeup pipe and available capacity, bytes count CPython C-handler deliveries,
including deliveries coalesced into a single Python servicing round. An existing
host wakeup descriptor MUST be restored immediately after probing; captured probe
bytes MUST be forwarded subject to that descriptor's capacity. Unsupported or
shared wakeup ownership falls back to Python-handler counts. The first-request
timestamp records servicing time and MUST NOT be presented as native delivery
time while the interpreter is blocked.

### 7.2 Shutdown Order

`MedreApp.stop()` MUST tear down in reverse dependency order:

1. Replay engine cancelled.
2. Durable-ingress worker told to stop claiming rows; the active ingress row
   and the subsequent delivery/replay drain share one
   `limits.shutdown_drain_timeout_seconds` deadline (see
   [durable-ingress.md](durable-ingress.md)).
3. Capacity controller `stop_accepting()` — no new delivery work is admitted.
4. Outbox dispatcher stop within the same drain deadline. A retained native
   dispatch that resists cancellation ends shutdown in `FAILED`; pipeline,
   adapters and storage MUST remain available until that dispatch exits.
5. In-flight delivery/replay work drained within the deadline remainder.
   Deliveries not completed by the deadline are abandoned with persisted
   `shutdown_rejection` evidence (see [state-machines.md](state-machines.md)
   §2.5).
6. Adapters stopped in reverse start order, each under a two-stage deadline:
   a cooperative completion stage, then forced cancellation with bounded
   grace, then abandonment. Abandoned adapter-stop tasks are retained rather
   than discarded.
7. Inbound admission closed and drained, then pipeline runner stopped.
8. Storage closed.

External cancellation arriving during shutdown is deferred, not dropped:
pending cancellations are drained, core cleanup runs, and the cancellation is
re-raised after cleanup. Unfinished ingress or retained outbox dispatch prevents
dependency teardown rather than closing resources beneath a native owner.

### 7.3 Authority Boundaries

- The outbox dispatcher (`RetryWorker`) owns initial/retry polling, claiming,
  capacity admission, and retry events only. Durable outbox/retry state transitions are owned by the
  delivery lifecycle authority (see [delivery-lifecycle.md](delivery-lifecycle.md)).
  Durable double-process protection is the outbox claim (`worker_id` +
  `lease_until`), not process-local state. Named replay uses one additional
  process-local exact-run gate only to order duplicate admission before capacity;
  its durable cross-process idempotency authority is still the transactional
  `(DeliveryIdentity, replay_run_id)` outbox claim.
- The pipeline runner delegates per-target orchestration to
  `DeliveryCoordinator`; the coordinator sequences preflight, capacity,
  outbox, enrichment, target delivery, and finalization, and does not
  re-decide routing, rendering, retry policy, or lifecycle transitions.
- Terminal runtime states: success ends `STOPPED`; a separate error,
  cancellation, unfinished ingress, or a retained native outbox dispatch ends
  `FAILED`. A successful stop that abandons
  capacity drain after the deadline still ends `STOPPED` — the abandoned
  work is persisted as `shutdown_rejection` receipts with
  `error="shutdown_drain_timeout"` and the projection-clean marker is
  skipped, but no error is raised. `shutdown_status="drain_timeout"` is a
  diagnostic classification emitted by `core/evidence/shutdown.py` and is
  orthogonal to the runtime terminal state.
