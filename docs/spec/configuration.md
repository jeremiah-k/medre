# Configuration

YAML configuration system, XDG paths, environment overrides, and the config
model.

See also: [architecture.md](architecture.md), [adapter-runtime.md](adapter-runtime.md),
[routing-delivery.md](routing-delivery.md).

---

## 1. Config Package Structure

The configuration system lives under `medre.config`:

| Module           | Purpose                                                                                              |
| ---------------- | ---------------------------------------------------------------------------------------------------- |
| `paths.py`       | XDG-compatible path resolution with `MEDRE_HOME` single-directory override                           |
| `identifiers.py` | Authoritative configured adapter identifier contract (shared by loader, env layer, and path defense) |
| `model.py`       | Typed frozen-dataclass configuration models                                                          |
| `routes.py`      | Route configuration models (`RouteConfig`, `RouteConfigSet`, `RouteDirectionality`, `BridgePolicy`)  |

Per-transport config dataclasses are owned by adapter distributions. First-party
adapters use `medre.config.adapters.*`; community adapters may use any package. The
installed transport vocabulary and lazy config-class references come
from `medre.adapter_registry`; the config package does not maintain a second
transport list.

Config validation errors are `ValueError` subclasses (`AdapterConfigError`),
not runtime adapter errors.

## 2. Root Configuration Model

```python
@dataclass(frozen=True)
class RuntimeConfig:
    runtime: RuntimeOptions       # name, adapter_start_timeout_seconds, shutdown_timeout_seconds
    logging: LoggingConfig        # level, format, overrides
    storage: StorageConfig        # backend, path
    limits: RuntimeLimits         # inflight delivery/replay limits, drain timeout
    retry: RetryConfig            # retry worker: enabled, interval, batch_size, max_attempts
    attachments: AttachmentConfig # durable attachment relay policy (disabled by default)
    content_retention: ContentRetentionConfig  # operator retention policy declaration (disabled by default)
    content_ceiling: ContentCeilingConfig      # hard content privacy ceiling declaration (enabled by default, 24-hour window)
    adapters: AdapterConfigSet    # grouped by transport type
    routes: RouteConfigSet        # ordered, validated route definitions
```

`AdapterConfigSet` stores transport groups in a registry-keyed mapping rather
than one field per transport. Existing attribute access such as
`config.adapters.matrix` remains available, while generic consumers iterate
`config.adapters.groups()`. This allows a new installed transport to
flow through loading, env overrides, validation, and runtime assembly without
changing the root config model.

### 2.1 RuntimeOptions

| Field                           | Default   | Description                                                        |
| ------------------------------- | --------- | ------------------------------------------------------------------ |
| `name`                          | `"medre"` | Runtime name                                                       |
| `adapter_start_timeout_seconds` | `60`      | Finite positive per-adapter cooperative startup deadline (seconds) |
| `shutdown_timeout_seconds`      | `10`      | Graceful shutdown timeout                                          |

### 2.2 LoggingConfig

| Field       | Default  | Description                                               |
| ----------- | -------- | --------------------------------------------------------- |
| `level`     | `"INFO"` | MEDRE namespace logger level                              |
| `format`    | `"text"` | Log format preset (`"text"` or `"json"`)                  |
| `overrides` | `{}`     | Per-logger namespace level overrides (e.g., suppress nio) |

Runtime lifecycle summaries MUST use the configured logger and obey its level
and format. Text output MUST prefix each physical log line, including
multiline messages and tracebacks, with the record's timestamp, level, and
logger name. JSON output MUST emit one JSON object per record and use the
record's creation time in UTC, including when formatting is delayed. Text
timestamps use the local timezone with an explicit UTC offset.

Signal handlers MUST NOT emit logs or perform stream I/O synchronously.
Shutdown reporting belongs to the normal runtime lifecycle flow, so a signal
interrupting an active console flush cannot re-enter the output stream.

### 2.3 StorageConfig

| Field     | Default    | Description                                                |
| --------- | ---------- | ---------------------------------------------------------- |
| `backend` | `"sqlite"` | Storage backend (currently only `"sqlite"`)                |
| `path`    | `None`     | Database path. `None` uses default: `{state}/medre.sqlite` |

### 2.4 RuntimeLimits

| Field                               | Default | Description                          |
| ----------------------------------- | ------- | ------------------------------------ |
| `max_inflight_deliveries`           | `100`   | Max concurrent in-flight deliveries  |
| `max_inflight_replay_events`        | `100`   | Max concurrent replay events         |
| `shutdown_drain_timeout_seconds`    | `10`    | Max wait for in-flight work to drain |
| `delivery_acquire_timeout_seconds`  | `1.0`   | Timeout acquiring a delivery slot    |
| `max_inflight_inbound_admissions`   | `100`   | Max concurrent inbound admissions    |
| `inbound_admission_timeout_seconds` | `5.0`   | Inbound admission wait before reject |

The YAML loader **MUST** accept and forward all six fields to the same
`RuntimeLimits` value consumed by the capacity controller. Concurrent-work
limits **MUST** be strictly positive integers (not booleans); timeouts **MUST**
be strictly positive, finite numbers (not booleans). Invalid values **MUST**
raise `ConfigValidationError` before runtime construction. The top-level
`runtime.adapter_start_timeout_seconds` **MUST** be a finite positive number
(booleans and overflowing integers are invalid). The top-level
`runtime.shutdown_timeout_seconds` **MUST** be a positive integer and
`runtime.name` **MUST** be a non-empty, non-whitespace string.

### 2.5 RetryConfig

