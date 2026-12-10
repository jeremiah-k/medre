# Transport setup

Install each adapter in the same environment as MEDRE. A persistent tool uses
`medre adapters install ALIAS`; a deployment project uses its locked dependency
selection. Each guide covers the account, device, or profile you need before
creating a route.

Follow **Before you begin**, **Set up**, and **Verify** for your adapter. When
both connections are ready, use [Getting Started](../getting-started.md#4-choose-which-conversations-to-connect)
to connect their conversations.

| Adapter                        | Prepare                                                             | Room, chat, or channel value                   |
| ------------------------------ | ------------------------------------------------------------------- | ---------------------------------------------- |
| [Chatmail](chatmail.md)        | Dedicated account and accepted chats                                | Profile-local decimal chat ID                  |
| [IRC](irc.md)                  | Repository checkout, TLS account with SASL, and configured channels | Configured channel, such as `#medre`           |
| [LXMF](lxmf.md)                | Reticulum configuration and persistent identity                     | LXMF destination hash                          |
| [Matrix](matrix.md)            | Dedicated account, joined rooms, optional E2EE                      | Canonical room ID, such as `!room:example.org` |
| [MeshCore](meshcore.md)        | Companion node, contacts and channels                               | Configured channel or contact                  |
| [Meshtastic](meshtastic.md)    | Serial, TCP or BLE node and radio channels                          | Channel index, such as `0`                     |
| [SimpleX Chat](simplexchat.md) | Dedicated profile and active conversations                          | Profile-local `group:ID` or `contact:ID`       |
| [XMPP](xmpp.md)                | TLS account, allowed MUC rooms and peers                            | Bare room or contact JID                       |

Use `medre adapters` to inspect the installed adapters. A generated
`medre config sample` includes their SDK-free fakes. A fake smoke test checks
routing and evidence locally; validate native delivery from an independent
recipient before relying on a bridge. See the
[transport profiles](../../spec/transport-profiles/README.md) for capabilities
and [SDK parity](../../dev/adapter-sdk-parity.md) for qualification boundaries.
Adapter internals behind these guides are indexed under
[transport internals](../../dev/transport-internals/README.md).

## Source evaluation

Use pinned source installs for Telegram, Discord, and Bitchat. Select
compatible core and adapter revisions in a
[locked deployment project](../adapter-installation.md#recommended-one-locked-deployment-project-per-bridge).

| Adapter                                                                                  | Prepare                                                                   | Route context                          |
| ---------------------------------------------------------------------------------------- | ------------------------------------------------------------------------- | -------------------------------------- |
| [Bitchat](https://github.com/jeremiah-k/medre-adapter-bitchat/blob/main/docs/BACKEND.md) | A qualified LitChat headless executable and Bluetooth access for live BLE | Public mesh channel, typically `#mesh` |
| [Discord](https://github.com/jeremiah-k/medre-adapter-discord/blob/main/docs/setup.md)   | Bot token, message-content intent, and an allowed guild text channel      | Channel snowflake ID                   |
| [Telegram](https://github.com/jeremiah-k/medre-adapter-telegram/blob/main/docs/setup.md) | Bot token and an allowed chat or forum topic                              | Chat ID or `CHAT_ID/TOPIC_ID`          |
