# Running MEDRE on Kubernetes

The Helm chart at `deploy/helm/medre` in the MEDRE source checkout deploys one
bridge per release: a single-replica `StatefulSet` with one writable state
directory, restricted Pod Security settings, and probes driven by MEDRE's
runtime heartbeat. The chart is not published to a chart repository. Clone the
repository and install from the checkout directory, as the quick start below
shows; the offline checks (`make k8s-render`, `make k8s-validate`) need only
Docker and uv.

The chart requires an explicit `image.tag` or `image.digest` and never falls
back to the chart's appVersion tag. No published MEDRE image contains the
`medre probe` command at the time of writing, so select an image built from a
MEDRE release that includes `medre probe`; images built from earlier releases
cannot satisfy the probes.

## When Kubernetes fits

Kubernetes suits bridges that talk to the network only: chat-to-chat bridges
(Matrix, XMPP, IRC, Discord, Telegram, Chatmail, SimpleX) and bridges to
network-attached or virtual radio nodes (Meshtastic over TCP or WebSocket,
MeshCore over TCP including openHop virtual companions, LXMF over a Reticulum
TCP interface). Running one Helm release per bridge isolates state, secrets,
and rollout history per community or per radio gateway.

Bridges that need local hardware do not fit a scheduled pod: USB serial
radios, BLE radios (including Bitchat), and local RNode hardware need a
specific node, char devices or a host Bluetooth stack, and relaxed Pod
Security. Run those bridges natively, with [Docker](docker.md), or put a TCP
gateway in front of the radio and bridge to the gateway.

## What the automated cluster test proves

The repository's cluster test runs on kind with the repository's fake
adapters. It proves chart rendering, scheduling under the restricted Pod
Security Standard, persistence across a config-triggered pod replacement, the
probe fence after an in-pod container restart, ordered replacement, graceful
termination, scale to zero, and restore, using the `ReadWriteOnce` fallback.
It does not exercise live external services, real adapters or radios,
`ReadWriteOncePod` exclusivity (no driver in that test supports it), or a
dependency outage without a liveness restart. Qualify those areas against the
chosen cluster, storage class, and transports before production use.

## Quick start

The quick start deploys a Matrix-to-Matrix bridge for a single operator,
Alice. Three files describe the deployment: a values file for Helm, the MEDRE
bridge configuration, and an environment file that becomes a Kubernetes
Secret. Run the commands from the checkout root. These exact values and
config render cleanly: the chart's schema and the repository's
pinned-container render pass on them, and `make k8s-render` re-checks the
chart offline without a cluster.

`alice-values.yaml`:

```yaml
# The tag placeholder stands for a released image tag or digest whose image
# contains the `medre probe` command. The chart rejects an empty pin.
image:
  tag: "replace-me"

config:
  create: true
  key: config.yaml

envFromSecrets:
  - name: alice-bridge-secrets
    optional: false
```

`alice-config.yaml` (see the [configuration reference](configuration.md) and
the [transport setup](transport-setup/README.md) guides for other transports):

```yaml
runtime:
  name: alice
  shutdown_timeout_seconds: 10
  limits:
    shutdown_drain_timeout_seconds: 10

logging:
  level: INFO
  format: json

storage:
  backend: sqlite
  path: "{state}/medre.sqlite"

# The token fields below are replaced in the container by the
# MEDRE_ADAPTER__HOME__ACCESS_TOKEN and MEDRE_ADAPTER__REMOTE__ACCESS_TOKEN
# environment variables that arrive from the Kubernetes Secret through
# envFrom. Keep non-secret placeholder strings here, never real tokens.
adapters:
  matrix:
    home:
      enabled: true
      homeserver: "https://matrix-a.example.invalid"
      user_id: "@alice-bot:matrix-a.example.invalid"
      access_token: "wired-from-secret"
      room_allowlist:
        - "!alice-team:matrix-a.example.invalid"
      encryption_mode: plaintext
    remote:
      enabled: true
      homeserver: "https://matrix-b.example.invalid"
      user_id: "@alice-bot:matrix-b.example.invalid"
      access_token: "wired-from-secret"
      room_allowlist:
        - "!alice-team:matrix-b.example.invalid"
      encryption_mode: plaintext

routes:
  alice_bridge:
    source_adapters:
      - home
    dest_adapters:
      - remote
    directionality: bidirectional
    enabled: true
```

