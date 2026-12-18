# Running MEDRE with Docker

Published images are hosted at `ghcr.io/jeremiah-k/medre` as a public package
(anonymous pulls require no authentication). Each image contains MEDRE core and
all eleven built-in adapters from core's compatibility manifest (`matrix` with
E2EE, `meshtastic`, `meshcore`, `lxmf`, `xmpp`, `chatmail`, `simplexchat`,
`telegram`, `discord`, `bitchat`, and `irc`) together with their SDK
dependencies. No `medre adapters install` step and no host Python installation
are needed when running MEDRE in Docker.

Official published images currently target **`linux/amd64`** only. On other
architectures such as `linux/arm64`, build locally from a source checkout (see
[Build from source](#build-from-source)).

The persistent `/data` volume holds databases, profiles, keys, media, and logs.
The host config file is bind-mounted read-only at `/data/config.yaml`, separate
from the named volume. Installing Python packages into `/data` is unsupported:
changing packages means pulling or building a new image and recreating the
container. Updating bridge configuration needs only a container recreation.

## Quickstart

Docker Engine and Docker Compose v2 or newer on `linux/amd64` are required. No
repository clone, `make`, or host Python environment is needed.

### 1. Create `compose.yaml`

Create a private deployment directory and save the following `compose.yaml`:

```yaml
services:
  medre:
    image: ${MEDRE_IMAGE:-ghcr.io/jeremiah-k/medre:latest}
    restart: unless-stopped
    init: true
    stop_grace_period: 40s
    read_only: true
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    tmpfs:
      - /tmp:mode=1777,size=128m
    volumes:
      - medre-data:/data
      - type: bind
        source: ${MEDRE_CONFIG:-./config.yaml}
        target: /data/config.yaml
        read_only: true
        bind:
          create_host_path: false
    env_file:
      - .env
    environment:
      MEDRE_HOME: /data
volumes:
  medre-data:
```

To pin a specific release instead of `latest`, set
`MEDRE_IMAGE=ghcr.io/jeremiah-k/medre:VERSION` (or a `@sha256:...` digest) in
the shell environment or directly in `compose.yaml`.

### 2. Create `.env` for runtime secrets

Pass credentials through `MEDRE_ADAPTER__<TOKEN>__<FIELD>` overrides instead of
storing plaintext tokens in `config.yaml`. `<TOKEN>` is the uppercased,
normalized `adapter_id` (non-alphanumeric characters become `_`, consecutive
underscores collapse); see
[environment variable overrides](configuration.md#environment-variable-overrides).

Create a private `.env` file alongside `compose.yaml` (keep it empty if you are
starting with the offline sample config):

```bash
( umask 077; touch .env )
```

Example `.env` entries for live adapters:

```dotenv
# Keep private (chmod 600 .env) and outside version control.
# Token matches uppercased adapter_id (for example bot -> BOT, irc-bridge -> IRC_BRIDGE).
MEDRE_ADAPTER__BOT__ACCESS_TOKEN=<matrix-access-token>
MEDRE_ADAPTER__IRC_BRIDGE__SASL_PASSWORD=<irc-sasl-password>
```

For adapters defined in `config.yaml` that require a secret field (such as
Matrix `access_token` without a credential sidecar), keep a nonempty,
non-secret placeholder (for example `"override-via-env"`) in YAML because YAML
validation runs before environment overrides are applied.

Keep host-only `MEDRE_CONFIG` paths out of `.env` when `.env` is loaded via
`env_file`: setting `MEDRE_CONFIG` inside the container overrides the mounted
`/data/config.yaml` path. Pass `MEDRE_CONFIG=/absolute/path/config.yaml` on the
host command line instead if your config lives elsewhere.

### 3. Pull, verify, and start

```bash
docker compose pull
# Create a safe fake-route sample without overwriting an existing config:
( umask 077; set -C; docker run --rm ghcr.io/jeremiah-k/medre:latest config sample > config.yaml )
docker compose run --rm medre config check
docker compose run --rm medre adapters
docker compose up -d
docker compose logs -f --tail=100
```

Replace the sample `config.yaml` with a reviewed live configuration before
connecting real transports. The Compose file sets `create_host_path: false`, so
Docker refuses a missing config file instead of silently creating an empty
directory at `./config.yaml`.

Stop or tear down the stack without removing persistent state:

```bash
docker compose stop
docker compose down # removes container and network; retains medre-data
```

## Interactive configuration and diagnostics

The same guided wizards from [Getting Started](getting-started.md) and
[Guided Configuration](guided-configuration.md) run directly inside the
container image.

Because `compose.yaml` requires `./config.yaml` to exist and mounts it
read-only, create a brand-new configuration with `docker run` mounting the
current directory at `/work` (running as your host UID and GID so the created
files are owned by you):

```bash
docker run --rm -it --user "$(id -u):$(id -g)" -v "$PWD:/work" \
  ghcr.io/jeremiah-k/medre:latest \
  config native --transport matrix --adapter-id bot --output /work/matrix.yaml

docker run --rm -it --user "$(id -u):$(id -g)" -v "$PWD:/work" \
  ghcr.io/jeremiah-k/medre:latest \
  config native --transport meshtastic --adapter-id node \
  --config /work/matrix.yaml --output /work/connections.yaml

docker run --rm -it --user "$(id -u):$(id -g)" -v "$PWD:/work" \
  ghcr.io/jeremiah-k/medre:latest \
  config bridge --config /work/connections.yaml --output /work/config.yaml
```

If you prefer keeping tokens in `.env`, do not remove required secret fields
from `config.yaml`: YAML validation runs before environment overrides are
applied, so an omitted or empty required secret (such as Matrix `access_token`
when no credential sidecar is used) fails `config check` even when `.env` sets
`MEDRE_ADAPTER__BOT__ACCESS_TOKEN`. Keep a nonempty, non-secret placeholder
value in `config.yaml` (for example `"override-via-env"`) for required secrets
and define the matching `MEDRE_ADAPTER__<TOKEN>__<FIELD>` entries in `.env`;
environment overrides replace the placeholder at load time and are validated by
`config check`.

Once `config.yaml` exists, run read-only Compose checks against the mounted
`/data/config.yaml` and `.env`:

```bash
docker compose run --rm medre config check
docker compose run --rm medre routes plan
docker compose run --rm medre diagnostics
```

`medre diagnostics` prints a read-only build-time snapshot without starting
adapters. Passing `--refresh-health` starts a second MEDRE runtime briefly to
probe live adapter health. For single-client transports such as a Meshtastic
`websocket_url` (where a second client displaces the running connection and
reconnect loops can displace each other) or exclusive serial/BLE links, stop
the running service before probing and start it again afterward:

```bash
docker compose stop medre
docker compose run --rm medre diagnostics --refresh-health
docker compose start medre
```

To revise an existing configuration interactively through Compose without
overwriting `config.yaml` in place:

```bash
docker compose run --rm -it --user "$(id -u):$(id -g)" -v "$PWD:/work" \
  medre config bridge --config /data/config.yaml --output /work/revised.yaml
```

## What works in Docker

| Transport category                                                                                                  | Docker behavior                                                                                                                                                              |
| ------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Network and chat transports (Matrix, Telegram, Discord, IRC, XMPP, Chatmail, SimpleX, Meshtastic/MeshCore/LXMF TCP) | Works out of the box with standard container networking. Inside the container, `localhost` refers to the container itself, not the host.                                     |
| USB serial radios (Meshtastic, MeshCore, LXMF over USB)                                                             | Linux hosts only. Map a stable `/dev/serial/by-id/...` path with `--device` or Compose `devices:` and add the host serial GID via `group_add:`. No `--privileged` is needed. |
| Bluetooth / BLE (Meshtastic BLE, MeshCore BLE, Bitchat)                                                             | Linux hosts only. Bind-mount `/run/dbus/system_bus_socket:ro`, pair on the host with BlueZ, and allow container UID 1000 in host D-Bus policy.                               |

Bitchat note: the image does not provide the LitChat headless executable
required for live Bitchat. Supply the LitChat 0.2.0 release binary inside the
container, or mount it, and set `backend_command` to its path.

Docker Desktop on macOS and Windows does not pass through Linux USB serial
devices or host BlueZ D-Bus sockets; use TCP gateways or a native installation
for USB/BLE radios on those platforms.

Architecture note: published images on `ghcr.io/jeremiah-k/medre` are currently
`linux/amd64` only. On `linux/arm64` hosts (such as Raspberry Pi or Apple
Silicon), build locally from source (see [Build from source](#build-from-source)).

## Runtime identity, permissions, and state

The container process runs as UID/GID `1000:1000` by default, with a read-only
root filesystem, a temporary `/tmp`, dropped Linux capabilities, and a
persistent named volume (`medre-data:/data`).

`config sample` (with `umask 077`), `config native`, and `config bridge` create
files with `0600` (owner-only) permissions. If your host user's UID is 1000, the
container can read `config.yaml` directly. If your host UID differs (or with
user namespace remapping), pick one of these options before running
`docker compose run --rm medre config check`:

- Grant UID 1000 (or the mapped host UID) read access with a file ACL:
  `setfacl -m u:1000:r config.yaml`.
- Grant group read access matching GID 1000 (or another GID added via
  `group_add`): `chown "$USER":1000 config.yaml && chmod 640 config.yaml`.
- Run the container under your host UID/GID with `--user "$(id -u):$(id -g)"`
  (or `user: "${UID:-1000}:${GID:-1000}"` in `compose.override.yaml`). When
  changing the container UID on an existing `medre-data` volume, adjust `/data`
  ownership to match because the image initializes `/data` for `1000:1000`.

Keep `config.yaml`, `.env`, and any Compose overrides containing credentials
private and outside version control. Never place secrets in Dockerfile
arguments.

The image initializes named volume ownership on first use; existing volumes and
bind mounts must already be writable by the container identity. Use `{state}`,
`{data}`, and `{cache}` in config paths so they resolve beneath
`MEDRE_HOME=/data`. Keep SQLite databases, SimpleX and Chatmail profiles, LXMF
identities, and Reticulum configuration there. Avoid storing transport state in
`/tmp` or anonymous container layers.

Before updates, stop MEDRE and back up both the `medre-data` volume and the host
config file selected by `MEDRE_CONFIG` (default `./config.yaml`), along with
`.env` and any local overrides containing credentials. A volume-only backup does
not include the bind-mounted config.

The image runs `medre run` directly and receives SIGTERM through Compose's init
process; Compose allows 40 seconds (`stop_grace_period: 40s`) for runtime
shutdown. Increase this allowance when your runtime or SDK shutdown budget is
longer.

The image defines no generic health probe: offline config validity does not
prove a running Matrix connection, radio link, or remote delivery. Docker
detects process exit, Compose restarts the process, and operational
qualification uses `medre diagnostics` and transport evidence. On Kubernetes,
the Helm chart drives startup, readiness and liveness probes with
`medre probe` against the runtime heartbeat; see [Kubernetes](kubernetes.md).

Container upgrades use images; `medre sources switch`, `medre adapters install`,
and self-upgrade commands manage `uv tool` environments and are not the image's
package manager. Never copy a host venv into the data volume.

## Hardware and service access

Network transports use normal container networking. For services on the Docker
host, use a reachable host address rather than container-local `localhost`.
Expose no inbound ports unless a configured transport explicitly needs them.
Linux host networking can be selected in a local override when discovery or
Reticulum interfaces require it; review its host-access implications.

For serial radios, copy `docker/serial.example.yaml` (or use the snippet below)
into `compose.override.yaml`, set `MEDRE_SERIAL_DEVICE` to an owned stable
`/dev/serial/by-id/...` device, and set `MEDRE_SERIAL_GID` to its host group ID.
The config uses `/dev/medre-radio`. Add explicit device mappings for additional
radios. No privileged container is required.

```yaml
services:
  medre:
    devices:
      - ${MEDRE_SERIAL_DEVICE:?Set an owned serial device path}:/dev/medre-radio
    group_add:
      - ${MEDRE_SERIAL_GID:?Set the host serial device group ID}
```

Bluetooth uses the host's BlueZ service and existing host pairing. Copy
`docker/bluetooth.example.yaml` (or bind-mount
`/run/dbus/system_bus_socket:/run/dbus/system_bus_socket:ro`) into
`compose.override.yaml`; the host D-Bus policy must permit UID 1000.

Docker Desktop does not automatically provide Linux serial devices or host
BlueZ. Prefer TCP gateways or native installation on those platforms. Physical
serial/BLE and live service qualification remain transport-specific; a passing
image smoke test does not replace the hardware lab campaign.

## Release images and updates

Release publications and manual workflow dispatches publish
`ghcr.io/jeremiah-k/medre` tags; pull-request and main pushes only qualify
images and never publish. A tag is available only after successful publication.
If the desired tag does not exist, build locally (below) or dispatch the
workflow for a development tag.

The Docker Image workflow qualifies the complete image on pull requests and
main. On a published release it saves those tested bytes, then publishes them as
`ghcr.io/jeremiah-k/medre:VERSION` through the existing `release` environment.
Canonical public three-component PEP 440 version tags (optionally prefixed by
`v`) match core's project version exactly; alpha, beta, release candidate, and
`.devN` versions must be marked prerelease. A non-prerelease also updates
`latest`. Initial official images target **`linux/amd64`**; other architectures
require qualification before publication. A GitHub release predating this
workflow has no image automatically created. The GHCR package is public;
anonymous pulls require no authentication.

For a development image, run the Docker Image workflow manually. Select its
workflow branch, optionally set `core_ref` to a different core branch, tag, or
full SHA, and choose `dev_tag` (default `dev`; for example `dev-my-feature`).
The build resolves that ref once and qualifies the resulting image, then
publishes both `dev_tag` and `dev_tag-FULL_CORE_SHA` through the same release
environment.

Manual builds cannot choose `latest`, a release tag, or a tag ending in a
full-SHA suffix (reserved for generated provenance tags). Only the workflow
revision derives the allowed publication tags from the event and the resolved
checkout SHA; a selected core checkout cannot grant itself release-tag
authority. PR and main pushes qualify the event SHA; they never publish.

The release environment still authorizes the selected code: qualification is
not a security sandbox for arbitrary untrusted source. Use an image digest for
exact lab qualification; rerunning a build can replace the same SHA-bearing
tag with refreshed system or transitive packages. Adapter refs still come from
that core revision's committed compatibility manifest; no moving adapter
branches are implicitly selected.

To update a standalone Compose deployment to a published release tag:

```bash
MEDRE_IMAGE=ghcr.io/jeremiah-k/medre:VERSION docker compose pull
MEDRE_IMAGE=ghcr.io/jeremiah-k/medre:VERSION docker compose run --rm medre config check
MEDRE_IMAGE=ghcr.io/jeremiah-k/medre:VERSION docker compose up -d
```

From a core checkout using `Makefile`, the equivalent targets are:

```bash
IMAGE=ghcr.io/jeremiah-k/medre:VERSION make pull
IMAGE=ghcr.io/jeremiah-k/medre:VERSION make check
IMAGE=ghcr.io/jeremiah-k/medre:VERSION make run
```

## Build from source

Docker Engine with Buildx, Docker Compose v2 or newer, Git, Make, and Python
3.11+ are required for local builds (for example, to build on `linux/arm64`,
select a subset of adapters, or test local checkouts). No host Python
environment or SDK installation is needed.

The repository's `compose.yaml` defaults to `ghcr.io/jeremiah-k/medre:latest`
for standalone pulls, while `Makefile` sets `IMAGE ?= medre:local` and exports
`MEDRE_IMAGE` so local `make` workflows target the locally built image. Run
these commands from the core checkout:

```bash
make build
# Create a safe fake-route sample without overwriting an existing config:
( umask 077; set -C; docker run --rm --user 1000:1000 medre:local config sample > config.yaml )
make check
make run
make logs
```

`make stop` stops the bridge; `make clean` removes the deployment and network
while retaining `medre-data`. `MEDRE_CONFIG=/absolute/path/config.yaml make run`
selects another host config. For custom images, build first and recreate only
after the build and config check succeed. `make build-nocache` bypasses both
Docker layer reuse and uv cache reuse.

## Adapter and source selection

All eleven built-in adapters from core's compatibility manifest are included by
default, with Matrix E2EE dependencies. Each adapter remains an independently
maintained Python distribution; no adapter-specific Docker release pipeline is
required.

```bash
make build ADAPTERS="matrix meshtastic"
make build ADAPTERS=none                  # core-only CLI
make build SOURCE=index                  # packages from PyPI
make build BUILD_OPTIONS="--sources /absolute/path/sources.yaml"
make build ADAPTERS="matrix meshtastic" \
  BUILD_OPTIONS="--local matrix=../medre-adapter-matrix --local meshtastic=../my-radio-fork"
```

The default `SOURCE=git` installs the **exact committed compatibility revisions**
from core's adapter manifest. This is the coordinated, reviewed source set used
for image qualification. It does not follow adapter main branches. Core is built
from this checkout, including current edits; the image revision label marks a
dirty checkout. A different core checkout or fork builds its own core.

`SOURCE=index` resolves released adapter packages, including declared SDK pins,
against the core being built. It does not promise the same behavior as the Git
compatibility snapshot. Pin index versions in a source catalog when required.
The effective installed versions and Git source records are retained in
`/opt/medre-build.json`; the immutable image digest identifies the deployed
artifact. Rebuilding a floating index selection may resolve newer packages. Base
images and the uv installer are pinned, while Debian security packages are
resolved at build time.

`--sources` uses the existing [source catalog](adapter-installation.md) grammar;
see `docker/sources.example.yaml`. Omit its core entry, since this image always
builds core from its context. Disabled aliases are excluded from `all`. Local
overrides name selected built-in aliases, include uncommitted edits, and install
ordinary wheels, without runtime source mounts or editable imports. Local file
requirements bypass uv's directory wheel cache, including when only Python
source changes. BuildKit receives the explicit local checkout contexts: use
trusted, clean input directories and keep private profiles, keys, and
credentials outside them. Do not assume that the core context's allowlist
applies to named contexts. Never point an adapter context at a parent containing
other projects.

The source catalog is supplied as a BuildKit secret and not copied into the
image. The root build context allowlist excludes `config.yaml`,
`compose.override.yaml`, and `docker/sources.local.yaml`.

Selected source URLs must use public HTTP(S), Git over HTTP(S), or local file
URLs, without userinfo, query strings, or unsupported fragments. Archive
SHA-256 and package subdirectory fragments are supported. The builder refuses
unsafe direct-source metadata, including transitive direct sources, before
copying the runtime environment; verification repeats that check in the
installed image.

Keep credentials out of URL paths, wheel contents, source trees, and build
inputs as well. Host Git credentials are not forwarded. For private adapter
development, use an explicit trusted local checkout context.

Native SDK assets, including SimpleX's SQLite library, are resolved and
initialized during the build. Image verification exercises native
initialization without contacting chat services. No operator identities or
database profiles are retained in the image.

Use `make verify` to inspect installed adapters and perform the offline SimpleX
native-library check, comparing actual packages and direct-source records with
the build report. Official image qualification also checks every committed
adapter revision and a terminal runtime/adapter shutdown snapshot. This is
installation and fake-runtime evidence, not proof of service authentication,
encryption interoperability, or RF delivery.

## Prepare a Docker bridge example

The two source-tree `examples/configs/docker-*-bridge.yaml` files are
SDK-boundary test templates, not ready-to-run deployment configs. Compose
bind-mounts the YAML unchanged, and MEDRE rejects unresolved `${VAR}`
placeholders. A Compose `env_file` does not resolve them. With the relevant test
service already running in a core checkout, make a new private copy (do not
overwrite existing bridge state):

```bash
( umask 077; set -C; cat examples/configs/docker-matrix-bridge.yaml > config.yaml )
# Or use examples/configs/docker-meshtastic-bridge.yaml instead.
```

Edit the private copy with a YAML-aware editor. For the Matrix example, replace
`${MEDRE_HOMESERVER}`, `${MEDRE_USER_ID}`, `${MEDRE_ACCESS_TOKEN}`, and both
occurrences of `${MEDRE_ROOM_ID}` with concrete YAML string values. For the
Meshtastic example, replace `${MESHTASTIC_HOST}` with the daemon's reachable
host name or IP. In the container, `localhost` refers to the container itself,
not the host or another service; use a reachable address on the configured
network. Keep credentials out of command history and version control. Use proper
YAML quoting for values containing special characters. Alternatively, remove the
placeholders and use supported MEDRE environment overrides for adapter fields,
retaining concrete route selectors in YAML.

Run `make check` before `make run` (select another private file via
`MEDRE_CONFIG=/absolute/path/config.yaml` on both commands if needed). The
original integration tests construct their configs programmatically; these
examples do not reproduce their qualification evidence by themselves.