| Field              | Default  | Description                                        |
| ------------------ | -------- | -------------------------------------------------- |
| `enabled`          | `False`  | Whether automatic retry dispatch is active         |
| `interval_seconds` | `10.0`   | Retry scan interval and operational-deferral floor |
| `batch_size`       | `20`     | Max due outbox items claimed per cycle             |
| `max_attempts`     | `3`      | Max total delivery attempts before dead-letter     |
| `deadline_sweep`   | disabled | Nested `DeadlineSweepConfig` — see below           |
| `ceiling_sweep`    | disabled | Nested `CeilingSweepConfig` — see below            |

`retry.enabled` **MUST** be a boolean, `retry.batch_size` and
`retry.max_attempts` **MUST** be positive integers, and
`retry.interval_seconds` **MUST** be a positive, finite number. YAML,
environment overrides, and programmatically constructed runtime configurations
**MUST** enforce these same invariants before creating the retry worker.

Both sweep sections are disabled unless explicitly enabled; an omitted
section leaves the retry worker's poll cycle unchanged. Each declares the
same three fields:

| Field              | Default | Contract                                                                                 |
| ------------------ | ------- | ---------------------------------------------------------------------------------------- |
| `enabled`          | `false` | Whether the poll cycle runs this sweep at all.                                           |
| `limit`            | `50`    | Integer 1–500; maximum deadline retirements or first-time ceiling enforcements per step. |
| `interval_seconds` | `60.0`  | Positive, finite cadence of at most 86400 seconds between sweep steps.                   |

`deadline_sweep` retires only provably unstarted, unclaimed outbox work whose
effective delivery deadline has elapsed; `ceiling_sweep` purges and verifies
every enumerated content store for events whose immutable hard ceiling has
elapsed. The deadline sweep examines at most `max(25, limit)` candidates.
The ceiling sweep separately scans up to `max(25, limit)` enforcement receipts
for residual content and examines up to `max(25, limit)` pending candidates;
it may re-purge residual content in addition to `limit` first-time enforcements.
These are queue-specific work limits, not a bound on transaction duration.
A non-boolean `enabled`, an out-of-range `limit`, or a non-numeric,
non-finite, non-positive, or over-ceiling `interval_seconds` is refused at
load time; an omitted `interval_seconds` takes the table default. The
deadline sweep's policy declaration and retirement transition are specified
in [content runtime authority](content-runtime-authority.md) and
[storage](storage.md) §9; the ceiling sweep's enforcement transition is
specified in [content privacy ceiling](content-privacy-ceiling.md) §4;
operator guidance lives in the
[configuration reference](../ops/configuration.md).

### 2.6 AttachmentConfig

`attachments` configures the generic durable-attachment relay: whether
attachment bytes are retained at admission and whether retained bytes may be
transferred. The feature is **disabled by default**; enabling it is an
explicit operator decision.

| Field                      | Default     | Description                                                                       |
| -------------------------- | ----------- | --------------------------------------------------------------------------------- |
| `enabled`                  | `False`     | Master switch for retaining and transferring attachment bytes                     |
| `max_attachment_bytes`     | `10485760`  | Maximum measured size of one primary attachment (bytes; 10 MiB default)           |
| `max_retained_bytes`       | `268435456` | Maximum total of unique retained attachment bytes (bytes; 256 MiB default)        |
| `max_concurrent_transfers` | `2`         | Maximum concurrent binary transfers (downloads and uploads combined) runtime-wide |
| `transfer_timeout_seconds` | `60.0`      | Deadline in seconds for one binary transfer                                       |

Validation rules (enforced by `AttachmentConfig.validate()` at load time,
after environment overrides, and by `RuntimeBuilder` for directly constructed
`RuntimeConfig` values):

- `max_attachment_bytes` and `max_retained_bytes` MUST be positive integers.
- `transfer_timeout_seconds` MUST be a positive finite number.
- Booleans are never accepted where a number is required.
- `max_attachment_bytes` MUST NOT exceed `max_retained_bytes`.
- `max_concurrent_transfers` MUST be an integer >= 1.

