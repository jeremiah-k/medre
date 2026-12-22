# Configuration Reference

MEDRE uses YAML configuration files as the primary configuration source. Environment variables provide overrides for every config field and are useful for secrets and container deployments. Path defaults follow the XDG Base Directory Specification, with a single-directory `MEDRE_HOME` mode for Docker and Kubernetes.

The runtime and configuration-aware CLI commands share the same loader. Library
consumers can construct adapter configs directly in Python without a YAML file.

MEDRE accepts a boring subset of YAML: explicit mappings and sequences only.
No anchors, aliases, merge keys, or custom tags are supported. Values that
YAML could misread must be quoted — Matrix room IDs (`"!room:server"`), MXIDs
(`"@user:server"`), channel IDs where string semantics matter (`"0"`), and
path placeholders like `"{state}/medre.sqlite"`.

## Configuration Search Order

The runtime locates its config file by searching in this order:

1. `--config` CLI flag — explicit path. Exits with error if file does not exist.
2. `MEDRE_CONFIG` environment variable — full path to a YAML file; an invalid
   path fails instead of falling through to another bridge.
3. `$MEDRE_HOME/config.yaml` — if `MEDRE_HOME` is set.
4. Saved selection from `medre config use PATH`.
5. XDG config path — `~/.config/medre/config.yaml` (or `$XDG_CONFIG_HOME/medre/config.yaml`).
6. `./medre.yaml` — fallback in the current working directory.

The loader accepts `.yaml` and `.yml` extensions and rejects `.toml` with a
clear error. The first file found wins. If no file is found, the runtime exits with `ConfigNotFoundError`.

Use `medre config check` to verify which file is loaded and whether it parses correctly.

To build a route interactively, use
[`medre config bridge`](guided-configuration.md). It selects configured
instances, authors explicit context mappings, and previews production route
expansion before saving a new file. After authoring,
`medre config preview-message --config bridge.yaml --route ROUTE_ID --json`
displays fixed synthetic destination text through the registered pure renderers. This is
presentation-only; it does not run a bridge, grant native sends, or test
recipient acceptance. See [synthetic preview](../spec/synthetic-message-preview.md).

## Pre-flight Validation with `medre config check`

`medre config check --config <path>` loads and validates a config file
without starting the runtime. Run it before `medre run` to surface config
errors fast — a clean `Config valid` means the file parses, every section
passes its validators, and every route adapter reference resolves.

### What it validates

- **Strict YAML parsing** — anchors, aliases, merge keys, duplicate keys,
  exotic tags, and multi-document streams are all rejected. Errors include
  `path:line:column:` locations and never echo raw file content.
- **Unknown keys** — rejected at the root, adapter-instance, route,
  section, and nested-section levels. Error messages name the offending key
  and list the accepted keys.
- **Section types and shapes** — `runtime`, `logging`, `storage`, `retry`,
  `adapters`, `routes`, and `runtime.limits` must each be a mapping;
  transport groups and adapter instances must be mappings. Unknown transport
  groups (e.g. `adapters.matrixx`) are rejected.
- **Adapter identifiers** — instance names and `adapter_id` values must
  start with a letter or digit and contain only letters, digits, dots,
  hyphens, and underscores (max 255 characters); duplicates across
  transports and environment-token collisions (two IDs normalizing to the
  same `MEDRE_ADAPTER__<TOKEN>`) are rejected here, before any state
  directory is created. Environment overrides are applied exactly as
  `medre run` applies them, so env-first adapters and env-var values are
  checked by the same gate.
- **Adapter shapes** — every adapter config runs its transport-specific
  `validate()` (e.g. `MatrixConfig.validate()` rejects a `homeserver` that
  does not start with `http://` or `https://`).

### Exit codes

| Code | Meaning                                                                                                                           |
| ---- | --------------------------------------------------------------------------------------------------------------------------------- |
| `0`  | Valid — loaded, parsed, and all validators passed.                                                                                |
| `2`  | Config error — YAML parse, unknown key, type/shape, adapter identifier, adapter `validate()`, route ref, or limits-range failure. |

On error, MEDRE prints `Config error: <message>` to stderr — a single line,
no traceback. Raw secrets are not echoed; diagnostics may include safe IDs, key names, type names, and `section_path` locations.

### What it does not check

- **SDK availability** — whether optional transport SDKs (`mindroom-nio` or
  `mtjk`) are importable is checked at `medre run` startup, not here. A
  fake-only config validates regardless of installed SDKs; a `real` adapter
  config validates structurally even when the SDK is missing (the adapter
  lazily imports the transport interface at startup and raises an actionable
  error if the installed client library lacks it).
- **Storage path writability** — the storage directory is created at
  `medre run` startup, not at `medre config check`.

For interactive route debugging, `medre routes validate [--config PATH]`
prints a topology preview alongside the same route validation.

### Collecting a support bundle

`medre support bundle --config <path> --output medre-support.zip`
collects an offline, redacted support bundle for issue reports. The ZIP
is built from config discovery, `config check`, the route plan, the
adapter inventory, config/adapter schema presence, environment metadata,
and a redacted copy of the parsed config. It is offline by design: no
adapters start, no live health is refreshed, and no network or hardware
I/O is performed.

The support bundle is **observational, not delivery evidence**. It does
not include live probe results, adapter health refresh, storage contents
(events, receipts, outbox rows), delivery evidence, runtime logs, or any
hardware/network checks. For storage-backed delivery evidence use
`medre inspect event --evidence` (per-event) or `medre evidence
--storage-path` (storage-backed evidence report) — these are separate
paths, not parts of the bundle. See [troubleshooting.md](troubleshooting.md)
for the full bundle contents, the complete not-included list, and the
redaction scope.

### Route Topology Preview with `medre routes plan`

`medre routes plan --config <path>` renders the expanded route topology
the runtime will build, **without performing any live network or hardware
I/O**. No adapter is started, no SDK is imported, no transport is
contacted — the plan is computed purely from the effective config after the
same environment overrides runtime applies.

What the plan shows:

- The configured adapters (id, transport, kind, `origin_label`).
- Every expanded route leg, one row per leg, including the legs produced
  by `context_map` expansion and bidirectional reverse legs.
- The direction of each leg (forward / reverse, and the transport pair).
- The resolved `origin_label` per leg and its provenance — per-entry,
  route-level, adapter fallback, or unset — so the relay-prefix
  precedence chain is visible end-to-end.
- Fan-in decisions: when a `context_map` maps multiple source contexts
  into one `dest_context` and the route only creates forward legs
  (`source_to_dest`), the plan annotates the fan-in as allowed.

The plan is **observational, not delivery evidence**. It describes the
shape the router will receive; it does not record, prove, or guarantee
any delivery. Use `medre config check` for general validation (YAML,
unknown keys, adapter shapes, route adapter references) and
`medre routes plan` for the expanded-topology preview. The two commands
are complementary: `config check` answers "is this config well-formed?",
`routes plan` answers "what will MEDRE actually build from it?".

### Docker `${VAR}` configs cannot be loaded directly

