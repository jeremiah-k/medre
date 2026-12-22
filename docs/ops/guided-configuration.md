# Guided bridge configuration

Use `medre config bridge` to build a route between two configured connections.
Choose the room, chat, or channel on each side and where messages should go.
The builder shows the compiled route plan and saves a new file after review.
It never connects to an account or device, installs packages, or starts MEDRE.

In a uv deployment, prefix the commands below with `uv run --locked`.

## Build a first bridge with sample instances

Install your chosen adapters in MEDRE's environment, then run:

```bash
medre config bridge --output bridge.yaml
```

Without an input file, MEDRE starts from installed adapters' fake samples and
an empty route set. The list shows each instance ID, platform, and whether the
instance is an SDK-free sample or a real connection. Sample instance IDs are
`<provider>_<number>`, such as `matrix_1`, so
each ID names its platform; one sample-contributing adapter supplies two
distinct instances, `<provider>_1` and `<provider>_2`, and further instances
of an adapter belong under the same `adapters.<provider>` group in the saved
file. An adapter without fake sample support can still participate through an
existing configuration. Only the two selected sample instances are saved;
unused sample connections are omitted. An existing input configuration
retains all its connections.

Press Ctrl+C at any prompt to cancel without saving.

1. Choose a source and destination by menu number or connection name (the
   adapter instance ID in YAML). The destination list excludes the selected
   source and its numbers start at 1.
   If an instance ID is itself a number, menu positions use `#1`, `#2`, and so
   on to avoid confusing an ID with a menu position.
   Noninteractive commands still require exact IDs.
2. Choose a direction by number or name. Press Enter for the default,
   `bidirectional` (both ways). Choose `source_to_dest` or `dest_to_source`
   for one-way traffic.
3. Enter the room ID, channel index, topic, or other conversation identifier
   for each side. The prompts call these source and destination contexts.
   They remain strings, including numeric channels.

   Each prompt shows the adapter's declared example address in parentheses;
   the example is a format reference, not a required value.

   Each pair is validated as soon as it is entered: a rejected address — for
   example a room the adapter's allowlist omits, a duplicate source context,
   or a pair an existing route already connects — reports the reason and
   prompts again for the source context instead of aborting after all
   prompts.

   Enter additional pairs as needed, then leave the next source context
   blank. An empty first source context prompts again instead of ending
   setup.

4. Optionally name each side for attribution. Blank interactive answers keep
   the adapter's label; an explicitly empty `--source-label` or `--dest-label`
   suppresses that label.
5. Read the forward/reverse legs and any loop warnings. Confirm with `yes` to
   save, or decline to leave the filesystem unchanged. `y/n` also work; typos
   prompt again, and Enter defaults to no. Reverse previews show addresses in
   actual message-flow order. After saving, MEDRE
   prints copyable validation commands with the saved path and, for sample
   instances, a smoke command for the first mapped source context.

