# Vendored Kubernetes JSON schemas for offline kubeconform

`validate_chart.py` runs kubeconform with `-schema-location` pointed at
this directory, so schema validation needs no network. The tree mirrors
the layout kubeconform derives for a local schema location:
`<version>-standalone-strict/<kind>-<group>-<version>.json`, the same
file names kubeconform's default template resolves through
`{{ .ResourceKind }}{{ .KindSuffix }}.json`.

## Source

Upstream: <https://github.com/yannh/kubernetes-json-schema>, branch
`master`, directories `v1.29.0-standalone-strict/` and
`v1.32.0-standalone-strict/` (the same objects kubeconform's default
`https://raw.githubusercontent.com/yannh/kubernetes-json-schema/master/...`
location serves for `-kubernetes-version 1.29.0` / `1.32.0` under
`-strict`). Only the kinds the chart renders are vendored: ConfigMap,
Secret, Service, ServiceAccount, PersistentVolumeClaim, NetworkPolicy,
and StatefulSet. A newly introduced chart kind fails validation with a
missing-schema error until its schema is vendored here; the parity test
`test_vendored_kubeconform_schemas_cover_the_chart_kinds` catches the
drift offline.

## Refreshing

Re-download the changed schema files from the upstream directories
above, naming them the way kubeconform resolves them (lowercase kind,
then `-<group>` from the API group's first dot-separated segment when
the apiVersion carries one, then `-<version>`), and update the
checksums in this README. The upstream snapshot was taken on
2026-12-09.

## Checksums (sha256)

```text
v1.29.0-standalone-strict/configmap-v1.json                    1db2c4fecb34d1cf4c5a95b8eb85c45a6c5da1700a3b3992f6fea1ca3f9185b0
v1.29.0-standalone-strict/networkpolicy-networking-v1.json     d5220881be8889f79a047e9902f984017d291f8d8c26b0d132c0f3c94b5a871d
v1.29.0-standalone-strict/persistentvolumeclaim-v1.json        fe633d17fbcbb40a90daa8e23ee47b4879e692bb37114174eebccd00c775ae04
v1.29.0-standalone-strict/secret-v1.json                       5268ec66a32ead60c5ef8ceba0a8b19ffa096d9781bf7b2cd3b0e5d7f29e6c77
v1.29.0-standalone-strict/service-v1.json                      3788afa5070e22cfeb3e48d02562e3bb71ccd7b632d84b94a505a05bab1abf4c
v1.29.0-standalone-strict/serviceaccount-v1.json               dff52c024ebc6202d762035f62e14baca42eabff1e2977cffe3179a97bca8f70
v1.29.0-standalone-strict/statefulset-apps-v1.json             202fc97f6676ab5319d57c79db6eb2d91700e1404d9270a04deb0cc83d5cdca5
v1.32.0-standalone-strict/configmap-v1.json                    e0eaddebd677c08aa092b2da2264d86ac4fc34eed112b9fac2945b3f00c1e9b1
v1.32.0-standalone-strict/networkpolicy-networking-v1.json     68f66caa6cb28841e7ab6b2b1cf5ac56085d50730a3813e538dd9204529b5b04
v1.32.0-standalone-strict/persistentvolumeclaim-v1.json        80c8a28ccf546b79da8efe17f91c4a70ab047b4ccbc68c3b8543aa92d30cc5af
v1.32.0-standalone-strict/secret-v1.json                       de761ccb06bd1d2c641fb57397f61b68e7ff53a384f0817ce40e5ded8cee86f3
v1.32.0-standalone-strict/service-v1.json                      d0665dc279eef7a584ef5cfee1b07e0f00858677d8a78f81ac6c71dcaf6ef3d0
v1.32.0-standalone-strict/serviceaccount-v1.json               8193d6c3561475c6d3d5c44e1faedb1df53905373d904bc17015694326d659cf
v1.32.0-standalone-strict/statefulset-apps-v1.json             180ca9bbacf5f3012329031370a6f778a11a4f64a28be714a26becbe6d377d79
```
