# Security and Privacy

Security model, credential handling, no-secret-leakage guarantees, and privacy
boundaries.

See also: [identity-addressing.md](identity-addressing.md),
[metadata.md](metadata.md), [configuration.md](configuration.md).

---

## 1. Credential Handling

### 1.1 Where Credentials Live

Credentials are adapter-internal configuration, never event data. They live in:

- **YAML config files** (e.g., `access_token` in the Matrix adapter section).
- **Environment variables** via `MEDRE_ADAPTER__<TOKEN>__<FIELD>` overrides.
- **Credential sidecar files** (Matrix credential sidecar managed by
  `medre.config.adapters.matrix_credentials`).

### 1.2 Credential Sidecar

The Matrix credential sidecar (`medre.config.adapters.matrix_credentials`)
provides:

- `get_credentials_path()` -> Path
- `load_credentials_json(path=None)` -> dict | None
- `write_credentials_json(data, path=None)` -> Path

The adapter's auth module delegates credential persistence to this config-layer
module for testability.

### 1.3 Where Credentials Must NOT Appear

Credentials MUST NOT appear in:

- `CanonicalEvent` fields or metadata
- Delivery receipts
- Diagnostic snapshots
- Log output
- Envelopes embedded in outbound native payloads
- The canonical event log
- Replay output

### 1.4 Log Sanitization

All log output passes through sanitization that redacts known secret patterns.
The canonical sanitization implementation lives in
`medre.core.observability.sanitization`. It defines secret key patterns that
are shared across logging, diagnostics, and error rendering.

## 2. No-Secret-Leakage Guarantees

### 2.1 Event Model

The `CanonicalEvent` model has no field for credentials, tokens, or private
keys. The `metadata` namespaces (`transport`, `routing`, `radio`, `telemetry`,
`native`, `custom`) do not carry secrets.

### 2.2 Diagnostics

The `diagnostics()` method on adapters and the `Diagnostician` in core use
the shared sanitization module. Sensitive fields are redacted before the
diagnostic snapshot leaves the adapter boundary.

### 2.3 Error Rendering

`sanitize_error` (from `medre.core.observability.sanitization`) is used by
routing stats and other error surfaces to strip credentials from error strings
before they enter logs or diagnostic output.

### 2.4 Receipts

`DeliveryReceipt` records contain `error` and `adapter_message_id` fields.
These are adapter-reported values. Adapter implementations MUST ensure that
error messages and message IDs do not contain credentials.

### 2.5 Durable Attachment Content

