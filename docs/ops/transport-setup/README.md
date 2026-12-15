# Transport setup

Install each adapter in the same environment as MEDRE. A persistent tool uses
`medre adapters install ALIAS`; a deployment project uses its locked dependency
selection. Adapter repositories own the per-transport setup guides: each guide
covers the account, device, or profile you need before creating a route.

Follow the setup guide for your adapter, then use
[Getting Started](../getting-started.md#4-choose-which-conversations-to-connect)
to connect its conversations with another transport.

| Adapter                                                                 | Route context                                  | Setup guide                                                                                           |
| ----------------------------------------------------------------------- | ---------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| [Bitchat](https://github.com/jeremiah-k/medre-adapter-bitchat)          | Public mesh channel, typically `#mesh`         | [Bitchat setup](https://github.com/jeremiah-k/medre-adapter-bitchat#set-up-a-bridge)                  |
| [Chatmail](https://github.com/jeremiah-k/medre-adapter-chatmail)        | Profile-local decimal chat ID                  | [Chatmail setup](https://github.com/jeremiah-k/medre-adapter-chatmail/blob/main/docs/setup.md)        |
| [Discord](https://github.com/jeremiah-k/medre-adapter-discord)          | Channel snowflake ID                           | [Discord setup](https://github.com/jeremiah-k/medre-adapter-discord/blob/main/docs/setup.md)          |
| [IRC](https://github.com/jeremiah-k/medre-adapter-irc)                  | Configured channel, such as `#medre`           | [IRC setup](https://github.com/jeremiah-k/medre-adapter-irc/blob/main/docs/setup.md)                  |
| [LXMF](https://github.com/jeremiah-k/medre-adapter-lxmf)                | LXMF destination hash                          | [LXMF setup](https://github.com/jeremiah-k/medre-adapter-lxmf/blob/main/docs/setup.md)                |
| [Matrix](https://github.com/jeremiah-k/medre-adapter-matrix)            | Canonical room ID, such as `!room:example.org` | [Matrix setup](https://github.com/jeremiah-k/medre-adapter-matrix/blob/main/docs/setup.md)            |
| [MeshCore](https://github.com/jeremiah-k/medre-adapter-meshcore)        | Configured channel or contact                  | [MeshCore setup](https://github.com/jeremiah-k/medre-adapter-meshcore/blob/main/docs/setup.md)        |
| [Meshtastic](https://github.com/jeremiah-k/medre-adapter-meshtastic)    | Channel index, such as `0`                     | [Meshtastic setup](https://github.com/jeremiah-k/medre-adapter-meshtastic/blob/main/docs/setup.md)    |
| [SimpleX Chat](https://github.com/jeremiah-k/medre-adapter-simplexchat) | Profile-local `group:ID` or `contact:ID`       | [SimpleX Chat setup](https://github.com/jeremiah-k/medre-adapter-simplexchat/blob/main/docs/setup.md) |
| [Telegram](https://github.com/jeremiah-k/medre-adapter-telegram)        | Chat ID or `CHAT_ID/TOPIC_ID`                  | [Telegram setup](https://github.com/jeremiah-k/medre-adapter-telegram/blob/main/docs/setup.md)        |
| [XMPP](https://github.com/jeremiah-k/medre-adapter-xmpp)                | Bare room or contact JID                       | [XMPP setup](https://github.com/jeremiah-k/medre-adapter-xmpp/blob/main/docs/setup.md)                |

## Session prototype

[Session](https://github.com/jeremiah-k/medre-adapter-session) is a prototype
adapter, not a released distribution. Its
[Session setup](https://github.com/jeremiah-k/medre-adapter-session/blob/main/docs/setup.md)
page is a prototype guide and may change without a release.

## Source installs

All curated adapters have published distributions. Prefer the compatible
released packages for normal deployments; use an explicit pinned source
install when intentionally qualifying unreleased work. Select compatible
core and adapter revisions in a
[locked deployment project](../adapter-installation.md#recommended-one-locked-deployment-project-per-bridge).
The links above follow the owning repositories' main branches; consult the
release tag for the version actually installed when configuration differs.

Use `medre adapters list` to inspect the installed adapters. A generated
`medre config sample` includes their SDK-free fakes. A fake smoke test checks
routing and evidence locally; validate native delivery from an independent
recipient before relying on a bridge. See the
[transport profiles](../../spec/transport-profiles/README.md) for capabilities
and [SDK parity](../../dev/adapter-sdk-parity.md) for qualification boundaries.
Adapter internals pages are indexed under
[transport internals](../../dev/transport-internals/README.md).
