"""Schema DDL, indexes, and schema-version metadata.

This module owns all database-shape definitions used by the SQLite storage
backend. The released baseline has schema version ``1``; the stamp alone
does not establish compatibility. Only explicitly allowlisted exact predecessor
layouts can be migrated. Published catalog changes require compatibility
review and deliberate versioning.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Schema DDL
# ---------------------------------------------------------------------------

_SCHEMA: str = """
CREATE TABLE IF NOT EXISTS canonical_events (
    event_id TEXT PRIMARY KEY,
    event_kind TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    timestamp TEXT NOT NULL,
    source_adapter TEXT NOT NULL,
    source_transport_id TEXT NOT NULL,
    source_channel_id TEXT,
    parent_event_id TEXT,
    lineage TEXT NOT NULL DEFAULT '[]',
    payload TEXT NOT NULL DEFAULT '{}',
    metadata TEXT NOT NULL DEFAULT '{}',
    depth INTEGER NOT NULL DEFAULT 0,
    trace_id TEXT,
    root_event_id TEXT,
    conversation_id TEXT,
    source_native_adapter TEXT,
    source_native_channel_id TEXT,
    source_native_message_id TEXT,
    source_native_thread_id TEXT,
    created_at TEXT NOT NULL
);

-- Typed admission routing facts, separated at write time from the opaque
-- event metadata JSON.  One row per event whose admission metadata carried
-- the routing namespace; absence of a row is the standing fact that no
-- routing decision was accepted at admission.  Values are bounded route
-- identifiers, the fanout group, and the bounded route trace, written once
-- in the admission transaction and never rewritten.  These facts do NOT
-- authorize retention, reads, or collection.
CREATE TABLE IF NOT EXISTS event_routing_facts (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    matched_routes TEXT NOT NULL CHECK (json_valid(matched_routes) AND json_type(matched_routes) = 'array'),
    fanout_group TEXT,
    route_trace TEXT NOT NULL CHECK (json_valid(route_trace) AND json_type(route_trace) = 'array' AND json_array_length(route_trace) <= 16),
    recorded_at TEXT NOT NULL
);

-- One current, immutable admission fact per canonical body.  Absence of a
-- body is not an empty string.  These facts do NOT authorize retention, reads,
-- or collection: those require separately implemented consumer authority.
CREATE TABLE IF NOT EXISTS event_body_identity (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    version INTEGER NOT NULL CHECK (version = 1),
    present_at_admission INTEGER NOT NULL CHECK (present_at_admission IN (0, 1)),
    recorded_at TEXT NOT NULL
);

-- Canonical body text is stored separately from identity and envelope JSON.
-- No row means no text; an empty string is an explicitly present body.
-- This table is not a grant. It must not be exposed by ordinary inspection.
CREATE TABLE IF NOT EXISTS event_body_content (
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    field TEXT NOT NULL CHECK (field IN ('body', 'text')),
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (event_id, field)
);

-- One durable dependency per content owner. The ingress owner is admitted
-- atomically with the event and durable work; each outbox owner is created
-- atomically with its outbox generation. No collector runs in this slice.
CREATE TABLE IF NOT EXISTS event_content_dependencies (
    event_id TEXT NOT NULL REFERENCES event_body_identity(event_id),
    owner_kind TEXT NOT NULL CHECK (owner_kind IN ('ingress', 'append', 'outbox')),
    owner_id TEXT NOT NULL CHECK (length(owner_id) > 0),
    acquired_at TEXT NOT NULL,
    deadline TEXT,
    released_at TEXT,
    PRIMARY KEY (event_id, owner_kind, owner_id),
    CHECK (deadline IS NULL OR acquired_at < deadline)
);

