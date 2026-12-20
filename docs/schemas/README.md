# JSON Schemas

Machine-readable JSON Schema definitions for MEDRE data structures and stable
adapter-owned serialization contracts. Core schemas mirror source models; adapter
contract schemas mirror their projection helpers and normative specifications.

Source distributions include this directory, including test examples. Wheels
include the manifest and frozen normative schema definitions under
`medre/_schemas`, byte-for-byte, plus the current adapter, routing, and
runtime configuration schemas under `medre/_schemas/current/`; examples are
deliberately excluded. The byte-for-byte guarantee is scoped to the frozen
definitions listed in the manifest. Installed consumers can read every
packaged schema with
`importlib.resources.files("medre").joinpath("_schemas")` without a Git
checkout.

## Schema Files

| Schema                                           | Source Type                                                            | Description                                                                                                                   |
| ------------------------------------------------ | ---------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `readiness-report.schema.json`                   | `medre readiness --json`                                               | Versioned offline adapter/configuration facts and explicit absence of runtime or recipient observations                       |
| `canonical-event.schema.json`                    | `CanonicalEvent` (`src/medre/core/events/canonical.py`)                | Core event record flowing through the pipeline                                                                                |
| `content-availability-decision.schema.json`      | `preview_content_access` (`src/medre/core/storage/content_availability.py`) | Preview decision of the content availability authority policy                                                          |
| `content-collection-batch.schema.json`           | `medre storage collect`                                                | Batch report over per-event bounded collection results                                                                        |
| `content-collection-state.schema.json`           | Runtime diagnostic snapshot workers                                    | Closed aggregate worker blocks from the diagnostic snapshot producers                                                          |
| `content-dependency-preview.schema.json`         | `medre inspect content --event`                                        | Read-only advisory preview of one event's retained content dependencies                                                       |
| `content-inventory.schema.json`                  | `SQLiteStorage.inspect_content_inventory`                              | Read-only logical bytes and consumers without message values                                                                  |
| `content-retention-preview.schema.json`          | `SQLiteStorage.preview_content_retention`                              | Bounded aggregate preview with outcome counts and one optional (created_at, event_id) continuation; the CLI omits that cursor |
| `content-retention-status.schema.json`           | `medre storage retention status`                                       | Read-only, content-free retention policy status with heartbeat observation and preview rollup                                 |
| `content-retention-activation.schema.json`       | `medre storage retention activate`                                     | Content-free result of opening a new operator activation epoch                                                                |
| `storage-column-classification.schema.json`      | Declared registry (`src/medre/core/storage/classification.py`)         | Versioned export of the column-level ownership classes over persistent storage tables and columns                             |
| `event-content-collection.schema.json`           | `SQLiteStorage.collect_event_content`                                  | Bounded per-event content collection report                                                                                   |
| `event-content-release-assessment.schema.json`   | `SQLiteStorage.assess_event_content_release`                           | Metadata-only, non-authorizing per-event release assessment                                                                   |
| `canonical-event.schema.yaml`                    | YAML mirror of `canonical-event.schema.json`                           | Same validation structure as canonical JSON (some explanatory descriptions differ); not an instance document                  |
| `styled-text.schema.json`                        | `StyledText` / `TextSpan`                                              | Optional semantic presentation over canonical plain text                                                                      |
| `attachment.schema.json`                         | `AttachmentDescriptor`                                                 | Retained/unavailable descriptors and retention-pending input                                                                  |
| `delivery-receipt.schema.json`                   | `DeliveryReceipt` (`src/medre/core/events/canonical.py`)               | Append-only delivery status record                                                                                            |
| `delivery-observation.schema.json`               | `DeliveryObservation` (`src/medre/core/events/canonical.py`)           | Append-only post-handoff transport evidence                                                                                   |
| `delivery-result.schema.json`                    | `AdapterHandoffResult` (`src/medre/core/contracts/delivery.py`)        | Successful synchronous adapter hand-off fact                                                                                  |
| `radio-text-plan.schema.json`                    | `RadioTextPlan` (`src/medre/core/rendering/radio_text.py`)             | Immutable multipart radio text wire plan                                                                                      |
| `radio-local-handoff.schema.json`                | `RadioLocalHandoff` (`src/medre/core/storage/radio_handoff.py`)        | Synchronous radio local handoff reference scoped to one packet                                                                |
| `radio-attempt-metadata.schema.json`             | `RadioAttemptMetadata` (`src/medre/core/storage/radio.py`)             | Radio attempt metadata without wire content                                                                                   |
| `radio-attempt-progress.schema.json`             | `StoredRadioAttempt` (`src/medre/core/storage/radio.py`)               | Attempt-bound radio handoff progress retained per outbox attempt                                                              |
| `radio-attempt-inspection.schema.json`           | Dict shape (`medre.core.recovery.radio_assessment`)                    | Read-only exact radio attempt inspection with continuation assessment                                                         |
| `bridge-context.schema.json`                     | Dict shape (`medre.core.rendering.bridge_context`)                     | Cross-platform relay context claims retained on canonical events                                                              |
| `lifecycle-drill-report.schema.json`             | Dict shape (`medre.runtime.drill.run_drill`)                           | Synthetic configuration/startup drill assignment and coverage evidence                                                        |
| `drill-step.schema.json`                         | Dict shape (`medre.runtime.drill`)                                     | Single ordered evidence step within a lifecycle drill report                                                                  |
| `runtime-snapshot.schema.json`                   | `RuntimeSnapshot` (`src/medre/core/supervision/diagnostics.py`)        | Point-in-time runtime state snapshot                                                                                          |
| `runtime-status.schema.json`                     | Dict shape (`medre.runtime.status_file`)                              | Passive, content-free runtime heartbeat (additive; not a frozen schema)                                                       |
| `diagnostics.schema.json`                        | Dict shape (`capture_runtime_snapshot().to_dict()`)                    | Diagnostics collector output                                                                                                  |
| `evidence-bundle.schema.json`                    | Dict shape                                                             | `medre evidence` bundle structure                                                                                             |
| `native-qualification.schema.json`               | Dict shape (`scripts/ci/native_qualification.py`)                      | Content-free, revision-bound CI proof for MeshCore and LXMF core replay; not a runtime API                                    |
| `adapter-config.schema.json`                     | Per-transport configs                                                  | Adapter configuration shapes                                                                                                  |
| `routing-config.schema.json`                     | `RouteConfig`, `BridgePolicy`                                          | Route matching configuration shapes                                                                                           |
| `runtime-config.schema.json`                     | `RuntimeConfig` (`src/medre/config/model.py`)                          | Shared runtime configuration across runtime, logging, storage, retry, limits, adapters, and routes                            |
| `dev-environment.schema.json`                    | `DevEnvironment` (`src/medre/dev_environment.py`)                      | Checkout `.medre-dev.yaml` preferences for adapter selection and SDK extras                                                   |
| `package-sources.schema.json`                    | Deployment source catalog                                              | Adapter distribution aliases and source overrides                                                                             |
| `native-bridge-context-expectations.schema.json` | Dict shape (native campaign report)                                    | Optional bridge-context destination expectations in native campaign reports                                                   |
| `stopped-state-inventory.schema.json`            | Dict shape (`medre.maintenance.stopped_inventory`)                     | Operator-declared stopped installation inventory for capture/verify/restore                                                   |
| `stopped-state-snapshot.schema.json`             | Dict shape (`medre.maintenance.stopped_snapshot`)                      | Captured stopped-state snapshot manifest checked during verify and restore                                                    |
| `operator-decision-inspection.schema.json`       | `medre inspect decisions`                                              | Versioned, read-only decision audit with unauthenticated actor provenance                                                     |
| `inbound-pressure.schema.json`                   | `medre inspect pressure`                                               | Read-only pre-admission pressure aggregates over the closed six-outcome vocabulary; counters only, never payloads             |
| `work-status.schema.json`                        | `medre inspect work-status`                                            | Read-only per-adapter work summary over the closed work-status category vocabulary; metadata only, never a liveness or recipient-delivery claim |
| `recovery-action.schema.json`                    | `RecoveryAction` (`medre.core.observability.recovery`)                 | Current destination ownership and read-only recovery guidance                                                                 |
| `exact-recovery-preview.schema.json`             | `exact_delivery_preview` (`medre.core.observability.exact_recovery`) | Read-only exact delivery preview built for recovery runbooks                                                                  |
| `exact-target-preview.schema.json`               | `ExactTargetPreview` (`medre.core.observability.exact_target`)         | Typed read-only observation of one exact delivery target with a closed category vocabulary                                    |
| `exact-target-decision.schema.json`              | `ExactTargetDecision` (`medre.core.storage.sqlite._operator_decision`) | Immutable audit acknowledgement of one exact-target operator decision; never a dispatch grant                                 |
| `live-health.schema.json`                        | `LiveHealthSnapshot` (`medre.core.supervision.health`)                 | Current manual samples and native health notifications                                                                        |

