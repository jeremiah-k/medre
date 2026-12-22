# MEDRE Specification

This directory contains the **authoritative normative specification** for the
MEDRE runtime. Every behavioral claim about how MEDRE works MUST be grounded
in a document under this tree.

## Organization

| Path       | Purpose                                                                |
| ---------- | ---------------------------------------------------------------------- |
| `spec/`    | Normative specifications — runtime semantics, data models, contracts   |
| `schemas/` | Machine-readable JSON Schema definitions derived from source           |
| `ops/`     | Operator documentation — how to install, run, and validate MEDRE       |
| `dev/`     | Developer documentation — how to contribute, test, and author adapters |
| `changes/` | Change fragments tracking spec and ops modifications                   |

## Document Index

### Normative Specifications

| Document                                                                     | Purpose                                                             |
| ---------------------------------------------------------------------------- | ------------------------------------------------------------------- |
| [principles.md](principles.md)                                               | Design philosophy and invariants                                    |
| [architecture.md](architecture.md)                                           | System overview, pipeline stages, runtime orchestration             |
| [event-model.md](event-model.md)                                             | CanonicalEvent, relations, event kinds, schema versioning           |
| [text-selection.md](text-selection.md)                                       | Closed body/text selection precedence for canonical messages        |
| [transient-typing.md](transient-typing.md)                                   | Bounded transient composing activity and relay aggregation          |
| [adapter-runtime.md](adapter-runtime.md)                                     | Adapter protocol, lifecycle, capabilities, codec                    |
| [adapter-startup-info.md](adapter-startup-info.md)                           | Duck-typed startup-info seam: bounded emission, cache, redaction    |
| [native-setup-instructions.md](native-setup-instructions.md)                 | Typed informational setup journeys for form-less adapters           |
| [native-evidence.md](native-evidence.md)                                     | Typed native-evidence observation envelope                          |
| [native-presentation-qualification.md](native-presentation-qualification.md) | Baseline text-fixture qualification for native presentation         |
| [routing-delivery.md](routing-delivery.md)                                   | Route matching, fanout, delivery plans, receipts                    |
| [relay-attribution.md](relay-attribution.md)                                 | Adapter attribution prefixes and unannotated sender claims          |
| [radio-text-planning.md](radio-text-planning.md)                             | Immutable multipart wire plans over UTF-8 byte budgets              |
| [storage.md](storage.md)                                                     | SQLite schema, append-only guarantees, replay semantics             |
| [content-retention.md](content-retention.md)                                 | Content surfaces, consumers, and read-only logical-byte accounting  |
| [content-privacy-ceiling.md](content-privacy-ceiling.md)                     | The hard content privacy ceiling: invariant and store census        |
| [content-runtime-authority.md](content-runtime-authority.md)                 | Admission-to-handoff authority over canonical content bytes         |
| [content-admission-identity.md](content-admission-identity.md)               | Body-identity facts committed atomically at admission               |
| [content-copy-classification.md](content-copy-classification.md)             | Conservative classification of event-scoped content copies          |
| [content-collection-guard.md](content-collection-guard.md)                   | Guarded logical collection of isolated content                      |
| [content-availability-authority.md](content-availability-authority.md)       | Availability decisions over content: retained, unavailable, denied  |
| [storage-column-classification.md](storage-column-classification.md)         | Column-level ownership classes over every persistent storage column |
| [accepted-context-ownership.md](accepted-context-ownership.md)               | Ownership boundary for persisted accepted-event context             |
| [state-machines.md](state-machines.md)                                       | Receipt and outbox transition graphs                                |
| [delivery-lifecycle.md](delivery-lifecycle.md)                               | Delivery lifecycle authority hierarchy and vocabulary tables        |
| [exact-target-recovery.md](exact-target-recovery.md)                         | Typed observation of one persisted exact delivery target            |
| [operator-exact-resolution.md](operator-exact-resolution.md)                 | Transactional exact-destination operator decisions                  |
| [exact-target-decision.md](exact-target-decision.md)                         | Audited operator decision records over exact targets                |
| [durable-ingress.md](durable-ingress.md)                                     | Durable admission boundary, checkpoint ownership, drain handoff     |
| [identity-addressing.md](identity-addressing.md)                             | Native identities, canonical actors, privacy boundaries             |
| [metadata.md](metadata.md)                                                   | Metadata namespaces, embedding modes, never-embed list              |
| [compatibility-boundaries.md](compatibility-boundaries.md)                   | External compatibility and unsupported-layout rejection policy      |
| [matrix-event-shape.md](matrix-event-shape.md)                               | Stable Matrix ingress/native metadata contract                      |
| [configuration.md](configuration.md)                                         | YAML config, XDG paths, env overrides, config model                 |
| [security-privacy.md](security-privacy.md)                                   | Security model, credential handling, privacy boundaries             |
| [diagnostics-evidence.md](diagnostics-evidence.md)                           | Observability, diagnostics snapshots, evidence classification       |
| [readiness-report.md](readiness-report.md)                                   | Offline readiness report composition and truthfulness boundary      |
| [reference-bridge-qualification.md](reference-bridge-qualification.md)       | Native Matrix/XMPP reference verdict and evidence boundary          |
| [package-management.md](package-management.md)                               | Explicit deployment helpers and source ownership                    |
| [conformance.md](conformance.md)                                             | Conformance definition, test categories, authority rules            |