`alice-secrets.env` (mode 600, never committed):

```text
MEDRE_ADAPTER__HOME__ACCESS_TOKEN=replace-with-home-token
MEDRE_ADAPTER__REMOTE__ACCESS_TOKEN=replace-with-remote-token
```

Create the namespace and the Secret, then install from the checkout:

```bash
kubectl create namespace medre-alice
kubectl create secret generic alice-bridge-secrets \
  --namespace medre-alice \
  --from-env-file=alice-secrets.env
helm upgrade --install alice deploy/helm/medre \
  --namespace medre-alice \
  --set-file config.inline=alice-config.yaml \
  --values alice-values.yaml
```

The release name `alice` produces the StatefulSet `alice-medre`, the pod
`alice-medre-0`, the claim `alice-medre-data`, and the chart-managed
ConfigMap `alice-medre-config`.

Verify after the rollout:

```bash
kubectl get statefulset alice-medre --namespace medre-alice
kubectl exec --namespace medre-alice statefulset/alice-medre \
  -- medre probe readiness --json
kubectl exec --namespace medre-alice statefulset/alice-medre \
  -- medre paths
```

`medre probe readiness --json` prints the structured verdict (`ok`, `code`,
`reason`, phase, and counts) with exit code 0 on success, 1 on a failed
check, and 2 on usage errors. `medre paths` shows the resolved state
directory (`/data/state`) and the mounted configuration
(`/etc/medre/config.yaml`).

Operators who prefer static manifests or Kustomize can render the same
release without installing Helm-managed state:

```bash
helm template alice deploy/helm/medre \
  --namespace medre-alice \
  --set-file config.inline=alice-config.yaml \
  --values alice-values.yaml > alice-rendered.yaml
kubectl apply --namespace medre-alice --filename alice-rendered.yaml
```

The rendered output carries the same `checksum/config` annotation, so a
re-render with a changed config still rolls the pod on re-apply. Helm no
longer tracks the release after `helm template`, so later changes also go
through render and apply.

## One release per bridge

The chart limits `replicaCount` to 0 or 1 in its schema and fails the render
on any other value: MEDRE keeps its SQLite database in WAL mode and adapter
file-lock leases in one state directory, and a second writer corrupts both.
The `StatefulSet` uses `OrderedReady` for routine replacement. If the
node is unreachable, confirm that the old MEDRE process has stopped or
fence the node before replacing the pod. Force deletion removes the API
object without waiting for confirmation that the process is gone.

Keep one Helm release per bridge, with its own claim, config, and Secret.
Never scale a release above one replica, and never point two releases or a
maintenance job at one claim. Radio transports make this a protocol
requirement, not only a storage one: a Meshtastic node evicts its existing
client when a second client connects, and an openHop companion evicts its
prior client the same way.

## Storage

The claim holds the whole MEDRE home directory at `/data`: the SQLite
database, adapter state (Matrix E2EE store, LXMF identity and router state,
Chatmail accounts, SimpleX profiles), and the Reticulum profile. Set
`persistence.size` and, when the cluster has more than one storage class,
`persistence.storageClass` explicitly.

The default access mode is `ReadWriteOncePod`, which restricts the claim to
one pod where the installed CSI driver supports it. `ReadWriteOnce` is the
documented fallback for single-owner setups such as kind; it permits several
pods on one node, so keep other releases and maintenance jobs off a
`ReadWriteOnce` claim by convention. The schema and the template reject
`ReadWriteMany` and `ReadOnlyMany`: MEDRE needs a POSIX filesystem with a
single writer, and network filesystems corrupt SQLite WAL shared-memory
locks and adapter file-lock leases.

Verify file ownership and SQLite locking on the chosen storage class before
production use: the chart sets `fsGroup: 1000` with
`fsGroupChangePolicy: OnRootMismatch`, and the cluster test verifies
ownership on kind's local storage, but no automated test can speak for an
operator's driver.