Two-way bridges normally produce loop/cycle warnings because both directions
are intentional. MEDRE applies native-reference duplicate, self-loop, and
route-trace guards during delivery; see
[loop suppression](../spec/routing-delivery.md#5-loop-suppression) for their
scope. The topology warnings alone do not show whether a native echo will be
recognized by an adapter.

The generated route permits `message.created` and `message.text`. Other event
kinds need an explicit policy change. Replies and any attachments carried by
those events continue to follow the existing attachment settings, adapter
capabilities, and fallback policies.

Validate the saved file and check the expanded legs:

```bash
medre config check --config bridge.yaml
medre routes plan --config bridge.yaml
```

To inspect the destination text for a fixed synthetic message, use the
[presentation preview](../spec/synthetic-message-preview.md):

```bash
medre config preview-message --config bridge.yaml --route bridge --json
```

Use `--repeat 32` to inspect truncation or `--relation reply` to see a synthetic
reply fallback.

For sample configurations, exercise one source/context and its matched
fanout. Use the exact source instance and context from the displayed plan:

```bash
medre smoke --config bridge.yaml \
  --source-adapter SOURCE_ID --source-context SOURCE_CONTEXT --json
```

Repeat for other mappings and reverse legs when present. Smoke uses fake
adapters and rejects real configurations. Use
[live validation](../dev/live-validation/short-iterations.md) to test native delivery.

## Create native connections without hand-writing adapter fields

For adapters that declare an offline native-setup form (Matrix, Meshtastic,
MeshCore, XMPP, LXMF and Bitchat), use **`medre config native`** before
building routes.
It prompts for adapter-defined connection fields, validates them through the
adapter's real config model and pure preflight, and creates a new YAML file.
It never contacts an account, radio, or server. It requires an interactive
terminal; scripts can continue using reviewed YAML templates.

```bash
medre config native --transport matrix --adapter-id bot \
  --output matrix.yaml
medre config native --transport meshtastic --adapter-id node \
  --config matrix.yaml --output connections.yaml
medre config bridge --config connections.yaml --output bridge.yaml
```

For MeshCore, replace `--transport meshtastic` with `--transport meshcore`.
The radio form lets you choose TCP, serial, or BLE, then asks only for the
fields relevant to that connection. XMPP and LXMF expose pure adapter-owned
connection fields; an LXMF identity path refers to an existing identity and
never creates one. Consult the
[transport setup guides](transport-setup/README.md) for native preparation.
Use `medre adapter chatmail` and `medre adapter simplexchat` to provision those
profiles. Provisioning contacts the native service.

Providers decide each field's expected shape and say so in the prompt. When a
provider documents a field as a list (for example a backend command vector),
enter it as a JSON array such as `["command", "--flag"]`: the wizard stores a
valid array as a list and keeps any other answer verbatim, so a mistyped array
is reported by the adapter's own validation when saving. A blank answer to an
optional field leaves it unset; blank answers to required fields are asked
again.

Adapters that cannot offer a form may instead declare a typed setup journey.
Running **`medre config native --transport <adapter>`** (no form flags needed)
against such an adapter prints that adapter-owned journey offline with an
`informational_only` classification: each step shows the adapter's own command
verbatim, its purpose, and an evidence note stating what the step proves and
does not prove. Core never runs these commands (they contact the native
service) and writes nothing —
you run them manually, then author the YAML yourself. Completing a step is
never proof of relay acceptance, delivery, or read receipt, and never grants
send authority.

**Secrets and privacy:** Matrix's access token is entered through a hidden
terminal prompt, never a CLI argument, and is saved in the resulting YAML.
Files are created exclusively (owner-only permissions on POSIX; directory ACLs
apply on Windows). Treat **every generated copy** as credential-bearing:
keep it outside Git, restrict read access, and prefer the adapter's
sidecar/env-secret workflow if you do not want to store tokens in YAML. Do
not publish the generated configuration or paste it into an AI prompt.
Reusing a file through `--config` preserves existing native values and any
literal secrets without displaying them.

## Explain a route decision

Use the source-matching explanation to understand _why a configured route
matches or does not match_ a given adapter/context/kind. The report is
computed entirely from configuration: MEDRE's production route compiler and
router supply the candidate set, and where supplied, the production allowlist
evaluator scores policy inputs. No adapter session or device is contacted.

```bash
medre routes explain --config bridge.yaml \
  --source-adapter bot --source-context '!room:example.org' \
  --event-kind message.text --json
```

Add `--sender-id` when a route has a sender allowlist. Otherwise the report
marks that check **sender_required**, not allowed. It distinguishes disabled or
unmatched source filters, policy denials, and unknown event-kind suppression.
The report is **not** a delivery prediction: target capabilities, runtime
readiness, native authorization, duplicate guards, and recipient receipt
still require runtime/native evidence. An offline candidate does not mean the
message will be delivered.

## Relay some channels one way only

`--map` pairs follow the selected `--direction`. To relay a channel one way
within the same source/destination pair, add repeatable `--map-one-way` or
`--map-reverse-only` flags. In both, the first context is on the source
adapter and the second on the destination adapter:

- `--map-one-way SOURCE_CONTEXT DEST_CONTEXT` relays from the source context
  to the destination context only.
- `--map-reverse-only SOURCE_CONTEXT DEST_CONTEXT` relays from the
  destination context back to the source context only.

The builder groups the mappings by direction and writes one ordinary route
per group, all with the same endpoints, event policy, and origin labels: the
`--map` pairs stay under `--route-id` with the selected direction, one-way
pairs go to a separate `<route-id>_oneway` route (`source_to_dest`), and
reverse-only pairs go to a `<route-id>_reverse` route (`dest_to_source`). A
mapping cannot appear in two groups, and a group cannot repeat the selected
direction (its mappings belong in `--map` instead). A structural problem
inside the fixed flags themselves, such as the same source context repeated
in `--map-one-way`, is reported before the context prompts start, because
re-entering main pairs cannot repair it.

For example, a Matrix ↔ Meshtastic bridge where `!announce:example.org`
feeds Meshtastic channel `3` but nothing comes back:

```bash
medre config bridge --config connections.yaml --output bridge.yaml \
  --source bot --dest node --direction bidirectional \
  --map '!room:example.org' '0' \
  --map-one-way '!announce:example.org' '3'
```

`medre routes plan` then shows `bridge` with forward and reverse legs and
`bridge_oneway` with a single forward-only leg. To replace an existing
derived group, review its contents and pass `--replace-derived-routes`
along with `--replace-route` and the group's replacement mappings.
Re-running a replacement without the one-way flags leaves the previous
`<route-id>_oneway` route in the file — remove or edit it manually if it is
no longer wanted.

## Safely change an existing guided bridge

Use `--replace-route` with the ID of an existing _guided text_ route. The old
input file remains untouched and the new output must not exist. Advanced
custom routes—priority, retry, extra policy, native structured destinations,
or nonstandard fields—are rejected instead of silently flattened. Review the
new route plan before using it.

Moving a mapping between direction groups with `--map-one-way` or
`--map-reverse-only` rewrites the affected mapping under a route ID derived
from `--route-id` (`bridge` plus `_oneway` or `_reverse`). The mappings that
stay in their group keep their route ID and expanded leg IDs. Pending
deliveries and other durable work reference the expanded leg ID they were
admitted under, so before migrating an existing bridge, compare
`medre routes plan` on the revised file with the current plan and check
`medre inspect work-status --storage-path STATE_FILE` for pending work
first.

```bash
medre config bridge --config bridge.yaml --output revised.yaml \
  --route-id bridge --replace-route --source bot --dest node \
  --direction bidirectional --map '!room:example.org' '0'
medre routes plan --config revised.yaml
```

## Add a route to native connections

Use `--config` with a file containing your existing adapter connections. Native
connection fields and prerequisites stay with their adapters; see
[transport setup guides](transport-setup/README.md). The workflow does not request or
display connection credentials. Existing fields, literal secrets, and path
placeholders are retained in the new file; environment values are not copied.
The route plan includes the current environment overrides, just like
`medre routes plan`.

For example, if `connections.yaml` defines a Matrix instance named `bot` and a
Meshtastic instance named `node`:

```bash
medre config bridge --config connections.yaml --output bridge.yaml \
  --source bot --dest node --direction bidirectional \
  --map '!room:example.org' '0' \
  --source-label 'Private room' --dest-label 'Local channel'
```

Replace the addresses with your actual context IDs. Matrix inbound
contexts must use a room ID (`!room:server`), not a room alias (`#room:server`),
even without a room allowlist: inbound events carry room IDs. Repeat `--map`
for more conversation pairs. A two-way mapping needs an unambiguous reverse address;
mapping two sources to the same destination is supported only for
`source_to_dest` routes. Both endpoints may use the same adapter, but this
workflow requires two different adapter instances.

Adapter configuration restrictions are checked before preview or saving. For
example, a Matrix instance with an explicit `room_allowlist` must include every
room from which an enabled route receives messages, including reverse legs.
Update the input configuration (or the corresponding environment override)
before authoring; the workflow does not broaden native permissions for you.
For a sample instance, use a context allowed by `medre config sample`.

Existing routes are preserved by default. Choose a new `--route-id` if `bridge`
already exists, or use `--replace-route` for a guided text route as above. A
selected context pair already connected by an enabled text route is rejected;
edit that route instead of creating duplicate deliveries. Advanced intentional
overlaps and structured destinations remain available through ordinary YAML.
An existing wildcard source for the same explicit target, or a context-less
text route between the same adapters, is also caught. Stale
adapter references in disabled routes need fixing before the draft can be saved,
just as with `medre config check`.

Existing configuration errors are reported before context entry. A bad context
pair can be retried without losing earlier accepted pairs. Fake-smoke next steps
are shown only when every enabled adapter in the saved configuration is fake;
adapters also need context-aware fake event support. On Windows, the printed
commands are quoted for PowerShell.

## Preview, automation, and file protection

Add `--preview` to validate and inspect without saving. Add `--json` to print
the existing route-plan JSON format; prompts and guidance go to stderr.
Without a terminal, supply `--source`, `--dest`, `--direction`, and at least one
`--map`. This makes scripts fail on missing answers rather than waiting for
input. Configuration errors exit 2; EOF or interruption exits 1.

The output path needs an existing parent directory and a `.yaml` or `.yml`
extension. Files, directories, and symlinks already at that path are never
overwritten. New files use owner-only permissions on POSIX; on Windows,
restrict the parent directory's ACL before saving. The source file is not
modified. YAML comments and formatting are regenerated.

Adapter discovery and SDK package metadata can identify missing prerequisites;
they cannot prove authentication, native address validity, service reachability,
radio provisioning, or recipient delivery. Run
`medre adapters check --config bridge.yaml`, review adapter setup, and qualify
native delivery separately. Keep generated configurations out of Git and share
only [sanitized diagnostics](diagnostics-and-evidence.md).
