# Routing and Delivery Specification

> **Status:** Active
> **Classification:** Normative
> **Authority:** Authoritative specification for MEDRE route model, fanout, loop suppression, delivery planning, retry/outbox semantics, failure taxonomy, local acceptance vs remote delivery, and non-goals.
> **Last reviewed:** 2026-09-27

This document is the single normative reference for everything between "the pipeline has a derived event ready to deliver" and "the adapter reports back with a receipt." An implementer MUST be able to build routing and delivery from these definitions without consulting any other document.

## 1. Conformance

The key words **MUST**, **MUST NOT**, **REQUIRED**, **SHALL**, **SHALL NOT**, **SHOULD**, **SHOULD NOT**, **RECOMMENDED**, **MAY**, and **OPTIONAL** in this document are to be interpreted as described in RFC 2119.

## 2. Route Model

### 2.1 RouteSource

A `RouteSource` describes where a route matches events from.

```python
@dataclass
class RouteSource:
    adapter: str | None              # Adapter instance name, or None for any
    event_kinds: tuple[str, ...]     # Event kinds to match (e.g., ("message.text", "telemetry"))
    channel: str | None              # Source channel/filter, or None for any
    origin_label: str | None = None  # Route-level source attribution label, or None for unset
```

Matching rules:

| Field         | Match behavior                                                                                            |
| ------------- | --------------------------------------------------------------------------------------------------------- |
| `adapter`     | Exact match on adapter instance name. `None` is a wildcard matching any adapter.                          |
| `event_kinds` | Non-empty: event MUST have an `event_kind` present in this list. Empty: wildcard matching any event kind. |
| `channel`     | Exact match on the event's `source_channel_id`. `None` is a wildcard matching any channel.                |

All three fields are ANDed together. A source matches only when every non-None field matches the corresponding event field.

### 2.2 RouteTarget

A `RouteTarget` describes where a route delivers events to.

```python
@dataclass
class RouteTarget:
    adapter: str | None = None                # Target adapter instance (concrete on every expanded route)
    channel: str | None = None                # Target channel/room/topic, or None for adapter default
    destination: RouteDestination | None = None  # Structured destination for identity-based addressing
```

Every expanded route carries a concrete `adapter`: the configuration model
requires destination adapters per route and expansion assigns one to each
target (Section 2.6).

`channel` and `destination` are mutually exclusive addressing modes. See Section 2.4 for precedence rules.

### 2.3 RouteDestination

A `RouteDestination` provides structured addressing for adapters that use identity-based or hash-based delivery.

```python
@dataclass
class RouteDestination:
    kind: str  # channel, or a kind declared by an installed adapter
    destination_hash: str | None     # Hash or opaque ID (e.g., LXMF destination hash)
    destination_name: str | None     # Human-readable name for config readability
    metadata: dict = field(default_factory=dict)  # Extensible destination-specific parameters
```

The `kind` field determines the addressing model. Core MUST validate the common
shape and the generic `channel` kind. Native kinds MUST be declared through an
installed adapter's `DestinationSpec`; its pure validator MUST enforce native
address rules without importing SDKs or performing I/O. Conflicting kind owners
MUST be rejected. Unknown kinds MUST fail configuration validation. Custom
address parameters travel in `metadata`, so new platforms need no core parser
change. A native kind MUST be supported by the configured destination adapter;
loading and runtime assembly MUST reject mismatched targets before construction.
The first-party kinds are:

| kind                 | Addressing model      | Key fields                                                        |
| -------------------- | --------------------- | ----------------------------------------------------------------- |
| `"channel"`          | Logical channel name  | `destination_name` holds the channel name                         |
| `"lxmf_destination"` | LXMF destination hash | `destination_hash` holds the 16-byte hex hash                     |
| `"meshcore_contact"` | MeshCore contact      | `destination_hash` or `destination_name` identifies the contact   |
| `"matrix_room"`      | Matrix room ID        | Resolved via adapter's `connection.rooms` config, not stored here |

### 2.4 Channel vs Destination Precedence

**Rule 1:** `channel` is for channel-addressed adapters. Use `RouteTarget.channel` for adapters where delivery targets a logical channel, room, or slot. The adapter resolves the logical channel name to its native address internally.

**Rule 2:** `destination` is for identity/hash/contact-based addressing. Use `RouteTarget.destination` for adapters where the target is a specific entity, not a named channel.

**Rule 3:** When `destination.kind` is `"channel"` or `"matrix_room"`, `channel` MUST be `None`. Setting both `channel` and `destination` with `kind="channel"` is a configuration error.

**Rule 4:** Matrix room mapping is not stored in `RouteDestination`. Routes reference channels by logical name. The Matrix adapter's `connection.rooms` config maps logical names to Matrix room IDs. Routes MUST NOT contain Matrix room IDs directly.

**Rule 5:** A configured `dest_destination` addresses one transport-specific entity and therefore MUST have exactly one `dest_adapter`. Fan-out to multiple adapters requires separate routes so each target has an unambiguous transport-specific addressing contract.

| Scenario                            | `channel`     | `destination`                                    |
| ----------------------------------- | ------------- | ------------------------------------------------ |
| Deliver to Matrix room "general"    | `"general"`   | `None`                                           |
| Deliver to LXMF peer                | `None`        | `RouteDestination(kind="lxmf_destination", ...)` |
| Deliver to adapter default          | `None`        | `None`                                           |
| Deliver to MeshCore channel by name | `"emergency"` | `None`                                           |

### 2.5 Route

```python
@dataclass
class Route:
    id: str
    source: RouteSource
    targets: list[RouteTarget]
    priority: int = 100
    fanout_strategy: str = "broadcast"
    ownership: str = "shared"
    enabled: bool = True
    policy: RoutePolicy | None = None
    forward_typing: bool = False
    typing_only: bool = False
```

- `id` MUST be unique across the expanded runtime route set. Duplicate expanded IDs are a startup/preflight error.
- `targets` is a list of one or more targets. An empty list is a configuration error.
- `priority` determines matching/planning ordering when multiple routes match. Lower numbers run first; the configuration default is `100`. It does not request transport-level QoS or native message priority.
- `fanout_strategy` is currently fixed to `"broadcast"`: every target receives an independent delivery plan. No weighted/first-success fanout mode is implemented.
- `ownership` is `"shared"` by default. Shared routes MAY overlap. Two enabled `"exclusive"` routes MUST NOT have source specifications that can match the same canonical event; offline planning and runtime startup reject such overlap before transport I/O.
- `enabled: false` means the route never matches and does not participate in exclusive-overlap validation.
- `forward_typing` defaults to false and grants only explicitly scoped [transient activity](transient-typing.md), independently of canonical event-kind filters.
- `typing_only` defaults to false and strips the route of content authority: a typing-only route never matches canonical events, never participates in exclusive-overlap validation, and contributes no content-loop edge. It requires `forward_typing: true` and concrete source/destination channels; when the source and destination adapter sets overlap, those channels must differ. It rejects `context_map`. Because it carries no content, it is the only route form allowed to name the same adapter on both sides — an operator-authorized room-to-room typing relay on one transport. Its loop safety is the adapters' own relay-user echo suppression ([transient typing §4](transient-typing.md)), the same mechanism already load-bearing for cross-adapter bidirectional typing grants.
- `policy` is the compiled static route allowlist. MEDRE does not currently expose a separate generic route `filters` mapping.

### 2.6 Configuration Representation

Routes are configured in YAML under `routes.<route_id>`. The canonical model
above maps onto the loader schema as follows: `RouteConfig.dest_adapters`
becomes each target's `adapter`, `dest_channel` (or `dest_room`, its alias)
becomes `RouteTarget.channel`, and `dest_destination` becomes
`RouteTarget.destination`. Examples in YAML:

```yaml
routes:
  mesh-to-matrix-general:
    source_adapters: [meshcore-radio-1]
    dest_adapters: [matrix-home]
    source_channel: general
    dest_channel: general
    enabled: true

  matrix-to-lxmf-peer:
    # Identity/hash addressing — the normative form for entity-targeted
    # delivery (§2.3/§2.4 Rule 2). Resolves through RouteTarget.destination.
    source_adapters: [matrix-home]
    dest_adapters: [lxmf-node-a]
    dest_destination:
      kind: lxmf_destination
      destination_hash: "e5f6a7b8c9d0e1f2a1b2c3d4e5f6a7b8"
      destination_name: mobile-peer-1
    enabled: true

  matrix-to-lxmf-peer-short:
    # Equivalent simpler form: for LXMF routes dest_channel is the
    # transport-defined address selector and carries the same 32-hex
    # destination hash. Mutually exclusive with dest_destination — a route
    # target has exactly one addressing authority.
    source_adapters: [matrix-home]
    dest_adapters: [lxmf-node-a]
    dest_channel: "e5f6a7b8c9d0e1f2a1b2c3d4e5f6a7b8"
    enabled: true
```

The structured destination is durable: the outbox persists it in
`destination_kind` / `destination_hash` / `destination_name` /
`destination_metadata` metadata, and retry reconstructs
`RouteTarget.destination` from that metadata, so retries address the same
entity without consulting current route configuration.

### 2.7 Bridge Directionality

Each route declares a directionality:

```python
class RouteDirectionality(Enum):
    SOURCE_TO_DEST = "source_to_dest"   # events flow from source → dest only
    DEST_TO_SOURCE = "dest_to_source"   # events flow from dest → source only
    BIDIRECTIONAL = "bidirectional"     # events flow in both directions
```

Default: `SOURCE_TO_DEST`.

For bidirectional routes, the runtime engine registers **two** internal `Route` objects (one per direction), both sharing the same `route_id` prefix.

### 2.8 Bridge Policy

A `BridgePolicy` is an optional frozen dataclass attached to a route. All fields default to empty tuples (meaning "no restriction"):

| Field                     | Meaning                                              |
| ------------------------- | ---------------------------------------------------- |
| `allowed_event_types`     | Event kinds that MAY traverse this bridge            |
| `allowed_source_adapters` | Source adapters that MAY originate bridged events    |
| `allowed_dest_adapters`   | Destination adapters that MAY receive bridged events |
| `room_allowlist`          | Room IDs allowed to bridge                           |
| `channel_allowlist`       | Channel/conversation IDs allowed to bridge           |
| `sender_allowlist`        | Sender identifiers allowed to bridge                 |

An empty tuple means "allow all" for that dimension. `BridgePolicy` is frozen after construction. It MUST be set at configuration load time and MUST NOT be mutated at runtime.

## 3. Route Matching Semantics

The routing engine evaluates **all enabled routes** against each derived event. A single event MAY match zero, one, or many routes. There is no first-match-wins behavior.

### 3.1 Matching Algorithm

1. Filter out routes where `enabled` is `false`.
2. For each remaining route, evaluate `source` against the event:
   - `adapter`: event's `source_adapter` MUST equal this value, unless `None` (wildcard).
   - `event_kinds`: when non-empty, the event's `event_kind` MUST be present; an empty tuple is a wildcard matching any event kind.
   - `channel`: event's `source_channel_id` MUST equal this value, unless `None` (wildcard).
3. Collect all matching routes.

Additional route allowlists are evaluated by the compiled `RoutePolicy` during delivery planning, after source matching and before adapter side effects. There is no separate generic `filters` evaluator in the current runtime.

### 3.2 Shared and Exclusive Ownership

Routes are **shared** by default. If an event matches shared routes A and B, both routes fire and independent delivery plans are built for all targets. There is no first-match-wins behavior and no route-level deduplication.

`ownership="exclusive"` is a configuration safety assertion, not a runtime winner-selection rule. Two enabled exclusive routes whose source domains overlap are invalid configuration and are rejected by both `medre routes plan` and runtime startup. Exclusive routes MAY overlap shared routes; both still match at runtime. Disabled routes do not participate in conflict detection.

### 3.3 Route Ordering

Matching routes are sorted by `priority` (ascending, lower is higher priority) before delivery plan construction. This ordering influences:

- Which delivery plans are constructed first.
- The order in which the adapter execution stage admits/dequeues deliveries into its bounded worker pool.
- Policy evaluation order when per-route limits apply.

Priority does **not** serialize delivery. When delivery concurrency is greater
than one, several ordered items may be in flight together and a later route may
complete before an earlier route. Priority defines deterministic planning and
admission order, not completion order.

Route ordering is deterministic: priority ascending, then the expanded runtime `route_id` lexicographically for ties. Expansion preserves the config route's priority on every generated leg, so bidirectional and `context_map` routes participate in the same ordering rule.

### 3.4 No Match Behavior

If an event matches zero routes, it is not delivered anywhere. It remains stored in the canonical event log and is available for replay if routes are added later. No error is raised for unroutable events.

## 4. Fanout Strategy

### 4.1 Per-Route Fanout

Each route's `to` list is a fanout. A single route MAY target multiple adapters. Each target in `to` produces its own `DeliveryPlan`.

### 4.2 Cross-Route Fanout

A single event matching multiple routes fans out across all matching routes' targets. An event matching route A (with 2 targets) and route B (with 1 target) produces 3 delivery plans total.

### 4.3 Broadcast Only

Broadcast is the only fanout strategy. All matching targets receive the event. Round-robin, weighted, and first-available strategies are not supported. The routing engine does not filter or prioritize among matched targets within a single route. Every target in the `to` list gets a delivery plan.

## 5. Loop Suppression

### 5.1 Runtime Pipeline Guards

Three runtime pipeline guards prevent loop propagation during live delivery:

1. **Native-ref duplicate suppression** — The pipeline checks inbound events against stored native message references. If the event's `source_native_ref` matches a previously seen ref (same `(adapter, native_channel_id, native_message_id)` triple), the event is dropped. This prevents echo from re-delivered or duplicate packets at the pipeline boundary. Native refs are persisted to storage and are used consistently during replay — :func:`resolve_native_ref` returns the original `event_id` for previously seen triples, enabling replay to detect already-processed events.

2. **Self-loop guard** — The pipeline checks whether `target_adapter == event.source_adapter` for each delivery target. If true, the delivery is suppressed with `DeliveryOutcome(status="skipped")` and `failure_kind=LOOP_SUPPRESSED`. A `DeliveryReceipt(status="suppressed")` is persisted with `event_id`, `route_id`, `target_adapter`, `failure_kind="loop_suppressed"`, and a reason string. The adapter's `send()` method is NOT called. The suppressed receipt does not create retryable outbox work (`next_retry_at` is `None`).

3. **Route-trace guard** — The pipeline checks the `route_trace` counter on the event's `RoutingMetadata`. If a route ID appears more than once in the trace (indicating a cycle), the delivery is skipped.

