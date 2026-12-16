# Matrix ↔ Meshtastic Live Validation

End-to-end bring-up procedure for a cross-transport bridge between Matrix and
Meshtastic using real hardware. This guide wires a Matrix homeserver adapter to
a Meshtastic serial radio with a bidirectional route, validates both directions,
and explains what success means at each step.

These are reproducible bench procedures, not a claim that a native service or
hardware tier passes on every new Git revision. Historical counts and device
observations below apply only to the dated runs; capture fresh evidence for
your current core, adapter commits, SDKs, and endpoints.

## Prerequisites

| Requirement        | Details                                                                                |
| ------------------ | -------------------------------------------------------------------------------------- |
| Matrix homeserver  | Synapse or Conduit reachable over the network (localhost is fine)                      |
| Matrix bot account | Dedicated user, not your personal account                                              |
| Meshtastic radio   | Connected via USB-serial (`/dev/ttyACM0` typical)                                      |
| Python             | 3.11 or later                                                                          |
| Package install    | Install matrix, meshtastic in the MEDRE environment; see [installation](../install.md) |
| Serial port access | User must have read/write on the tty device (e.g. `dialout` group on Linux)            |

After syncing, activate `.venv` with `source .venv/bin/activate` before the CLI
steps below. For built-package installations, see [installation](../install.md).

## Auth

Before starting the runtime, obtain a Matrix access token. The recommended way
is the built-in auth command:

```bash
medre adapter matrix auth login --homeserver https://matrix.example.com --user @bot:example.com
```

This performs an interactive login against the homeserver and stores the token
in the Matrix sidecar JSON file. The command prompts for the password securely
and keeps the token out of terminal output.

Alternatively, extract a token via `curl` against the Synapse login API or copy
it from Element's Settings → Help and About pane. Regardless of method, never
commit the token to version control.

## Configuration

Copy the example config to a working location and fill in your real values:

```bash
cp examples/configs/live-matrix-meshtastic.yaml /tmp/medre-live.yaml
```

Edit `/tmp/medre-live.yaml` and populate the following fields.

### Matrix adapter

```yaml
adapters:
  matrix:
    matrix:
      homeserver: "https://matrix.example.com" # your homeserver URL
      user_id: "@mesh-bot:example.com" # bot user ID
      access_token: "" # token from medre adapter matrix auth login
      room_allowlist:
        - "!room:example.com" # Matrix rooms to bridge
      encryption_mode: plaintext
```

Set `room_allowlist` to the room IDs the adapter should monitor. Room IDs use
the `!opaque:server` format — for example `!abc123:example.com`. Room aliases
(`#name:server`) will not work.

### Meshtastic adapter

```yaml
adapters:
  meshtastic:
    radio:
      connection_type: serial
      serial_port: /dev/ttyACM0
      origin_label: medre-radio
```

### Route targeting fields

Routes use four targeting fields to select source and destination endpoints:

- **`source_room`** — Matrix room ID where the forward leg listens (`!opaque:server`).
- **`dest_room`** — Matrix room ID for reverse-leg delivery.
- **`source_channel`** — Meshtastic channel index for the reverse leg's source.
- **`dest_channel`** — Meshtastic channel index for the forward leg's destination.

Channel indexes are strings. The default Meshtastic channel is `"0"`.

The room and channel forms are aliases: `source_room`/`dest_room` fold into
`source_channel`/`dest_channel` at load time, and a route that sets both
forms on the same side with different values is rejected. A Matrix ↔
Meshtastic route therefore carries exactly two targeting fields — a room ID
for the Matrix side and a channel index for the radio side. A single
bidirectional route expands into two legs with the targeting fields swapped:

```yaml
routes:
  matrix_radio_bridge:
    source_adapters:
      - matrix
    dest_adapters:
      - radio
    directionality: bidirectional
    source_room: "!room:example.com" # forward source; reverse-leg delivery target
    dest_channel: "0" # forward destination; reverse-leg source
```

The shipped example config uses this route shape.

## Runtime

Start the bridge with the populated config:

```bash
medre run --config /tmp/medre-live.yaml
```

To capture a shutdown snapshot for later inspection, provide a path argument
after `--snapshot-on-shutdown`:

```bash
medre run --config /tmp/medre-live.yaml --snapshot-on-shutdown /tmp/medre-live-snapshot.json
```

### Expected startup output

```text
2026-10-18T20:00:00-0500 [INFO] medre: MEDRE starting (live-matrix-meshtastic) with 2 adapter(s): matrix, radio
2026-10-18T20:00:01-0500 [INFO] medre.runtime.app: Adapter matrix.matrix started in 312ms (health=healthy)
2026-10-18T20:00:01-0500 [INFO] medre.runtime.app: Adapter meshtastic.radio started in 145ms (health=healthy)
2026-10-18T20:00:01-0500 [INFO] medre: All adapters ready — MEDRE runtime running
```

