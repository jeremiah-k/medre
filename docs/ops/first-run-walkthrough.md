# First-run walkthrough

Follow [Getting Started](getting-started.md) to install MEDRE, connect two
conversations, and send your first message. Use this walkthrough to identify
the installation and read the evidence from that run.

## Identify the installed and configured bridge

After installation, run these checks with the bridge configuration.

```bash
medre version
medre readiness --config bridge.yaml
```

The version and `Source` identify the installation. Match the reported
`medre_version` in evidence or support bundles to that installation when
comparing results. In readiness, check the selected adapters are installed and
registered and that `Configuration` is `valid`. A `blocked` row identifies
the missing prerequisite or invalid setting. Readiness checks configuration
and installed packages offline. Live runtime and recipient observations require
their own checks.

## Check live adapter health

For an optional health check, stop any bridge already using these accounts
or devices. The refresh opens the configured connections, captures a health
snapshot, and closes the runtime. Check that each expected adapter is healthy
before using this result as evidence that both connections came up.

```bash
medre diagnostics --refresh-health --config bridge.yaml
```

Check each expected adapter for `health healthy` and `adapter_state ready`.
In JSON output, `health.live_health.adapters.<id>` gives the health reading
and the adapter summary reports `fake_or_live`. If an adapter is missing,
degraded, unavailable, or failed, see [troubleshooting](troubleshooting.md)
before sending. The build-time snapshot without `--refresh-health` reports
`health unknown` and leaves `live_health` null.

## Inspect the first delivery

[Run the bridge, send a message, and observe the destination](getting-started.md#5-run-your-bridge).

After stopping the bridge, read what the message left behind. The
inspection commands open the SQLite database file directly; find its path
first (the `Global DB` path shown here, unless `bridge.yaml` selects
another `storage.path`):

```bash
medre paths
```

For a Matrix-origin message, use the event ID from the sending client.
Replace the database path, adapter ID, and room ID with your bridge's values.

```bash
DB=/path/to/medre.sqlite
SOURCE_MESSAGE_ID='$replace_with_the_Matrix_event_id'
medre inspect native-ref --adapter bot --channel '!room:example.com' \
  --message "$SOURCE_MESSAGE_ID" --storage-path "$DB"
```

The `resolves_to` field gives the canonical event ID and `direction` should be
`inbound`. If the lookup is empty, verify the database, source adapter,
conversation, and native message ID. Use the
[incident walkthrough](incident-walkthrough.md) to find any recorded work or
delivery for the message.

Then read the event and its receipts:

```bash
EVENT_ID=replace_with_resolves_to
medre inspect event "$EVENT_ID" --timeline --storage-path "$DB"
medre inspect receipts --event "$EVENT_ID" --storage-path "$DB"
```

`inspect event` shows the canonical event and its source reference.
`inspect receipts` lists the delivery records for each destination. A
`queued` receipt records locally admitted work awaiting confirmation. A
`sent` receipt reports the strongest fact the adapter established through
`confirmation_level` and includes a native message ID when available.
Even a transport-reported `end_to_end` result needs an independent receiving
client check to establish what the recipient saw.

Record the strongest fact from each destination receipt and what you observed
in the receiving client. If no receipt is recorded, follow the
[incident walkthrough](incident-walkthrough.md) to check for pending or
uncertain work.

## Reading the eight categories on your bridge

Use a separate observation for each category. Missing evidence leaves that
category unknown.

| Category                   | Command and field that establishes it                                                                                                                                               | What its absence looks like                                                                             |
| -------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| configured                 | `medre readiness --config bridge.yaml` — `Configuration: valid`, one `Adapters:` row per instance; `medre config check`                                                             | `config_not_found`, `validation_error`, or the instance missing from the `Adapters:` block              |
| installed                  | `medre readiness` — manifest row `installed` with `registration registered` and a version; `medre adapters` — `Installed adapters:` entry                                           | manifest row `missing` or `unregistered`; transport absent from `Installed adapters:`                   |
| runtime observed           | `medre diagnostics --refresh-health --config bridge.yaml` — `health.live_health.adapters.<id>.health: "healthy"`                                                                    | `live_health` null and `health unknown` on every adapter; readiness `runtime: not_observed`             |
| adapter accepted           | `medre inspect receipts --event E --storage-path DB` — receipt `status: "sent"` with its `confirmation_level` and optional `adapter_message_id`                                     | empty receipt array `[]`, or `failed` / `dead_lettered` with a `failure_kind`                           |
| recipient observed         | Nothing in MEDRE. Check the destination client yourself; readiness reports `recipient: not_observed` always, and `inspect work-status` reads `Recipient delivery: unknown`          | Always absent from MEDRE output; absence is never a negative answer about the recipient                 |
| confirmation pending       | `medre inspect work-status --storage-path DB` — `native queue N` greater than zero; `medre resolve ... --resolution ...` preview with `expected_status: "queued"`                   | `native queue 0` and no `queued` receipt for the event                                                  |
| uncertain                  | `medre inspect work-status` — `uncertain outcome N` or reserved generations without attempt evidence; `medre inspect radio-attempt OUTBOX ATTEMPT` — a part with `state: "unknown"` | uncertainty totals all zero; every radio part `accepted` or `unsent`                                    |
| content expired / enforced | `medre storage ceiling audit --storage-path DB --event E` — `state: "elapsed_pending"`, `"residual_enforced"`, or `"enforced_clean"`                                                | `state: "not_elapsed"`; before the sweep runs, an expired event stays `elapsed_pending` with no receipt |

A clean first run shows the first four categories populated, `recipient
observed` established only by your own check of the destination client, and
the last three empty. Empty is a fact, not a problem: `confirmation
pending`, `uncertain`, and `content expired` describe situations that a
healthy first run does not create. The incident walkthrough shows each one
worked end to end: see
[the incident walkthrough](incident-walkthrough.md).

## Where this walkthrough stops

- The sample smoke run in [getting started](getting-started.md) uses
  simulated adapters; its `sent` receipts prove local pipeline handoff and
  never touch a transport. Receipts from a live route describe the actual
  adapter handoff.
- By default, MEDRE stops reading admitted message content after 24 hours.
  Expiry does not delete stored rows. The SQLite purge sweep and relay-only
  retention are opt-in. Read [privacy and message storage](message-storage.md)
  and [the ceiling audit](content-ceiling-audit.md) before bridging sensitive
  conversations.
- Keeping the bridge running, backups, and updates continue in
  [operator workflows](operator-workflows.md) and
  [running MEDRE](running-medre.md).