In a fan-out route with multiple targets, the self-loop guard is evaluated independently per target. A self-loop on one target does not prevent delivery to other targets.

### 5.2 Configuration-Level Loop Detection

At startup, the route engine detects routing loops via DFS on the directed adapter adjacency graph. Both direct two-adapter loops (A↔B) and multi-hop cycles are detected. These are logged as informational messages — bidirectional bridges are an intentional topology, not a misconfiguration. Route configuration validation MAY warn about obvious loops at config-load time, but runtime enforcement operates per-delivery, not per-route-topology.

### 5.3 Replay Loop Prevention

Replay loop prevention is owned by the replay module. It detects self-loops (a route would deliver an event back to its own `source_adapter`) and previously-routed events (the event's `RoutingMetadata.matched_routes` overlaps with a matched route ID). Looping routes are skipped, not errored. A `loop_warnings` tuple is attached to the replay attribution.

### 5.4 No Distributed Loop Prevention

All loop-prevention mechanisms operate within a single MEDRE process only. If two MEDRE instances bridge the same transports in opposite directions, neither detects the cross-instance loop. There is no shared loop-prevention state between instances.

### 5.5 Native ID Stability for Dedup

Native-ref duplicate suppression depends on adapters providing a stable, unique `native_message_id` via `source_native_ref`. Adapters that return `None` or an empty string for `native_message_id` bypass dedup entirely — every inbound event from that adapter is treated as novel.

| Adapter    | Native ID field    | Stability         |
| ---------- | ------------------ | ----------------- |
| Matrix     | `event_id`         | Stable            |
| Meshtastic | `packet_id`        | Stable per node   |
| MeshCore   | `sender_timestamp` | Stable per sender |
| LXMF       | `message_id` hex   | Stable            |

## 6. DeliveryPlan

### 6.1 Dataclass

```python
@dataclass
class DeliveryPlan:
    plan_id: str
    event_id: str              # Event being delivered
    target: RouteTarget        # Structured target (adapter, channel, destination)
    primary_strategy: DeliveryStrategy
    fallback_chain: list[DeliveryStrategy]  # Ordered fallback attempts
    retry_policy: RetryPolicy | None
    deadline: datetime | None  # Maximum time to keep attempting delivery
    route_id: str | None       # Route attribution when available
    target_identity: str       # Stable JSON target identity
    capability_level: str | None
    capability_field: str | None
    capability_reason: str | None
```

The planner constructs one `DeliveryPlan` per `(event, RouteTarget)` pair.

`plan_id` is produced by :func:`stable_delivery_plan_id`, which hashes `event_id`, `route_id` (or `"unrouted"`), `target_index`, and a SHA-256 digest of :func:`delivery_target_identity` (the stable JSON representation of the :class:`RouteTarget`). The format is `plan:{event_id}:{route_part}:{index_part}:{target_hash}`. It MUST NOT depend on Python object identity (`id()`). When route context is unavailable the plan uses `"unrouted"` attribution, but routed live and replay paths MUST include the matched route ID and target index so repeated equivalent targets in the same route remain distinct and delivery-plan identity is reproducible. Repeated replay runs over the same event and configuration produce the same `plan_id` values.

`target_identity` is a stable JSON representation produced by :func:`delivery_target_identity`, which serialises the :class:`RouteTarget` `adapter`, `channel`, and `destination` fields with sorted keys and compact separators. It is the same value used inside :func:`stable_delivery_plan_id` and is populated for every plan, not only for manually constructed ones.

`capability_level`, `capability_field`, and `capability_reason` mirror the :class:`CapabilityDecision` used to choose `primary_strategy`. The :class:`FallbackResolver` populates these fields from the resolver's decision on every plan it produces. They are `None` only when `None` is the current planning decision (for example, passthrough event kinds with no capability candidate) or on manually constructed plans. Durable outbox rows persist the complete route-decision key set, and retry reconstruction validates that contract; see § 6.4.

Delivery plans are operational artifacts, not canonical events. They exist during
pipeline execution to coordinate delivery. They are not stored in the canonical
event log and are not subject to immutability guarantees. New delivery and replay
MAY run routing and planning against current configuration. Retry does not:
`reconstruct_retry_delivery_plan()` rebuilds the plan from persisted route-decision
metadata and the frozen retry context so a later configuration change cannot alter
an admitted retry attempt.

**Planning decision authority.** `FallbackResolver` produces each `DeliveryPlan` by delegating capability strategy decisions to `CapabilityDecisionResolver`. The resulting plan is the authoritative planning decision for that `(event, target)` pair. Downstream stages — `TargetDeliveryService` (execution), `RenderingPipeline` (rendering), `RenderingEvidence`/`DeliveryReceipt` (evidence), and diagnostics — consume plan fields (`primary_strategy`, `capability_level`, `capability_field`, `capability_reason`) without re-deciding capability or strategy. The only exception is replay, which intentionally re-runs planning against current capabilities and configuration rather than reusing the original live plan (see § 6.3.9).

### 6.2 DeliveryStrategy

```python
@dataclass
class DeliveryStrategy:
    method: str                # Delivery method identifier
    max_retries: int = 3       # Maximum attempts before permanent failure
    timeout_seconds: float = 30.0  # Per-attempt timeout in seconds
```

`DeliveryStrategy` defines how a single delivery attempt works. `DeliveryStrategy.method` is interpreted by the runtime delivery/rendering pipeline. Adapters consume `RenderingResult` and do not reinterpret delivery strategy. The `primary_strategy` is the first attempt. If it fails, each entry in `fallback_chain` is tried in order.

### 6.2.1 Delivery Strategy Method Vocabulary

The `method` field is a closed vocabulary. Implementations MUST treat unknown
method values as configuration errors. The well-known methods are:

| Method            | Semantics                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `"direct"`        | Target-native rendering. The event is rendered through the standard renderer pipeline (the target-native renderer matching the adapter's platform) and delivered natively. This is the default strategy when the target adapter supports the event's relation types at capability level `"native"`.                                                                                                                                                                                                                                                                                                                                                     |
| `"fallback_text"` | Degraded text rendering within the target-native format. The target-native renderer produces its native output format but embeds relation context as inline text drawn from `EventRelation.fallback_text`. The pipeline does **not** bypass the target-native renderer or switch to a generic text renderer. The adapter still receives a payload in its native format, not a generic `{"text": ...}` envelope.                                                                                                                                                                                                                                         |
| `"skip"`          | Pre-outbox suppression before rendering and adapter invocation. Triggers: self-loop guard, route-trace cycle, policy denial, capability-level `"unsupported"` for the event's relation type, or a target with no adapter (incomplete delivery identity, `adapter_missing`). No renderer invoked. No adapter call made. Produces `DeliveryOutcome(status="skipped")`. For route-target suppressions after the event has been stored and planned, the pipeline also persists `DeliveryReceipt(status="suppressed")` with route, target, plan, and reason evidence. Events matching zero routes produce no `DeliveryOutcome` and no receipt (Section 3.4). |
| `"propagated"`    | Relayed through an intermediate hop (e.g. LXMF propagation node). Reserved for future use.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `"opportunistic"` | Best-effort delivery with no guarantee. Reserved for future use.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `"paper"`         | Store-and-forward. Reserved for future use.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |

### 6.3 Capability Decision Model

Capability decisions are resolved by a single stateless resolver during
planning (`FallbackResolver` via `CapabilityDecisionResolver`) and replay
re-planning. `FallbackResolver` produces each `DeliveryPlan` by delegating
capability strategy decisions to `CapabilityDecisionResolver`. Downstream
live-delivery stages — `TargetDeliveryService` (execution), `RenderingPipeline`
(rendering), `RenderingEvidence`/`DeliveryReceipt` (evidence), and diagnostics —
consume the precomputed `DeliveryPlan` capability/strategy fields
(`primary_strategy`, `capability_level`, `capability_field`,
`capability_reason`) and MUST NOT re-resolve capability. The only exception is
replay, which intentionally re-runs planning against current capabilities and
configuration rather than reusing the original live plan (see § 6.3.9).

#### 6.3.1 CapabilityDecision

```python
@dataclass(frozen=True)
class CapabilityDecision:
    target_adapter: str | None
    event_kind: str
    capability_level: str       # "native" | "fallback" | "unsupported"
    delivery_strategy: str      # "direct" | "fallback_text" | "skip"
    supported: bool             # True when native or fallback
    capability_field: str | None  # AdapterCapabilities field that decided
    reason: str | None          # Human-readable reason for fallback/unsupported
```

#### 6.3.2 Capability Level Semantics

| Level           | Delivery Strategy | Meaning                                                       |
| --------------- | ----------------- | ------------------------------------------------------------- |
| `"native"`      | `"direct"`        | First-class support; deliver natively.                        |
| `"fallback"`    | `"fallback_text"` | No native support; target-native renderer embeds inline text. |
| `"unsupported"` | `"skip"`          | Adapter cannot handle; delivery suppressed before rendering.  |

Boolean capability fields (`text`, `attachments`, `presence`,
`metadata_fields`) map `True` → native, `False` → unsupported.

Three-level string fields (`reactions`, `edits`, `deletes`, `replies`, `threads`)
map directly: `"native"` → native, `"fallback"` → fallback, `"unsupported"` → unsupported. These are planning decisions. A `direct` plan may still render a readable relation fallback when a destination binding is absent; rendering evidence records that fallback without rewriting the plan.

Matrix advertises `threads="native"`; the remaining built-in adapters advertise
`threads="fallback"` and exercise the production `fallback_text` path.

#### 6.3.3 Event-Kind Mapping

| Event Kind           | Capability Field  | Field Type |
| -------------------- | ----------------- | ---------- |
| `message.reacted`    | `reactions`       | String     |
| `message.edited`     | `edits`           | String     |
| `message.deleted`    | `deletes`         | String     |
| `message.file`       | `attachments`     | Boolean    |
| `message.created`    | `text`            | Boolean    |
| `message.text`       | `text`            | Boolean    |
| `presence.changed`   | `presence`        | Boolean    |
| `telemetry.received` | `metadata_fields` | Boolean    |
| `telemetry.position` | `metadata_fields` | Boolean    |

Known kinds explicitly listed in `PASSTHROUGH_EVENT_KINDS` produce no
kind-specific capability candidate: `identity.updated`, `delivery.queued`,
`delivery.sent`, `delivery.failed`, `system.audit`, `system.lifecycle`, and
`plugin.custom`. Route-level restrictions on internal events still apply.
Relations on these events remain subject to the relation capability checks.

Other event kinds MUST fail closed with capability level `unsupported`,
delivery strategy `skip`, and capability field `event_kind`. Their payload may
be retained as ingress evidence, but a wildcard route MUST NOT turn an
unrecognized kind into supported native delivery. Every built-in kind MUST have
either an explicit capability mapping or an explicit passthrough policy.
Adapter extensions can use the recognized `plugin.custom` kind with a payload
sub-kind; adding a native event kind requires a core policy and adapter contract.

#### 6.3.4 Relation Mapping

| Relation Type | Capability Field | Note                                                                                                     |
| ------------- | ---------------- | -------------------------------------------------------------------------------------------------------- |
| `reply`       | `replies`        | Checked for every reply relation.                                                                        |
| `reaction`    | `reactions`      | Checked for every reaction relation.                                                                     |
| `edit`        | `edits`          | Checked for every edit relation.                                                                         |
| `delete`      | `deletes`        | Checked for every delete relation.                                                                       |
| `thread`      | `threads`        | Checked for every thread relation; Matrix advertises `native`, the other built-ins advertise `fallback`. |

Relation-level capability checking for `reaction`, `edit`, `delete`, and
`thread` is intentionally centralized in the resolver alongside `reply`. All five
relation types follow the same three-level semantics (native / fallback /
unsupported) and the same precedence rules. The resolver
evaluates every relation in `event.relations` order; there is no
relation-type-specific short-circuit or special case.

Unknown relation types fail closed: any relation type not in the mapping table
above MUST produce an unsupported/skip decision with
`capability_field="relation"` and reason `unsupported relation type ...`. If a
new relation type requires first-class capability gating, it MUST be added to the
table before adapters can receive it.

#### 6.3.5 Multiple-Relation Precedence

When an event has multiple capability candidates (event-kind + relations),
the resolver picks the **most severe** decision:

1. `unsupported` (severity 2) > `fallback` (severity 1) > `native` (severity 0).
2. At the same severity, the **first candidate in evaluation order** breaks ties.
3. Evaluation order: event-kind candidate first, then relations in `event.relations` order.

This ensures `unsupported` always wins over `fallback` or `native`,
regardless of candidate ordering, while maintaining deterministic
tie-breaking.

#### 6.3.6 Thread Capability Semantics

`AdapterCapabilities.threads` is a three-level capability field. The planner
MUST evaluate every `thread` relation through it exactly like replies, reactions,
edits, and deletes. `native` permits direct thread rendering, `fallback`
selects deterministic textual degradation, and `unsupported` suppresses the
target before rendering.

Matrix advertises `threads="native"`; the renderer emits `m.thread` only
when the root is bound in the destination room. If the root is unbound, an
independently bound explicit reply parent permits a plain reply; otherwise
rendering produces a plain message with readable relation fallback, not a
fabricated native ID. The other six built-in adapters advertise
`threads="fallback"` and use deterministic inline text. A built-in adapter MAY advertise `native` only after its renderer
and transport path have conformance coverage for native thread semantics.

#### 6.3.7 Rendering Evidence

When a delivery proceeds to rendering, `RenderingContext.capability_level`
is populated from the `CapabilityDecision` so that rendering evidence
captures the capability context. `RenderingEvidence.capability_level`
reflects this value, providing durable capability context per delivery.

#### 6.3.8 Replay Parity

Replay BEST_EFFORT mode uses the same `CapabilityDecisionResolver`
as live delivery. Plans filtered by `_filter_plans_by_capability`
use `decision.supported` to determine inclusion, ensuring live and
replay capability logic share one source of truth.

### 6.3.9 Live/Replay Plan Parity

Live delivery and replay planning MUST produce semantically equivalent :class:`DeliveryPlan` instances for the same event and route configuration. The following fields MUST be identical across live and replay paths:

| Field                     | Parity requirement                                |
| ------------------------- | ------------------------------------------------- |
| `plan_id`                 | Deterministic via :func:`stable_delivery_plan_id` |
| `event_id`                | Same canonical event                              |
| `target`                  | Same :class:`RouteTarget`                         |
| `primary_strategy.method` | Same capability-derived strategy                  |
| `route_id`                | Same matched route                                |
| `target_identity`         | Same :func:`delivery_target_identity` result      |
| `capability_level`        | Same :class:`CapabilityDecision` level            |
| `capability_field`        | Same capability field or `None`                   |
| `capability_reason`       | Same reason or `None`                             |

Both paths use the same :class:`CapabilityDecisionResolver` (see § 6.3) to decide capability, ensuring one source of truth.

Repeated replay runs over the same event and configuration MUST produce the same `plan_id` values. Repeated equivalent targets within a single route (same adapter + channel) MUST receive distinct `plan_id` values disambiguated by `target_index`.

### 6.3.10 Live/Replay Receipt Parity

When replay in `BEST_EFFORT` mode produces a delivery, the resulting :class:`DeliveryReceipt` MUST match the live receipt on the following fields:

| Receipt field        | Parity requirement                             |
| -------------------- | ---------------------------------------------- |
| `event_id`           | Same                                           |
| `delivery_plan_id`   | Same (deterministic plan ID)                   |
| `target_adapter`     | Same                                           |
| `target_channel`     | Same                                           |
| `route_id`           | Same                                           |
| `status`             | Same (both `sent`, or both `suppressed`, etc.) |
| `error`              | Same suppression or failure reason             |
| `failure_kind`       | Same                                           |
| `retry_*` fields     | Same when retry policy is configured           |
| `rendering_evidence` | Same delivery strategy and capability level    |
| `next_retry_at`      | Same when applicable                           |

The following fields intentionally differ between live and replay:

| Field                | Live value         | Replay value          | Why                    |
| -------------------- | ------------------ | --------------------- | ---------------------- |
| `source`             | `"live"`           | `"replay"`            | Dispatch mechanism     |
| `replay_run_id`      | `None`             | Replay run identifier | Run attribution        |
| `receipt_id`         | Unique per call    | Unique per call       | Append-only semantics  |
| `parent_receipt_id`  | Depends on chain   | Depends on chain      | Independent chains     |
| `created_at`         | Live timestamp     | Replay timestamp      | Different wall-clock   |
| `adapter_message_id` | Transport-assigned | Transport-assigned    | May differ per attempt |

```python
@dataclass
class RetryPolicy:
    max_attempts: int = 5        # Maximum total delivery attempts (including initial)
    backoff_base: float = 2.0    # Base delay in seconds for exponential backoff
    max_delay_seconds: float = 60.0  # Upper bound for backoff delay
    jitter: bool = True          # Whether to add jitter to avoid thundering-herd
```

### 6.4 Route-Decision Persistence

For newly created work, `OutboxManager.create_for_delivery()` stores the route
decision and destination context in a versioned
`delivery_outbox_snapshots` row, atomically with its `DeliveryOutboxItem`.
The new outbox row's inline `metadata` is `{}`. Work admitted before the
snapshot table existed keeps its frozen context in the original inline
`delivery_outbox.metadata` JSON. Both formats carry these fields:

| Metadata key        | Source                                 | Type                   |
| ------------------- | -------------------------------------- | ---------------------- |
| `capability_level`  | `DeliveryPlan.capability_level`        | `str \| None`          |
| `delivery_strategy` | `DeliveryPlan.primary_strategy.method` | `str`                  |
| `capability_field`  | `DeliveryPlan.capability_field`        | `str \| None`          |
| `capability_reason` | `DeliveryPlan.capability_reason`       | `str \| None`          |
| `deadline`          | `DeliveryPlan.deadline`                | ISO 8601 `str \| None` |

Retry reconstruction (`reconstruct_retry_delivery_plan()`) reads the
owner-scoped frozen snapshot for new work, or the historical inline metadata
for legacy work, and restores the original `DeliveryPlan`. It MUST NOT
re-plan from the current router, infer missing capability or strategy fields,
or silently default to `capability_level=None` or `strategy="direct"`.
Malformed or unknown-version frozen context is a terminal invariant failure;
a transient failure to read the snapshot MUST instead release the unstarted
claim and defer the affected adapter lane by the configured retry interval,
without abandoning valid work or immediately reclaiming it in a tight loop.
Receipt recording for an already completed native outcome MAY omit optional
capability fallback fields when the frozen context cannot be read; both
receipt producers MUST share the same exact-owner lookup and log the cause.

**Wire protocol**: These keys are internal durable work context and MUST NOT
be rendered into Meshtastic, Matrix, MeshCore, or LXMF wire payloads.

### 6.5 Fallback Resolution

When primary delivery fails, the fallback resolution chain executes in order:

1. Try `primary_strategy`.
2. If it fails, try each `DeliveryStrategy` in `fallback_chain` in sequence.
3. If all fallbacks fail, mark the event as `dead_lettered`.

Fallback types MAY include:

- Retry with delay (same adapter, same strategy, after backoff)
- Deliver to alternative channel (same adapter, different channel)
- Degraded text rendering via `fallback_text` strategy (target-native renderer embeds relation context as inline text)
- Store for later delivery (queue until adapter recovers)

The fallback chain is part of the `DeliveryPlan`. It is constructed at planning time, not at execution time. The executor walks the chain and reports receipts for each attempt.

## 7. Retry Semantics

### 7.1 Opt-In

Retry is **opt-in** and disabled by default. Initial dispatch from the durable
outbox remains active independently of retry configuration. With automatic retries
disabled, the dispatcher claims only never-dispatched obligations; interrupted
reservations and completed failures are held for explicit recovery rather than
being submitted again. Without a `RetryPolicy`, a failed dispatch produces linked
`dead_lettered` lifecycle evidence at the same attempt number.

Initial obligations retain a complete route/plan snapshot. Dispatch and later
retry reconstruction MUST preserve that accepted decision instead of consulting
mutable route defaults. Adapter lanes permit healthy destinations to process a
later message while another destination remains stalled; both native ownership
and task creation stay bounded by the configured delivery capacity.

### 7.2 Auto-Retried Failures

When `RetryPolicy` is configured, the following failure kind is auto-retried:

- `ADAPTER_TRANSIENT` — timeout, connection error, `OSError` hierarchy. The durable outbox row enters `retry_wait`; `RetryWorker` claims it when `next_attempt_at` is due and re-invokes delivery through the same planning path, incrementing `attempt_number`.

Receipts remain append-only evidence. They describe what happened during each delivery attempt, but they are not the retry work queue.

### 7.3 Non-Retryable Failures

The following failure kinds are never auto-retried:

- `ADAPTER_PERMANENT`, `RENDERER_FAILURE`, `PLANNER_FAILURE`, `DEADLINE_EXCEEDED`, `ADAPTER_MISSING`, `LOOP_SUPPRESSED`, `POLICY_SUPPRESSED`, `CAPABILITY_SUPPRESSED`, `CAPACITY_REJECTION`, `SHUTDOWN_REJECTION`

A non-retryable failure discovered during a retry attempt is terminal immediately; it MUST NOT be rescheduled merely because `RetryPolicy.max_attempts` has not been reached.

### 7.4 Retry Flow

1. `deliver_to_target` records append-only attempt evidence. A retryable adapter
   failure produces a `failed` receipt with `failure_kind=ADAPTER_TRANSIENT` and
   `next_retry_at`; the corresponding outbox row is transitioned to `retry_wait`.
   `AdapterSendError` MAY carry a finite non-negative `retry_after_seconds`
   transport hint. When present, lifecycle scheduling MUST use the larger of the
   normal retry-policy backoff and that hint. The adapter-provided hint
   contribution is clamped to a 30-day scheduling maximum so an absurd hint cannot
   produce an unrepresentable timestamp. The hint cannot shorten policy backoff,
   bypass retry exhaustion, or make a permanent failure retryable.
2. `RetryWorker` claims due current-generation outbox rows through `claim_due_outbox_items()`; older rows are not claimable once a sibling row represents the same or a newer effective attempt. The worker loads the canonical event, reads the lifecycle-authoritative delivery status, and reconstructs the original delivery context from the frozen work snapshot read under the exact outbox identity (rows created before the snapshot table reconstruct from their historical inline metadata bytes) plus prior receipt evidence. Its direct storage surface is intentionally limited to claim/read operations; it does not inspect failure/dead-letter receipt chains or write durable lifecycle state directly. Reconstruction preserves the original `delivery_plan_id`, `route_id`, `target_adapter`, `target_channel`, `target_identity`, `capability_level`, `delivery_strategy`, `capability_field`, `capability_reason`, and `deadline`. The route-decision keys are required durable state; missing or malformed values fail reconstruction and are abandoned rather than silently re-planned or defaulted.
3. Before capacity acquisition or transport dispatch, the worker calls
   `DeliveryLifecycleService.reconcile_retry_claim()`. When the claimed row
   carries a live `active_attempt` reservation, this preflight inspects only
   evidence for that reserved attempt. If evidence is absent, the outcome is
   ambiguous and the reservation is consumed as a failed attempt (or
   dead-lettered at retry exhaustion); it is never released for same-number
   reuse. An unreserved row is checked defensively for evidence at
   `item.attempt_number + 1`. If a
   previous process persisted that attempt's receipt but failed before
   committing the matching outbox transition, lifecycle reconciliation repairs
   the outbox and the worker MUST skip transport dispatch. This makes lease
   reclaim safe after partial persistence and prevents duplicate sends of
   already accepted deliveries.
4. Before capacity acquisition or transport dispatch, the worker checks startup target availability (LIVE scope). When startup classification recorded the row's target adapter as not started, the worker asks `DeliveryLifecycleService.defer_retry_outbox` to reschedule the row (`failure_kind=ADAPTER_TRANSIENT`, durable `adapter_unavailable_startup` marker on the outbox row). Because step 3 already reconciled persisted completion evidence, deferral cannot hide a terminal outcome from a prior attempt. `attempt_number` is unchanged — no transport attempt is consumed for a delivery that never ran — and the worker emits a truthful `retry_failed` event with `status=adapter_unavailable_startup`. Deferred rows stay durable and are re-claimed on later cycles; they are never dispatched into an adapter that did not complete startup and never exhausted as if an attempt had run. An adapter permanently disabled or removed from configuration keeps its durable work under the same rule; deferral is not an auto-heal.
5. If no persisted next-attempt evidence exists, the worker attempts to acquire
   delivery capacity. If capacity is unavailable, it asks
   `DeliveryLifecycleService` to schedule outbox backoff. Receipts remain
   immutable; capacity rejection does not modify an existing receipt and does
   not advance `attempt_number`.
6. If capacity is acquired, the worker durably reserves the dispatch attempt
   (`active_attempt = attempt_number + 1`) and synchronously renews its claim
   lease before invoking the transport. Reservation or initial lease-renewal
   failure aborts dispatch. While the transport call is running, the worker
   renews the lease periodically. It then re-invokes the same delivery pipeline
   stamped with the reserved attempt number. The retry receipt carries
   `source='retry'`, `target_channel`, and `route_id`. Each attempt appends new
   receipt evidence; earlier receipts are never overwritten.
7. If delivery raises, `DeliveryLifecycleService` is the sole durable retry-classification authority. It resolves evidence for the current outbox attempt using `outbox_id` plus exact attempt/target/lineage correlation, then commits exactly one resulting outbox transition. Current-attempt receipt classification overrides generic exception inference when both exist.
8. Durable `queued` or `sent` evidence wins over an exception raised later in the same delivery call and suppresses an immediate resend. `queued` evidence holds the outbox in the non-terminal confirmation-pending disposition while it awaits confirmation; the disposition is never reclaimed and leaves only through evidence-driven settlement or explicit operator resolution. Only `sent` evidence finalizes the outbox as accepted. A `suppressed` receipt is finalized as terminal abandonment and is not counted as retry success.
9. A retryable failure below the attempt limit returns to `retry_wait`. When the failed receipt already persisted `next_retry_at`, the outbox MUST reuse that exact timestamp so receipt evidence and scheduler state cannot drift. If no current-attempt failure receipt exists, lifecycle policy computes the backoff from the attempt number.
10. A non-retryable current-attempt failure is dead-lettered immediately. A retryable failure at `attempt_number >= max_attempts` is dead-lettered as retry exhaustion. Attempt failure and lifecycle terminalization keep the same dispatch attempt number: `failed` records the execution result, while linked `dead_lettered` lifecycle evidence records the state transition. The failed attempt receipt is immutable dispatch evidence and is already durable when retry finalization runs; for outbox-backed terminalization, the linked lifecycle-authority receipt and the guarded terminal outbox pointer/state transition commit atomically. Recovery may instead encounter lifecycle evidence that was already persisted before a crash and then repairs only the guarded outbox pointer. Missing or invalid taxonomy on persisted `failed` retry evidence is an invariant violation; reconciliation terminally repairs the outbox as `adapter_permanent` rather than leaving it indefinitely reclaimable.
11. Evidence lookup and lifecycle persistence failures propagate out of
    `DeliveryLifecycleService`. Guarded transition rejection (stale attempt or
    lost claim ownership) is distinct from an I/O failure and is treated as a
    superseded worker result, not as committed lifecycle state. `RetryWorker`
    MAY emit an operational `retry_failed` event describing a true
    `lifecycle_persistence_error`, but MUST NOT report a durable
    retry/dead-letter/success transition that storage did not commit. An
    untransitioned claimed row remains recoverable through outbox lease expiry;
    if attempt evidence was persisted, the next claim preflight repairs it
    before any resend.
12. Retry uses the same delivery planning and target-delivery pipeline as live work. No special transport bypass path exists.

### 7.5 Policy Persistence

When a delivery first fails with `failure_kind='adapter_transient'` and a `RetryPolicy` is configured, the policy parameters (`max_attempts`, `backoff_base`, `max_delay_seconds`, `jitter`) are persisted on the failure receipt. `RetryWorker` reconstructs policy from persisted receipt evidence rather than re-reading current route configuration, so once a retry chain has evidence its policy is frozen. A reclaimed `pending` outbox row can legitimately predate its first receipt; in that recovery case the worker's configured retry defaults apply until the first delivery attempt persists policy evidence.

### 7.6 Frozen Target Metadata

Retry uses `target_adapter`, `target_channel`, destination, and route-decision
context frozen for the original outbox work: the owned
`delivery_outbox_snapshots` row for newly created work, or the historical
inline outbox metadata for older rows. It MUST NOT re-plan against current
route configuration. Route targets, channel assignments, and adapter mappings
MAY change between the original failure and a retry attempt, but the retry
continues to target the recorded destination. If that adapter is no longer
registered, the normal target-delivery path records
`failure_kind=ADAPTER_MISSING`; lifecycle reconciliation classifies it as
terminal and dead-letters the outbox item.

### 7.7 Retry Properties Summary

| Property                | Detail                                                                                                                                         |
| ----------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| Operational authority   | Durable outbox rows are the retry work queue; receipts are immutable attempt evidence                                                          |
| Single-process          | Retry execution is single-process/in-process and bounded by `RetryPolicy`                                                                      |
| Survives restart        | `retry_wait` and expired `in_progress` outbox rows remain claimable; preflight reconciliation repairs persisted attempt evidence before resend |
| Worker storage boundary | `RetryWorker` directly claims/reads only; `DeliveryLifecycleService` owns retry-state writes and failure-evidence interpretation               |
| Evidence correlation    | Current-attempt evidence is correlated by outbox ID, target channel, attempt, and receipt lineage                                              |
| Capacity rejection      | No receipt mutation; lifecycle reschedules the outbox without advancing the delivery attempt                                                   |
| Non-retryable failure   | Dead-lettered immediately, independent of remaining retry budget                                                                               |
| Retry exhaustion        | `attempt_number >= max_attempts` is terminal                                                                                                   |
| Post-acceptance error   | Durable `queued`/`sent` evidence prevents duplicate resend after a later exception                                                             |
| Persistence failure     | No durable outcome is claimed unless the lifecycle transition commits; reclaimed rows reconcile persisted attempt evidence before transport    |
| Opt-in                  | Requires explicit retry policy/global worker enablement; no automatic retry without it                                                         |
| Frozen context          | Retry reconstructs target, policy, and planning metadata from durable prior evidence                                                           |
| Transport retry hint    | Optional `AdapterSendError.retry_after_seconds` is a minimum delay; effective scheduling uses `max(policy_backoff, retry_after_seconds)`       |

### 7.8 Backoff Formula

Backoff: `delay = min(backoff_base * 2 ** (attempt - 1), max_delay_seconds)`, with
optional jitter. `max_delay_seconds` caps only the policy-computed backoff. An
authoritative finite non-negative adapter `retry_after_seconds` minimum MAY extend
the effective retry delay beyond that cap. The adapter-provided hint contribution
is clamped to a 30-day scheduling maximum; it MUST NOT shorten policy backoff,
bypass retry exhaustion, or make a non-retryable failure retryable.

Exhaustion check: `attempt_number >= policy.max_attempts`.

## 8. DeliveryReceipt

### 8.1 Receipt Dataclass

```python
@dataclass(frozen=True)
class DeliveryReceipt:
    sequence: int = 0                      # Monotonically increasing sequence number
    receipt_id: str = ""                   # Unique receipt record identifier
    event_id: str = ""                     # The canonical event being delivered
    delivery_plan_id: str = ""             # Delivery plan this receipt belongs to
    target_adapter: str = ""               # Name of the target adapter
    target_channel: str | None = None      # Target channel/room from RouteTarget
    route_id: str = ""                     # Route that produced this delivery
    status: Literal[
        "queued", "sent", "failed", "dead_lettered",
        "cancelled", "abandoned", "suppressed"
    ] = "queued"
    receipt_kind: Literal["attempt", "lifecycle"] | None = None
    error: str | None = None               # Error message if delivery failed
    failure_kind: str | None = None        # DeliveryFailureKind value
    capability_level: str | None = None    # Structured planning capability level
    capability_field: str | None = None    # Capability field that drove the plan
    capability_reason: str | None = None   # Human-readable display reason
    delivery_strategy: str | None = None   # Structured strategy selected by the plan
    adapter_message_id: str | None = None  # Platform-specific message ID
    next_retry_at: datetime | None = None  # Scheduled time for next retry attempt
    attempt_number: int = 1                # 1-indexed attempt number
    parent_receipt_id: str | None = None   # Receipt ID of preceding attempt
    source: str = "live"                   # "live", "retry", or "replay"
    replay_run_id: str | None = None       # Replay-origin run ID; preserved on retry
    retry_max_attempts: int | None = None  # Persisted retry policy: max attempts
    retry_backoff_base: float | None = None # Persisted retry policy: backoff base
    retry_max_delay: float | None = None   # Persisted retry policy: max delay
    retry_jitter: bool | None = None       # Persisted retry policy: jitter enabled
    rendering_evidence: str | None = None  # Structured rendering evidence for this attempt
    outbox_id: str | None = None           # Internal correlation key — not wire metadata (see § 8.5.3)
    confirmation_level: str = "unknown"     # Evidence strength, independent of
                                            # lifecycle status
    created_at: datetime = ...             # Timestamp when this receipt was created
```

Receipt status is a closed vocabulary paired with an evidence kind:

| Status          | Kind      | Meaning                                             |
| --------------- | --------- | --------------------------------------------------- |
| `queued`        | attempt   | Delivery enqueued for adapter execution             |
| `sent`          | attempt   | Adapter reported successful handoff                 |
| `failed`        | attempt   | Delivery attempt failed                             |
| `dead_lettered` | lifecycle | Delivery became terminally undeliverable            |
| `cancelled`     | lifecycle | Delivery was explicitly cancelled                   |
| `abandoned`     | lifecycle | Durable delivery execution was abandoned            |
| `suppressed`    | lifecycle | Delivery was suppressed without a transport attempt |

### 8.2 Append-Only Semantics

Receipts are **append-only records**. Every delivery attempt produces a new `DeliveryReceipt` row in storage.

- Existing receipt rows MUST NOT be updated or deleted.
- A delivery that retried three times produces **four receipt rows** (one per attempt), each with its own `created_at` value and `status`.
- The storage table uses an auto-increment `sequence` column for deterministic ordering.

### 8.3 Storage Schema

```sql
CREATE TABLE delivery_receipts (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id TEXT UNIQUE NOT NULL,
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    delivery_plan_id TEXT NOT NULL,
    target_adapter TEXT NOT NULL,
    target_channel TEXT,
    route_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    receipt_kind TEXT NOT NULL,
    error TEXT,
    failure_kind TEXT,
    capability_level TEXT,
    capability_field TEXT,
    capability_reason TEXT,
    delivery_strategy TEXT,
    adapter_message_id TEXT,
    next_retry_at TEXT,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    parent_receipt_id TEXT,
    source TEXT NOT NULL DEFAULT 'live',
    replay_run_id TEXT,
    retry_max_attempts INTEGER,
    retry_backoff_base REAL,
    retry_max_delay REAL,
    retry_jitter INTEGER,
    rendering_evidence TEXT,
    outbox_id TEXT,                         -- Internal correlation key (see § 8.5.3)
    confirmation_level TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT NOT NULL,
    CHECK (confirmation_level IN ('unknown', 'local_queue', 'local_transport',
                                  'remote_service', 'end_to_end'))
);
```

The four capability/strategy columns are copied from the `DeliveryPlan` when a
plan exists and then preserved across retry/lifecycle lineage. They are the
machine-readable authority for receipts. `capability_reason` is display text
only; consumers MUST NOT recover structure by parsing it. Receipts constructed
without a plan carry `None` for all four fields; nothing derives them from
`rendering_evidence` or suppression text.

### 8.3.1 Rendering Evidence and Receipts

Each delivery attempt passes through the rendering pipeline before reaching the adapter. The rendering pipeline produces a `RenderingResult` whose `truncated` and `fallback_applied` fields are evidence signals explaining the rendering decision. These signals are durable: the `rendering_evidence` column on `delivery_receipts` stores a structured record of the rendering evidence for each delivery attempt.

`rendering_evidence` is attached to the attempt receipt produced after rendering.
For immediate hand-off that is the `sent` receipt; for deferred hand-off it is the
`queued` receipt. The following paths leave `rendering_evidence` as `None`:

| Path                                       | Status             | `rendering_evidence` |
| ------------------------------------------ | ------------------ | -------------------- |
| Immediate successful hand-off              | `sent`             | Populated            |
| Deferred local admission                   | `queued`           | Populated            |
| Deferred completion wins pre-receipt race  | `sent`             | `None`               |
| Post-planning suppression                  | `suppressed`       | `None`               |
| Pre-outbox skip (loop, policy, capability) | No receipt created | N/A                  |
| Rendering failure                          | `failed`           | `None`               |
| Adapter failure                            | `failed`           | `None`               |

The pre-receipt race is intentional. A validated deferred completion may finalize
while the outbox is still `in_progress`, before the pipeline has appended the
`queued` attempt receipt. Core does not invent queue-only rendering/retry evidence
on that early `sent` row. The later immutable `queued` row retains the original
`rendering_evidence`, while outbox authority remains pointed at the already
committed `sent` receipt. Consumers that need rendering evidence for a deferred
attempt MUST inspect that attempt's receipt history rather than assuming the
current lifecycle-authoritative row contains it. See
[delivery-lifecycle.md](delivery-lifecycle.md) §3.4.

When inspecting a receipt, operators can determine:

- Whether the rendered content was truncated.
- Whether fallback rendering was applied and which kind.
- What delivery strategy governed the render.

For the full rendering evidence semantics, payload vs evidence distinction, and replay-readiness limits, see the Diagnostics and Evidence Specification, § 14.

### 8.3.2 Separated Diagnostic Text

Free-form diagnostic wording on delivery evidence — the receipt `error`,
`capability_reason`, and `rendering_evidence` fields, the outbox
`failure_kind_detail` and `error_summary` fields, the observation `error`
field, and the ingress-work `last_error` field — has a content lifetime, not a
delivery-fact lifetime. Storage separates that text from the durable delivery
facts at write time: every new evidence write keeps the legacy inline column
`NULL` and stores the text in the append-only
`delivery_evidence_diagnostics` side table (storage specification § 4.10.1),
keyed by the evidence family, the parent row's own identity, the parent's
attempt generation, and the field name, in the parent row's transaction.

Reads coalesce instead of rewriting: historical inline values take precedence
for immutable evidence; a current-attempt side-table value takes precedence
over old inline outbox wording. Outbox lookups scope to the row's current
attempt generation so a
superseded failure never presents itself as a settled attempt's outcome. The
attempt number, failure kind, confirmation level, and status remain inline
durable facts. Structured adapter metadata stays inline,
content-classified, and conservative; this separation moves free-form wording
only. See [diagnostics-evidence.md](diagnostics-evidence.md) for how operator
reporting consumes the coalesced fields.

### 8.4 Receipt Lineage

`DeliveryReceipt` carries two fields for receipt chain ordering:

| Field               | Type                           | Description                                                    |
| ------------------- | ------------------------------ | -------------------------------------------------------------- |
| `attempt_number`    | `int` (default `1`)            | 1-indexed attempt number. First attempt = 1.                   |
| `parent_receipt_id` | `str \| None` (default `None`) | Receipt ID of the preceding attempt. `None` for first attempt. |

When a terminal lifecycle transition is caused by an attempt, it preserves the
causative attempt number instead of inventing another dispatch generation:

```text
rcpt-1 (kind=attempt,   attempt=1, parent=None,   status=failed)
  └→ rcpt-2 (kind=lifecycle, attempt=1, parent=rcpt-1, status=dead_lettered)
```

### 8.5 Deferred Hand-off Correlation

An adapter that returns `AdapterHandoffResult(disposition="deferred")` has
accepted work locally but has not yet reached its transport hand-off boundary.
The pipeline persists `queued` attempt evidence. The adapter **MUST** carry the
exact immutable `RenderingResult.attempt_provenance` alongside that work.

When transport hand-off later completes, the adapter reports
`DeferredHandoffCompleted(attempt_provenance, handoff)` through the single
`report_delivery_feedback` sink. No event/plan/outbox/attempt scalar mirrors are
reconstructed or preferred: the envelope is the callback identity authority.

Core validates that envelope against the exact outbox row and its effective
reserved generation. Receipt history used to validate prior immutable evidence
is loaded by `outbox_id` first, then each same-generation receipt is checked in
full so corrupt identity/source fields cannot disappear through query
pre-filtering. A completion may legitimately race ahead of the initial queued
receipt append; absence of receipt evidence alone is therefore not a rejection.
Receipt-history read failure, stale generation, contradictory identity/source,
or a non-finalizable outbox row fails closed.

Successful correlation produces one `DeferredHandoffFinalization` storage
command. Storage atomically appends the supplemental `sent` receipt, stores a
real native message reference when the transport supplied one, and transitions
the matching outbox generation to `sent`. A completion without a native message
ID is still a valid transport hand-off and simply stores no native reference.

`DeliveryAttemptProvenance.target_channel` is route identity.
`AdapterHandoffResult.native_channel_id` is transport-resolved evidence. They
MUST NOT be required to be equal; adapters may resolve an omitted/default route
channel to a concrete native destination. Exact correlation uses the provenance
envelope and outbox generation, not native addressing.

The same provenance authority governs `DeferredHandoffFailed` and
`PostHandoffObservation`. Post-hand-off observations are append-only evidence
and never reopen or strengthen durable lifecycle state.

## 9. delivery_status Projection

### 9.1 View Definition

The "current status" of a delivery is a **projection**, not a mutable receipt field. The `delivery_status` view first filters receipt history to lifecycle-authoritative rows: an outbox-backed receipt is eligible only when its outbox row points to that `receipt_id`; an outbox-less receipt is eligible by append history. It then selects the greatest durable `sequence` for each `(event_id, delivery_plan_id, target_adapter, target_channel)` group. `event_id` is part of lifecycle identity because plan IDs are not globally unique across events.

### 9.2 How It Works

- Receipt rows remain immutable append-only evidence.
- An outbox-backed receipt becomes current only when its guarded outbox transition commits the matching `receipt_id`. A late stale-worker receipt whose transition is rejected remains historical even if it has the greatest sequence. When retry exhaustion appends a primary `failed` receipt followed by a linked `dead_lettered` receipt, the terminal outbox transition commits the linked `dead_lettered` receipt ID as current authority.
- Receipt-only delivery has no mutable lifecycle pointer, so greatest durable append `sequence` remains its projection rule.
- `MAX(sequence)` is used instead of timestamps for deterministic ordering among eligible receipts.
- The view is read-only; its rows are never written directly.

### 9.3 Key Invariant

Appending a receipt and committing the corresponding mutable outbox transition are separate authorities. For outbox-backed delivery, **append alone does not change current status**; the guarded outbox transition must also commit and point at that receipt. This preserves late rejected receipts as audit evidence without allowing them to overwrite retry lineage or operator-visible current state.

## 10. DeliveryFailureKind

Every delivery failure is classified into one of eleven categories:

```python
class DeliveryFailureKind(Enum):
    PLANNER_FAILURE = "planner_failure"       # Routing/planning stage error (permanent)
    RENDERER_FAILURE = "renderer_failure"     # Rendering stage error (permanent)
    ADAPTER_TRANSIENT = "adapter_transient"   # Timeout, connection error (retryable)
    ADAPTER_PERMANENT = "adapter_permanent"   # Business logic rejection (permanent)
    ADAPTER_MISSING = "adapter_missing"       # No runtime adapter instance for target ID (permanent)
    DEADLINE_EXCEEDED = "deadline_exceeded"   # Delivery plan deadline passed (permanent)
    CAPACITY_REJECTION = "capacity_rejection" # Capacity controller exhausted or timed out (permanent)
    SHUTDOWN_REJECTION = "shutdown_rejection" # Runtime shutdown cancelled delivery (permanent)
    LOOP_SUPPRESSED = "loop_suppressed"       # Loop-prevention guard fired (permanent)
    POLICY_SUPPRESSED = "policy_suppressed"   # Route-policy denial (permanent, not retryable)
    CAPABILITY_SUPPRESSED = "capability_suppressed"  # Target adapter lacks capability for event kind (permanent)
```

Classification rules:

| Failure kind            | Pipeline stage     | Retryable | Auto-classified from exception                                               |
| ----------------------- | ------------------ | --------- | ---------------------------------------------------------------------------- |
| `PLANNER_FAILURE`       | Routing / planning | No        | Exception during `route_event()`                                             |
| `RENDERER_FAILURE`      | Rendering          | No        | Exception during `render()`                                                  |
| `ADAPTER_TRANSIENT`     | Adapter delivery   | **Yes**   | `TimeoutError`, `ConnectionError`, `OSError` hierarchy                       |
| `ADAPTER_PERMANENT`     | Adapter delivery   | No        | All other adapter exceptions                                                 |
| `ADAPTER_MISSING`       | Adapter lookup     | No        | Target adapter ID has no runtime adapter instance                            |
| `DEADLINE_EXCEEDED`     | Deadline check     | No        | `plan.deadline < now`                                                        |
| `CAPACITY_REJECTION`    | Capacity gate      | No        | Capacity controller semaphore exhausted or timed out                         |
| `SHUTDOWN_REJECTION`    | Capacity gate      | No        | Runtime shutdown cancelled delivery before capacity acquire                  |
| `LOOP_SUPPRESSED`       | Loop prevention    | No        | Self-loop or route-trace guard fired                                         |
| `POLICY_SUPPRESSED`     | Route policy       | No        | Route-policy evaluator denied delivery                                       |
| `CAPABILITY_SUPPRESSED` | Capability check   | No        | Target adapter does not support the event kind or required delivery features |

## 11. DeliveryOutcome

```python
@dataclass(frozen=True)
class DeliveryOutcome:
    event_id: str
    target_adapter: str
    target_channel: str | None
    route_id: str
    delivery_plan_id: str
    status: Literal["success", "queued", "transient_failure", "permanent_failure", "skipped"]
    failure_kind: DeliveryFailureKind | None = None
    receipt: DeliveryReceipt | None = None
    error: str | None = None
    duration_ms: float = 0.0
    failure_kind_detail: str | None = None
```

`failure_kind` is `None` on success. On failure, it carries the specific taxonomy member.
`failure_kind_detail` is an optional stable refinement used when control flow must
distinguish causes within one broad failure kind. Human-readable `error` text is
diagnostic only and MUST NOT be parsed for control-flow decisions.
When receipt read-back succeeds, `receipt` MUST reflect the exact stored row,
including the storage-assigned `sequence`, rather than the pre-insert construction
value. A read-back failure after successful persistence is observational: it MUST NOT
reclassify an accepted transport attempt. In that fault case, the outcome may retain
the already-persisted semantic receipt with its pre-insert `sequence`; durable storage
remains authoritative.

### 11.1 Per-Destination Independence

When a single event matches a route with multiple destinations, each destination produces an independent `DeliveryOutcome`:

- A success on one target does not imply success on another.
- A failure on one target does not prevent delivery to other targets.
- Each outcome has its own `DeliveryReceipt` (if a receipt was produced).

### 11.2 Success/Failure/Skip Semantics

| Status              | Meaning                                                                                                                                               | Receipt created?                                                            | Retryable?             |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------- | ---------------------- |
| `success`           | Adapter reported successful handoff. The transport accepted the message.                                                                              | Yes                                                                         | N/A                    |
| `queued`            | Delivery enqueued for execution.                                                                                                                      | Yes                                                                         | N/A                    |
| `transient_failure` | Adapter reported a recoverable error (timeout, connection reset).                                                                                     | Yes                                                                         | Yes, per `RetryPolicy` |
| `permanent_failure` | Adapter reported an unrecoverable error, or delivery exhausted retries.                                                                               | Yes (last attempt)                                                          | No                     |
| `skipped`           | Pre-outbox suppression. A guard fired before rendering, capacity acquisition, or adapter invocation. Reason in `error`. No renderer. No adapter call. | Yes for stored route-target suppressions; none for no-route/pre-store dedup | No                     |

> **Distinction from failed send:** A `skipped` outcome and its corresponding `suppressed` receipt are semantically distinct from a failed send. Suppressed deliveries never invoke the adapter's `send()` method. The receipt `status` is `"suppressed"`, not `"failed"`. The `failure_kind` is a suppression kind (`LOOP_SUPPRESSED`, `POLICY_SUPPRESSED`, or `CAPABILITY_SUPPRESSED`), not an adapter error kind (`ADAPTER_TRANSIENT`, `ADAPTER_PERMANENT`). Suppressed deliveries do not create retryable outbox work — `next_retry_at` is always `None` and `is_retryable` is always `False`.

### 11.2.1 Three Suppression Categories

Delivery suppression falls into three distinct categories:

| Category                              | Trigger                                                                                                           | Outcome                               | Receipt?                                                        |
| ------------------------------------- | ----------------------------------------------------------------------------------------------------------------- | ------------------------------------- | --------------------------------------------------------------- |
| No route / no target                  | Event matched zero routes, or no target adapter found                                                             | No `DeliveryOutcome` produced         | None                                                            |
| Pre-outbox skip                       | Self-loop guard, route-trace cycle, policy denial, or capability `"unsupported"` before outbox/capacity/rendering | `DeliveryOutcome(status="skipped")`   | `DeliveryReceipt(status="suppressed")` for stored routed events |
| Post-planning direct-call suppression | Suppression after the planning stage, where recording provides defense-in-depth audit value                       | `DeliveryOutcome` with skip semantics | `DeliveryReceipt(status="suppressed")` MAY be recorded          |

**No route or no target.** The event matched zero routes (Section 3.4) or no target adapter was identified. No `DeliveryOutcome` is produced. No receipt is created. The event remains in the canonical event log and is available for replay if routes are added later.

**Pre-outbox skip.** A route matched and a target was identified, but a guard fired before the outbox, capacity, rendering, or adapter stages. This includes: self-loop guard (`target_adapter == source_adapter`), route-trace cycle detection (route ID appears more than once), route-policy denial (`failure_kind="policy_suppressed"`), and capability-level `"unsupported"` suppression for the event's relation type. Produces `DeliveryOutcome(status="skipped")` and persists `DeliveryReceipt(status="suppressed")` when the event has already been stored. No renderer invocation. No adapter call. The suppression reason is recorded in the outcome and receipt `error` fields; route and target attribution (`route_id`, `target_adapter`, `target_channel`) belong in dedicated receipt fields.

**Post-planning direct-call suppression.** Suppression that occurs after the planning stage, where recording a receipt provides defense-in-depth audit value. Produces `DeliveryReceipt(status="suppressed")`. The receipt includes `route_id`, `target_adapter`, `target_channel`, and the suppression reason. This category is distinct from pre-outbox skip: a receipt MAY exist, but no renderer or adapter was invoked.

#### 11.2.2 Skip and Suppression Examples

The following table shows concrete scenarios and which suppression category applies:

| Scenario                                                                                                                      | Guard / Trigger                                         | Outcome                                                                                                                               | Receipt?               | Renderer? | Adapter? |
| ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- | ---------------------- | --------- | -------- |
| Meshtastic reaction → Meshtastic target where target has `reactions="unsupported"`                                            | Capability `"unsupported"` for reaction relation type   | `DeliveryOutcome(status="skipped")`, `failure_kind="capability_suppressed"`                                                           | Yes                    | No        | No       |
| Matrix message routed back to same Matrix adapter (`target == source`)                                                        | Self-loop guard (`target_adapter == source_adapter`)    | `DeliveryOutcome(status="skipped")`, `failure_kind="loop_suppressed"`                                                                 | Yes                    | No        | No       |
| Route-policy `sender_allowlist` denies sender                                                                                 | Route-policy evaluator denial                           | `DeliveryOutcome(status="skipped")`, `failure_kind="policy_suppressed"`                                                               | Yes                    | No        | No       |
| Delivery plan constructed with `method="skip"` after Phase 2.75 planning                                                      | Post-planning skip gate                                 | `DeliveryReceipt(status="suppressed")`, `failure_kind="capability_suppressed"`                                                        | Yes (defense-in-depth) | No        | No       |
| `message.edited`/`message.deleted` whose destination relation fact is not `bound_owned` (e.g. `ambiguous`)                    | Dynamic mutation binding gate (pre-render, pre-adapter) | `DeliveryOutcome(status="skipped")`, `failure_kind="capability_suppressed"`, error `relation_target_not_bindable:<status>:<reason>`   | Yes                    | No        | No       |
| Retry or deferred dispatch of `message.edited`/`message.deleted` whose native target already received a newer landed mutation | Mutation target ordering gate (pre-render, pre-adapter) | `DeliveryReceipt(status="suppressed")`, `failure_kind="capability_suppressed"`, error `mutation_target_superseded:<sibling event id>` | Yes                    | No        | No       |
| Event matches zero routes                                                                                                     | No matching route in routing engine                     | No `DeliveryOutcome` produced                                                                                                         | None                   | No        | No       |

#### 11.2.3 Dynamic Mutation Binding Suppression

A mutation delivery (`message.edited` / `message.deleted` with an `edit` /
`delete` relation) is authorized per destination by the core-computed
`RelationTargetFact` on the relation (Event Model Specification, Section 2.6).
The per-target relation enrichment re-binds the relation immediately before
target execution, and `TargetDeliveryService` enforces the result in a
pre-render, pre-adapter gate: if the destination fact is not `bound_owned`,
that target's delivery is SUPPRESSED.

Suppressed mutation deliveries produce:

- `DeliveryOutcome(status="skipped")` with
  `failure_kind="capability_suppressed"`;
- a `DeliveryReceipt(status="suppressed")` (`receipt_kind="lifecycle"`) whose
  `error` carries the stable dynamic reason code
  `relation_target_not_bindable:<status>:<reason>` (e.g.
  `relation_target_not_bindable:ambiguous:multiple_distinct_native_targets`);
- NO adapter call, NO fallback ordinary message, NO sent receipt, and NO
  outbound native ref.

**Static vs dynamic reasons.** The static capability path emits
`capability_suppressed: <capability reason>` when an adapter's declared
capability for the relation type is `"unsupported"`. The dynamic gate emits
`relation_target_not_bindable:<status>:<reason>` when the adapter supports
the relation type but the specific target cannot be bound or authorized in
this destination right now. The reason families are disjoint by prefix.

**Replay and retry fail closed.** Replay re-render (`render_replay_event`)
and the retry path through target delivery re-bind at execution time with the
same authority and enforce the same rule. Binding is recomputed per attempt
from current stored facts; retries never retarget. A previously-owned target
that has since become `ambiguous` (or whose storage reads fail) suppresses
the retry/replay attempt instead of delivering. Storage read failures during
binding surface as suppression/failure evidence (`binding_unavailable`
family), never as success.

#### 11.2.4 Mutation Target Ordering

The durable outbox schedules retries by due time across events, so a retry
of an older `message.edited` / `message.deleted` event can be claimed after
a newer mutation of the same native target message already landed. Applying
that stale retry would overwrite the newer delivered state.

`TargetDeliveryService` therefore enforces a newest-delivered-wins ordering
gate for every proven (`bound_owned`) mutation relation, immediately after
the binding gate above: when another event's `edit` / `delete` relation on
the same native target message has landed in this destination (its delivery
produced a `sent` receipt) and that sibling's durable obligation was
scheduled after this row's creation, this delivery is SUPPRESSED. The
suppressed lifecycle receipt finalizes the durable obligation as a terminal
abandon, so the stale retry never redispatches and the newest delivered
state stands.

Suppressed deliveries carry the stable reason
`mutation_target_superseded:<sibling event id>` naming the event that won.
The ordering fact is the sibling's admission position, never its receipt
clock: a sibling admitted earlier never suppresses a newer event's own
retry, whatever its landing time. Siblings are matched from stored relation
evidence — the relation's own native ref triple, its resolved target event,
or, for a relation stored before its target resolved (raw origin-side
reference, NULL target event id), that raw reference naming one of the
target event's stored native references. A sibling landing is scoped to
this destination by the sibling's own obligation plus a sent receipt
whose stored evidence matches this target: a receipt naming a route-level
channel orders this target only when that channel names this target's
native channel — the complete native identity, since native message ids
are not unique per adapter — together with this target's
adapter-confirmed native message id, a receipt stored without a
route-level channel names a default-channel route and orders by the
confirmed id, and a receipt landing in the obligation's own destination
channel orders by that channel whatever id the adapter confirmed
(route-level channel strings differ legitimately across default-channel
and explicit-channel routes to the same native message), so mutations of
unrelated native messages never order each other. Dispatches without a
durable obligation row are not ordered here; the gate reads storage and
never authorizes, schedules, or transitions anything by itself.

## 12. Policy Pipeline

### 12.1 Four-Stage Architecture

Policies are split into four stages that run at distinct pipeline positions:

| Stage        | Pipeline Position                                 | Scope              | What It Controls                                                                     |
| ------------ | ------------------------------------------------- | ------------------ | ------------------------------------------------------------------------------------ |
| **ingress**  | Before storage                                    | Raw inbound events | Rejects malformed, unauthorized, or rate-limited ingress at the adapter boundary     |
| **event**    | After transforms                                  | Derived events     | Rate limiting, content filtering, permission checks, deduplication                   |
| **route**    | After routing, before delivery planning           | Matched routes     | Per-route rate limits, quiet hours, permission checks, route-policy allowlist checks |
| **delivery** | Before adapter execution, after delivery planning | Delivery plans     | Adapter-specific size limits, capability downgrade, final content filtering          |

### 12.2 Route Policy Evaluator

The route-policy evaluator is a pure-function evaluator that checks five allowlist fields after a route matches, in deterministic order:

1. `allowed_source_adapters` — source adapter name MUST be in the list (empty = any)
2. `allowed_dest_adapters` — destination adapter name MUST be in the list (empty = any)
3. `sender_allowlist` — canonical sender identity MUST be in the list (empty = any)
4. `room_allowlist` — source room identifier MUST be in the list when present (empty = any)
5. `channel_allowlist` — target channel MUST be in the list (empty = any)

The first denial wins. A denial produces `failure_kind="policy_suppressed"` and is not retryable.

### 12.3 Policy Denial Outcome

A policy denial is a pre-outbox skip. It produces a `DeliveryOutcome(status="skipped")` with `failure_kind="policy_suppressed"` and the reason code recorded in the `error` field. For stored routed events, a `DeliveryReceipt(status="suppressed")` is also persisted with the same route, target, plan, and reason evidence. No renderer is invoked. No adapter call is made. Policy denials are not retryable and are a permanent classification.

Policy suppression reason codes:

| Reason code                  | Policy field              |
| ---------------------------- | ------------------------- |
| `source_adapter_not_allowed` | `allowed_source_adapters` |
| `dest_adapter_not_allowed`   | `allowed_dest_adapters`   |
| `sender_not_allowed`         | `sender_allowlist`        |
| `room_not_allowed`           | `room_allowlist`          |
| `channel_not_allowed`        | `channel_allowlist`       |

### 12.4 Pipeline Flow

```text
derived event
    │
    ▼
[event policy stage]  (rate limit, dedup, content filter, permission)
    │
    ▼
[router]  (evaluate all enabled routes, collect matches)
    │
    ▼
[delivery planner]  (construct DeliveryPlan per surviving target)
    │
    ▼
[route policy stage]  (per-target delivery preflight: allowlist checks)
    │   Routes that survive become candidate deliveries
    │   Policy denials → DeliveryOutcome(status="skipped"), failure_kind="policy_suppressed"
    ▼
[delivery policy / rendering]  (size limits, capability fallback, final rendering)
    │
    ▼
[adapter execution]  (dequeued and delivered per adapter rate limits and state)
    │
    ▼
[receipt]  (append-only receipt row)
```

## 13. Local Acceptance vs Remote Delivery

### 13.1 Lifecycle State and Evidence Strength Are Separate

`status` answers whether MEDRE's delivery attempt is queued, sent, failed,
dead-lettered, or suppressed. It does **not** answer how far a successful send
was proven to travel. Successful receipts therefore also carry
`confirmation_level`:

| Level             | Proven fact                                                                                     |
| ----------------- | ----------------------------------------------------------------------------------------------- |
| `unknown`         | The adapter reported success but its proof strength is unavailable or invalid.                  |
| `local_queue`     | A local adapter/router queue accepted responsibility.                                           |
| `local_transport` | The local transport/node accepted the send operation.                                           |
| `remote_service`  | A remote service acknowledged acceptance (for example a Matrix homeserver).                     |
| `end_to_end`      | The ultimate recipient/device acknowledged delivery. No built-in adapter currently proves this. |

The pipeline MUST preserve the adapter-reported evidence level and MUST NOT
upgrade it. Unknown adapter values are persisted as `unknown` rather than
turning a successful handoff into a false stronger claim.

### 13.2 Built-In Adapter Evidence

| Transport              | Immediate successful handoff                                    | Receipt `confirmation_level` |
| ---------------------- | --------------------------------------------------------------- | ---------------------------- |
| Matrix                 | `room_send` returned a homeserver event ID                      | `remote_service`             |
| Meshtastic enqueue     | MEDRE's bounded local outbound queue accepted the item          | `local_queue`                |
| Meshtastic queue drain | SDK/local node accepted the packet send                         | `local_transport`            |
| MeshCore               | Companion/local node accepted the command                       | `local_transport`            |
| LXMF                   | Local `LXMRouter` accepted asynchronous delivery responsibility | `local_queue`                |

A `sent` receipt with `local_queue` or `local_transport` is still a
successful MEDRE handoff; it is not evidence that the remote recipient received
the message. Matrix `remote_service` similarly proves homeserver acceptance,
not end-client receipt.

### 13.3 Deferred Hand-off Evidence Progression

Adapters returning `disposition="deferred"` MAY later strengthen evidence with
a supplemental append-only receipt. Meshtastic initially produces
`queued/local_queue`. When its worker obtains a real packet send result,
`DeferredHandoffCompleted` yields correlated `sent/local_transport` evidence.
The original receipt is never mutated.

### 13.3.1 Post-Handoff Delivery Observations

Some transports produce meaningful facts only after MEDRE has already handed
an attempt to the local transport. Those facts **MUST NOT** rewrite the
delivery receipt or reopen terminal outbox state. Adapters MAY instead report
an `PostHandoffObservation` through the runtime-supplied
`report_delivery_feedback` callback.

Core **MUST** validate the observation against the exact durable attempt using
`outbox_id`, `attempt_number`, `event_id`, and target adapter before appending
it to `delivery_observations`. A callback for a stale retry attempt, a missing
outbox row, or an attempt that has already moved to retry/dead-letter/cancelled
state **MUST** be rejected. Route target fields and transport-native addressing
are evidence fields, not universal correlation keys.

Observations are append-only. Their state vocabulary is `delivered`, `failed`,
`rejected`, or `cancelled`. `confirmation_level` remains independent from the
transport state and **MUST NOT** be upgraded merely because a transport calls a
state `delivered`. Duplicate callbacks with the same deterministic observation
identity are idempotent.

Attempt correlation reads the outbox row's effective attempt: the durable
`active_attempt` reservation while one is in flight, otherwise the row's
stored `attempt_number`. The retry worker reserves the next attempt identity
in storage immediately before invoking the transport — after the
reconciliation, adapter-availability, and capacity gates, so a deferred row
consumes no attempt. From that reservation commit onward, a callback carrying
the reserved number is live for the entire handoff (including before the
outbox transition commits), while a callback carrying any earlier attempt
number is stale and rejected. Finalization consumes the reservation and
advances the stored `attempt_number` atomically with the outcome transition,
so after completion old-attempt callbacks stay rejected and the completed
attempt's later evidence stays admissible while the row is `sent`.

LXMF is the first built-in producer. Its immediate receipt remains
`sent/local_queue`; callback-emitted terminal LXMF states are persisted as
observations for the same outbox attempt. This preserves the distinction
between MEDRE lifecycle truth and later transport evidence.

### 13.4 Native Message ID Requirements

`native_message_id` and `native_channel_id` on `AdapterHandoffResult`
MUST be platform-provided values. Adapters MUST NOT fabricate or backfill these
values. The pipeline MUST NOT backfill `native_channel_id` or any other native
ref field from route configuration.

## 14. Failure Taxonomy Per Transport

### 14.1 Matrix

#### Connection Failures

| Failure                | Transient/Permanent               | Reconnectable   |
| ---------------------- | --------------------------------- | --------------- |
| Network unreachable    | Transient                         | Yes             |
| DNS resolution failure | Transient                         | Yes             |
| TLS handshake failure  | Transient (misconfig → permanent) | Yes (transient) |
| HTTP 429 (rate limit)  | Transient                         | Yes             |
| HTTP 401/403 (auth)    | Permanent                         | No              |
| Homeserver shutdown    | Transient                         | Yes             |

#### Send Failures

| Failure                | Transient/Permanent         | Duplicate-Send Risk |
| ---------------------- | --------------------------- | ------------------- |
| `room_send` HTTP error | Transient (4xx → permanent) | Low–Medium          |
| `room_send` timeout    | Transient                   | Medium              |
| Room not joined        | Permanent                   | None                |
| Message too large      | Permanent                   | None                |

#### Queue-Drain Semantics

No outbound queue. `deliver()` calls `room_send` directly.

#### Delivery Uncertainty Window

~0 (server-side) to one sync cycle for inbound confirmation.

#### Encrypted-Room Failure Classes

| Failure                                            | Class                    | Recovery                                   |
| -------------------------------------------------- | ------------------------ | ------------------------------------------ |
| Missing crypto dependency (vodozemac)              | Permanent, startup-fatal | Install dependency and restart             |
| Device not verified                                | Permanent per message    | Verify device via interactive verification |
| Megolm session not received                        | Transient                | Wait for session key from other device     |
| `encryption_mode="e2ee_required"` + plaintext room | Permanent                | Adapter raises `AdapterPermanentError`     |

### 14.2 Meshtastic

#### Connection Failures — Meshtastic

| Failure                 | Transient/Permanent                         | Reconnectable         |
| ----------------------- | ------------------------------------------- | --------------------- |
| TCP connection refused  | Transient                                   | Yes                   |
| Serial port unavailable | Transient (permission) → Permanent (absent) | Yes (transient)       |
| BLE pairing failure     | Transient                                   | Yes                   |
| Radio firmware crash    | Transient                                   | Yes (if node reboots) |

#### Send Failures — Meshtastic

| Failure                          | Transient/Permanent | Duplicate-Send Risk |
| -------------------------------- | ------------------- | ------------------- |
| `sendText` exception (transient) | Transient           | **High**            |
| `sendText` exception (permanent) | Permanent           | None                |
| Channel busy                     | Transient           | Medium              |
| Packet too large                 | Permanent           | None                |

#### Queue-Drain Semantics — Meshtastic

Bounded-retry outbound queue (`MeshtasticOutboundQueue`). Transient send failures are retried up to `queue_send_max_attempts`. Exhausted retries and permanent failures are dropped. No persistence; queue contents are lost on adapter shutdown.

#### Delivery Uncertainty Window — Meshtastic

Unbounded. No end-to-end delivery confirmation exists in the Meshtastic protocol for text messages.

#### Outbound Gate

The Meshtastic adapter supports `outbound_mode` with values `"enabled"` (default) and `"listen_only"`. When `outbound_mode = "listen_only"`, `deliver()` rejects all outbound payloads as non-retryable failures before RF transmission. This is an intentional operator-configured gate, not a transport failure.

#### Shutdown Queue Non-Guarantee

The Meshtastic adapter-local outbound queue is in-memory and non-durable. Items remaining at process termination are lost — not persisted, not requeued, not recovered on restart.

### 14.3 MeshCore

#### Connection Failures — MeshCore

| Failure                 | Transient/Permanent   | Reconnectable   |
| ----------------------- | --------------------- | --------------- |
| TCP connection refused  | Transient             | Yes             |
| Serial port unavailable | Transient → Permanent | Yes (transient) |
| BLE pairing failure     | Transient             | Yes             |
| SDK connect timeout     | Transient             | Yes             |

#### Send Failures — MeshCore

| Failure                           | Transient/Permanent | Duplicate-Send Risk |
| --------------------------------- | ------------------- | ------------------- |
| `send_text` exception (transient) | Transient           | **Medium**          |
| `send_text` exception (permanent) | Permanent           | None                |
| Channel index invalid             | Permanent           | None                |

#### Queue-Drain Semantics — MeshCore

No outbound queue. `send_text()` is called directly on the session.

#### Delivery Uncertainty Window — MeshCore

Unbounded. No end-to-end delivery confirmation.

### 14.4 LXMF / Reticulum

#### Connection Failures — LXMF

| Failure                       | Transient/Permanent | Reconnectable      |
| ----------------------------- | ------------------- | ------------------ |
| RNS.Reticulum init failure    | Permanent           | No (session-level) |
| Identity file missing/corrupt | Permanent           | No                 |
| LXMRouter init failure        | Permanent           | No                 |
| Transport interface down      | Transient           | Yes                |

#### Send Failures — LXMF

| Failure                       | Transient/Permanent                        | Duplicate-Send Risk |
| ----------------------------- | ------------------------------------------ | ------------------- |
| `handle_outbound` exception   | Transient (network) → Permanent (identity) | **Low**             |
| Destination unreachable       | Transient (long-lived)                     | None                |
| Message rejected by recipient | Permanent                                  | None                |
| Propagation node unavailable  | Transient                                  | Low                 |

#### Queue-Drain Semantics — LXMF

No outbound queue in MEDRE. `send()` calls `handle_outbound` directly on the LXMRouter. The router manages its own internal delivery queue.

#### Delivery Uncertainty Window — LXMF

Effectively unbounded for propagated delivery. Multi-hop Reticulum transport can introduce seconds to hours of delivery latency.

## 15. Cross-Transport Failure Summary

| Dimension                           | Matrix                                                                                           | Meshtastic                                                                                | MeshCore                                 | LXMF                                     |
| ----------------------------------- | ------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------- | ---------------------------------------- | ---------------------------------------- |
| **Transient failure primary cause** | Network/auth/rate-limit                                                                          | Radio/link/serial                                                                         | Radio/link/serial                        | Network/RNS transport                    |
| **Permanent failure primary cause** | Auth revocation, config error                                                                    | Config error, port error                                                                  | Config error                             | Identity/RNS init error                  |
| **Reconnect model**                 | Lifetime retry, capped 1–60 s backoff; mindroom-nio timeout retry disabled so MEDRE owns restart | Lifetime MEDRE client recreation, capped 1–30 s backoff; mtjk owns low-level TCP recovery | Exponential backoff, 10 attempts, 1–30 s | Exponential backoff, 10 attempts, 1–30 s |
| **Duplicate-send risk**             | Low–Medium                                                                                       | High                                                                                      | Medium                                   | Low                                      |
| **Outbound queue**                  | None (direct send)                                                                               | Bounded paced queue with pressure watermarks and bounded per-item retry                   | None (direct send)                       | None (router-managed)                    |
| **Delivery confirmation**           | Server event_id (sync)                                                                           | None (fire-and-forget)                                                                    | None (fire-and-forget)                   | Async state callback                     |
| **Uncertainty window**              | ~0 (server-side) to one sync cycle                                                               | Unbounded                                                                                 | Unbounded                                | Unbounded                                |
| **E2EE failure class**              | Megolm session loss, device verification                                                         | N/A                                                                                       | N/A (radio-level, not MEDRE-managed)     | N/A (identity-based signing)             |
| **ACK model**                       | HTTP response                                                                                    | LoRa hop-by-hop (unreliable)                                                              | Link-level (unreliable)                  | Reticulum transport-dependent            |

### 15.1 Route Policy Suppression (Cross-Transport)

Route policy suppression is a cross-transport failure classification. It occurs when the route-policy evaluator denies a delivery after route matching but before delivery side effects.

| Property       | Value                                                                                                                                                                                                                        |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Failure kind   | `policy_suppressed`                                                                                                                                                                                                          |
| Retryable      | No — permanent classification                                                                                                                                                                                                |
| Pipeline stage | Route policy (after route match, before delivery)                                                                                                                                                                            |
| Outcome        | `DeliveryOutcome(status="skipped")` plus `DeliveryReceipt(status="suppressed")` for stored routed events (Section 11.2.1)                                                                                                    |
| Error context  | `error` field carries the denial reason/message (e.g., `'text capability unsupported'`, `'loop detected'`). Route and target attribution belong in dedicated receipt fields: `route_id`, `target_adapter`, `target_channel`. |

## 16. Duplicate-Send Risk Classification

| Risk Level | Transport(s) | Rationale                                                                                                                                                      |
| ---------- | ------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Low        | LXMF         | Content-addressed message hashes naturally deduplicate. Session does not retry outbound sends automatically.                                                   |
| Low–Medium | Matrix       | Server-assigned event IDs. Deterministic tx_id for dedup within homeserver window. Duplicates possible under timeout/retry or across restarts/replay.          |
| Medium     | MeshCore     | Session retries transient failures up to 3 times. ACK may have been lost. Consumers MUST tolerate duplicates.                                                  |
| High       | Meshtastic   | Session retries transient failures up to 3 times. Radio ACKs unreliable. Firmware-level CSMA may independently retransmit. Consumers MUST tolerate duplicates. |

**General principle:** The runtime does not suppress duplicate sends. Retries after transient failures MAY produce duplicates if the first send succeeded but the response was lost. Radio operators expect duplicates. Bridge fan-out produces independent deliveries per target.

## 17. Route Startup and Reload Scope

### 17.1 Startup Validation

When the runtime loads route configuration:

1. Config route IDs MUST be unique, and expansion MUST produce unique runtime route IDs.
2. Every enabled route's `source_adapters` and `dest_adapters` references MUST resolve to an adapter ID in the assembled runtime configuration.
3. Both adapter sides MUST be non-empty and MUST NOT overlap within a single config route. The sole exception is a `typing_only` route, which carries no content authority (it matches no canonical events) and MAY overlap adapters only when its concrete source and destination channels differ.
4. `BridgePolicy.allowed_event_types` MAY be empty; empty compiles to an empty `RouteSource.event_kinds` tuple and therefore means "match any event kind". A non-empty tuple restricts source matching to those event kinds.
5. Every expanded runtime route MUST have at least one target.
6. `channel` and `destination` on the same `RouteTarget` MUST NOT both be set when `destination.kind` is `"channel"` or `"matrix_room"`.
7. Unknown route/policy keys are rejected at config load time; policy allowlists MUST be arrays of strings and bare strings are rejected.
8. Two enabled routes with `ownership="exclusive"` MUST NOT expand to overlapping source match domains. This validation runs before adapter-build degradation so transport availability cannot hide an invalid ownership claim.
9. Disabled routes are validated structurally but are not expanded, registered, matched, or considered for exclusive-overlap conflicts.

### 17.2 Runtime Reload Scope

MEDRE does **not** currently implement dynamic route/config reload. Route configuration is loaded and compiled during startup and remains fixed for the lifetime of that runtime instance. Changing route configuration requires a runtime restart. A future reload mechanism MUST preserve the same validation and atomicity authorities defined here before it can be advertised as supported behavior.

### 17.3 Route Registration and Match Order

Successful expanded routes are registered deterministically from configuration expansion. Registration order is not routing precedence. At match time, all matching enabled routes are sorted by `(priority, expanded route_id)` before delivery-plan construction. `validate_route_adapter_refs` and exclusive-overlap validation run before any route is registered.

### 17.4 Offline Route Plan

Route expansion is deterministic and computable offline. Given a parsed
route configuration alone, the full expanded route set — including the
per-context legs produced by `context_map`, the reverse legs produced by
bidirectional expansion, and the per-leg `origin_label` resolution —
MUST be reproducible without starting any adapter, importing any
transport SDK, or performing any network or hardware I/O.

The `medre routes plan` operator command is the offline rendering of this
expansion. Its properties:

- **Startup-equivalent ownership validation.** The plan applies the same
  environment overrides as runtime before expansion, then reports overlapping
  enabled exclusive expanded routes as blocking conflicts and exits with the
  configuration-error status. `medre routes validate` uses the same effective
  configuration. Both preflight paths use the same pure conflict detector as
  runtime startup and perform no adapter I/O.
- **Ownership visibility.** Each config route entry includes its `shared` /
  `exclusive` ownership value so the preflight output explains why overlap is
  permitted or rejected.
- **Per-leg effective origin label and provenance.** The plan shows the
  _effective_ `origin_label` for every expanded leg — the value the
  renderer would emit — and identifies its source within the §17.5.2
  precedence chain. Provenance categories: `per_entry` (a structured
  `context_map` entry label), `route` (route-level
  `source_origin_label` / `dest_origin_label`), `adapter` (the source
  adapter's `origin_label` applied as fallback at plan time, before an
  event-specific presentation snapshot is available), or `unset` (no label
  resolved at any level and the source adapter's `origin_label` is empty). An explicit empty
  string at the per-entry or route level is preserved as an
  `explicit_empty` suppression at that level. The configured fallback is
  therefore traceable before runtime; an event-specific snapshot may override it when no per-entry or route label
  is present.
- **Forward-only fan-in is shown as allowed.** When a `context_map`
  maps two or more source contexts to one `dest_context` and the route
  creates no reverse legs (§17.6), the plan renders the fan-in legs
  without error and annotates the decision.
- **Duplicate-context ambiguity is rejected at configuration load.** When
  two or more `context_map` entries share a `dest_context` while the
  route's directionality creates reverse legs (§17.6), `RouteConfig`
  construction fails with a `ConfigValidationError`; `medre routes plan`
  and `medre run` exit non-zero with that load error and no plan is
  rendered.

The plan is observational: it describes the shape the router will receive. It is not delivery evidence and does not influence runtime matching, capability decisions, or receipt semantics.

## 17.5 Relay Attribution Prefix

### 17.5.1 Purpose and Scope

Transport renderers MAY prepend a human-readable relay attribution prefix to
outbound message text. The prefix is derived from a template string
configured per adapter (e.g. Meshtastic, MeshCore, and LXMF `relay_prefix`)
or per target adapter (e.g. `relay_prefix` on `MatrixConfig`).

The prefix is **human-readable attribution only**. It does not constitute
delivery evidence and MUST NOT be interpreted as provenance by downstream
consumers. The authoritative source for machine-readable provenance is the
MEDRE metadata namespace (`medre.envelope` on Matrix, `fields[0xFD]` on
LXMF, `RenderingResult.metadata` on all transports).

### 17.5.2 origin_label

`origin_label` is the platform-neutral, operator-defined source label for
relay prefixes. It can be configured at three levels; a supplied event
presentation snapshot is an additional render-time source:

1. **Per-entry (context_map only)** — `source_origin_label` and
   `dest_origin_label` on a structured `context_map` entry. These
   override the route-level and adapter-level labels for the expanded legs
   of that one entry only. Both default to `nil` (unset, falls through).
   See §17.5.8 for the entry shape and full per-entry semantics.
2. **Route level** — `source_origin_label` and `dest_origin_label` on
   `RouteConfig`. These direction-aware labels override the adapter-level
   `origin_label` for deliveries on that route. `source_origin_label` applies
   to forward legs (source→dest); `dest_origin_label` applies to reverse legs
   (dest→source) after bidirectional expansion. Both default to `None`
   (unset).
3. **Adapter level** — `origin_label` on each adapter config (string, default
   `""`), set by the operator to a short human-readable name for the
   adapter's origin (e.g. `"East Mesh"`, `"HQ Matrix"`).

The precedence chain for `source_origin_label` on `RelayAttribution` is:

1. Per-entry label (`source_origin_label` or `dest_origin_label` on the
   matched `context_map` entry), when it is not `nil`.
2. Route-level label (`source_origin_label` or `dest_origin_label` after
   expansion) from the matched route, when it is not `None`.
3. `source_origin_label` from the supplied presentation snapshot, when not `None`.
4. Adapter config `origin_label` from the source-attribution registry.
5. Empty string (no fallback to native metadata).

An explicit empty string (`""`) at the per-entry, route, or snapshot level
suppresses fallback below that level for that leg; an absent or `nil`/`None`
label falls through to the next level. See §17.5.8 for the full per-entry
semantics, including the bool-before-string validation rule and the
structured-entry shape.

Properties:

- `origin_label` is NOT delivery evidence.
- `origin_label` is NOT a routing key.
- `origin_label` is NOT a native transport identity (it is not a node ID,
  MXID, pubkey prefix, or Reticulum hash).

The canonical field on `RelayAttribution` is `source_origin_label`. The
template alias is `{origin_label}`.

### 17.5.3 Label and Identity Distinctions

| Concept               | Template variable | Source                                                                        | Scope                                                           |
| --------------------- | ----------------- | ----------------------------------------------------------------------------- | --------------------------------------------------------------- |
| `origin_label`        | `{origin_label}`  | Resolved source label (per-entry > route > snapshot > adapter config > empty) | Platform-neutral operator label                                 |
| `source_sender_id`    | `{sender_id}`     | Native sender ID from source event metadata                                   | Per-transport native identity                                   |
| `source_sender_label` | `{sender}`        | Primary human-readable sender label                                           | Per-transport display name / long name                          |
| `route_id`            | `{route_id}`      | Matched route                                                                 | Route identification (may be empty if no route trace available) |

Operators SHOULD prefer `{origin_label}` in cross-platform prefix templates.
`origin_label` is the single MEDRE-generic label. For `context_map`
legs, precedence is per-entry label > route-level
`source_origin_label`/`dest_origin_label` (after direction expansion) >
presentation snapshot > adapter config `origin_label` > empty string.
General routes use the same chain without the per-entry level. Adapter-level `origin_label` is fallback
only.

### 17.5.4 Renderer Lookup

Renderers resolve `source_origin_label` through the precedence chain
described in §17.5.2. When the matched route carries a route-level label
(`source_origin_label` for forward legs, `dest_origin_label` for reverse
legs), that value is used directly. When the route has no direction-aware
label, the renderer uses the supplied presentation snapshot's
`source_origin_label`, including an explicit empty string. Only an absent
snapshot label falls back to the source adapter's `origin_label` config via
the runtime source-attribution registry. When no source provides a label, the
variable resolves to empty string. The event envelope remains authoritative
for source adapter, transport and channel identifiers.

The source-attribution registry maps adapter instance names to their
`origin_label` config value. It is constructed at assembly time and consulted
by all renderers.

For the Matrix outbound prefix specifically, `MatrixConfig.relay_prefix`
(string or null, default null) is the target-local prefix policy/template. The Matrix
renderer reads this field from its own config (target-local), not from the
source adapter's config. New configurations SHOULD use `MatrixConfig.relay_prefix`.

Omitted/null Matrix prefix configuration MUST select the composed origin-code
attribution (`"[{origin_code}] {sender}/{origin_label}: "`), omitting the
slash/origin segment when no origin label resolved and rendering the untagged
sender for the same transport and unknown origins. Omitted/null Meshtastic
prefix configuration MUST use the five-code-point sender label with the
origin-code tag (`"[{origin_code}] {sender5}/{origin_label}: "`); the same
transport and unknown origins retain generic short-name attribution. An
explicit empty string MUST disable the prefix, and a nonempty custom template
MUST override automatic presentation. The final radio prefix and body MUST share
the configured UTF-8 byte budget. Plain and HTML Matrix bodies MUST show
consistent attribution.

For Meshtastic, MeshCore, and LXMF outbound prefixes, the prefix template
lives on the respective target adapter config (Meshtastic, MeshCore, and
LXMF `relay_prefix`). Variables within those templates are resolved from the source event's `RelayAttribution`, which
includes `source_origin_label` resolved through the precedence chain above.

### 17.5.5 Shared Formatter and Variable Schema

The shared prefix formatter (`format_relay_prefix` in
`src/medre/core/rendering/attribution.py`) defines a single set of template
variables (canonical `source_*` fields, derived variables, and preferred aliases
`sender`, `sender_short`, `sender_id`, `sender_handle`, `platform`,
`route_id`, `channel`, `origin_label`). The derived variable `{origin_code}`
names the source transport and resolves to an empty string for unknown or absent
platforms. A custom template's literal brackets and separators remain in its
output when a value is empty. The Meshtastic Transport Profile §Relay
Attribution Prefix lists the available variables.

Renderers that use the composed default can call `format_default_relay_prefix`
with the resolved attribution and the canonical destination platform. The
formatter omits the origin tag for same-transport and unknown sources and
omits the slash and label when the resolved label is absent, blank, or
nonprintable. It selects a printable sender label or identifier and returns
an empty prefix if none resolves.
Compact sender mode uses five Unicode code points for a tagged sender and
prefers the short label for an untagged sender. The renderer selects this
operation for its omitted-prefix configuration and enforces its destination's
escaping and wire budget.

Formatting rules: `None`/missing values format as empty strings. Unknown
placeholders are left unchanged in the low-level formatter result and
recorded as errors; the formatter itself never raises exceptions. Adapter
configuration validation MUST reject unsupported placeholders before
delivery. Renderers MUST use `format_checked_relay_prefix` and fail closed
on formatting errors (including when called directly with an unvalidated config). Missing values are not errors.

**Truncation variables.** Each renderer declares which variables are
truncatable for its transport: a declared name additionally resolves
`{nameN}` placeholders to the first N Unicode code points of its value
(N ≥ 1; code points, never bytes). A transport profile lists any supported
truncatable labels. A numeric suffix on an undeclared variable is rejected. Invalid names in a renderer's truncatable
declaration are reported in the formatter's `formatting_error` without
raising.

The following placeholders are outside the current attribution surface and
are not supported and are rejected by configuration validation:

| Removed placeholder | Current behavior        |
| ------------------- | ----------------------- |
| `{meshnet_name}`    | Unsupported — rejected. |
| `{longname}`        | Unsupported — rejected. |
| `{shortname}`       | Unsupported — rejected. |
| `{shortname5}`      | Unsupported — rejected. |
| `{from_id}`         | Unsupported — rejected. |

Prefix templates using these names MUST be updated to the canonical variables
listed in the Meshtastic Transport
Profile §Relay Attribution Prefix (e.g. `{origin_label}`, `{sender}`,
`{sender_short}`, `{sender_id}`).

The shared attribution resolver applies route origin label, then supplied
presentation snapshot, then source adapter config precedence. An explicit
empty label is an override, not absence. Event envelope identifiers remain
authoritative; supplied sender labels are presentation claims.

Degraded relations use one core text policy: describe each unrepresented
relation in supplied tuple order before the authored body, which appears
once. Matrix's reply-context priority is specified in its transport profile
and uses an immutable presentation copy; the canonical tuple MUST remain
unchanged. Native renderers omit the relations they actually represent. A reaction
uses its explicit key and a whitespace-flattened target preview bounded to 40
Unicode code points plus an ellipsis when shortened; an unavailable preview
is described as `an earlier message`, never the reaction payload. Renderer
inputs contain already-authorized context; renderer helpers do not read storage
or confer quote authority. Byte limits apply to composed output, with the
transport deciding whether to truncate, segment, or reject. Renderers that
prepend attribution MUST leave at least one complete Unicode code point of
the prepared body or reject before dispatch. Prepare authored text, captions
and any relation fallback before applying the prefix. Empty prepared text
MUST NOT produce a prefix-only payload. The transport defines when an empty
text field is valid, for example when the destination carries media separately.

### 17.5.6 Relay-Prefix Metadata Keys

A renderer MUST emit these keys when it evaluates a nonempty custom or
automatically composed template for the result. A transport may evaluate
the template for diagnostics even when a native payload carries attribution
separately. Omit the keys when attribution is disabled or automatic
composition yields no template.

| Key                              | Type              | Description                                                         |
| -------------------------------- | ----------------- | ------------------------------------------------------------------- |
| `relay_prefix_template`          | `str`             | The explicit template or the automatically selected template.       |
| `relay_prefix_rendered`          | `str`             | The fully resolved prefix after variable substitution.              |
| `relay_prefix_variables_used`    | `tuple[str, ...]` | Variables that were resolved from event context.                    |
| `relay_prefix_missing_variables` | `tuple[str, ...]` | Variables whose source values were `None`, absent, or empty string. |
| `relay_prefix_unknown_variables` | `tuple[str, ...]` | Placeholders not recognized by the formatter.                       |
| `relay_prefix_formatting_error`  | `str \| None`     | Non-`None` when a formatting exception occurred.                    |

Transport-specific metadata keys (e.g. Meshtastic `channel_index`) are
optional additions that do not conflict with the normalized set above.

### 17.5.7 False Delivery Claims

No relay prefix, regardless of its content, constitutes a delivery claim.
Prefixes are prepended to message text for human readability only. The
metadata namespace remains the authoritative source for machine-readable
provenance and delivery evidence. Operators MUST NOT rely on prefix text for
routing decisions, delivery confirmation, or identity verification.

### 17.5.8 Projection Architecture and Core Boundary

The relay-prefix system has a structural boundary between the core rendering
pipeline and adapter-adjacent projection logic.

**Core rendering** operates exclusively on the generic `RelayAttribution`
struct with transport-agnostic fields (`source_sender_label`,
`source_sender_short_label`, `source_sender_id`, `source_sender_handle`,
`source_origin_label`, `source_platform`, `source_room_or_channel`,
`route_id`). The shared prefix formatter (`format_relay_prefix`) and all
core rendering code use only these generic fields. Core does not inspect
native identity keys from Matrix, Meshtastic, MeshCore, or LXMF.

**Core planning** (relation enrichment) also consumes only generic sender
metadata. The `RelationEnricher` populates `original_sender_displayname`
and `original_sender` from a `SenderProjectionFn` callback wired by the
runtime builder. This callback delegates to the adapter-local attribution
dispatch and returns a JSON-safe dict of generic `RelayAttribution`-shaped
fields. Core planning never reads transport-native identity keys such as
`native.matrix.sender_display_name`, `native.meshtastic.longname`,
`native.meshcore.contact_label`, or `native.lxmf.display_name`.
When no callback is wired, `original_sender` falls back only to the
generic `source_transport_id` field and `original_sender_displayname`
stays unset.

**Adapter-adjacent projection** maps transport-specific native metadata onto
the generic `RelayAttribution` fields. Each adapter owns its projection logic
within its adapter package. This is where Matrix MXID display names,
Meshtastic node info longname/shortname, MeshCore pubkey prefixes, and LXMF
identity hashes are mapped to the generic fields. Adding a new transport
requires implementing projection from that transport's native metadata to
the generic fields. Core renderers and the shared formatter need no changes.

**Per-entry labels for `context_map`.** A `context_map`
entry MAY carry its own origin labels in addition to the route-level
`source_origin_label` / `dest_origin_label`. Every entry is a structured
table with exactly one addressing field and up to two label fields:

| Field                 | Type            | Default | Notes                                                                                                                                             |
| --------------------- | --------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `dest_context`        | `string \| nil` | `nil`   | Opaque dest-side context. Exactly one of `dest_context` / `dest_destination`.                                                                     |
| `dest_destination`    | `table \| nil`  | `nil`   | Structured destination (§2.3). Exactly one of `dest_context` / `dest_destination`. Forward-only: requires route `directionality: source_to_dest`. |
| `source_origin_label` | `string \| nil` | `nil`   | Per-entry forward-leg label. `nil` inherits the route-level label.                                                                                |
| `dest_origin_label`   | `string \| nil` | `nil`   | Per-entry reverse-leg label. `nil` inherits the route-level label.                                                                                |

Structured entries accept only these four keys: `dest_context`,
`dest_destination`, `source_origin_label`, and `dest_origin_label`. Any
other keys MUST be rejected. A `source_origin_label` or
`dest_origin_label` value that is a boolean or otherwise not a string
MUST be rejected — the boolean check runs before the generic string
check, matching the route-level label validation in §17.5.2. Bare-string
entries are not an alternate representation and MUST be rejected. The
map key is the SOURCE-side opaque context; contexts are opaque strings
owned by their adapters, and generic config applies no
transport-specific syntax validation. An entry whose per-entry labels
are absent or `nil` resolves those labels through the route-level
precedence described below.

The per-leg `origin_label` precedence for a `context_map` route is:

1. Per-entry label (`source_origin_label` or `dest_origin_label` on the
   matched entry), when it is not `nil`.
2. Route-level label (`source_origin_label` or `dest_origin_label` on
   the `RouteConfig`), when it is not `nil`.
3. Source-adapter `origin_label` from the source-attribution registry.
4. Empty string.

An explicit empty string (`""`) set at the per-entry or route level
suppresses fallback for that leg: it is preserved verbatim onto
`RouteSource.origin_label` and short-circuits the registry lookup, so
the `{origin_label}` template variable resolves to empty. A `nil` or
absent label falls through to the next level.

Per-entry labels are scoped to `context_map` entries only.
Operators who need per-context labels within a single general route (one
not using `context_map`) SHOULD still use separate routes per
context, each with its own direction-aware label. If the
`context_map` shape is not expressive enough for a given targeting
pattern (for example, distinct fanout across multiple destinations),
operators SHOULD decompose the bridge into separate routes.

### 17.5.9 Generic Sender Identity Semantics

The four generic sender fields on `RelayAttribution` carry
transport-native sender identity from adapter projection into renderer
templates. Each adapter owns the native-to-generic mapping; core
rendering consumes only these generic fields.

| Field                       | Template alias    | Semantics                                                                                                                                                          |
| --------------------------- | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `source_sender_id`          | `{sender_id}`     | Stable native sender identifier. MAY be opaque (a hash or pubkey prefix). Always populated when the transport exposes any sender identifier.                       |
| `source_sender_label`       | `{sender}`        | Best human-readable sender label. MUST be `None` when only an opaque hash or pubkey is known and transport policy says hashes are not labels.                      |
| `source_sender_short_label` | `{sender_short}`  | Best compact human-readable label. MUST be `None` when no human-readable label is known, unless transport policy explicitly uses a compact native identifier form. |
| `source_sender_handle`      | `{sender_handle}` | Address or handle form when meaningful (e.g. a Matrix MXID). `None` for transports with no handle concept (Meshtastic, MeshCore, LXMF).                            |

**Opacity rule.** An opaque native identifier (LXMF `source_hash`,
MeshCore pubkey prefix) MUST NOT be projected into `source_sender_label`
or `source_sender_short_label`. Transports whose only native identity is
opaque leave both label fields `None` when no human-readable label is
captured. Operators who want the opaque identifier in a prefix use
`{sender_id}`. This keeps `{sender}` from rendering a truncated hash or
pubkey.

**Observational scope.** Identity enrichment is observational, not
delivery evidence. It is not authoritative storage state, it MAY be stale
relative to the source transport, and it is safe to omit entirely. Prefix
rendering remains correct when all identity labels are empty: the shared
formatter coalesces `None` to the empty string and never renders the
literal `"None"`. Identity labels MUST NOT be interpreted as proof of
delivery, receipt, or provenance; the MEDRE metadata namespace remains
the authoritative machine-readable provenance source.

Per-transport projection rules are normative in each transport profile:
[Matrix](transport-profiles/matrix.md),
[Meshtastic](transport-profiles/meshtastic.md),
[MeshCore](transport-profiles/meshcore.md), and
[LXMF](transport-profiles/lxmf.md).

### 17.5.10 Identity Enrichment Diagnostics and Privacy

Identity labels MAY appear in rendered message text and in
renderer-local metadata (`RenderingResult.metadata`, including the
normalized `relay_prefix_*` keys). Identity enrichment is observational
and MUST NOT be treated as delivery evidence or authoritative identity
verification.

Diagnostics and evidence MUST NOT expose adapter SDK objects. Each
adapter session keeps SDK object access inside its boundary and returns
only plain values (`str`, `int`, `bool`, `None`). JSON evidence remains
stable and safe; identity enrichment adds no SDK objects to evidence.

Secrets MUST NOT appear in diagnostics, evidence, or logs. This includes
access tokens, private keys, Reticulum identity files, Matrix
credentials, BLE pairing PINs, session blobs, and unredacted device
secrets. The policy is enforced by existing adapter patterns and is
restated here for clarity.

## 17.6 Duplicate dest_context Fan-In for `context_map`

A `context_map` MAY map two or more source contexts to the same
`dest_context`. Whether such duplicate `dest_context` values are accepted
depends on the legs the route expands, which are determined solely by the
route's `directionality`. The check runs at configuration validation time
and fails with a `ConfigValidationError` carrying the `routes.<id>`
section path — no adapter platform assignment is involved in the
decision.

### 17.6.1 Why directionality decides

Duplicate `dest_context` values are safe for forward-only fan-in: when an
inbound source event arrives, the source context (the map key)
unambiguously identifies which `context_map` entry produced the leg, so
multiple source contexts can deliver into one shared dest context without
ambiguity. Each such leg carries its own per-entry `source_origin_label`
(§17.5.8) so the relay prefix can distinguish the sources in the shared
dest context.

Duplicate `dest_context` values are ambiguous for any route that also
creates reverse legs: a dest-side event arriving from the shared context
would match two or more expanded reverse legs that target different
source contexts, with no signal in the event to pick one. Such
configurations MUST be rejected. Entries carrying a structured
`dest_destination` are excluded from this `dest_context` ambiguity check and
expand forward legs only. Multiple source contexts MAY intentionally address
the same structured destination entity.

### 17.6.2 Directionality decision matrix

`create_fwd` / `create_rev` are derived from `RouteDirectionality`.
Reverse legs exist when `create_rev`.

| Declared directionality | Reverse legs created? | Duplicate `dest_context` values |
| ----------------------- | --------------------- | ------------------------------- |
| `source_to_dest`        | No                    | Allowed (forward-only fan-in)   |
| `dest_to_source`        | Yes                   | Rejected                        |
| `bidirectional`         | Yes                   | Rejected                        |

A map with no duplicate `dest_context` values is always accepted
regardless of directionality — the ambiguity cannot arise.

### 17.6.3 Operator guidance

For one-way aggregation (for example, two source contexts relaying into a
single dest context), use `directionality: source_to_dest` with the
shared-context side declared as the dest side, and give each entry a
distinct `source_origin_label`. For any topology that also routes in the
reverse direction, each `context_map` entry MUST use a distinct
`dest_context`. Operators who need both fan-in and reverse bridging for
the same pairs SHOULD split the entries into separate routes, each with
its own dedicated dest context.

### 17.7 Offline Route Explanations

`medre routes explain` projects hypothetical source adapter, context, event kind,
and optional sender ID through the production route compiler and source matcher.
When enough inputs are present, it also calls the core allowlist evaluator for
each matched destination. A missing sender required by policy remains unknown,
not implicitly permitted. Unknown event kinds remain subject to capability
suppression; source matching does not override that boundary.

The output's `offline_source_matching_only` scope means no adapter was started
and destination capabilities, readiness, native permissions, duplicate suppression,
and actual transport acceptance were not established. This diagnostic cannot be
used as delivery evidence or as an authority to replay messages.

### 17.8 Startup and delivery log semantics

A startup summary with failed adapter attempts and zero successful starts
MUST report startup failure and MUST NOT label the runtime ready.

An informational handoff log MUST distinguish a deferred adapter queue from
synchronous adapter acceptance. `Delivery queued` indicates a deferred
handoff; `Handoff accepted` indicates synchronous acceptance. Both report the
adapter's confirmation level without asserting remote receipt. Structured log
extras MUST retain the full plan identifier, event identifier, adapter
identifier, attempt number, and handoff disposition for correlation.

## 18. Non-Goals

This specification explicitly does **not** provide:

- **Exactly-once delivery.** No transport provides exactly-once semantics, and MEDRE does not synthesize them. Duplicates are a transport-level reality that consumers MUST tolerate.

- **RF end-to-end confirmation.** Meshtastic and MeshCore do not provide
  recipient-level proof for text delivery. Their successful receipts remain at
  `local_queue` or `local_transport` evidence strength.

- **Synthetic universal ACKs.** ACK semantics differ fundamentally across
  transports. MEDRE normalizes only the _strength of evidence_ into
  `confirmation_level`; it does not synthesize an ACK or promote local acceptance
  into remote/end-to-end confirmation.

- **Universal end-to-end delivery confirmation.** Matrix homeserver acceptance,
  XMPP local transport writes, Chatmail SMTP acceptance and SimpleX local queue
  admission have distinct ceilings. LXMF destination delivery observations retain
  their own correlated scope. None establishes universal recipient or read
  confirmation across a bridge.

- **Distributed loop prevention.** Loop prevention operates within a single MEDRE process only. No shared state exists between instances.

- **Transport-level ordering guarantees across adapters.** Events from different adapters are ordered by timestamp at best, and timestamps are not reliable clocks on constrained devices.

- **Per-user or per-identity route ownership.** Routes are operator-owned configuration that apply globally to all matching events.

- **E2EE at the pipeline level.** Encryption is an adapter-internal concern, not a pipeline concern. MEDRE sends and receives plaintext payloads; the transport encrypts them.

- **Universal attachment delivery.** Durable attachment relay is opt-in and
  capability-gated. Unsupported targets retain configured fallback/refusal
  behavior; source media support does not confer destination media support.

- **Cross-transport deduplication.** Native message IDs have different scopes and stability across transports. Code that compares native IDs across adapters is incorrect.
