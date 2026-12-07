# IRC transport setup

The IRC adapter bridges live channel text between configured IRC channels and
other MEDRE adapters. It connects over TLS with SASL and joins exactly the
channels named in its allowlist. The adapter package is not published on a
package index yet, so installation runs from its repository checkout.

## Before you begin

Use a dedicated IRC network account with SASL enabled: PLAIN with a password,
or EXTERNAL/CertFP with a client certificate. Register or arrange invites for
each bridged channel. Account creation is separate from MEDRE. The adapter
asks for the `sasl`, `message-tags`, `echo-message`, `server-time`,
`account-tag`, `multi-prefix`, `extended-join` and `cap-notify` capabilities;
only `sasl` is required and the rest degrade gracefully when a server offers
fewer of them. The network must advertise `CASEMAPPING=rfc1459` or
`CASEMAPPING=ascii`; any other advertised mapping is refused at registration.

Build the adapter from a checkout of its repository and install it into the
same environment as MEDRE. In a locked deployment project, declare the
checkout as an editable source next to `medre`; the checkout's own metadata
pins the SDK (`pydle[sasl]==1.2.0`) and the supported core range:

```sh
uv add --editable /path/to/medre-adapter-irc
uv sync --locked
```

Run the commands below from that project as `uv run --locked medre ...`. A
pip deployment from the same checkout stays supported; see
[adapter installation](../adapter-installation.md) and
[installation](../install.md).

## Set up

### Configure the network account

Save a private `connections.yaml` with the connection and empty routes:

```yaml
adapters:
  irc:
    irc_bridge:
      server: "irc.example.org"
      port: 6697
      channels: ["#medre"]
      nickname: "medre-bridge"
      sasl_username: "bridge-account"
      origin_label: IRC
routes: {}
```

Channel names are compared case-insensitively with RFC 1459 folding; keep the
configured spelling in both the allowlist and every route. On a network that
advertises `CASEMAPPING=ascii`, a distinct channel whose name folds together
with a configured one under RFC 1459 shares its identity: only one of the
pair can be bridged, writes keep the configured spelling, and text from the
other channel arrives under the configured channel's name. Supply the SASL
PLAIN password through the environment, never in the config file:
`MEDRE_ADAPTER__IRC_BRIDGE__SASL_PASSWORD` (the token follows the adapter
instance name). For SASL EXTERNAL set `sasl_mechanism: EXTERNAL` plus
`tls_client_cert` and `tls_client_key` in the adapter section instead; the two
files must form a loadable certificate and private-key pair. TLS server
verification always uses the system trust store.

### Smoke-test without a network

A generated `medre config sample` includes the adapter's SDK-free fake — two
instances routed to each other — so the routing and evidence path can be
exercised with no IRC server at all. Generate the sample and pass its path to
both commands, so an existing default configuration cannot change the test:

```sh
medre config sample > /tmp/medre-irc-smoke.yaml
medre config check --config /tmp/medre-irc-smoke.yaml
medre smoke --config /tmp/medre-irc-smoke.yaml \
  --storage-path /tmp/medre-irc-smoke.db --json
```

## Verify

Add another adapter instance, then build and inspect the bridge:

```bash
medre config bridge --config connections.yaml --output bridge.yaml
medre config check --config bridge.yaml
medre routes plan --config bridge.yaml
medre run --config bridge.yaml
```

Use the configured channel, such as `#medre`, as the context. Startup is
bounded by `connect_timeout_seconds`: the adapter registers, authenticates and
joins before it reports healthy, and refuses startup outright when the server
refuses every configured channel.

### Behavior and evidence

Text in configured channels is supported in both directions; the bridge never
relays its own lines back, and private messages, attachments, CTCP (including
`ACTION`), edits, reactions, and history catch-up stay outside this release.
One outbound delivery is one paced `PRIVMSG` wire line. A server echo that
carries the write's correlation tag and a `msgid` confirms the handoff as
`remote_service`; otherwise the delivery reports `local_transport` with a note
that recipient delivery is unconfirmed — a local write is not recipient
acknowledgement. A socket loss before any correlated echo fails the delivery
transiently so the line is retried rather than lost. A refused join degrades
health and retries at a bounded rate while the channels that are still joined
keep relaying. Test both bridge directions from an independent IRC
participant.

## Options

| Key                           | Default                        | What it changes                                                  | When to touch it                                   |
| ----------------------------- | ------------------------------ | ---------------------------------------------------------------- | -------------------------------------------------- |
| `channels`                    | _(required)_                   | The allowlisted, routable channel spellings                      | Every bridged channel                              |
| `server` / `port`             | _(required)_ / `6697`          | TLS network endpoint                                             | Any network                                        |
| `nickname`                    | `medre`                        | Bot nickname, with `fallback_nicknames` behind it                | Collisions on the network                          |
| `sasl_mechanism`              | `PLAIN`                        | `PLAIN` (username and password) or `EXTERNAL` (client cert)      | Account policy                                     |
| `connect_timeout_seconds`     | `30.0`                         | Bound for registration and the first channel joins               | Slow networks                                      |
| `reconnect_delay_seconds`     | `5.0`                          | Base of the bounded reconnect and join-retry backoff             | Network-directed pacing                            |
| `reconnect_max_delay_seconds` | `60.0`                         | Backoff ceiling                                                  | Long outages                                       |
| `send_pace_seconds`           | `1.0`                          | Spacing between outbound wire lines                              | Flood thresholds                                   |
| `send_timeout_seconds`        | `8.0`                          | Bound for a pace slot and the write                              | Slow peers                                         |
| `echo_window_seconds`         | `5.0`                          | How long a write waits for its correlated echo                   | Quiet channels                                     |
| `max_text_bytes`              | `440`                          | UTF-8 byte budget inside the 512-byte wire line                  | Budget tuning                                      |
| `inbound_queue_size`          | `100`                          | Adapter-local inbound queue capacity                             | Bursty channels                                    |
| `origin_label`                | empty                          | Prefix identifying this origin on the other side                 | Labeling in mixed bridges                          |
| `relay_prefix`                | composed attribution           | `""` disables the prefix; a template overrides it                | Custom presentation                                |

## Troubleshooting

An authentication or TLS identity failure stops the adapter with an
operator-facing reason instead of retrying; fix the credential or certificate
and start again. A channel that does not bridge: check that its exact spelling
is configured, that the join was not refused (the adapter logs each refused
join and retries at a bounded rate), and that the network advertises a
supported case mapping. Lines stamped by `server-time` before the bridge
started are treated as history and withheld from live relay, so a server
clock lagging the bridge misclassifies live lines for the length of the skew
after start.

## Reference

- [profile](../../spec/transport-profiles/irc.md) and the adapter-owned
  [setup guide](https://github.com/jeremiah-k/medre-adapter-irc/blob/main/docs/setup.md)
  for the full contract.
- [guided configuration](../guided-configuration.md) — the route builder used
  to connect two adapters.