Docker bridge configs (`examples/configs/docker-matrix-bridge.yaml`,
`examples/configs/docker-meshtastic-bridge.yaml`) use `${MEDRE_HOMESERVER}`,
`${MEDRE_ACCESS_TOKEN}`, and similar placeholders. Neither MEDRE nor Compose substitutes variables
in the bind-mounted YAML. An `env_file` only supplies process environment
variables. The loader treats `{...}` as a [path placeholder](#path-placeholders)
and rejects `${VAR}` as invalid, before applying environment overrides.
Follow the [Docker example configuration procedure](docker.md#prepare-a-docker-bridge-example)
to make a private copy with concrete values before validation. Use the
programmatic integration fixtures for the original Docker validation campaigns.

## YAML Schema Reference

### `runtime`

Top-level runtime behaviour.

```yaml
runtime:
  name: medre # instance name (informational)
  adapter_start_timeout_seconds: 60 # cooperative per-adapter connection budget
  shutdown_timeout_seconds: 10 # graceful shutdown deadline in seconds
```

| Field                           | Type   | Default   | Description                                                                           |
| ------------------------------- | ------ | --------- | ------------------------------------------------------------------------------------- |
| `name`                          | string | `"medre"` | Instance name used in logs and diagnostics.                                           |
| `adapter_start_timeout_seconds` | number | `60`      | Cooperative deadline for each adapter start; unavailable adapters fail independently. |
| `shutdown_timeout_seconds`      | int    | `10`      | Maximum seconds to wait for adapters to stop before forcing exit.                     |

Use MEDRE_RUNTIME_ADAPTER_START_TIMEOUT_SECONDS to override the startup budget
in a deployment environment. Expiry cancels that adapter's setup and retires its
partial resources while healthy peers continue. This is a cooperative deadline:
native constructor threads require SDK cancellation or a worker-process boundary
to bound process exit. Runtime shutdown does not forcibly terminate Python threads.
Keep this budget above an adapter's initial connection wait to allow its degraded
startup and background recovery policy to take ownership; the 60-second default
allows Meshtastic's normal 30-second initial wait to finish first.

### `logging`

```yaml
logging:
  level: INFO # INFO, DEBUG, WARNING, ERROR
  format: text # text or json
```

| Field    | Type   | Default  | Description                                                                               |
| -------- | ------ | -------- | ----------------------------------------------------------------------------------------- |
| `level`  | string | `"INFO"` | Log level for the `medre.*` logger namespace. One of `INFO`, `DEBUG`, `WARNING`, `ERROR`. |
| `format` | string | `"text"` | Output format. `text` for human-readable, `json` for structured logging.                  |

`level` controls MEDRE logs only — dependency libraries (nio, meshtastic, aiohttp, etc.) inherit the root logger level (`WARNING`) unless explicitly configured via `logging.overrides`.

Runtime startup, readiness, and shutdown summaries use the same format and
level as MEDRE logs. Text output timestamps every physical line, including
traceback continuations, in the local timezone with a UTC offset. JSON output
emits one object per record, including summaries, with the event's creation
time in UTC. Setting `level: WARNING` hides informational summaries.

#### `logging.overrides` — Troubleshooting Escape Hatch

Per-logger level overrides for dependency libraries. Each key is a Python logger name and the value is a log level string. This is a troubleshooting tool — add overrides only when debugging an integration issue, then remove them.

**Default dependency log levels** (applied automatically):

| Logger           | Default Level | Reason                                                       |
| ---------------- | ------------- | ------------------------------------------------------------ |
| `nio`            | `WARNING`     | Crypto key and sync noise at INFO                            |
| `nio.crypto.log` | `ERROR`       | Olm/Megolm session warnings; extremely noisy at lower levels |
| `meshtastic`     | `WARNING`     | SDK prints every radio packet at INFO                        |
| `aiohttp`        | `WARNING`     | HTTP access logs at INFO                                     |
| `peewee`         | `WARNING`     | Query logging at DEBUG, noisy at INFO                        |
| `urllib3`        | `WARNING`     | Noisy HTTP/retry logs                                        |
| `serial`         | `WARNING`     | Verbose device I/O                                           |
| `serial_asyncio` | `WARNING`     | Verbose async serial/device I/O                              |
| `asyncio`        | `WARNING`     | Event-loop/debug chatter                                     |

Example troubleshooting config (remove after debugging):

```yaml
logging:
  overrides:
    aiohttp: INFO
    meshtastic: DEBUG
    nio: DEBUG
    "nio.crypto.log": WARNING
```

### `storage`

```yaml
storage:
  backend: sqlite
  path: "{state}/medre.sqlite"
```

| Field     | Type   | Default    | Description                                                                                               |
| --------- | ------ | ---------- | --------------------------------------------------------------------------------------------------------- |
| `backend` | string | `"sqlite"` | Storage backend. Currently only `sqlite` is supported.                                                    |
| `path`    | string | `None`     | Database file path. Supports [path placeholders](#path-placeholders). Defaults to `{state}/medre.sqlite`. |

MEDRE uses a single configured storage backend holding canonical events, delivery receipts, native references, replay state, and cross-adapter relationships. There is no per-adapter database. Transport-owned local files (Matrix crypto stores, LXMF identities) live under adapter state roots.

### `attachments`

Generic durable-attachment relay policy. **Disabled by default**; enabling it
is an explicit operator decision.

```yaml
attachments:
  enabled: false # master switch for retaining and transferring attachment bytes
  max_attachment_bytes: 10485760 # 10 MiB per primary attachment
  max_retained_bytes: 268435456 # 256 MiB total retained bytes
  max_concurrent_transfers: 2 # downloads and uploads combined
  transfer_timeout_seconds: 60.0 # deadline for one binary transfer
```

| Field                      | Type   | Default    | Description                                                                                                      |
| -------------------------- | ------ | ---------- | ---------------------------------------------------------------------------------------------------------------- |
| `enabled`                  | bool   | `false`    | Master switch for retaining and transferring attachment bytes.                                                   |
| `max_attachment_bytes`     | int    | `10485760` | Maximum measured size of one primary attachment (10 MiB); must not exceed `max_retained_bytes`.                  |
| `max_retained_bytes`       | int    | `268435456`| Maximum total of unique retained attachment bytes (256 MiB); reaching the quota rejects new content, no eviction. |
| `max_concurrent_transfers` | int    | `2`        | Maximum concurrent binary transfers (downloads and uploads combined), runtime-wide.                              |
| `transfer_timeout_seconds` | number | `60.0`     | Deadline in seconds for one binary transfer.                                                                     |

While `enabled` is `false`, no attachment bytes are fetched, stored, or
delivered, previously retained bytes are not transferred either, and media
events carry honest unavailable descriptors instead of bytes. Telegram,
Discord, Chatmail, XMPP, SimpleX Chat, Matrix, and — when the backend
advertises a file limit — Bitchat relay media while this policy is enabled;
per-platform ceilings and descriptors are recorded in each
[transport profile](../spec/transport-profiles/README.md). Invalid
combinations fail validation: booleans are never accepted where a number is
required, and `max_attachment_bytes` must not exceed `max_retained_bytes`.
Use the `MEDRE_ATTACHMENTS__*` variables from the
[core environment variables](#core-environment-variables) table to override
the policy per deployment. See the
[configuration contract](../spec/configuration.md#26-attachmentconfig) for the
full validation rules and [message storage](message-storage.md) for what
enabling retention writes to disk.

### Adapter Identifiers

Every adapter instance has an identifier: the mapping key under
`adapters.<transport>` (e.g. `main`), overridable with an explicit
`adapter_id` field or an env `ADAPTER_ID` value. The identifier names the
adapter's state directory (`{state}/adapters/<adapter_id>/`) and its
environment-override token, so MEDRE enforces one naming rule at every
configuration seam:

- Start with a letter or digit; then letters, digits, dots (`.`), hyphens
  (`-`), and underscores (`_`) only; at most 255 characters.
- Rejected: empty or whitespace-only values, `/` and `\` (on every host,
  including Windows-style separators on Linux), NUL, `.`/`..`/`...`,
  drive-like values such as `C:`, trailing periods, Windows DOS device names
  (`CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`, including
  extensions), and values that would produce an empty environment token.
- IDs are used verbatim — never silently stripped or renamed — and two IDs
  that normalize to the same environment token (e.g. `radio.a` and
  `radio_a`, or `Main` and `main`) are rejected as ambiguous.

Good examples: `main`, `radio`, `radio-a`, `radio.a`, `mc_node`,
`meshcore_lab`, `matrix-primary`.

This rule applies only to adapter identifiers. Route IDs keep their own
contract, `origin_label` stays free prose, and native identities (Matrix
user/room IDs, MeshCore node numbers and key prefixes) are unaffected.

### `adapters.matrix.<instance_name>`

Each Matrix adapter instance is a separate mapping entry under `adapters.matrix`.
The `<instance_name>` key becomes the `adapter_id` unless overridden.

```yaml
adapters:
  matrix:
    main:
      enabled: true
      adapter_id: main
      homeserver: "https://matrix.example.com"
      user_id: "@bot:example.com"
      access_token: "<matrix-access-token>"
      room_allowlist:
        - "!room:example.com"
      sync_timeout_ms: 30000
      encryption_mode: e2ee_required
```

| Field                              | Type             | Default           | Description                                                                                                                                                                                |
| ---------------------------------- | ---------------- | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `enabled`                          | bool             | `true`            | Whether this adapter instance is active.                                                                                                                                                   |
| `adapter_kind`                     | string           | `"real"`          | `"real"` builds the live adapter; `"fake"` builds a simulated adapter.                                                                                                                     |
| `adapter_id`                       | string           | instance name     | Unique identifier. Defaults to the mapping key.                                                                                                                                            |
| `homeserver`                       | string           | _(required)_      | Matrix homeserver URL. Must start with `http://` or `https://`.                                                                                                                            |
| `user_id`                          | string           | _(required)_      | Fully-qualified Matrix user ID.                                                                                                                                                            |
| `access_token`                     | string           | `""`              | Access token. Treat as a secret.                                                                                                                                                           |
| `room_allowlist`                   | list of string   | `None`            | Room IDs to accept. `None` means all rooms.                                                                                                                                                |
| `metadata_embedding_mode`          | string           | `"safe"`          | How metadata is embedded in messages.                                                                                                                                                      |
| `sync_timeout_ms`                  | int              | `30000`           | Long-polling sync timeout in milliseconds.                                                                                                                                                 |
| `initial_sync_timeout_seconds`     | number           | `45.0`            | Wait after room joins for the first acknowledged sync. `0` disables waiting; the complete start remains bounded by `runtime.adapter_start_timeout_seconds`.                                |
| `startup_backlog_suppress_seconds` | number           | `60.0`            | Tolerance before the adapter start baseline: inbound events with an older origin server timestamp are startup history and never forward on any ingress path. `0` disables the suppression. |
| `encryption_mode`                  | string           | `"e2ee_required"` | `e2ee_required` (default), `plaintext`, or `e2ee_optional`. Unencrypted rooms keep working unless `require_encrypted_rooms` is `true`.                                                     |
| `require_encrypted_rooms`          | bool             | `false`           | When `true`, only operate in encrypted rooms. Invalid with `encryption_mode="plaintext"`.                                                                                                  |
| `relay_prefix`                     | `string or null` | `None`            | Null selects automatic attribution; `""` disables; otherwise a prefix template.                                                                                                            |

`device_id` and `store_path` are not operator-facing — the runtime derives them automatically.

### `adapters.meshtastic.<instance_name>`

```yaml
adapters:
  meshtastic:
    radio:
      enabled: false
      adapter_id: radio
      connection_type: serial
      serial_port: /dev/ttyACM0
      host: meshtastic.local
      port: 4403
      ble_address: ""
      origin_label: MyMesh
      default_channel: 0
      channel_mapping:
        "0": general
        "1": admin
      message_delay_seconds: 2.2
      startup_backlog_suppress_seconds: 5.0
      startup_packet_drain_seconds: 15.0 # Initial drain; 0 also disables reconnect bootstrap.
      sync_timeout_ms: 30000
      outbound_mode: enabled
```

| Field                              | Type               | Default       | Description                                                                                             |
| ---------------------------------- | ------------------ | ------------- | ------------------------------------------------------------------------------------------------------- |
| `enabled`                          | bool               | `true`        | Active status.                                                                                          |
| `adapter_kind`                     | string             | `"real"`      | `"real"` or `"fake"`.                                                                                   |
| `adapter_id`                       | string             | instance name | Unique identifier.                                                                                      |
| `connection_type`                  | string             | `"fake"`      | `fake`, `tcp`, `serial`, `ble`, or `websocket`.                                                         |
| `host`                             | string             | `None`        | Hostname or IP for TCP. Required when `connection_type="tcp"`.                                          |
| `port`                             | int                | `None`        | Port for TCP.                                                                                           |
| `serial_port`                      | string             | `None`        | Serial device path. Required when `connection_type="serial"`.                                           |
| `ble_address`                      | string             | `None`        | BLE MAC address. Required when `connection_type="ble"`.                                                 |
| `websocket_url`                    | string             | `None`        | WebSocket endpoint URL (`ws://` or `wss://`). Required when `connection_type="websocket"`.              |
| `websocket_ca`                     | string             | `None`        | Optional custom CA bundle path for `wss://` WebSocket connections.                                      |
| `origin_label`                     | string             | `""`          | Platform-neutral source label for relay prefixes.                                                       |
| `default_channel`                  | int                | `0`           | Default radio channel index for outbound messages.                                                      |
| `channel_mapping`                  | dict of int→string | `{}`          | Maps channel indices to human-readable names.                                                           |
| `message_delay_seconds`            | float              | `2.2`         | Minimum delay between outbound messages (pacing).                                                       |
| `startup_backlog_suppress_seconds` | float              | `5.0`         | Stale `rxTime` tolerance before each connection watermark; `0` disables.                                |
| `startup_packet_drain_seconds`     | float              | `15.0`        | Initial relay drain, retired on reconnect; `0` also disables the 5s age-unprovable reconnect bootstrap. |
| `sync_timeout_ms`                  | int                | `30000`       | Positive initial wait budget and SDK phase timeout in milliseconds.                                     |
| `relay_prefix`                     | `string or null`   | `None`        | Null selects automatic attribution; `""` disables; otherwise a prefix template.                         |
| `max_text_bytes`                   | int                | `227`         | Maximum UTF-8 byte budget for final radio text.                                                         |
| `outbound_mode`                    | string             | `"enabled"`   | `"enabled"` allows RF transmission; `"listen_only"` suppresses all outbound delivery.                   |

#### Outbound Gate Semantics (Meshtastic)

| Value           | Inbound | Outbound                           | Delivery receipt                        |
| --------------- | ------- | ---------------------------------- | --------------------------------------- |
| `"enabled"`     | Normal  | Normal                             | Normal                                  |
| `"listen_only"` | Normal  | Suppressed — non-retryable failure | `outbound suppressed: listen_only mode` |

### `adapters.meshcore.<instance_name>`

```yaml
adapters:
  meshcore:
    radio:
      enabled: false
      adapter_id: radio
      connection_type: serial
      serial_port: /dev/ttyUSB0
      serial_baudrate: 115200
      host: meshcore.local
      port: 4000
      ble_address: ""
      origin_label: ""
      default_channel: 0
      message_delay_seconds: 0.5
      identity: my-node
      pubkey: abcdef0123456789
      node_config: {}
```

| Field                                           | Type       | Default       | Description                                                        |
| ----------------------------------------------- | ---------- | ------------- | ------------------------------------------------------------------ |
| `enabled`                                       | bool       | `true`        | Active status.                                                     |
| `adapter_kind`                                  | string     | `"real"`      | `"real"` or `"fake"`.                                              |
| `adapter_id`                                    | string     | instance name | Unique identifier.                                                 |
| `connection_type`                               | string     | `"fake"`      | `fake`, `tcp`, `serial`, or `ble`.                                 |
| `host` / `port` / `serial_port` / `ble_address` | string/int | `None`        | Connection parameters. TCP port defaults to 4000 when `port=None`. |
| `origin_label`                                  | string     | `""`          | Platform-neutral source label for relay prefixes.                  |
| `default_channel`                               | int        | `0`           | Default outbound channel.                                          |
| `message_delay_seconds`                         | float      | `0.5`         | Pacing.                                                            |
| `identity`                                      | string     | `None`        | MeshCore node identity string.                                     |
| `pubkey`                                        | string     | `None`        | Public key as hex string.                                          |
| `max_text_bytes`                                | int        | `160`         | Maximum UTF-8 byte budget for rendered radio text.                 |
| `serial_baudrate`                               | int        | `115200`      | Baud rate for serial connection.                                   |
| `node_config`                                   | dict       | `{}`          | Opaque node-specific settings. No secret keys.                     |
| `relay_prefix`                                  | `string`   | `""`          | `""` disables; otherwise a prefix template. Null is not accepted.  |

### `adapters.lxmf.<instance_name>`

```yaml
adapters:
  lxmf:
    local:
      enabled: false
      adapter_id: local
      connection_type: reticulum
      display_name: MEDRE
      stamp_cost: 8
      default_delivery_method: direct
      # outbound_propagation_node: "0123456789abcdef0123456789abcdef"
      origin_label: ""
      default_channel: 0
      message_delay_seconds: 0.5
      metadata_embedding: true
      identity_path: "{state}/lxmf/identity"
      # storage_path: "{state}/lxmf/router"  # required for reticulum mode
```

| Field                       | Type     | Default       | Description                                                                                         |
| --------------------------- | -------- | ------------- | --------------------------------------------------------------------------------------------------- |
| `enabled`                   | bool     | `true`        | Active status.                                                                                      |
| `adapter_kind`              | string   | `"real"`      | `"real"` or `"fake"`.                                                                               |
| `adapter_id`                | string   | instance name | Unique identifier.                                                                                  |
| `connection_type`           | string   | `"fake"`      | `fake` or `reticulum`.                                                                              |
| `display_name`              | string   | `""`          | Display name for LXMF announces.                                                                    |
| `stamp_cost`                | int      | `8`           | Advertised message stamp cost. `0` leaves it unset; positive values are `1..99`.                    |
| `default_delivery_method`   | string   | `"direct"`    | `direct`, `opportunistic`, `propagated`, or `paper`.                                                |
| `outbound_propagation_node` | string   | `None`        | 32-hex-character LXMF propagation-node destination hash; required for real-mode propagated default. |
| `origin_label`              | string   | `""`          | Platform-neutral source label for relay prefixes.                                                   |
| `default_channel`           | int      | `0`           | Default outbound channel.                                                                           |
| `message_delay_seconds`     | float    | `0.5`         | Pacing.                                                                                             |
| `metadata_embedding`        | bool     | `true`        | Whether to embed MEDRE metadata in LXMF fields.                                                     |
| `identity_path`             | string   | `None`        | Path to Reticulum identity file. Supports path placeholders.                                        |
| `storage_path`              | string   | `None`        | Required when connection_type="reticulum". Path for LXMRouter storage. Supports path placeholders.  |
| `relay_prefix`              | `string` | `""`          | `""` disables; otherwise a prefix template. Null is not accepted.                                   |

### `adapters.xmpp.<instance_name>`

Install `xmpp` and configure `jid`, `rooms`, `peers`, and `nickname` for a
dedicated account. Supply `password` through
`MEDRE_ADAPTER__<TOKEN>__PASSWORD`. Room and peer allowlists use exact bare JIDs;
optional `host` and `port` overrides are supplied together. See the
[XMPP setup guide](https://github.com/jeremiah-k/medre-adapter-xmpp/blob/main/docs/setup.md)
and
[profile](../spec/transport-profiles/xmpp.md) for native connection and field
semantics. Routes use the allowed room or contact JID as a channel string.

### `adapters.chatmail.<instance_name>`

Install `chatmail` and provision the dedicated profile explicitly through
`medre adapter chatmail`. Configure `account_id` and integer `chats` from that
profile's accepted conversations. `accounts_dir` and `state_dir` can override
per-instance defaults. Routes use decimal channel strings, such as `"12"`.
See the
[Chatmail setup guide](https://github.com/jeremiah-k/medre-adapter-chatmail/blob/main/docs/setup.md)
and
[profile](../spec/transport-profiles/chatmail.md) for preparation, recovery,
private state, and native delivery boundaries.

### `adapters.simplexchat.<instance_name>`

Install `simplexchat` and use `medre adapter simplexchat` to initialize a
dedicated profile and inspect active groups/contacts. Configure `user_id` and
string `chats`, such as `[group:7, contact:3]`. Profile path overrides use
`database_prefix`; an encrypted profile's key can be supplied through
`MEDRE_ADAPTER__<TOKEN>__DATABASE_KEY`. Routes use the exact allowlisted string.
See the
[SimpleX Chat setup guide](https://github.com/jeremiah-k/medre-adapter-simplexchat/blob/main/docs/setup.md)
and
[profile](../spec/transport-profiles/simplexchat.md) for ownership and startup
budget considerations.

### `routes.<route_id>`

Routes define named bridges between adapters. `route_id` contains only alphanumeric characters, underscores, or hyphens, and must be unique across the entire configuration.

Routes reference **adapter IDs** (the resolved `adapter_id` value), not the mapping key.

```yaml
routes:
  matrix_radio_bridge:
    source_adapters:
      - main
    dest_adapters:
      - radio
    directionality: bidirectional
    priority: 50
    ownership: shared
    enabled: true
    source_room: "!room:example.com"
    dest_channel: "1"
    policy:
      allowed_event_types:
        - message.created
```

| Field                                                           | Type           | Default            | Description                                                                                                                                                              |
| --------------------------------------------------------------- | -------------- | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `source_adapters`                                               | list of string | _(required)_       | Adapter IDs that originate events. No overlap with `dest_adapters`, except a `typing_only` route with distinct channels.                                                 |
| `dest_adapters`                                                 | list of string | _(required)_       | Adapter IDs that receive events. No overlap with `source_adapters`, except a `typing_only` route with distinct channels.                                                 |
| `directionality`                                                | string         | `"source_to_dest"` | `source_to_dest`, `dest_to_source`, or `bidirectional`.                                                                                                                  |
| `priority`                                                      | integer        | `100`              | Route matching/planning order; lower values run first, then route ID for ties. Not transport QoS.                                                                        |
| `ownership`                                                     | string         | `"shared"`         | `shared` permits overlap; `exclusive` rejects overlap with other enabled exclusive route source domains.                                                                 |
| `enabled`                                                       | bool           | `true`             | Active at startup. Disabled routes are validated but not registered.                                                                                                     |
| `forward_typing`                                                | bool           | `false`            | Forward transient activity on concrete channel mappings when both adapters support typing. Static route allowlists apply.                                                |
| `typing_only`                                                   | bool           | `false`            | Content-free typing grant: requires `forward_typing: true`, concrete channels (distinct for same-adapter overlap), no `context_map`, and never matches canonical events. |
| `source_room` / `dest_room` / `source_channel` / `dest_channel` | string         | `None`             | Room/channel targeting. `source_room` is an alias for `source_channel`, `dest_room` for `dest_channel`.                                                                  |

#### Route Policy (`routes.<route_id>.policy`)

Optional static allowlist policy. A policy denial produces a `status="suppressed"` receipt with `failure_kind="policy_suppressed"` — not retryable. All policy fields are config-file-only (not settable via environment variables).

| Field                     | Type           | Default | Description                                         |
| ------------------------- | -------------- | ------- | --------------------------------------------------- |
| `allowed_event_types`     | list of string | `[]`    | Event kinds this route permits. Empty = all events. |
| `allowed_source_adapters` | list of string | `[]`    | Source adapter names to permit. Empty = any.        |
| `allowed_dest_adapters`   | list of string | `[]`    | Destination adapter names to permit. Empty = any.   |
| `sender_allowlist`        | list of string | `[]`    | Permitted sender identities. Empty = any sender.    |
| `room_allowlist`          | list of string | `[]`    | Permitted room identifiers. Empty = any room.       |
| `channel_allowlist`       | list of string | `[]`    | Permitted channel identifiers. Empty = any channel. |

Unknown keys are rejected at config load time. Allowlist values must be arrays
of strings. Use `[]` for an explicitly unrestricted field; `null` is rejected.
An explicitly declared `policy`, `retry`, or `context_map` section must be a
mapping, not `null`, to prevent silently dropping configured controls.
Route `enabled` is a YAML boolean (`true` or `false`), never a quoted string;
adapter IDs must already be normalized strings. Retry intervals and per-route
backoff delays must be finite numbers, not YAML `.nan`/`.inf` values.

#### Route Retry (`routes.<route_id>.retry`)

Optional per-route retry policy for transient delivery failures. Both the route retry and the global `retry` section need to be enabled for automatic retry.

```yaml
routes:
  matrix_radio_bridge:
    retry:
      enabled: true
      max_attempts: 3
      backoff_base: 2.0
      max_delay_seconds: 60.0
      jitter: false
```

| Field               | Type  | Default | Description                                          |
| ------------------- | ----- | ------- | ---------------------------------------------------- |
| `enabled`           | bool  | `true`  | Retry scheduling active for this route.              |
| `max_attempts`      | int   | `3`     | Maximum total delivery attempts (including initial). |
| `backoff_base`      | float | `2.0`   | Base delay in seconds for exponential backoff.       |
| `max_delay_seconds` | float | `60.0`  | Upper bound for backoff delay.                       |
| `jitter`            | bool  | `false` | Whether to add jitter to backoff.                    |

#### context_map

`context_map` expands a single route into N legs, one per map entry. The
map is keyed by the SOURCE-side opaque context; each value is a structured
table:

```yaml
routes:
  multi_context_bridge:
    source_adapters:
      - radio
    dest_adapters:
      - main
    directionality: bidirectional
    enabled: true
    context_map:
      "0":
        dest_context: "!general:example.com"
      "1":
        dest_context: "!admin:example.com"
```

The map key is the SOURCE-side opaque context — here the Meshtastic channel
indices arriving on the `radio` adapter; the `dest_context` values are
Matrix rooms on the `main` adapter.

Contexts are **opaque strings owned by their adapters**. Generic config
applies no transport-specific syntax validation — a Matrix room, a
Meshtastic channel index, a Discord channel, or an MQTT topic are all
just non-empty, stripped strings. Configuration genericity example (no
such adapters ship with MEDRE; the shape is what matters):

```yaml
routes:
  discord_meshcore_bridge:
    source_adapters:
      - discord-bot
    dest_adapters:
      - meshcore-node
    directionality: bidirectional
    enabled: true
    context_map:
      "general-chat":
        dest_context: "t-100" # MeshCore channel tag
      "ops-chat":
        dest_context: "t-200"
        source_origin_label: "Discord Ops"

  mqtt_matrix_drop:
    source_adapters:
      - mqtt-client
    dest_adapters:
      - main
    directionality: source_to_dest
    enabled: true
    context_map:
      "sensors/home/temperature":
        dest_context: "!sensors:example.com"
```

Limitations:

- Mutually exclusive with `source_room`, `dest_room`, `source_channel`, `dest_channel`.
- Route must have exactly one source and one destination adapter.
- Map keys must already be stripped/normalized (`" 0"` is rejected).
- Each entry carries exactly one of `dest_context` (opaque dest-side
  context) or `dest_destination` (a structured destination entity, e.g.
  an LXMF destination).
- Entries with `dest_destination` are forward-only: they require
  `directionality: source_to_dest`.
- Two or more entries can share the same `dest_context` for forward-only
  fan-in (multiple source contexts relaying into one dest context).
  Duplicate `dest_context` values are rejected at configuration
  validation when the route also creates reverse legs — a dest-side
  event from a shared context is ambiguous across source contexts. See
  the Routing and Delivery Specification §17.6 for the full
  directionality decision matrix.

Fan-in example — two source contexts delivering into one shared dest
context, each with its own `source_origin_label` so the relay prefix
distinguishes them. This shape is valid only when the route creates no
reverse legs (`source_to_dest`):

```yaml
routes:
  radio_fan_in:
    source_adapters:
      - radio
    dest_adapters:
      - main
    directionality: source_to_dest
    enabled: true
    context_map:
      "0":
        dest_context: "!room:example.com"
        source_origin_label: "LongFast"
      "1":
        dest_context: "!room:example.com"
        source_origin_label: "ShortFast"
```

An entry may instead target a structured destination — for example a
Matrix room relaying into a fixed LXMF destination:

```yaml
routes:
  matrix_to_lxmf_peer:
    source_adapters:
      - main
    dest_adapters:
      - lxmf-node
    directionality: source_to_dest
    enabled: true
    context_map:
      "!room:example.com":
        dest_destination:
          kind: lxmf_destination
          destination_hash: "e5f6a7b8c9d0e1f2a1b2c3d4e5f6a7b8"
          destination_name: "mobile-peer-1"
```

#### Per-entry origin labels

Each `context_map` entry is a structured table with exactly one of
`dest_context` / `dest_destination` plus optional origin labels. This
lets contexts bridged by the same route show different attribution text
in the relay prefix (for example, the channel name):

```yaml
routes:
  radio_matrix:
    source_adapters:
      - radio
    dest_adapters:
      - ops
    directionality: bidirectional
    enabled: true
    context_map:
      "0":
        dest_context: "!longfast:example.com"
        source_origin_label: "LongFast"
        dest_origin_label: "Matrix Ops"
      "1":
        dest_context: "!shortfast:example.com"
        source_origin_label: "ShortFast"
```

Here context `"0"` bridges to `!longfast:example.com` and tags both legs of
that mapping; context `"1"` bridges to `!shortfast:example.com` and tags
only its forward leg, leaving the reverse leg to inherit the
route-level `dest_origin_label` (or the adapter `origin_label`).
How labels resolve for each expanded leg, from most to least specific:

1. The per-entry `source_origin_label` (forward leg) or
   `dest_origin_label` (reverse leg), when set.
2. The route-level `source_origin_label` / `dest_origin_label`, when set.
3. The source adapter's `origin_label`.
4. Empty string (no label rendered).

An empty string (`""`) at the per-entry or route level suppresses the
fallback below it: the `{origin_label}` template variable renders empty
for that leg. Leaving a label unset (or omitting the key) falls through
to the next level.

Keep in mind:

- `origin_label` is human-readable attribution only. It is not a routing
  key, not a transport identity, and not delivery evidence. It never
  affects which route matches an event.
- Use separate routes when the `context_map` shape cannot express
  the targeting you need (for example, distinct fanout across multiple
  destinations). Per-entry labels do not change targeting — they only
  label the legs the map already expands.

#### Mixing one-way channels into a two-way bridge

Directionality is a property of a route, and a `context_map` entry cannot
opt out of the reverse legs its route creates. To keep one adapter pair
two-way while relaying a single channel one way, split the mappings into two
routes for the same pair: the bidirectional route holds the two-way
mappings, and a second `source_to_dest` route holds the one-way mapping:

```yaml
routes:
  matrix_meshcore:
    source_adapters: [matrix_1]
    dest_adapters: [meshcore_1]
    directionality: bidirectional
    context_map:
      "!room-one:example.com": { dest_context: "1" }
      "!room-two:example.com": { dest_context: "2" }
  matrix_meshcore_oneway:
    source_adapters: [matrix_1]
    dest_adapters: [meshcore_1]
    directionality: source_to_dest
    context_map:
      "!announce:example.com": { dest_context: "3" }
```

Matrix messages in `!announce:example.com` relay to channel `3`; channel `3`
matches no reverse leg and stays local. The mirrored shape (a
`dest_to_source` companion route) works the same way. Duplicating the same
mapping in both routes is rejected by the guided builder; in hand-written
YAML it creates duplicate delivery legs, so keep each mapping in exactly one
group. `medre config bridge --map-one-way` and `--map-reverse-only` write
this split automatically; see
[guided bridge configuration](guided-configuration.md#relay-some-channels-one-way-only)
for the flags and for the route-ID and pending-work notes that matter when
migrating an existing bridge.

#### Transient typing

Typing forwarding is opt-in because it discloses activity independently of
message content, including in encrypted rooms. Add `forward_typing: true` to a
route with concrete source and destination channels, or to a context map whose
entries each specify `dest_context`. Both adapters need native typing support;
the runtime rejects unsupported endpoints. Message event-kind filters do not
grant or deny activity; the explicit flag and static route allowlists do.

Set `typing_only: true` with `forward_typing: true` when the route carries only
transient activity and no content authority. A typing-only route never matches
canonical events and is the only form allowed to name the same adapter on both
sides for a room-to-room typing relay on one transport. When the source and
destination adapter sets overlap, its concrete source and destination channels
must differ; `context_map` is rejected.

```yaml
routes:
  conversation:
    source_adapters: [matrix]
    dest_adapters: [xmpp]
    source_channel: "!room:example.org"
    dest_channel: "room@conference.example.org"
    directionality: bidirectional
    forward_typing: true
```

The receiving platform shows the relay account as typing. Multiple actors
aggregate into that indicator; original users are not impersonated. Activity
expires after at most 30 seconds without another native observation, and is
neither stored nor replayed. Matrix uses finite native timeouts; XMPP uses
XEP-0085 transitions, which have no equivalent server-managed expiry. A long
uninterrupted composition or lost stop can therefore look different across
platforms. A clear on shutdown is best effort. See the
[transient typing contract](../spec/transient-typing.md) for bounds and semantics.

### `runtime.limits`

Controls concurrency and drain behaviour for the pipeline and replay engine. If absent, all limits use their defaults.

```yaml
runtime:
  limits:
    max_inflight_deliveries: 100 # max concurrent delivery coroutines (default: 100)
    max_inflight_replay_events: 100 # max concurrent replay event deliveries (default: 100)
    shutdown_drain_timeout_seconds: 10 # seconds to drain in-flight deliveries on shutdown (default: 10)
    delivery_acquire_timeout_seconds: 1.0 # seconds to wait for a delivery slot (default: 1.0)
```

| Field                              | Type  | Default | Description                                                                             |
| ---------------------------------- | ----- | ------- | --------------------------------------------------------------------------------------- |
| `max_inflight_deliveries`          | int   | `100`   | Maximum concurrent adapter `deliver()` calls. Capacity is acquired per delivery target. |
| `max_inflight_replay_events`       | int   | `100`   | Maximum concurrent replay event deliveries.                                             |
| `shutdown_drain_timeout_seconds`   | int   | `10`    | Seconds to wait for in-flight work to complete during shutdown.                         |
| `delivery_acquire_timeout_seconds` | float | `1.0`   | Seconds to wait for a delivery semaphore slot before rejecting.                         |

Capacity is acquired per target with a bounded worker pool. Direct/replay delivery
that cannot acquire capacity is rejected with
`error="delivery_capacity_exceeded"`. For **durably admitted live ingress**, that
rejection is an operational deferral: the ingress row returns to pending without
consuming its poison-work attempt budget and is retried later.

### `retry`

Controls the background RetryWorker that polls for due durable outbox work.

```yaml
retry:
  enabled: true
  interval_seconds: 10.0
  batch_size: 20
  max_attempts: 3
```

| Field              | Type  | Default | Description                                                         |
| ------------------ | ----- | ------- | ------------------------------------------------------------------- |
| `enabled`          | bool  | `false` | Whether the RetryWorker runs.                                       |
| `interval_seconds` | float | `10.0`  | Polling interval.                                                   |
| `batch_size`       | int   | `20`    | Max due outbox items claimed and processed per cycle.               |
| `max_attempts`     | int   | `3`     | Global max attempts before dead-lettering. Each route may override. |

Both the route retry and the global retry need to be enabled for automatic retry to occur.

#### Deadline Sweep (`retry.deadline_sweep`)

Optional policy for retiring outbox work whose effective delivery deadline
(the earlier of the event ceiling and the frozen plan deadline) has elapsed
before dispatch started. When enabled, the retry worker's poll cycle runs at
most one bounded sweep step per interval: storage retires only rows that are
provably unstarted — exactly `pending` or `retry_wait`, with no claim, lease,
or attempt reservation — and transitions them to `abandoned` with
`failure_kind="deadline_exceeded"`. The retirement records its refusal summary
in the outbox diagnostics side table, so retired work remains visible as
audit evidence. Claimed, in-progress, reserved, and superseded generations
are never retired by the sweep.

```yaml
retry:
  enabled: true
  deadline_sweep:
    enabled: true
    limit: 50
    interval_seconds: 60.0
```

| Field              | Type  | Default | Description                                                                                    |
| ------------------ | ----- | ------- | ---------------------------------------------------------------------------------------------- |
| `enabled`          | bool  | `false` | Whether the poll cycle runs the deadline sweep at all.                                         |
| `limit`            | int   | `50`    | Maximum rows retired per sweep step (1–500). Out-of-range values are rejected at load time.    |
| `interval_seconds` | float | `60.0`  | Positive cadence up to 86,400 seconds. Each step examines at most `max(25, limit)` candidates. |

The sweep is disabled by default: an omitted section leaves the poll cycle
unchanged. The runtime snapshot and run-session evidence expose process-local
`deadline_sweep_runs`, `deadline_sweep_errors`, and `deadline_retired` counters;
all remain zero when the sweep is disabled.

Before enabling at scale, measure the sweep's writer latency against a queue
that is large and mostly deadline-free: each step takes the storage write
lock for one bounded transaction, and a queue in which most candidates carry
no deadline makes every step examine the full candidate budget without
retiring anything. The candidate budget does not bound writer waiting time
or transaction latency; enablement depends on whether that recurring cost is
acceptable for the deployment's queue shape. A sweep failure is isolated: it is logged and
counted, and the next poll continues delivery unchanged.

#### Content Ceiling

New admissions default to a 24-hour content ceiling, including pending delivery
cutoff and bounded reply/reaction quoting. Omit the section (or use an empty or
null section) to accept the default. To choose another window, set
`content_ceiling.max_age_seconds` to a positive integer within the schema limit.
An age-only section now enables the ceiling.

To opt out for **future admissions**, use:

```yaml
content_ceiling:
  enabled: false
```

Or set `MEDRE_CONTENT_CEILING__ENABLED=false`. An explicit null window is valid
only with the ceiling disabled. Existing stored ceilings and delivery deadlines
are not removed or extended by configuration changes. A ceiling limits content
access and dispatch; it is not a promise of physical erasure after 24 hours.
The ceiling and delivery deadline sweeps remain separately opt-in.

#### Content Ceiling Sweep

Declare the sweep as a nested section, not as a dotted key:

```yaml
retry:
  ceiling_sweep:
    enabled: true
    limit: 50
    interval_seconds: 60
```

Then run MEDRE in live mode with SQLite storage to purge content behind
installed, elapsed ceilings. The sweep defaults to disabled and can run with
`retry.enabled: false`; unsupported backends cannot perform the purge.

- Set `limit` caps first-time enforcement per step, and
- `interval_seconds` controls how often the maintenance worker wakes.

Each step separately examines up to `max(25, limit)` prior enforcement
receipts for residual content and up to `max(25, limit)` pending candidates.
Residual re-purges do not consume the first-time enforcement budget; neither
budget bounds writer waiting time or transaction latency.

Run `medre config check` before deployment; `limit` must be a whole-number
YAML integer such as `50`, not `50.0`. See the
[storage contract](../spec/content-privacy-ceiling.md#4-enforcement-transition)
and [audit commands](content-ceiling-audit.md) for the observed ceiling
states, the disposable-copy rehearsal, the failure policy, and the measured
opt-in rollout profile.

## XDG Default Paths

When `MEDRE_HOME` is not set:

```text
Config:    $XDG_CONFIG_HOME/medre/    or  ~/.config/medre/
State:     $XDG_STATE_HOME/medre/     or  ~/.local/state/medre/
Data:      $XDG_DATA_HOME/medre/      or  ~/.local/share/medre/
Cache:     $XDG_CACHE_HOME/medre/     or  ~/.cache/medre/
```

Runtime paths derived from the resolved state directory (`{state}`):

| Path                                          | Description                                   |
| --------------------------------------------- | --------------------------------------------- |
| `{state}/medre.sqlite`                        | Single global storage backend                 |
| `{state}/logs/`                               | Reserved log directory; no automatic log file |
| `{state}/adapters/{adapter_id}/`              | Per-adapter state root                        |
| `{state}/adapters/{adapter_id}/matrix/store/` | Matrix E2EE crypto store                      |
| `{state}/adapters/{adapter_id}/meshtastic/`   | Meshtastic transport state                    |
| `{state}/adapters/{adapter_id}/meshcore/`     | MeshCore transport state                      |
| `{state}/adapters/{adapter_id}/lxmf/`         | LXMF transport state                          |

Core events, outbox state, and receipts share the global storage backend.
Adapter-private directories hold SDK-owned transport state, including native
crypto/profile stores when required by the SDK. They must not contain a second
MEDRE-owned events, outbox, or receipts database. See the storage-ownership
boundary in [storage](../spec/storage.md).

## MEDRE_HOME (Single-Directory Mode)

Setting `MEDRE_HOME` switches to single-directory mode — all paths resolve under one root:

```text
MEDRE_HOME=/data
Config:    /data/config.yaml
State:     /data/state/
Data:      /data/data/
Cache:     /data/cache/
```

Use this mode for Docker, Kubernetes, portable deployments, and development. The published container image, Compose file, and Helm chart all set `MEDRE_HOME=/data`, so container deployments mount state at `/data` (see the [Docker guide](docker.md)); on a host, any writable directory works, for example `MEDRE_HOME=/opt/medre`.

```bash
export MEDRE_HOME=/data
medre paths    # verify paths
medre run      # reads /data/config.yaml
```

## Path Placeholders

YAML config values for filesystem paths support placeholder expansion:

| Placeholder | Expands to       |
| ----------- | ---------------- |
| `{config}`  | Config directory |
| `{state}`   | State directory  |
| `{data}`    | Data directory   |
| `{cache}`   | Cache directory  |
| `{logs}`    | Log directory    |

Example:

```yaml
storage:
  path: "{state}/medre.sqlite"

adapters:
  lxmf:
    local:
      identity_path: "{state}/lxmf/identity"
```

Unrecognized placeholders cause a `MedrePathsError` at startup.

## Environment Variable Overrides

Environment variables always override YAML values. The original YAML config is never mutated — a new frozen config is returned with overrides applied.

Three categories:

1. **Core env vars** — global runtime behaviour (paths, logging, limits).
2. **Instance-scoped adapter overrides** — `MEDRE_ADAPTER__<TOKEN>__<FIELD>`.
3. **Instance-scoped route overrides** — `MEDRE_ROUTE__<TOKEN>__<FIELD>`.

### Core Environment Variables

| Variable                                         | Maps to                                   | Default                |
| ------------------------------------------------ | ----------------------------------------- | ---------------------- |
| `MEDRE_HOME`                                     | Single-directory root path                | _(not set)_            |
| `MEDRE_CONFIG`                                   | Config file path                          | _(not set)_            |
| `MEDRE_DB_PATH`                                  | `storage.path`                            | `{state}/medre.sqlite` |
| `MEDRE_LOG_LEVEL`                                | `logging.level`                           | `INFO`                 |
| `MEDRE_ATTACHMENTS__ENABLED`                     | `attachments.enabled`                     | `false`                |
| `MEDRE_ATTACHMENTS__MAX_ATTACHMENT_BYTES`        | `attachments.max_attachment_bytes`        | `10485760`             |
| `MEDRE_ATTACHMENTS__MAX_RETAINED_BYTES`          | `attachments.max_retained_bytes`          | `268435456`            |
| `MEDRE_ATTACHMENTS__MAX_CONCURRENT_TRANSFERS`    | `attachments.max_concurrent_transfers`    | `2`                    |
| `MEDRE_ATTACHMENTS__TRANSFER_TIMEOUT_SECONDS`    | `attachments.transfer_timeout_seconds`    | `60.0`                 |
| `MEDRE_RUNTIME_MAX_INFLIGHT_DELIVERIES`          | `limits.max_inflight_deliveries`          | _(YAML default)_       |
| `MEDRE_RUNTIME_MAX_INFLIGHT_REPLAY_EVENTS`       | `limits.max_inflight_replay_events`       | _(YAML default)_       |
| `MEDRE_RUNTIME_ADAPTER_START_TIMEOUT_SECONDS`    | `runtime.adapter_start_timeout_seconds`   | `60`                   |
| `MEDRE_RUNTIME_SHUTDOWN_DRAIN_TIMEOUT_SECONDS`   | `limits.shutdown_drain_timeout_seconds`   | _(YAML default)_       |
| `MEDRE_RUNTIME_DELIVERY_ACQUIRE_TIMEOUT_SECONDS` | `limits.delivery_acquire_timeout_seconds` | _(YAML default)_       |

### Retry Config via Env

```text
MEDRE_RETRY__ENABLED=true|false
MEDRE_RETRY__MAX_ATTEMPTS=5
MEDRE_RETRY__INTERVAL_SECONDS=10.0
MEDRE_RETRY__BATCH_SIZE=20
```

### Adapter Overrides

Format: `MEDRE_ADAPTER__<TOKEN>__<FIELD>=<value>`

- `<TOKEN>` is the uppercased, normalised `adapter_id` (non-alphanumeric → `_`, consecutive underscores collapsed).
- `<FIELD>` is a config dataclass field name (case-insensitive).
- If no adapter matches the token, MEDRE raises `ConfigValidationError` at startup.

#### Token Normalisation

| `adapter_id`     | Normalised token |
| ---------------- | ---------------- |
| `main`           | `MAIN`           |
| `matrix-primary` | `MATRIX_PRIMARY` |
| `radio.a`        | `RADIO_A`        |

Token collisions are detected at startup and raise `ConfigValidationError`.

#### Value Types

- **Boolean**: `1`, `true`, `yes` / `0`, `false`, `no` (case-insensitive).
- **Set** fields (e.g. `room_allowlist`): comma-separated values.
- All others: strings.

#### Per-Transport Field Reference

**Matrix** (`MatrixConfig`):

| Field             | Env var example                                                    |
| ----------------- | ------------------------------------------------------------------ |
| `enabled`         | `MEDRE_ADAPTER__MAIN__ENABLED=true`                                |
| `homeserver`      | `MEDRE_ADAPTER__MAIN__HOMESERVER=https://matrix.example.com`       |
| `user_id`         | `MEDRE_ADAPTER__MAIN__USER_ID=@bot:example.com`                    |
| `access_token`    | `MEDRE_ADAPTER__MAIN__ACCESS_TOKEN=<matrix-access-token>`          |
| `room_allowlist`  | `MEDRE_ADAPTER__MAIN__ROOM_ALLOWLIST=!room:example.com,!other:...` |
| `encryption_mode` | `MEDRE_ADAPTER__MAIN__ENCRYPTION_MODE=plaintext`                   |
| `sync_timeout_ms` | `MEDRE_ADAPTER__MAIN__SYNC_TIMEOUT_MS=30000`                       |

Matrix also accepts `MEDRE_ADAPTER__MAIN__INITIAL_SYNC_TIMEOUT_SECONDS=45`.
Keep `runtime.adapter_start_timeout_seconds` large enough for authentication,
room joins, and that wait together. Expiry of the initial-sync wait retains
native recovery and degraded health; expiry of the runtime deadline cancels
the adapter's entire startup attempt.

**Meshtastic** (`MeshtasticConfig`):

| Field             | Env var example                                   |
| ----------------- | ------------------------------------------------- |
| `enabled`         | `MEDRE_ADAPTER__RADIO__ENABLED=true`              |
| `connection_type` | `MEDRE_ADAPTER__RADIO__CONNECTION_TYPE=tcp`       |
| `host`            | `MEDRE_ADAPTER__RADIO__HOST=meshtastic.local`     |
| `port`            | `MEDRE_ADAPTER__RADIO__PORT=4403`                 |
| `serial_port`     | `MEDRE_ADAPTER__RADIO__SERIAL_PORT=/dev/ttyACM0`  |
| `outbound_mode`   | `MEDRE_ADAPTER__RADIO__OUTBOUND_MODE=listen_only` |
| `origin_label`    | `MEDRE_ADAPTER__RADIO__ORIGIN_LABEL=MyMesh`       |

**MeshCore** (`MeshCoreConfig`):

| Field             | Env var example                                 |
| ----------------- | ----------------------------------------------- |
| `enabled`         | `MEDRE_ADAPTER__RADIO__ENABLED=true`            |
| `connection_type` | `MEDRE_ADAPTER__RADIO__CONNECTION_TYPE=tcp`     |
| `host`            | `MEDRE_ADAPTER__RADIO__HOST=meshcore.local`     |
| `port`            | `MEDRE_ADAPTER__RADIO__PORT=4000`               |
| `identity`        | `MEDRE_ADAPTER__RADIO__IDENTITY=my-node`        |
| `pubkey`          | `MEDRE_ADAPTER__RADIO__PUBKEY=abcdef0123456789` |
| `origin_label`    | `MEDRE_ADAPTER__RADIO__ORIGIN_LABEL=MyMesh`     |

**LXMF** (`LxmfConfig`):

| Field             | Env var example                                             |
| ----------------- | ----------------------------------------------------------- |
| `enabled`         | `MEDRE_ADAPTER__LOCAL__ENABLED=true`                        |
| `connection_type` | `MEDRE_ADAPTER__LOCAL__CONNECTION_TYPE=reticulum`           |
| `display_name`    | `MEDRE_ADAPTER__LOCAL__DISPLAY_NAME=MEDRE`                  |
| `identity_path`   | `MEDRE_ADAPTER__LOCAL__IDENTITY_PATH={state}/lxmf/identity` |
| `origin_label`    | `MEDRE_ADAPTER__LOCAL__ORIGIN_LABEL=MyMesh`                 |

**XMPP, Chatmail, and SimpleX Chat:**

| Adapter             | Scalar override example                             |
| ------------------- | --------------------------------------------------- |
| XMPP                | `MEDRE_ADAPTER__CHAT__JID=bridge@example.org/medre` |
| XMPP password       | `MEDRE_ADAPTER__CHAT__PASSWORD=<private-password>`  |
| Chatmail            | `MEDRE_ADAPTER__MAIL__ACCOUNT_ID=1`                 |
| SimpleX Chat        | `MEDRE_ADAPTER__SX__USER_ID=1`                      |
| SimpleX profile key | `MEDRE_ADAPTER__SX__DATABASE_KEY=<private-key>`     |

Use YAML for tuple allowlists such as XMPP `rooms`/`peers` and Chatmail/SimpleX
`chats`. Profile-local IDs retain their native types: Chatmail YAML IDs are
integers; SimpleX conversation entries are strings.

Dict fields such as Meshtastic `channel_mapping` and MeshCore `node_config`, plus tuple fields such as Matrix `auto_join_rooms`, cannot be set via env vars — use YAML instead.

### Unsupported Transport Prefixes

These are **rejected at startup**:

| Rejected pattern     | Correct form                      |
| -------------------- | --------------------------------- |
| `MEDRE_MATRIX_*`     | `MEDRE_ADAPTER__<TOKEN>__<FIELD>` |
| `MEDRE_MESHTASTIC_*` | `MEDRE_ADAPTER__<TOKEN>__<FIELD>` |
| `MEDRE_MESHCORE_*`   | `MEDRE_ADAPTER__<TOKEN>__<FIELD>` |
| `MEDRE_LXMF_*`       | `MEDRE_ADAPTER__<TOKEN>__<FIELD>` |

Replacement example:

```bash
# Old (rejected):
export MEDRE_MATRIX_ACCESS_TOKEN="<matrix-access-token>"
# New:
export MEDRE_ADAPTER__MAIN__ACCESS_TOKEN="<matrix-access-token>"
```

### Env-First Adapter Creation

You can create entirely new adapters from environment variables when the token does not match any YAML adapter:

```bash
# Matrix adapter — created from env
MEDRE_ADAPTER__MATRIX_PRIMARY__TRANSPORT=matrix
MEDRE_ADAPTER__MATRIX_PRIMARY__HOMESERVER=https://matrix.example.com
MEDRE_ADAPTER__MATRIX_PRIMARY__USER_ID=@bot:example.com
MEDRE_ADAPTER__MATRIX_PRIMARY__ACCESS_TOKEN="<matrix-access-token>"

# Meshtastic adapter — created from env
MEDRE_ADAPTER__RADIO_A__TRANSPORT=meshtastic
MEDRE_ADAPTER__RADIO_A__CONNECTION_TYPE=serial
MEDRE_ADAPTER__RADIO_A__SERIAL_PORT=/dev/ttyACM0
```

`TRANSPORT` is required for env-created adapters. Accepted values are
the installed adapter names shown by `medre adapters`, including `matrix`,
`meshtastic`, `meshcore`, `lxmf`, `xmpp`, `chatmail`, and `simplexchat`. The
The adapter must be installed in the same environment. `TRANSPORT` and the optional
`ADAPTER_KIND` (`real` or `fake`) use canonical lowercase values and are
case-sensitive; mixed-case variants are rejected. The token is lowercased and
underscores are replaced with hyphens for the default `adapter_id` (for example,
`RADIO_A` → `radio-a`).

`ADAPTER_KIND` accepts `"real"` (default) or `"fake"` for env-created adapters.

An explicit `ADAPTER_ID` value must satisfy the [adapter identifier
rule](#adapter-identifiers) and is used verbatim — surrounding whitespace is
an error, not something MEDRE trims. `medre config check` applies
environment overrides, so a bad `ADAPTER_ID` (or any invalid env value)
fails the pre-flight gate with the same error the runtime would raise.

### Env-Driven Route Creation

Routes can also be created from env vars:

```bash
MEDRE_ROUTE__RADIO_TO_MATRIX__SOURCE_ADAPTERS=radio-a
MEDRE_ROUTE__RADIO_TO_MATRIX__DEST_ADAPTERS=matrix-fake
MEDRE_ROUTE__RADIO_TO_MATRIX__DIRECTIONALITY=source_to_dest
MEDRE_ROUTE__RADIO_TO_MATRIX__PRIORITY=100
MEDRE_ROUTE__RADIO_TO_MATRIX__OWNERSHIP=shared
MEDRE_ROUTE__RADIO_TO_MATRIX__ENABLED=true
```

Token is an arbitrary uppercase identifier. Route ID defaults to the lowercased, hyphenated token. `PRIORITY` and `OWNERSHIP` are supported for creation and override. Advanced route features (`policy`, `retry`, `context_map`) still require YAML.

### Full Env-Only Example

Minimal YAML + all adapters and routes from env:

```yaml
runtime:
  name: env-deployed

storage:
  backend: sqlite
  path: /var/medre/medre.db
```

```bash
# Matrix fake adapter
export MEDRE_ADAPTER__MATRIX_FAKE__TRANSPORT=matrix
export MEDRE_ADAPTER__MATRIX_FAKE__ADAPTER_KIND=fake
export MEDRE_ADAPTER__MATRIX_FAKE__HOMESERVER=https://matrix.example.test
export MEDRE_ADAPTER__MATRIX_FAKE__USER_ID=@bot:example.test
export MEDRE_ADAPTER__MATRIX_FAKE__ACCESS_TOKEN=fake-token

# Meshtastic fake adapter
export MEDRE_ADAPTER__RADIO_A__TRANSPORT=meshtastic
export MEDRE_ADAPTER__RADIO_A__ADAPTER_KIND=fake
export MEDRE_ADAPTER__RADIO_A__CONNECTION_TYPE=fake

# Route
export MEDRE_ROUTE__RADIO_TO_MATRIX__SOURCE_ADAPTERS=radio-a
export MEDRE_ROUTE__RADIO_TO_MATRIX__DEST_ADAPTERS=matrix-fake
export MEDRE_ROUTE__RADIO_TO_MATRIX__DIRECTIONALITY=source_to_dest
export MEDRE_ROUTE__RADIO_TO_MATRIX__ENABLED=true
```

## Secrets Management

### Principles

- Environment variables for secrets — not command-line arguments, not config files checked into version control, not hardcoded strings.
- Never commit credentials. Files containing tokens, private keys, or identity data belong in `.gitignore`.
- Store secret files outside the repo tree. If a secret lives as a file (e.g. LXMF identity), keep it in a path excluded by `.gitignore`.
- Never log tokens or private keys. Diagnostic output and error messages exclude raw credentials.

### Dumping environment-derived config safely

`MedreEnvConfig.to_dict()` (the typed environment-override model in
`medre.config.env`) returns **raw, unredacted values** by design — it is for
internal construction, not for display. Anything operator-facing that prints
environment-derived configuration must use
`EnvProvenance.redacted_items()` instead, which redacts secret values.

### Per-Transport Guidance

**Matrix:**

| Secret                   | Handling                                                                                                                                           |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| Access token             | Set via `MEDRE_ADAPTER__MAIN__ACCESS_TOKEN` env var or Matrix credential sidecar. Never logged. Never committed.                                   |
| E2EE/cross-signing store | Runtime state under `{state_dir}/adapters/{adapter_id}/matrix/store`. Contains private crypto/signing material; back up securely and never commit. |

The runtime derives device ID via `whoami()` and uses an internal store path. The crypto
store directory contains sensitive Olm/Megolm and cross-signing material — exclude it
from version control and include it in protected state backups.

**Token rotation procedure:**

1. Generate a new token from the Matrix client (Element → Settings → Help & About → Access Token).
2. Update the environment variable.
3. Restart MEDRE to pick up the new token.

**Using `medre adapter matrix auth login` for token acquisition:**

Interactive (preferred for operators — prompts for the password securely and
keeps it out of shell history):

```bash
medre adapter matrix auth login \
  --homeserver https://matrix.example.com \
  --user @bot:example.com
```

For browser-approved OAuth login or renewal of its saved session:

```bash
medre adapter matrix auth login --oauth \
  --user @bot:example.com --adapter-id main
```

Non-interactive via stdin (preferred for automation — read from a file or a
secret manager so the password never appears on the command line):

```bash
medre adapter matrix auth login \
  --homeserver https://matrix.example.com \
  --user @bot:example.com \
  --password-stdin < /run/secrets/matrix_password
```

The command keeps the token out of terminal output and saves credentials to
the Matrix sidecar JSON file. The runtime reads credentials from this sidecar
at startup. Accepted flags: `--homeserver`, `--user`, `--password`,
`--password-stdin`, `--oauth`, `--client-id`, `--adapter-id`, and
`--reset-cross-signing`. OAuth sessions renew automatically. Use
`medre adapter matrix auth logout` before changing login methods; this revokes
the saved session while preserving E2EE keys and signing identity.

For an encrypted adapter, add `--adapter-id <id>` where `<id>` is the Matrix
adapter key from configuration. MEDRE then prepares the exact runtime E2EE store
and verifies master → self-signing → current-device cross-signing before saving
credentials. The password is transient and is not persisted. Use
`--reset-cross-signing` only for explicit recovery after backing up Matrix state;
it may replace account cross-signing identity material and therefore requires a
fresh password or OAuth browser approval. Ordinary runtime startup never
performs that rotation.

`--password` reads the password from the command line. It is supported for
automation that cannot pipe stdin, but the value is visible in shell history,
process listings, and audit logs — prefer interactive login or
`--password-stdin` whenever the password can be supplied via a file or pipe.

**If a token is leaked** (pasted in chat, committed to git, appeared in logs):

1. Revoke the token immediately via the Matrix client or Synapse admin API.
2. Re-run `medre adapter matrix auth login` to obtain a fresh token.
3. Rotate the config file and delete any artifacts containing the old token.

**Bearer token in config files:** When using a YAML config file, the `access_token` field is plaintext. Treat the config file as a secret:

```bash
chmod 600 /path/to/config.yaml
```

Use a dedicated Matrix bot account for MEDRE — never a personal account. Test with a throwaway room before bridging to real rooms. `MatrixConfig.__repr__()` redacts tokens to a short 3-character preview (`syt_…`) to prevent accidental leakage in logs and debug output.

**Meshtastic / MeshCore:** No secrets required. Connection parameters are network addresses, not credentials. Channel pre-shared keys are managed at the firmware level.

**LXMF:**

| Secret        | Handling                                                                                                                                                  |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Identity file | 64-byte private key file. Restrictive permissions (`chmod 600`). Never committed. Never logged. Never copied between instances — each identity is unique. |

```bash
chmod 600 /path/to/identity.key
ls -la /path/to/identity.key
# Expected: -rw------- (600)
```

**XMPP, Chatmail, and SimpleX Chat:**

XMPP account passwords and encrypted SimpleX profile keys can use environment
overrides. Chatmail login QR payloads and SimpleX connection links use hidden
adapter prompts or stdin; never put them in command arguments or shared YAML.
Their profiles, account databases, ownership sidecars, and handoff journals are
private state. Stop native owners before maintenance and use
[stopped-state snapshots](stopped-state-snapshots.md) for coherent backups.

### Automatic Redaction

Any env var whose field name matches `TOKEN`, `SECRET`, `PASSWORD`, `KEY`, `AUTH`, or `CREDENTIAL` (case-insensitive) is redacted in provenance logs and diagnostic output (`***REDACTED***`). The raw values are still applied to the config.

MeshCore `node_config` rejects keys named `private_key`, `secret`, or `password` at validation time.

### Git Exclusion

```text
*.key
*.pem
*.token
identity*
nio-store/
crypto-store/
.env
.env.*
```

MEDRE's `.gitignore` excludes common patterns. Verify before adding identity or token files.

### Docker and Deployment Secrets

When deploying in containers:

- Inject secrets via environment variables, not build args or baked-in config files.
- Use Docker secrets, Kubernetes secrets, or equivalent orchestrator secret management.
- Never include secret material in container images or build layers.
- Mount LXMF identity files as read-only volumes from a secrets manager.

## CLI Commands

`medre inspect` is the primary read-only investigation command. The recommended sequence for daily operation: `medre config check` and `medre routes validate` (pre-flight), `medre run` (start), then `medre inspect event` and `medre inspect receipts` (investigate).

The `medre support bundle` command and the `medre evidence` command are distinct paths and must not be conflated:

- **`medre support bundle`** writes an offline, redacted ZIP built from config discovery, `config check`, the route plan, the adapter inventory, schemas, environment metadata, and a redacted config copy. It does **not** include live probes, storage contents, delivery evidence, runtime logs, adapter health refresh, or hardware/network checks. See [troubleshooting.md](troubleshooting.md) § "Support Bundles".
- **`medre evidence`** is a read-only, storage-backed evidence report for investigating event and replay-run receipts. Prefer `medre inspect event --evidence` for per-event evidence bundles.

```text
medre run [--config PATH]
    Start the MEDRE runtime.

medre config check [--config PATH]
    Load and validate config. Exits with code 2 on errors.

medre config use PATH
    Validate and remember an existing default bridge YAML path (not its contents).

medre config current
    Show the resolved effective config and its discovery source.

medre config unset
    Remove only the remembered selection; leave the bridge YAML untouched.

medre config sample
    Print a complete sample YAML config to stdout.

medre config bridge --output PATH [--config PATH] [--preview] [--json]
    Guide endpoint/context/direction selection and preview routes offline.
    Save a new private YAML file; never overwrite or start adapters.

medre config native --transport TYPE [--adapter-id ID --output PATH] [--config PATH]
    Collect provider-declared connection settings offline with hidden secret input.
    Providers with a native-setup form require --adapter-id and --output, then
    save a new private YAML file without contacting devices or accounts. For a
    form-less provider that declares a typed setup journey, print that
    provider-owned journey instead (informational_only; core never runs the
    commands and writes nothing).

medre config preview-message --route ID [--config PATH] [--repeat N] [--relation none|reply] [--json]
    Render a synthetic message through the real pure renderer (never sent).
    Offline renderer evidence only; starts no adapters and grants no send authority.

medre paths
    Print all resolved MEDRE paths.

medre version
    Print the MEDRE version and the installed core package source label.

medre --version
    Print the same version report as 'medre version' without a subcommand.

medre adapters
    List available adapter kinds and SDK dependency status, plus installed
    adapter packages with versions and source labels when any are installed.

medre adapters list
    Print the same inventory as 'medre adapters'; 'list' is an accepted
    action alias, including with --json.

medre init [--sources PATH]
    Create an adapter source catalog; preserve an existing valid catalog.
    Install no packages and retain uv's core source receipt.

medre adapters sources [--sources PATH]
    Print configurable adapter package sources.

medre sources show [--sources PATH] [--json]
    Distinguish configured requirements, saved tool requests and installed
    sources; each installed source renders as the shared compact provenance
    label, while --json keeps the structured direct-source record.

medre sources switch [core|ALIAS...] [--all] (--from index|git|local | --requirement REQUIREMENT) [--dry-run]
    Switch explicitly installed package sources through uv; preserve extras.
    Use --version, --git-url/--ref or --path/--editable with --from for one package.
    --requirement supplies an explicit named requirement instead of --from.

medre adapters install ALIAS... [--sources PATH] [--pin REF] [--dry-run]
    Install adapter packages in the owning uv tool environment.
    --pin requires one Git source and enforces its exact resolved commit.

medre adapters pin ALIAS [--to REF] [--sources PATH] [--dry-run]
    Reinstall the installed Git commit, or select an exact pin via --to.

medre adapters unpin ALIAS [--sources PATH] [--dry-run]
    Reinstall the preceding tracked revision of the same Git source.

medre adapters remove ALIAS... [--sources PATH] [--dry-run]
    Remove explicit adapter package requirements.

medre adapters reset [ALIAS...] [--dry-run]
    Return selected installed first-party adapters, or all by default, to main.
    Drop the integration extra, retain ordinary extras and unrelated requests.
    Without selections, list and skip pinned adapters. An explicit selection
    that includes a pinned adapter fails before resetting any package.

medre dev sync [ALIAS...] [--project PATH] [--editable ALIAS=PATH]
    Sync a standalone checkout's locked core and CI-pinned SDK-free providers.
    Read local .medre-dev.yaml preferences; use --sdk for constrained native
    dependencies, --sources for experiments, or --dry-run to print commands.

medre dev test [--project PATH] [--editable ALIAS=PATH] ALIAS -- PYTEST_ARGUMENTS
    Verify the installed editable provider, then run its own pytest suite
    with the core checkout interpreter from the adapter checkout directory.
    --evidence-dir PATH records that checkout's Git state before testing.

medre upgrade [ALIAS...] [--core-only | --adapters-only] [--sources PATH] [--sync-sources] [--dry-run]
    Update everything by default, core only, or selected installed adapters.
    --sync-sources deliberately applies the configured package sources.

medre update [ALIAS...] [--core-only | --adapters-only] [--sources PATH] [--sync-sources] [--dry-run]
    Alias of medre upgrade.

medre adapters upgrade [ALIAS...] [--sources PATH] [--sync-sources | --to REF] [--dry-run]
    Update installed adapters without requesting a core upgrade.
    medre adapters update is the same operation.
    --to moves one existing pin explicitly. Bulk updates retain exact pins.

medre diagnostics [--config PATH] [--refresh-health] [--format human|json|prometheus]
    Print a pre-flight diagnostics summary. Without --refresh-health, reports
    build-time state only. With --refresh-health, starts adapters, polls
    health, then stops. The human-readable summary is the default;
    --format json prints the full machine snapshot and --format prometheus
    the numeric exposition. Reuse the original configuration selection for
    follow-up commands. Build eligibility and startup readiness are distinct;
    empty outbox counts alone do not prove a storage refresh occurred.

medre readiness [--config PATH] [--json]
    Print the read-only offline readiness report: per compatibility-snapshot
    provider and per configured adapter, what is installed, whether the
    configuration is valid, and what offline preflight establishes. No
    runtime, network, or storage use; exits 0 whenever the report is
    produced. See [readiness](adapter-installation.md#offline-readiness-report).

medre probe {startup|readiness|liveness} [--status-file PATH] [--max-age SECONDS]
    Evaluate a runtime status heartbeat file for container health checks
    (read-only, stdlib-only; --status-file defaults to the
    MEDRE_STATUS_FILE environment variable; see --help for freshness and
    retained-health options). Exits 0 on pass, 1 on probe failure, 2 on
    usage errors.

medre routes validate [--config PATH]
    Validate route configuration (offline, no network I/O).

medre routes topology [--config PATH]
    Print route topology preview (offline, no network I/O).

medre routes list [--config PATH]
    List configured routes (offline, no network I/O).

medre routes explain --source-adapter ID --source-context CONTEXT [--config PATH] [--json]
    Explain source matching and configured policy checks without starting adapters.
    Use --event-kind KIND and --sender-id ID to examine event and identity filters.

medre routes plan [--config PATH]
    Show the expanded route plan (offline, no network I/O). See
    "Route Topology Preview with `medre routes plan`" above.

medre routes diagram [CONFIG.yaml] [--config PATH] [--format terminal|text|mermaid|json|dot|svg|png|pdf] [--view contexts|adapters] [--output PATH] [--ascii] [--full-context]
    Draw the configured graph in the terminal by default (offline, no network I/O).
    Export graph source, JSON, per-adapter text or optional local Graphviz images. Room and address
    identifiers are abbreviated unless --full-context is given. See
    [route visualization](route-visualization.md).

medre adapter chatmail {init,accounts,chats,join} [--adapter ID] [--config PATH]
    Provision a native account, accept invitations, or discover accepted chat IDs.
    Requires the installed Chatmail provider; profile commands contact native state.

medre adapter simplexchat {init,groups,contacts,join,create-group,accept-group,connect} [--adapter ID] [--config PATH]
    Prepare a dedicated profile and discover active conversations through the installed
    SimpleX provider. See the transport setup guide before opening native state.

medre smoke [--config PATH] [--json]             # Normal offline fake smoke
medre smoke --drill NAME [--config PATH] --json   # Failure drill
medre smoke --run-session [--scenario NAME] --json  # Full lifecycle
    Run fake bridge smoke test. Storage defaults to the config; use
    --storage-path PATH to persist evidence in SQLite without editing it.
    Alternatively configure storage.backend = "sqlite" in the YAML.
    Normal smoke supports --message TEXT, --source-adapter ID and
    --source-context CONTEXT. --drill and --run-session are mutually exclusive;
    only --run-session accepts --scenario and --snapshot-dir. Incompatible
    mode options are rejected before runtime startup.

medre inspect event --storage-path PATH
    Read-only event inspection. Supports --timeline, --evidence, --recovery flags.

medre inspect receipts --storage-path PATH
    Read-only receipt inspection. Filter with --event or --replay-run.

medre inspect native-ref --storage-path PATH
    Read-only native transport reference inspection.

medre inspect work-status --storage-path PATH
    Read-only per-adapter delivery work summary: outstanding obligations by
    category, oldest age with its origin, recorded uncertainty, and the exact
    next inspection. Optional --adapter and --json.

medre inspect content --storage-path PATH
medre inspect pressure --storage-path PATH
    Read-only pre-admission pressure aggregates: per-window counters of
    gate rejections, timeouts, and cursor-safe deferrals by adapter source.
    Optional --source and --limit filters.

medre inspect replay --storage-path PATH
    Read-only replay run inspection. Shows durable outbox admissions and receipt summaries, including named runs that have not produced a receipt yet.

medre inspect radio-attempt OUTBOX_ID ATTEMPT --storage-path PATH
    Read-only radio attempt inspection. Reports immutable fragment wire text,
    exact retained local handoffs and current parent outbox state without
    granting, retrying or recovering a native submission. Add
    --assess-continuation for a non-authorizing evidence assessment.

    All inspect subcommands require --storage-path for direct SQLite access.

medre inspect decisions --storage-path PATH --event EVENT_ID
    Read-only cancellation audit for one event: immutable decision records
    with the exact destination, observed attempt generation and status, and
    an unverified actor label. An unknown event exits not-found.

medre trace event --storage-path PATH [--json]
    Specialized chronological event timeline assembly. Prefer
    inspect event --timeline for per-event timelines.

medre trace replay --storage-path PATH [--json]
    Specialized chronological replay-run timeline assembly. Prefer
    inspect event --timeline for per-event timelines.

medre evidence --storage-path PATH [--event ID] [--replay-run ID] [--json]
    Read-only, storage-backed evidence report for event or replay-run
    receipt investigation. Prefer inspect event --evidence for per-event
    evidence bundles. This is distinct from medre support bundle.

medre replay --mode MODE --config PATH [--event ID] [--json]
    Execute a one-shot replay operation. Each invocation processes stored
    events once and exits — replay does not continuously tail the event log.
    Modes: strict, re_render, re_route, dry_run, best_effort.
    Requires --config. Duplicate-risky for best_effort.

medre recover --storage-path PATH [--event ID] [--since TS] [--limit N] [--cursor TOKEN] [--json]
    Specialized recovery classification. Without --event, scans for
    currently-unresolved deliveries (current lifecycle-authoritative receipt of each delivery
    lineage is failed/dead_lettered) in bounded, keyset-paginated pages.
    --since bounds the canonical event timestamp (inclusive; ISO-8601
    with an explicit UTC offset). Read-only; replay previewing belongs to
    `medre replay --mode dry_run`. Prefer inspect event --recovery for
    per-event runbook.

medre resolve --storage-path PATH --event ID --plan-id PLAN --target-adapter ADAPTER (--target-channel CHANNEL | --no-channel)
    Local-only cancellation of exactly one unstarted destination. Preview is
    read-only and non-authorizing. --apply additionally requires --yes,
    --decision-id, --actor-label and every observed identity/version value,
    and is refused unless the database is an owner-only regular file in an
    owner-only directory on POSIX. Never sends, replays, or clears uncertain
    native attempts.

medre storage status [--storage-path PATH]
    Storage management (read-only). Reports a catalog compatibility
    assessment: current, supported upgrade, unsupported, empty/new, or
    unavailable. Never writes application data or schema, migrates, or
    requests a checkpoint; SQLite may create or update WAL bookkeeping sidecars.

medre storage collect [--storage-path PATH] [--mode retain|relay-only] [--limit N] [--after EVENT] [--apply] [--yes]
    Storage management (opt-in content collection). Defaults to retain with
    a read-only preview; relay-only applying additionally requires --yes on
    stopped bridge storage. No scheduler.

medre storage retention status [--storage-path PATH]
    Storage management (read-only). Reports the retention policy's latest
    activation epoch, an honest worker-heartbeat freshness observation, the
    collected-event count, and the bounded retention preview — aggregate
    metadata only, with no message content or identifiers. Fails closed on
    unreadable storage.

medre storage retention activate [--storage-path PATH] [--yes]
    Storage management (policy activation). Opens a new relay-only
    activation epoch whose watermark is the current admission high-water;
    requires --yes and is safe against a live database. `medre storage
    collect --apply` remains the stopped-storage maintenance path.

medre storage ceiling audit [--storage-path PATH] [--limit N] [--event EVENT_ID | --after-event EVENT_ID] [--as-of UTC_TIMESTAMP]
    Storage management (read-only). Reports what the hard content-privacy
    ceiling enforcement would remove, per census store, for content whose
    ceiling has elapsed, and flags residual writes that landed after a
    prior sweep (the documented late-write case). The audit reports observed
    residual rows at query time, not a forecast of what a future sweep will
    remove (shared blob ownership can change). Its JSON output contains only
    content-free identifiers, counters, and store labels; the read-only SQL
    may inspect stored content values to count residuals. Follow the
    returned page cursor with --after-event and reuse --as-of across pages.
    See content-ceiling-audit.md.

medre storage ceiling verify [--storage-path PATH] [--limit N] [--event EVENT_ID | --after-event EVENT_ID]
    Storage management (read-only). Re-runs the ceiling residual battery
    over the enforcement receipts and reports pass/fail per receipt with
    the receipt's recorded counters — proof limited to those receipts checked
    against the current logical store. It does not cover unchecked receipts
    or elapsed events lacking a receipt; follow receipts_next_after_event
    with --after-event until receipts_has_more is false and require each
    page to pass. Exits 1 when the current page fails. See
    content-ceiling-audit.md.

medre storage backup [--storage-path PATH] DESTINATION
    Storage management. Creates a verified SQLite backup of the core
    database at DESTINATION and prints the written path. The copy runs
    through SQLite's backup API, includes committed WAL content, passes
    integrity checks before publication, and never overwrites an existing
    destination file. It is a database-consistent backup, not a
    stopped-installation snapshot: native identities, credentials, and
    transport stores need the stopped-state snapshot workflow.

medre storage sweep-telemetry [--storage-path PATH] --yes
    Storage management. Removes pressure windows and terminal-generation
    route retry bounds older than the documented 30-day retention window,
    in transactions that serialize with any running writer (safe online).
    Prints a content-free JSON report with per-table removal counts.
    Delivery evidence is never a sweep target.

medre storage reset [--storage-path PATH]
    Storage management (destructive). Deletes the database with its
    WAL/SHM sidecars; requires --stopped and --yes, refuses while another
    writer holds the database's write lock, and refuses a SQLite file
    without a MEDRE schema stamp. Accepts --backup to write a verified
    SQLite backup of the core database (.bak-<timestamp>.db) before
    deleting; if a sidecar cannot be deleted after the database is gone,
    the command reports the partial outcome and the recovery copy.

medre adapter matrix auth login [--adapter-id ID] [--reset-cross-signing]
    Matrix credential and E2EE identity setup (no runtime). Authenticates with
    the homeserver using a password or --oauth browser approval,
    optionally prepares/verifies the selected adapter's
    cross-signing store, and saves credentials to a sidecar JSON file; it never
    prints the access token or password. Identity reset is explicit and
    authenticated through a password or OAuth browser approval.

medre adapter matrix auth status
    Matrix credential management (no runtime). Shows credential file
    status without printing secrets.

medre adapter matrix auth logout
    Matrix credential management (no runtime). Revokes the saved session and
    removes its credential sidecar after successful revocation. Retains E2EE
    keys and cross-signing identity state.

medre adapter matrix auth restore-signing --adapter-id ID --from PATH
    Validate and import an existing account-signing backup without rotating
    server identity keys. Stop bridges using this adapter before importing.

medre support bundle [--config PATH] [--output PATH]
    Write an offline, redacted support bundle ZIP. Built from config
    discovery, config check, route plan, adapter inventory, schemas,
    environment metadata, and a redacted config copy. Does NOT include
    live probes, storage contents, delivery evidence, runtime logs,
    adapter health refresh, or hardware/network checks. See
    troubleshooting.md § "Support Bundles".
```

See [runtime health probes](diagnostics-and-evidence.md#medre-probe-health-checks-on-the-status-file) for probe modes and verdicts.

## Environment Variable `.env` Files

MEDRE reads process environment variables, not `.env` files directly. Docker
Compose can supply variables through a local `env_file` or `environment`
override; Compose's own `.env` project file is for Compose interpolation and
is not automatically injected into the container. Use the supported
`MEDRE_ADAPTER__<TOKEN>__<FIELD>` overrides and keep credentials private.
For the committed Compose deployment, see the [Docker guide](docker.md).

## Docker Deployment

The [Docker guide](docker.md) is the authoritative procedure for the current
image, Compose configuration, UID/GID, persistent `/data` volume, serial and
Bluetooth devices, and read-only root filesystem. Podman and Kubernetes
deployments are not qualified by the committed Docker workflow. In another
container runtime, preserve the same ownership, secret-handling and persistence
boundaries; verify that runtime separately.

The Matrix E2EE store is derived under the resolved state directory
(`{state}/adapters/{adapter_id}/matrix/store`). Persist it together with the
rest of the MEDRE state and native transport profiles.

## Library Usage vs Runtime Usage

### Library (No Config File Needed)

```python
from medre.adapters.matrix.adapter import MatrixAdapter
from medre.config.adapters.matrix import MatrixConfig

config = MatrixConfig(
    adapter_id="my-bot",
    homeserver="https://matrix.example.com",
    user_id="@bot:example.com",
    access_token="<matrix-access-token>",
    room_allowlist={"!room:example.com"},
)
adapter = MatrixAdapter(config)
```

### Runtime (Config File Driven)

Prepare your adapter settings and route with [Getting Started](getting-started.md).
Check the saved configuration before starting the bridge.

```bash
medre config check --config bridge.yaml
medre routes plan --config bridge.yaml
medre run --config bridge.yaml
```

For explicit package changes and source overrides, see
[package management](package-management.md).

## Configuration Examples

### Single Matrix Adapter (Plaintext)

```yaml
runtime:
  name: matrix-bridge
  shutdown_timeout_seconds: 10

logging:
  level: INFO
  format: text

storage:
  backend: sqlite

adapters:
  matrix:
    bot:
      enabled: true
      homeserver: "https://matrix.example.com"
      user_id: "@bot:example.com"
      access_token: "<matrix-access-token>"
      room_allowlist:
        - "!room:example.com"
      encryption_mode: plaintext
```

### Single Matrix Adapter (E2EE)

```yaml
runtime:
  name: matrix-e2ee
  shutdown_timeout_seconds: 10

logging:
  level: INFO
  format: text

storage:
  backend: sqlite

adapters:
  matrix:
    securebot:
      enabled: true
      homeserver: "https://matrix.example.com"
      user_id: "@securebot:example.com"
      access_token: "<matrix-access-token>"
      room_allowlist:
        - "!secretroom:example.com"
      encryption_mode: e2ee_required
```

`encryption_mode` defaults to `e2ee_required`, and the Matrix adapter distribution declares `mindroom-nio[e2e]` as a dependency. The crypto store is created automatically at `{state}/adapters/securebot/matrix/store/`. Device ID is discovered via the Matrix `whoami()` endpoint on first connect — do not configure it manually.

### Two Meshtastic Radios (LongFast + ShortTurbo)

```yaml
runtime:
  name: dual-radio
  shutdown_timeout_seconds: 15

logging:
  level: INFO
  format: json

storage:
  backend: sqlite

adapters:
  meshtastic:
    longfast:
      enabled: true
      connection_type: serial
      serial_port: /dev/ttyACM0
      origin_label: LongFast Net
      default_channel: 0
      channel_mapping:
        "0": general
        "1": alerts

    shortturbo:
      enabled: true
      connection_type: tcp
      host: meshtastic-turbo.local
      port: 4403
      origin_label: ShortTurbo Net
      default_channel: 0
      channel_mapping:
        "0": fast
```

Each radio is a separate adapter with its own connection. Startup order: `meshtastic.longfast`, then `meshtastic.shortturbo` (sorted by adapter_id).

### Mixed Runtime (Matrix + Meshtastic)

```yaml
runtime:
  name: mixed-bridge
  shutdown_timeout_seconds: 15

logging:
  level: INFO
  format: json

storage:
  backend: sqlite

adapters:
  matrix:
    bridge:
      enabled: true
      homeserver: "https://matrix.example.com"
      user_id: "@bridge:example.com"
      access_token: "<matrix-access-token>"
      room_allowlist:
        - "!bridge-room:example.com"
      encryption_mode: plaintext

  meshtastic:
    radio:
      enabled: true
      connection_type: serial
      serial_port: /dev/ttyACM0
      origin_label: LocalMesh
      default_channel: 0
      channel_mapping:
        "0": general
```

Startup order: `matrix.bridge` first (alphabetical by transport), then `meshtastic.radio`.
