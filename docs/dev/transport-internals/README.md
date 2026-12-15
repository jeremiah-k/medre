# Transport internals

Per-transport adapter internals pages live in the adapter repositories. Each
page covers adapter construction against internal APIs, startup and shutdown
sequences, queue and packet diagnostics, and test harnesses. Operator setup
lives in each adapter's setup guide (see the
[transport setup index](../../ops/transport-setup/README.md)); the normative
contracts live in the
[transport profiles](../../spec/transport-profiles/README.md).

| Transport                                                                                                      | Internals page                                                                                      |
| -------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| [Matrix](https://github.com/jeremiah-k/medre-adapter-matrix/blob/main/docs/dev/transport-internals.md)         | Device identity and crypto store, validation harnesses, Classic Sync durability                     |
| [Meshtastic](https://github.com/jeremiah-k/medre-adapter-meshtastic/blob/main/docs/dev/transport-internals.md) | Connection modes, manual adapter wiring, startup/shutdown, queue diagnostics, packet classification |
| [MeshCore](https://github.com/jeremiah-k/medre-adapter-meshcore/blob/main/docs/dev/transport-internals.md)     | BLE session handling, connection modes, manual wiring, startup/shutdown, outbound delivery          |
| [LXMF](https://github.com/jeremiah-k/medre-adapter-lxmf/blob/main/docs/dev/transport-internals.md)             | Reticulum object conversion, delivery threading, router shutdown ownership                          |

Transports without an internals page keep all of their guidance in their
adapter's setup guide and the transport profile.