### Transport Profiles

| Document                                           | Purpose                             |
| -------------------------------------------------- | ----------------------------------- |
| [Transport profiles](transport-profiles/README.md) | Per-adapter current-state reference |

Transport profiles include machine-readable capability declarations
(`*-capabilities.json`) validated by `tests/test_capability_conformance.py`.

### Appendices

| Document                                                                         | Purpose                                                                                 |
| -------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| [appendices/glossary.md](appendices/glossary.md)                                 | Term definitions and authority map                                                      |
| [appendices/failure-taxonomy.md](appendices/failure-taxonomy.md)                 | Per-transport failure classification                                                    |
| [appendices/evidence-levels.md](appendices/evidence-levels.md)                   | Evidence provenance tiers                                                               |
| [appendices/transport-limitations.md](appendices/transport-limitations.md)       | Cross-transport limitation summary                                                      |
| [appendices/transport-contract-floor.md](appendices/transport-contract-floor.md) | Shared provider contract floor: admission, suppression, identity, uncertainty, evidence |
| [appendices/transport-realism.md](appendices/transport-realism.md)               | Required evidence ladder and coverage                                                   |
| [appendices/known-limitations.md](appendices/known-limitations.md)               | Limitations surfaced from test annotations                                              |

The [transport contract floor](appendices/transport-contract-floor.md) binds
every provider together with the
[limitation summary](appendices/transport-limitations.md) and
[evidence tiers](appendices/evidence-levels.md); profiles and the
[realism ladder](appendices/transport-realism.md) describe each provider
against that floor.

The [synthetic message preview](synthetic-message-preview.md) is a read-only
operator presentation boundary, not live delivery evidence.

## Reading Order

1. **Principles** (`principles.md`) — design philosophy and invariants
2. **Architecture** (`architecture.md`) — system overview, pipeline stages,
   runtime orchestration
3. **Event Model** (`event-model.md`) — CanonicalEvent, relations, metadata
4. **Adapter Runtime** (`adapter-runtime.md`) — adapter protocol and lifecycle
5. **Routing & Delivery** (`routing-delivery.md`) — route matching, fanout,
   receipts
6. **Storage** (`storage.md`) — SQLite schema, append-only guarantees, replay
   semantics
7. **State Machines** (`state-machines.md`) — receipt and outbox transition
   graphs
8. **Delivery Lifecycle** (`delivery-lifecycle.md`) — lifecycle authority
   hierarchy and vocabulary
9. **Diagnostics & Evidence** (`diagnostics-evidence.md`) — observability,
   snapshots
10. **Durable Ingress** (`durable-ingress.md`) — admission boundary and
    checkpoint ownership
11. **Identity & Addressing** (`identity-addressing.md`) — identity model,
    privacy boundaries
12. **Metadata** (`metadata.md`) — namespaces, embedding modes
13. **Configuration** (`configuration.md`) — YAML system, XDG paths, env
    overrides
14. **Security & Privacy** (`security-privacy.md`) — credential handling,
    no-secret-leakage
15. **Compatibility Boundaries** (`compatibility-boundaries.md`) — external
    interoperability and unsupported-layout rejection policy
16. **Matrix Event Shape** (`matrix-event-shape.md`) — Matrix ingress/native
    metadata contract
17. **Conformance** (`conformance.md`) — what it means to conform, test
    categories

Transport profiles and appendices are reference material; consult them as
needed after the core sequence.

## Authority Rules

- If a document under `spec/` conflicts with any other documentation, `spec/`
  takes precedence.
- Operator docs (`ops/`) describe how to use the runtime; they do not define
  semantics.
- Developer docs (`dev/`) describe how to extend the runtime; they do not
  define semantics.
- Historical planning documents are not preserved as authoritative references.

## Conformance Language

Documents under `spec/` use RFC 2119 keywords:

- **MUST** / **MUST NOT** — absolute requirement
- **SHOULD** / **SHOULD NOT** — recommendation unless there is a valid reason
- **MAY** — optional

These keywords MUST NOT appear in `ops/` or `dev/` documentation. Those
directories use plain descriptive language.

## Release and development status

MEDRE's current published release is 0.4.1; the first release was 0.1.0. The
[versioning policy](../dev/versioning-policy.md) identifies the released schema
baseline and review requirements. Development continues, but a change to a
published contract requires an explicit
compatibility and versioning review. Update relevant schemas, specifications
and tests together when intentionally changing a contract; published frozen
artifacts MUST NOT be rewritten to conceal drift.
