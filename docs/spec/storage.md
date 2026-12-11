# Storage Specification

> **Classification:** Normative
> **Authority:** Authoritative specification for the MEDRE storage layer: SQLite schema, StorageBackend protocol, path resolution, durability guarantees, and replay receipt storage semantics.
> **Audience:** Runtime builders, adapter authors, operators.

## Conformance

The key words **MUST**, **MUST NOT**, **REQUIRED**, **SHALL**, **SHALL NOT**, **SHOULD**, **SHOULD NOT**, **RECOMMENDED**, **MAY**, and **OPTIONAL** in this document are to be interpreted as described in RFC 2119.

## 1. Scope

This document specifies the MEDRE storage layer. The current SQLite backend persists
`canonical_events`, `event_relations`, the rebuildable `conversation_membership`
projection and its `conversation_projection_state`, `native_message_refs`,
`delivery_receipts`, `delivery_outbox`, `delivery_handoff_settlements`,
`radio_attempt_progress`,
`event_body_identity`, `event_content_access_policies`,
`event_content_access_grants`, `durable_ingress_work`, `adapter_checkpoints`, the durable-attachment
`attachment_blobs` and `event_attachment_associations` tables, a schema-reserved
`plugin_state` table,
and schema metadata.

The immutable `event_body_identity` row is admitted atomically with each new
canonical event, recording version and explicit body presence only. It is not a
read authorization or retention/expiry policy; see
[content admission identity](content-admission-identity.md).

The following tables are **planned — not implemented**:

| Planned Table          | One-line Purpose                                                                                                                 |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `actors`               | Persist canonical actor identity (cross-transport reconciliation target) — see [identity-addressing.md](identity-addressing.md). |
| `native_identities`    | Persist adapter-local identity records (MXID, node number, pubkey, destination hash).                                            |
| `actor_identity_links` | Persist links between canonical actors and their native identities.                                                              |
| `actor_permissions`    | Persist per-actor capability grants for downstream authorization checks.                                                         |
| `native_archive`       | Optional per-adapter raw-data archive (compressed BLOB) for post-hoc inspection — never embedded in events.                      |

Do not assume any of the planned tables exist at runtime. Their DDL shapes
are documented for planning only. `plugin_state` **does exist** as a reserved
SQLite table, but no plugin execution or permission-grant system is implemented.

The initial and current backend is SQLite. The `StorageBackend` protocol (Section 3) abstracts over implementation so that future backends (PostgreSQL, NATS JetStream, Redis Streams, Kafka) MAY be substituted without changing callers.

## 2. Path Resolution

### 2.1 XDG Mode (Default)

When `MEDRE_HOME` is not set, the runtime **MUST** follow the XDG Base Directory Specification. Each category resolves independently:

| Category | Default Path            | XDG Override              |
| -------- | ----------------------- | ------------------------- |
| Config   | `~/.config/medre/`      | `$XDG_CONFIG_HOME/medre/` |
| State    | `~/.local/state/medre/` | `$XDG_STATE_HOME/medre/`  |
| Data     | `~/.local/share/medre/` | `$XDG_DATA_HOME/medre/`   |
| Cache    | `~/.cache/medre/`       | `$XDG_CACHE_HOME/medre/`  |

### 2.2 MEDRE_HOME Mode

When the `MEDRE_HOME` environment variable is set to a non-empty value, all categories **MUST** resolve under that single root:

| Category | Path                      |
| -------- | ------------------------- |
| Config   | `$MEDRE_HOME/config.yaml` |
| State    | `$MEDRE_HOME/state/`      |
| Data     | `$MEDRE_HOME/data/`       |
| Cache    | `$MEDRE_HOME/cache/`      |
| Logs     | `$MEDRE_HOME/logs/`       |

This mode is intended for container, Docker, Kubernetes, and portable deployments.

### 2.3 Database Location

The SQLite database file **MUST** reside at `{state}/medre.sqlite`. When `StorageConfig.path` is `None`, the runtime resolves the database path from `MedrePaths.database_path`. When `StorageConfig.path` is set explicitly, the provided path **MUST** be used unchanged.

There **MUST NOT** be per-adapter **MEDRE-owned** storage databases.
Canonical events, outbox work, receipts, native references, checkpoints, and
replay state **MUST** reside in the single configured `StorageBackend`. This
does not forbid transport SDKs from persisting their own opaque profiles,
crypto sessions, or native caches in adapter-private state directories. Those
SDK stores **MUST NOT** act as alternative MEDRE canonical storage backends.

### 2.4 Path Resolution is No-I/O

Path resolution is a pure computation. No filesystem I/O **SHALL** occur during config loading or path resolution. Directories are created only at runtime startup.

### 2.5 Per-Adapter State Directories

Every adapter receives a state root at `{state}/adapters/{adapter_id}/`.
Transport-specific subdirectories follow the pattern
`{state}/adapters/{adapter_id}/{transport}/`. These directories hold
transport-owned state (e.g., Matrix E2EE crypto sessions and LXMF identities). If an SDK requires a private SQLite database,
it **MAY** create one here for native protocol state only; it **MUST NOT**
store MEDRE canonical events, outbox state, or delivery receipts. SDK-owned
state has its own backup, lifecycle, and migration semantics.

### 2.6 Summary

```text
{state}/medre.sqlite                                   — Global database (single backend)
{log_dir}/                                             — Reserved log directory; output goes to stdout
{state}/adapters/{adapter_id}/                         — Per-adapter state root
{state}/adapters/{adapter_id}/matrix/store/            — Matrix E2EE crypto store
{state}/adapters/{adapter_id}/meshtastic/              — Meshtastic state
{state}/adapters/{adapter_id}/meshcore/                — MeshCore state
{state}/adapters/{adapter_id}/lxmf/                    — LXMF state
```

In XDG mode, `{log_dir}` resolves to `{state}/logs`. In MEDRE_HOME mode, `{log_dir}` resolves to `$MEDRE_HOME/logs`.

## 3. StorageBackend Protocol

Every storage implementation **MUST** satisfy this interface:

```python
class StorageBackend(Protocol):
    """Protocol defining the interface all storage backends MUST implement.

    Guarantees: events are append-only, delivery receipts are append-only,
    native refs are idempotent, relations are queryable by event_id, and
    query results are ordered by timestamp ascending.
    """

    # -- Event CRUD --------------------------------------------------------

    async def append(self, event: CanonicalEvent) -> None:
        """Persist a canonical event together with its inline relations.

        MUST be atomic.  Raises DuplicateEventError if event_id already
        exists.
        """
        ...

    async def get(self, event_id: str) -> CanonicalEvent | None:
        """Retrieve metadata identity without body, excerpts or opaque fields.

        MUST reconstruct the in-memory relations list from event_relations.
        Returns None if not found.
        """
        ...

    async def list_event_ids_page(
        self, *, after_event_id: str | None, limit: int,
    ) -> list[str]:
        """Return a bounded lexicographic page of canonical event IDs."""
        ...

    async def query(self, filter: EventFilter) -> AsyncIterator[CanonicalEvent]:
        """Yield events matching filter, ordered by timestamp ascending.

        Ordering is ORDER BY timestamp ASC only.  There is no secondary
        sort on event_id.
        """
        ...

    # -- Durable ingress -----------------------------------------------------

    async def admit_ingress(
        self, event: CanonicalEvent, inbound_ref: NativeMessageRef | None,
        provenance: IngressProvenance, *, suppress_routing: bool = False,
    ) -> AdmissionResult:
        """Atomically persist canonical event, native ref, and work marker."""
        ...

    async def claim_ingress_work(
        self, *, worker_id: str, limit: int = 25, lease_seconds: float = 30.0,
    ) -> list[IngressWorkItem]:
        """Claim pending or expired-lease durable ingress work."""
        ...

    async def complete_ingress_work(
        self, event_id: str, *, worker_id: str,
    ) -> bool:
        """Mark owned durable ingress work complete."""
        ...

    async def release_ingress_work(
        self, event_id: str, *, worker_id: str, error: str,
    ) -> bool:
        """Release failed durable ingress work for retry."""
        ...

    async def fail_ingress_work(
        self, event_id: str, *, worker_id: str, error: str,
    ) -> bool:
        """Mark owned durable ingress work terminally failed."""
        ...

    async def renew_ingress_work_lease(
        self, event_id: str, *, worker_id: str, lease_seconds: float,
    ) -> bool:
        """Renew an owned processing lease."""
        ...

    async def count_ingress_work_by_status(self) -> dict[str, int]:
        """Return ingress-work counts grouped by status."""
        ...

    async def put_adapter_checkpoint(
        self, adapter_id: str, stream: str, cursor: str,
        *, metadata_json: str = "{}",
    ) -> None:
        """Persist an application-owned transport cursor."""
        ...

    async def get_adapter_checkpoint(
        self, adapter_id: str, stream: str,
    ) -> AdapterCheckpoint | None:
        """Return the last committed transport cursor."""
        ...

    # -- Native ref correlation ---------------------------------------------

    async def store_native_ref(self, ref: NativeMessageRef) -> None:
        """Persist a native-to-canonical message mapping.

        MUST be idempotent: storing the same (adapter, native_channel_id,
        native_message_id) tuple twice MUST NOT create duplicate rows.
        """
        ...

    async def resolve_native_ref(
        self, adapter: str, native_channel_id: str | None, native_message_id: str
    ) -> str | None:
        """Look up the canonical event ID for a native message reference.

        Returns None if no mapping exists.
        """
        ...

    # -- Relations ----------------------------------------------------------

    async def store_relation(self, event_id: str, relation: EventRelation) -> None:
        """Persist a single relation for an existing event."""
        ...

    async def list_relations(self, event_id: str) -> list[EventRelation]:
        """Return all relations belonging to event_id."""
        ...

    async def list_relation_sources(self, target_event_id: str) -> list[str]:
        """Return unique source event IDs whose relations target event_id."""
        ...

    # -- Receipts -----------------------------------------------------------

    async def append_receipt(self, receipt: DeliveryReceipt) -> None:
        """Append a delivery receipt record.  MUST NOT update existing rows."""
        ...

    async def finalize_deferred_handoff(
        self, command: DeferredHandoffFinalization,
    ) -> bool:
        """Atomically finalize one deferred delivery attempt.

        The command carries the optional outbound native ref and immutable sent
        receipt; identity, outbox_id, and attempt generation are derived from
        the receipt rather than repeated as mutable scalars. When present, the
        native ref MUST agree with that receipt on event, adapter, and adapter
        message ID; its native channel is transport evidence and need not equal
        route-level target_channel. The exact full-identity outbox transition to
        sent MUST commit in one transaction. If the guard no longer matches,
        return False and commit none of those writes.
        """
        ...

    async def delivery_status(
        self, identity: DeliveryIdentity,
    ) -> DeliveryReceipt | None:
        """Return current authority for one complete delivery identity.

        Outbox-backed delivery uses the outbox row's committed receipt_id;
        rejected late receipts remain historical. Outbox-less delivery uses
        durable append order. The typed identity carries event, plan, adapter,
        and normalized channel scope as one indivisible lifecycle key.
        """
        ...

    async def list_receipts_for_delivery(
        self, identity: DeliveryIdentity,
    ) -> list[DeliveryReceipt]:
        """Return one complete delivery identity's receipts in attempt order.

        The full event/plan/adapter/channel identity is required so historical
        reads cannot merge sibling channels or unrelated canonical events.
        """
        ...

    async def list_receipts_for_outbox(
        self, outbox_id: str,
    ) -> list[DeliveryReceipt]:
        """Return immutable receipt history for one exact outbox ID.

        This read intentionally does not pre-filter event/plan/adapter/channel
        fields so provenance validation can observe contradictory evidence.
        """
        ...

    async def list_receipts_by_replay_run(
        self, run_id: str
    ) -> list[DeliveryReceipt]:
        """Return all receipts produced by a specific replay run, ordered by
        sequence ascending.  Returns empty list if no receipts match."""
        ...

    async def list_receipts_for_event(
        self, event_id: str
    ) -> list[DeliveryReceipt]:
        """Return all delivery receipts for a specific event, ordered by
        sequence ascending."""
        ...

    # -- Lifecycle ----------------------------------------------------------

    async def initialize(self) -> None:
        """Prepare the backend for use (open connections, create schema).

        MUST enable WAL mode.  MUST validate schema version, column
        shape, and structural constraints (see Section 10).  Schema and
        index DDL each execute as a single transaction, so a failed or
        interrupted initialize leaves no partial schema.
        Cancellation MUST retain ownership of an in-flight connection opener
        until it settles, close any returned handle and its executor, and then
        propagate cancellation. The same rule applies to open_readonly().
        """
        ...

    async def close(self) -> None:
        """Release all resources held by the backend."""
        ...

    # -- Retry --------------------------------------------------------------

    async def list_due_retry_receipts(
        self, now: datetime, limit: int = 50, max_attempts: int = 3
    ) -> list[Any]:
        """Return transient-failure receipts whose next_retry_at <= now.

        Ordered by next_retry_at ASC, sequence ASC, limited to limit.
        Excludes receipts that have reached max_attempts or are
        dead_lettered.  Returned receipts carry retry policy metadata.
        """
        ...

    async def count_pending_retry(self, now: datetime, max_attempts: int = 3) -> int:
        """Count transient-failure receipts due for retry."""
        ...

    # -- Outbox -------------------------------------------------------------

    async def create_outbox_item(
        self,
        item: DeliveryOutboxItem,
        *,
        allocate_new_generation: bool = False,
        dispatch_snapshot: OutboxDispatchSnapshotWrite | None = None,
    ) -> DeliveryOutboxItem:
        """Create an outbox item. Idempotent create preserves existing work;
        replay can request atomic fresh-generation allocation (Section 9.3).
        The frozen dispatch snapshot joins the creation transaction."""
        ...

    async def get_outbox_item(self, outbox_id: str) -> DeliveryOutboxItem | None:
        """Retrieve an outbox item by ID."""
        ...

    async def get_outbox_dispatch_context(
        self,
        outbox_id: str,
        *,
        event_id: str,
        delivery_plan_id: str,
        target_adapter: str,
        target_channel: str | None,
    ) -> OutboxDispatchSnapshot | None:
        """Read the frozen dispatch context under the exact outbox identity.

        Fail closed on a malformed or unknown-version snapshot."""
        ...

    async def list_outbox_items(
        self, status: str | None = None, limit: int = 100
    ) -> list[DeliveryOutboxItem]:
        """List outbox items, optionally filtered by status."""
        ...

    async def list_outbox_items_for_event(
        self, event_id: str,
    ) -> list[DeliveryOutboxItem]:
        """Return all outbox items for a specific event.

        Ordered by created_at ASC, outbox_id ASC for deterministic
        output.  Read-only — does not mutate storage."""
        ...

    async def claim_due_outbox_items(
        self, now: datetime, worker_id: str, limit: int = 50
    ) -> list[DeliveryOutboxItem]:
        """Claim due outbox items for processing.  Items with pending,
        retry_wait, or missing/expired in_progress lease status are eligible
        only when no sibling row for the same delivery identity represents
        the same or a newer effective attempt generation.  Queued rows are
        never claimed: a queued receipt records only adapter-local queue
        acceptance, so the row rests in the durable confirmation-pending
        disposition."""
        ...

    async def reserve_outbox_attempt(
        self, outbox_id: str, worker_id: str, from_attempt: int,
    ) -> int | None:
        """Reserve the next attempt on a row still owned by worker_id."""
        ...

    async def mark_outbox_sent(
        self, outbox_id: str, receipt_id: str | None = None,
        attempt_number: int | None = None,
        expected_worker_id: str | None = None,
    ) -> bool:
        """Mark an outbox item as sent when all guards still match."""
        ...

    async def mark_outbox_queued(
        self, outbox_id: str, receipt_id: str | None = None,
        attempt_number: int | None = None,
        expected_worker_id: str | None = None,
    ) -> bool:
        """Mark an outbox item as queued when all guards still match."""
        ...

    async def mark_outbox_retry_wait(
        self, outbox_id: str, next_attempt_at: str,
        receipt_id: str | None = None, failure_kind: str | None = None,
        failure_kind_detail: str | None = None,
        error_summary: str | None = None, attempt_number: int | None = None,
        expected_worker_id: str | None = None,
    ) -> bool:
        """Schedule retry_wait when all attempt/owner guards still match."""
        ...

    async def mark_outbox_dead_lettered(
        self, outbox_id: str, receipt_id: str | None = None,
        failure_kind: str | None = None,
        failure_kind_detail: str | None = None,
        error_summary: str | None = None, attempt_number: int | None = None,
        expected_worker_id: str | None = None,
    ) -> bool:
        """Mark dead-lettered when all attempt/owner guards still match."""
        ...

    async def mark_outbox_cancelled(
        self, outbox_id: str, error_summary: str | None = None,
    ) -> bool:
        """Mark an outbox item cancelled from any non-terminal state."""
        ...

    async def mark_outbox_abandoned(
        self, outbox_id: str, error_summary: str | None = None,
        receipt_id: str | None = None,
        expected_worker_id: str | None = None,
    ) -> bool:
        """Mark abandoned when the optional owner guard still matches."""
        ...

    async def renew_outbox_lease(
        self, outbox_id: str, worker_id: str, lease_until: str,
    ) -> bool:
        """Extend a lease only while worker_id still owns in_progress."""
        ...

    async def release_outbox_claim(
        self, outbox_id: str, worker_id: str, *, release_status: str = "pending"
    ) -> None:
        """Release only an owned in_progress row with no active reservation."""
        ...

    async def count_outbox_by_status(self) -> dict[str, int]:
        """Return counts of outbox items grouped by status."""
        ...
```