The claim carries the `helm.sh/resource-policy: keep` annotation by default
(`persistence.keepOnDelete: true`), so `helm uninstall` leaves the state
behind. To reattach existing state, create or reuse a claim that holds the
state directory and install with `persistence.existingClaim` set to its
name. Delete the claim explicitly after a verified backup when retiring a
release.

## Secrets and files

Adapter credentials travel through the environment only. Put
`MEDRE_ADAPTER__<TOKEN>__<FIELD>` variables into a Secret and list the Secret
under `envFromSecrets`; the pod receives them through `envFrom`, and the
values in the MEDRE config stay placeholders. Any controller that produces
standard Secret objects fits this path. Helm stores `config.inline` and
`env` in release metadata. Keep
credentials out of those values, including when the chart creates a Secret
for the config file.

File-shaped inputs such as an IRC CertFP certificate and key, a private CA
bundle for a Meshtastic WebSocket connection, or a Reticulum profile input
belong in Secrets mounted read-only through `secretFiles`; the LXMF example
mounts the profile input under `/etc/medre/secrets` and seeds the live
profile on the claim from it, because Reticulum writes storage and caches
beside its config file and a read-only mount cannot hold them. Set
restrictive file permissions and verify that the container user can read
the files through the selected pod group.

The MEDRE configuration itself mounts read-only at `/etc/medre/config.yaml`
from either a chart-managed object (`config.create: true` with
`config.inline`) or an existing ConfigMap or Secret
(`config.existingName`). MEDRE reads its configuration once at startup, so
editing the mounted file does not change a running bridge. The chart works
around that by annotating the pod with `checksum/config`, which changes when
the inline config changes and rolls the bridge in ordered fashion on the next
`helm upgrade`. With an external ConfigMap or Secret, restart the workload
explicitly after editing it:

```bash
kubectl rollout restart statefulset/alice-medre --namespace medre-alice
```

Helm rollback restores the previous workload configuration. It leaves
database changes in place and does not restore external Secrets. Check
data compatibility and the selected claim before reverting an image or
configuration.

## Stateful adapter provisioning

Some adapters keep one-time state on the claim that only their own CLI can
create: Matrix E2EE keys and the credential sidecar, Chatmail accounts, and
SimpleX profiles. Provision that state against the claim with the bridge
scaled to zero, so only one process ever touches it:

1. Scale the release to zero and wait for termination:

   ```bash
   helm upgrade alice deploy/helm/medre \
     --namespace medre-alice \
     --set replicaCount=0 \
     --reuse-values
   kubectl wait --for=delete pod/alice-medre-0 \
     --namespace medre-alice --timeout=120s
   ```

   Continue only after the bridge pod has terminated. If it was already
   deleted before `kubectl wait` began, verify that `kubectl get pod
alice-medre-0 --namespace medre-alice --ignore-not-found` succeeds and
   prints no pod. An API or authorization error is not evidence of deletion.
   If the wait times out, resolve ownership before attaching the claim to
   the maintenance pod. Never force-delete to bypass this check.

2. Save the following as `alice-maintenance.yaml`. Use the same image,
   claim, config, and Secret as the bridge:

   ```yaml
   apiVersion: v1
   kind: Pod
   metadata:
     name: alice-maintenance
     namespace: medre-alice
   spec:
     restartPolicy: Never
     automountServiceAccountToken: false
     securityContext:
       runAsNonRoot: true
       runAsUser: 1000
       runAsGroup: 1000
       fsGroup: 1000
       fsGroupChangePolicy: OnRootMismatch
       seccompProfile:
         type: RuntimeDefault
     containers:
       - name: maintenance
         # Pin a released image tag or digest from the same source as the
         # bridge image; replace the placeholder before applying.
         image: ghcr.io/jeremiah-k/medre:replace-me
         command: ["sleep", "86400"]
         env:
           - name: MEDRE_HOME
             value: /data
           - name: MEDRE_CONFIG
             value: /etc/medre/config.yaml
         securityContext:
           allowPrivilegeEscalation: false
           readOnlyRootFilesystem: true
           capabilities:
             drop: ["ALL"]
         envFrom:
           - secretRef:
               name: alice-bridge-secrets
         volumeMounts:
           - name: data
             mountPath: /data
           - name: config
             mountPath: /etc/medre
             readOnly: true
           - name: tmp
             mountPath: /tmp
     volumes:
       - name: data
         persistentVolumeClaim:
           claimName: alice-medre-data
       - name: config
         configMap:
           name: alice-medre-config
       - name: tmp
         emptyDir: {}
   ```