When `attachments.enabled` is `true` (see
[configuration.md §2.6](configuration.md#26-attachmentconfig)), retained
attachment bytes are stored **plaintext at rest** in the `attachment_blobs`
table, exactly like message payloads: storage is append-friendly local
SQLite and is not encrypted at rest. Operators who require confidentiality
at rest MUST protect the database file like any other plaintext payload
store.

- `content_ref` (`sha256:<64 lowercase hex>`) is a **local integrity
  digest** computed from the stored bytes. It is not a pointer to any
  remote resource, carries no transport provenance, and reveals nothing
  beyond the fact that some retained bytes hash to that value.
- Upload encryption keys and IVs for Matrix encrypted-media uploads are
  transient inside the adapter that created them. They MUST NEVER enter
  canonical events, receipts, outbox state, logs, diagnostics, or envelopes
  (see [matrix-event-shape.md §4](matrix-event-shape.md#4-media-descriptors)).
- Downloads use the **authenticated media endpoint of the configured
  homeserver only**. The access token travels in the `Authorization`
  header — never in the URL — and **redirects are never followed**: a 3xx
  answer from the media endpoint is a permanent input problem, not a
  redirect to follow. MEDRE never requests media from a server other than
  the configured homeserver.

## 3. Privacy Boundaries

### 3.1 What Never Goes Into Canonical Metadata

1. **Private keys.** No Ed25519 private keys, no X25519 private keys, no
   Matrix access tokens, no Meshtastic channel PSKs.
2. **Connection credentials.** Homeserver URLs with embedded tokens, serial
   port paths, BLE device addresses.
3. **Transport-internal routing state.** Meshtastic hop limits, MeshCore flood
   parameters, Reticulum link states.
4. **Raw network addresses.** IP addresses, serial port identifiers, BLE MAC
   addresses.
5. **Cross-transport display names.** If an event originates on Meshtastic, the
   canonical event carries the Meshtastic node number. It does not carry a
   display name looked up from a Matrix user directory.

### 3.2 Why These Boundaries Exist

- **Private keys in events** would leak them to storage, replay logs, and any
  consumer that reads events. Storage is append-only and not encrypted at rest.
- **Credentials in events** would expose them to any code that processes events,
  including plugins and replay consumers.
- **Routing state in events** would couple the event model to transport
  internals, breaking the adapter boundary.
- **Cross-transport display names** would require real-time lookup at event
  creation time, which is not possible when the source adapter is offline.

### 3.3 What Envelopes May Expose

Outbound envelopes (MEDRE metadata in native payloads) MAY contain:

- `schema_version`, `event_id`, `source_adapter`, `parent_event_id`
- `relation_type`, `target_native_ref`, `trace_id`

Envelopes MUST NOT contain:

- Private keys or credentials
- Internal routing state
- Configuration details
- User PII beyond what the transport already exposes

### 3.4 What the Transport Already Exposes

Each transport exposes sender identity natively. This is not under MEDRE's
control:

- Matrix exposes MXIDs to all room members.
- Meshtastic exposes node numbers to all listeners on the channel.
- MeshCore exposes public keys to all recipients.
- LXMF exposes source hashes to recipients and propagation nodes.

MEDRE does not add to this exposure. It records what the transport already
makes visible.

### 3.5 Message Content at the Relay Boundary

MEDRE terminates each supported transport's protection at its adapter boundary
so the relay can render and forward plaintext content. Encryption in a source
network does not make core SQLite message payloads encrypted at rest. The
SQLite backend retains canonical event bodies and can retain attachment bytes
supplied through durable ingress. The normal attachment relay supplies those
bytes only when `attachments.enabled` is `true`; disabling it does not remove
bytes already stored. Relations can also carry fallback quotes or
`original_text` metadata. Native adapter
stores, logs, exports and backups have their own persistence boundaries.

Reply correlation and reply quoting have different data needs. Native message
references identify a reply target without its body. The relation enricher can
also read a retained target event to supply fallback quote text where a
transport cannot represent the relation natively. If that content is absent,
renderers can degrade to a target identifier or other available fallback; a
metadata-only representation cannot reconstruct the original quote.

Core does not provide a content-free retention mode or encrypted SQLite
backend. Removing only canonical payload bodies would not remove retained
quotes, attachments or transport-owned copies. Protect the complete state and
any backup as private content. These facts describe the storage contract, not
a requirement to archive disposable test installations.

## 4. Adapter Isolation

### 4.1 No Cross-Adapter Access

Adapters do not get direct access to other adapters. All communication goes
through the event pipeline. An adapter cannot read another adapter's
configuration, credentials, or connection state.

### 4.2 Scoped Context

Each adapter receives an `AdapterContext` with controlled access to runtime
services:

- `publish_inbound()`: publish events into the pipeline
- `logger`: adapter-scoped logger
- `clock`: deterministic clock hook

Adapters do not receive the storage backend, other adapter references, or the
event bus directly.

## 5. Plugin Security Boundaries

The plugin surface is deliberately minimal scaffolding
(`src/medre/plugins/__init__.py`): a `Plugin` protocol, a
`PluginCapability` declaration vocabulary, a `PluginBoundaryError`, and the
`validate_plugin_payload` validator that rejects any plugin output which is
not a `CanonicalEvent`. Plugins observe and emit canonical events only; they
do not emit transport-native payloads.

The following boundary machinery does **not** exist yet and MUST NOT be
assumed by plugin authors or operators:

- No plugin loader or discovery mechanism.
- No runtime capability-grant enforcement beyond the declaration vocabulary.
- No route-permission enforcement for plugin-emitted events.
- No per-plugin rate limits.
- No plugin-specific audit logging.

Until that machinery exists, plugin integration is a protocol contract for
future components, not an executed security boundary.

## 6. Encryption Model

### 6.1 Matrix E2EE

Matrix encryption is controlled by `encryption_mode: "e2ee_required" |
"plaintext" | "e2ee_optional"` (default `"e2ee_required"`), optionally
narrowed by `require_encrypted_rooms` (default `false`). The two settings are
independent admission/delivery gates:

- `encryption_mode` selects the crypto posture of the session. When omitted,
  the `"e2ee_required"` default starts on the encrypted path and fails startup
  closed when the crypto backend or its store is unavailable. `"plaintext"` is
  an explicit opt-out for deployments operating only in unencrypted rooms and
  MUST NOT decrypt encrypted-room content.
- `require_encrypted_rooms: true` additionally admits and delivers only in
  rooms established as encrypted. Outbound sends targeted at rooms that are
  unknown or known-plaintext are rejected before any SDK send call is made,
  so no plaintext payload leaves MEDRE through this adapter. When room
  encryption state cannot be established, the send is rejected rather than
  silently weakening the policy. `require_encrypted_rooms: true` combined
  with `encryption_mode: "plaintext"` is rejected at config validation.
- With `require_encrypted_rooms: false` (default), behavior follows
  `encryption_mode` alone; unencrypted rooms remain operable in every mode and
  no room-encryption gate is applied.

When set to a non-plaintext mode, MEDRE uses `mindroom-nio`'s persisted
cross-signing identity to authenticate MEDRE's own current device. Authenticated
login may bootstrap that identity; ordinary runtime startup can verify it and
repair a missing current-device self-signature when the persisted master and
self-signing keys match the homeserver. Runtime startup never supplies a
password and never rotates master/self-signing identity material. A mismatch or
lost local identity requires explicit operator recovery with fresh password
authentication.

Own-device cross-signing and peer-device trust are separate concerns. Matrix's
`verification_policy` defaults to `permissive`: encrypted sends use nio's native
Megolm encryption and key sharing without an additional MEDRE peer-trust scan,
trust-gap warnings, or warning counters. The opt-in `strict` policy requires
complete membership and device-key views and affirmative local
nio verification for every recipient device, including the bot account's sibling
devices. Missing or unreadable trust refuses the send with a retryable error;
strict also retains nio's `ignore_unverified_devices=False` fence during send
preparation. Plaintext sends and typing are outside this policy.

Cross-signing MEDRE's own device or verifying peers in another client does not
establish trust in MEDRE's local nio store. MEDRE MUST NOT auto-verify peers or
fall back to plaintext to bypass strict policy. An operator peer-verification
workflow is not provided; use permissive mode when local trust cannot be
established. Docker encrypted-room qualification covers local trust and restart
persistence, not federation or automatic cross-signing trust.

The Matrix E2EE store includes private Olm/Megolm and cross-signing material. It
MUST be protected and backed up like private key material. Diagnostics expose
only booleans/status categories about cross-signing state and MUST NOT expose
keys, signatures, sidecar contents, access tokens, passwords, or crypto objects.

### 6.2 MeshCore

E2EE is at the radio level. MEDRE does not manage MeshCore keys.

### 6.3 LXMF

Reticulum provides link-layer encryption. MEDRE does not manage Reticulum
identity keys beyond loading them for the owned session.

### 6.4 Meshtastic

Encryption is optional per-packet. MEDRE does not manage Meshtastic channel
keys.

## 7. Never-Embed List

Regardless of embedding mode, the following are never embedded in outbound
messages on any platform:

- Channel keys, private keys, or access tokens
- Raw encrypted blobs or raw packets
- Raw native protocol data
- Identity private keys or signing keys
- Full raw native archive data
