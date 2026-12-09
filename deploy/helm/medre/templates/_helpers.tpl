{{/* Expand the name of the chart. */}}
{{- define "medre.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Expand the release fullname, honoring fullnameOverride. */}}
{{- define "medre.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/* The headless Service name must fit one 63-character DNS-1035 label. */}}
{{- define "medre.headlessServiceName" -}}
{{- $name := regexReplaceAll "[^a-z0-9-]" (include "medre.fullname" .) "-" | trimSuffix "-" -}}
{{- if regexMatch "^[^a-z]" $name -}}
{{- $name = printf "m%s" $name -}}
{{- end -}}
{{- if gt (len $name) 54 -}}
{{- printf "%s-%s" ($name | trunc 45 | trimSuffix "-") ($name | sha256sum | trunc 8) -}}
{{- else -}}
{{- $name -}}
{{- end -}}-headless
{{- end -}}

{{/*
The StatefulSet name reserves room for the ordinal suffix: a Pod name
must fit one 63-character DNS label, so the canonical name is bounded
to 61 characters and hash-shortened past that. Short names pass through
unchanged.
*/}}
{{- define "medre.statefulsetName" -}}
{{- $name := include "medre.fullname" . -}}
{{- if gt (len $name) 61 -}}
{{- printf "%s-%s" ($name | trunc 52 | trimSuffix "-") ($name | sha256sum | trunc 8) -}}
{{- else -}}
{{- $name -}}
{{- end -}}
{{- end -}}

{{/* Chart name and version for labels. */}}
{{- define "medre.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Common labels. */}}
{{- define "medre.labels" -}}
helm.sh/chart: {{ include "medre.chart" . }}
{{ include "medre.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/* Selector labels. */}}
{{- define "medre.selectorLabels" -}}
app.kubernetes.io/name: {{ include "medre.name" . | quote }}
app.kubernetes.io/instance: {{ .Release.Name | quote }}
{{- end }}

{{/* Service account to run the pod under. */}}
{{- define "medre.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "medre.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
Image reference. At least one of tag or digest is required: no published
image is known to contain `medre probe`, so the chart never falls back to
the appVersion tag.
*/}}
{{- define "medre.image" -}}
{{- $repo := .Values.image.repository }}
{{- $tag := .Values.image.tag }}
{{- $digest := .Values.image.digest }}
{{- if $digest }}
{{- if $tag }}
{{- printf "%s:%s@%s" $repo $tag $digest }}
{{- else }}
{{- printf "%s@%s" $repo $digest }}
{{- end }}
{{- else }}
{{- printf "%s:%s" $repo $tag }}
{{- end }}
{{- end }}

{{/* Image reference for the optional root initChown container. */}}
{{- define "medre.initChownImage" -}}
{{- $img := .Values.initChown.image }}
{{- if $img.digest }}
{{- if $img.tag }}
{{- printf "%s:%s@%s" $img.repository $img.tag $img.digest }}
{{- else }}
{{- printf "%s@%s" $img.repository $img.digest }}
{{- end }}
{{- else }}
{{- printf "%s:%s" $img.repository $img.tag }}
{{- end }}
{{- end }}

{{/* Name of the chart-managed or referenced config ConfigMap/Secret. */}}
{{- define "medre.configName" -}}
{{- if .Values.config.create }}
{{- printf "%s-config" (include "medre.fullname" .) }}
{{- else }}
{{- .Values.config.existingName }}
{{- end }}
{{- end }}

{{/* Name of the state directory claim: standalone PVC or existing claim. */}}
{{- define "medre.pvcName" -}}
{{- if .Values.persistence.existingClaim }}
{{- .Values.persistence.existingClaim }}
{{- else }}
{{- printf "%s-data" (include "medre.fullname" .) }}
{{- end }}
{{- end }}

{{/*
Fail on any configuration that would put more than one writer on MEDRE
state, point the pod at nothing, or weaken the probe contract.
*/}}
{{- define "medre.validateValues" -}}
{{- range $key := list "app.kubernetes.io/name" "app.kubernetes.io/instance" }}
{{- if hasKey $.Values.podLabels $key }}
{{- fail (printf "podLabels reserves %s for the StatefulSet selector" $key) }}
{{- end }}
{{- end }}
{{- if hasKey .Values.podAnnotations "checksum/config" }}
{{- fail "podAnnotations reserves checksum/config for configuration rollovers" }}
{{- end }}
{{- if hasKey .Values.persistence.annotations "helm.sh/resource-policy" }}
{{- fail "persistence.annotations reserves helm.sh/resource-policy; use persistence.keepOnDelete" }}
{{- end }}
{{- if .Values.statusFile.enabled }}
{{- $status := .Values.statusFile.mountPath }}
{{- if or (not (hasPrefix "/" $status)) (eq $status "/") (ne $status (clean $status)) }}
{{- fail "statusFile.mountPath must be a clean absolute directory other than /" }}
{{- end }}
{{- range $reserved := list "/data" "/etc/medre" "/tmp" }}
{{- if or (eq $status $reserved) (hasPrefix (printf "%s/" $reserved) $status) (hasPrefix (printf "%s/" $status) $reserved) }}
{{- fail (printf "statusFile.mountPath overlaps chart-managed mount %s" $reserved) }}
{{- end }}
{{- end }}
{{- end }}
{{- if and (ne (int .Values.replicaCount) 0) (ne (int .Values.replicaCount) 1) }}
{{- fail (printf "replicaCount must be 0 or 1 (got %v): MEDRE state allows at most one writer" .Values.replicaCount) }}
{{- end }}
{{- if and .Values.config.create (eq (trim .Values.config.inline) "") }}
{{- fail "config.create is true but config.inline is empty: provide the medre config content" }}
{{- end }}
{{- if and (not .Values.config.create) (eq (trim .Values.config.existingName) "") }}
{{- fail "config.create is false but config.existingName is empty: name an existing ConfigMap or Secret, or set config.create with config.inline" }}
{{- end }}
{{- if and .Values.config.create (ne (trim .Values.config.existingName) "") }}
{{- fail "config.create and config.existingName are both set: choose one configuration source" }}
{{- end }}
{{- if and (not .Values.persistence.enabled) (ne (trim .Values.persistence.existingClaim) "") }}
{{- fail "persistence.enabled is false but persistence.existingClaim is set: enable persistence or drop the claim reference" }}
{{- end }}
{{- $bad := list }}
{{- range .Values.persistence.accessModes }}
{{- if or (eq . "ReadWriteMany") (eq . "ReadOnlyMany") }}
{{- $bad = append $bad . }}
{{- end }}
{{- end }}
{{- if $bad }}
{{- fail (printf "persistence.accessModes rejects %v: MEDRE state needs a POSIX filesystem with a single owner" $bad) }}
{{- end }}
{{- if and .Values.probes.enabled (not .Values.statusFile.enabled) }}
{{- fail "probes.enabled is true but statusFile.enabled is false: probes read the status heartbeat" }}
{{- end }}
{{- $startup := .Values.probes.startup }}
{{- $budget := add $startup.initialDelaySeconds (mul $startup.periodSeconds $startup.failureThreshold) }}
{{- if and .Values.probes.enabled (lt $budget 180) }}
{{- fail (printf "probes startup budget is %vs: slow-starting adapters need at least 180s (initialDelaySeconds + periodSeconds * failureThreshold)" $budget) }}
{{- end }}
{{- if and (eq (trim .Values.image.tag) "") (eq (trim .Values.image.digest) "") }}
{{- fail "image.tag and image.digest are both empty: pin an image that contains `medre probe`; the chart never falls back to the appVersion tag" }}
{{- end }}
{{- if and .Values.initChown.enabled (eq (trim .Values.initChown.image.tag) "") (eq (trim .Values.initChown.image.digest) "") }}
{{- fail "initChown.enabled is true but initChown.image has no tag or digest" }}
{{- end }}
{{- end }}