3. Start the pod and open a shell:

   ```bash
   kubectl apply -f alice-maintenance.yaml
   kubectl wait --for=condition=Ready pod/alice-maintenance \
     --namespace medre-alice --timeout=120s
   kubectl exec -it alice-maintenance --namespace medre-alice -- /bin/sh
   ```

   The manifest above matches the quick-start ConfigMap and default claim.
   For an existing or Secret-backed configuration, use the actual claim,
   config volume source, config key, image (including pull secrets), UID/GID,
   and adapter Secret mounts from your bridge. Do not mount the heartbeat
   volume or start `medre run` in this maintenance pod.

   Run the adapter's provisioning commands inside that pod, following the
   [transport setup](transport-setup/README.md) guides. The commands come
   from the installed adapter distributions through the `medre adapter`
   namespace. For example, the Matrix guide provisions credentials with
   `medre adapter matrix auth login`, and the Chatmail guide uses
   `medre adapter chatmail init` and `medre adapter chatmail join`. Supply
   secrets through the environment, not command lines or files in the
   config.

4. Delete the maintenance pod and scale the release back:

   ```bash
   kubectl delete pod alice-maintenance --namespace medre-alice \
     --wait=true --timeout=120s
   helm upgrade alice deploy/helm/medre \
     --namespace medre-alice \
     --set replicaCount=1 \
     --reuse-values
   ```

Never run the maintenance pod while the bridge pod runs, and never run two
maintenance pods against one claim.

## Sidecars

`extraContainers` adds sidecars that share the pod's network namespace, so
MEDRE reaches them on loopback. The MeshCore example co-locates an openHop
virtual companion and points the adapter at `127.0.0.1:5001`; a Reticulum
`rnsd` sidecar fits the same pattern for LXMF. Give each sidecar the same
restricted security posture the chart applies to the MEDRE container, and
pin its image reference. The chart renders sidecars and validates the render,
but the automated cluster test does not exercise a sidecar.

## Probes

The chart runs `medre probe` inside the pod against the runtime heartbeat on
`/run/medre/runtime.json`. The probe is read-only and loads no adapters,
SDKs, config, or storage. Three modes measure three different signals:

| Probe     | Passes when                                                                           | Chart defaults                                  |
| --------- | ------------------------------------------------------------------------------------- | ----------------------------------------------- |
| startup   | Fresh `running` heartbeat from the current run with at least one started adapter      | 2s initial delay, 5s period, 36 failures        |
| readiness | Running bridge with health not failed and startup routes registered with none blocked | 10s period, 3 failures, heartbeat age under 30s |
| liveness  | Fresh heartbeat in the `running` or `stopping` phase: process progress only           | 15s period, 3 failures, heartbeat age under 45s |