## 4. SQLite Schema

### 4.1 canonical_events

```sql
CREATE TABLE canonical_events (
    event_id TEXT PRIMARY KEY,
    event_kind TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    timestamp TEXT NOT NULL,            -- ISO 8601, set by application code
    source_adapter TEXT NOT NULL,
    source_transport_id TEXT NOT NULL,  -- Native actor/source identity
    source_channel_id TEXT,             -- Native channel/room/topic
    parent_event_id TEXT,
    lineage TEXT NOT NULL DEFAULT '[]', -- JSON array of event IDs
    payload TEXT NOT NULL DEFAULT '{}', -- JSON
    metadata TEXT NOT NULL DEFAULT '{}',-- JSON (serialised EventMetadata)
    depth INTEGER NOT NULL DEFAULT 0,
    trace_id TEXT,
    root_event_id TEXT,                     -- Root event in relation chain
    conversation_id TEXT,                   -- Conversation identifier
    source_native_adapter TEXT,         -- Source NativeRef.adapter
    source_native_channel_id TEXT,      -- Source NativeRef.native_channel_id
    source_native_message_id TEXT,      -- Source NativeRef.native_message_id
    source_native_thread_id TEXT,       -- Source NativeRef.native_thread_id
    created_at TEXT NOT NULL            -- Set by application code
);
```

**Indexes:**

| Index                  | Columns                 | Purpose                      |
| ---------------------- | ----------------------- | ---------------------------- |
| `idx_events_timestamp` | `(timestamp, event_id)` | ORDER BY timestamp ascending |

`source_transport_id` identifies the native actor (who produced the event), not the native message. `source_channel_id` is the native channel/room/topic where the event originated; `NULL` if the transport has no channel concept.

The `source_native_*` columns persist the optional `CanonicalEvent.source_native_ref` for inbound events as split nullable fields. All four fields are `NULL` for outbound events or events created internally.

`relations` on the in-memory `CanonicalEvent` are not stored in `payload` or `metadata`. They are reconstructed at load time from `event_relations`.

The `metadata` column persists only the opaque `EventMetadata` namespaces
(`transport`, `radio`, `telemetry`, `native`, `custom`); absent namespaces
and the empty `custom` mapping are omitted, so an event without opaque
metadata serializes to `{}`. The bounded `routing` namespace is separated at
write time into `event_routing_facts` (Section 4.1.1) and never persists
inline for a newly admitted event. Rows admitted before the separation keep
their stored metadata bytes, including any inline routing value, and are
never transformed. Production reads compose the routing namespace from the
typed facts row when it exists, otherwise from the row's own inline value.

**Append-only guarantee:** Rows in `canonical_events` **MUST NOT** be updated or deleted.

### 4.1.1 event_routing_facts

```sql
CREATE TABLE IF NOT EXISTS event_routing_facts (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    matched_routes TEXT NOT NULL CHECK (json_valid(matched_routes) AND json_type(matched_routes) = 'array'),
    fanout_group TEXT,
    route_trace TEXT NOT NULL CHECK (json_valid(route_trace) AND json_type(route_trace) = 'array' AND json_array_length(route_trace) <= 16),
    recorded_at TEXT NOT NULL
);
```

`event_routing_facts` is the typed, write-once admission surface for the
bounded routing facts (`matched_routes`, `fanout_group`, and the
`route_trace` bounded to at most 16 entries). One row exists exactly when
the admitted event's metadata carried the routing namespace; absence of a
row is the standing fact that no routing decision was accepted at admission.
The row is written in the same admission transaction as the canonical event
row (both the ingress admission path and the append path) and is never
rewritten: duplicate admissions never execute their ops, so the originally
accepted decision survives unchanged.

Every column is classified `immutable_identity` (see
[storage-column-classification.md](storage-column-classification.md)); the
table holds no content-potential column, adds no content inventory surface,
and contributes no collection blocker. It is not a read grant: routing
values are served to consumers through the composed event projections
(`get_metadata`, `query_metadata`, and the authorized owner reads), which
coalesce the typed row with any inline routing value of preexisting rows.

### 4.2 event_relations

```sql
CREATE TABLE event_relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    relation_type TEXT NOT NULL,
    target_event_id TEXT,
    target_native_adapter TEXT,
    target_native_channel_id TEXT,
    target_native_message_id TEXT,
    target_native_thread_id TEXT,
    key TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
```

**Indexes:**

| Index                             | Columns                                                                       | Purpose                                                     |
| --------------------------------- | ----------------------------------------------------------------------------- | ----------------------------------------------------------- |
| `idx_relations_event_id`          | `(event_id, id)`                                                              | `list_relations(event_id)` with deterministic row ordering  |
| `idx_relations_target_event_id`   | `(target_event_id)`                                                           | Reverse lookup for `list_relation_sources(target_event_id)` |
| `idx_relations_target_native_ref` | `(target_native_adapter, target_native_channel_id, target_native_message_id)` | Reverse repair when a native target mapping arrives         |

The `target_native_*` split columns store the `NativeRef` fields when the canonical event ID for the relation target is not yet known. When a relation is unresolved, `target_event_id` is `NULL` and the four `target_native_*` columns carry the native reference. The relation resolution stage resolves these by calling `resolve_native_ref`.

The canonical relation row is historical evidence and **MUST NOT** be rewritten when a
late native target becomes resolvable. Current relation resolution for delivery happens
on an in-memory event copy, while current ancestry is stored separately in the derived
projection below.

The optional human-readable `fallback_text` is stored only in
`event_relation_excerpts(relation_id, excerpt)`, not in the immutable
relation identity row. An absent excerpt is distinct from an empty excerpt.
Body and `text` string fields are stored in `event_body_content` and excluded
from `canonical_events.payload`; `event_body_identity.present_at_admission`
records immutable presence. Mandatory `event_content_dependencies` rows are
inserted in the same transaction as ingress admission or target outbox staging.
See [content runtime authority](content-runtime-authority.md) for the
metadata-only inspection, explicit owner-held reads, and sensitive recovery
surfaces.

### 4.2.1 conversation_membership

```sql
CREATE TABLE conversation_membership (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    root_event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    conversation_id TEXT NOT NULL,
    resolved_target_event_id TEXT REFERENCES canonical_events(event_id),
    relation_type TEXT,
    depth INTEGER NOT NULL,
    resolution_state TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (depth >= 0),
    CHECK (conversation_id = root_event_id),
    CHECK (resolution_state IN ('root', 'resolved', 'unresolved', 'cycle'))
);
```

`conversation_membership` is **derived current state**, not ingress evidence. Its rows
MAY be updated idempotently by `ConversationProjectionService` whenever immutable
relation/native-reference facts make a different ancestry resolvable. Canonical event
rows and relation rows remain unchanged.

The four resolution states are:

- `root`: the event has no conversational dependency and self-roots.
- `unresolved`: the selected ancestry still depends on a target that is not currently
  resolvable. The row may self-root or point through already-resolved ancestors to the
  unresolved boundary.
- `resolved`: the event has a currently resolvable parent chain.
- `cycle`: the event itself belongs to a cycle in the selected-parent graph. All cycle
  members use the lexicographically smallest cycle event ID as the deterministic root
  and have projection depth `0`.

For non-cycle descendants, `depth` is the number of selected parent edges to the
projected root/cycle boundary. `conversation_id` currently **MUST** equal
`root_event_id`.

This table is required by schema version `1`. An
older version-1 database that lacks this table is an unsupported catalog and
**MUST** be rejected; MEDRE does not migrate or synthesize compatibility rows.

### 4.2.2 conversation_projection_state

```sql
CREATE TABLE conversation_projection_state (
    singleton_id INTEGER PRIMARY KEY,
    projection_revision INTEGER NOT NULL,
    status TEXT NOT NULL,
    last_event_id TEXT,
    updated_at TEXT NOT NULL,
    CHECK (singleton_id = 1),
    CHECK (projection_revision >= 1),
    CHECK (status IN ('clean', 'dirty', 'rebuilding')),
    CHECK (status = 'rebuilding' OR last_event_id IS NULL)
);
```

This singleton row is mutable operational state, not event evidence. `clean` means an
orderly shutdown completed with the current projection revision; the next startup MAY
skip the full rebuild after changing the marker to `dirty`. `dirty` means a runtime
session was active or did not shut down cleanly, so the next startup MUST rebuild.
`rebuilding` records the last completed event-ID page. An interrupted rebuild of the
current projection revision resumes after that cursor; every scanned event is still
recomputed from immutable evidence rather than trusting partial derived rows. A
projection-revision change discards the cursor and forces a full rebuild. The database
schema version remains `1`.

### 4.3 native_message_refs

```sql
CREATE TABLE native_message_refs (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    adapter TEXT NOT NULL,
    native_channel_id TEXT,
    native_message_id TEXT NOT NULL,
    native_thread_id TEXT,
    native_relation_id TEXT,
    direction TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE(adapter, native_channel_id, native_message_id)
);
```

**Indexes:**

| Index                     | Columns                                           | Purpose                                                                   |
| ------------------------- | ------------------------------------------------- | ------------------------------------------------------------------------- |
| `idx_nrefs_event_created` | `(event_id, created_at)`                          | Reverse lookup from canonical event to native refs, ordered by created_at |
| _(autoindex)_             | `(adapter, native_channel_id, native_message_id)` | SQLite autoindex from UNIQUE constraint                                   |

The `UNIQUE(adapter, native_channel_id, native_message_id)` constraint is the foundation of idempotent correlation. Two calls to `store_native_ref` with the same adapter, channel, and message ID **MUST NOT** create duplicate rows.

**NULL-channel idempotency:** SQLite treats each `NULL` as distinct for `UNIQUE` constraints. When `native_channel_id` is `NULL`, implementations **MUST** perform an explicit resolve-before-insert check: query for an existing row with the same `(adapter, NULL, native_message_id)` before inserting. If a match is found, the insert **MUST** be skipped.

Transport-specific examples:

| Transport  | native_channel_id                 | native_message_id                 |
| ---------- | --------------------------------- | --------------------------------- |
| Matrix     | Room ID (e.g., `!abc:server.org`) | Matrix event ID (e.g., `$abc123`) |
| Meshtastic | Channel index                     | Packet ID                         |
| MeshCore   | Channel slot index                | MeshCore message reference        |
| LXMF       | `NULL`                            | LXMF message ID                   |