-- Explicit opt-in content read policy. No implicit grant is created by
-- admission. The immutable event-level hard ceiling is set once, on first
-- authorized policy installation; future grants cannot extend it.
CREATE TABLE IF NOT EXISTS event_content_access_policies (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    version INTEGER NOT NULL CHECK (version = 1),
    hard_ceiling TEXT NOT NULL,
    allowed_consumers TEXT NOT NULL CHECK (json_valid(allowed_consumers)),
    max_optional_hold_microseconds INTEGER NOT NULL CHECK (max_optional_hold_microseconds > 0),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_content_access_grants (
    event_id TEXT NOT NULL REFERENCES event_content_access_policies(event_id),
    scope TEXT NOT NULL CHECK (scope = 'body'),
    consumer TEXT NOT NULL CHECK (length(consumer) BETWEEN 1 AND 128),
    issued_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    expired_at TEXT,
    PRIMARY KEY(event_id, scope, consumer),
    CHECK (issued_at < expires_at)
);

-- Immutable logical-collection receipt. Does not claim physical erasure or
-- removal of provider/native/backup copies. Retains dedup and admission facts.
CREATE TABLE IF NOT EXISTS event_content_collection_log (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    collected_at TEXT NOT NULL,
    policy TEXT NOT NULL CHECK (policy = 'relay-only'),
    rows_removed INTEGER NOT NULL CHECK (rows_removed >= 0),
    logical_bytes_removed INTEGER NOT NULL CHECK (logical_bytes_removed >= 0)
);

-- Immutable hard-ceiling enforcement receipt. Written by the guarded
-- ceiling-enforcement transition when one event's immutable hard ceiling
-- elapsed and the ceiling purge of every enumerated content store committed
-- and verified. Content-free counters only; presence is the durable fact
-- that enforcement completed for this event and no content may be
-- resurrected for it. It does not claim physical erasure of SQLite free
-- pages, WAL, provider copies, or backups.
CREATE TABLE IF NOT EXISTS event_content_ceiling_log (
    event_id TEXT NOT NULL PRIMARY KEY REFERENCES canonical_events(event_id),
    enforced_at TEXT NOT NULL,
    ceiling TEXT NOT NULL,
    rows_removed INTEGER NOT NULL CHECK (rows_removed >= 0),
    logical_bytes_removed INTEGER NOT NULL CHECK (logical_bytes_removed >= 0),
    blobs_removed INTEGER NOT NULL CHECK (blobs_removed >= 0),
    blob_bytes_removed INTEGER NOT NULL CHECK (blob_bytes_removed >= 0)
);

-- Durable content-retention activation epochs. One append-only row per
-- relay-only policy activation; the admission watermark is the store's
-- maximum local admission created_at observed inside the activation
-- transaction (NULL only when the store held no events then), and every
-- retention sweep is bounded to events admitted strictly after it, so
-- pre-activation history is never swept. The heartbeat column only moves
-- forward. This table is not event-scoped, holds no content, references no
-- event, and never authorizes deletion.
CREATE TABLE IF NOT EXISTS content_retention_epochs (
    epoch INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL CHECK (mode = 'relay-only'),
    activated_at TEXT NOT NULL,
    admission_watermark TEXT,
    last_observed_active_at TEXT,
    activated_by TEXT NOT NULL CHECK (activated_by IN ('runtime-first-start','operator'))
);

CREATE TABLE IF NOT EXISTS event_relations (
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

-- Relation excerpts are content, not relation identity. Native target refs
-- stay in event_relations even when the text excerpt becomes unavailable.
CREATE TABLE IF NOT EXISTS event_relation_excerpts (
    relation_id INTEGER NOT NULL REFERENCES event_relations(id),
    excerpt TEXT NOT NULL,
    UNIQUE (relation_id)
);

CREATE TABLE IF NOT EXISTS conversation_membership (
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

CREATE TABLE IF NOT EXISTS conversation_projection_state (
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

CREATE TABLE IF NOT EXISTS native_message_refs (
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

CREATE TABLE IF NOT EXISTS delivery_receipts (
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
    CHECK (source IN ('live', 'retry', 'replay')),
    CHECK (source != 'live' OR replay_run_id IS NULL),
    CHECK (replay_run_id IS NULL OR (length(replay_run_id) > 0 AND replay_run_id = trim(replay_run_id))),
    CHECK (capability_level IS NULL OR capability_level IN ('native', 'fallback', 'unsupported')),
    CHECK (delivery_strategy IS NULL OR delivery_strategy IN ('direct', 'fallback_text', 'skip', 'propagated', 'opportunistic', 'paper')),
    CHECK (confirmation_level IN ('unknown', 'local_queue', 'local_transport', 'remote_service', 'end_to_end'))
);

-- delivery_status view: one row per unique (event_id, delivery_plan_id,
-- target_adapter, target_channel) tuple.  Outbox-backed receipts are current only when the
-- outbox row points at that receipt_id; receipts that lost a guarded outbox
-- transition remain immutable historical evidence but do not become current
-- status merely because they were appended later.
-- COALESCE(target_channel, '') in GROUP BY ensures that NULL and '' channels
-- are treated as the same group, avoiding duplicate rows when some receipts
-- have NULL and others have '' for target_channel.
-- Drop and recreate to ensure column shape stays current.
DROP VIEW IF EXISTS delivery_status;
CREATE VIEW delivery_status AS
WITH authoritative_receipts AS (
    SELECT dr.*, NULL AS committed_attempt
    FROM delivery_receipts dr
    WHERE dr.outbox_id IS NULL
    UNION ALL
    SELECT dr.*, o.attempt_number AS committed_attempt
    FROM delivery_receipts dr
    JOIN delivery_outbox o
      ON o.outbox_id = dr.outbox_id
     AND o.receipt_id = dr.receipt_id
),
ranked AS (
    SELECT dr.*,
           CASE
               WHEN outbox_id IS NULL THEN
                   ROW_NUMBER() OVER (
                       PARTITION BY event_id, delivery_plan_id, target_adapter,
                                    COALESCE(target_channel, ''), (outbox_id IS NULL)
                       ORDER BY sequence DESC
                   )
               ELSE
                   ROW_NUMBER() OVER (
                       PARTITION BY event_id, delivery_plan_id, target_adapter,
                                    COALESCE(target_channel, ''), (outbox_id IS NULL)
                       ORDER BY committed_attempt DESC, sequence DESC
                   )
           END AS class_rank
    FROM authoritative_receipts dr
),
candidates AS (
    SELECT * FROM ranked WHERE class_rank = 1
),
current_rows AS (
    SELECT c.*,
           ROW_NUMBER() OVER (
               PARTITION BY event_id, delivery_plan_id, target_adapter,
                            COALESCE(target_channel, '')
               ORDER BY sequence DESC
           ) AS authority_rank
    FROM candidates c
)
SELECT sequence, receipt_id, event_id, delivery_plan_id,
       target_adapter, target_channel, route_id, status,
       receipt_kind, failure_kind,
       capability_level, capability_field, delivery_strategy,
       adapter_message_id, next_retry_at, attempt_number,
       parent_receipt_id, source, replay_run_id,
       retry_max_attempts, retry_backoff_base,
       retry_max_delay, retry_jitter,
       outbox_id, confirmation_level, created_at
FROM current_rows
WHERE authority_rank = 1;

CREATE TABLE IF NOT EXISTS delivery_outbox (
    outbox_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    route_id TEXT NOT NULL DEFAULT '',
    delivery_plan_id TEXT NOT NULL,
    target_adapter TEXT NOT NULL,
    target_channel TEXT,
    target_address TEXT,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    active_attempt INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    failure_kind TEXT,
    next_attempt_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_attempt_at TEXT,
    locked_at TEXT,
    lease_until TEXT,
    worker_id TEXT,
    payload_hash TEXT,
    receipt_id TEXT,
    parent_receipt_id TEXT,
    dispatch_source TEXT NOT NULL DEFAULT 'live',
    replay_run_id TEXT,
    metadata TEXT NOT NULL DEFAULT '{}',
    UNIQUE(event_id, delivery_plan_id, target_adapter, target_channel, attempt_number),
    CHECK (attempt_number >= 0),
    CHECK (active_attempt IS NULL OR active_attempt = attempt_number + 1),
    CHECK (active_attempt IS NULL OR status = 'in_progress'),
    CHECK (status IN ('pending', 'in_progress', 'queued', 'sent', 'retry_wait', 'dead_lettered', 'cancelled', 'abandoned')),
    CHECK (dispatch_source IN ('live', 'replay', 'retry')),
    CHECK (dispatch_source != 'live' OR replay_run_id IS NULL),
    CHECK (replay_run_id IS NULL OR (length(replay_run_id) > 0 AND replay_run_id = trim(replay_run_id)))
);

-- Receipt-less handoff settlement: immutable, content-free append-order fence.
-- The receipt watermark is captured in the terminal transition transaction.
CREATE TABLE IF NOT EXISTS delivery_handoff_settlements (
    outbox_id TEXT PRIMARY KEY REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    receipt_watermark INTEGER NOT NULL CHECK (receipt_watermark >= 0)
);

-- Content-free exact-attempt uncertainty evidence. The free-form diagnostic
-- can be purged at the hard ceiling without losing late-ACK correlation.
-- An explicit non-uncertain failure classification durably transitions the
-- same attempt to ``superseded_native_handoff`` so a later purge of the
-- diagnostic cannot revive closed uncertainty. Neither state grants another
-- transport dispatch.
CREATE TABLE IF NOT EXISTS delivery_handoff_uncertainty (
    outbox_id TEXT NOT NULL PRIMARY KEY REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    state TEXT NOT NULL CHECK (state IN ('uncertain_native_handoff', 'superseded_native_handoff'))
);

-- Acceptance facts survive deletion of radio wire plans at the ceiling.
-- Only a previously accepted, exact original packet is recorded. Retaining
-- the identity never reconstructs a payload or authorizes submission.
CREATE TABLE IF NOT EXISTS radio_accepted_part_facts (
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    ordinal INTEGER NOT NULL CHECK (ordinal BETWEEN 1 AND 128),
    native_channel_id TEXT,
    native_message_id TEXT NOT NULL CHECK (length(native_message_id) > 0),
    PRIMARY KEY (outbox_id, attempt_number, ordinal)
);

-- Non-authorizing packet scope survives clearing observation metadata.
-- Event-scoped evidence-only radio progress survives loss of all wire plans;
-- states include accepted, submitting and unknown, so the projection is
-- evidence of progress, not by itself proof of acceptance.
CREATE TABLE IF NOT EXISTS radio_attempt_evidence_summaries (
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    provenance_json TEXT NOT NULL CHECK (json_valid(provenance_json)),
    parts_json TEXT NOT NULL CHECK (json_valid(parts_json)),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    PRIMARY KEY (outbox_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS delivery_observation_scopes (
    observation_id TEXT NOT NULL PRIMARY KEY REFERENCES delivery_observations(observation_id),
    scope_json TEXT NOT NULL CHECK (json_valid(scope_json))
);

CREATE TABLE IF NOT EXISTS delivery_observations (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id TEXT UNIQUE NOT NULL,
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    delivery_plan_id TEXT NOT NULL,
    target_adapter TEXT NOT NULL,
    target_channel TEXT,
    native_channel_id TEXT,
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL,
    adapter_message_id TEXT,
    state TEXT NOT NULL,
    confirmation_level TEXT NOT NULL DEFAULT 'unknown',
    metadata TEXT NOT NULL DEFAULT '{}',
    observed_at TEXT NOT NULL,
    CHECK (attempt_number >= 1),
    CHECK (state IN ('delivered', 'failed', 'rejected', 'cancelled')),
    CHECK (confirmation_level IN ('unknown', 'local_queue', 'local_transport', 'remote_service', 'end_to_end'))
);

-- An exact-attempt serial for every stored packet-scope insertion, repair, or
-- removal. A scope row count cannot fence an in-place repair: revisions are
-- advanced by triggers in the same transaction as every scope mutation.
-- Only content-free identities and a monotone integer are retained.
CREATE TABLE IF NOT EXISTS delivery_observation_scope_versions (
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    revision INTEGER NOT NULL CHECK (revision >= 1),
    PRIMARY KEY (outbox_id, attempt_number)
);

CREATE TRIGGER IF NOT EXISTS trg_scope_version_insert
AFTER INSERT ON delivery_observation_scopes
BEGIN
    INSERT INTO delivery_observation_scope_versions (outbox_id, attempt_number, revision)
    SELECT o.outbox_id, o.attempt_number, 1 FROM delivery_observations o
    WHERE o.observation_id=NEW.observation_id
    ON CONFLICT(outbox_id, attempt_number) DO UPDATE SET revision=revision+1;
END;

CREATE TRIGGER IF NOT EXISTS trg_scope_version_update
AFTER UPDATE OF scope_json ON delivery_observation_scopes
WHEN OLD.scope_json IS NOT NEW.scope_json
BEGIN
    INSERT INTO delivery_observation_scope_versions (outbox_id, attempt_number, revision)
    SELECT o.outbox_id, o.attempt_number, 1 FROM delivery_observations o
    WHERE o.observation_id=NEW.observation_id
    ON CONFLICT(outbox_id, attempt_number) DO UPDATE SET revision=revision+1;
END;

CREATE TRIGGER IF NOT EXISTS trg_scope_version_delete
AFTER DELETE ON delivery_observation_scopes
BEGIN
    INSERT INTO delivery_observation_scope_versions (outbox_id, attempt_number, revision)
    SELECT o.outbox_id, o.attempt_number, 1 FROM delivery_observations o
    WHERE o.observation_id=OLD.observation_id
    ON CONFLICT(outbox_id, attempt_number) DO UPDATE SET revision=revision+1;
END;

-- Free-form delivery diagnostic text, separated at write time from the durable
-- delivery facts that remain inline in the evidence rows.  One append-only row
-- per written field; evidence rows carry no inline diagnostic columns and
-- every read resolves text from this table.  A diagnostic row is written in the same transaction as its
-- parent evidence row, so it never exists without that parent.  Structured
-- provider metadata stays inline and content-classified in its family table.
CREATE TABLE IF NOT EXISTS delivery_evidence_diagnostics (
    diag_id INTEGER PRIMARY KEY AUTOINCREMENT,
    family TEXT NOT NULL CHECK (family IN ('receipt', 'observation', 'outbox', 'ingress')),
    row_id TEXT NOT NULL CHECK (length(row_id) > 0),
    attempt INTEGER NOT NULL CHECK (attempt >= 0),
    field TEXT NOT NULL CHECK (field IN ('error', 'capability_reason', 'rendering_evidence', 'failure_kind_detail', 'error_summary', 'last_error')),
    diagnostic TEXT NOT NULL,
    created_at TEXT NOT NULL
);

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

-- Content-free retry bounds for one outbox generation, captured at admission
-- from the accepted route's resolved retry policy.  Written once atomically
-- with the outbox row and never rewritten: numeric/boolean policy facts
-- carry no message content or content-derived bytes.  After ceiling
-- enforcement retires the frozen dispatch context, post-erasure reconciliation
-- reads these bounds instead of any current configuration.  Their presence
-- governs retry-budget arithmetic only; it never authorizes another native
-- send.  The telemetry retention sweep removes these bounds once the outbox
-- generation is terminal and past the documented 30-day retention window.
CREATE TABLE IF NOT EXISTS delivery_route_retry_bounds (
    outbox_id TEXT PRIMARY KEY REFERENCES delivery_outbox(outbox_id),
    max_attempts INTEGER NOT NULL CHECK (max_attempts >= 1),
    backoff_base REAL NOT NULL CHECK (backoff_base >= 0),
    max_delay_seconds REAL NOT NULL CHECK (max_delay_seconds >= 0),
    jitter INTEGER NOT NULL CHECK (jitter IN (0, 1))
);

-- Frozen outbox dispatch work snapshot: the privately owned accepted work
-- context for one outbox generation.  Written atomically with its outbox row,
-- read only under the exact outbox identity by the recovery path, and retired
-- (deleted) atomically by guarded terminal settlement.  Historical rows that
-- predate this table keep their inline delivery_outbox.metadata bytes as the
-- frozen context; those inline bytes are never transformed.
CREATE TABLE IF NOT EXISTS delivery_outbox_snapshots (
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 0),
    snapshot_version INTEGER NOT NULL CHECK (snapshot_version = 1),
    snapshot_kind TEXT NOT NULL CHECK (snapshot_kind IN ('staged', 'direct')),
    context_json TEXT NOT NULL CHECK (json_valid(context_json)),
    created_at TEXT NOT NULL,
    PRIMARY KEY (outbox_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS durable_ingress_work (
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

CREATE TABLE IF NOT EXISTS adapter_checkpoints (
    adapter_id TEXT NOT NULL,
    stream TEXT NOT NULL,
    cursor TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(adapter_id, stream)
);

-- Durable attachment content.  Content-addressed: one row per unique
-- retained byte string; identical content admitted twice stores once and
-- consumes quota once.  ``data`` is the plaintext payload (see
-- docs/spec/security-privacy.md); ordinary event queries never select it.
CREATE TABLE IF NOT EXISTS attachment_blobs (
    content_ref TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
    media_kind TEXT,
    mime_type TEXT,
    created_at TEXT NOT NULL,
    data BLOB NOT NULL
);

-- Event → content association.  One primary attachment per canonical
-- event; the association is the only authority for loading retained bytes
-- for an event (a content_ref named in a render payload without this
-- association is forged and must fail).
CREATE TABLE IF NOT EXISTS event_attachment_associations (
    event_id TEXT PRIMARY KEY REFERENCES canonical_events(event_id),
    content_ref TEXT NOT NULL REFERENCES attachment_blobs(content_ref),
    created_at TEXT NOT NULL
);

-- Pre-admission inbound pressure aggregates.  One row per (window,
-- source, outcome); counters only — no arrival ever persists payload,
-- sender, or transport-native content here.  Written before durable
-- admission, so it is the only durable trace of arrivals the admission
-- gate turned away and of producer-side staging that never reached it.
-- Required in the strict prerelease shape, alongside the attachment
-- tables; incompatible state is never repaired.
CREATE TABLE IF NOT EXISTS inbound_pressure_observations (
    window_start INTEGER NOT NULL,
    source TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('rejected', 'timed_out', 'deferred', 'scheduled', 'overflow', 'cancelled_before_admission')),
    count INTEGER NOT NULL CHECK (count > 0),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(window_start, source, outcome)
);

-- Accounting-gap records for admission-gate refusal evidence retained
-- across a detected storage outage.  One append-only row per detected
-- outage interval: content-free interval bounds and saturating counters
-- only — no adapter identity, window, payload, sender, or
-- transport-native content.  The row exists so post-recovery state
-- distinguishes "zero refusals occurred during the outage" from
-- "refusals occurred and some retained facts were discarded"; it never
-- becomes a canonical event, receipt, or outbox entry.
CREATE TABLE IF NOT EXISTS inbound_pressure_outage_gaps (
    gap_id INTEGER PRIMARY KEY AUTOINCREMENT,
    gap_token TEXT NOT NULL UNIQUE CHECK (length(gap_token) = 32),
    opened_at TEXT NOT NULL,
    recovered_at TEXT NOT NULL,
    refusals_observed INTEGER NOT NULL CHECK (refusals_observed >= 0),
    refusals_retained INTEGER NOT NULL CHECK (refusals_retained >= 0),
    refusals_discarded INTEGER NOT NULL CHECK (refusals_discarded >= 0)
);

CREATE TABLE IF NOT EXISTS plugin_state (
    plugin_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(plugin_id, key)
);

-- Operator decisions are immutable audit evidence, not native-send grants.
-- The action vocabulary covers the exact unstarted cancellation and the
-- audit-only exact-target resolve/resume acknowledgements.
CREATE TABLE IF NOT EXISTS operator_delivery_decisions (
    decision_id TEXT PRIMARY KEY,
    actor_id TEXT NOT NULL,
    event_id TEXT NOT NULL REFERENCES canonical_events(event_id),
    delivery_plan_id TEXT NOT NULL,
    target_adapter TEXT NOT NULL,
    target_channel TEXT,
    outbox_id TEXT NOT NULL REFERENCES delivery_outbox(outbox_id),
    observed_generation INTEGER NOT NULL,
    observed_updated_at TEXT NOT NULL,
    observed_status TEXT NOT NULL,
    action TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    CHECK (action IN ('cancel_unstarted', 'resolve_uncertain', 'resume_scheduled')),
    CHECK (observed_status IN ('pending', 'retry_wait')),
    CHECK (observed_generation >= 0)
);

CREATE TABLE IF NOT EXISTS _medre_schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Targeted indexes matching actual query patterns.
# Run AFTER shape validation so incompatible databases fail with a clear
# StorageInitializationError before index creation is attempted.
# native_message_refs(adapter, native_channel_id, native_message_id) is already
# covered by the UNIQUE constraint autoindex; no manual duplicate is needed.
_INDEXES: str = """
CREATE INDEX IF NOT EXISTS idx_events_timestamp
    ON canonical_events(timestamp, event_id);
-- Retention candidate discovery pages the stable local admission ordering;
-- event IDs are deliberately not assumed to be chronological.
CREATE INDEX IF NOT EXISTS idx_events_admission_order
    ON canonical_events(created_at, event_id);
CREATE INDEX IF NOT EXISTS idx_relations_event_id
    ON event_relations(event_id, id);
CREATE INDEX IF NOT EXISTS idx_relations_target_event_id
    ON event_relations(target_event_id);
CREATE INDEX IF NOT EXISTS idx_relations_target_native_ref
    ON event_relations(target_native_adapter, target_native_channel_id, target_native_message_id);
CREATE INDEX IF NOT EXISTS idx_nrefs_event_created
    ON native_message_refs(event_id, created_at);
CREATE INDEX IF NOT EXISTS idx_receipts_event
    ON delivery_receipts(event_id, sequence);
CREATE INDEX IF NOT EXISTS idx_receipts_outbox_attempt
    ON delivery_receipts(outbox_id, attempt_number, sequence);
CREATE INDEX IF NOT EXISTS idx_receipts_replay_run
    ON delivery_receipts(replay_run_id);
CREATE INDEX IF NOT EXISTS idx_receipts_source
    ON delivery_receipts(source, replay_run_id);
-- Lineage index for unresolved-delivery recovery scans: matches the
-- correlated current-outcome predicate for (event, plan, adapter, channel),
-- including the COALESCE normalization of NULL/'' channel values.
-- replay_run_id is receipt provenance and is intentionally not part of the
-- lineage key.
CREATE INDEX IF NOT EXISTS idx_receipts_lineage
    ON delivery_receipts(event_id, delivery_plan_id, target_adapter,
                         COALESCE(target_channel, ''), sequence);
CREATE INDEX IF NOT EXISTS idx_receipts_retry_due
    ON delivery_receipts(status, failure_kind, next_retry_at);
CREATE INDEX IF NOT EXISTS idx_receipts_parent_retry
    ON delivery_receipts(parent_receipt_id, source);
CREATE INDEX IF NOT EXISTS idx_operator_decisions_event
    ON operator_delivery_decisions(event_id, outbox_id, recorded_at);
CREATE INDEX IF NOT EXISTS idx_outbox_due
    ON delivery_outbox(status, next_attempt_at);
-- Deadline cleanup resumes in admission order without sorting the backlog.
CREATE INDEX IF NOT EXISTS idx_outbox_deadline_cleanup_order
    ON delivery_outbox(created_at, outbox_id)
    WHERE status IN ('pending', 'retry_wait') AND active_attempt IS NULL
      AND worker_id IS NULL AND locked_at IS NULL AND lease_until IS NULL;
-- One-per-adapter claims probe active owners by adapter before lease expiry.
CREATE INDEX IF NOT EXISTS idx_outbox_active_adapter
    ON delivery_outbox(target_adapter, status, lease_until);
CREATE INDEX IF NOT EXISTS idx_outbox_plan_target
    ON delivery_outbox(delivery_plan_id, target_adapter, target_channel);
CREATE INDEX IF NOT EXISTS idx_outbox_event
    ON delivery_outbox(event_id);
-- A frozen work snapshot has one owner: the exact outbox row.  The
-- creation generation is recorded for provenance, not to permit multiple
-- competing work documents for one outbox ID.
CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_snapshot_owner_unique
    ON delivery_outbox_snapshots(outbox_id);
CREATE INDEX IF NOT EXISTS idx_outbox_event_created
    ON delivery_outbox(event_id, created_at, outbox_id);
CREATE INDEX IF NOT EXISTS idx_outbox_lineage
    ON delivery_outbox(
        event_id, delivery_plan_id, target_adapter,
        COALESCE(target_channel, ''), attempt_number
    );
-- A non-empty replay run ID is a durable idempotency key for one logical
-- delivery target.  The expression normalizes NULL/'' target channels exactly
-- like DeliveryIdentity so concurrent executions of the same replay run
-- cannot allocate sibling outbox generations.
CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_replay_run_identity_unique
    ON delivery_outbox(
        event_id, delivery_plan_id, target_adapter,
        COALESCE(target_channel, ''), replay_run_id
    )
    WHERE replay_run_id IS NOT NULL AND replay_run_id <> '';
CREATE INDEX IF NOT EXISTS idx_observations_event
    ON delivery_observations(event_id, sequence);
CREATE INDEX IF NOT EXISTS idx_observations_outbox
    ON delivery_observations(outbox_id, attempt_number, sequence);
-- Diagnostic coalescing reads resolve one evidence row's separated fields by
-- family and row identity; diag_id breaks recency ties in append order.
CREATE INDEX IF NOT EXISTS idx_diagnostics_identity
    ON delivery_evidence_diagnostics(family, row_id, field, diag_id);
CREATE INDEX IF NOT EXISTS idx_ingress_work_claim
    ON durable_ingress_work(status, lease_until, created_at);
-- SQLite treats NULL != NULL in UNIQUE constraints.  This partial unique
-- index closes the gap: no two outbox items with NULL target_channel can
-- share the same (event_id, delivery_plan_id, target_adapter, attempt_number) tuple.
CREATE UNIQUE INDEX IF NOT EXISTS idx_outbox_null_channel_unique
    ON delivery_outbox(event_id, delivery_plan_id, target_adapter, attempt_number)
    WHERE target_channel IS NULL;
-- Hard-ceiling enforcement resumes in ceiling order without sorting the
-- whole policy table: elapsed ceilings page in a stable (hard_ceiling,
-- event_id) keyset ordering.
CREATE INDEX IF NOT EXISTS idx_ceiling_enforcement_order ON event_content_access_policies(hard_ceiling, event_id);
CREATE INDEX IF NOT EXISTS idx_attachment_associations_content_ref ON event_attachment_associations(content_ref);
"""

# ---------------------------------------------------------------------------
# Schema versioning
# ---------------------------------------------------------------------------

_EXPECTED_SCHEMA_VERSION: int = 1
"""Published schema version 1. The tagged 0.1.0 catalog is the baseline.

The version is checked on every initialize call, but the stamp alone is not
proof of compatibility. Exact catalog validation and guarded, allowlisted
migrations determine whether a database can open. Published state changes
require compatibility review under the versioning policy.
"""

# ---------------------------------------------------------------------------
# Required column inventory  (derived from _SCHEMA DDL above)
# ---------------------------------------------------------------------------

_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "canonical_events": frozenset(
        {
            "event_id",
            "event_kind",
            "schema_version",
            "timestamp",
            "source_adapter",
            "source_transport_id",
            "source_channel_id",
            "parent_event_id",
            "lineage",
            "payload",
            "metadata",
            "depth",
            "trace_id",
            "root_event_id",
            "conversation_id",
            "source_native_adapter",
            "source_native_channel_id",
            "source_native_message_id",
            "source_native_thread_id",
            "created_at",
        }
    ),
    "event_routing_facts": frozenset(
        {"event_id", "matched_routes", "fanout_group", "route_trace", "recorded_at"}
    ),
    "event_body_identity": frozenset(
        {"event_id", "version", "present_at_admission", "recorded_at"}
    ),
    "event_body_content": frozenset({"event_id", "body", "field", "created_at"}),
    "event_content_dependencies": frozenset(
        {"event_id", "owner_kind", "owner_id", "acquired_at", "deadline", "released_at"}
    ),
    "event_content_collection_log": frozenset(
        {"event_id", "collected_at", "policy", "rows_removed", "logical_bytes_removed"}
    ),
    "event_content_ceiling_log": frozenset(
        {
            "event_id",
            "enforced_at",
            "ceiling",
            "rows_removed",
            "logical_bytes_removed",
            "blobs_removed",
            "blob_bytes_removed",
        }
    ),
    "content_retention_epochs": frozenset(
        {
            "epoch",
            "mode",
            "activated_at",
            "admission_watermark",
            "last_observed_active_at",
            "activated_by",
        }
    ),
    "event_relations": frozenset(
        {
            "id",
            "event_id",
            "relation_type",
            "target_event_id",
            "target_native_adapter",
            "target_native_channel_id",
            "target_native_message_id",
            "target_native_thread_id",
            "key",
            "metadata",
            "created_at",
        }
    ),
    "event_relation_excerpts": frozenset({"relation_id", "excerpt"}),
    "event_content_access_policies": frozenset(
        {
            "event_id",
            "version",
            "hard_ceiling",
            "allowed_consumers",
            "max_optional_hold_microseconds",
            "created_at",
        }
    ),
    "event_content_access_grants": frozenset(
        {
            "event_id",
            "scope",
            "consumer",
            "issued_at",
            "expires_at",
            "revoked_at",
            "expired_at",
        }
    ),
    "conversation_membership": frozenset(
        {
            "event_id",
            "root_event_id",
            "conversation_id",
            "resolved_target_event_id",
            "relation_type",
            "depth",
            "resolution_state",
            "updated_at",
        }
    ),
    "conversation_projection_state": frozenset(
        {
            "singleton_id",
            "projection_revision",
            "status",
            "last_event_id",
            "updated_at",
        }
    ),
    "native_message_refs": frozenset(
        {
            "id",
            "event_id",
            "adapter",
            "native_channel_id",
            "native_message_id",
            "native_thread_id",
            "native_relation_id",
            "direction",
            "metadata",
            "created_at",
        }
    ),
    "delivery_receipts": frozenset(
        {
            "sequence",
            "receipt_id",
            "event_id",
            "delivery_plan_id",
            "target_adapter",
            "target_channel",
            "route_id",
            "status",
            "receipt_kind",
            "failure_kind",
            "capability_level",
            "capability_field",
            "delivery_strategy",
            "adapter_message_id",
            "next_retry_at",
            "attempt_number",
            "parent_receipt_id",
            "source",
            "replay_run_id",
            "retry_max_attempts",
            "retry_backoff_base",
            "retry_max_delay",
            "retry_jitter",
            "outbox_id",
            "confirmation_level",
            "created_at",
        }
    ),
    "delivery_handoff_uncertainty": frozenset({"outbox_id", "attempt_number", "state"}),
    "delivery_route_retry_bounds": frozenset(
        {
            "outbox_id",
            "max_attempts",
            "backoff_base",
            "max_delay_seconds",
            "jitter",
        }
    ),
    "radio_attempt_evidence_summaries": frozenset(
        {"outbox_id", "attempt_number", "provenance_json", "parts_json", "revision"}
    ),
    "delivery_observation_scopes": frozenset({"observation_id", "scope_json"}),
    "delivery_observation_scope_versions": frozenset(
        {"outbox_id", "attempt_number", "revision"}
    ),
    "radio_accepted_part_facts": frozenset(
        {
            "outbox_id",
            "attempt_number",
            "ordinal",
            "native_channel_id",
            "native_message_id",
        }
    ),
    "delivery_handoff_settlements": frozenset(
        {"outbox_id", "attempt_number", "receipt_watermark"}
    ),
    "delivery_observations": frozenset(
        {
            "sequence",
            "observation_id",
            "event_id",
            "delivery_plan_id",
            "target_adapter",
            "target_channel",
            "native_channel_id",
            "outbox_id",
            "attempt_number",
            "adapter_message_id",
            "state",
            "confirmation_level",
            "metadata",
            "observed_at",
        }
    ),
    "delivery_outbox": frozenset(
        {
            "outbox_id",
            "event_id",
            "route_id",
            "delivery_plan_id",
            "target_adapter",
            "target_channel",
            "target_address",
            "attempt_number",
            "active_attempt",
            "status",
            "failure_kind",
            "next_attempt_at",
            "created_at",
            "updated_at",
            "last_attempt_at",
            "locked_at",
            "lease_until",
            "worker_id",
            "payload_hash",
            "receipt_id",
            "parent_receipt_id",
            "dispatch_source",
            "replay_run_id",
            "metadata",
        }
    ),
    "durable_ingress_work": frozenset(
        {
            "event_id",
            "provenance",
            "status",
            "attempts",
            "created_at",
            "updated_at",
            "locked_at",
            "lease_until",
            "worker_id",
        }
    ),
    "delivery_evidence_diagnostics": frozenset(
        {
            "diag_id",
            "family",
            "row_id",
            "attempt",
            "field",
            "diagnostic",
            "created_at",
        }
    ),
    "adapter_checkpoints": frozenset(
        {"adapter_id", "stream", "cursor", "metadata", "updated_at"}
    ),
    "operator_delivery_decisions": frozenset(
        {
            "decision_id",
            "actor_id",
            "event_id",
            "delivery_plan_id",
            "target_adapter",
            "target_channel",
            "outbox_id",
            "observed_generation",
            "observed_updated_at",
            "observed_status",
            "action",
            "recorded_at",
        }
    ),
    "plugin_state": frozenset(
        {
            "plugin_id",
            "key",
            "value",
            "updated_at",
        }
    ),
    "attachment_blobs": frozenset(
        {"content_ref", "size_bytes", "media_kind", "mime_type", "created_at", "data"}
    ),
    "event_attachment_associations": frozenset(
        {"event_id", "content_ref", "created_at"}
    ),
    "inbound_pressure_observations": frozenset(
        {"window_start", "source", "outcome", "count", "first_seen_at", "last_seen_at"}
    ),
    "inbound_pressure_outage_gaps": frozenset(
        {
            "gap_id",
            "gap_token",
            "opened_at",
            "recovered_at",
            "refusals_observed",
            "refusals_retained",
            "refusals_discarded",
        }
    ),
    "_medre_schema_meta": frozenset(
        {
            "key",
            "value",
        }
    ),
    "radio_attempt_progress": frozenset(
        {
            "outbox_id",
            "attempt_number",
            "plan_fingerprint",
            "plan_json",
            "provenance_json",
            "parts_json",
            "revision",
            "created_at",
            "updated_at",
        }
    ),
    "delivery_outbox_snapshots": frozenset(
        {
            "outbox_id",
            "attempt_number",
            "snapshot_version",
            "snapshot_kind",
            "context_json",
            "created_at",
        }
    ),
}

# Structural constraints that cannot be inferred from column presence alone.
# Existing databases must already carry these relationships; MEDRE
# rejects older shapes rather than rebuilding them automatically.
# Required table-level UNIQUE constraints.  These are part of logical identity,
# so column-presence validation alone is insufficient: an older
# table can have every current column while still enforcing a stale key.
_REQUIRED_UNIQUE_CONSTRAINTS: dict[str, frozenset[tuple[str, ...]]] = {
    "event_routing_facts": frozenset({("event_id",)}),
    "event_body_identity": frozenset({("event_id",)}),
    "event_body_content": frozenset({("event_id", "field")}),
    "event_content_dependencies": frozenset({("event_id", "owner_kind", "owner_id")}),
    "event_relation_excerpts": frozenset({("relation_id",)}),
    "event_content_access_policies": frozenset({("event_id",)}),
    "event_content_access_grants": frozenset({("event_id", "scope", "consumer")}),
    "operator_delivery_decisions": frozenset({("decision_id",)}),
    "radio_attempt_progress": frozenset({("outbox_id", "attempt_number")}),
    "delivery_outbox_snapshots": frozenset({("outbox_id", "attempt_number")}),
    "delivery_outbox": frozenset(
        {
            (
                "event_id",
                "delivery_plan_id",
                "target_adapter",
                "target_channel",
                "attempt_number",
            )
        }
    ),
}

_REQUIRED_FOREIGN_KEYS: dict[str, frozenset[tuple[str, str, str]]] = {
    "event_routing_facts": frozenset({("event_id", "canonical_events", "event_id")}),
    "event_content_ceiling_log": frozenset(
        {("event_id", "canonical_events", "event_id")}
    ),
    "delivery_handoff_settlements": frozenset(
        {("outbox_id", "delivery_outbox", "outbox_id")}
    ),
    "radio_attempt_progress": frozenset(
        {("outbox_id", "delivery_outbox", "outbox_id")}
    ),
    "delivery_outbox_snapshots": frozenset(
        {("outbox_id", "delivery_outbox", "outbox_id")}
    ),
    "event_body_identity": frozenset({("event_id", "canonical_events", "event_id")}),
    "event_body_content": frozenset({("event_id", "canonical_events", "event_id")}),
    "event_content_dependencies": frozenset(
        {("event_id", "event_body_identity", "event_id")}
    ),
    "event_relation_excerpts": frozenset({("relation_id", "event_relations", "id")}),
    "event_content_access_policies": frozenset(
        {("event_id", "canonical_events", "event_id")}
    ),
    "event_content_access_grants": frozenset(
        {("event_id", "event_content_access_policies", "event_id")}
    ),
    "operator_delivery_decisions": frozenset(
        {
            ("event_id", "canonical_events", "event_id"),
            ("outbox_id", "delivery_outbox", "outbox_id"),
        }
    ),
    "conversation_membership": frozenset(
        {
            ("event_id", "canonical_events", "event_id"),
            ("root_event_id", "canonical_events", "event_id"),
            ("resolved_target_event_id", "canonical_events", "event_id"),
        }
    ),
    "delivery_outbox": frozenset({("event_id", "canonical_events", "event_id")}),
    "delivery_handoff_uncertainty": frozenset(
        {("outbox_id", "delivery_outbox", "outbox_id")}
    ),
    "radio_accepted_part_facts": frozenset(
        {("outbox_id", "delivery_outbox", "outbox_id")}
    ),
    "delivery_observations": frozenset(
        {
            ("event_id", "canonical_events", "event_id"),
            ("outbox_id", "delivery_outbox", "outbox_id"),
        }
    ),
}

# Required table-level CHECK clauses.  Column/FK validation cannot detect an
# existing table created without these invariants because
# ``CREATE TABLE IF NOT EXISTS`` leaves that older definition untouched.
_REQUIRED_CHECK_CONSTRAINTS: dict[str, tuple[tuple[str, str], ...]] = {
    "content_retention_epochs": (
        ("CHECK (mode = 'relay-only')", r"CHECK\s*\(\s*mode\s*=\s*'relay-only'\s*\)"),
        (
            "CHECK (activated_by IN ('runtime-first-start','operator'))",
            (
                r"CHECK\s*\(\s*activated_by\s+IN\s*\(\s*'runtime-first-start'\s*,"
                r"\s*'operator'\s*\)\s*\)"
            ),
        ),
    ),
    "event_body_identity": (
        (
            "CHECK (version = 1)",
            r"CHECK\s*\(\s*version\s*=\s*1\s*\)",
        ),
        (
            "CHECK (present_at_admission IN (0, 1))",
            r"CHECK\s*\(\s*present_at_admission\s+IN\s*\(\s*0\s*,\s*1\s*\)\s*\)",
        ),
    ),
    "event_content_access_policies": (
        ("CHECK (version = 1)", r"CHECK\s*\(\s*version\s*=\s*1\s*\)"),
        (
            "CHECK (json_valid(allowed_consumers))",
            r"CHECK\s*\(\s*json_valid\s*\(\s*allowed_consumers\s*\)\s*\)",
        ),
        (
            "CHECK (max_optional_hold_microseconds > 0)",
            r"CHECK\s*\(\s*max_optional_hold_microseconds\s*>\s*0\s*\)",
        ),
    ),
    "event_content_access_grants": (
        ("CHECK (scope = 'body')", r"CHECK\s*\(\s*scope\s*=\s*'body'\s*\)"),
        (
            "CHECK (length(consumer) BETWEEN 1 AND 128)",
            r"CHECK\s*\(\s*length\s*\(\s*consumer\s*\)\s+BETWEEN\s+1\s+AND\s+128\s*\)",
        ),
        (
            "CHECK (issued_at < expires_at)",
            r"CHECK\s*\(\s*issued_at\s*<\s*expires_at\s*\)",
        ),
    ),
    "operator_delivery_decisions": (
        (
            "CHECK (observed_status IN ('pending', 'retry_wait'))",
            r"CHECK\s*\(\s*observed_status\s+IN\s*\(\s*'pending'\s*,\s*'retry_wait'\s*\)\s*\)",
        ),
        (
            "CHECK (action IN ('cancel_unstarted', 'resolve_uncertain',"
            " 'resume_scheduled'))",
            r"CHECK\s*\(\s*action\s+IN\s*\(\s*'cancel_unstarted'\s*,\s*"
            r"'resolve_uncertain'\s*,\s*'resume_scheduled'\s*\)\s*\)",
        ),
        (
            "CHECK (observed_generation >= 0)",
            r"CHECK\s*\(\s*observed_generation\s*>=\s*0\s*\)",
        ),
    ),
    "radio_attempt_progress": (
        ("CHECK (attempt_number >= 1)", r"CHECK\s*\(\s*attempt_number\s*>=\s*1\s*\)"),
        ("CHECK (revision >= 0)", r"CHECK\s*\(\s*revision\s*>=\s*0\s*\)"),
        (
            "CHECK (length(plan_fingerprint) = 64)",
            r"CHECK\s*\(\s*length\s*\(\s*plan_fingerprint\s*\)\s*=\s*64\s*\)",
        ),
        *tuple(
            (
                f"CHECK (json_valid({column}))",
                rf"CHECK\s*\(\s*json_valid\s*\(\s*{column}\s*\)\s*\)",
            )
            for column in ("plan_json", "provenance_json", "parts_json")
        ),
    ),
    "delivery_receipts": (
        (
            "CHECK (attempt_number >= 1)",
            r"CHECK\s*\(\s*attempt_number\s*>=\s*1\s*\)",
        ),
        (
            "CHECK (receipt_kind IN ('attempt', 'lifecycle'))",
            (
                r"CHECK\s*\(\s*receipt_kind\s+IN\s*\(\s*'attempt'\s*,\s*"
                r"'lifecycle'\s*\)\s*\)"
            ),
        ),
        (
            "CHECK (receipt_kind/status pairing)",
            (
                r"CHECK\s*\(\s*\(\s*receipt_kind\s*=\s*'attempt'\s+AND\s+"
                r"status\s+IN\s*\(\s*'queued'\s*,\s*'sent'\s*,\s*'failed'\s*\)\s*\)"
                r"\s+OR\s+\(\s*receipt_kind\s*=\s*'lifecycle'\s+AND\s+status\s+IN\s*\("
                r"\s*'dead_lettered'\s*,\s*'cancelled'\s*,\s*'abandoned'\s*,\s*'suppressed'\s*"
                r"\)\s*\)\s*\)"
            ),
        ),
        (
            "CHECK (source IN ('live', 'retry', 'replay'))",
            (
                r"CHECK\s*\(\s*source\s+IN\s*\(\s*'live'\s*,\s*"
                r"'retry'\s*,\s*'replay'\s*\)\s*\)"
            ),
        ),
        (
            "CHECK (source != 'live' OR replay_run_id IS NULL)",
            (
                r"CHECK\s*\(\s*source\s*!=\s*'live'\s+OR\s+"
                r"replay_run_id\s+IS\s+NULL\s*\)"
            ),
        ),
        (
            "CHECK (replay_run_id canonical)",
            (
                r"CHECK\s*\(\s*replay_run_id\s+IS\s+NULL\s+OR\s+\("
                r"\s*length\s*\(\s*replay_run_id\s*\)\s*>\s*0\s+AND\s+"
                r"replay_run_id\s*=\s*trim\s*\(\s*replay_run_id\s*\)\s*\)\s*\)"
            ),
        ),
    ),
    "delivery_outbox": (
        (
            "CHECK (attempt_number >= 0)",
            r"CHECK\s*\(\s*attempt_number\s*>=\s*0\s*\)",
        ),
        (
            "CHECK (active_attempt IS NULL OR active_attempt = attempt_number + 1)",
            (
                r"CHECK\s*\(\s*active_attempt\s+IS\s+NULL\s+OR\s+active_attempt\s*=\s*"
                r"attempt_number\s*\+\s*1\s*\)"
            ),
        ),
        (
            "CHECK (active_attempt IS NULL OR status = 'in_progress')",
            (
                r"CHECK\s*\(\s*active_attempt\s+IS\s+NULL\s+OR\s+status\s*=\s*"
                r"'in_progress'\s*\)"
            ),
        ),
        (
            "CHECK (delivery_outbox.status vocabulary)",
            (
                r"CHECK\s*\(\s*status\s+IN\s*\(\s*'pending'\s*,\s*'in_progress'\s*,\s*"
                r"'queued'\s*,\s*'sent'\s*,\s*'retry_wait'\s*,\s*'dead_lettered'\s*,\s*"
                r"'cancelled'\s*,\s*'abandoned'\s*\)\s*\)"
            ),
        ),
        (
            "CHECK (dispatch_source IN ('live', 'replay', 'retry'))",
            (
                r"CHECK\s*\(\s*dispatch_source\s+IN\s*\(\s*'live'\s*,\s*"
                r"'replay'\s*,\s*'retry'\s*\)\s*\)"
            ),
        ),
        (
            "CHECK (dispatch_source != 'live' OR replay_run_id IS NULL)",
            (
                r"CHECK\s*\(\s*dispatch_source\s*!=\s*'live'\s+OR\s+"
                r"replay_run_id\s+IS\s+NULL\s*\)"
            ),
        ),
        (
            "CHECK (replay_run_id canonical)",
            (
                r"CHECK\s*\(\s*replay_run_id\s+IS\s+NULL\s+OR\s+\("
                r"\s*length\s*\(\s*replay_run_id\s*\)\s*>\s*0\s+AND\s+"
                r"replay_run_id\s*=\s*trim\s*\(\s*replay_run_id\s*\)\s*\)\s*\)"
            ),
        ),
    ),
    "delivery_observations": (
        (
            "CHECK (attempt_number >= 1)",
            r"CHECK\s*\(\s*attempt_number\s*>=\s*1\s*\)",
        ),
        (
            "CHECK (state IN ('delivered', 'failed', 'rejected', 'cancelled'))",
            (
                r"CHECK\s*\(\s*state\s+IN\s*\(\s*'delivered'\s*,\s*"
                r"'failed'\s*,\s*'rejected'\s*,\s*'cancelled'\s*\)\s*\)"
            ),
        ),
        (
            "CHECK (confirmation_level IN ('unknown', 'local_queue', 'local_transport', 'remote_service', 'end_to_end'))",
            (
                r"CHECK\s*\(\s*confirmation_level\s+IN\s*\(\s*'unknown'\s*,\s*"
                r"'local_queue'\s*,\s*'local_transport'\s*,\s*'remote_service'\s*,\s*"
                r"'end_to_end'\s*\)\s*\)"
            ),
        ),
    ),
    "conversation_projection_state": (
        ("CHECK (singleton_id = 1)", r"CHECK\s*\(\s*singleton_id\s*=\s*1\s*\)"),
        (
            "CHECK (projection_revision >= 1)",
            r"CHECK\s*\(\s*projection_revision\s*>=\s*1\s*\)",
        ),
        (
            "CHECK (status IN ('clean', 'dirty', 'rebuilding'))",
            (
                r"CHECK\s*\(\s*status\s+IN\s*\(\s*'clean'\s*,\s*'dirty'\s*,\s*"
                r"'rebuilding'\s*\)\s*\)"
            ),
        ),
        (
            "CHECK (status = 'rebuilding' OR last_event_id IS NULL)",
            (
                r"CHECK\s*\(\s*status\s*=\s*'rebuilding'\s+OR\s+"
                r"last_event_id\s+IS\s+NULL\s*\)"
            ),
        ),
    ),
    "conversation_membership": (
        ("CHECK (depth >= 0)", r"CHECK\s*\(\s*depth\s*>=\s*0\s*\)"),
        (
            "CHECK (conversation_id = root_event_id)",
            r"CHECK\s*\(\s*conversation_id\s*=\s*root_event_id\s*\)",
        ),
        (
            "CHECK (resolution_state IN ('root', 'resolved', 'unresolved', 'cycle'))",
            (
                r"CHECK\s*\(\s*resolution_state\s+IN\s*\(\s*'root'\s*,\s*"
                r"'resolved'\s*,\s*'unresolved'\s*,\s*'cycle'\s*\)\s*\)"
            ),
        ),
    ),
}

# Derive the approved additive table verbatim from the authoritative schema.
# This prevents fresh and additive-upgraded databases from diverging.
_COLLECTION_LOG_DDL = _SCHEMA[
    _SCHEMA.index("-- Immutable logical-collection receipt.") : _SCHEMA.index(
        "-- Immutable hard-ceiling enforcement receipt."
    )
]

# The approved additive hard-ceiling enforcement receipt derives verbatim
# from the same authoritative schema, ending at the collection log's
# successor object.
_CEILING_LOG_DDL = _SCHEMA[
    _SCHEMA.index("-- Immutable hard-ceiling enforcement receipt.") : _SCHEMA.index(
        "-- Durable content-retention activation epochs."
    )
]

# The approved additive activation-epoch table derives from the same
# authoritative schema, ending at the collection log's successor object.
_RETENTION_EPOCHS_DDL = _SCHEMA[
    _SCHEMA.index("-- Durable content-retention activation epochs.") : _SCHEMA.index(
        "CREATE TABLE IF NOT EXISTS event_relations ("
    )
]

_DIAGNOSTICS_DDL = _SCHEMA[
    _SCHEMA.index("-- Free-form delivery diagnostic text") : _SCHEMA.index(
        "CREATE TABLE IF NOT EXISTS radio_attempt_progress ("
    )
]

# Receipt-less settlements gain an append-order fence without rewriting any
# existing row or guessing the ordering of historical settlements.
_HANDOFF_SETTLEMENTS_DDL = _SCHEMA[
    _SCHEMA.index("-- Receipt-less handoff settlement:") : _SCHEMA.index(
        "-- Content-free exact-attempt uncertainty evidence."
    )
]

_HANDOFF_FACTS_DDL = _SCHEMA[
    _SCHEMA.index(
        "-- Content-free exact-attempt uncertainty evidence."
    ) : _SCHEMA.index("CREATE TABLE IF NOT EXISTS delivery_observations (")
]

# Scope revision objects extend the existing content-free evidence tables
# without editing any released schema bytes. Existing scope rows start at
# revision zero; their first subsequent mutation advances to one.
_SCOPE_VERSIONS_DDL = _SCHEMA[
    _SCHEMA.index(
        "-- An exact-attempt serial for every stored packet-scope"
    ) : _SCHEMA.index("-- Free-form delivery diagnostic text, separated")
]

# Derive the approved additive snapshot-table DDL verbatim from the
# authoritative schema, exactly like the diagnostics side table above.
_SNAPSHOTS_DDL = _SCHEMA[
    _SCHEMA.index("-- Frozen outbox dispatch work snapshot") : _SCHEMA.index(
        "CREATE TABLE IF NOT EXISTS durable_ingress_work ("
    )
]

# The approved additive route-retry-bounds fact table derives verbatim from
# the same authoritative schema, exactly like the other content-free fact
# tables above.
_ROUTE_RETRY_BOUNDS_DDL = _SCHEMA[
    _SCHEMA.index(
        "-- Content-free retry bounds for one outbox generation"
    ) : _SCHEMA.index("-- Frozen outbox dispatch work snapshot")
]

_DIAGNOSTICS_INDEX_DDL = _INDEXES[
    _INDEXES.index("-- Diagnostic coalescing reads") : _INDEXES.index(
        "CREATE INDEX IF NOT EXISTS idx_ingress_work_claim"
    )
]

# The approved additive uniqueness guard comes from the same index catalog.
_SNAPSHOT_OWNER_INDEX_DDL = _INDEXES[
    _INDEXES.index("-- A frozen work snapshot has one owner:") : _INDEXES.index(
        "CREATE INDEX IF NOT EXISTS idx_outbox_event_created"
    )
]

_ROUTING_FACTS_DDL = _SCHEMA[
    _SCHEMA.index("-- Typed admission routing facts") : _SCHEMA.index(
        "-- One current, immutable admission fact per canonical body."
    )
]

# The approved additive admission-ordering index derives verbatim from the
# same index catalog, exactly like the diagnostics index above.
_ADMISSION_ORDER_INDEX_DDL = _INDEXES[
    _INDEXES.index("-- Retention candidate discovery") : _INDEXES.index(
        "CREATE INDEX IF NOT EXISTS idx_relations_event_id"
    )
]

# Exact additive index for bounded deadline-cleanup candidate discovery.
_DEADLINE_CLEANUP_INDEX_DDL = _INDEXES[
    _INDEXES.index(
        "CREATE INDEX IF NOT EXISTS idx_outbox_deadline_cleanup_order"
    ) : _INDEXES.index("-- One-per-adapter claims probe active owners")
]

# Exact single-statement DDL for the operator decision table and its
# dependent index.  The allowlisted additive CHECK-widening rebuild recreates
# the table from this slice so the stored definition matches the declared
# catalog byte for byte.
_OPERATOR_DECISIONS_DDL = _SCHEMA[
    _SCHEMA.index(
        "CREATE TABLE IF NOT EXISTS operator_delivery_decisions"
    ) : _SCHEMA.index("CREATE TABLE IF NOT EXISTS _medre_schema_meta")
]
_OPERATOR_DECISIONS_INDEX_DDL = _INDEXES[
    _INDEXES.index(
        "CREATE INDEX IF NOT EXISTS idx_operator_decisions_event"
    ) : _INDEXES.index("CREATE INDEX IF NOT EXISTS idx_outbox_due")
]

# Exact single-statement DDL for the pre-admission pressure table.  The
# allowlisted additive outcome-vocabulary widening rebuild recreates the
# table from this slice so the stored definition matches the declared
# catalog byte for byte.  No index and no foreign key references the
# table, so the rebuild carries no dependent catalog objects.
_PRESSURE_DDL = _SCHEMA[
    _SCHEMA.index(
        "CREATE TABLE IF NOT EXISTS inbound_pressure_observations"
    ) : _SCHEMA.index("-- Accounting-gap records for admission-gate refusal")
]

# Exact single-statement DDL for the outage accounting-gap table.  The
# approved additive installation creates the table when it is missing;
# a separate allowlisted rebuild adds its immutable retry token
# to the exact preceding table shape without losing existing rows.  No
# index and no foreign key references the table.
_PRESSURE_OUTAGE_GAPS_DDL = _SCHEMA[
    _SCHEMA.index(
        "-- Accounting-gap records for admission-gate refusal"
    ) : _SCHEMA.index("CREATE TABLE IF NOT EXISTS plugin_state")
]

# Exact additive index for bounded ceiling-enforcement candidate discovery,
# derived verbatim from the same index catalog.
_ATTACHMENT_INDEX_START = _INDEXES.index(
    "CREATE INDEX IF NOT EXISTS idx_attachment_associations_content_ref"
)
_CEILING_ORDER_INDEX_DDL = _INDEXES[
    _INDEXES.index(
        "-- Hard-ceiling enforcement resumes in ceiling order"
    ) : _ATTACHMENT_INDEX_START
]
_ATTACHMENT_CONTENT_REF_INDEX_DDL = _INDEXES[_ATTACHMENT_INDEX_START:]