Executable SQLite fragments for typed admission routing facts, frozen outbox
work ownership, per-event body-presence identity, content access policies and
grants, delivery evidence diagnostics, and the durable content-retention
activation epochs are published as `event-routing-facts.schema.sql`,
`outbox-dispatch-snapshots.schema.sql`, `event-body-admission.schema.sql`,
`content-access-grants.schema.sql`, `delivery-evidence-diagnostics.schema.sql`,
and `content-retention-epochs.schema.sql`. Their table constraints and declared
indexes are checked against the authoritative SQLite DDL. The
[SQLite schema identity](sqlite-prerelease-shape.md) page records how the
declared schema.py layout is compared with the persisted SQLite catalog and
which allowlisted additive predecessors an older database may migrate
through.
The additive `handoff-settlements.schema.sql` fragment records a content-free
receipt append watermark for receipt-less handoff settlement. The
`event-content-ceiling-log.schema.sql` fragment records the immutable
content-free enforcement receipt, and the pinned
`current/content-free-handoff-facts.schema.sql` fragment publishes the
exact-attempt uncertainty, accepted-packet, observation-scope, and radio
evidence-summary tables that survive a ceiling purge. The pinned
`current/route-retry-bounds.schema.sql` fragment publishes the content-free
admission-time retry bounds that survive a ceiling purge so post-erasure
reconciliation uses the route's own historic limits instead of any current
configuration. Their table constraints
and declared indexes are checked against the authoritative SQLite DDL. None
of these post-release fragments changes the frozen 0.1.0 catalog.