This abbreviated sequence shows the runtime start, adapter completion, and
runtime-ready lines. It omits the per-adapter start-attempt lines and the
consolidated startup banner; see [running-medre.md](../running-medre.md)
for the full sequence.
Press Ctrl-C to stop. In-flight deliveries drain for up to
`limits.shutdown_drain_timeout_seconds` (default 10 seconds); work exceeding
the drain budget is suppressed according to the shutdown delivery contract.
Adapters then stop in reverse start order, with a per-adapter
`runtime.shutdown_timeout_seconds` budget (default 10 seconds, overridden to
30 seconds in the copied example).

## Diagnostics

To check adapter health without keeping a long-running process, use the
diagnostics subcommand with `--refresh-health`:

```bash
medre diagnostics --refresh-health --config /tmp/medre-live.yaml
```

The `--refresh-health` flag starts a **short-lived** runtime, probes each adapter's health endpoint, prints a summary table, and exits. It **does not require** an already-running runtime — it brings up its own temporary instance.

## Verification

After the bridge has processed messages, inspect delivery evidence:

```bash
medre inspect receipts
```

This lists receipt records showing which events were routed and their terminal
status.

To drill into a specific event's timeline:

```bash
medre inspect event <event-id>
```

### Interpreting sent/success

A `sent` or `success` status means the **local adapter** or **radio** accepted
the packet — the Matrix sidecar sent it to the homeserver API, or the local
Meshtastic radio acknowledged the mesh broadcast. It does **not** confirm
that a remote node received the packet over the air or that a remote Matrix
user saw the message. Treat these statuses as local acceptance only.

## Directional Semantics

### Matrix → Meshtastic (primary path)

The **primary** and **first** direction to validate is Matrix → Meshtastic.
This path exercises the well-tested Matrix inbound pipeline: the adapter
receives a message from the allowlisted room, the codec renders it, and the
Meshtastic adapter delivers it to the radio. Validate this direction first
by sending a message in the Matrix room and confirming it appears on the
Meshtastic device.

### Meshtastic → Matrix (higher risk / unproven)

The reverse direction — Meshtastic → Matrix — is considered **higher risk** and
relatively **unproven** compared to the forward path. The Meshtastic inbound
path depends on serial event reliability, mesh delivery timing, and radio
configuration in ways that have seen less production exposure. Test this
direction separately and expect rough edges.

## What Success Means

A successful bring-up produces:

1. **Auth** — `medre adapter matrix auth login` completes and the token is
   stored.
2. **Startup** — `medre run --config /tmp/medre-live.yaml` starts without
   errors, both adapters report healthy.
3. **Forward direction** — A Matrix message appears on the Meshtastic radio.
4. **Reverse direction** — A Meshtastic textMessage appears in the Matrix room.
5. **Evidence** — `medre inspect receipts` shows `sent`/`success` for routed
   events. Remember: this confirms local adapter or radio acceptance, not
   remote delivery confirmation.

## Deterministic Operational Test Suite

Before live validation, run the deterministic operational test suite. These
tests exercise the full Matrix <-> Meshtastic rendering, codec, queue,
lifecycle, and capability paths using fake adapter harnesses -- no
homeserver or radio required. Deterministic tests cover fake operational
paths; live validation remains required for real SDK, session, and hardware
behavior.

```bash
# Operational tests covering bidirectional flow, relations, loop prevention,
# queue backpressure, byte-budget truncation, failure classification,
# adapter lifecycle, capability decisions, and cross-platform reactions.
pytest tests/operational/ -v
```

The suite is organized into four files:

- `test_matrix_meshtastic_flow.py` -- Runtime-path tests exercising
  PipelineRunner handle_ingress through to adapter delivery, plus
  renderer-level and codec characterization tests.
- `test_matrix_meshtastic_loop_dedupe.py` -- Self-loop prevention and
  native-ref deduplication via the full pipeline, plus byte-budget
  truncation.
- `test_matrix_meshtastic_queueing.py` -- Queued receipt creation,
  outbox_id-based correlation (queued-to-sent), ambiguity handling,
  queue backpressure, and delivery state validation.
- `test_matrix_meshtastic_relations.py` -- Reply/reaction rendering,
  fallback text, capability decisions, failure classification, adapter
  lifecycle, and rendering evidence.

All tests must pass before proceeding to live bring-up. The suite
typically completes in a few seconds on commodity hardware.

## See Also

- [examples/configs/live-matrix-meshtastic.yaml](../../../examples/configs/live-matrix-meshtastic.yaml) — canonical real-device bridge config
- [Matrix transport setup guide](https://github.com/jeremiah-k/medre-adapter-matrix/blob/main/docs/setup.md)
- [Meshtastic transport setup guide](https://github.com/jeremiah-k/medre-adapter-meshtastic/blob/main/docs/setup.md)
- [diagnostics-and-evidence.md](../diagnostics-and-evidence.md) — evidence provenance and bundle collection
