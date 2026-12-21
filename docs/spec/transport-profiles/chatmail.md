# Chatmail Transport Profile

## Role and addressing

The Chatmail adapter bridges accepted groups and direct chats through the
pinned official Python RPC client and native RPC server. MEDRE owns one private
accounts directory per adapter instance and an explicit account ID. Routes use
ordinary local chat IDs as decimal channel strings; the bot and peer may have
different IDs for the same group. Only configured chats are routable.

Use `medre-chatmail init`, `join`, and `chats --groups --json` to prepare and
discover conversations. Profile creation and invitation acceptance are explicit
operator actions. Startup does not create accounts or accept invitations.

## Capability contract

The values below bind directly to the [machine-readable capability declaration](chatmail-capabilities.json).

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
| identity_encryption | `False`         |
| presence            | `False`         |
| topic_rooms         | `True`          |
| mesh_routing        | `False`         |
| priority_delivery   | `False`         |
| max_text_bytes      | `16384`         |
| max_text_chars      | `None`          |
| threads             | `"fallback"`    |
| typing              | `False`         |

The [machine-readable declaration](chatmail-capabilities.json) is checked
against the real adapter and SDK-free fake. Text, groups, direct conversations,
destination-scoped native replies with readable fallback, thread text fallbacks,
and native store-and-forward are supported.
Reactions, native edits/deletes, typing, presence, and forwarded read receipts
are unsupported. The configured text limit defaults to 16,384 UTF-8 bytes; it
is enforced before native submission.