## Examples

The `native-qualification.schema.json` entry above describes CI test evidence,
not a runtime observation API. See
[native qualification](../dev/native-qualification.md) for its independent
source, SDK, and harness checks.

The `examples/` directory contains representative JSON payloads validated
against these schemas by `tests/test_docs_schema_examples.py`; each
`<name>-example.json` file validates against `<name>.schema.json`, and the
per-transport `adapter-config-*-example.json` files validate against the
shared `adapter-config.schema.json`.

| Example                                  | Description                                     |
| ---------------------------------------- | ----------------------------------------------- |
| `examples/adapter-config-example.json`   | Matrix adapter configuration example            |
| `examples/adapter-config-chatmail-example.json` | Chatmail adapter configuration example   |
| `examples/adapter-config-lxmf-example.json` | LXMF adapter configuration example          |
| `examples/adapter-config-meshcore-example.json` | MeshCore adapter configuration example   |
| `examples/adapter-config-meshtastic-example.json` | Meshtastic adapter configuration example |
| `examples/adapter-config-simplexchat-example.json` | SimpleX Chat adapter configuration example |
| `examples/adapter-config-xmpp-example.json` | XMPP adapter configuration example          |
| `examples/canonical-event-example.json`  | Canonical event record                          |
| `examples/delivery-observation-example.json` | Post-handoff delivery observation           |
| `examples/delivery-receipt-example.json` | Append-only delivery status record              |
| `examples/delivery-result-example.json`  | Successful adapter hand-off fact                |
| `examples/diagnostics-example.json`      | Diagnostics collector output                    |
| `examples/evidence-bundle-example.json`  | `medre evidence` bundle                         |
| `examples/inbound-pressure-example.json` | Pre-admission pressure aggregates               |
| `examples/readiness-report-example.json` | Offline readiness report                        |
| `examples/routing-config-example.json`   | Route configuration                             |
| `examples/runtime-snapshot-example.json` | Runtime snapshot                                |
| `examples/styled-text-example.json`      | Styled text with semantic spans                 |

