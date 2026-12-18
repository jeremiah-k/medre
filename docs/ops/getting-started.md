# Getting Started

Start with two connections. This walkthrough connects Matrix and Meshtastic.
For other networks, see the [transport setup index](transport-setup/README.md).

## 1. Install MEDRE

Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
The Matrix adapter requires Python 3.12 or later; explicitly choose it when
installing the isolated tool:

```bash
uv tool install --python 3.12 medre
```

If `medre` is not found, run `uv tool update-shell` and open a new terminal.
Install the adapters in that environment and check what was installed.

```bash
medre adapters install matrix meshtastic
medre version
medre adapters
```

On Windows, run the installation command printed by `medre adapters install`
before checking the inventory. Both adapters should appear under
`Installed adapters`.

Upgrading preserves saved package requests. If you have Git-backed requests,
keep Git installed. See [package management](package-management.md).

## 2. Verify your installation

Run a local check before connecting accounts or radios:

```bash
medre config sample > sample.yaml
medre config check --config sample.yaml
medre smoke --config sample.yaml --storage-path smoke.sqlite3
```

Look for `PASS`. MEDRE builds this demo from installed adapters that provide
fake samples. It checks one-way forwarding only. Start the live configuration
in the next step. Keep the generated files private.

## 3. Connect your accounts or devices

For the Matrix and Meshtastic example, these prompts create your connection
settings. Have your Matrix account details and radio connection ready. Name
the connections `bot` and `node` using `--adapter-id`:

```bash
medre config native --transport matrix --adapter-id bot --output matrix.yaml
medre config native --transport meshtastic --adapter-id node \
  --config matrix.yaml --output connections.yaml
```

The prompts explain which values to enter. The adapter is live by default.
For radios, `connection_type` selects how MEDRE reaches the node, such as USB
serial, TCP, or Bluetooth. Keep the generated files private
and outside version control because they may contain credentials.
If working in a Git project, ignore `matrix.yaml`,
`connections.yaml`, and `bridge.yaml` **before** running these commands
(see [locked deployment](install.md#locked-deployment)).

Use the
[Matrix setup guide](https://github.com/jeremiah-k/medre-adapter-matrix/blob/main/docs/setup.md)
to prepare the bot account and join the room. Use the
[Meshtastic setup guide](https://github.com/jeremiah-k/medre-adapter-meshtastic/blob/main/docs/setup.md)
to choose the radio connection and channel.

## 4. Choose which conversations to connect

```bash
medre config bridge --config connections.yaml --output bridge.yaml
medre config check --config bridge.yaml
medre routes plan --config bridge.yaml
```

Select the `bot` and `node` connections. When the wizard asks for a context,
enter the Matrix room ID and the Meshtastic channel number for their respective
connections. Choose one-way or two-way forwarding. Review the plan before saving,
then check that the saved file connects the expected conversations in the
directions you chose. For advanced options or existing routes, see
[guided configuration](guided-configuration.md).

## 5. Run your bridge

```bash
medre run --config bridge.yaml
```

Send a unique test message from the configured source. Look for that message
on a separate client or device in the destination conversation. If you enabled
two-way forwarding, test the reverse direction with a different message.
A one-way route must not forward messages in reverse.
Press **Ctrl+C** to stop the bridge.

Use [first-run evidence](first-run-walkthrough.md) to find the event and read
its delivery receipts. Check the recipient separately from MEDRE's recorded
handoff.

## privacy and message storage

MEDRE stores messages and delivery records locally. For local retention, an
opt-in relay-only policy can logically collect eligible, settled message text.

For dispatch, an explicitly enabled hard content ceiling fences new local
native dispatch starts when the deadline is observed, and work already accepted
by a transport may still arrive later. The guarded retirement sweep for expired
unstarted work is disabled by default.

General timed retention profiles and physical erasure are not available, and
copies held by connected transports and adapters are unaffected. See
[privacy and message storage](message-storage.md) before bridging sensitive
conversations.

## Keep a bridge running

After the first test works, use a
[locked deployment](install.md#locked-deployment) to keep your installed versions
consistent. See [running MEDRE](running-medre.md) for service setup and monitoring.
For updates and state backups, see [operator workflows](operator-workflows.md).

## Need help?

See [troubleshooting](troubleshooting.md) when a check or test fails. When a
message does not arrive at its destination, the
[incident walkthrough](incident-walkthrough.md) gives a read-only decision
order with exact next commands. If you
use an agent, [AI-assisted setup](ai-assisted-setup.md) has prompts for
planning and checking routes.
