#!/usr/bin/env bash
# Gateway-only bootstrap, shared by OpenShift prerequisites and Kind A3 CI.
# Requires Agent Sandbox CRDs/controller and an existing target namespace.
set -Eeuo pipefail
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$script_dir/lib/openshell-auth.sh"
source "$script_dir/lib/openshell-bootstrap.sh"
namespace="${CAREWRIGHT_NAMESPACE:?Set CAREWRIGHT_NAMESPACE to an existing namespace}"
release="${OPENSHELL_RELEASE:-$namespace-openshell}"
openshell_version="${OPENSHELL_VERSION:-0.1.12}"
gateway_audience=carewright-openshell-controller
gateway_issuer=""
gateway_tls_mode="${OPENSHELL_TLS_MODE:-chart}"
storage_class="${STORAGE_CLASS:-}"
platform="${OPENSHELL_PLATFORM:-auto}"
kube_cli="${KUBECTL:-kubectl}"
temporary_dir="$(mktemp -d)"
trap 'rm -r -- "$temporary_dir"' EXIT
log() { printf '[openshell-bootstrap] %s\n' "$*"; }
die() { printf '[openshell-bootstrap] ERROR: %s\n' "$*" >&2; exit 1; }
kube() {
  if [[ -n "${KUBE_CONTEXT:-}" ]]; then "$kube_cli" --context "$KUBE_CONTEXT" "$@"
  else "$kube_cli" "$@"; fi
}
exists() { kube -n "$namespace" get "$1" "$2" >/dev/null 2>&1; }
[[ "$namespace" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid namespace'
[[ "$release" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ && ${#release} -le 53 ]] || die 'Invalid Helm release name'
[[ "$openshell_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 'Invalid release version'
for tool in "$kube_cli" jq helm openssl python3; do command -v "$tool" >/dev/null || die "Missing $tool"; done
kube get namespace "$namespace" >/dev/null
kube get crd sandboxes.agents.x-k8s.io >/dev/null
if [[ "$platform" == auto ]]; then
  kube api-versions >"$temporary_dir/api-versions"
  if grep -qx security.openshift.io/v1 "$temporary_dir/api-versions"; then platform=openshift; else platform=kind; fi
fi
[[ "$platform" == kind || "$platform" == openshift ]] || die 'OPENSHELL_PLATFORM must be auto, kind or openshift'
if [[ -z "$storage_class" ]]; then
  storage_class="$(kube get storageclasses -o json | jq -r '[.items[] | select(.metadata.annotations["storageclass.kubernetes.io/is-default-class"] == "true") | .metadata.name][0] // empty')"
fi
[[ -n "$storage_class" ]] || die 'Set STORAGE_CLASS or configure a default StorageClass'
kube get storageclass "$storage_class" >/dev/null
# Helm uses the same explicit context as Kubernetes; never change global context.
if [[ -n "${KUBE_CONTEXT:-}" ]]; then
  helm() { command helm --kube-context "$KUBE_CONTEXT" "$@"; }
fi
if ! helm status "$release" -n "$namespace" >/dev/null 2>&1; then
  if exists statefulset "$release" || exists service "$release"; then die 'Refusing to adopt a non-Helm gateway'; fi
fi
ensure_openshell
log "Authenticated gateway ready ($platform, $openshell_version, authentication-only role policy)"