### 4.4 delivery_receipts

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
    failure_kind TEXT,
    capability_level TEXT,
    capability_field TEXT,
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
    outbox_id TEXT,
    confirmation_level TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT NOT NULL,
    CHECK (attempt_number >= 1),
    CHECK (receipt_kind IN ('attempt', 'lifecycle')),
    CHECK ((receipt_kind = 'attempt' AND status IN ('queued', 'sent', 'failed')) OR (receipt_kind = 'lifecycle' AND status IN ('dead_lettered', 'cancelled', 'abandoned', 'suppressed'))),
    CHECK (capability_level IS NULL OR capability_level IN ('native', 'fallback', 'unsupported')),
    CHECK (delivery_strategy IS NULL OR delivery_strategy IN ('direct', 'fallback_text', 'skip', 'propagated', 'opportunistic', 'paper')),
    CHECK (confirmation_level IN ('unknown', 'local_queue', 'local_transport', 'remote_service', 'end_to_end'))
);
```

`capability_level`, `capability_field`, and `delivery_strategy` persist the
planning decision as structured receipt evidence. These columns are the
machine-readable authority for receipts; capability reason text is display
text and MUST NOT be parsed to recover structure.

Free-form diagnostic text — `error`, `capability_reason`, and
`rendering_evidence` — is separated at write time: the text lands only in
`delivery_evidence_diagnostics` (Section 4.10.1) in the same transaction, and
the receipts table carries no inline diagnostic columns. Every typed read API
resolves diagnostic text from the side table. An existing schema-version-1
database whose evidence tables still carry the retired inline diagnostic
columns is an allowlisted predecessor: initialization copies the
historical inline text into the side table and rebuilds the tables without
the columns.

`rendering_evidence` stores the serialized rendering evidence JSON string for the
delivery. `NULL` when no evidence is available (suppressed, failed, or skipped
receipts).

`outbox_id` is the internal correlation key joining a receipt to its durable
outbox attempt when applicable. `confirmation_level` records the strongest
transport handoff fact proven by the receipt: `unknown`, `local_queue`,
`local_transport`, `remote_service`, or `end_to_end`. It is evidence strength
and MUST NOT be inferred from `status` alone.

`sequence` provides a strictly monotonic append order for immutable receipt history. For outbox-less delivery it also determines the current receipt; outbox-backed delivery uses the outbox row's committed `receipt_id` as current-state authority.

**Status values:** `queued`, `sent`, `failed`, `dead_lettered`, `cancelled`, `abandoned`, `suppressed`.

`suppressed` covers loop/capacity/shutdown rejection receipts.

`target_channel` carries the target channel/room/topic from the `RouteTarget`. `NULL` if the route target does not specify a channel.

`failure_kind` carries the `DeliveryFailureKind` value (e.g., `"adapter_transient"`, `"adapter_permanent"`, `"planner_failure"`, `"renderer_failure"`, `"deadline_exceeded"`, `"capacity_rejection"`, `"shutdown_rejection"`) when `status` is `failed`. `NULL` on successful deliveries.

`attempt_number` is the 1-indexed attempt number. The first delivery attempt is `1`; retries increment from there.

`parent_receipt_id` is the receipt ID of the preceding attempt in this delivery chain. `NULL` for the first attempt.

`source` identifies the dispatch mechanism: `"live"` for normal pipeline delivery, `"replay"` for the initial replay dispatch, and `"retry"` for subsequent retry dispatches. `replay_run_id` independently records replay origin when present. `source` defaults to `"live"`.

`replay_run_id` is `NULL` for live delivery lineage. A named replay stores its `run_id` on the initial `source='replay'` attempt and preserves that origin on later `source='retry'` attempts from the same durable outbox generation. `source` describes the dispatch mechanism; `replay_run_id` describes replay origin provenance.

`retry_max_attempts`, `retry_backoff_base`, `retry_max_delay`, and `retry_jitter` are snapshots of the `RetryPolicy` parameters at the time of the first failure receipt. They are `NULL` on receipts with no retry policy. Once set on the first failure receipt, subsequent retry receipts in the same lineage inherit the same values. Retry policy is frozen at first failure.

**Append-only guarantee:** Every delivery attempt produces a new row. Existing rows **MUST NOT** be updated or deleted. Capacity rejection produces a new receipt with `failure_kind = 'capacity_rejection'` linked via `parent_receipt_id`. Current delivery status is a projection (Section 4.5).

**Indexes:**

| Index                         | Columns                                                                                | Purpose                                           |
| ----------------------------- | -------------------------------------------------------------------------------------- | ------------------------------------------------- |
| `idx_receipts_lineage`        | `(event_id, delivery_plan_id, target_adapter, COALESCE(target_channel, ''), sequence)` | event-scoped current-outcome and recovery lineage |
| `idx_receipts_event`          | `(event_id, sequence)`                                                                 | Receipt lookups by event                          |
| `idx_receipts_outbox_attempt` | `(outbox_id, attempt_number, sequence)`                                                | Exact asynchronous attempt provenance reads       |
| `idx_receipts_source`         | `(source, replay_run_id)`                                                              | Filtering receipts by replay run                  |

### 4.4.1 delivery_observations

```sql
CREATE TABLE delivery_observations (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id TEXT UNIQUE NOT NULL,
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    delivery_plan_id TEXT NOT NULL,
    target_adapter TEXT NOT NULL,
    target_channel TEXT,
    native_channel_id TEXT,
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    adapter_message_id TEXT,
    state TEXT NOT NULL
        CHECK (state IN ('delivered', 'failed', 'rejected', 'cancelled')),
    confirmation_level TEXT NOT NULL DEFAULT 'unknown'
        CHECK (confirmation_level IN (
            'unknown', 'local_queue', 'local_transport',
            'remote_service', 'end_to_end'
        )),
    metadata TEXT NOT NULL DEFAULT '{}',
    observed_at TEXT NOT NULL
);
```

`delivery_observations` is an append-only evidence ledger for transport facts
that arrive after a MEDRE delivery attempt has already been handed to an
adapter. It is deliberately separate from `delivery_receipts` and
`delivery_outbox`: appending an observation **MUST NOT** mutate either lifecycle
surface.

Core validates `outbox_id`, `attempt_number`, `event_id`, target adapter, and
optional delivery-plan identity against the authoritative outbox row before
persisting. SQLite revalidates the same attempt identity and admissible handoff
state atomically in the conditional insert, so a concurrent retry/dead-letter
transition cannot admit stale callback evidence. `target_channel` records
MEDRE's route target while `native_channel_id` records the transport-native
address supplied by the adapter; they are not required to be equal.

`observation_id` is deterministic for idempotent callback replay. `sequence`
provides append order within this table. `confirmation_level` is an evidence
strength independent of transport `state`; a transport state named `delivered`
does not by itself imply `end_to_end`. The free-form `error` text is
separated diagnostic content: it lands only in
`delivery_evidence_diagnostics` (Section 4.10.1) in the same transaction,
and the observations table carries no inline diagnostic column. The
structured `metadata` JSON column stays inline and content-classified.

**Indexes:**

| Index                     | Columns                                 | Purpose                         |
| ------------------------- | --------------------------------------- | ------------------------------- |
| `idx_observations_event`  | `(event_id, sequence)`                  | Event evidence timeline         |
| `idx_observations_outbox` | `(outbox_id, attempt_number, sequence)` | Exact delivery-attempt evidence |

### 4.5 delivery_status View

The [authoritative view DDL](../../src/medre/core/storage/sqlite/schema.py)
defines the projection alongside the table catalog. Query it directly for
current receipt authority:

```sql
SELECT event_id, target_adapter, status, confirmation_level
FROM delivery_status;
```

Diagnostic text is stored separately in `delivery_evidence_diagnostics` and
resolved by storage read methods. The view does not expose inline `error`,
`capability_reason` or `rendering_evidence` columns.

The view is created from the authoritative DDL for a fresh database. A
guarded migration that changes its definition rebuilds it transactionally.
Opening an already-compatible database validates the stored definition rather
than dropping and recreating it.

The current delivery status is a projection, but immutable append order is not by itself lifecycle authority for outbox-backed delivery. An outbox-backed receipt is eligible only when the exact `(outbox_id, receipt_id)` pointer matches mutable outbox state. Among committed outbox generations, the generation rank comes from the outbox row's finalized `attempt_number`, never from a receipt's own attempt claim; this prevents a late append from an older generation from regressing current authority. Outbox-less evidence retains append-order semantics. The latest candidate across the committed-outbox and outbox-less authority classes wins by durable `sequence`. No code path **SHALL** write to this view directly.

The grouping key is `(event_id, delivery_plan_id, target_adapter, target_channel)`. `event_id` is required because plan IDs are not globally unique across events. `COALESCE(target_channel, '')` treats `NULL` and empty-string channels as the same target within one event.

### 4.6 plugin_state (schema-reserved; plugin subsystem planned — not implemented)

```sql
CREATE TABLE plugin_state (
    plugin_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (plugin_id, key)
);
```

Schema-reserved key-value table for future plugin subsystem. The table exists in DDL but no `StorageBackend` methods are currently exposed for reading or writing plugin state. When the plugin subsystem is implemented, keys will be scoped to `plugin_id` and plugins **MUST NOT** read or write state belonging to other plugins.

> **Status:** Planned — not implemented. The DDL
> row is reserved today; no plugin subsystem reads or writes through it.

### 4.7 \_medre_schema_meta

```sql
CREATE TABLE _medre_schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
```

Internal metadata table. Tracks the storage schema version. On initialization, the implementation **MUST** check that the stored `schema_version` matches `_EXPECTED_SCHEMA_VERSION`. On a fresh database, the version row is inserted. If the version mismatches, `StorageInitializationError` **MUST** be raised.

### 4.8 Identity Tables (planned — not implemented)

> **Status:** Planned — not implemented. The
> identity tables below are not part of the current SQLite DDL (see
> [schema.py](../../src/medre/core/storage/sqlite/schema.py)). They document
> the intended shape for future implementation. Do not assume they exist at
> runtime.

#### actors

```sql
CREATE TABLE actors (
    actor_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    verification_status TEXT NOT NULL DEFAULT 'unverified'
        CHECK(verification_status IN ('verified', 'manual', 'auto', 'unverified')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

#### native_identities

```sql
CREATE TABLE native_identities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    adapter TEXT NOT NULL,
    native_id TEXT NOT NULL,
    native_name TEXT,
    native_metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(adapter, native_id)
);
```

#### actor_identity_links

```sql
CREATE TABLE actor_identity_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id TEXT NOT NULL REFERENCES actors(actor_id),
    native_identity_id INTEGER NOT NULL REFERENCES native_identities(id),
    link_method TEXT NOT NULL DEFAULT 'auto'
        CHECK(link_method IN ('verified', 'manual', 'auto')),
    linked_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(actor_id, native_identity_id)
);
```

#### actor_permissions

```sql
CREATE TABLE actor_permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id TEXT NOT NULL REFERENCES actors(actor_id),
    permission TEXT NOT NULL,
    granted_by TEXT,
    granted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE(actor_id, permission)
);
```

### 4.9 native_archive (planned — not implemented)

> **Status:** Planned — not implemented. The
> `native_archive` table is not part of the current SQLite DDL. It documents
> the intended shape for future opt-in raw-data archiving. Do not assume it
> exists at runtime.

```sql
CREATE TABLE native_archive (
    archive_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    adapter TEXT NOT NULL,
    raw_data BLOB NOT NULL,
    compression TEXT NOT NULL DEFAULT 'gzip',
    archived_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
```

Opt-in per adapter. Raw data is compressed and stored in storage only, never embedded in presentation events. Retention is configurable (time-based or count-based pruning).

### 4.10 delivery_outbox

The `delivery_outbox` table persists operational delivery work state (distinct from the evidence/audit `delivery_receipts` log). Where receipts record what did happen, the outbox records what still needs to happen.

```sql
CREATE TABLE delivery_outbox (
    outbox_id       TEXT PRIMARY KEY,
    event_id        TEXT NOT NULL,
    route_id        TEXT NOT NULL DEFAULT '',
    delivery_plan_id TEXT NOT NULL,
    target_adapter   TEXT NOT NULL,
    target_channel   TEXT,
    target_address   TEXT,
    attempt_number   INTEGER NOT NULL DEFAULT 1,
    active_attempt   INTEGER,
    status          TEXT NOT NULL DEFAULT 'pending',
    failure_kind    TEXT,
    next_attempt_at TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    last_attempt_at TEXT,
    locked_at       TEXT,
    lease_until     TEXT,
    worker_id       TEXT,
    payload_hash    TEXT,
    receipt_id      TEXT,
    parent_receipt_id TEXT,
    dispatch_source  TEXT NOT NULL DEFAULT 'live',
    replay_run_id   TEXT,
    metadata        TEXT NOT NULL DEFAULT '{}',
    UNIQUE(event_id, delivery_plan_id, target_adapter, target_channel, attempt_number),
    CHECK (attempt_number >= 0),
    CHECK (active_attempt IS NULL OR active_attempt = attempt_number + 1),
    CHECK (active_attempt IS NULL OR status = 'in_progress'),
    CHECK (status IN (
        'pending', 'in_progress', 'queued', 'sent', 'retry_wait',
        'dead_lettered', 'cancelled', 'abandoned'
    )),
    CHECK (dispatch_source IN ('live', 'replay', 'retry')),
    CHECK (dispatch_source != 'live' OR replay_run_id IS NULL)
);
```

`attempt_number` is the last finalized attempt for the row. Zero denotes an
initial obligation that has not dispatched; receipt and radio packet attempt
numbers remain positive. The accepted route and plan for the row freeze into
the privately owned `delivery_outbox_snapshots` table (Section 4.10.2),
written atomically with the row; the row's own `metadata` stays `'{}'`.
Dispatch validates that the frozen snapshot matches the row's event, plan,
route and native destination scope independently of the snapshot's own
target-identity string. Empty and null channels compare as the same stored
scope without changing the retained plan. Malformed or rebound snapshots MUST
be held without native submission. Rows created before the snapshot table
keep their inline `metadata` bytes as the frozen context; those historical
inline bytes are never transformed.

`active_attempt` is the durably reserved in-flight attempt: the outbox dispatcher
sets it to
`attempt_number + 1` immediately before invoking the transport (a guarded
update tied to the claiming worker), and every callback validator compares
against `COALESCE(active_attempt, attempt_number)`. Finalization advances
`attempt_number` to the reserved value and clears the reservation in the same
guarded transition. An explicit-attempt transition is accepted only when a
live reservation matches that attempt exactly, or when no reservation is live
and the explicit attempt is not older than the row's finalized
`attempt_number`. Retry-worker-owned transitions additionally compare the
claiming `worker_id`. Guarded status mutations return whether the update
committed so lifecycle code cannot report a state change after a compare-and-set
miss.

`dispatch_source` records the durable dispatch origin of the row's
current/effective attempt. Initial admission stores `live` or `replay`
independently of `replay_run_id`, so unnamed replay remains attributable before
a receipt exists. Reservation from attempt zero retains `live`; later
live-origin RetryWorker reservations atomically change it to `retry` with
`active_attempt`; a replay-origin row keeps `replay` across retry-lane
reservations because its content authority is the still-live source admission
hold, which the content-authority check recognizes only by this column. That
value survives queue handoff after the reservation is consumed. Callback
lineage therefore does not depend on whether the immutable queued receipt is
already visible. A retry-lane envelope can therefore match a live-origin
row on attempt 1 or a replay-origin row on its own reserved attempt; it
never admits the reverse divergence. Radio checkpoint writes additionally
require the exact current reservation for either divergence, with the lease
and content-authority fences unchanged.

The schema enforces the same base invariants independently of lifecycle code:
`attempt_number` is non-negative; a live `active_attempt` is exactly the next
dispatch generation and is legal only while the row is `in_progress`; and the
`status` column is closed over the documented outbox vocabulary. These checks are
part of the declared schema catalog, so an invalid row cannot be manufactured by
a direct SQL caller and then interpreted differently by another subsystem.

**Statuses:**

| Status          | Meaning                                          | Terminal |
| --------------- | ------------------------------------------------ | -------- |
| `pending`       | Work exists but has not started                  | No       |
| `in_progress`   | Claimed by a worker for processing               | No       |
| `queued`        | Handed to adapter-local queue (e.g., Meshtastic) | No       |
| `sent`          | Local SDK/client send returned success           | Yes      |
| `retry_wait`    | Transient failure, awaiting next attempt         | No       |
| `dead_lettered` | Retries exhausted or terminal failure            | Yes      |
| `cancelled`     | Operator or shutdown cancelled                   | Yes      |
| `abandoned`     | Drain timeout or ambiguous loss                  | Yes      |

**NULL-channel uniqueness:** The `UNIQUE` constraint on `(event_id, delivery_plan_id, target_adapter, target_channel, attempt_number)` is supplemented by a partial unique index:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_null_channel_unique
    ON delivery_outbox (event_id, delivery_plan_id, target_adapter, attempt_number)
    WHERE target_channel IS NULL;
```

This closes the SQLite `NULL != NULL` gap without collapsing independent events that reuse a plan ID.

Current-delivery lookups use the same complete typed `DeliveryIdentity` as
historical reads. The storage contract intentionally has no scalar or plan-only
overload because event, plan, adapter, and normalized channel together define one
lifecycle identity.

The outbox also carries `idx_outbox_lineage` over
`(event_id, delivery_plan_id, target_adapter, COALESCE(target_channel, ''), attempt_number)`.
This mirrors the event-scoped delivery identity used by receipt authority and keeps
generation-aware operational lookups aligned with that contract.

`replay_run_id` is durable replay-execution provenance and is deliberately **not**
part of `DeliveryIdentity`. For a non-empty run ID, replay generation allocation
uses a partial unique expression index over the normalized delivery identity plus
`replay_run_id`:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_replay_run_identity_unique
    ON delivery_outbox(
        event_id, delivery_plan_id, target_adapter,
        COALESCE(target_channel, ''), replay_run_id
    )
    WHERE replay_run_id IS NOT NULL AND replay_run_id <> '';
```

The replay allocator checks this claim inside the same `BEGIN IMMEDIATE` transaction
that allocates `max(effective_attempt) + 1`. Concurrent executions of the same
non-empty run therefore reuse one durable generation instead of creating sibling
dispatches. Different or empty run IDs remain intentionally repeatable. A named
`replay_run_id` may only enter storage through this replay allocation path. Retry
transitions preserve the value on the existing row.

`receipt_id` is the most recent persisted receipt linked to the outbox row. If an
attempt fails before receipt persistence, lifecycle may advance the outbox attempt
while retaining the prior `receipt_id` as the durable lineage anchor; it MUST NOT
fabricate a receipt identifier merely to make the attempt numbers align.

`failure_kind_detail` and `error_summary` carry free-form failure wording whose
write-time home is `delivery_evidence_diagnostics` (Section 4.10.1): the text
lands only there, keyed by the row and its attempt generation, and the outbox
table carries no inline diagnostic columns. `failure_kind` itself is a
durable fact and stays inline. `target_channel` and `target_address` are structured route
correlation — immutable identity with the same standing as the receipt
family's route columns — not free-form content.

### 4.10.1 delivery_evidence_diagnostics

```sql
CREATE TABLE IF NOT EXISTS delivery_evidence_diagnostics (
    diag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    family TEXT NOT NULL CHECK (family IN ('receipt', 'observation', 'outbox', 'ingress')),
    row_id TEXT NOT NULL CHECK (length(row_id) > 0),
    attempt INTEGER NOT NULL CHECK (attempt >= 0),
    field TEXT NOT NULL CHECK (field IN ('error', 'capability_reason', 'rendering_evidence', 'failure_kind_detail', 'error_summary', 'last_error')),
    diagnostic TEXT NOT NULL,
    created_at TEXT NOT NULL
);
```

**Indexes:**

| Index                      | Columns                            | Purpose                                          |
| -------------------------- | ---------------------------------- | ------------------------------------------------ |
| `idx_diagnostics_identity` | `(family, row_id, field, diag_id)` | Coalescing lookups for one evidence row's fields |

`delivery_evidence_diagnostics` is the append-only side table for free-form
delivery diagnostic text. Receipt `error`, `capability_reason`, and
`rendering_evidence`, outbox `failure_kind_detail` and `error_summary`,
observation `error`, and ingress-work `last_error` describe failures in
free-form wording whose lifetime is content ownership, not the delivery fact
itself. Every write of those families stores such text ONLY here — keyed by
the parent family, the parent row's own immutable identity (`receipt_id`,
`observation_id`, `outbox_id`, or the ingress `event_id`), the parent's attempt
generation at write time, and the field name. The evidence tables carry no
inline diagnostic columns. A diagnostic row is written in the same
transaction as its parent evidence row, so one never lands without the other.

Reads resolve every diagnostic value from this table without rewriting
appended rows. Outbox lookups scope to the row's current attempt generation.
When the parent status is `sent` or `queued`, the transition has explicitly
cleared transient failure fields: a side-table value from the same attempt
MUST NOT resurrect that failure. Explicit clears on mutable work MUST
suppress earlier diagnostics, including those from the same attempt, without
deleting historical evidence. Empty side-table strings record these clears
and typed reads return no error. A clear marker is unnecessary when no value
exists to supersede. Structured adapter metadata (`metadata`
columns) is deliberately NOT separated: it stays inline, content-classified,
and conservative in its family table.

An append made after the owning event's hard ceiling has elapsed or an
enforcement receipt has committed MUST preserve its durable parent evidence
without inserting nonempty diagnostic text. The receipt, observation, outbox,
and ingress follow-up writers enforce this in the same SQLite transaction
using a statement-execution clock. Content-free clearing markers on mutable
outbox and ingress work are permitted; the typed handoff-uncertainty ledger
is independent of diagnostic content.

The table is append-only: runtime code **MUST NOT** update or delete a
diagnostic row. A successful handoff writes no new failure diagnostic; prior diagnostic
rows, if any, remain append-only historical evidence. A delivery that has
never failed retains no failure diagnostic content.

### 4.10.2 delivery_outbox_snapshots

```sql
CREATE TABLE IF NOT EXISTS delivery_outbox_snapshots (
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 0),
    snapshot_version INTEGER NOT NULL CHECK (snapshot_version = 1),
    snapshot_kind TEXT NOT NULL CHECK (snapshot_kind IN ('staged', 'direct')),
    context_json TEXT NOT NULL CHECK (json_valid(context_json)),
    created_at TEXT NOT NULL,
    PRIMARY KEY (outbox_id, attempt_number)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_snapshot_owner_unique
    ON delivery_outbox_snapshots(outbox_id);
```

`delivery_outbox_snapshots` is the privately owned frozen work snapshot for
one outbox generation. Every outbox row created through the delivery
pipeline writes one snapshot row in the same creation transaction, keyed by
the exact outbox identity: `outbox_id` plus the committed creation
generation read from the just-inserted row (so a replay allocation's
rewritten attempt is the one recorded). The unique `outbox_id` index
ensures there cannot be two competing snapshots for a single outbox row,
regardless of attempted generation. New writers MUST NOT persist both inline
metadata and a frozen snapshot. The snapshot column classification
mirrors this write-once shape: identity and shape columns are immutable
identity, and `context_json` is independently owned content in the enforced
content inventory.

`snapshot_kind` selects the frozen document shape with a closed vocabulary:

- `staged` — the complete `OutboxDispatchContext` members (`route`, `plan`,
  `routing`), including source origin, destination, strategy, fallback
  chain, retry policy, deadline and routing metadata.
- `direct` — the reduced route-decision context (`capability_level`,
  `delivery_strategy`, `capability_field`, `capability_reason`, `deadline`)
  plus the destination scope keys (`destination_kind`, `destination_hash`,
  `destination_name`, `destination_metadata`) when the target is
  destination-addressed.

`snapshot_version` pins the document shape. An unknown or changed shape
fails closed: the owner-scoped read raises instead of returning a partial
context, and reconstruction never falls back to current router
configuration. The typed read binds the snapshot to its outbox row's event,
plan, adapter, and channel identity; a mismatched identity reads as absent.
Metadata-only outbox projections never return snapshot bytes; the typed
read is the only internal access path and returns no frozen document for
terminal outbox rows, even if an inconsistent row survived retirement.

**Retirement guarantee:** the snapshot row is deleted ONLY inside guarded
terminal settlement — the terminal `mark_outbox_*` transitions
(`sent`, `cancelled`, `dead_lettered`, `abandoned`) and the receipt-backed
finalizers, and the guarded operator `cancel_unstarted` decision — in the
same transaction as the status change. `pending`,
`in_progress`, `retry_wait`, and `queued` never retire it, and a lost guard
or rolled-back transaction preserves it. After retirement the snapshot is
absent, not empty: an authorized read returns no snapshot bytes, and a
content read for the collected content returns `unavailable`. Historical
rows created before this table keep their inline `delivery_outbox.metadata`
bytes as the frozen context; those bytes are never transformed and keep
blocking through the outbox family's content probe.

An unretired snapshot blocks content release as live work state through the
`unretired_outbox_snapshots` probe of the shared release-assessment
decision ([content-collection-guard.md](content-collection-guard.md)); a
retired snapshot blocks nothing.

### 4.10.3 Receipt-less handoff settlement ordering

```sql
CREATE TABLE IF NOT EXISTS delivery_handoff_settlements (
    outbox_id TEXT PRIMARY KEY REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    receipt_watermark INTEGER NOT NULL CHECK (receipt_watermark >= 0)
);
```

An evidence-only terminal `sent` transition MUST record the current receipt
append watermark (`MAX(sequence)`, or zero when empty) in the same guarded
transaction that clears the receipt pointer. This row is immutable,
content-free ordering evidence, not a delivery receipt or a send grant.
An outbox-less historical receipt has its own attempt-counter namespace;
recovery queries compare its append sequence to this watermark, never its
attempt number to an outbox generation. Later append sequences remain
eligible for recovery. Outbox-backed failures retain generation ordering
within the exact delivery identity. Existing receipt-less settlements without
a watermark MUST NOT infer ordering over outbox-less receipts. The table is
an exact additive upgrade; existing terminal rows are not backfilled.

### 4.11 durable_ingress_work

```sql
CREATE TABLE durable_ingress_work (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    provenance TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    locked_at TEXT,
    lease_until TEXT,
    worker_id TEXT
);
```

This table is mutable operational state for inbound work that has crossed the
durable-admission boundary but has not yet reached the delivery outbox boundary.
`provenance` is one of `live`, `recovered`, or `history`. `status` is one of
`pending`, `processing`, `suppressed_history`, `completed`, or `failed`.

Admission of a routable event creates the row as `pending` in the same transaction
as the canonical event and inbound native ref. Cold-history admission creates
`suppressed_history`; it is a durable record of intentional suppression and is never
claimed by the worker. A worker atomically claims `pending` rows, or `processing`
rows whose lease expired, and increments `attempts`. While processing is active, the
worker renews its lease so a long-running route cannot be reclaimed concurrently.
Processing failure returns the row to `pending` until the bounded retry budget is
exhausted; poison work then moves to terminal `failed`. Successful routing/planning
marks it `completed`. Ownership-guarded transitions report whether the lease was
still held so a stale worker cannot count another generation's work as complete.

The `event_id` primary key ensures one work marker per canonical ingress identity.
The native-ref uniqueness rule remains the replay idempotency key for protocols such
as Matrix whose decoder may generate a fresh canonical UUID when replaying the same
native event.

Free-form `last_error` text is separated at write time: failure transitions
keep the inline column `NULL` and store the bounded text in
`delivery_evidence_diagnostics` (Section 4.10.1) in the same transaction; the
claim read prefers the latest side-table transition over historical inline
wording, including an explicit error clear. `provenance` stays inline.

### 4.12 attachment_blobs

```sql
CREATE TABLE IF NOT EXISTS attachment_blobs (
    content_ref TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    media_kind TEXT,
    mime_type TEXT,
    created_at TEXT NOT NULL,
    data BLOB NOT NULL
);
```

Durable attachment content, stored **content-addressed**: `content_ref` is
`sha256:<64 lowercase hex>` computed by core admission from the supplied
bytes, and one row exists per unique retained byte string. Identical content
admitted by multiple events is stored once (`INSERT OR IGNORE`) and consumes
quota once — dedup never double-counts. `size_bytes` is the non-negative
measured length of `data` (zero-byte files are valid), never a wire-declared
value; `data` is the plaintext payload (see
[security-privacy.md §2.5](security-privacy.md#25-durable-attachment-content)).
Ordinary event queries never select `data`.

Retention policy is quota-shaped and operator-owned:

- A descriptor supplied for a new `message.file` event without bytes MUST
  be unavailable. Append and durable ingress resolve duplicate identity in
  the write transaction before validating this descriptor. Durable ingress
  returns the original admission for a duplicate. Append raises
  `DuplicateEventError`.
- Admission counts the **total of unique retained bytes**; new content is
  admitted only when the total plus the new content's measured length fits
  within the configured `attachments.max_retained_bytes`.
- A measured length beyond `attachments.max_attachment_bytes` is a
  permanent, pre-transaction decision: the event still admits with an
  `oversized` unavailable descriptor and the transaction never stores the
  oversized content.
- Reaching the quota rejects new content explicitly (the event still admits
  with an honest `quota_exceeded` unavailable descriptor); rejected bytes and
  their event association are not written. **Nothing is evicted**. There is
  no eviction, GC, or TTL. Raising (or lowering) capacity is an operator action.

Both attachment tables are present in the tagged 0.1.0 and 0.1.1 catalogs
and are required by the current catalog. A stamped
database missing either table is refused before schema DDL, because neither
is an allowlisted missing-table migration (§10.2). No rows are backfilled;
existing `message.file` events retain their admitted descriptors.

### 4.13 event_attachment_associations

```sql
CREATE TABLE IF NOT EXISTS event_attachment_associations (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    content_ref TEXT NOT NULL REFERENCES attachment_blobs(content_ref),
    created_at TEXT NOT NULL
);
```

Event → content association; one primary attachment per canonical event. The
association is the **only authority** for loading retained bytes for an
event: a `content_ref` named in a render payload without this association is
forged and MUST fail (§8.18). The event, its inbound native ref, its ingress
work marker, the blob, and this association commit in **one atomic
transaction** (§7); there is no state in which an event advertises retained
content the transaction did not store.

### 4.14 adapter_checkpoints

```sql
CREATE TABLE adapter_checkpoints (
    adapter_id TEXT NOT NULL,
    stream TEXT NOT NULL,
    cursor TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(adapter_id, stream)
);
```

`adapter_checkpoints` stores application-owned transport cursors. The row is mutable:
advancing a cursor replaces `cursor`, secret-free JSON `metadata`, and `updated_at`
for the same `(adapter_id, stream)` identity. Matrix uses stream `classic_sync`.

The checkpoint MUST advance only after every relevant event represented by the
transport response has crossed atomic durable admission. It MAY advance before the
durable ingress worker routes the admitted events because the corresponding
`durable_ingress_work` rows survive restart. Transport-specific continuity evidence,
such as Matrix abandoned-room causes, belongs in `metadata`.

### 4.15 inbound_pressure_observations

```sql
CREATE TABLE IF NOT EXISTS inbound_pressure_observations (
    window_start INTEGER NOT NULL,
    source TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('rejected', 'timed_out', 'deferred', 'scheduled', 'overflow', 'cancelled_before_admission')),
    count INTEGER NOT NULL CHECK (count > 0),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(window_start, source, outcome)
);
```

Durable pre-admission pressure aggregates — the durable trace of arrivals
refused by the admission gate before canonical admission and of producer
callback staging. One row per `(window_start, source, outcome)`;
`window_start` is a fixed 60-second aligned epoch window, `source` is the
adapter id (or the `<anonymous>` sentinel), and `outcome` is drawn from a
closed six-value vocabulary spanning two halves. The admission-gate half
carries core facts observed at the bounded admission boundary: counted
loss (`rejected`), admission-timeout loss (`timed_out`), and cursor-safe
deferral (`deferred`). The producer-side half carries adapter-reported
pre-admission facts: a callback staged toward admission (`scheduled`), a
producer-side staging refusal (`overflow`), and staged work dropped before
an admission attempt (`cancelled_before_admission`). `scheduled` does not
imply that the callback subsequently failed admission; it can describe
healthy traffic. The gate outcomes remain a strict subset of the vocabulary.
Databases at the exact three-value predecessor layout upgrade through the
allowlisted additive migration (guarded table rebuild, rows
preserved, idempotent). Rows are upserted from the runtime gate's batched
pressure counters and the producer sink's coalesced reports (one
count-carrying upsert per key per flush). Writes are upserts onto the
current window's aggregate row, and growth is rate-bounded: at most one
row per `(window, source, outcome)` per minute when that outcome occurs.
The SQLite signed-integer ceiling saturates extreme aggregate counts rather
than corrupting later pressure writes. `first_seen_at` and `last_seen_at`
retain the chronological observation bounds for the aggregate: batched
writes carry both times and conflict upserts keep the minimum first-seen
and maximum last-seen value. Readers bound their views (windowed queries;
the evidence section caps its listing). The table stores counters and
timestamps only — never payloads, sender identity, or transport-native
content — and it is operational evidence: rows never become canonical
events, receipts, or outbox state, and pressure history spans runtime
restarts within the documented retention window. Windows whose start is
older than `PRESSURE_RETENTION_SECONDS` (30 days) before the current wall
clock are operational telemetry and are removed: the pressure write path
sweeps them at most once per aggregation window inside the same
serialized write executor, and the `medre storage sweep-telemetry`
maintenance command applies the same bound to stores that receive no new
pressure writes (§16.1). The write-path sweep is best-effort: a failed
sweep MUST NOT cost the observation, and the next write retries it. No
outcome in either half claims durable admission. This table is required by
the strict schema catalog.
Initialization MUST reject a database that omits it before executing any
schema DDL.

### 4.15.1 inbound_pressure_outage_gaps

```sql
CREATE TABLE IF NOT EXISTS inbound_pressure_outage_gaps (
    gap_id INTEGER PRIMARY KEY AUTOINCREMENT,
    gap_token TEXT NOT NULL UNIQUE CHECK (length(gap_token) = 32),
    opened_at TEXT NOT NULL,
    recovered_at TEXT NOT NULL,
    refusals_observed INTEGER NOT NULL CHECK (refusals_observed >= 0),
    refusals_retained INTEGER NOT NULL CHECK (refusals_retained >= 0),
    refusals_discarded INTEGER NOT NULL CHECK (refusals_discarded >= 0)
);
```

Durable accounting-gap records for admission-gate refusal evidence
retained across a detected pressure-storage outage. One append-only row
per completed recovery snapshot, inserted when a pressure batch is durable.
The stable, non-secret `gap_token` makes retries idempotent even when a
cancelled SQLite write commits after its awaiting task has stopped. A further
refusal during the asynchronous insert belongs to a following interval
rather than mutating the immutable snapshot. `opened_at` and `recovered_at`
bound the detected interval (ISO-8601 UTC, derived from the runtime's
distress-detection and recovery instants; a backwards wall-clock step is
clamped at the detected opening time); the three counters carry
saturating refusal facts: `refusals_observed` counts gate refusals
observed while the gap was open, including unwritten refusals that
triggered the first failed batch or retention eviction;
`refusals_retained` records refusal facts successfully persisted by
recovery batches, including durable prefixes of failed or cancelled batches
and retries of the gap-record write, and
`refusals_discarded` counts refusal facts removed from
bounded in-memory retention under the documented key bound. The row is
the durable distinction between "zero refusals occurred during the
outage" (`refusals_observed = 0`) and "refusals occurred and some
retained facts were discarded" — the no-silent-discard guarantee for
bounded outage retention. Rows store counters and interval timestamps
only — never adapter identity, windows, payloads, sender identity, or
transport-native content — and never become canonical events, receipts,
or outbox state. Writes are idempotent inserts (append-only per §5), and
conflicting facts under the same retry token MUST fail closed; rows are
never updated or deleted. A database at the exact predecessor layout
without this table upgrades through the allowlisted additive
installation (the table is created from the declared DDL slice inside
the startup transaction). A second exact predecessor has the table but
lacks `gap_token`: its existing rows and `gap_id` values MUST be preserved
through the allowlisted, transactional table rebuild. Each legacy row
receives a deterministic content-free 32-hex token derived from its
`gap_id`. This identity is never a recovery or send permit. Every other
layout difference still refuses to start.

### 4.16 Index Policy

All indexes are created via `CREATE INDEX IF NOT EXISTS` during `initialize()`, alongside table DDL. They are part of the declared schema catalog but are not individually versioned.

- Non-`UNIQUE` indexes affect query performance, not correctness. A database that lacks one **SHALL** return the same results, just more slowly.
- A `UNIQUE` expression/partial index MAY provide redundant integrity hardening for an invariant whose production write path is already race-safe. Runtime correctness **MUST NOT** depend on that index being the concurrency primitive; for example, named replay admission is serialized by `BEGIN IMMEDIATE` and the unique replay-run index is defense in depth.
- Adding or changing an index **MUST NOT** bump `_EXPECTED_SCHEMA_VERSION`.
- SQLite autoindexes from table-level `UNIQUE` constraints **MUST NOT** be duplicated with manual `CREATE INDEX`.

### 4.16 radio_attempt_progress

```sql
CREATE TABLE IF NOT EXISTS radio_attempt_progress (
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    plan_fingerprint TEXT NOT NULL CHECK (length(plan_fingerprint) = 64),
    plan_json TEXT NOT NULL CHECK (json_valid(plan_json)),
    provenance_json TEXT NOT NULL CHECK (json_valid(provenance_json)),
    parts_json TEXT NOT NULL CHECK (json_valid(parts_json)),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (outbox_id, attempt_number)
);
```

This table retains attempt-local operational facts under the same SQLite owner
as outbox authority. `plan_json` MUST retain the initial, wholly unsent
[radio progress snapshot](../schemas/radio-attempt-progress.schema.json).
`provenance_json` MUST retain the full `DeliveryAttemptProvenance`;
`parts_json` retains current ordered part records. Identity, provenance and wire
plan MUST remain immutable after binding. Only part progress, revision and
`updated_at` MAY change. The revision MUST equal retained part transitions (including inherited accepted
facts in an explicit continuation):
zero per unsent part, one per submitting part, two per accepted or unknown part.

Every writer MUST require an `in_progress` outbox row with an unexpired lease
(if set), check its effective attempt (`active_attempt` when present), its exact
worker (including an explicit NULL worker), and absence of an equal or newer
sibling generation. Once the parent advances to `queued` and releases its
worker claim, it MUST NOT authorize another radio part submission. Claim
checking and writing MUST share one `BEGIN IMMEDIATE` transaction on the
storage owner's connection, executor and lock. This API MUST NOT renew a lease, allocate an
attempt, append a receipt, or change parent outbox state. Corrupt retained
progress MUST raise `StorageError` before granting native work.

The following `StorageBackend` methods define the checkpoint boundary:

- `bind_radio_attempt(provenance, worker_id, plan)` MUST atomically bind the exact
  wire plan and full claim, returning `StoredRadioAttempt` at revision zero.
  Duplicate binding MUST return `None`, not a new submission grant. Across all
  sibling outbox rows for the same delivery identity, any prior native work
  MUST block rebinding; a wholly unsent predecessor MAY be rebound only with
  the same exact wire plan. A contradictory plan MUST raise `StorageError`.
- `resume_radio_attempt(provenance, worker_id, plan, predecessor)` MUST remain
  an explicit operation separate from normal binding. It MAY inherit only a
  verified accepted prefix into a strictly newer independently reserved claim,
  under the same transaction/claim guards. It MUST validate the latest exact
  predecessor, every historical plan and original local handoff origin as
  specified in [radio-text-planning.md](radio-text-planning.md#explicit-continuation-of-a-proven-unsent-tail).
  A new row retains the unchanged all-unsent `plan_json` baseline and copies only
  accepted facts into current `parts_json`, including original attempt origins.
  It MUST NOT mutate predecessor rows or authorize an uncertain part.
- `get_radio_attempt(outbox_id, attempt_number)` MUST return typed provenance,
  progress and revision without mutation or submission permission. It supports
  independently pinning an explicit predecessor, not acquiring its claim.
- `get_latest_radio_attempt(outbox_id, before_attempt=...)` MUST read the latest
  earlier checkpoint for that exact outbox without writing or granting native
  authority. The boundary MUST be a positive integer. Consumed dispatch
  generations without radio work MUST NOT hide the original retained prefix.
  The continuation transaction remains the independent claim/history authority.
- `begin_radio_part(expected, worker_id, ordinal)` MUST compare the entire stored
  checkpoint and revision, persist the next submitting part, and commit before
  returning a new checkpoint. Only a returned checkpoint permits the caller's
  next native invocation; `None` MUST prevent that invocation.
- `observe_radio_part(expected, worker_id, ordinal, handoff_id=None)` MUST use the
  same compare-and-swap boundary to retain local acceptance or explicit unknown.
  A stale checkpoint MUST return `None`, including after restart recovery.
- `recover_radio_attempt(provenance, worker_id)` MUST atomically convert a retained
  submitting part to unknown before returning it. An unchanged checkpoint MAY
  be returned without advancing its revision. Recovery MUST NOT replay native
  work, promote late observations, or bypass claim ownership.
- `get_radio_attempt_snapshot(outbox_id, attempt_number)` MUST return validated
  stored snapshot data or `None`, without recovery, mutation or submission
  permission. A persisted submitting record remains submitting in inspection.

Invalid pure-model transitions MUST raise `ValueError`; lost ownership or CAS
conflicts MUST return `None`. SQLite failures MUST raise `StorageError` and roll
back the checkpoint transaction. No returned checkpoint guarantees remote RF
receipt. Even acceptance of every part MUST NOT finalize the parent delivery;
that remains the delivery lifecycle's responsibility.

This is a required table, not an additive-DDL exception. A previously
stamped database missing it MUST be rejected before schema DDL, without mutation,
under §10.2. The schema marker remains `1`. Operators MUST retain their original
database and follow the recovery decision in §10.5 if writable initialization
rejects the catalog. Serialized MeshCore and Meshtastic integration is qualified separately from
physical radio campaigns. Explicit tail continuation changes no SQLite table
shape, schema marker or package version.

## 5. Append-Only Guarantees

### 5.1 Events

Rows in `canonical_events` **MUST NOT** be updated or deleted. The `append` method **MUST** raise `DuplicateEventError` if `event_id` already exists.

### 5.2 Delivery Receipts

Every delivery attempt produces a new row in `delivery_receipts`. Existing rows **MUST NOT** be updated or deleted. Capacity rejection creates a new receipt with `failure_kind = 'capacity_rejection'` and `parent_receipt_id` set to the original receipt, rather than mutating the existing row. The separated diagnostic rows in `delivery_evidence_diagnostics` (Section 4.10.1) are append-only under the same guarantee.

The current status of a delivery is a projection from the `delivery_status` view. Outbox-backed delivery follows the outbox row's committed `receipt_id`; outbox-less delivery follows durable append order. No code path **SHALL** write to the view directly. The view projects the structured evidence columns of `delivery_receipts`; it carries no diagnostic column and does not resolve the write-time separated diagnostic text. Typed read APIs resolve diagnostics from the side table; the view intentionally remains a pure structured-facts projection so its definition stays additive-stable.

### 5.3 Native Message References

Storing the same `(adapter, native_channel_id, native_message_id)` tuple twice **MUST NOT** create duplicate rows. Implementations **MUST** use `INSERT OR IGNORE` or equivalent idempotent behavior for non-NULL channels. For NULL channels, an explicit resolve-before-insert check is **REQUIRED**.

## 6. WAL Mode

Writable SQLite connections **MUST** enable WAL (Write-Ahead Logging) journal
mode after successful catalog initialization. Read-only inspection MUST NOT
change the database journal mode.

WAL mode provides:

- Concurrent reads while writes are in progress.
- Crash consistency: committed transactions survive hard crash (`kill -9`, OOM, power loss).
- SQLite's crash recovery mechanism handles incomplete WAL frames on the next open.

## 7. Atomic Writes

Multi-table operations **MUST** be atomic:

- Event append (row in `canonical_events` plus rows in `event_relations`) **MUST** be a single transaction.
- Native ref storage alongside receipt writing **MUST** be a single transaction.
- Outbox-backed terminalization **MUST** insert any newly proven failed-attempt
  evidence, insert the terminal lifecycle receipt, and advance the outbox
  `receipt_id`/terminal status in one guarded transaction. The guard MUST match
  event, plan, adapter, channel, outbox, effective attempt, and current owner
  when an owner is supplied.
- Evidence and its separated diagnostics **MUST** commit together: a receipt,
  observation, outbox transition, or ingress-work transition that carries
  free-form diagnostic text writes that text to
  `delivery_evidence_diagnostics` in the parent row's transaction. A parent
  row **MUST NOT** land without its diagnostics, and a diagnostic row
  **MUST NOT** land without its parent row.
- The terminal write boundary **MUST** accept one validated
  `TerminalOutboxFinalization` command. Its lifecycle receipt is authoritative
  for delivery identity, terminal status, outbox ID, attempt number, and failure
  classification; callers MUST NOT provide parallel scalar copies of those
  fields. Optional newly-proven failed-attempt evidence MUST identify the same
  delivery/outbox/attempt and be the lifecycle receipt's direct parent.
- If any write in a batch fails, the database state **MUST** remain unchanged.

SQLite transactions are atomic. An event write either completes fully or not at all. A receipt write is a separate transaction from the event write, which means:

- An event **MAY** exist in the database with zero receipts (delivery never attempted).
- A receipt **MUST NOT** exist without its corresponding event (receipts reference events by `event_id`).

## 8. Storage Method Semantics

### 8.1 append(event)

- Writes a `CanonicalEvent` as a single row into `canonical_events`, together with all inline relations as rows in `event_relations`, in a single atomic batch.
- Raises `DuplicateEventError` if `event_id` already exists.
- **MUST** be atomic. If the write fails, the database state **MUST** be unchanged.

### 8.2 get(event_id)

`get`, `get_envelope` and `get_metadata` return identity/routing projections.
They MUST NOT select canonical payload, relation excerpts/keys, or opaque
adapter/custom metadata. Missing identity returns `None`.

### 8.3 query(filter)

`query` and `query_metadata` return the same metadata projection with bounded
SQL selection and deterministic timestamp/event-ID ordering. Full event reads
require `read_event_for_ingress`, `read_event_for_outbox`, or an explicit
`read_event_for_replay` borrow. `read_reply_context` returns a scoped quote and
sender context with typed retained/unavailable/denied results. These APIs MUST
check authority and project content in the same transaction. See
[content runtime authority](content-runtime-authority.md).

### 8.4 store_native_ref(ref)

- Inserts a row into `native_message_refs`.
- Idempotent: duplicate `(adapter, native_channel_id, native_message_id)` tuples **MUST NOT** create new rows.
- NULL-channel handling: explicit resolve-before-insert is **REQUIRED**.
- `direction` records whether this ref was created on ingress (`inbound`) or delivery (`outbound`).

### 8.5 resolve_native_ref(adapter, native_channel_id, native_message_id)

- Queries `native_message_refs` for the given tuple.
- Returns the `event_id` if found, `None` otherwise.
- This is the primary lookup used by relation resolution.

### 8.6 store_relation(event_id, relation)

- Inserts a row into `event_relations`.
- Stores `target_native_ref` as four split nullable columns.
- Called separately from `append`.

### 8.7 list_relations(event_id)

- Returns `list[EventRelation]` from `event_relations`, reconstructing each from the stored row.

The returned relation view withholds reaction keys, fallback text and opaque
relation metadata. Original relations are available only in authorized full
reads; missing excerpts never erase native relation identity.

### 8.8 list_relation_sources(target_event_id)

- Returns unique source `event_id` values for rows whose `target_event_id`
  matches the requested canonical event.
- Orders source IDs by the first matching relation row so reverse graph
  traversal is deterministic.
- Returns an empty list when no stored relation targets the event.

#### 8.8.1 list_relation_sources_for_native_ref(adapter, channel, message_id)

- Returns unique source event IDs whose immutable relation rows target the exact native
  identity.
- Ordering is deterministic by the first matching relation row.
- This reverse lookup is the repair primitive used when a previously unresolved native
  target later receives a `native_message_refs` mapping.

#### 8.8.2 Conversation projection methods

- `put_conversation_membership(membership)` atomically upserts one derived row and
  returns `True` only when semantic projection content changed. Unchanged rows **MUST
  NOT** receive a new `updated_at`.
- `get_conversation_membership(event_id)` returns current derived membership or `None`.
- `list_event_ids_page(after_event_id, limit)` returns a bounded lexicographic page for
  startup rebuilds. Rebuild code MUST release canonical-event chain caches between
  events and bound any reusable membership cache.
- `get_conversation_projection_state()` and
  `put_conversation_projection_state(state)` read and update the singleton operational
  marker. A clean marker is written only after runtime writers and the pipeline stop
  cleanly.

Projection writes **MUST NOT** update or delete `canonical_events`, `event_relations`,
or `native_message_refs`. A dirty marker, interrupted rebuild, or projection-revision
change is recovered by recomputing the projection from immutable facts at the next
runtime startup. A clean current marker skips that redundant full scan.

### 8.9 append_receipt(receipt)

- Inserts a new row into `delivery_receipts`.
- **MUST NOT** update an existing row. Every call creates a new row.
- `source` defaults to `"live"` and identifies the dispatch mechanism. Initial replay dispatches use `"replay"`; RetryWorker attempts use `"retry"`. `replay_run_id` independently preserves named replay origin across retries.
- `confirmation_level` uses `"unknown"` when no stronger delivery fact is available,
  including missing confirmation evidence and non-success receipts. Successful adapter
  handoffs record the strongest fact actually proven and never infer end-to-end
  delivery from lifecycle status.

### 8.10 delivery_status(identity: DeliveryIdentity)

- Returns the lifecycle-authoritative receipt for exactly one complete `(event_id, delivery_plan_id, target_adapter, target_channel)` identity; there is no scalar or plan-only current-delivery overload.
- For outbox-backed delivery, the exact `(outbox_id, receipt_id)` pointer is eligibility authority and the outbox row's finalized `attempt_number` is generation authority. A later append from an older committed generation or a stale worker cannot outrank a newer committed generation.
- For outbox-less delivery, greatest durable append `sequence` remains the projection rule. After one candidate is chosen from each authority class, greatest `sequence` decides which class most recently changed observable lifecycle state.
- The identity normalizes empty / absent channels to one no-channel key; `None` selects only NULL-channel receipts, never all channels.
- Incomplete identities are rejected.
- Returns `None` when no current receipt exists.

### 8.11 list_receipts_for_delivery(identity: DeliveryIdentity)

- Returns immutable receipt history for exactly one `(event_id, delivery_plan_id, target_adapter, target_channel)` identity in attempt / append order.
- The API accepts the typed full `DeliveryIdentity`; no event+plan+adapter historical overload exists because omitting channel scope can merge sibling lifecycle lineages.
- Empty / absent channels normalize to the no-channel identity at persistence boundaries. Incomplete identities are rejected.

### 8.11.1 list_receipts_for_outbox(outbox_id)

- Returns immutable receipt history for exactly one non-empty `outbox_id`,
  ordered by attempt number and append sequence.
- The query MUST NOT pre-filter event ID, plan ID, adapter, channel, source, or
  replay-run fields. Those values are validation inputs for asynchronous
  provenance fences and malformed evidence must remain observable to them.
- Empty or whitespace-only outbox IDs are rejected.

### 8.12 list_receipts_by_replay_run(run_id)

- Returns all receipts whose `replay_run_id` matches, ordered by `sequence` ascending.
- Returns empty list when no receipts match.

### 8.13 list_receipts_for_event(event_id)

- Returns all delivery receipts for a specific event, ordered by `sequence` ascending.

### 8.14 list_due_retry_receipts(now, limit, max_attempts)

- Read-only receipt-evidence projection; it is **not** retry-scheduling authority.
- Returns failed receipts where `next_retry_at <= now`, `status = 'failed'`, and `failure_kind = 'adapter_transient'`.
- Excludes receipts where `attempt_number >= max_attempts` or `status = 'dead_lettered'`.
- Ordered by `next_retry_at ASC, sequence ASC`.
- Runtime retry work is claimed from `delivery_outbox` via `claim_due_outbox_items()`.

### 8.15 count_pending_retry(now, max_attempts)

- Read-only count over the same receipt-evidence projection as `list_due_retry_receipts`.
- It does not determine RetryWorker scheduling; outbox status/count APIs are operational authority.

### 8.16 Outbox Methods

Outbox idempotency is scoped to the logical delivery-attempt key `(event_id, delivery_plan_id, target_adapter, target_channel, attempt_number)`. Plan IDs are not globally unique across events, so omitting `event_id` may neither reuse nor constrain another event's outbox row. For `NULL` channels the partial unique index enforces the same event-scoped key.

- `create_outbox_item`: Creates an outbox item or returns existing work unchanged; replay may request atomic fresh-generation allocation (Section 9.3). A supplied frozen dispatch snapshot joins the creation transaction (Section 4.10.2); adopted existing rows never gain a snapshot from a later creator.
- `get_outbox_item`: Retrieves an item by `outbox_id`. Metadata-only reads never return frozen snapshot bytes.
- `get_outbox_dispatch_context`: Owner-scoped read of the frozen dispatch context under the exact outbox identity; returns `None` for an absent snapshot and raises for a malformed or unknown-version document.
- `list_outbox_items_for_delivery`: Returns every durable outbox generation for one complete `DeliveryIdentity`, ordered by effective attempt generation. This is the mutable-history counterpart to `list_receipts_for_delivery`; incomplete identities are rejected.
- `list_outbox_items`: Lists items, optionally filtered by status.
- `list_outbox_items_for_event`: Returns all outbox items for a specific event, ordered by `created_at ASC, outbox_id ASC`. Read-only.
- `claim_due_outbox_items`: Claims eligible items for a worker only when no sibling row for the same event-scoped delivery identity represents the same or a newer effective attempt generation. Older superseded rows remain durable history and are not re-dispatched. A `queued` row is never claimed: it rests in the durable confirmation-pending disposition (§9.4).
- `reserve_outbox_attempt`: Reserves `attempt_number + 1` on an owned `in_progress` row only when no sibling row for the same event-scoped delivery identity already represents that generation or a newer one. For an evidence-rechecked finalized attempt, the observation count, receipt count, and radio checkpoint revision supplied by the caller MUST be checked in the same reservation transaction. Zero is a valid expected count; checkpoint revision `-1` means absence. A changed fact MUST refuse the reservation and MUST NOT start another transport call.
- `mark_outbox_sent` / `mark_outbox_queued`: Guarded success transitions; return whether the transition committed. `mark_outbox_queued` commits the durable confirmation-pending disposition (§9.4): the row is never claimable and never re-dispatched.
- `mark_outbox_retry_wait` / `mark_outbox_dead_lettered`: Guarded failure transitions; return whether the transition committed.
- `mark_outbox_cancelled` / `mark_outbox_abandoned`: Terminal transitions; return commit status. Evidence-backed abandonment MUST use the same exact-attempt guards as evidence-only settlement; a late receipt, observation, or checkpoint change MUST refuse an unobserved terminal decision.
- Guarded evidence-based transitions (`sent`, `retry_wait`, `dead_lettered`, `abandoned`) MUST check supplied counts and checkpoint revisions atomically with status and owner. A missing/unknown evidence revision cannot be treated as an empty set. A read error cannot authorize an unfenced transition. For explicitly uncertain receipt-less attempts, a delayed whole-message observation MAY be stored during `retry_wait` for the finalized attempt only; it MUST be refused after terminal settlement or after reservation of the next attempt.
- `renew_outbox_lease`: Extends the lease while the worker owns the `in_progress` row.
- `release_outbox_claim`: Releases an owned, unreserved claim to `pending` or
  `retry_wait`. The SQLite update MUST refuse a row with `active_attempt` even
  if it was reserved after the caller read the row; reserved attempts require
  lifecycle reconciliation and MUST NOT be returned to claimable work by claim
  release.
- `count_outbox_by_status`: Returns counts grouped by status.

### 8.17 query_unresolved_deliveries(cursor, since_event_time, limit)

Read-only, keyset-paginated scan over **currently-unresolved delivery
outcomes**. A logical delivery is one
`(event_id, delivery_plan_id, target_adapter, target_channel)` tuple with
`NULL`/`''` channels grouped together (`COALESCE`). `event_id` is part of the
key because plan IDs are not unique across events. A delivery is included when
its lifecycle-authoritative receipt has status `failed` or `dead_lettered`. For
outbox-backed delivery, the outbox `receipt_id` selects that receipt; an append
that lost the guarded outbox transition remains historical. Outbox-less
delivery uses durable append order.

- Retry and executed-replay receipts continue the same delivery. A committed
  later `sent`/`queued` outcome supersedes an earlier failure; an uncommitted
  stale-worker append does not. A current `queued` receipt is a new attempt in
  flight, not a current failure.
- Successes of a different channel, plan, event, or target never hide a
  failure. `replay_run_id` is execution provenance persisted on named replay outbox generations and replay-origin receipts; it is not a lineage partition.
- A historical failed receipt alone is never a current failure, and dry-run
  replays append no receipt and therefore fabricate neither success nor failure.

The SQLite query starts from a bounded keyset window of unresolved receipt
candidates, then applies the same two authority classes as the pure-Python
resolver. An outbox-backed candidate is eligible only when its exact
`(outbox_id, receipt_id)` is committed by the matching outbox row; committed
outbox candidates are ranked by outbox `attempt_number` and then receipt
`sequence`. Outbox-less candidates are ranked independently by append
`sequence`, and the winning outbox-backed and outbox-less candidates are then
compared by append sequence. This preserves generation-aware current-outcome
semantics without re-aggregating the entire receipt history for each page.
Ordering is `receipt_sequence ASC` (oldest unresolved evidence first), with
strict keyset continuation: `limit + 1` probing yields
`has_more`/`next_cursor`; there is no `OFFSET` scan or unconditional global
`COUNT`.

Pages are a live view of append-only evidence, not a snapshot.
`since_event_time` is an inclusive bound on the **canonical event timestamp**
(`canonical_events.timestamp`), distinct from receipt creation time. Outbox
rows joined by `outbox_id` may only enrich disposition/retryability fields; they
are never acceptance evidence. `idx_receipts_lineage` belongs to the declared
catalog; initialization refuses its absence. Recovery SQL leaves index
selection to SQLite rather than requiring a particular query-plan hint.
`replay_run_id` remains execution provenance and is not part of the lineage key.

### 8.18 Attachment content access

#### load_attachment_content(event_id, content_ref)

Returns verified retained bytes for one canonical event and is
**association-scoped**:

- The stored `event_attachment_associations` row is the only authority. A
  `content_ref` that does not match the event's association is a forged
  reference and fails with reason `association_missing`.
- Blob absence fails with `content_missing`.
- Every load re-verifies both the SHA-256 digest and the measured size
  against the stored `content_ref`/`size_bytes`; a mismatch fails with
  `integrity_failed`.
- Failures raise `AttachmentContentUnavailableError` with the stable reason.
  There is **never** an implicit refetch, source-key recovery, or content
  substitution; restart/replay reads retained bytes only.

#### attachment_retained_bytes()

- Returns the total size of unique retained bytes (`SUM(size_bytes)` over
  `attachment_blobs`) as a read-only diagnostics figure.

## 9. Delivery Outbox Semantics

### 9.1 Purpose

The outbox persists operational delivery work state. Outbox items are created after route/policy/loop/capacity acceptance and before the adapter delivery attempt, so pending work survives a crash between acceptance and receipt commit.

### 9.2 Status Transitions

**Terminal** (no further state changes; **MUST NOT** be transitioned, reclaimed, deleted, or replaced):

- `sent`, `dead_lettered`, `cancelled`, `abandoned`

**Non-terminal** (may transition to other states):

- `pending`, `in_progress`, `queued`, `retry_wait`

Receipt rows are append-only. For outbox-backed chains, the outbox `receipt_id` selects the current receipt and rejected late appends remain historical; receipt-only chains use latest append order. Outbox rows are mutable for non-terminal statuses only.

The frozen dispatch work snapshot retires exactly with terminal settlement: every guarded terminal transition, receipt-backed finalizer and operator
cancellation deletes the row's `delivery_outbox_snapshots` entry in the same transaction, and non-terminal transitions never retire it (Section 4.10.2).

### 9.3 Idempotent Create and Recovery Ownership

Creating an outbox item requires its initial status to be either `pending` (default durable work) or `in_progress` (pipeline claim path). All other statuses must be reached through the dedicated `mark_outbox_*` transition methods, never through `create_outbox_item()`.

Normal creation is idempotent and MUST NOT claim or mutate existing work.
Explicit replay uses
`allocate_new_generation=True`: SQLite holds `BEGIN IMMEDIATE`, computes one
plus the maximum `COALESCE(active_attempt, attempt_number)` for the same
`(event_id, delivery_plan_id, target_adapter, normalized target_channel)`
identity, and inserts that generation before releasing the write lock. Replay
therefore never reclaims a prior retry generation and cannot reuse a generation
that became reserved or finalized between a caller-side read and insertion.

For the same event-scoped delivery identity, normal creation MUST return the
newest existing effective generation at or above the candidate attempt number,
without changing its status, owner, lease, reservation, or retry schedule. This
includes pending, retry_wait, active, and terminal rows. A live creator requesting
attempt 1 MUST NOT insert another attempt 1 after a retry has advanced the original
row to attempt 2 or beyond.

Recovery ownership belongs to `claim_due_outbox_items()`, followed by lifecycle
reconciliation and attempt reservation. Live ingress replanning MUST skip existing
work and continue admitting missing fanout targets. It MUST NOT bypass backoff,
reuse a finalized attempt, or repeat a target whose retry already succeeded.
Explicit replay remains the operation for deliberately allocating a fresh delivery
generation. A failure to re-read existing work MUST fail closed; storage MUST NOT
return the unpersisted candidate as though the caller owned it.

### 9.4 The Confirmation-Pending Disposition

A `queued` receipt records only adapter-local queue acceptance; it never proves that a send occurred. A `queued` outbox row is therefore the durable confirmation-pending disposition: it is never claimable by `claim_due_outbox_items`, is never reclaimed, and is never re-dispatched — there is no automatic path out of `queued` and no grace-based staleness query. Queued never implies sent, and `queued` status is not itself a content statement: the content-free claim belongs to the receipt and to what the disposition records, not to whatever storage the row carries. Entering `queued` clears nothing. Whatever the row held as a non-terminal outbox row — inline frozen context on historical rows, a retained frozen snapshot, or a `payload_hash`, which the content registry classifies as content — remains stored under the event's content ceiling until ceiling enforcement clears it or a terminal transition retires the snapshot.

The disposition exits only two ways:

- **Evidence-driven settlement** — the paths that already exist: the deferred-completion callback (`finalize_deferred_handoff`) proving the exact deferred attempt reached transport hand-off, a provenance-matched `sent` receipt, deferred terminal failure feedback, or terminal lifecycle evidence (`cancelled`, `abandoned`).
- **Explicit operator resolution** — `resolve_confirmation_pending` commits the ruled terminal transition (`delivered` → `sent`, `failed` → `dead_lettered` with the typed `operator_ruling` failure kind, `cancelled` → `cancelled`) on one observed `queued` row under the frozen refusal vocabulary. It never dispatches a send and never fabricates a receipt; the ruled terminal row is the durable record.

The deadline sweep never resolves a confirmation-pending row: `retire_expired_unstarted_outbox` retires only unclaimed `pending`/`retry_wait` rows, so a confirmation-pending row can outlive its delivery deadline until the operator resolves it. See [state-machines.md](state-machines.md) §2.3 for the full transition semantics.

## 10. Database Compatibility Policy

The tagged 0.1.0 SQL snapshot identifies the released catalog baseline.
The schema version remains `1`; that stamp alone does not establish catalog
compatibility. Writable initialization accepts the exact current catalog and
only the structurally exact additive predecessors declared below. Unsupported
development layouts MUST be refused without modifying the database. Changes
to a published persisted-state contract require the compatibility and versioning
review described in the [versioning policy](../dev/versioning-policy.md).

Only explicitly allowlisted, structurally exact predecessors MAY be migrated
within one `BEGIN IMMEDIATE` transaction. The executable allowlist is
[`schema_validation.py`](../../src/medre/core/storage/sqlite/schema_validation.py)
and the named rebuild steps in
[`_prerelease_migrate.py`](../../src/medre/core/storage/sqlite/_prerelease_migrate.py)
(the legacy module name is retained). The recognized changes are:

- Recognized missing tables: `event_content_collection_log`,
  `event_content_ceiling_log`, `content_retention_epochs`,
  `delivery_evidence_diagnostics`, `event_routing_facts`,
  `delivery_outbox_snapshots`, `delivery_handoff_settlements`,
  `delivery_handoff_uncertainty`, `radio_accepted_part_facts`,
  `radio_attempt_evidence_summaries`, `delivery_observation_scopes`,
  `delivery_observation_scope_versions` (with three mutation triggers),
  `delivery_route_retry_bounds` (content-free admission-time route retry
  bounds; swept after the documented retention window once their outbox
  generation is terminal), and `inbound_pressure_outage_gaps`.
- Recognized missing indexes: `idx_outbox_deadline_cleanup_order`,
  `idx_diagnostics_identity`, `idx_events_admission_order`,
  `idx_outbox_snapshot_owner_unique`, and
  `idx_ceiling_enforcement_order` and `idx_attachment_associations_content_ref`.
- Recognized missing triggers: `trg_scope_version_insert`,
  `trg_scope_version_update`, and `trg_scope_version_delete` advancing the
  `delivery_observation_scope_versions` revision on scope insertion, change,
  or deletion.
- The exact predecessor of `event_content_access_grants` without nullable
  `expired_at`.
- The exact predecessor definitions for `operator_delivery_decisions`,
  `inbound_pressure_observations`, and `inbound_pressure_outage_gaps` (the
  guarded action/outcome widenings and retry-token addition).
- The exact predecessor definitions with inline diagnostics in
  `delivery_receipts`, `delivery_observations`, `delivery_outbox`, and
  `durable_ingress_work`, including the associated `delivery_status` view.
  The guarded rebuilds separate diagnostics from delivery authority.

These are named exceptions, not permission to change arbitrary tables,
columns or constraints. Guarded rebuilds recreate the declared table, copy
or transform the explicitly recognized rows, and check their invariants
inside the open transaction. For the decision action widening this includes
preserved row counts and a clean
`PRAGMA foreign_key_check(operator_delivery_decisions)` for that rebuilt table;
unrelated pre-existing foreign-key violations are not attributed to it.
`initialize()` MUST validate the old catalog against the exact allowlist
before DDL and validate the complete resulting catalog before commit.
All other unsupported layouts MUST be rejected without modification.

### 10.1 Schema Version Check

On a fresh database, the version row is inserted automatically into `_medre_schema_meta`. If the stored version mismatches `_EXPECTED_SCHEMA_VERSION`, `StorageInitializationError` **MUST** be raised with guidance to resolve the mismatch manually (preserve and verify a backup, then use a compatible build or explicitly reset).

Once the metadata table shape is valid, this refusal takes precedence over
application table shape diagnostics. A malformed or mismatched stamp MUST
leave the catalog and persisted data unchanged.

Because `_EXPECTED_SCHEMA_VERSION` remains `1`, this check catches databases with a different stamped version. It does not catch databases that report version `1` but were created by an older build with a different column shape (that is the job of Section 10.2).

### 10.2 Column-Shape Validation

For an already-stamped MEDRE database, `initialize()` **MUST** inspect
`PRAGMA table_info` for every required table **before schema DDL executes**.
This prevents `CREATE TABLE IF NOT EXISTS` from silently filling in newly
introduced required tables. Missing fields and tables not covered by an
explicitly verified additive predecessor MUST raise
`PreReleaseSchemaMismatchError` (a subclass of `StorageInitializationError`). The error message **MUST** identify the affected table, the
missing columns, unexpected columns or metadata details as separate clauses,
and the database file path. It MUST NOT suggest support for an arbitrary
legacy schema transformation.

After the database opens, normal shape validation repeats with
`PRAGMA table_xinfo` (including hidden and generated columns) and the complete
catalog fingerprint described in §10.3, so an accepted database matches the
declared layout exactly.

A version-1 stamp alone does not identify every historical catalog shape.
Column-shape and structural-constraint validation together distinguish supported
catalogs from unrecognized layouts. The published version-1 snapshot remains
immutable; future schema generations follow the versioning policy.

The `delivery_receipts.confirmation_level` column is required. A stamped
database missing it is refused unless its complete catalog matches an
explicitly supported predecessor. No generic backfill is authorized.

### 10.3 Structural-Constraint Validation

After the database opens, `initialize()` and `open_readonly()`
**MUST** inspect foreign-key
mappings, required UNIQUE keys, and the `sqlite_master` table definitions for required
constraints. In particular, `delivery_outbox` MUST retain the event-scoped UNIQUE key
`(event_id, delivery_plan_id, target_adapter, target_channel, attempt_number)`, and
`delivery_receipts` MUST retain the checks for `attempt_number >= 1`, the
`attempt`/`lifecycle` `receipt_kind` vocabulary, and the required status/kind
pairing. `delivery_outbox` MUST retain its attempt minimum, active-reservation
shape, and status-vocabulary checks. `conversation_membership` MUST retain the checks for nonnegative `depth`,
`conversation_id = root_event_id`, and the allowed `resolution_state` values. Missing
constraints raise `PreReleaseSchemaConstraintMismatchError`; current columns alone do
not make an older unconstrained table compatible.

The complete declared SQLite catalog MUST match the catalog produced by the
authoritative table and index DDL. This includes column types, nullability,
defaults, primary and foreign keys (including actions), CHECK/UNIQUE constraints,
collations, expression and partial indexes, and views. Missing or unexpected
objects, including triggers, MUST be refused. SQLite-managed objects such as
statistics and sequence tables are excluded. Hand-written equivalent DDL is
outside this exact catalog contract.

Validation MUST leave an incompatible database unchanged. Writable initialization
MUST repeat validation while holding its initialization transaction to prevent
concurrent schema changes between preflight and use. A fresh database MUST create
tables, indexes, and its version stamp in the same transaction; a nonempty
unstamped database MUST NOT be adopted.

### 10.4 Future supported additive changes

The tagged 0.1.0 catalog is the released upgrade baseline. A supported change
to the persisted layout MUST identify its supported source and target catalogs
and provide an explicit forward-only migration, with data-preservation,
rollback-on-failure, and restart tests. An unchanged catalog reopens without
transformation. Normal supported upgrades preserve state rather than requiring
a reset.

Breaking or ambiguous transformations require an explicit compatibility and
recovery decision; a version number alone does not authorize a transformation.
The executable allowlist in §10 defines the migrations implemented today.
Unrecognized catalogs remain outside that allowlist; this section does not
introduce an additional migration step.

### 10.5 Unsupported Database Recovery and Reset

When writable `initialize()` rejects an unsupported database catalog, it leaves
the store unchanged. A compatible previous build or a supported recovery
procedure may preserve state. If the operator explicitly chooses to start
fresh, use the following workflow; no automatic deletion or recreation is
performed.

1. **Identify the database path.** `medre storage status --storage-path <path>` reports the resolved database path and a catalog compatibility verdict (`current`, `supported_upgrade`, `unsupported`, `empty_new`, or `unavailable`), read-only and without migrating. Alternatively, `medre paths` prints the resolved state directory containing `medre.sqlite`.
2. **Stop all database users and preserve state if it matters.** Make and verify a SQLite-aware backup in a private location, or preserve the complete matching main database and WAL/SHM file set with all users stopped. Do not copy only the main file: committed transactions may still reside in the WAL. See the [operator reset procedure](../ops/operator-workflows.md#step-by-step-reset-procedure).
3. **Reset deliberately.** Only after verifying the backup or explicitly choosing to discard all state, run the reset command against the resolved path with all database users stopped.
4. **Rerun MEDRE.** The next startup creates a fresh database with the current schema shape.

No data from the old database is carried forward. The reset is total.

`medre storage reset --storage-path <path> --stopped --yes` resets the
stopped store. `--stopped` carries the operator's explicit assertion that
MEDRE and every other database user are stopped, the same assertion the
stopped-state maintenance command requires; without it the reset refuses.
The assertion is the operator's exclusion premise, which the command cannot
verify. The reset also refuses while another writer holds the database's
write lock at that moment — a check that catches active writers only — and
on POSIX holds the reservation through the deletion; on Windows the
reservation is released immediately before deletion. Adding `--backup`
first writes a verified SQLite backup of the core database with a
`.bak-<timestamp>.db` suffix — the same copy `medre storage backup`
creates, containing committed WAL content and passing integrity checks
before publication — before deleting the original file set; the original
WAL/SHM/rollback-journal sidecars are deleted with the database. That
backup is database-consistent, not a stopped-installation snapshot: native identity
material, credentials, and transport-owned stores still require the
stopped-state capture workflow. The reset refuses a SQLite file that
carries no MEDRE schema stamp or whose incompatible catalog lacks
recognizable canonical and delivery authority tables: magic bytes alone
do not establish MEDRE ownership. The command does
not start the runtime or create a new database (that happens on the next
`medre run` or `medre smoke`).

## 11. Durability Guarantees

### 11.1 Committed Transactions Survive Hard Crash

SQLite WAL mode ensures that committed transactions are durable even after `kill -9`, OOM, or power loss. SQLite's crash recovery mechanism handles incomplete WAL frames on the next open.

### 11.2 Events Stored Before Delivery

Every normalized event that enters the pipeline **MUST** be written to durable storage before delivery begins. If the runtime crashes after storing but before delivering, the event is preserved with no delivery receipt.

### 11.3 Receipts Written After Completion

A delivery receipt **MUST** be written after each delivery attempt completes (success or failure). If the runtime crashes during a delivery, no receipt is written for that attempt. An `in_progress` outbox row **MAY** survive the crash and can be reclaimed after lease expiry.

### 11.4 Single-Machine Persistence

MEDRE persists state to a local SQLite database and local filesystem. There is no replication, no remote backup, and no distributed coordination. Operators are **RESPONSIBLE** for database backup, log rotation, and monitoring disk space.

### 11.5 Shutdown Flush

During the Persist phase of shutdown, the runtime **MUST** flush pending SQLite WAL buffers. After this phase completes, all receipts and events produced before shutdown began are durable on disk. This flush does not happen on hard crash.

## 12. Process-Local State (Not Persisted)

The following runtime state is held in memory only and is never written to SQLite or disk:

| State                                | Nature                                              |
| ------------------------------------ | --------------------------------------------------- |
| In-flight deliveries                 | Semaphore-tracked coroutines                        |
| Replay CLI request / iterator        | Async generator iteration                           |
| Named replay target admissions       | **Persisted in delivery outbox**; not process-local |
| `CapacityController` internal gauges | In-memory counters                                  |
| `RouteStats` per-route counters      | In-memory counters                                  |
| `RuntimeAccounting` counters         | In-memory counters                                  |
| Adapter health / connection state    | In-memory                                           |
| Pipeline runner state                | Ephemeral                                           |

The process-local rows above reset to zero or initial state on every startup. Named replay target admissions are intentionally excluded from that statement because they are durable outbox work and retain their `replay_run_id` across restarts.

## 13. Replay/Recovery Interface

### 13.1 Replay Semantics

The canonical event log supports replaying events through the pipeline. Replay is an ephemeral runtime operation, not a durable job system.

| Property                   | Value                                                                                                                                                                                           |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Replay request durability  | The request/selection iterator is in-memory. A non-empty named run becomes durable per dispatchable target when its outbox generation is admitted; pre-filter-only results remain in-memory.    |
| Replay queue               | No separate replay-job queue exists. Admitted delivery work uses the normal durable delivery outbox.                                                                                            |
| Replay resume after crash  | The replay request itself is not resumed. Operators may re-initiate it; already-admitted named targets reuse their durable run claims, while normal retry/recovery owns unfinished outbox work. |
| Replay deduplication       | Non-empty `run_id` atomically owns one outbox generation per dispatchable delivery identity; different/empty run IDs MAY redeliver.                                                             |
| Replay receipt persistence | Yes. Receipts produced by replay or its later retries are persisted with the originating `replay_run_id`.                                                                                       |

### 13.2 Replay Modes

All modes always include the **store** stage (event integrity verification). The
listed target_stages are the complete stage sets including the store baseline
plus any mode-specific stages.

| Mode          | target_stages                       | Description                                                       |
| ------------- | ----------------------------------- | ----------------------------------------------------------------- |
| `STRICT`      | store                               | Verify event integrity only; no routing, rendering, or delivery   |
| `RE_RENDER`   | store, render                       | Re-run rendering for existing events; no routing or delivery      |
| `RE_ROUTE`    | store, route, plan                  | Re-evaluate routing against current routes; no delivery           |
| `BEST_EFFORT` | store, route, plan, render, deliver | Full pipeline re-execution; produces real deliveries and receipts |
| `DRY_RUN`     | store, route, plan, render, deliver | Full pipeline re-execution; delivery stage returns skipped        |

DRY_RUN executes full planning/render/deliver pipeline stages. The deliver
stage runs in skipped/no-op mode — no external delivery side effects occur
and no delivery receipts or native refs are created.

### 13.3 Replay Receipt Traceability

A named replay's initial dispatch carries `source='replay'` and its
`replay_run_id` for run-level grouping. A non-empty `replay_run_id` atomically claims one outbox generation per
full delivery identity, so concurrent executions of that same run cannot create
sibling dispatches in the same storage database. A visible prior `queued` or `sent`
receipt remains a fast suppression path. Same-run duplicate suppression is an
execution result, not a new lifecycle receipt, so it cannot displace the accepted
delivery's current authority. Different or empty run IDs remain repeatable.

If a replay-origin generation later enters the RetryWorker, retry receipts use
`source='retry'` while preserving the same `replay_run_id`; source and replay origin
are orthogonal provenance.

Native message refs created during replay are not tagged with `source` or `replay_run_id`. Replay-produced native refs **MAY** be correlated to their replay origin through the associated `DeliveryReceipt` (which carries `source` and `replay_run_id`), then via the receipt's `delivery_plan_id` / `event_id` linkage.

### 13.4 Replay Constraints

- Replay **MUST NOT** modify existing canonical events, receipts, native refs, or terminal outbox rows. Replay reads historical
  events from storage. In BEST_EFFORT mode, replay delegates delivery to the normal pipeline; that pipeline may create
  new replay-origin `delivery_outbox` rows, initial `delivery_receipts` with `source='replay'` (later retries use `source='retry'` while retaining `replay_run_id`), and outbound
  `native_message_refs`. New outbox rows **MUST** use new attempt identity and **MUST NOT** mutate terminal or active live
  rows. Non-BEST_EFFORT modes are read-only. Derived canonical event creation is not part of current replay semantics.
- Replay **MAY** target specific stages (e.g., re-run transforms only, skip policy).
  When `target_stages` is explicitly provided in a ReplayRequest, replay runs
  the intersection of the requested stages and the mode-allowed stages. The
  default behaviour uses all mode-allowed stages. Operators **SHOULD** include
  `store` when they want integrity verification.
- Replay traceability is not global deduplication. A prior live delivery, a different
  replay run ID, or an empty run ID MAY produce another delivery attempt. A non-empty
  run ID atomically owns one target generation within the shared storage database,
  preventing sibling same-run dispatches. This is still not transport-level
  exactly-once delivery: ambiguous handoff followed by retry/recovery may redispatch.

### 13.5 Crash Recovery

On hard crash:

1. No graceful shutdown. No drain phase.
2. SQLite database is preserved. WAL mode provides crash consistency.
3. In-flight deliveries with outbox items are re-claimable after lease expiry.
4. All process-local state is lost.
5. Restart with the same config. Adapters reconnect autonomously.

To identify events that were stored but never delivered:

```sql
SELECT e.event_id, e.source_adapter, e.created_at
FROM canonical_events e
LEFT JOIN delivery_receipts r ON e.event_id = r.event_id
WHERE r.event_id IS NULL
ORDER BY e.created_at DESC;
```

Events returned by this query are not necessarily unrecoverable. Check the `delivery_outbox` table for matching rows:

```sql
SELECT outbox_id, event_id, delivery_plan_id, target_adapter,
       target_channel, status, lease_until, attempt_number
FROM delivery_outbox
WHERE event_id = ?;
```

An `in_progress` row with a missing or expired lease is re-claimable by `claim_due_outbox_items()` on restart when it is still the newest effective outbox generation for its event-scoped delivery identity. A `queued` row is the durable confirmation-pending disposition (§9.4): it is never reclaimed or re-dispatched, and it leaves `queued` only through evidence-driven settlement or the explicit operator resolution. A `pending` or `retry_wait` row is eligible for automatic retry only while no sibling row represents the same or a newer effective attempt. Older superseded rows remain durable history and are not re-dispatched. Rows with no match indicate the event was stored before outbox creation and cannot be automatically retried.

### 13.6 Database Integrity Verification

Operators **MAY** verify database integrity with:

```bash
sqlite3 {state}/medre.sqlite "PRAGMA integrity_check;"
```

If corrupted, recovery:

```bash
sqlite3 {state}/medre.sqlite ".recover" | sqlite3 {state}/medre-recovered.sqlite
mv {state}/medre.sqlite {state}/medre.sqlite.corrupted
mv {state}/medre-recovered.sqlite {state}/medre.sqlite
```

## 14. Storage Configuration

```python
@dataclass(frozen=True)
class StorageConfig:
    backend: str = "sqlite"           # Backend identifier
    path: str | None = None           # None → {state}/medre.sqlite
```

`backend` identifies the storage backend to use. Only `"sqlite"` is currently supported. `path` overrides the database file location; when `None`, the path is derived from `MedrePaths.database_path`.

## 15. Required Guarantees Summary

| Guarantee                | Requirement                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Atomic writes            | Multi-row lifecycle operations **MUST** commit atomically. Durable ingress couples event/native-ref/work creation; queued-send finalization couples outbound native ref/sent receipt/outbox transition; error-terminal outbox finalization couples the failed receipt and guarded terminal transition; delivery-observation append revalidates exact outbox attempt and admissible state in the same write statement. Partial writes **MUST NOT** leave contradictory evidence. |
| Idempotent correlation   | Duplicate `(adapter, native_channel_id, native_message_id)` tuples **MUST NOT** create duplicate rows.                                                                                                                                                                                                                                                                                                                                                                          |
| Ordered append           | `canonical_events` ordered by `timestamp ASC`. `delivery_receipts` and `delivery_observations` ordered by their independent monotonic `sequence` columns.                                                                                                                                                                                                                                                                                                                       |
| Receipt immutability     | Receipt rows are append-only. No `UPDATE` or `DELETE` on `delivery_receipts`. Capacity rejection creates a new receipt row.                                                                                                                                                                                                                                                                                                                                                     |
| Conversation convergence | `conversation_membership` is rebuildable derived state. Equivalent relation/native-ref facts **MUST** converge to the same semantic projection independent of event arrival order or interrupted repair.                                                                                                                                                                                                                                                                        |
| Evidence immutability    | Conversation repair **MUST NOT** rewrite `canonical_events`, `event_relations`, or `native_message_refs`.                                                                                                                                                                                                                                                                                                                                                                       |
| Concurrent reads         | WAL mode **MUST** be enabled for concurrent reads during writes.                                                                                                                                                                                                                                                                                                                                                                                                                |
| Replay support           | Event log **MUST** support querying by time range, event kind, source adapter, and other filter criteria.                                                                                                                                                                                                                                                                                                                                                                       |
| Schema validation        | `initialize()` **MUST** validate schema version, column shape, foreign keys, and required SQL checks.                                                                                                                                                                                                                                                                                                                                                                           |
| Durable admission        | Canonical event, inbound native ref, and ingress work **MUST** commit in one transaction.                                                                                                                                                                                                                                                                                                                                                                                       |
| Checkpoint safety        | Application-owned cursors **MUST NOT** advance past relevant events that failed durable admission.                                                                                                                                                                                                                                                                                                                                                                              |
| Single database          | There **MUST NOT** be per-adapter MEDRE canonical storage databases; SDK-private protocol stores are separate.                                                                                                                                                                                                                                                                                                                                                                  |

## 16. Storage Ownership Semantics

This section states which code owns each table's rows, who may create/mutate/delete them, and what retention guarantees apply.
The per-column ownership class of every persistent table and column is
defined by the [column classification
contract](storage-column-classification.md).

### 16.1 Ownership Summary

| Table / category                | Creator                                                                            | Mutator                                                           | Deleter                                              | Retention                                                                    |
| ------------------------------- | ---------------------------------------------------------------------------------- | ----------------------------------------------------------------- | ---------------------------------------------------- | ---------------------------------------------------------------------------- |
| `canonical_events`              | Pipeline ingress (after normalization and `ConversationGraphAuthority` assignment) | None (append-only)                                                | None                                                 | Forever                                                                      |
| `event_relations`               | `append()` (inline), `store_relation()` (post-hoc)                                 | None (append-only)                                                | None                                                 | Forever                                                                      |
| `conversation_membership`       | `ConversationProjectionService` from immutable event/relation/native-ref facts     | `ConversationProjectionService` (derived idempotent repair)       | None; rebuilt in place                               | Rebuildable current projection                                               |
| `conversation_projection_state` | `ConversationProjectionService` during startup                                     | `ConversationProjectionService` during rebuild and clean shutdown | None                                                 | Singleton operational marker                                                 |
| `native_message_refs`           | Core pipeline/runtime from adapter-reported native facts                           | None (idempotent insert)                                          | None                                                 | Forever                                                                      |
| `delivery_receipts`             | Pipeline delivery stage, RetryWorker, replay engine                                | None (append-only)                                                | None                                                 | Forever                                                                      |
| `delivery_observations`         | Core runtime from adapter-reported post-handoff transport facts                    | None (append-only)                                                | None                                                 | Forever                                                                      |
| `delivery_outbox`               | Pipeline planner (create), delivery workers (claim/transition)                     | Delivery workers (non-terminal status transitions only)           | None (terminal rows become immutable history)        | Forever                                                                      |
| `durable_ingress_work`          | Durable admission (create), ingress worker (claim/transition)                      | Ingress worker (`pending`/`processing`/`completed`/`failed`)      | None                                                 | Forever                                                                      |
| `delivery_route_retry_bounds`   | Pipeline planner (outbox creation transaction)                                     | None (immutable admission fact)                                   | Telemetry retention sweep                            | Terminal generations: swept after 30 days; non-terminal generations: forever |
| `inbound_pressure_observations` | Runtime admission gate and producer pressure sink (upsert)                         | None (window aggregates upserted, never rewritten)                | Pressure write-path sweep; telemetry retention sweep | Swept: windows older than 30 days                                            |
| `adapter_checkpoints`           | Cursor-owning adapters through runtime-bound storage callbacks                     | Cursor-owning adapters                                            | None                                                 | Forever                                                                      |
| `delivery_handoff_settlements`  | Guarded receipt-less terminal settlement                                           | None (immutable receipt watermark)                                | None                                                 | Forever                                                                      |
| `radio_attempt_progress`        | Owned radio checkpoint API after full outbox claim validation                      | CAS part transitions and restart-to-unknown only                  | None                                                 | Forever                                                                      |
| `plugin_state`                  | Schema-reserved (no current API exposed; planned — not implemented)                | Not exposed                                                       | None                                                 | Reserved / future plugin-defined                                             |
| `_medre_schema_meta`            | `initialize()` (on fresh DB)                                                       | `initialize()` (version row)                                      | None                                                 | Forever                                                                      |

### 16.2 Ownership Rules

1. **`canonical_events` are canonical ingress facts.** Each row records a normalized event after codec processing and ingress-time conversation assignment by `ConversationGraphAuthority`. Rows are never updated or deleted. The stored `root_event_id` / `conversation_id` are historical admission snapshots, not mutable current grouping.

2. **`conversation_membership` is current derived ancestry.** `ConversationProjectionService` recomputes it from immutable events, relation rows, and native refs. Late parents/native mappings may update projection rows, but MUST NOT rewrite the evidence tables. Runtime startup performs a bounded deterministic rebuild before pipeline workers or adapters start after an unclean shutdown, interrupted rebuild, or projection-revision change. A clean current marker skips redundant rebuild work.

3. **`native_message_refs` are native transport correlation facts.** Adapters report them as observations of native-to-canonical mappings. Inserts are idempotent. No code path updates or deletes a native ref.

4. **`delivery_receipts` are append-only delivery evidence.** Every delivery attempt (live, retry, or replay) produces a new receipt row. Existing receipt rows are never modified or deleted. The current delivery status is a projection from the `delivery_status` view (Section 4.5), not a mutable field.

5. **`delivery_outbox` is mutable operational work state until terminal, then immutable operational history.** Non-terminal statuses (`pending`, `in_progress`, `queued`, `retry_wait`) may be updated by delivery workers. Terminal statuses (`sent`, `dead_lettered`, `cancelled`, `abandoned`) are immutable. No code path deletes outbox rows.

   A delayed queue callback that proves send acceptance MUST finalize its
   outbound native ref, supplemental `sent` receipt, and exact
   outbox-attempt transition in one storage transaction. Storage MUST
   re-check the exact `(event_id, delivery_plan_id, target_adapter,
normalized target_channel, outbox_id, attempt_number)` identity and
   finalizable status inside that transaction. A failed guard or failed insert
   MUST leave all three categories unchanged.

6. **`delivery_observations` are append-only post-handoff evidence.** Adapters
   report asynchronous transport facts through the runtime callback; core
   validates exact outbox-attempt correlation and owns persistence. Observation
   rows never rewrite receipts or outbox state. Stale callbacks from attempts
   that have moved to retry, dead-letter, cancellation, or abandonment are
   rejected rather than attached to a newer attempt.

7. **Recovery and orphan detection are bookkeeping, not lifecycle success.**
   The orphan query (Section 13.5) identifies events without receipts, but
   producing a receipt requires an actual delivery attempt. Recovery never
   fabricates a `sent` receipt or transitions an outbox row to terminal without
   a real delivery outcome.

8. **Evidence bundles and operator reports are derived views.** `medre evidence`,
   `medre inspect`, `medre trace`, and diagnostic snapshots query SQLite and
   present projections. They are not authoritative lifecycle state. If a report
   contradicts the receipt chain, the receipts are the authority for MEDRE
   lifecycle; post-handoff observations remain independent transport evidence.

9. **Durable ingress couples acceptance to recoverable work.** Canonical event,
   inbound native ref, and ingress-work creation occur in one transaction. Duplicate
   native admission resolves to the original canonical identity.

10. **Application-owned adapter checkpoints never outrun durable admission.** A
    checkpoint may advance before routing completes only because accepted routable
    events already have persistent ingress work; protocol-specific loss metadata is
    persisted with the cursor.

11. **Schema metadata and catalog validation jointly identify supported state.**
    `_medre_schema_meta` stores `schema_version = 1`. The released SQL snapshot
    identifies the tagged catalog; the version stamp alone does not prove
    compatibility. Column and structural validation (Sections 10.2–10.3) MUST
    reject layouts outside the exact current catalog and declared additive
    predecessors. Published storage changes require compatibility review; the
    existing allowlist does not authorize arbitrary schema transformations.

12. **Adapters report facts; core records persistence.** Adapters surface canonical
    events, adapter delivery facts, and native transport facts to the runtime. Core
    pipeline/runtime code records those facts through storage methods such as
    `append`, `store_native_ref`, and `append_receipt`. Adapters do not own lifecycle
    persistence, do not append receipts directly, and do not mutate storage rows.

13. **Telemetry tables are retention-bounded operational evidence.**
    `inbound_pressure_observations` and `delivery_route_retry_bounds` never
    become canonical events, receipts, or outbox state, and no delivery
    decision reads them once their window or generation is terminal and
    older than the documented 30-day retention window. The pressure write
    path sweeps expired windows at most once per aggregation window, and
    `medre storage sweep-telemetry` applies the same bounds to both tables.
    Bounds of non-terminal generations are live reconciliation facts and
    are never swept; no delivery-evidence table is ever a sweep target. The
    sweep classifies the catalog before deleting and sweeps only a current
    catalog or a recognized additive predecessor: a database without a
    MEDRE schema stamp, without recognizable MEDRE authority tables, or
    carrying an otherwise unsupported catalog is refused and its rows are
    left unchanged.

### 16.3 Spec-Planned Tables

The following tables are documented in Sections 4.8 and 4.9 but are not part of the current SQLite DDL. They are included here to define the intended ownership model for when they are implemented:

| Planned table          | Intended creator                  | Intended retention                |
| ---------------------- | --------------------------------- | --------------------------------- |
| `actors`               | Identity resolution service       | Until explicitly deleted          |
| `native_identities`    | Identity resolution service       | Until explicitly deleted          |
| `actor_identity_links` | Identity resolution service       | Until explicitly deleted          |
| `actor_permissions`    | Authorization service             | Until explicitly revoked          |
| `native_archive`       | Archive-enabled adapters (opt-in) | Configurable (time/count pruning) |

## Stopped-state inventory and maintenance

The stopped-state maintenance command MUST load a bounded regular inventory
file with duplicate JSON keys rejected. Its closed versioned contract is
[stopped-state-inventory.schema.json](../schemas/stopped-state-inventory.schema.json).
Runtime validation MUST also enforce unique file paths, exactly one core
SQLite file owned by `core`, declared ownership for every file, and at least one
selected file for every declared adapter. The inventory is an operator input;
it MUST NOT be presented as adapter discovery or proof of complete SDK state.

Capture and restore MUST require the operator's explicit stopped assertion and
MUST use the selected-state snapshot verification and absent-destination rules.
Verification MUST NOT open an adapter, acquire send authority, or promote an
outbox. Adapter declarations describe capture selection only; snapshot
verification establishes integrity of the captured file set, not completeness
against runtime configuration or authenticity of the operator's inventory.

AdapterSpec.stopped_state_declaration is an optional lazy symbol reference to
an SDK-free adapter declaration. Core MUST resolve it only during maintenance
planning, exclusion checking, or configured capture. Missing, unloadable, or non-conforming
declarations MUST report unsupported coverage rather than infer native paths.
Adapter callback results MUST match the coverage or exclusion contract;
unexpected callback errors MUST become typed maintenance failures without
exposing adapter exception messages through the CLI. Configuration preparation
failures MUST use the same sanitized CLI refusal path.

The CLI `check` command MUST release acquired exclusion primitives at exit.
Retaining exclusion during capture requires the library context to remain held
across the capture operation. Adapters MUST close partially acquired exclusion
resources before propagating an acquisition failure or cancellation; core owns
cleanup only after the adapter returns a valid exclusion object. No exclusion
check proves another host with the same identity is inactive.

The `capture-config` command MUST require the stopped assertion, prepare each
enabled instance once, and retain supported file-backed adapter exclusion
through native metadata resolution and snapshot publication. An adapter MAY
implement the optional `NativeStateResolver.resolve_coverage` callback to
resolve bounded read-only native metadata while exclusion is held. Ordinary
configuration-only `coverage` and `plan` MUST NOT invoke that callback or
perform native filesystem discovery. Neither callback may start an SDK, open
a native session, or acquire delivery authority.

Configured capture MUST refuse unsupported or externally managed host state,
required adapter exports, resolved coverage for a different instance, and
file-backed coverage without required files. Such refusal MUST NOT publish a
partial snapshot. Fake, stateless-local, and device-attached declarations may
select zero host files; this does not mean that server credentials or device
firmware identity were backed up. Adapter exclusions MUST unwind in reverse
order on success, error, or cancellation. Core SQLite writer exclusion remains
the snapshot API's per-database `BEGIN IMMEDIATE` guard, not an additional
profile lease or proof that the original runtime cannot start.

The earlier `capture --inventory` path MUST retain its explicit selected-file
meaning. A successful independent `check`, a checksum, or a restored lock file
MUST NOT be treated as continuous ownership or complete-installation evidence.

## Stopped selected-state snapshots

The maintenance snapshot API MUST require an explicit stopped-runtime assertion
for capture and restore. This assertion MUST NOT be treated as proof that native
workers have exited or that the selected adapter inventory is complete.
Exactly one selected core database is required; the caller selects every other
ledger and identity needed by its installation.

Each `SnapshotEntry` and manifest row MUST declare an explicit `format` of
`sqlite` or `opaque`, independently of its semantic role. Core database entries
MUST use `sqlite`. Entry construction and manifest parsing MUST share validation;
malformed field types MUST raise `ValueError` before file access. Every selected
SQLite file MUST use SQLite backup, including committed WAL content. Each SQLite
backup MUST pass integrity and foreign-key checks. Opaque inputs MUST NOT be plaintext SQLite or have a nonempty
`-wal` or `-journal` companion; unsupported encrypted state requires a qualified
adapter export. Opaque files are copied through regular-file descriptors;
paths, symlinks and duplicate manifest fields MUST be rejected when invalid.
The published manifest follows
[stopped-state-snapshot.schema.json](../schemas/stopped-state-snapshot.schema.json).

Restore MUST retain the digests obtained during verification and validate staged
bytes against those immutable digests before publication. Comparing a copy only
to a later read of its mutable source is insufficient. Capture and restore MUST
reserve an absent destination exclusively and MUST NOT replace a directory
created by another caller during staging. The resolved output location MUST stay
outside its source for capture and restore; lexical path spelling is insufficient.
An empty reservation can be visible before complete content is renamed into
place; it is not a verified snapshot.

This API MUST NOT reopen delivery work, authorize replay or switch a running
installation. Checksums establish integrity relative to the supplied manifest,
not authenticity. Encrypted native stores and transport-specific companion files
require a separately qualified inventory. This API does not claim crash-durable
publication across filesystem or power failure.

### Original-attempt radio packet observations

`append_radio_packet_observation` is append-only and transactionally checks the
retained accepted packet at its original attempt, including after an ordinary
retry has advanced the parent generation. It does not weaken the existing
current-attempt guard for generic delivery observations. A native ID,
original-attempt ordinal, channel, event, plan and adapter must match the
storage-owned checkpoint and parent. Observations never alter terminal outbox
history or issue a delivery receipt. Duplicate observation IDs create no
additional evidence. The native producer remains responsible for independent
ACK source authority; historical admission is not ACK authentication.

### Native snapshot filenames

Selected installation-relative paths MAY contain POSIX-native colon characters
such as a Matrix account ID. Capture, verification and restoration MUST reject
such paths on Windows before opening selected files because Windows can treat
a colon as an alternate data stream. These snapshots require a POSIX restore
host; no SDK filename translation is performed. Drive spellings in any path
component, backslashes, traversal, empty components and absolute paths MUST
remain rejected on every host. The manifest schemas describe the shared lexical
shape; host representability is an additional runtime check.