`attachments: True` means Chatmail participates in the generic durable
attachment relay: a media snapshot the native core has already downloaded
admits as a `message.file` event, and its native blob is read under the
runtime attachment budgets
([configuration.md §2.6](../configuration.md#26-attachmentconfig),
[event-model.md §5.5](../event-model.md#55-messagefile-attachment-descriptor)).
A blob that cannot be read admits with the honest `content_missing`
descriptor. An outbound media event stages its retained bytes to a private
scratch file for the native send, and the copy never outlives that send.
With the feature disabled, media carries honest unavailable descriptors and
no bytes move.

The renderer uses [composed source attribution](../routing-delivery.md#1754-renderer-lookup)
when `relay_prefix` is unset. An empty string disables the prefix, and a
nonempty template overrides it. The renderer preserves source attribution in
plain text and binds native quote targets and bounded reply fallbacks to the
durable attempt. Native targets require core's unique destination binding and
adapter-side validation of the active native profile and exact chat. Platform IDs
stay in native metadata and correlation references rather than being inferred from
visible text.

## Admission, recovery, and evidence

Fresh ordinary text messages, downloaded media, and native quote references
pass through canonical admission. Control messages do not masquerade as
either. RPC reconnect and polling recover pending work; persistent checkpoints
advance only after admission succeeds. Profiles and journal state require
private storage and exclusive ownership.

Outbound work is deferred while the native SMTP operation is pending. Feedback
reports native transport acceptance or failure with the original attempt
identity. Native acceptance MUST NOT be promoted into remote recipient delivery
or read confirmation. `identity_encryption` is false; native encryption metadata
does not establish a MEDRE-verified peer identity.

## Qualification limits

SDK contracts cover native group text, quote fields, process recovery and local
storage. The adapter's
[native reply qualification](https://github.com/jeremiah-k/medre-adapter-chatmail/blob/86e2783bd6f754d02a5561233881866eb0be0a64/docs/evidence/native-replies-rpc-2.66.0-2026-10-29.json)
records exact source hashes and core/adapter revisions for a dedicated two-profile
2.66.0 campaign on fresh native profiles. Its independent encrypted-group peer
observes the native quote,
sender/origin presentation and SMTP handoff after reconnect and restart.
Offline native contracts also cover profile exclusion and same-version
stopped-state restoration. The separate 2.65.0 campaign remains historical
evidence for that SDK pair.

The local GreenMail SMTP/IMAP fixture does not qualify deployment of the official
Chatmail Docker service. Additional relation features and sustained load remain
separate evidence tiers. A native quote observed by that peer does
not promote SMTP handoff into a general recipient-delivery or read guarantee.

## Contract floor

The Chatmail contract floor states the admission, suppression, identity,
retry, and evidence requirements that apply to every MEDRE deployment of the
Chatmail adapter.

### Native admission

- Every admitted event MUST be an ordinary received snapshot of a configured
  chat: an integer native message ID above the special-ID range, a `chatId`
  present in the configured chat allowlist, a `viewType` of `Text` or a
  media view type, `isInfo` and `isEdited` false, and an unblocked sender. A
  text snapshot carries non-blank text within the configured budget. The
  `downloadState` `Done` clause scopes byte-carrying media admission: a
  media snapshot whose native download completed admits as a `message.file`
  event whose blob is read only while the runtime attachment policy is
  enabled. The clause does not exclude the snapshot from admission — a media
  download that exhausts its runtime budget terminates descriptor-only with
  the terminal `content_missing` fact, and the durable checkpoint advances
  past it. Control messages, in-progress or undownloaded media that has not
  exhausted its budget, and unsupported view types MUST NOT masquerade as
  either. Configured chats MUST be accepted groups or direct conversations
  with at least one other contact; contact requests, device chats, and
  self-talk are refused at startup.
- Conversation identity is the dedicated native profile plus the native chat
  ID. The native message reference MUST be `<profile>:<message_id>`, because
  local message IDs belong to a persistent profile namespace. Sender identity
  is the profile-scoped contact path plus observed platform facts; an observed
  address is recorded as such and MUST NOT become a lookup key. Checkpoint
  metadata MUST bind the ingress stream to its profile: a checkpoint from a
  different native profile is a permanent error, never a reuse.
- Undecipherable native content is terminally unreadable and MUST be
  checkpointed past instead of blocking newer items forever; a partial
  download stays cursor-pending until native download completes it or its
  failure retries after backoff.
- The durable-admission boundary is core's canonical admission: the per-chat
  durable checkpoint commits only after admission succeeds, so an admission
  failure leaves that native ID retryable.

### Startup suppression

- First use MUST baseline existing history before network I/O starts: for each
  configured chat the adapter records the current native message IDs as the
  checkpoint and MUST NOT admit or replay them.
- Restart MUST resume from the durable checkpoint: only native IDs greater
  than the committed cursor are admission candidates, and the cursor MUST
  advance only after canonical admission. Historical or backlogged native
  facts at or below the cursor MUST NOT bypass admission or be replayed.

### Destination and relation identity

- Channels MUST be decimal chat-ID strings, and only configured chats are
  routable; the bot and a peer may use different chat IDs for the same group.
  Destination resolution MUST refuse chat IDs outside the allowlist.
- Native inbound replies are represented only when the native quote
  (`WithMessage`) references a message in the same chat; the relation target
  MUST be the profile-scoped native reference of the quoted message. Outbound
  native quote targets are re-verified against the active profile and exact
  chat before submission; an unusable target MUST send the retained readable
  inline fallback body instead of a guessed quote. Threads use text fallback.
- The bridge MUST NOT reconstruct trusted targets from visible text or
  metadata; native IDs stay in metadata and correlation references.

### Cancellation, retry, and uncertain outcomes

- Outbound attempts are journaled before native submission in a bounded
  private queue; a full queue MUST refuse with a retry hint rather than drop
  work. Destination eligibility is re-checked while the attempt is still
  unreserved, and a deterministically rejected destination MUST be reported
  permanent without any native send.
- The submitting claim is committed immediately before the native send; any
  crash, RPC rejection, or unresolved outcome after that claim is uncertain.
  Uncertain attempts MUST be reported abandoned with an inspect-native
  instruction; restart work MUST NOT be blindly replayed. Attempts that expire
  before submission MUST be reported abandoned and explicitly unsent. Only a
  still-unclaimed attempt is retryable in place.
- Native terminal feedback keeps the original attempt identity and is
  state-differentiated: native send failure, outgoing-server handoff, or a
  native MDN read receipt.

### Evidence ceiling

- Synchronous acceptance is `local_queue` on the private Chatmail queue with
  SMTP handoff pending; it is not transport acceptance. Native terminal
  evidence is bounded by its state: the outgoing-delivered state confirms only
  outgoing-server handoff, and the read state is a native-reported MDN receipt.
  Neither is independent recipient observation, and neither promotes SMTP
  handoff into a recipient-delivery or read guarantee.
- Native encryption metadata does not establish a MEDRE-verified peer
  identity.
