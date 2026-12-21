# SimpleX Chat Transport Profile

## Role and addressing

The SimpleX adapter bridges active groups and accepted direct conversations
through the pinned official Python client and an owned native worker process.
Routes use explicit profile-local `group:ID` and `contact:ID` channel strings.
Both source and destination conversations must be allowlisted. IDs from another
profile are not interchangeable.

Use `medre-simplexchat init`, `groups`, `contacts`, `join`, `accept-group`, and
`connect` for explicit profile and membership management. Profile initialization
and invitation acceptance do not occur implicitly during runtime startup.

## Capability contract

The values below bind directly to the [machine-readable capability declaration](simplexchat-capabilities.json).

| Capability          | Value           |
| ------------------- | --------------- |
| text                | `True`          |
| title               | `False`         |
| replies             | `"native"`      |
| reactions           | `"unsupported"` |
| edits               | `"unsupported"` |
| deletes             | `"unsupported"` |
| attachments         | `True`          |
| metadata_fields     | `False`         |
| store_and_forward   | `True`          |
| direct_messages     | `True`          |
| channels            | `True`          |
| identity_encryption | `True`          |
| presence            | `False`         |
| topic_rooms         | `True`          |
| mesh_routing        | `False`         |
| priority_delivery   | `False`         |
| max_text_bytes      | `16384`         |
| max_text_chars      | `None`          |
| threads             | `"fallback"`    |
| typing              | `False`         |

The [machine-readable declaration](simplexchat-capabilities.json) is checked
against the real adapter and SDK-free fake. Ordinary text, groups, direct
conversations, native quote replies with thread text fallbacks, encrypted
identities, and native store-and-forward are declared. Edits, deletions,
reactions, typing, presence, and puppeting are unsupported. Private group
support chats and live partial messages do not enter fresh-message admission.