Honesty contract: the probes verify process and event-loop progress and
startup route registration. They do not verify remote peer delivery.
Readiness treats degraded health as usable (MEDRE's intentional partial
operation stays ready); set `probes.readiness.requireHealthy: true` (rendered
as the probe's `--require-healthy` flag) to also reject degraded health, and
`probes.readiness.maxHealthAgeSeconds` (rendered as `--max-health-age`) to
require retained adapter health observed within that window. Route counts are
startup-derived registration facts, not current delivery health.

A dependency outage affects readiness or diagnostics, never liveness: a
bridge whose adapters are degraded keeps running and reports it, instead of
restarting in a loop. A heartbeat that predates the current container's PID 1
start time, predates its own process's start, or names a process that no
longer exists fails every mode, which is what lets a restarted container fail
closed instead of qualifying on its predecessor's surviving status file on
the `emptyDir`.

Size the startup allowance from the slowest configured adapter with
headroom: `initialDelaySeconds + periodSeconds * failureThreshold` needs to
exceed it, and the render fails under 180 seconds. Matrix waits up to
`initial_sync_timeout_seconds` (45 seconds by default) for a first sync, the
SimpleX native session starts within `startup_timeout_seconds` (90 seconds
by default), and `runtime.adapter_start_timeout_seconds` (60 seconds by
default) bounds each adapter start. Size `terminationGracePeriodSeconds`
from the drain and shutdown budgets with headroom: MEDRE drains in-flight
deliveries within `shutdown_drain_timeout_seconds` and stops adapters
within `shutdown_timeout_seconds` (10 seconds each by default), under the
chart's 45-second grace period.

## Backup, snapshots, and restore

Scale to zero, wait for MEDRE to terminate, then take an
application-consistent backup. Confirm that every writer to the claim,
including sidecars and maintenance pods, has stopped cleanly. Only then
can a volume snapshot be treated as application-consistent; an abruptly
terminated writer may require recovery first. Point-in-time snapshot
availability depends on the installed CSI driver. The state directory is
the whole MEDRE home at `/data`, and the
snapshot is unencrypted profile and key material; store it with restricted
access.

For a file-consistent, verified snapshot, use the stopped-state maintenance
CLI from a maintenance pod (as in provisioning, with the bridge scaled to
zero) with a second volume for the snapshot destination, since the CLI
refuses destinations inside the state root:

```bash
python -m medre.maintenance.stopped_cli capture-config \
  --config /etc/medre/config.yaml \
  --root /data \
  --snapshot /backup/alice-snapshot-001 \
  --stopped
python -m medre.maintenance.stopped_cli verify \
  --snapshot /backup/alice-snapshot-001
```

`capture-config` derives the file inventory from the configuration and
provider declarations; `--stopped` records the operator's assertion that the
runtime is stopped, it does not detect leftover processes itself. See
[snapshots](stopped-state-snapshots.md) for the refusal behavior, the
destination rules, and the full procedure.

To restore, scale the release to zero, restore the snapshot to a new
directory, place the restored tree onto a fresh claim, and reattach it:

```bash
python -m medre.maintenance.stopped_cli restore \
  --snapshot /backup/alice-snapshot-001 \
  --destination /restore/alice-restored \
  --against-live /data/state/medre.sqlite \
  --stopped
```

Restore refuses an existing destination and compares against a stopped live
database with `--against-live`. Copy the restored tree onto the new claim
through a maintenance pod, then install or upgrade the release with
`persistence.existingClaim` pointing at that claim. Never run the restored
installation and the original at the same time; a matching database does not
attest native systems, so reconcile transport-side state separately.

## Troubleshooting

Startup stalls: the startup probe has a bounded budget. If it exhausts,
check the slowest configured adapter against
`initialDelaySeconds + periodSeconds * failureThreshold`, and look at the
pod events for scheduling or image pull failures first. A `starting`
heartbeat during the budget is diagnostic evidence, not a fault.

Readiness fails while liveness stays green: the bridge runs but is not
usable. Run `medre probe readiness --json` for the reason code: failed
health points at adapter failures, blocked or missing startup routes point
at configuration, and a stale heartbeat points at a stalled event loop. Use
`medre diagnostics` for the read-only snapshot of the same signals.

Config edits do nothing: MEDRE reads its config once at startup. With
`config.create: true`, check that `helm upgrade` actually ran; the
`checksum/config` pod annotation drives the rollout. With
`config.existingName`, restart the StatefulSet after editing the ConfigMap
or Secret:

```bash
kubectl rollout restart statefulset/alice-medre --namespace medre-alice
```

A pod is stuck `Terminating` after a node failure, or a replacement pod
cannot attach the claim (`Multi-Attach` errors on `ReadWriteOnce`): the old
node still holds the volume or the old process. Fence the old process before
replacing the pod: confirm the node is drained or the kubelet is confirmed
down, and treat force deletion as an operator decision, not proof that the
old MEDRE process exited. A second writer on the same claim corrupts SQLite
and adapter locks.

Volume permission errors on a legacy driver: the chart's `initChown` escape
hatch runs a root init container that chowns the claim. It is off by
default, it relaxes the restricted Pod Security posture, and it requires its
own pinned image; enable it only where the driver ignores `fsGroup` and the
namespace does not enforce `restricted`.

Restore or reattach leaves the bridge unhealthy: check `medre paths` inside
the pod for the resolved directories, and confirm the claim holds the whole
MEDRE home (`/data/state` among them), not only the SQLite file.
