# MEDRE Example Configurations

Reference YAML configs for common medre setups. Copy one, fill in your
credentials, and run `medre run --config <path>`.

| Config File                               | Purpose                                            | Adapters                                    | Requires Hardware/Network    | Notes                                                                                                                                                              |
| ----------------------------------------- | -------------------------------------------------- | ------------------------------------------- | ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `fake-bridge-smoke.yaml`                  | Cross-adapter event routing with zero dependencies | Fake Matrix, Fake Meshtastic, Fake MeshCore | No                           | Start here to validate routing logic in CI or local dev                                                                                                            |
| `fake-multi-adapter.yaml`                 | Four radio/Matrix transports as fake adapters      | Fake Matrix, Meshtastic, MeshCore, LXMF     | No                           | Four-provider dev/CI example; no SDK dependencies                                                                                                                  |
| `fake-retry-smoke.yaml`                   | Config-driven retry for transient failures         | Fake Matrix, Fake Meshtastic                | No                           | Demonstrates the `retry` worker and per-route retry policy                                                                                                         |
| `matrix.yaml`                             | Single Matrix adapter (plaintext or E2EE)          | Matrix                                      | Yes (homeserver)             | Copy and adjust for your bot account                                                                                                                               |
| `meshtastic-serial.yaml`                  | Single Meshtastic adapter over USB-serial          | Meshtastic                                  | Yes (radio)                  | Most common setup for a dedicated node                                                                                                                             |
| `live-matrix-meshtastic.yaml`             | Live Matrix ↔ Meshtastic bridge                    | Matrix + Meshtastic                         | Yes (homeserver + radio)     | **Start here for live bring-up.** Canonical real-device bridge config. Routes use explicit targeting: `source_room`, `dest_room`, `source_channel`, `dest_channel` |
| `live-matrix-meshtastic-channel-map.yaml` | Multi-channel Matrix ↔ Meshtastic bridge           | Matrix + Meshtastic                         | Yes (homeserver + radio)     | Maps channel contexts 0-2 via `context_map`; extendable with more entries                                                                                          |
| `docker-matrix-bridge.yaml`               | Real Matrix SDK against Docker Synapse             | Real Matrix, Fake Meshtastic                | Docker Synapse               | SDK-boundary validation; not for direct `medre run`                                                                                                                |
| `docker-meshtastic-bridge.yaml`           | Real Meshtastic SDK against Docker meshtasticd     | Real Meshtastic, Fake Matrix                | Docker meshtasticd           | SDK-boundary validation; tests TCP interface                                                                                                                       |
| `docker-bridge-smoke.yaml`                | Real Matrix + real Meshtastic in Docker            | Real + Fake Matrix, Real + Fake Meshtastic  | Docker Synapse + meshtasticd | Full SDK-boundary smoke; credentials are placeholders                                                                                                              |
| `lxmf-receiver.yaml`                      | Minimal LXMF receiver template                     | LXMF                                        | Yes (LXMF hardware)          | Minimal template — LXMF receiver, requires `storage_path` via env                                                                                                  |
| `lxmf-sender.yaml`                        | Minimal LXMF sender template                       | LXMF                                        | Yes (LXMF hardware)          | Minimal template — LXMF sender, requires `storage_path` via env                                                                                                    |
| `meshcore-lab.yaml`                       | Minimal MeshCore TCP template                      | MeshCore                                    | Yes (MeshCore TCP)           | Minimal template — MeshCore TCP, requires `host` via env                                                                                                           |
| `meshcore-tbeam.yaml`                     | Minimal MeshCore BLE template                      | MeshCore                                    | Yes (MeshCore BLE)           | Minimal template — MeshCore BLE, requires `ble_address` via env                                                                                                    |

## Quick Start

The fake adapters ship as separate distributions. Install the SDK-free
compatibility set once per checkout with `medre dev sync` (see
`docs/dev/environment.md`); until then the loader reports the config's
transport groups as unknown.

```bash
# 1. No hardware? Validate with fake adapters:
medre run --config examples/configs/fake-bridge-smoke.yaml

# 2. Have a Matrix bot and a Meshtastic radio? Use the live bridge:
cp examples/configs/live-matrix-meshtastic.yaml my-bridge.yaml
# Populate Matrix credentials via the sidecar auth command:
medre adapter matrix auth login --homeserver https://matrix.example.com --user @bot:example.com
# Then edit my-bridge.yaml — fill in room IDs, serial port, channel indexes
medre run --config my-bridge.yaml
```

> **Note:** `medre adapter matrix auth login` authenticates against the homeserver
> and saves credentials to the Matrix sidecar JSON file; it never prints the
> token. Accepted flags are `--homeserver`, `--user`, `--password`,
> `--password-stdin`, `--oauth`, `--client-id`, `--adapter-id`, and
> `--reset-cross-signing`; run it with `--help` for the full flag reference.
> See `docs/ops/configuration.md` for full credential handling guidance.

MEDRE uses a boring subset of YAML: explicit mappings and lists only. No
anchors, aliases, merge keys, or custom tags are supported. Quote
values that YAML could misread — Matrix room IDs (`"!room:server"`), MXIDs
(`"@user:server"`), channel IDs where string semantics matter (`"0"`), and
path placeholders like `"{state}/medre.sqlite"`.

For a sample containing every installed provider, run `medre config sample`.
XMPP, Chatmail, and SimpleX native configuration examples and profile setup
commands are in the [transport setup guides](../../docs/ops/transport-setup/README.md).