`attachments: True` means SimpleX Chat participates in the generic durable
attachment relay
([configuration.md §2.6](../configuration.md#26-attachmentconfig),
[event-model.md §5.5](../event-model.md#55-messagefile-attachment-descriptor)).
A live file invitation decides once: a policy-disabled or over-budget
invitation admits descriptor-only with the stable reason, and an accepted
transfer admits its verified decrypted bytes when it completes under the
runtime attachment budgets. On a completed-transfer read a transient failure
defers through a bounded budget, and past it the record admits with the
honest `fetch_exhausted` descriptor. Outbound media stages its retained
bytes for the native send; the staged copy outlives the handoff until a
bounded sweep proves native ownership passed, and only that sweep reclaims
it.

The compatibility renderer applies source attribution to plain text. It uses
[composed source attribution](../routing-delivery.md#1754-renderer-lookup)
when `relay_prefix` is unset; an empty string disables the prefix, and a
nonempty template overrides it. Its configured limit defaults to 16,384 UTF-8
bytes and is enforced before native submission.

## Admission, recovery, and evidence

Admission cursors and bounded history pagination persist per profile and
conversation. Rejected admission does not advance a durable cursor. Profile and
handoff ledgers require private storage and exclusive ownership. A failed
cleanup may retain fencing: the kernel releases the profile lock only after the
last inherited handle closes, so a surviving worker keeps the profile fenced
and an explicit restart cannot reuse it until that owner exits. Leader exit
alone is not proof of a full native-owner exit; operators must confirm no
surviving worker before reusing the profile.

A successful send reports `local_queue` confirmation with the native item ID.
It MUST NOT claim transport acceptance, an independent peer receipt, or read
state. A persisted handoff ledger prevents duplicate native queue submission
when the same delivery attempt is retried after restart.

## Qualification limits

The installed-SDK tier proves profile creation, group history, local queue
acceptance, duplicate suppression and worker cleanup; those tests alone do not
prove independent peer delivery. The retained seven-adapter native baseline —
the dated frozen campaign recorded in the
[native evidence index](../../dev/native-evidence-index.json) — reports
separate SimpleX SDK profiles in an accepted group and native peer
observations for its directed pairs. This group-specific campaign evidence is
**not** a qualification of direct-contact delivery or worker-death recipient
recovery. The private per-peer receipts are not shipped in this repository, so
this profile links their recorded qualification rather than recreating them.

SDK-free pair tests prove routing and rendering only. A `local_queue` result
remains local acceptance even when historical group peer receipts exist. See
[the native evidence index](../../dev/native-evidence-index.json) for the
source/substrate and property boundaries.

## Contract floor

The SimpleX Chat contract floor states the admission, suppression, identity,
retry, and evidence requirements that apply to every MEDRE deployment of the
SimpleX Chat adapter.

### Native admission

- Every admitted event MUST be an ordinary received chat item in an
  allowlisted profile-local conversation: a text item (`rcvMsgContent` with
  a `text` payload and no file) or a received file carrier decoded as a
  `message.file` event — a completed transfer, or an invitation admitting
  descriptor-only under the transfer policy. Live items MUST additionally
  come from the main group scope, an unblocked member with messages shown,
  and a `groupRcv` or `directRcv` direction; edited items, deleted items,
  and live partial messages MUST NOT enter fresh-message admission.
- Identity is profile-local end to end: the conversation is a `group:ID` or
  `contact:ID` channel of the configured allowlist, the native reference is
  `<profile>:user:<user_id>:<channel>:item:<item_id>`, and the sender is the
  profile-scoped member or contact path. There are no global IDs: an ID from
  another profile is a different identity and MUST NOT match.
- The durable-admission boundary is the per-profile processed-ID ledger:
  processed native IDs are retained independently of native timestamp
  ordering, rejected admission does not advance it, and retained IDs also
  deduplicate native events interleaved with timestamp-ordered pagination.

### Startup suppression

- First use MUST treat existing retained history as a baseline, not an ingress
  replay: its native IDs are batch-written to the processed-ID ledger and MUST
  NOT be admitted.
- Restart recovery MUST re-walk retained native history against the
  processed-ID ledger and MUST NOT stop at a fully retained page, because
  backdated events may exist in older pages with higher native IDs; only IDs
  absent from the ledger are admitted, as recovered work with preserved
  cross-page order.
- The live ingress buffer is bounded (256 records or 1 MiB); overflow fails
  the native worker and its subscription instead of dropping items silently,
  and missed live items are recovered through the retained-history re-walk on
  the next start. Historical facts already in the ledger MUST NOT bypass
  admission or be replayed.

### Destination and relation identity

- Channels are explicit profile-local `group:ID` and `contact:ID` strings;
  source and destination conversations MUST both be allowlisted, and
  destination resolution MUST refuse anything outside the allowlist.
- Inbound native quote replies are represented when the item carries a quote;
  the relation target MUST be the profile-scoped native reference of the
  quoted item, with the quoted text retained as bounded fallback text when it
  is plain. Outbound native quote targets MUST parse under the active
  profile, user, and chat prefix and be verified against native state; a
  target that no longer matches MUST send the frozen readable fallback body
  instead. Threads use text fallback.
- The bridge MUST NOT reconstruct trusted targets from visible text or
  metadata, and profile ownership is exclusive: a fenced profile refuses reuse
  until the previous native owner has exited.

### Cancellation, retry, and uncertain outcomes

- Outbound attempts reserve a persisted handoff-ledger entry before native
  submission; an accepted reservation is never submitted again, and a retry of
  the same attempt after restart MUST reuse the persisted native handoff
  rather than enqueue duplicate text.
- A refusal before the worker write releases the reservation and stays
  retryable; any outcome observed after submission that cannot be proven
  unsent — including native rejections, because the native API may have
  enqueued before reporting an error — fails closed as uncertain and MUST NOT
  be blindly replayed. Cancellation after reserving propagates, since the
  native queue may already hold the item.
- Retry or reuse of a delivery attempt after restart consults the ledger
  first; the adapter MUST NOT invent native item IDs.

### Evidence ceiling

- A successful send reports `local_queue` confirmation with the native item
  reference: persistence in the native SimpleX queue. It MUST NOT claim
  transport acceptance, independent peer receipt, or read state, and a
  `local_queue` result remains local acceptance even where historical group
  peer receipts exist.
- SDK-free pair evidence, installed-SDK evidence, and native campaign receipts
  stay separate evidence classes; none of them upgrades the per-attempt
  ceiling above.
