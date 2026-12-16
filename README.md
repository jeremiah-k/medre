# MEDRE

MEDRE is a self-hosted bridge for chat platforms and mesh networks. Put a
Meshtastic channel in a Matrix room, connect a Discord channel to a Telegram
group, or let two radio networks exchange messages. People keep using the apps
and radios they already have.

You choose which rooms, chats, and channels to connect and which way messages
can travel. Install an adapter for each network you use. The `medre` package
runs the routes and keeps their delivery records on your host.

## Example bridges

Each example is one MEDRE host with the named adapters installed.

**Nearby phones reach the wider mesh.** Run Bitchat\* beside Meshtastic and
MeshCore on a Linux host with Bluetooth. A local Bitchat phone mesh can relay
text onto Meshtastic and MeshCore radio channels, and those radio networks can
exchange messages through MEDRE. Add a Matrix room to carry the conversation
beyond the radio's range.

**One radio channel, two chat networks.** Connect Matrix, XMPP, and
Meshtastic. Text from a Matrix room or an XMPP multi-user chat can reach the
same radio channel and appear in the other room, so chat and radio users can
share one conversation. Radio text stays short, and replies or other features
depend on what each destination supports.

\* Bitchat support is still in development: the working headless backend today
is a temporary LitChat fork; native Witchat support is in progress.

## Try it locally