Native metadata payloads are deliberately not carried here: each adapter
publishes its native-metadata schema and validated examples in its own
repository (see the [metadata ownership contract](../spec/metadata.md#3-adapter-owned-native-metadata)).

## Generation

Schemas are hand-authored to match the current source types or adapter contract.
When a source model or versioned adapter shape changes, update the corresponding
schema and run the schema validation tests:

```bash
python -m pytest tests/test_docs_schema_examples.py tests/test_docs_schema_drift.py -q
```

## Drift Detection

Tests validate examples against their schemas and check that schema required
fields align with example payloads. When example payloads or schemas change,
update both in the same commit.

For stable source models (`CanonicalEvent`, `DeliveryReceipt`,
`DeliveryObservation`, `AdapterHandoffResult`), tests also compare top-level
schema properties against source dataclass fields. If a source model adds or
renames a field without updating the schema, the test fails. These
source-drift tests live in `tests/test_docs_schema_drift.py`.

For built-in transport-native metadata,
`tests/test_prerelease_contract_guards.py` compares the source schema-version
constant with the corresponding JSON Schema `const` and example payload. Each
transport therefore has one version authority across source, machine schema,
and example data.

`AdapterCapabilities` are checked separately by
`tests/test_capability_conformance.py` against
`docs/spec/transport-profiles/*-capabilities.json`.

Runtime and routing schemas describe the shared configuration structure. They
accept community transport and destination kind names. `medre config check`
validates installed-adapter availability and invokes adapter-owned native
address validators. Static schema validation alone cannot verify which Python
adapters are installed in an operator's environment.

Native metadata schemas and validated examples belong to their adapter repositories; see the [metadata ownership contract](../spec/metadata.md#3-adapter-owned-native-metadata).

`content-collection-state.schema.json` defines the closed aggregate worker
blocks emitted by `MedreApp.diagnostic_snapshot()` and
`medre.runtime.snapshot.build_runtime_snapshot()`. These producers differ
from `core.supervision.capture_runtime_snapshot()`, whose existing
`runtime-snapshot.schema.json` and `diagnostics.schema.json` contracts remain
separate. Unknown worker fields, content, and event identifiers are refused.

## 0.1.0 release schema freeze

`v0.1.0.freeze.json` records the SHA-256 of every exported top-level JSON,
YAML and SQL schema artifact in this distribution at the first-release
baseline. `tests/test_schema_freeze_010.py` rejects additions, deletions and
content changes without a deliberate update. This is a release-review gate,
**not** a schema-version negotiation mechanism and not a promise to migrate
unpublished development databases. The freeze covers normative schemas, not
examples or runtime data. After the first tag, changes must follow the
versioning policy (including independent adapter-native and SQLite versions),
with contract tests and a documented compatibility decision; never silently
replace a released freeze manifest.

### Bounded source-native facts (published 0.1.0 contract)

`bridge_context.source.native_facts` is an optional **public** source-owned
projection: `{"namespace": "meshtastic", "fields": {"portnum": 1}}`.
Here *facts* means **bounded, adapter-selected assertions about its native
source**, not facts independently verified by the receiving transport. The
namespace identifies the native producer type, not an authenticated sender; structural validation does
not authenticate the claim. Treat these values as untrusted presentation hints
unless an explicit, independent authorization check permits their use.
Its namespace identifies the native producer, while the envelope remains
independent of any destination transport. At most twelve bounded scalar facts
can cross a bridge. The source must intentionally select these from its native
metadata via `public_facts`; other packet data, credentials, keys and encrypted
material are never copied automatically. An untrusted inbound projection can
inform display only; it never authorizes a relay, overrides the actual sender,
or binds a native reply/reaction. Core keeps a single version-1 context across
Matrix, LXMF, and XMPP. A context may be absent without dropping message text.

## Git checkout line endings

A main-to-candidate Git checkout may retain unchanged CRLF files. Packaging
MUST emit the exact frozen bytes. LF reconstruction is permitted only when
its digest matches the freeze manifest; every other byte change MUST fail
the build. Fresh checkouts retain the explicit `-text` attribute policy.

## Current configuration

[`current/runtime-config.schema.json`](current/runtime-config.schema.json)
describes the full runtime config, including the optional
`retry.ceiling_sweep` setting. Use it for configs that use that setting.
The top-level runtime schema describes the released 0.1.0 config.

[`current/adapter-config.schema.json`](current/adapter-config.schema.json)
describes the manifest-selected adapter configs in the current source tree.
The top-level adapter configuration schema and `v0.1.0.freeze.json` retain the
released 0.1.0 baseline unchanged. Source-drift checks apply to the current
schema; baseline hash checks continue to protect every released artifact.

The current adapter schema includes the optional Meshtastic
`startup_packet_drain_seconds` field (default 15 seconds, zero disables), the
optional Matrix `trusted_relays` field, Matrix's `encryption_mode` default of
`e2ee_required` (the frozen 0.1.0 baseline retains `plaintext`), and Telegram,
Discord, Bitchat, and IRC configurations. Telegram requires a nonempty `chat_allowlist`, and Discord
requires a nonempty `channel_allowlist`; both accept bot tokens supplied
through the environment. Bitchat selects its headless backend explicitly and
defaults to the bundled deterministic fake. IRC requires a server and a
nonempty `channels` list, always connects with TLS, and accepts SASL secrets
through the environment. These additions leave the
canonical event and SQLite versions unchanged. Use
the schema that matches the installation you are configuring. All three
configuration schemas ship in current and frozen forms. Support bundles
report the current runtime, adapter, and routing schemas when available. Future
configuration changes require the same compatibility review.

[`current/routing-config.schema.json`](current/routing-config.schema.json)
describes the current `RouteConfig` and `BridgePolicy` shapes, including the
optional `typing_only` route field (default false): a content-free typing
grant that never matches canonical events, never joins exclusive-overlap
validation, and is the only route form allowed to name the same adapter on
both sides — it requires `forward_typing` and concrete source and destination
channels, which must differ when the source and destination adapter sets
overlap. Use it for configs that use `typing_only` or that are validated
against the current route models. The top-level routing schema describes the
released 0.1.0 routing configuration; the RouteConfig source-drift check
applies to the current schema, and baseline hash checks continue to protect
every released artifact.