Disabled semantics: when `enabled` is `False`, no attachment bytes are
fetched, stored, or delivered, and previously retained bytes are not
transferred either. Adapters admit `message.file` events with honest
unavailable descriptors instead of bytes (see
[event-model.md §5.5](event-model.md#55-messagefile-attachment-descriptor)
and [storage.md §4.12](storage.md#412-attachment_blobs)). Raising or
lowering `max_retained_bytes` is an operator action — the runtime adds no
automatic binary retention, TTL, or GC (see
[storage.md §4.12](storage.md#412-attachment_blobs)).

### 2.7 Programmatic configuration validation

`RuntimeBuilder` **MUST** validate adapter instance identities, boolean
`enabled` flags, adapter kinds, duplicate route IDs, and attachment limits
before constructing storage or adapter objects, even when callers bypass the
YAML loader with a directly constructed `RuntimeConfig`. Adapter instance
identifiers **MUST** be unique across transport groups. `adapter_kind` **MUST**
be `real` or `fake`; `enabled` **MUST** be an actual boolean, not a truthy
string or number. Invalid declarations **MUST** surface as
`RuntimeConfigError` rather than silently changing runtime behavior.

### 2.8 ContentRetentionConfig

| Field              | Type    | Default  | Contract                                                    |
| ------------------ | ------- | -------- | ----------------------------------------------------------- |
| `enabled`          | boolean | `false`  | Explicit operator opt-in.                                   |
| `version`          | integer | `1`      | Exactly 1; booleans are refused.                            |
| `mode`             | string  | `retain` | `retain` or `relay-only`; relay-only requires enabled=true. |
| `interval_seconds` | integer | `300`    | 1–86400 seconds.                                            |
| `batch_limit`      | integer | `25`     | 1–100 events per page.                                      |

An omitted section MUST authorize no automatic collection. The policy and
activation authority are defined in [content retention](content-retention.md).

### 2.9 ContentCeilingConfig

| Field             | Type            | Default | Contract                                             |
| ----------------- | --------------- | ------- | ---------------------------------------------------- |
| `enabled`         | boolean         | `true`  | Explicit `false` opts out.                           |
| `max_age_seconds` | integer or null | `86400` | 1–31536000 seconds; null only with `enabled: false`. |

An omitted or null section MUST declare the default enabled ceiling with the
24-hour window (86400 seconds): admission installs the bounded ceiling and
issues the bounded `reply_quotes` grant. An explicit `enabled: false`
section MUST produce no content deadline on later admissions. Existing
immutable ceilings and their read denials remain in force. An enabled
declaration states one bounded window; the producer derives each event's
absolute UTC ceiling from the trusted local admission time plus that window. An explicit `enabled: true`
with `max_age_seconds: null` is refused at load time — an unbounded ceiling
is not a declaration; omitting the window takes the default 86400 seconds.
The ceiling is also what provisions described-reaction
and reply quote previews: admission then issues the bounded `reply_quotes`
grant (see [content availability authority](content-availability-authority.md));
without it, resolved-target quotes degrade honestly after ingress completes.
The ceiling and its consumers are defined in
[content runtime authority](content-runtime-authority.md) and the delivery
deadline design page.

## 3. YAML Schema

The typed config model in `src/medre/config/model.py` and
`src/medre/config/routes.py` is authoritative. The operator-facing
[Configuration Reference](../ops/configuration.md) renders that model as
per-section YAML examples and field tables; this section normatively asserts
the structural requirements that the spec relies on.

### 3.1 File Format and Boring YAML Subset

- The file suffix MUST be `.yaml` or `.yml`. The loader rejects `.toml` (and
  any other unsupported suffix) with the format error _"TOML config files
  are no longer supported; use YAML (.yaml or .yml)."_; see §4 for
  discovery and rejection semantics.
- `pyproject.toml` is unrelated project metadata (build, pytest config,
  tooling). The MEDRE runtime never reads it as a runtime config.
- The YAML parser accepts only a deliberately boring subset of YAML:
  - Explicit mappings and sequences of plain scalars (`str`, `int`,
    `float`, `bool`, `null`).
  - **No** anchors (`&`), aliases (`*`), or merge keys (`<<`).
  - **No** custom or exotic tags (`!!binary`, `!!set`, `!!omap`, etc.).
  - **No** duplicate mapping keys — the last-wins behaviour of plain YAML
    loaders is treated as a misconfiguration and rejected at parse time.
  - **No** multi-document streams. The root node MUST be a mapping.
- Values YAML could misread MUST be quoted: Matrix room IDs
  (`"!room:server"`), MXIDs (`"@user:server"`), string-valued channel keys
  (`"0"`), and path placeholders like `"{state}/medre.sqlite"`.

### 3.2 Top-Level Sections

The root mapping MAY contain the following keys. The typed leaf tables in
§2.1–§2.9 are the field-level normative reference for each non-adapter
section.

| Key                 | Typed model              | Field table | Notes                                                                                                                               |
| ------------------- | ------------------------ | ----------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `runtime`           | `RuntimeOptions`         | §2.1        | Carries the nested `limits` table — see §2.4.                                                                                       |
| `logging`           | `LoggingConfig`          | §2.2        |                                                                                                                                     |
| `storage`           | `StorageConfig`          | §2.3        |                                                                                                                                     |
| `retry`             | `RetryConfig`            | §2.5        |                                                                                                                                     |
| `attachments`       | `AttachmentConfig`       | §2.6        | Disabled unless explicitly enabled.                                                                                                 |
| `content_retention` | `ContentRetentionConfig` | §2.8        | Disabled unless explicitly enabled; `mode: relay-only` additionally requires `enabled: true`.                                       |
| `content_ceiling`   | `ContentCeilingConfig`   | §2.9        | Enabled by default with the 24-hour window; explicit `enabled: false` opts out; `max_age_seconds: null` only with `enabled: false`. |
| `adapters`          | `AdapterConfigSet`       | §3.3        | Per-transport grouping.                                                                                                             |
| `routes`            | `RouteConfigSet`         | §3.4        | Per-route targeting and channel mapping.                                                                                            |

`runtime.limits` is the YAML path for the `RuntimeLimits` table (§2.4). A
top-level `limits:` key is rejected by the loader as an unknown root key —
the typed model only reads `runtime.limits`. `medre config check` surfaces
this as a `ConfigValidationError` with `section_path="<root>"` naming the
unknown key and the accepted root keys.

### 3.3 Adapter Instances

Each transport has its own sub-table under
`adapters.<transport>.<instance_name>`:

- `adapters.matrix.<name>` → `MatrixConfig`
- `adapters.meshtastic.<name>` → `MeshtasticConfig`
- `adapters.meshcore.<name>` → `MeshCoreConfig`
- `adapters.lxmf.<name>` → `LxmfConfig`

Each instance goes through a runtime wrapper. `GenericAdapterRuntimeConfig` is
the fallback for installed adapters that do not declare a specialized wrapper.
Specialized wrappers, including the first-party transport wrappers, are owned
by their adapter distributions and imported directly from those packages. Core
validates the structural `AdapterRuntimeConfig` interface (`adapter_id`,
`enabled`, `adapter_kind`, and `config`); inheritance from the generic fallback
**MUST NOT** be required. Independent wrappers use the same field validation as
subclasses. The wrapper consumes three lifecycle fields before constructing the adapter
dataclass:

| Wrapper field  | Type   | Default       | Description                                                                                                                                                                       |
| -------------- | ------ | ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `enabled`      | bool   | `true`        | Whether this adapter instance is active at startup.                                                                                                                               |
| `adapter_id`   | string | instance name | Unique identifier across all transports. Duplicate IDs are rejected at validation time.                                                                                           |
| `adapter_kind` | string | `"real"`      | Selects the live (`"real"`) or simulated (`"fake"`) adapter implementation. Any other value raises `ConfigValidationError` with `section_path="adapters.<transport>.<instance>"`. |

All remaining keys in the instance table are forwarded to the transport's
adapter dataclass after list→set, list→tuple, and string-key→int-key
coercion. The per-transport field tables and canonical YAML examples live
in the operator-facing
[Configuration Reference](../ops/configuration.md); the typed dataclasses
in `src/medre/config/adapters/*.py` are authoritative.

Notes on fields whose YAML surface is non-obvious:

- `MatrixConfig.device_id` and `MatrixConfig.store_path` are
  **internal/test-only**. The runtime derives the device ID from `whoami()`
  on login and the crypto store path from the resolved state directory
  (`{state}/adapters/{adapter_id}/matrix/store`). Operators SHOULD NOT set
  these fields in production YAML.
- `MatrixConfig.encryption_mode` defaults to `"e2ee_required"`: omitting the
  field starts on the encrypted path and fails startup closed when the crypto
  backend or its store is unavailable. Unencrypted rooms remain operable unless
  `MatrixConfig.require_encrypted_rooms` (default `false`) is enabled;
  combining `require_encrypted_rooms=true` with `encryption_mode="plaintext"`
  is rejected at validation. Semantics are normative in
  [security-privacy.md](security-privacy.md) §6.1.
- `MeshtasticConfig` carries four packet-routing fields that control
  inbound packet classification: `encrypted_action` (literal `"drop"` or
  `"deferred"`, default `"drop"`), `chat_portnums` and `disabled_portnums`
  (frozensets of portnum names, default empty), and `detection_sensor_relay`
  (bool, default `false`). These were added by the _Meshtastic Configurable
  Packet Routing_ change fragment.
- `MeshCoreConfig.ble_pin` is a sensitive BLE pairing PIN. It MUST NOT
  appear in diagnostics, logs, or JSON output. `MeshCoreConfig.node_config`
  rejects keys named `private_key`, `secret`, or `password`.
- `LxmfConfig.storage_path` is **required** when
  `connection_type="reticulum"` (the validated LXMF LXMRouter behavior
  raises if it is absent). `storage_path` is ignored in `fake` mode.
- All four adapter configs declare `origin_label: str = ""`. It is
  human-readable attribution only — see §3.4 and
  [routing-delivery.md §17.5.2](routing-delivery.md#1752-origin_label) for
  the precedence chain and the full list of properties.

#### 3.3.1 Adapter Identifier Contract

The _configured adapter identifier_ is the identity shared by four
configuration seams: the `adapters.<transport>.<instance_name>` mapping
key, the explicit `adapter_id` value that overrides it, the `ADAPTER_ID`
value accepted by env-first adapter creation, and the per-adapter state
directory component derived from it (`{state}/adapters/<adapter_id>/`).
One contract governs all four: `medre.config.identifiers`.

- The identifier MUST start with a letter or digit; the remaining
  characters MUST be letters, digits, dots (`.`), hyphens (`-`), or
  underscores (`_`), and it MUST be at most 255 characters.
- Consequently the loader rejects empty or whitespace-only identifiers,
  path separators (`/` and `\`) on **every** host (not only where
  `os.sep` matches), NUL, dot-only segments (`.`/`..`/`...`),
  drive-letter-like components (`C:`), trailing periods, Windows DOS device
  basenames (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`,
  including extensions), and identifiers whose environment token would be
  empty — every accepted identifier contains
  at least one alphanumeric character, so
  `normalize_adapter_id()` can never produce an empty token.
- Identifiers are never silently stripped, renamed, or folded together.
- Two adapters MUST NOT share an `adapter_id`, and — because
  instance-scoped env overrides address adapters by normalized token —
  two adapters (in any transports) MUST NOT normalize to the same
  `MEDRE_ADAPTER__<TOKEN>` token (e.g. `radio.a` and `radio_a`, or
  `Main` and `main`). Both rules are enforced by
  `AdapterConfigSet.validate()` at load time, before any state directory
  is created; the env layer re-validates the merged set after overrides.
- `MedrePaths.adapter_state_dir()` re-applies the same contract as
  defense in depth for direct callers, raising `MedrePathsError` before
  any filesystem mutation.

The contract is deliberately narrow. It applies **only** to configured
adapter identifiers:

- Route IDs keep their own established contract (alphanumerics,
  underscores, hyphens; see §3.4 and `current/routing-config.schema.json`;
  the top-level file retains the released 0.1.0 baseline).
- Transport names are supported-kind values, not identifiers.
- `origin_label` and other display fields remain free prose.
- Native transport identities — Matrix MXIDs (`@user:server`) and room
  IDs (`!room:server`), MeshCore node numbers and public-key prefixes,
  hashes — never pass through this restriction.

The JSON schemas restrict the same serialized locations (instance-name
mapping keys via `propertyNames`, `adapter_id` via `pattern` +
`maxLength`), but cannot express cross-field rules; cross-transport
uniqueness and env-token collisions are enforced by the loader and env
layer, not by the schemas.

### 3.4 Routes and Context Mapping

Route IDs MUST be non-empty strings containing only ASCII letters, digits,
underscores, or hyphens (`[A-Za-z0-9_-]+`). The entire string MUST match;
whitespace and line terminators are invalid, including trailing newlines.
Parsed and directly constructed `RouteConfig` values MUST enforce this rule.
In runtime YAML, the identifier is the `routes` mapping key; an entry-level
`route_id` field MUST be rejected.

Routes are defined under `routes.<route_id>`. `RouteConfig` carries:

- The source and dest adapter ID tuples (`source_adapters`, `dest_adapters`)
  and the `directionality` (`source_to_dest` | `dest_to_source` |
  `bidirectional`).
- An integer `priority` (default `100`); lower values are matched and planned
  first, with expanded route ID as the deterministic tie-breaker. This is
  route ordering, not transport QoS.
- An `ownership` value (`shared` by default, or `exclusive`). Enabled
  exclusive routes whose expanded source match domains overlap are rejected
  by offline route planning and runtime startup. Shared routes may overlap.
- An `enabled` flag (validated even when `false`; disabled routes are not
  registered).
- Optional targeting fields `source_channel` / `dest_channel` and their
  `*_room` aliases. Each value MUST be a string or `null`, and non-string
  values are rejected. `source_room` is an alias for `source_channel`,
  `dest_room` for `dest_channel`; setting both to different values is
  rejected.
- `forward_typing` (default `false`) is an explicit boolean opt-in for
  transient activity on concrete channel mappings or `context_map` entries
  with `dest_context`; it is independent of event-kind filters and still
  obeys static route allowlists.
- `typing_only` (default `false`) strips content authority: it requires
  `forward_typing: true`, concrete source and destination channels (which
  MUST differ when the source and destination adapter sets overlap), and
  rejects `context_map`. It is the only form that MAY name the same adapter
  on both sides; it never matches canonical events, never joins
  exclusive-overlap validation, and contributes no content-loop edge.
- An optional static `policy` block (see
  [routing-delivery.md §2.8 Bridge Policy](routing-delivery.md#28-bridge-policy))
  and an optional per-route `retry` block.
- Route-level `source_origin_label` / `dest_origin_label` (default `None` /
  unset) and the optional `context_map` described below.

The full normative semantics for route matching, policy evaluation, and
delivery fanout live in [routing-delivery.md](routing-delivery.md). The
operator-facing YAML examples, including policy and retry tables, live in
[Configuration Reference §routes](../ops/configuration.md).
Programmatically constructed `RouteConfig` values are subject to the same
runtime-semantic invariants before expansion: both adapter sides MUST be
non-empty, structured destinations MUST have exactly one destination adapter
and no competing channel selector, and `context_map` MUST NOT be combined
with competing source/destination selectors. `enabled` **MUST** be a boolean
(not the strings `"true"` or `"false"`); both adapter lists **MUST** contain
non-empty, already-normalized strings without implicit type conversion.
Channel and room selector values **MUST** be strings or `null` in both parsed
and programmatically constructed configurations. When present, `policy`,
`retry`, and `context_map` **MUST** be mappings, not `null`. Policy allowlist
members **MUST** be arrays of strings; explicit `null` MUST NOT mean an
unrestricted allowlist. Route retry durations (`backoff_base` and
`max_delay_seconds`) **MUST** be finite non-negative numbers in both parsed and
programmatically constructed configurations.

Direct `BridgePolicy` construction **MUST** enforce the same allowlist element
types as parsed configuration. Caller-owned list inputs **MUST** be copied into
immutable tuples so later mutation cannot remove a routing guard.

#### 3.4.1 context_map

`context_map` expands a single route into one leg per entry. The map is
keyed by the SOURCE-side opaque context; every value MUST be a structured
table:

| Key                   | Type           | Default | Notes                                                                                                                                                                                                          |
| --------------------- | -------------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `dest_context`        | string or null | `null`  | Opaque dest-side context. Exactly one of `dest_context` / `dest_destination`. **Required** unless `dest_destination` is set.                                                                                   |
| `dest_destination`    | table or null  | `null`  | Structured destination (see [routing-delivery.md §2.3](routing-delivery.md#23-routedestination)). Exactly one of `dest_context` / `dest_destination`. Forward-only: requires `directionality: source_to_dest`. |
| `source_origin_label` | string or null | `null`  | Per-entry forward-leg label. `null` inherits the route-level label.                                                                                                                                            |
| `dest_origin_label`   | string or null | `null`  | Per-entry reverse-leg label. `null` inherits the route-level label.                                                                                                                                            |

Unknown keys are rejected. Boolean label values are rejected before the
generic string check, matching route-level label validation. Entries with
only `dest_context` inherit route-level and adapter-level origin labels
normally.

Contexts are **opaque strings owned by their adapters**. Generic config
applies no transport-specific syntax validation: a Matrix room, a
Meshtastic channel index, a Discord channel, or an MQTT topic are all just
non-empty, stripped strings; each adapter owns its transport-specific
validation. `context_map` is mutually exclusive with `source_channel`,
`dest_channel`, `source_room`, and `dest_room`. When present, the route
MUST have exactly one source and one dest adapter. Map keys MUST already
be stripped/normalized (`" 0"` and `"0 "` are rejected; `"0"` is
accepted). Duplicate map keys are structurally impossible in YAML/TOML
but are rejected for programmatic shapes where applicable.

#### 3.4.2 Origin Label Precedence

`origin_label` is human-readable attribution rendered into relay prefixes.
The formatter variable is `{origin_label}`. Per expanded leg, the resolved
value comes from the most-specific level that is not `null`/`None`:

1. **Per-entry** `source_origin_label` (forward leg) or `dest_origin_label`
   (reverse leg) on the matched `context_map` entry, when set.
2. **Route-level** `source_origin_label` / `dest_origin_label` on
   `RouteConfig`, when set.
3. **Adapter** `origin_label` from the source adapter config (default `""`).
4. **Empty string** — `{origin_label}` renders empty.

An explicit empty string (`""`) at the per-entry or route level suppresses
fallback below that level for that leg: the `{origin_label}` template
variable resolves to empty. An absent, `null`, or `None` label falls
through to the next level. See
[routing-delivery.md §17.5.2](routing-delivery.md#1752-origin_label) and
[§17.5.8](routing-delivery.md#1758-projection-architecture-and-core-boundary)
for the full normative semantics.

`origin_label` is **observational attribution only**. It is not a routing
key, not a transport identity, not a sender identity, and not delivery
evidence. It never affects which route matches an event. The authoritative
machine-readable provenance source is the MEDRE metadata namespace
(`medre.envelope` on Matrix, `fields[0xFD]` on LXMF,
`RenderingResult.metadata` on all transports).

#### 3.4.3 Fan-In and Duplicate dest_context Values

A `context_map` MAY map two or more source contexts to the same
`dest_context` for forward-only fan-in (e.g. several source contexts
relaying into one shared dest context, each with its own
`source_origin_label`). Whether duplicate `dest_context` values are
accepted depends on the route's directionality:

- **Allowed** — only forward legs exist
  (`directionality: source_to_dest`). The inbound source context
  disambiguates the source.
- **Rejected** — reverse legs exist (`bidirectional`,
  `dest_to_source`). Duplicate `dest_context` values would become
  duplicate reverse-leg inbound source contexts, which is ambiguous.

Entries carrying a structured `dest_destination` are excluded from this
`dest_context` ambiguity check. They are forward-only, and multiple source
contexts MAY intentionally address the same structured destination entity.
The check runs at configuration validation time and fails
with a `ConfigValidationError`. See
[routing-delivery.md §17.6](routing-delivery.md#176-duplicate-dest_context-fan-in-for-context_map)
for the full directionality decision matrix.

#### 3.4.4 Removed Template Placeholders

The attribution surface was canonicalized to a single set of template
variables (see the _Clean Attribution Surface — Canonical Variables Only_
changelog fragment). The following removed placeholders are no longer
resolved and pass through as literal text in prefix templates:

| Removed placeholder | Current behavior                |
| ------------------- | ------------------------------- |
| `{meshnet_name}`    | Unknown — left as literal text. |
| `{longname}`        | Unknown — left as literal text. |
| `{shortname}`       | Unknown — left as literal text. |
| `{shortname5}`      | Unknown — left as literal text. |
| `{from_id}`         | Unknown — left as literal text. |

The canonical variables are `{origin_label}`, `{sender}`, `{sender_short}`,
`{sender_id}`, `{sender_handle}`, `{platform}`, `{route_id}`, and
`{channel}`. Transports with constrained displays additionally accept a
numeric suffix on their declared truncatable variables (`{sender5}`
renders the first five code points); transports that declare no
truncatable variables treat suffixed placeholders as unknown. Operators
with prefix templates still referencing the removed
names MUST be updated. See
[routing-delivery.md §17.5.5](routing-delivery.md#1755-shared-formatter-and-variable-schema)
for the formatter rules.

### 3.5 Editor Integration

The JSON schemas in `docs/schemas/` carry stable `$id` URLs under the
repository's `raw.githubusercontent.com/jeremiah-k/medre/main/docs/schemas/`
namespace and can be wired into YAML language servers for real-time
validation while editing. The `$id` is an identifier, not a fetched page:
language-server mappings bind the URL to the local file. Operators who
wired mappings using the earlier `medre.dev` URLs MUST remap them to the
repository URLs; the old namespace was never controlled by this project.

The current source-tree configuration schemas live under
`docs/schemas/current/`; the top-level configuration schemas are the released
0.1.0 frozen baseline (see `docs/schemas/README.md`). Use the current documents
for current source-tree configs and the frozen ones only when matching the
released 0.1.0 contract.

There are two kinds of schema, and operators MUST map them to the right
files to avoid false editor errors:

- **Full-config schema** — `docs/schemas/current/runtime-config.schema.json`.
  This validates the structure of a complete runtime config file for the
  current source tree (including optional `retry.ceiling_sweep` and
  `typing_only` route fields). The top-level
  `docs/schemas/runtime-config.schema.json` is the frozen released 0.1.0
  baseline. Map the current schema to full config files like
  `examples/configs/*.yaml` and your own `medre.yaml`.
- **Component schemas** — `docs/schemas/current/adapter-config.schema.json`
  and `docs/schemas/current/routing-config.schema.json`. These validate
  INDIVIDUAL adapter or route objects for the current source tree; the
  top-level `adapter-config.schema.json` and `routing-config.schema.json`
  retain the released 0.1.0 baseline. Mapping component schemas to a full
  config produces false errors on valid configs because the root keys
  (`runtime`, `logging`, `adapters`, `routes`, ...) are not recognized at
  the component level. Use these only when editing a single adapter table or
  route definition in isolation.

The standalone current `adapter-config.schema.json` is an untagged `anyOf` of adapter
config shapes. Several adapters intentionally share fields such as `adapter_id`
and `relay_prefix`, so an exclusive `oneOf` would reject legitimate shapes.
The enclosing `adapters.<transport>.<instance>` runtime configuration selects
the installed transport and its config dataclass, which validates that precise
adapter contract; the standalone schema cannot infer it from shared fields.
Do not add a redundant discriminator, accept old config-key aliases, or rely
on the union alone for transport-specific validation.

The full-config schema MUST accept structurally valid community transport
names. Installed-adapter availability and native destination rules MUST be
validated by `medre config check`, using adapter-owned models and validators.
Static schemas describe structure rather than snapshotting installed packages.

For a full config file, point the YAML language server at
`docs/schemas/current/runtime-config.schema.json`. A
`# yaml-language-server: $schema=` comment at the top of the file works for
ad-hoc edits:

```yaml
# yaml-language-server: $schema=../../docs/schemas/current/runtime-config.schema.json
runtime:
  name: my-bridge
# ...
```

Or register the mapping once in `.vscode/settings.json` so every config
file under your project is covered:

```json
{
  "yaml.schemas": {
    "docs/schemas/current/runtime-config.schema.json": [
      "examples/configs/*.yaml",
      "medre.yaml",
      "*.yaml"
    ]
  }
}
```

Editor validation is advisory and catches structural typos early
(unknown root keys, misspelled transport groups, wrong section shape).
It does NOT enforce per-field constraints — adapter field validation,
route policy shapes, and range checks are enforced by the typed config
dataclasses at load time. `medre config check` remains the canonical
pre-flight gate that blocks a misconfigured runtime from starting;
treat editor validation as a hint and `medre config check` as the
source of truth. Publishing to SchemaStore.io is deferred until the
public schema surface stabilizes post-first-release.

## 4. Configuration Search Order

The loader searches for configuration files in this priority order:

1. `--config` CLI flag (explicit path, must exist)
2. `MEDRE_CONFIG` environment variable
3. `$MEDRE_HOME/config.yaml` (when `MEDRE_HOME` is set)
4. Explicitly saved selection from `medre config use PATH`
5. `$XDG_CONFIG_HOME/medre/config.yaml` (defaults to `~/.config/medre/config.yaml`)
6. `./medre.yaml` (local project fallback)

The loader accepts `.yaml` and `.yml` extensions and rejects `.toml` with a
clear error. Only the boring YAML subset is supported: explicit mappings and
lists, no anchors/aliases/merge keys, no custom tags.

The loader returns a `(RuntimeConfig, ConfigSource, MedrePaths)` triple.

`medre config use PATH` MUST validate the selected YAML and effective environment
overrides before replacing the private selection pointer. The pointer MUST
contain only the absolute file path, not a copy of credentials or configuration.
The YAML MUST remain untouched. `config current` MUST show the effective path
and source; if an environment selection overrides the saved choice, `config use`
MUST explain that precedence. If discovery is blocked by an invalid higher-priority
environment selection after saving, `config use` MUST report the saved selection
and the discovery error separately. `config unset` MUST remove only the pointer.

Explicit `--config` and nonempty `MEDRE_CONFIG` selections MUST fail if their
file is missing, rather than choose another bridge. A broken, nonregular,
symlinked, oversized or malformed saved pointer MUST be refused without falling
through to another config. A failed selection MUST preserve the preceding
pointer. The saved selection applies only inside the resolved MEDRE configuration
namespace; it does not change XDG state, native-profile or storage ownership.

## 5. Environment Overrides

`MEDRE_*` environment variables are applied as overrides on top of the loaded
YAML config. The original config is never mutated — overrides produce a new
frozen instance via `dataclasses.replace()`.

### 5.1 Core Overrides

| Variable                                      | Target                                        |
| --------------------------------------------- | --------------------------------------------- |
| `MEDRE_DB_PATH`                               | `config.storage.path`                         |
| `MEDRE_LOG_LEVEL`                             | `config.logging.level`                        |
| `MEDRE_ATTACHMENTS__ENABLED`                  | `config.attachments.enabled`                  |
| `MEDRE_ATTACHMENTS__MAX_ATTACHMENT_BYTES`     | `config.attachments.max_attachment_bytes`     |
| `MEDRE_ATTACHMENTS__MAX_RETAINED_BYTES`       | `config.attachments.max_retained_bytes`       |
| `MEDRE_ATTACHMENTS__MAX_CONCURRENT_TRANSFERS` | `config.attachments.max_concurrent_transfers` |
| `MEDRE_ATTACHMENTS__TRANSFER_TIMEOUT_SECONDS` | `config.attachments.transfer_timeout_seconds` |

`MEDRE_ATTACHMENTS__<FIELD>` variables follow the same parse → coerce →
revalidate pipeline as adapter overrides: values are type-coerced against
the `AttachmentConfig` field types, the whole config is revalidated after
overrides (cross-field rules included), and unknown, malformed, or
duplicate fields are rejected with `ConfigValidationError`. Supported
field names are exactly the five fields of §2.6.

### 5.2 Adapter Overrides and Env-First Creation

Adapter overrides target configured adapter instances by normalized adapter
token using the pattern `MEDRE_ADAPTER__<TOKEN>__<FIELD>`. The token is derived
from the `adapter_id` by uppercasing and replacing non-alphanumeric
characters with underscores. Adapter IDs that normalize to the same token
are rejected (§3.3.1), so a token always addresses exactly one adapter.

A token with no matching YAML adapter is an error unless it carries a
`TRANSPORT` field, in which case the adapter is created from environment
variables alone (env-first creation). The optional `ADAPTER_ID` value of a
created adapter must satisfy the adapter identifier contract (§3.3.1) and is
used verbatim — it is never silently stripped or renamed; by default the
identifier is derived from the token (`RADIO_A` → `radio-a`). The merged
configuration is re-validated after overrides, so `medre config check`
(which applies env overrides exactly like `medre run`) gates the same
configuration the runtime will build.

Examples:

- `MEDRE_ADAPTER__MATRIX_PRIMARY__ACCESS_TOKEN`
- `MEDRE_ADAPTER__RADIO_A__SERIAL_PORT`
- `MEDRE_ADAPTER__MESHCORE_TBEAM__BLE_ADDRESS`

### 5.3 Route Overrides

Route overrides follow the pattern `MEDRE_ROUTE__<TOKEN>__<FIELD>`. Scalar route authority fields including `PRIORITY` and `OWNERSHIP` are supported for existing or env-created routes; complex `policy`, `retry`, and `context_map` structures remain YAML-only.

### 5.4 Unsupported Patterns

Transport-prefixed variables (`MEDRE_MATRIX_*`, `MEDRE_MESHTASTIC_*`,
`MEDRE_MESHCORE_*`, `MEDRE_LXMF_*`) are unsupported and rejected with
guidance to the supported `MEDRE_ADAPTER__<TOKEN>__<FIELD>` form.

## 6. XDG Path Model

| Category     | XDG Default                                         | MEDRE_HOME Mode                                 |
| ------------ | --------------------------------------------------- | ----------------------------------------------- |
| Config       | `$XDG_CONFIG_HOME/medre/` or `~/.config/medre/`     | `$MEDRE_HOME/config.yaml`                       |
| State        | `$XDG_STATE_HOME/medre/` or `~/.local/state/medre/` | `$MEDRE_HOME/state/`                            |
| Data         | `$XDG_DATA_HOME/medre/` or `~/.local/share/medre/`  | `$MEDRE_HOME/data/`                             |
| Cache        | `$XDG_CACHE_HOME/medre/` or `~/.cache/medre/`       | `$MEDRE_HOME/cache/`                            |
| Logs         | `state_dir/logs`                                    | `$MEDRE_HOME/logs/`                             |
| Database     | `state_dir/medre.sqlite`                            | `$MEDRE_HOME/state/medre.sqlite`                |
| Matrix store | `state_dir/adapters/<id>/matrix/store/`             | `$MEDRE_HOME/state/adapters/<id>/matrix/store/` |

Path placeholders `{config}`, `{state}`, `{data}`, `{cache}`, `{logs}` are
expanded via `MedrePaths.expand_placeholder()`. Directories are never created
by pure path resolution — only during runtime startup.

Programmatic callers may supply `resolve(environ=mapping)` to resolve an isolated
layout. The supplied mapping replaces MEDRE/XDG environment lookup; resolution
**MUST NOT** modify either mapping or process environment.

## 7. Adapter Config Wrapping

Every registered adapter type is wrapped in an `AdapterRuntimeConfig`-compatible
object. `GenericAdapterRuntimeConfig` is the default fallback when the registry
does not declare a specialized runtime wrapper. Specialized wrappers live in
the owning adapter distribution; core provides no transport-named aliases. Each wrapper:

1. Parses the YAML mapping for the instance
2. Separates runtime fields (`enabled`, `adapter_id`) from adapter-specific fields
3. Coerces parsed types (list to set, string-keyed to int-keyed dicts)
4. Constructs and validates the adapter's own config dataclass
5. Stores the validated adapter config in a `.config` attribute

`AdapterConfigSet` groups all adapters by transport type and provides
`all_enabled()` iteration. Duplicate adapter IDs across transports are rejected
at validation time.

## 8. CLI

```bash
medre run [--config PATH]           # Start the MEDRE runtime
medre config check [--config PATH]  # Validate config file
medre config sample                 # Print a sample YAML config
medre config bridge --output PATH   # Author and preview a bridge offline
medre paths                         # Print resolved MEDRE paths
medre version                       # Print MEDRE version
```

### 8.1 Guided bridge authoring

`medre config bridge` MUST validate authored YAML through the same typed models,
environment override layer, and route compiler as ordinary configuration. It
MUST NOT start adapters, contact native services/devices, or install packages.
Without `--config`, it starts from installed adapters' fake samples with no
routes; with `--config`, it preserves the input's adapter fields and existing
routes. Environment values MUST NOT be serialized into the output.

The workflow requires two distinct enabled adapter instances and at least one
explicit source/destination context pair. It creates a text-message route using
the existing `context_map`, directionality, policy, and origin-label fields;
there are no new runtime configuration fields. Duplicate source contexts,
ambiguous reverse mappings, existing route IDs, blocking plan errors, and
duplicate explicit text bridge legs MUST prevent saving. Native context strings
MUST remain opaque to core. Loop warnings MUST remain visible in the plan.
Unknown adapter references in disabled routes MUST also prevent saving, matching
`config check`. Duplicate detection includes an existing wildcard source that
would deliver text to the same explicit target context.
An existing enabled text route on the same adapter pair MUST also prevent saving
when its source domain overlaps a new bridge leg and its target context is
unspecified. Disabled routes MUST NOT be treated as active duplicate deliveries.

Interactive authoring MUST reject errors in the existing configuration and an
invalid requested route ID before collecting context values. Context-specific
failures MUST allow another attempt while retaining earlier accepted pairs.
The offline text plan MUST display each leg's actual source-to-target address
flow, including reverse-only legs; JSON retains the configured mapping provenance.

Before returning a successful draft, authoring MUST run enabled adapters'
adapter-owned pure `runtime_config_preparer` hooks against the compiled route
set, matching startup preflight for both fake and real instances. Hook failures
MUST prevent preview success and saving. Derived native values MUST NOT be
serialized into the draft; adapter restrictions remain adapter-owned.

`--preview` MUST NOT write configuration. `--json` emits the existing route-plan
shape; prompts and guidance go to stderr. Noninteractive authoring requires
explicit endpoint IDs, direction, and context pairs. Interactive saving requires
confirmation after preview. Output files MUST be exclusively created and MUST
NOT overwrite existing files, directories, or symlinks. POSIX file permissions
MUST restrict access to the owner; Windows deployments require an appropriate
parent-directory ACL. Configuration errors exit 2; EOF/interruption exits 1.
Confirmation accepts `yes`/`y` and `no`/`n` without case sensitivity or surrounding
whitespace; an unrecognized answer MUST prompt again. A blank answer declines.
Suggested fake-smoke commands MUST require every enabled saved adapter to be fake.
Windows copyable commands target PowerShell and MUST quote arguments literally.

Validation establishes configuration and routing consistency, not native SDK,
authentication, address, or delivery readiness. Known raw/environment secrets
and adapter-declared secret fields MUST be redacted from authoring error details.
This includes their ordinary string, Python repr, and JSON-escaped forms.
Secret field heuristics MUST match whole field-name tokens rather than arbitrary
substrings (so `enabled` is not secret-bearing). Known values shorter than eight
characters MUST be redacted as whole tokens or quoted forms, preserving their
occurrences within unrelated words.

## 9. Configuration Error Hierarchy

```text
ConfigError                          # Base
  ConfigNotFoundError                # File not found
  ConfigValidationError              # Validation failure
  ConfigFileError                    # File read/parse error
```