Install MEDRE with [uv](https://docs.astral.sh/uv/getting-started/installation/).
Python 3.12 works for the Matrix and Meshtastic example below. See the
[installation guide](docs/ops/install.md) for pip and other deployment options.

```bash
uv tool install --python 3.12 medre
medre adapters install matrix meshtastic
```

Run a one-way test route with simulated adapters. The demo runs on your machine
and needs no accounts or radios. Install both adapter packages before generating
the sample: a sample is built from the adapters that are installed.

```bash
medre config sample > sample.yaml
medre config check --config sample.yaml
medre smoke --config sample.yaml --storage-path smoke.sqlite3 --json
```

## Run a bridge

For a Matrix and Meshtastic bridge, follow
[Getting Started](docs/ops/getting-started.md), which installs the two
adapters, connects your account and radio, and generates `bridge.yaml`. You
can also start from a [worked example](examples/configs/README.md). Check the
config and preview its routes before going live.

```bash
medre config check --config bridge.yaml
medre routes plan --config bridge.yaml
medre run --config bridge.yaml
```

Use a test room or channel first and send a message in each configured
direction. Leave MEDRE running to keep the bridge connected. Press **Ctrl+C**
to stop it. For containers, see the [Docker guide](docs/ops/docker.md).

## Adapters

| Transport                                                               | What you can connect                        | Python requirement | Setup                                                                                    |
| ----------------------------------------------------------------------- | ------------------------------------------- | ------------------ | ---------------------------------------------------------------------------------------- |
| [Bitchat](https://github.com/jeremiah-k/medre-adapter-bitchat)          | Public Bluetooth mesh text                  | 3.11+              | [Guide](https://github.com/jeremiah-k/medre-adapter-bitchat#set-up-a-bridge)             |
| [Chatmail](https://github.com/jeremiah-k/medre-adapter-chatmail)        | Accepted groups and direct chats            | 3.11+              | [Guide](https://github.com/jeremiah-k/medre-adapter-chatmail/blob/main/docs/setup.md)    |
| [Discord](https://github.com/jeremiah-k/medre-adapter-discord)          | Server text channels                        | 3.11–3.15          | [Guide](https://github.com/jeremiah-k/medre-adapter-discord/blob/main/docs/setup.md)     |
| [IRC](https://github.com/jeremiah-k/medre-adapter-irc)                  | Configured channels                         | 3.11–3.15          | [Guide](https://github.com/jeremiah-k/medre-adapter-irc/blob/main/docs/setup.md)         |
| [LXMF](https://github.com/jeremiah-k/medre-adapter-lxmf)                | Reticulum destinations                      | 3.11+              | [Guide](https://github.com/jeremiah-k/medre-adapter-lxmf/blob/main/docs/setup.md)        |
| [Matrix](https://github.com/jeremiah-k/medre-adapter-matrix)            | Rooms                                       | 3.12+              | [Guide](https://github.com/jeremiah-k/medre-adapter-matrix/blob/main/docs/setup.md)      |
| [MeshCore](https://github.com/jeremiah-k/medre-adapter-meshcore)        | Companion channels and contacts             | 3.11+              | [Guide](https://github.com/jeremiah-k/medre-adapter-meshcore/blob/main/docs/setup.md)    |
| [Meshtastic](https://github.com/jeremiah-k/medre-adapter-meshtastic)    | Radio channels                              | 3.11+              | [Guide](https://github.com/jeremiah-k/medre-adapter-meshtastic/blob/main/docs/setup.md)  |
| [SimpleX Chat](https://github.com/jeremiah-k/medre-adapter-simplexchat) | Allowlisted groups and direct conversations | 3.11+              | [Guide](https://github.com/jeremiah-k/medre-adapter-simplexchat/blob/main/docs/setup.md) |
| [Telegram](https://github.com/jeremiah-k/medre-adapter-telegram)        | Bot chats, groups and forum topics          | 3.11–3.15          | [Guide](https://github.com/jeremiah-k/medre-adapter-telegram/blob/main/docs/setup.md)    |
| [XMPP](https://github.com/jeremiah-k/medre-adapter-xmpp)                | Rooms and direct conversations              | 3.13+              | [Guide](https://github.com/jeremiah-k/medre-adapter-xmpp/blob/main/docs/setup.md)        |

The [Session adapter](https://github.com/jeremiah-k/medre-adapter-session) is
an unpublished prototype, not a released table entry; see its
[setup notes](https://github.com/jeremiah-k/medre-adapter-session/blob/main/docs/setup.md)
and the [Session prototype profile](docs/spec/transport-profiles/session.md).

Core requires Python 3.11 or later. Pick one Python version that satisfies the
requirements of all adapters in your bridge. See
[package management](docs/ops/package-management.md) for upgrades and switching
between PyPI, Git, and local builds.

## What to expect

A relayed message carries its origin with it. With several adapters bridged,
delivered lines look like:

```text
[MT] Alice: Meet at the trailhead
[MC] Bob: Copy, coming down the west ridge
[MA] Alice: Heading up from the south gate around six
```

The two-letter tag is the origin code core composes for a known foreign
source.

Set a source label when you bridge several channels from one network: on a
tagged foreign line the label joins the sender as
`[MT] Alice/Your MT Groupname: Meet at the trailhead`, while a same-transport
route keeps the bare sender — no tag and no label — unless the destination's
`relay_prefix` template adds them. That template overrides the composed
default, and an empty `relay_prefix` disables the prefix. On radio targets the
tagged composed prefix truncates the sender to five characters, while an
untagged same-transport relay keeps the short sender name untruncated (a
MeshCore line without a contact label falls back to its public-key prefix);
the prefix and message share the same byte budget.

MEDRE records what happened at each destination. A chat server accepting a
message and a radio taking a packet for transmission are different results.
SQLite keeps inbound identities and pending delivery work across restarts.
See [recovery and replay](docs/ops/recovery-and-replay.md) for how MEDRE
handles a send whose outcome could not be confirmed.

Text is the common path across the eleven adapters. Replies and other features
depend on the destination, and the released Matrix adapter supports media when
attachments are enabled. Bitchat releases from 0.3.2 relay opted-in public
files when attachments are enabled and the backend advertises a file limit. The
[transport profiles](docs/spec/transport-profiles/README.md) describe what each
adapter can carry and what delivery evidence it provides.

## Documentation

- [Getting Started](docs/ops/getting-started.md) walks through a first bridge.
- [Operator guides](docs/ops/README.md) cover configuration, upgrades and troubleshooting.
- [Developer guides](docs/dev/README.md) cover testing and writing adapters.
- [Technical specification](docs/spec/README.md) defines the routing, rendering and storage contracts.
- [Schemas](docs/schemas/README.md) describe the published JSON formats.

## Community

Join [#medre:matrix.org](https://matrix.to/#/#medre:matrix.org) to ask for setup
help or share what you connected. For a [bug report](https://github.com/jeremiah-k/medre/issues),
include your installed versions, the transports involved, and relevant sanitized logs.

## License

MEDRE core is [MIT-licensed](LICENSE). Adapters and their SDKs carry
their own terms. See [dependency licensing](docs/dev/licensing.md)
for details before redistribution.
