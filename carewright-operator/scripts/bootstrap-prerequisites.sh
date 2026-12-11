#!/usr/bin/env bash
# Prepare a development Kubernetes or OpenShift namespace for carewright-operator.
# This script does not install the operator or create pipeline/provider instances.
set -Eeuo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_dir="$(cd "$script_dir/.." && pwd)"

namespace="${CAREWRIGHT_NAMESPACE:-carewright}"
platform="${BOOTSTRAP_PLATFORM:-auto}"
kube_cli="${KUBE_CLI:-}"
kube_context="${KUBE_CONTEXT:-}"
kubeconfig_file=""
workspace="${OPENSHELL_WORKSPACE:-default}"
release="${OPENSHELL_RELEASE:-}"
openshell_version="${OPENSHELL_VERSION:-0.1.3}"
openshell_port="${OPENSHELL_LOCAL_PORT:-18080}"
service_proxy_image="${OPENSHELL_SERVICE_PROXY_IMAGE:-registry.access.redhat.com/ubi9/nginx-124:latest}"
minio_image="${MINIO_IMAGE:-quay.io/jrao/minio@sha256:9c25bac3d44ef57943e1ed9ca808a6c6c04d128a5e38937db6818a16a4aa5473}"
minio_image_arm64="${MINIO_IMAGE_ARM64:-quay.io/jrao/minio@sha256:2f38488b47178bdf5f553fe46e0c85ee54bb61217263c8f0e4f1e2aa8e3eb4f0}"
minio_node_arch=""
minio_storage="${MINIO_STORAGE:-5Gi}"
storage_class="${STORAGE_CLASS:-}"
artifact_backend="${ARTIFACT_STORE_BACKEND:-auto}"
odf_namespace="${ODF_NAMESPACE:-openshift-storage}"
odf_account="${ODF_ACCOUNT_NAME:-}"
odf_backing_store="${ODF_BACKING_STORE:-noobaa-default-backing-store}"
odf_endpoint="${ODF_S3_ENDPOINT:-}"
artifact_endpoint=""
artifact_profile=""
artifact_secret_name=""
artifact_host=""
artifact_port=""
artifact_bucket="${ARTIFACT_BUCKET:-cpg-artifacts}"
phi_bucket="${PHI_BUCKET:-cpg-phi}"
llm_origin="${LLM_ORIGIN:-https://api.openai.com}"
llm_model="${LLM_MODEL:-gpt-5.6}"
llm_key_file="${LLM_API_KEY_FILE:-}"
minio_password_file="${MINIO_ROOT_PASSWORD_FILE:-}"
minio_root_user="${MINIO_ROOT_USER:-carewright-admin}"
image_source_namespace="${IMAGE_SOURCE_NAMESPACE:-carewright}"
agent_sandbox_version="${AGENT_SANDBOX_VERSION:-v0.5.4}"
agent_sandbox_manifest="${AGENT_SANDBOX_MANIFEST:-}"
sonataflow_operator_namespace="${SONATAFLOW_OPERATOR_NAMESPACE:-}"
sonataflow_operator_manifest="${SONATAFLOW_OPERATOR_MANIFEST:-}"
sonataflow_operator_deployment="${SONATAFLOW_OPERATOR_DEPLOYMENT:-sonataflow-operator-controller-manager}"
sonataflow_node_arch="${SONATAFLOW_NODE_ARCH:-}"
sonataflow_image_amd64="${SONATAFLOW_OPERATOR_IMAGE_AMD64:-}"
sonataflow_image_arm64="${SONATAFLOW_OPERATOR_IMAGE_ARM64:-quay.io/jrao/sonataflow-operator@sha256:297050432f231e9a4d0e77f094f9c2f5ea84ad7e763bef0454a3b7c71d43cc37}"
sonataflow_proxy_image="${SONATAFLOW_RBAC_PROXY_IMAGE:-}"
sonataflow_selected_image=""
sonataflow_prepared_manifest=""
cluster_architectures=""
sonataflow_package="${SONATAFLOW_PACKAGE:-}"
sonataflow_channel="${SONATAFLOW_CHANNEL:-}"
sonataflow_source="${SONATAFLOW_SOURCE:-}"
openshell_cli="${OPENSHELL_CLI:-}"
expose_minio_console="${EXPOSE_MINIO_CONSOLE:-0}"
operator_managed_security="${OPERATOR_MANAGED_SECURITY:-1}"
port_forward_pid=""
temporary_dir=""

usage() {
  cat <<'USAGE'
Usage: OPENSHELL_DEV_INSECURE=1 LLM_API_KEY_FILE=/private/path/key \
       scripts/bootstrap-prerequisites.sh [--namespace NAME] \
         [--platform auto|openshift|kubernetes] [--context NAME] [--kubeconfig FILE]

Bootstraps Agent Sandbox, SonataFlow, S3 storage, and OpenShell before the
carewright operator is installed. Existing compatible resources are reused.
The explicit OPENSHELL_DEV_INSECURE=1 opt-in enables unauthenticated plaintext
gateway access within the cluster; do not use it on a shared production cluster.

Cluster selection:
  --platform / BOOTSTRAP_PLATFORM  Default: auto (API discovery)
  --context / KUBE_CONTEXT         Default: current context, frozen for this run
  --kubeconfig FILE                Default: inherited KUBECONFIG / client default
  KUBE_CLI                         kubectl or oc binary/path (auto: kubectl, then oc)
  Both Kubernetes and Helm commands use the selected kubeconfig and context.
  No context is switched and no cluster is created.

Common settings (environment variables):
  CAREWRIGHT_NAMESPACE       Target namespace (default: carewright)
  LLM_API_KEY_FILE           File containing the LLM key. Alternatively, an
                             existing llm-api-key Secret with OPENAI_API_KEY
                             or LLM_API_KEY is reused.
  ARTIFACT_STORE_BACKEND    auto (default): MinIO on Kubernetes, ODF on OpenShift.
                             Override with minio or odf (ODF requires OpenShift).
  ODF_NAMESPACE             Existing ODF/NooBaa namespace (default: openshift-storage)
  ODF_ACCOUNT_NAME          Dedicated NooBaaAccount (default: target namespace)
  ODF_BACKING_STORE         Existing healthy backing store (noobaa-default-backing-store)
  ODF_S3_ENDPOINT           Default: http://s3.<ODF_NAMESPACE>.svc.cluster.local:80
                             Bare S3 origin; HTTPS requires a trusted certificate.
  MINIO_ROOT_PASSWORD_FILE   Optional file with MinIO root password; generated
                             when minio-credentials does not already exist.
  MINIO_IMAGE                MinIO server / ODF S3-check image; must include mc
                             (pinned defaults selected by cluster architecture)
  MINIO_IMAGE_ARM64          Override the pinned native ARM64 MinIO + mc image
  STORAGE_CLASS              StorageClass for MinIO and sandbox workspaces
  IMAGE_SOURCE_NAMESPACE     Namespace with pipeline images (default: carewright)
  LLM_ORIGIN                 Profile endpoint (default: https://api.openai.com)
  LLM_MODEL                  Pipeline model hint (default: gpt-5.6)
  EXPOSE_MINIO_CONSOLE       Set to 1 to create a console Route (OpenShift only)
  OPERATOR_MANAGED_SECURITY Default: 1, operator generates application keys.
                             Set to 0 for legacy bootstrap generation.
  OPENSHELL_RELEASE          Gateway name (default: <namespace>-openshell)
  OPENSHELL_SERVICE_PROXY_IMAGE  Internal sandbox-service proxy image
  OPENSHELL_CLI              Optional matching-version OpenShell CLI path
  AGENT_SANDBOX_MANIFEST     Optional local path or mirrored release manifest
  SONATAFLOW_OPERATOR_MANIFEST  Reviewed local/mirrored installer; required on
                             fresh Kubernetes (no default upstream image pulls)
  SONATAFLOW_OPERATOR_NAMESPACE  Installer/controller namespace (see reference)
  SONATAFLOW_OPERATOR_DEPLOYMENT Controller to wait for with a manifest/Kubernetes
  SONATAFLOW_NODE_ARCH       Optional amd64/arm64 node target (required for a
                             manifest install on a mixed-architecture cluster)
  SONATAFLOW_OPERATOR_IMAGE_AMD64  Reviewed amd64 controller image (no default)
  SONATAFLOW_OPERATOR_IMAGE_ARM64  ARM64 controller (default: pinned jrao rebuild)
  SONATAFLOW_RBAC_PROXY_IMAGE Reviewed multiarch or target-arch proxy image;
                             required for a fresh manifest install
  SONATAFLOW_PACKAGE/CHANNEL/SOURCE  Override OpenShift OLM package discovery
  CONFIRM_NETWORK_POLICY_ENFORCEMENT  Set to 1 only after verifying ingress AND
                             egress enforcement (required outside OpenShift OVN)
USAGE
}

log() { printf '[bootstrap] %s\n' "$*"; }
die() { printf '[bootstrap] ERROR: %s\n' "$*" >&2; exit 1; }

cleanup() {
  if [[ -n "$port_forward_pid" ]]; then
    kill "$port_forward_pid" 2>/dev/null || true
    wait "$port_forward_pid" 2>/dev/null || true
  fi
  if [[ -n "$temporary_dir" && -d "$temporary_dir" ]]; then
    rm -r -- "$temporary_dir"
  fi
}
trap cleanup EXIT

exists() { kube -n "$namespace" get "$1" "$2" >/dev/null 2>&1; }
require() { command -v "$1" >/dev/null 2>&1 || die "Missing required command: $1"; }

while (($#)); do
  case "$1" in
    --namespace|--platform|--context|--kubeconfig)
      (($# >= 2)) && [[ -n "$2" && "$2" != -* ]] || die "$1 requires a value"
      case "$1" in
        --namespace) namespace="$2" ;;
        --platform) platform="$2" ;;
        --context) kube_context="$2" ;;
        --kubeconfig) kubeconfig_file="$2" ;;
      esac
      shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown argument: $1" ;;
  esac
done

release="${release:-${namespace}-openshell}"
[[ "$platform" == auto || "$platform" == openshift || "$platform" == kubernetes ]] || die 'Platform must be auto, openshift, or kubernetes'
[[ "$artifact_backend" == auto || "$artifact_backend" == minio || "$artifact_backend" == odf ]] || die 'ARTIFACT_STORE_BACKEND must be auto, minio, or odf'
for name in "$odf_namespace" "${odf_account:-$namespace}" "$odf_backing_store"; do
  [[ "$name" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ && ${#name} -le 63 ]] || die 'Invalid ODF namespace, account, or backing-store name'
done
[[ "$expose_minio_console" == 0 || "$expose_minio_console" == 1 ]] || die 'EXPOSE_MINIO_CONSOLE must be 0 or 1'
[[ "$operator_managed_security" == 0 || "$operator_managed_security" == 1 ]] || die 'OPERATOR_MANAGED_SECURITY must be 0 or 1'
[[ "$namespace" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid namespace'
[[ "$workspace" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid workspace'
[[ "$release" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid OpenShell release name'
((${#release} <= 53)) || die 'OpenShell Helm release name must be at most 53 characters'
[[ "$artifact_bucket" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid artifact bucket'
[[ "$phi_bucket" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid PHI bucket'
[[ "$minio_storage" =~ ^[0-9]+(Mi|Gi|Ti)$ ]] || die 'MINIO_STORAGE must be a quantity such as 5Gi'
[[ "$openshell_port" =~ ^[0-9]+$ ]] || die 'OPENSHELL_LOCAL_PORT must be numeric'
((openshell_port >= 1 && openshell_port <= 65534)) || die 'OPENSHELL_LOCAL_PORT must be between 1 and 65534'
openshell_health_port=$((openshell_port + 1))
[[ "$minio_root_user" =~ ^[A-Za-z0-9_-]{3,}$ ]] || die 'MINIO_ROOT_USER must be at least three simple characters'
[[ "$minio_image" =~ ^[A-Za-z0-9./:_@-]+$ ]] || die 'MINIO_IMAGE must be one image reference without whitespace'
[[ "$minio_image_arm64" =~ ^[A-Za-z0-9./:_@-]+$ ]] || die 'MINIO_IMAGE_ARM64 must be one image reference without whitespace'
[[ "$service_proxy_image" =~ ^[A-Za-z0-9./:_@-]+$ ]] || die 'OPENSHELL_SERVICE_PROXY_IMAGE must be one image reference without whitespace'
[[ "$llm_model" =~ ^[A-Za-z0-9._:/-]+$ ]] || die 'Invalid LLM_MODEL'
[[ -z "$storage_class" || "$storage_class" =~ ^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$ ]] || die 'Invalid STORAGE_CLASS'
[[ -z "$image_source_namespace" || "$image_source_namespace" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid IMAGE_SOURCE_NAMESPACE'
[[ -z "$sonataflow_operator_namespace" || "$sonataflow_operator_namespace" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid SONATAFLOW_OPERATOR_NAMESPACE'
[[ "$sonataflow_operator_deployment" =~ ^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$ ]] || die 'Invalid SONATAFLOW_OPERATOR_DEPLOYMENT'
[[ -z "$sonataflow_node_arch" || "$sonataflow_node_arch" == amd64 || "$sonataflow_node_arch" == arm64 ]] || die 'SONATAFLOW_NODE_ARCH must be amd64 or arm64'
for image in "$sonataflow_image_amd64" "$sonataflow_image_arm64" "$sonataflow_proxy_image"; do
  [[ -z "$image" || "$image" =~ ^[A-Za-z0-9./:_@-]+$ ]] || die 'SonataFlow images must be single image references without whitespace'
done
[[ -z "$sonataflow_package" || "$sonataflow_package" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid SONATAFLOW_PACKAGE'
[[ -z "$sonataflow_channel" || "$sonataflow_channel" =~ ^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$ ]] || die 'Invalid SONATAFLOW_CHANNEL'
[[ -z "$sonataflow_source" || "$sonataflow_source" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die 'Invalid SONATAFLOW_SOURCE'
[[ "$agent_sandbox_version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 'AGENT_SANDBOX_VERSION must be a release tag'
[[ "$openshell_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 'OPENSHELL_VERSION must be a release version'
[[ "${OPENSHELL_DEV_INSECURE:-0}" == 1 ]] || die 'Set OPENSHELL_DEV_INSECURE=1 to acknowledge plaintext unauthenticated development gateway access'
[[ "$llm_origin" =~ ^(https?)://([A-Za-z0-9.-]+)(:([0-9]{1,5}))?/?$ ]] || die 'LLM_ORIGIN must be a URL origin without a path'
llm_scheme="${BASH_REMATCH[1]}"
llm_host="${BASH_REMATCH[2]}"
llm_port="${BASH_REMATCH[4]:-}"
if [[ -z "$llm_port" ]]; then
  if [[ "$llm_scheme" == https ]]; then llm_port=443; else llm_port=80; fi
fi
((llm_port >= 1 && llm_port <= 65535)) || die 'LLM_ORIGIN has an invalid port'

for tool in helm jq curl sed awk tar openssl; do require "$tool"; done
[[ -z "$llm_key_file" || -s "$llm_key_file" ]] || die 'LLM_API_KEY_FILE does not exist or is empty'
[[ -z "$minio_password_file" || -s "$minio_password_file" ]] || die 'MINIO_ROOT_PASSWORD_FILE does not exist or is empty'
[[ -z "$kubeconfig_file" || -s "$kubeconfig_file" ]] || die '--kubeconfig file does not exist or is empty'
[[ -z "$sonataflow_operator_manifest" || "$sonataflow_operator_manifest" =~ ^https?:// || -s "$sonataflow_operator_manifest" ]] || die 'SONATAFLOW_OPERATOR_MANIFEST must be a nonempty file or manifest URL'
temporary_dir="$(mktemp -d)"
chmod 700 "$temporary_dir"

# Command arrays avoid eval/word splitting and keep paths/context names with
# spaces intact. Resolve the current context once without changing kubeconfig.
kube() { "${kube_command[@]}" "$@"; }
helm_cluster() { "${helm_command[@]}" "$@"; }
openshift() { "${openshift_command[@]}" "$@"; }

configure_cluster() {
  local apis detected_platform
  if [[ -z "$kube_cli" ]]; then
    if command -v kubectl >/dev/null 2>&1; then kube_cli=kubectl; else kube_cli=oc; fi
  fi
  require "$kube_cli"
  kube_command=("$kube_cli")
  helm_command=(helm)
  openshift_command=(oc)
  if [[ -n "$kubeconfig_file" ]]; then
    kube_command+=(--kubeconfig "$kubeconfig_file")
    helm_command+=(--kubeconfig "$kubeconfig_file")
    openshift_command+=(--kubeconfig "$kubeconfig_file")
  fi
  if [[ -z "$kube_context" ]]; then
    kube_context="$(kube config current-context)" || die 'Cannot resolve the current Kubernetes context; set --context'
  fi
  [[ -n "$kube_context" ]] || die 'No Kubernetes context selected; set --context'
  kube_command+=(--context "$kube_context")
  helm_command+=(--kube-context "$kube_context")
  openshift_command+=(--context "$kube_context")
  apis="$(kube get --raw=/apis)" || die 'Cannot discover cluster APIs; check kubeconfig, context, and credentials'
  # Do not mistake an auth/discovery failure for a plain Kubernetes cluster.
  printf '%s' "$apis" | jq -e '.groups | type == "array"' >/dev/null || die 'Invalid cluster API discovery response'
  detected_platform=kubernetes
  if printf '%s' "$apis" | jq -e 'any(.groups[]; .name == "config.openshift.io")' >/dev/null; then
    detected_platform=openshift
  fi
  [[ "$platform" == auto || "$platform" == "$detected_platform" ]] || die "Requested platform $platform but discovered $detected_platform in context $kube_context"
  platform="$detected_platform"
  if [[ "$platform" == openshift ]]; then require oc; fi
  if [[ -z "$sonataflow_operator_namespace" ]]; then
    if [[ "$platform" == openshift && -z "$sonataflow_operator_manifest" ]]; then
      sonataflow_operator_namespace=openshift-serverless-logic
    else
      sonataflow_operator_namespace=sonataflow-operator-system
    fi
  fi
  log "Cluster context: $kube_context; platform: $platform; CLI: $kube_cli"
}

discover_cluster_architectures() {
  local nodes
  nodes="$(kube get nodes -o json)" || die 'Cannot discover node architectures; grant read access to nodes'
  # Inspect reported nodeInfo, cross-check scheduling labels, and ignore cordoned
  # and non-Linux nodes. Never infer the remote cluster architecture with uname.
  printf '%s' "$nodes" | jq -e '
    [.items[] | select(.spec.unschedulable != true and .status.nodeInfo.operatingSystem == "linux")] as $nodes |
    ($nodes | length) > 0 and all($nodes[];
      (.status.nodeInfo.architecture | type == "string") and
      (.status.nodeInfo.architecture | length > 0) and
      .metadata.labels["kubernetes.io/arch"] == .status.nodeInfo.architecture and
      .metadata.labels["kubernetes.io/os"] == "linux")
  ' >/dev/null || die 'Cannot determine consistently labelled, schedulable Linux node architectures'
  cluster_architectures="$(printf '%s' "$nodes" | jq -r '
    [.items[] | select(.spec.unschedulable != true and .status.nodeInfo.operatingSystem == "linux") |
      .status.nodeInfo.architecture] | unique | join(" ")')"
  if [[ -n "$sonataflow_node_arch" ]]; then
    [[ " $cluster_architectures " == *" $sonataflow_node_arch "* ]] || die "No schedulable Linux $sonataflow_node_arch node for SONATAFLOW_NODE_ARCH"
  fi
  log "Cluster Linux node architectures: $cluster_architectures"
}

select_minio_image() {
  # An explicit image override is trusted to support every eligible Linux node.
  # Auto-selected single-architecture defaults are pinned in pod scheduling too.
  if [[ -n "${MINIO_IMAGE:-}" ]]; then
    log "Using explicit MinIO/S3-client image: $minio_image"
    return
  fi
  case "$cluster_architectures" in
    amd64) minio_node_arch=amd64 ;;
    arm64) minio_node_arch=arm64; minio_image="$minio_image_arm64" ;;
    *) die 'Mixed or unsupported node architectures require an explicit MINIO_IMAGE supporting all eligible Linux nodes' ;;
  esac
  log "MinIO/S3-client target: linux/$minio_node_arch; image: $minio_image"
}

preflight_platform_options() {
  if [[ "$platform" == kubernetes ]]; then
    [[ "$expose_minio_console" == 0 ]] || die 'EXPOSE_MINIO_CONSOLE=1 requires OpenShift Routes; use kubectl port-forward service/minio 9001:9001 instead'
    if [[ -z "$sonataflow_operator_manifest" ]] && ! sonataflow_crds_exist; then
      die 'Kubernetes requires a preinstalled SonataFlow operator or SONATAFLOW_OPERATOR_MANIFEST with reviewed, mirrored operator AND runtime images'
    fi
  fi
  discover_cluster_architectures
  select_minio_image
  # Existing CRDs alone are not a working operator. Reject an unhealthy
  # installation before provisioning any other prerequisites.
  if sonataflow_crds_exist; then
    validate_sonataflow_operator
  elif [[ -n "$sonataflow_operator_manifest" ]]; then
    prepare_sonataflow_manifest
  fi
}

prepare_cli() {
  if [[ -z "$openshell_cli" ]] && command -v openshell >/dev/null 2>&1; then
    openshell_cli="$(command -v openshell)"
  fi
  if [[ -n "$openshell_cli" && "$("$openshell_cli" --version 2>/dev/null || true)" == "openshell $openshell_version" ]]; then
    return
  fi
  if [[ -n "${OPENSHELL_CLI:-}" ]]; then
    die "OPENSHELL_CLI must report openshell $openshell_version"
  fi
  local target archive checksums expected actual
  case "$(uname -s)/$(uname -m)" in
    Darwin/arm64) target=aarch64-apple-darwin ;;
    Linux/x86_64) target=x86_64-unknown-linux-musl ;;
    Linux/aarch64|Linux/arm64) target=aarch64-unknown-linux-musl ;;
    *) die 'No published OpenShell CLI binary for this host; set OPENSHELL_CLI' ;;
  esac
  archive="openshell-${target}.tar.gz"
  checksums="$temporary_dir/openshell-checksums-sha256.txt"
  log "Downloading OpenShell CLI $openshell_version"
  curl -fsSL --retry 3 "https://github.com/NVIDIA/OpenShell/releases/download/v${openshell_version}/${archive}" -o "$temporary_dir/$archive"
  curl -fsSL --retry 3 "https://github.com/NVIDIA/OpenShell/releases/download/v${openshell_version}/openshell-checksums-sha256.txt" -o "$checksums"
  expected="$(awk -v name="$archive" '$2 == name || $2 == "*" name {print $1; exit}' "$checksums")"
  [[ "$expected" =~ ^[[:xdigit:]]{64}$ ]] || die "No valid checksum for $archive"
  if command -v sha256sum >/dev/null 2>&1; then
    actual="$(sha256sum "$temporary_dir/$archive" | awk '{print $1}')"
  else
    require shasum
    actual="$(shasum -a 256 "$temporary_dir/$archive" | awk '{print $1}')"
  fi
  [[ "$actual" == "$expected" ]] || die 'OpenShell CLI checksum mismatch'
  tar -xzf "$temporary_dir/$archive" -C "$temporary_dir" openshell
  openshell_cli="$temporary_dir/openshell"
  [[ "$("$openshell_cli" --version)" == "openshell $openshell_version" ]] || die 'Downloaded CLI version mismatch'
}

preflight_credentials() {
  if [[ -z "$llm_key_file" ]] &&
     ! kube -n "$namespace" get secret carewright-llm-credentials >/dev/null 2>&1 &&
     ! kube -n "$namespace" get secret llm-api-key >/dev/null 2>&1; then
    die "Provide LLM_API_KEY_FILE for a fresh namespace (or precreate llm-api-key)"
  fi
}

ensure_namespace() {
  if kube get namespace "$namespace" >/dev/null 2>&1; then
    log "Reusing namespace $namespace"
  else
    kube create namespace "$namespace"
  fi
}

gateway_compatible() {
  exists statefulset "$release" && exists service "$release" &&
    exists configmap "${release}-config" && exists serviceaccount "${release}-sandbox" &&
    exists networkpolicy "${release}-sandbox-ssh" || return 1
  kube get statefulset "$release" -n "$namespace" -o json | jq -e --arg version "$openshell_version" '
    .metadata.labels["app.kubernetes.io/version"] == $version and
    any(.spec.template.spec.containers[]; .name == "openshell-gateway" and (.image | endswith(":" + $version)))
  ' >/dev/null || return 1
  kube get configmap "${release}-config" -n "$namespace" -o json | jq -e --arg ns "$namespace" '
    (.data["gateway.toml"] // "") as $config |
    ($config | contains("disable_tls            = true")) and
    ($config | contains("allow_unauthenticated_users = true")) and
    ($config | contains("namespace                    = " + ($ns | @json)))
  ' >/dev/null
}

validate_openshell_helm_release() {
  local current_chart
  current_chart="$(helm_cluster list -n "$namespace" --filter "^${release}$" -o json | jq -r '.[0].chart // empty')"
  [[ "$current_chart" == *"-$openshell_version" ]] || die "Existing OpenShell Helm release uses $current_chart; upgrade it separately before rerunning"
  helm_cluster get values "$release" -n "$namespace" -o json | jq -e --arg ns "$namespace" --arg release "$release" '
    .fullnameOverride == $release and .server.sandboxNamespace == $ns and
    .server.disableTls == true and .server.auth.allowUnauthenticatedUsers == true
  ' >/dev/null || die 'Existing OpenShell release uses different gateway settings; review it manually'
}

preflight_openshell_ownership() {
  if helm_cluster status "$release" -n "$namespace" >/dev/null 2>&1; then
    validate_openshell_helm_release
    return
  fi
  if exists statefulset "$release" || exists service "$release"; then
    gateway_compatible || die "Existing $release gateway is not a compatible OpenShell $openshell_version development installation; refusing to replace it"
    log "Will reuse compatible non-Helm gateway $release without adopting it"
  fi
}

ensure_storage_class() {
  if [[ -z "$storage_class" ]]; then
    storage_class="$(kube get storageclass -o json | jq -r '[.items[] | select(.metadata.annotations["storageclass.kubernetes.io/is-default-class"] == "true" or .metadata.annotations["storageclass.beta.kubernetes.io/is-default-class"] == "true") | .metadata.name][0] // empty')"
  fi
  [[ -n "$storage_class" ]] || die 'No default StorageClass; set STORAGE_CLASS'
  kube get storageclass "$storage_class" >/dev/null || die "StorageClass $storage_class does not exist"
  log "Using StorageClass $storage_class"
}

ensure_network_policy_cni() {
  local cni=""
  if [[ "$platform" == openshift ]]; then
    cni="$(kube get network.operator.openshift.io cluster -o jsonpath='{.spec.defaultNetwork.type}' 2>/dev/null || true)"
  fi
  if [[ "$cni" != OVNKubernetes && "${CONFIRM_NETWORK_POLICY_ENFORCEMENT:-0}" != 1 ]]; then
    die "Cannot confirm ingress and egress NetworkPolicy enforcement for CNI '$cni'; set CONFIRM_NETWORK_POLICY_ENFORCEMENT=1 after verifying it"
  fi
  log "NetworkPolicy CNI: ${cni:-operator-confirmed ingress and egress enforcement (not probed by bootstrap)}"
}

ensure_agent_sandbox() {
  if kube get crd sandboxes.agents.x-k8s.io >/dev/null 2>&1; then
    log 'Reusing Agent Sandbox CRD'
  else
    log "Installing Agent Sandbox $agent_sandbox_version"
    kube apply -f "${agent_sandbox_manifest:-https://github.com/kubernetes-sigs/agent-sandbox/releases/download/${agent_sandbox_version}/sandbox.yaml}"
  fi
  kube wait --for=condition=Established crd/sandboxes.agents.x-k8s.io --timeout=180s
  kube rollout status deployment/agent-sandbox-controller -n agent-sandbox-system --timeout=300s || die 'Agent Sandbox controller is not ready'
}

sonataflow_crds_exist() {
  kube get crd sonataflows.sonataflow.org >/dev/null 2>&1 &&
    kube get crd sonataflowplatforms.sonataflow.org >/dev/null 2>&1
}

prepare_sonataflow_manifest() {
  if [[ -z "$sonataflow_node_arch" ]]; then
    case "$cluster_architectures" in
      amd64|arm64) sonataflow_node_arch="$cluster_architectures" ;;
      *) die 'Mixed or unsupported cluster architecture; set SONATAFLOW_NODE_ARCH=amd64 or arm64 to target an available architecture' ;;
    esac
  fi
  case "$sonataflow_node_arch" in
    amd64) sonataflow_selected_image="$sonataflow_image_amd64" ;;
    arm64) sonataflow_selected_image="$sonataflow_image_arm64" ;;
  esac
  [[ -n "$sonataflow_selected_image" ]] || die "Set SONATAFLOW_OPERATOR_IMAGE_$(printf '%s' "$sonataflow_node_arch" | tr '[:lower:]' '[:upper:]') to a reviewed $sonataflow_node_arch controller image compatible with the supplied installer"
  [[ -n "$sonataflow_proxy_image" ]] || die 'Set SONATAFLOW_RBAC_PROXY_IMAGE to a reviewed proxy image supporting the selected node architecture; the old gcr.io/kubebuilder image is unavailable'
  local render_dir="$temporary_dir/sonataflow"
  mkdir -p "$render_dir"
  if [[ "$sonataflow_operator_manifest" =~ ^https?:// ]]; then
    curl -fsSL --retry 3 "$sonataflow_operator_manifest" -o "$render_dir/installer.yaml"
  else
    cp -- "$sonataflow_operator_manifest" "$render_dir/installer.yaml"
  fi
  # Do not use text substitutions on CRDs or replace every image in an arbitrary
  # installer. Only touch the named controller Deployment, using structured paths.
  # Runtime/builder/service images stay the responsibility of the reviewed input.
  jq -n --arg name "$sonataflow_operator_deployment" --arg ns "$sonataflow_operator_namespace" \
    --arg arch "$sonataflow_node_arch" --arg manager "$sonataflow_selected_image" \
    --arg proxy "$sonataflow_proxy_image" '
    {group:"apps",version:"v1",kind:"Deployment",name:$name,namespace:$ns} as $target |
    {apiVersion:"kustomize.config.k8s.io/v1beta1",kind:"Kustomization",
     resources:["installer.yaml"],
     patches:[{patch:({apiVersion:"apps/v1",kind:"Deployment",metadata:{name:$name,namespace:$ns,annotations:{
         "bootstrap.carewright.io/controller-image":$manager,
         "bootstrap.carewright.io/proxy-image":$proxy,
         "bootstrap.carewright.io/image-pull-policy":"Always"}},
       spec:{template:{spec:{nodeSelector:{"kubernetes.io/os":"linux","kubernetes.io/arch":$arch}}}}} | tojson)}],
     replacements:[
       {source:($target + {fieldPath:"metadata.name"}),
        targets:[{select:$target,fieldPaths:["metadata.name"]}]},
       {source:($target + {fieldPath:"spec.template.spec.containers.[name=manager].image"}),
        targets:[{select:$target,fieldPaths:["spec.template.spec.containers.[name=manager].image"]}]},
       {source:($target + {fieldPath:"spec.template.spec.containers.[name=kube-rbac-proxy].image"}),
        targets:[{select:$target,fieldPaths:["spec.template.spec.containers.[name=kube-rbac-proxy].image"]}]},
       {source:($target + {fieldPath:"metadata.annotations.[bootstrap.carewright.io/controller-image]"}),targets:[{select:$target,fieldPaths:["spec.template.spec.containers.[name=manager].image"]}]},
       {source:($target + {fieldPath:"metadata.annotations.[bootstrap.carewright.io/proxy-image]"}),targets:[{select:$target,fieldPaths:["spec.template.spec.containers.[name=kube-rbac-proxy].image"]}]},
       {source:($target + {fieldPath:"metadata.annotations.[bootstrap.carewright.io/image-pull-policy]"}),targets:[{select:$target,
         fieldPaths:["spec.template.spec.containers.[name=manager].imagePullPolicy",
                     "spec.template.spec.containers.[name=kube-rbac-proxy].imagePullPolicy"],options:{create:true}}]}
     ]}' >"$render_dir/kustomization.yaml"
  sonataflow_prepared_manifest="$temporary_dir/sonataflow-rendered.yaml"
  kube kustomize "$render_dir" >"$sonataflow_prepared_manifest" || die 'Cannot render architecture-specific SonataFlow installer; check the Deployment namespace/name, named manager and kube-rbac-proxy containers, and client Kustomize replacement support'
  log "SonataFlow target: linux/$sonataflow_node_arch; controller: $sonataflow_selected_image; proxy: $sonataflow_proxy_image"
  log 'SonataFlow manifest images must match its controller/config/CRD version; private registries need preconfigured imagePullSecrets'
}

wait_for_sonataflow_manifest() {
  kube wait --for=condition=Established crd/sonataflows.sonataflow.org crd/sonataflowplatforms.sonataflow.org --timeout=180s
  kube rollout status "deployment/$sonataflow_operator_deployment" -n "$sonataflow_operator_namespace" --timeout=300s || die 'SonataFlow operator controller is not ready; check SONATAFLOW_OPERATOR_NAMESPACE/DEPLOYMENT'
}

validate_sonataflow_operator() {
  if [[ "$platform" == kubernetes || -n "$sonataflow_operator_manifest" ]]; then
    wait_for_sonataflow_manifest
  else
    kube get deployments -A -o json | jq -e '
      any(.items[]; (.metadata.name | test("logic-operator|sonataflow")) and (.status.availableReplicas // 0) > 0)
    ' >/dev/null || die 'SonataFlow CRDs exist but no ready operator controller was found'
  fi
}

ensure_sonataflow_operator() {
  if sonataflow_crds_exist; then
    validate_sonataflow_operator
    log 'Reusing ready SonataFlow Operator and CRDs'
    return
  fi

  if [[ -n "$sonataflow_operator_manifest" ]]; then
    [[ -s "$sonataflow_prepared_manifest" ]] || die 'SonataFlow manifest must be architecture-selected and rendered in preflight before installation'
    log "Installing SonataFlow Operator for linux/$sonataflow_node_arch from the prepared manifest"
    # Large upstream CRDs exceed the client-side last-applied annotation limit.
    # Server-side apply avoids that limit without forcing field ownership.
    kube apply --server-side --field-manager=carewright-bootstrap -f "$sonataflow_prepared_manifest"
    wait_for_sonataflow_manifest
    return
  fi
  [[ "$platform" == openshift ]] || die 'Set SONATAFLOW_OPERATOR_MANIFEST or preinstall SonataFlow on Kubernetes'

  local existing package_json candidate channel source source_namespace installed_csv
  existing="$(kube get subscriptions.operators.coreos.com -A -o json | jq -r '[.items[] | select(.spec.name == "logic-operator" or .spec.name == "logic-operator-rhel8") | [.metadata.namespace, .metadata.name] | @tsv][0] // empty')"
  if [[ -n "$existing" ]]; then
    read -r sonataflow_operator_namespace existing_name <<<"$existing"
    log "Waiting for existing SonataFlow subscription $sonataflow_operator_namespace/$existing_name"
  else
    if [[ -z "$sonataflow_package" ]]; then
      for candidate in logic-operator logic-operator-rhel8; do
        if kube get packagemanifest "$candidate" -n openshift-marketplace -o json >"$temporary_dir/package.json" 2>/dev/null; then
          sonataflow_package="$candidate"
          break
        fi
      done
    else
      kube get packagemanifest "$sonataflow_package" -n openshift-marketplace -o json >"$temporary_dir/package.json" || die "SonataFlow package $sonataflow_package is unavailable"
    fi
    [[ -n "$sonataflow_package" ]] || die 'No SonataFlow Operator package in OperatorHub; set SONATAFLOW_PACKAGE/CHANNEL/SOURCE or install it separately'
    package_json="$temporary_dir/package.json"
    channel="$sonataflow_channel"
    if [[ -z "$channel" ]]; then
      channel="$(jq -r '[.status.channels[].name] | if index("stable") then "stable" elif index("alpha") then "alpha" else .[0] // empty end' "$package_json")"
    fi
    [[ -n "$channel" ]] || die "No channel found for $sonataflow_package"
    jq -e --arg channel "$channel" '.status.channels | any(.name == $channel)' "$package_json" >/dev/null || die "Channel $channel is unavailable for $sonataflow_package"
    source="${sonataflow_source:-$(jq -r '.status.catalogSource' "$package_json")}"
    [[ -n "$source" && "$source" != null ]] || die "No catalog source found for $sonataflow_package"
    source_namespace="$(jq -r '.status.catalogSourceNamespace // "openshift-marketplace"' "$package_json")"
    if ! kube get namespace "$sonataflow_operator_namespace" >/dev/null 2>&1; then
      kube create namespace "$sonataflow_operator_namespace"
    fi
    if [[ "$(kube get operatorgroups.operators.coreos.com -n "$sonataflow_operator_namespace" -o json | jq '.items | length')" == 0 ]]; then
      kube create -f - <<EOF
apiVersion: operators.coreos.com/v1
kind: OperatorGroup
metadata:
  name: carewright-sonataflow
  namespace: $sonataflow_operator_namespace
spec: {}
EOF
    fi
    log "Installing SonataFlow Operator $sonataflow_package ($channel)"
    kube create -f - <<EOF
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata:
  name: carewright-sonataflow
  namespace: $sonataflow_operator_namespace
spec:
  channel: $channel
  installPlanApproval: Automatic
  name: $sonataflow_package
  source: $source
  sourceNamespace: $source_namespace
EOF
    existing_name=carewright-sonataflow
  fi

  for _ in {1..90}; do
    installed_csv="$(kube get subscription "$existing_name" -n "$sonataflow_operator_namespace" -o jsonpath='{.status.installedCSV}' 2>/dev/null || true)"
    if [[ -n "$installed_csv" ]] && [[ "$(kube get csv "$installed_csv" -n "$sonataflow_operator_namespace" -o jsonpath='{.status.phase}' 2>/dev/null || true)" == Succeeded ]]; then
      break
    fi
    sleep 5
  done
  [[ -n "${installed_csv:-}" ]] && [[ "$(kube get csv "$installed_csv" -n "$sonataflow_operator_namespace" -o jsonpath='{.status.phase}' 2>/dev/null || true)" == Succeeded ]] || die 'SonataFlow Operator subscription did not become ready'
  kube wait --for=condition=Established crd/sonataflows.sonataflow.org crd/sonataflowplatforms.sonataflow.org --timeout=180s
}

configure_artifact_store() {
  if [[ "$artifact_backend" == auto ]]; then
    if [[ "$platform" == openshift ]]; then artifact_backend=odf; else artifact_backend=minio; fi
  fi
  if [[ "$artifact_backend" == odf ]]; then
    [[ "$platform" == openshift ]] || die 'ODF backend requires OpenShift with ODF already installed'
    [[ "$expose_minio_console" == 0 ]] || die 'EXPOSE_MINIO_CONSOLE requires ARTIFACT_STORE_BACKEND=minio'
    odf_account="${odf_account:-$namespace}"
    artifact_endpoint="${odf_endpoint:-http://s3.$odf_namespace.svc.cluster.local:80}"
    artifact_profile=carewright-odf
    artifact_secret_name=carewright-odf-credentials
  else
    [[ -z "$odf_endpoint" ]] || die 'ODF_S3_ENDPOINT requires the odf backend'
    artifact_endpoint="http://minio.$namespace.svc.cluster.local:9000"
    artifact_profile=carewright-minio
    artifact_secret_name=carewright-artifact-credentials
  fi
  [[ "$artifact_endpoint" =~ ^(https?)://([A-Za-z0-9.-]+)(:([0-9]{1,5}))?/?$ ]] || die 'ODF_S3_ENDPOINT must be a URL origin without a path or credentials'
  artifact_host="${BASH_REMATCH[2]}"
  artifact_port="${BASH_REMATCH[4]:-}"
  if [[ -z "$artifact_port" ]]; then
    if [[ "$artifact_endpoint" == https:* ]]; then artifact_port=443; else artifact_port=80; fi
  fi
  # Force decimal to reject zero/overflow without Bash octal interpretation.
  artifact_port=$((10#$artifact_port))
  ((artifact_port >= 1 && artifact_port <= 65535)) || die 'ODF_S3_ENDPOINT has an invalid port'
  log "Artifact storage: $artifact_backend at $artifact_endpoint (profile $artifact_profile)"
}

validate_odf_account() {
  kube get noobaaaccount.noobaa.io "$odf_account" -n "$odf_namespace" -o json | jq -e \
    --arg ns "$namespace" --arg backing "$odf_backing_store" '
    .metadata.labels["app.kubernetes.io/managed-by"] == "carewright-bootstrap" and
    .metadata.labels["carewright.io/namespace"] == $ns and
    .spec.allow_bucket_creation == true and .spec.default_resource == $backing
  ' >/dev/null || die 'Existing NooBaaAccount is not a compatible bootstrap-owned account; refusing to adopt or modify it'
}

preflight_artifact_store() {
  [[ "$artifact_backend" == odf ]] || return 0
  kube get crd noobaaaccounts.noobaa.io -o json | jq -e '
    any(.spec.versions[]; .name == "v1alpha1" and .served == true and
      .schema.openAPIV3Schema.properties.spec.properties.allow_bucket_creation.type == "boolean" and
      .schema.openAPIV3Schema.properties.spec.properties.default_resource.type == "string")
  ' >/dev/null || die 'ODF requires a compatible NooBaaAccount CRD; install ODF/MCG separately'
  kube get noobaa.noobaa.io -n "$odf_namespace" -o json | jq -e '
    any(.items[]; .status.phase == "Ready")
  ' >/dev/null || die 'No ready ODF/NooBaa system in ODF_NAMESPACE'
  kube get backingstore.noobaa.io "$odf_backing_store" -n "$odf_namespace" -o json | jq -e '
    .status.phase == "Ready" and .status.mode.modeCode == "OPTIMAL"
  ' >/dev/null || die 'ODF_BACKING_STORE must be Ready and OPTIMAL; check capacity and health'
  if [[ -z "$odf_endpoint" ]]; then
    kube get service s3 -n "$odf_namespace" >/dev/null || die 'No ODF S3 Service; set ODF_S3_ENDPOINT'
  fi
  if kube get noobaaaccount.noobaa.io "$odf_account" -n "$odf_namespace" >/dev/null 2>&1; then
    validate_odf_account
  elif kube get secret "noobaa-account-$odf_account" -n "$odf_namespace" >/dev/null 2>&1; then
    die 'ODF account credential Secret already exists without its account; refusing to adopt it'
  fi
  # The ODF credential Secret is intentionally distinct from legacy MinIO keys.
  # Refuse unowned/mismatched destinations before any installation or rotation.
  if exists secret "$artifact_secret_name"; then
    validate_odf_credential_owner
  fi
}

validate_odf_credential_owner() {
  kube get secret "$artifact_secret_name" -n "$namespace" -o json | jq -e \
    --arg source "$odf_namespace/$odf_account" '
    .metadata.labels["app.kubernetes.io/managed-by"] == "carewright-bootstrap" and
    .metadata.annotations["carewright.io/odf-account"] == $source
  ' >/dev/null || die 'Existing ODF credential Secret has a different owner/source; refusing to overwrite it'
}

ensure_odf() {
  if kube get noobaaaccount.noobaa.io "$odf_account" -n "$odf_namespace" >/dev/null 2>&1; then
    validate_odf_account
  else
    kube create -f - <<EOF
apiVersion: noobaa.io/v1alpha1
kind: NooBaaAccount
metadata:
  name: $odf_account
  namespace: $odf_namespace
  labels:
    app.kubernetes.io/managed-by: carewright-bootstrap
    carewright.io/namespace: $namespace
spec:
  allow_bucket_creation: true
  default_resource: $odf_backing_store
EOF
  fi
  kube wait --for=jsonpath='{.status.phase}'=Ready "noobaaaccount.noobaa.io/$odf_account" -n "$odf_namespace" --timeout=180s || die 'ODF account did not become Ready'
  # One dedicated account owns BOTH buckets. Separate OBC credentials are not
  # interchangeable and the pipeline API has only one S3 credential reference.
  kube get secret "noobaa-account-$odf_account" -n "$odf_namespace" -o json | jq -e \
    --arg ns "$namespace" --arg name "$artifact_secret_name" --arg source "$odf_namespace/$odf_account" '
    if ([.data.AWS_ACCESS_KEY_ID, .data.AWS_SECRET_ACCESS_KEY] | all(.[]; type == "string" and length > 0)) then
      {apiVersion:"v1",kind:"Secret",metadata:{name:$name,namespace:$ns,
        labels:{"app.kubernetes.io/managed-by":"carewright-bootstrap"},
        annotations:{"carewright.io/odf-account":$source}},type:"Opaque",
        data:{ARTIFACT_STORE_ACCESS_KEY:.data.AWS_ACCESS_KEY_ID,ARTIFACT_STORE_SECRET_KEY:.data.AWS_SECRET_ACCESS_KEY,
          AWS_ACCESS_KEY_ID:.data.AWS_ACCESS_KEY_ID,AWS_SECRET_ACCESS_KEY:.data.AWS_SECRET_ACCESS_KEY}}
    else error("ODF account Secret lacks S3 keys") end
  ' >"$temporary_dir/odf-credentials.json"
  if exists secret "$artifact_secret_name"; then
    validate_odf_credential_owner
    # Secret values stay in private files/stdin, never shell arguments or logs.
    jq '{data:.data}' "$temporary_dir/odf-credentials.json" >"$temporary_dir/odf-credentials-patch.json"
    kube patch secret "$artifact_secret_name" -n "$namespace" --type=merge --patch-file "$temporary_dir/odf-credentials-patch.json" >/dev/null
  else
    kube create -f "$temporary_dir/odf-credentials.json" >/dev/null
  fi
  local bucket_job
  bucket_job="$(kube create -f - -o name <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  generateName: carewright-odf-buckets-
  namespace: $namespace
  labels:
    app.kubernetes.io/managed-by: carewright-bootstrap
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 150
  ttlSecondsAfterFinished: 600
  template:
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      nodeSelector: {kubernetes.io/os: linux${minio_node_arch:+, kubernetes.io/arch: $minio_node_arch}}
      securityContext:
        runAsNonRoot: true
        seccompProfile: {type: RuntimeDefault}
      containers:
        - name: buckets
          image: $minio_image
          imagePullPolicy: Always
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities: {drop: [ALL]}
          command: [/bin/sh, -ec]
          args:
            - |
              export MC_CONFIG_DIR=/tmp/.mc
              mc alias set carewright "\$S3_ENDPOINT" "\$AWS_ACCESS_KEY_ID" "\$AWS_SECRET_ACCESS_KEY" >/dev/null
              for bucket in "\$ARTIFACT_BUCKET" "\$PHI_BUCKET"; do
                mc mb --ignore-existing "carewright/\$bucket"
                # Check actual writes/reads/deletes, not only bucket existence.
                probe="carewright/\$bucket/.carewright-bootstrap-\$HOSTNAME"
                printf 'synthetic-bootstrap-probe' >/tmp/probe
                mc cp /tmp/probe "\$probe" >/dev/null
                mc cat "\$probe" >/tmp/readback
                [ "\$(cat /tmp/readback)" = synthetic-bootstrap-probe ]
                mc rm "\$probe" >/dev/null
              done
          envFrom:
            - secretRef: {name: $artifact_secret_name}
          env:
            - {name: S3_ENDPOINT, value: '$artifact_endpoint'}
            - {name: ARTIFACT_BUCKET, value: '$artifact_bucket'}
            - {name: PHI_BUCKET, value: '$phi_bucket'}
          resources:
            requests: {cpu: 50m, memory: 64Mi}
            limits: {cpu: '1', memory: 256Mi}
          volumeMounts:
            - {name: scratch, mountPath: /tmp}
      volumes:
        - name: scratch
          emptyDir: {}
EOF
)"
  [[ "$bucket_job" == job.batch/carewright-odf-buckets-* ]] || die 'Unexpected ODF bucket Job identity'
  kube wait --for=condition=Complete "$bucket_job" -n "$namespace" --timeout=180s || die "ODF bucket initialization/access verification failed; inspect $bucket_job (no bucket ownership/policy changes attempted)"
  kube delete "$bucket_job" -n "$namespace" --wait=false >/dev/null
  log 'ODF buckets ready and S3 read/write/delete checks passed for both buckets'
}

ensure_artifact_store() {
  if [[ "$artifact_backend" == odf ]]; then ensure_odf; else ensure_minio; fi
}

ensure_minio_secrets() {
  local artifact_secret
  if exists secret minio-credentials; then
    kube get secret minio-credentials -n "$namespace" -o json | jq -e '.data.MINIO_ROOT_USER and .data.MINIO_ROOT_PASSWORD' >/dev/null || die 'Existing minio-credentials lacks MINIO_ROOT_USER or MINIO_ROOT_PASSWORD'
    log 'Reusing minio-credentials Secret'
  else
    printf %s "$minio_root_user" >"$temporary_dir/minio-user"
    if [[ -n "$minio_password_file" ]]; then
      tr -d '\r\n' <"$minio_password_file" >"$temporary_dir/minio-password"
    else
      openssl rand -hex 24 | tr -d '\n' >"$temporary_dir/minio-password"
    fi
    [[ "$(wc -c <"$temporary_dir/minio-password")" -ge 8 ]] || die 'MinIO password must be at least eight characters'
    kube create secret generic minio-credentials -n "$namespace" \
      --from-file=MINIO_ROOT_USER="$temporary_dir/minio-user" \
      --from-file=MINIO_ROOT_PASSWORD="$temporary_dir/minio-password"
  fi

  if exists secret carewright-artifact-credentials; then
    artifact_secret="$temporary_dir/artifact-credentials.json"
    kube get secret carewright-artifact-credentials -n "$namespace" -o json >"$artifact_secret"
    jq -e '.data.ARTIFACT_STORE_ACCESS_KEY and .data.ARTIFACT_STORE_SECRET_KEY' "$artifact_secret" >/dev/null || die 'Existing artifact credential Secret has incompatible keys'
    if jq -e '.data.AWS_ACCESS_KEY_ID == .data.ARTIFACT_STORE_ACCESS_KEY and .data.AWS_SECRET_ACCESS_KEY == .data.ARTIFACT_STORE_SECRET_KEY' "$artifact_secret" >/dev/null; then
      log 'Reusing carewright-artifact-credentials Secret'
    else
      jq -c '{data:{AWS_ACCESS_KEY_ID:.data.ARTIFACT_STORE_ACCESS_KEY,AWS_SECRET_ACCESS_KEY:.data.ARTIFACT_STORE_SECRET_KEY}}' "$artifact_secret" >"$temporary_dir/artifact-credentials-patch.json"
      kube patch secret carewright-artifact-credentials -n "$namespace" --type=merge --patch-file "$temporary_dir/artifact-credentials-patch.json" >/dev/null
      log 'Added AWS credential aliases to carewright-artifact-credentials Secret'
    fi
  else
    kube get secret minio-credentials -n "$namespace" -o json | jq -e --arg ns "$namespace" '
      {apiVersion:"v1", kind:"Secret", metadata:{name:"carewright-artifact-credentials",namespace:$ns,labels:{"app.kubernetes.io/managed-by":"carewright-bootstrap"}},type:"Opaque",data:{ARTIFACT_STORE_ACCESS_KEY:.data.MINIO_ROOT_USER,ARTIFACT_STORE_SECRET_KEY:.data.MINIO_ROOT_PASSWORD,AWS_ACCESS_KEY_ID:.data.MINIO_ROOT_USER,AWS_SECRET_ACCESS_KEY:.data.MINIO_ROOT_PASSWORD}}
    ' | kube create -f -
  fi
}

ensure_llm_secret() {
  if exists secret carewright-llm-credentials; then
    kube get secret carewright-llm-credentials -n "$namespace" -o json | jq -e '.data.LLM_API_KEY' >/dev/null || die 'Existing LLM credential Secret lacks LLM_API_KEY'
    log 'Reusing carewright-llm-credentials Secret'
  elif [[ -n "$llm_key_file" ]]; then
    tr -d '\r\n' <"$llm_key_file" >"$temporary_dir/llm-key"
    [[ -s "$temporary_dir/llm-key" ]] || die 'LLM key file is empty after trimming newlines'
    kube create secret generic carewright-llm-credentials -n "$namespace" --from-file=LLM_API_KEY="$temporary_dir/llm-key"
  elif exists secret llm-api-key; then
    kube get secret llm-api-key -n "$namespace" -o json | jq -e --arg ns "$namespace" '
      (.data.LLM_API_KEY // .data.OPENAI_API_KEY) as $key |
      if $key == null then error("llm-api-key has no LLM_API_KEY or OPENAI_API_KEY") else
        {apiVersion:"v1",kind:"Secret",metadata:{name:"carewright-llm-credentials",namespace:$ns,labels:{"app.kubernetes.io/managed-by":"carewright-bootstrap"}},type:"Opaque",data:{LLM_API_KEY:$key}}
      end
    ' | kube create -f -
  else
    die 'Provide LLM_API_KEY_FILE or an existing llm-api-key Secret'
  fi
}

ensure_minio() {
  if exists deployment minio; then
    kube get deployment minio -n "$namespace" -o json | jq -e '
      any(.spec.template.spec.containers[]; .name == "minio" and any(.envFrom[]?; .secretRef.name == "minio-credentials")) and
      any(.spec.template.spec.volumes[]?; .persistentVolumeClaim.claimName == "minio-data")
    ' >/dev/null || die 'Existing MinIO Deployment does not use minio-credentials and minio-data; refusing to adopt it'
  fi
  ensure_minio_secrets
  if ! exists pvc minio-data; then
    kube create -f - <<EOF
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: minio-data
  namespace: $namespace
  labels:
    app.kubernetes.io/managed-by: carewright-bootstrap
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: $storage_class
  resources:
    requests:
      storage: $minio_storage
EOF
  fi
  if ! exists deployment minio; then
    kube create -f - <<EOF
apiVersion: apps/v1
kind: Deployment
metadata:
  name: minio
  namespace: $namespace
  labels:
    app.kubernetes.io/managed-by: carewright-bootstrap
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app: minio
  template:
    metadata:
      labels:
        app: minio
    spec:
      nodeSelector: {kubernetes.io/os: linux${minio_node_arch:+, kubernetes.io/arch: $minio_node_arch}}
      containers:
        - name: minio
          image: $minio_image
          imagePullPolicy: IfNotPresent
          args: [server, /data, --console-address, ':9001']
          envFrom:
            - secretRef:
                name: minio-credentials
          ports:
            - {name: api, containerPort: 9000}
            - {name: console, containerPort: 9001}
          readinessProbe:
            httpGet: {path: /minio/health/ready, port: api}
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet: {path: /minio/health/live, port: api}
            initialDelaySeconds: 15
            periodSeconds: 10
          resources:
            requests: {cpu: 100m, memory: 256Mi}
            limits: {cpu: '1', memory: 1Gi}
          volumeMounts:
            - {name: data, mountPath: /data}
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: minio-data
EOF
  else
    if kube get deployment minio -n "$namespace" -o json | jq -e '.metadata.labels["app.kubernetes.io/managed-by"] == "carewright-bootstrap"' >/dev/null; then
      current_image="$(kube get deployment minio -n "$namespace" -o json | jq -r '.spec.template.spec.containers[] | select(.name == "minio") | .image')"
      if [[ "$current_image" != "$minio_image" ]]; then
        kube set image deployment/minio -n "$namespace" "minio=$minio_image"
        log "Updated bootstrap-managed MinIO image to $minio_image"
      else
        log 'Reusing bootstrap-managed MinIO Deployment'
      fi
    else
      log 'Reusing existing MinIO Deployment without changing its image or storage'
    fi
  fi
  if ! exists service minio; then
    kube create -f - <<EOF
apiVersion: v1
kind: Service
metadata:
  name: minio
  namespace: $namespace
  labels:
    app.kubernetes.io/managed-by: carewright-bootstrap
spec:
  selector: {app: minio}
  ports:
    - {name: api, port: 9000, targetPort: api}
    - {name: console, port: 9001, targetPort: console}
EOF
  fi
  kube get service minio -n "$namespace" -o json | jq -e '
    ([.spec.ports[].port] | (index(9000) != null and index(9001) != null)) and
    (.spec.selector.app == "minio" or .spec.selector["app.kubernetes.io/name"] == "minio")
  ' >/dev/null || die 'Existing MinIO Service must target a MinIO pod on ports 9000 and 9001'
  kube rollout status deployment/minio -n "$namespace" --timeout=300s
  kube exec -n "$namespace" deployment/minio -- /usr/bin/mc --version >/dev/null || die 'MinIO image must contain /usr/bin/mc for bucket initialization'

  # The official MinIO server image includes mc and a shell. Reuse the pod so
  # no separate init image needs registry access. Credentials stay in pod env.
  kube exec -n "$namespace" deployment/minio -- /bin/sh -ec '
    export MC_CONFIG_DIR=/tmp/.mc
    mc alias set carewright http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
    mc mb --ignore-existing "carewright/$1" "carewright/$2"
  ' -- "$artifact_bucket" "$phi_bucket"

  if [[ "$expose_minio_console" == 1 ]]; then
    if exists route minio-console; then
      kube get route minio-console -n "$namespace" -o json | jq -e '
        .spec.to.name == "minio" and .spec.port.targetPort == "console" and .spec.tls.termination == "edge"
      ' >/dev/null || die 'Existing minio-console Route is not HTTPS edge-terminated to the MinIO console'
    else
      kube create -f - <<EOF
apiVersion: route.openshift.io/v1
kind: Route
metadata:
  name: minio-console
  namespace: $namespace
  labels:
    app.kubernetes.io/managed-by: carewright-bootstrap
spec:
  to:
    kind: Service
    name: minio
  port:
    targetPort: console
  tls:
    termination: edge
    insecureEdgeTerminationPolicy: Redirect
EOF
    fi
  fi
}

ensure_security_secrets() {
  if [[ "$operator_managed_security" == 1 ]]; then
    log 'Application Secret generation deferred to operator (default behavior)'
    return
  fi
  local secret key file
  local -a arguments
  for secret in carewright-service-tokens carewright-approval-signing-key carewright-session-signing-key carewright-ingester-signing-key; do
    local -a keys
    if [[ "$secret" == carewright-service-tokens ]]; then
      keys=(SERVICE_TOKEN_ACP_BFF SERVICE_TOKEN_ACP_DECISION_ENGINE SERVICE_TOKEN_ACP_LLM_REASONING SERVICE_TOKEN_ACP_PATIENT_DATA SERVICE_TOKEN_ACP_FHIR_GENERATION SERVICE_TOKEN_ACP_FHIR_SERVER SERVICE_TOKEN_CPG_BFF SERVICE_TOKEN_CPG_INGESTION SERVICE_TOKEN_CPG_LLM_ANALYSIS SERVICE_TOKEN_CPG_ASSEMBLY SERVICE_TOKEN_CPG_DELIVERY)
    else
      case "$secret" in
        carewright-approval-signing-key) keys=(APPROVAL_SIGNING_KEY) ;;
        carewright-session-signing-key) keys=(SESSION_SIGNING_KEY) ;;
        carewright-ingester-signing-key) keys=(CPG_SIGNING_KEY) ;;
      esac
    fi
    if exists secret "$secret"; then
      for key in "${keys[@]}"; do
        kube get secret "$secret" -n "$namespace" -o json | jq -e --arg key "$key" '.data[$key] | strings | length > 0' >/dev/null || die "Existing $secret lacks $key"
      done
      log "Reusing $secret Secret"
      continue
    fi
    arguments=()
    for key in "${keys[@]}"; do
      file="$temporary_dir/$key"
      (umask 077; openssl rand -hex 32 | tr -d '\n' >"$file")
      arguments+=("--from-file=$key=$file")
    done
    kube create secret generic "$secret" -n "$namespace" "${arguments[@]}" >/dev/null
  done
}

ensure_openshell() {
  local uid_range group_range run_uid run_gid
  local -a chart_values
  chart_values=(--set server.disableTls=true --set server.auth.allowUnauthenticatedUsers=true --set server.telemetryEnabled=false)
  if [[ "$platform" == openshift ]]; then
    uid_range="$(kube get namespace "$namespace" -o jsonpath='{.metadata.annotations.openshift\.io/sa\.scc\.uid-range}')"
    group_range="$(kube get namespace "$namespace" -o jsonpath='{.metadata.annotations.openshift\.io/sa\.scc\.supplemental-groups}')"
    run_uid="${uid_range%%/*}"
    run_gid="${group_range%%/*}"
    [[ "$run_uid" =~ ^[0-9]+$ ]] || die "Namespace $namespace has no OpenShift UID range"
    if [[ ! "$run_gid" =~ ^[0-9]+$ ]]; then run_gid="$run_uid"; fi
    chart_values+=(--set "securityContext.runAsUser=$run_uid" --set "podSecurityContext.fsGroup=$run_gid")
  fi

  if helm_cluster status "$release" -n "$namespace" >/dev/null 2>&1; then
    validate_openshell_helm_release
    log "Reusing OpenShell Helm release $release ($openshell_version)"
  elif gateway_compatible; then
    log "Reusing compatible non-Helm OpenShell gateway $release"
  else
    if exists statefulset "$release" || exists service "$release"; then
      die "Existing $release gateway is incompatible; refusing to replace it"
    fi
    log "Installing OpenShell Helm chart $openshell_version"
    helm_cluster upgrade --install "$release" oci://ghcr.io/nvidia/openshell/helm-chart \
      --version "$openshell_version" --namespace "$namespace" --wait --timeout 10m \
      --set-string fullnameOverride="$release" \
      --set-string server.sandboxNamespace="$namespace" \
      --set-string server.workspaceStorageClass="$storage_class" \
      "${chart_values[@]}"
  fi
  if [[ "$platform" == openshift ]]; then
    openshift adm policy add-scc-to-user privileged -z "${release}-sandbox" -n "$namespace" >/dev/null
  fi
  kube rollout status "statefulset/$release" -n "$namespace" --timeout=300s
  exists service "$release" || die "OpenShell gateway Service $release is missing"
}

ensure_service_proxy() {
  local resource kind name owner config_hash
  for resource in configmap/openshell-service-proxy deployment/openshell-service-proxy service/openshell-service-proxy networkpolicy/openshell-service-proxy; do
    kind="${resource%%/*}"
    name="${resource#*/}"
    if exists "$kind" "$name"; then
      owner="$(kube -n "$namespace" get "$kind" "$name" -o jsonpath='{.metadata.labels.app\.kubernetes\.io/managed-by}')"
      [[ "$owner" == carewright-bootstrap ]] || die "Existing $resource is not bootstrap-managed; refusing to overwrite it"
    fi
  done
  sed -e "s/__NAMESPACE__/$namespace/g" \
      -e "s/__RELEASE__/$release/g" \
      -e "s|__PROXY_IMAGE__|$service_proxy_image|g" \
      "$repo_dir/config/bootstrap/openshell-service-proxy.yaml.tmpl" >"$temporary_dir/openshell-service-proxy-draft.yaml"
  config_hash="$(openssl dgst -sha256 "$temporary_dir/openshell-service-proxy-draft.yaml" | awk '{print $NF}')"
  sed "s/__CONFIG_SHA__/$config_hash/g" "$temporary_dir/openshell-service-proxy-draft.yaml" >"$temporary_dir/openshell-service-proxy.yaml"
  kube apply -f "$temporary_dir/openshell-service-proxy.yaml"
  kube rollout status deployment/openshell-service-proxy -n "$namespace" --timeout=300s || die 'OpenShell service proxy is not ready'
  exists service openshell-service-proxy || die 'OpenShell service proxy Service is missing'
  log "Sandbox HTTP proxy ready at http://openshell-service-proxy.$namespace.svc.cluster.local:8080"
}

start_gateway_port_forward() {
  # exec is essential here: cleanup must own the client PID, not a wrapper
  # subshell whose Kubernetes child could outlive it.
  (exec "${kube_command[@]}" port-forward -n "$namespace" "statefulset/$release" "$openshell_port:8080" "$openshell_health_port:8081") >"$temporary_dir/port-forward.log" 2>&1 &
  port_forward_pid=$!
}

render_s3_profile() {
  sed -e "s/__PROFILE_ID__/$artifact_profile/g" -e "s/__S3_HOST__/$artifact_host/g" \
      -e "s/__S3_PORT__/$artifact_port/g" \
      "$repo_dir/config/bootstrap/profiles/carewright-s3.yaml.tmpl" >"$temporary_dir/$artifact_profile.yaml"
}

ensure_profiles() {
  local endpoint health_endpoint catalog profile id host port profile_version profile_list_ok
  endpoint="http://127.0.0.1:$openshell_port"
  health_endpoint="http://127.0.0.1:$openshell_health_port"
  start_gateway_port_forward
  for _ in {1..30}; do
    if curl -fsS "$health_endpoint/readyz" >/dev/null 2>&1; then break; fi
    kill -0 "$port_forward_pid" 2>/dev/null || die "Gateway port-forward failed: $(tail -n 3 "$temporary_dir/port-forward.log")"
    sleep 1
  done
  kill -0 "$port_forward_pid" 2>/dev/null || die "Gateway port-forward exited: $(tail -n 3 "$temporary_dir/port-forward.log")"
  curl -fsS "$health_endpoint/readyz" >/dev/null || die 'Gateway readiness endpoint is unreachable through port-forward'

  render_s3_profile
  sed -e "s/__LLM_HOST__/$llm_host/g" -e "s/__LLM_PORT__/$llm_port/g" "$repo_dir/config/bootstrap/profiles/carewright-openai.yaml.tmpl" >"$temporary_dir/carewright-openai.yaml"
  cp "$repo_dir/config/bootstrap/profiles/carewright-service-tokens.yaml.tmpl" "$temporary_dir/carewright-service-tokens.yaml"
  cp "$repo_dir/config/bootstrap/profiles/carewright-approval-signing.yaml.tmpl" "$temporary_dir/carewright-approval-signing.yaml"
  catalog="$temporary_dir/profiles.json"
  profile_list_ok=0
  for _ in {1..10}; do
    if "$openshell_cli" provider profile list --gateway-endpoint "$endpoint" --workspace "$workspace" -o json >"$catalog" 2>"$temporary_dir/profile-list.err"; then
      profile_list_ok=1
      break
    fi
    sleep 1
  done
  ((profile_list_ok)) || die "OpenShell profile API unavailable: $(tail -n 3 "$temporary_dir/profile-list.err")"
  for id in carewright-service-tokens carewright-approval-signing; do
    profile="$temporary_dir/$id.yaml"
    if jq -e --arg id "$id" 'any(.[]; .id == $id)' "$catalog" >/dev/null; then
      # Match credential names before reusing a profile; no credentials are printed.
      while read -r key; do
        jq -e --arg id "$id" --arg key "$key" 'any(.[]; .id == $id and any(.credentials[]; (.env_vars // []) | index($key) != null))' "$catalog" >/dev/null || die "Existing $id lacks $key"
      done < <(sed -n 's/.*env_vars: \[\(.*\)\]/\1/p' "$profile")
    else
      "$openshell_cli" provider profile lint --file "$profile" --gateway-endpoint "$endpoint" --workspace "$workspace"
      "$openshell_cli" provider profile import --file "$profile" --gateway-endpoint "$endpoint" --workspace "$workspace"
    fi
  done
  for id in "$artifact_profile" carewright-openai; do
    profile="$temporary_dir/$id.yaml"
    if [[ "$id" == "$artifact_profile" ]]; then host="$artifact_host"; port="$artifact_port"; else host="$llm_host"; port="$llm_port"; fi
    if jq -e --arg id "$id" 'any(.[]; .id == $id)' "$catalog" >/dev/null; then
      jq -e --arg id "$id" --arg host "$host" --argjson port "$port" '
        any(.[]; .id == $id and any(.endpoints[]; .host == $host and .port == $port))
      ' "$catalog" >/dev/null || die "Existing profile $id has a different endpoint; review it manually"
      if [[ "$id" == "$artifact_profile" ]]; then
        jq -e --arg id "$id" 'any(.[]; .id == $id and (
          (any(.credentials[]; (.env_vars // []) | index("ARTIFACT_STORE_ACCESS_KEY") != null) and
           any(.credentials[]; (.env_vars // []) | index("ARTIFACT_STORE_SECRET_KEY") != null)) or
          (any(.credentials[]; (.env_vars // []) | index("AWS_ACCESS_KEY_ID") != null) and
           any(.credentials[]; (.env_vars // []) | index("AWS_SECRET_ACCESS_KEY") != null))))' "$catalog" >/dev/null || die "Existing $id profile has incompatible credential keys"
        if jq -e --arg id "$id" --arg host "$host" --argjson port "$port" 'any(.[]; .id == $id and
          any(.credentials[]; (.env_vars // []) | index("ARTIFACT_STORE_ACCESS_KEY") != null) and
          any(.credentials[]; (.env_vars // []) | index("ARTIFACT_STORE_SECRET_KEY") != null) and
          any(.credentials[]; (.env_vars // []) | index("AWS_ACCESS_KEY_ID") != null) and
          any(.credentials[]; (.env_vars // []) | index("AWS_SECRET_ACCESS_KEY") != null) and
          any(.endpoints[]; .host == $host and .port == $port and .credential_signing == "sigv4" and .signing_service == "s3" and .signing_region == "us-east-1"))' "$catalog" >/dev/null; then
          log "Reusing OpenShell profile $id"
        else
          "$openshell_cli" provider profile export "$id" --gateway-endpoint "$endpoint" --workspace "$workspace" -o json >"$temporary_dir/$id-current.json"
          profile_version="$(jq -er '.resource_version | select(type == "number" and . > 0)' "$temporary_dir/$id-current.json")" || die "Cannot determine resource version for OpenShell profile $id"
          cp "$profile" "$temporary_dir/$id-update.yaml"
          printf 'resource_version: %s\n' "$profile_version" >>"$temporary_dir/$id-update.yaml"
          "$openshell_cli" provider profile update "$id" --file "$temporary_dir/$id-update.yaml" --gateway-endpoint "$endpoint" --workspace "$workspace"
          log "Updated OpenShell profile $id for S3 SigV4 signing"
        fi
      else
        jq -e --arg id "$id" 'any(.[]; .id == $id and
          any(.credentials[]; (.env_vars // []) | index("LLM_API_KEY") != null))' "$catalog" >/dev/null || die 'Existing carewright-openai profile lacks LLM_API_KEY'
        log "Reusing OpenShell profile $id"
      fi
    else
      "$openshell_cli" provider profile lint --file "$profile" --gateway-endpoint "$endpoint" --workspace "$workspace"
      "$openshell_cli" provider profile import --file "$profile" --gateway-endpoint "$endpoint" --workspace "$workspace"
    fi
  done
}

ensure_sonataflow_platform() {
  local platform_json platform_uid generation workloads workload
  if exists sonataflowplatform sonataflow-platform; then
    log 'Reusing SonataFlowPlatform sonataflow-platform'
  else
    kube create -f - <<EOF
apiVersion: sonataflow.org/v1alpha08
kind: SonataFlowPlatform
metadata:
  name: sonataflow-platform
  namespace: $namespace
  labels:
    app.kubernetes.io/managed-by: carewright-bootstrap
spec:
  # In SonataFlow 10.2.0, a present service object creates its Deployment even
  # when enabled=false. An empty services block also prevents inheriting services
  # from a cluster platform; do not add disabled dataIndex/jobService objects.
  services: {}
EOF
  fi
  platform_json="$(kube get sonataflowplatform sonataflow-platform -n "$namespace" -o json)" || die 'Cannot read SonataFlowPlatform'
  if jq -e '.spec.services | (.dataIndex.enabled == false) or (.jobService.enabled == false)' <<<"$platform_json" >/dev/null; then
    die 'SonataFlowPlatform contains disabled service objects that SonataFlow 10.2.0 still deploys; review/remove those objects and their owned workloads separately (see bootstrap prerequisites guide)'
  fi
  platform_uid="$(jq -er '.metadata.uid' <<<"$platform_json")"
  generation="$(jq -er '.metadata.generation' <<<"$platform_json")"
  kube wait --for=jsonpath='{.status.observedGeneration}'="$generation" sonataflowplatform/sonataflow-platform -n "$namespace" --timeout=300s || die 'SonataFlowPlatform has not reconciled its current generation'
  kube wait --for=jsonpath='{.status.conditions[?(@.type=="Succeed")].status}'=True sonataflowplatform/sonataflow-platform -n "$namespace" --timeout=300s || die 'SonataFlowPlatform did not become ready'
  # Succeed=True describes platform configuration, not service workload health.
  # Preserve existing configuration, but do not report an unhealthy reuse as ready.
  workloads="$(kube get deployments,statefulsets -n "$namespace" -o json)" || die 'Cannot check SonataFlowPlatform workloads'
  while IFS= read -r workload; do
    [[ -n "$workload" ]] || continue
    kube rollout status "$workload" -n "$namespace" --timeout=300s || die "SonataFlowPlatform workload $workload is not ready"
  done < <(jq -r --arg uid "$platform_uid" '.items[] | select(any(.metadata.ownerReferences[]?; .uid == $uid and .controller == true)) | (.kind | ascii_downcase) + "/" + .metadata.name' <<<"$workloads")
}

ensure_image_pull() {
  if [[ "$platform" != openshift ]]; then
    log 'Skipping OpenShift internal-registry image-puller grants on Kubernetes; use pullable images/imagePullSecrets'
    return
  fi
  if [[ -z "$image_source_namespace" || "$image_source_namespace" == "$namespace" ]]; then return; fi
  if kube get namespace "$image_source_namespace" >/dev/null 2>&1; then
    openshift policy add-role-to-user system:image-puller "system:serviceaccount:${namespace}:${release}-sandbox" -n "$image_source_namespace" >/dev/null
    openshift policy add-role-to-user system:image-puller "system:serviceaccount:${namespace}:default" -n "$image_source_namespace" >/dev/null
    log "Granted sandbox and default workload image pull from $image_source_namespace"
  else
    log "Image namespace $image_source_namespace is absent; skipping internal-registry pull grant"
  fi
}

configure_cluster
configure_artifact_store
preflight_platform_options
ensure_network_policy_cni
preflight_credentials
preflight_openshell_ownership
ensure_storage_class
preflight_artifact_store
prepare_cli
log "Target namespace: $namespace"
ensure_namespace
ensure_agent_sandbox
ensure_sonataflow_operator
ensure_artifact_store
ensure_llm_secret
ensure_security_secrets
ensure_openshell
ensure_service_proxy
ensure_profiles
ensure_sonataflow_platform
ensure_image_pull

log 'Prerequisites are ready. Install carewright-operator next.'
printf '\nPipeline CR inputs:\n'
printf '  spec.sandbox.gateway.endpoint: http://%s.%s.svc.cluster.local:8080\n' "$release" "$namespace"
printf '  spec.sandbox.gateway.insecure: true\n'
printf '  sandbox HTTP gateway URL: http://openshell-service-proxy.%s.svc.cluster.local:8080\n' "$namespace"
printf '  spec.sandbox.workspace: %s\n' "$workspace"
printf '  spec.artifactStore.url: %s\n' "$artifact_endpoint"
printf '  spec.artifactStore.artifactBucket: %s\n' "$artifact_bucket"
printf '  spec.artifactStore.phiBucket: %s\n' "$phi_bucket"
printf '  spec.artifactStore.credentials: {type: %s, secretRef: {name: %s}}\n' "$artifact_profile" "$artifact_secret_name"
printf '  spec.llm.url: %s\n' "$llm_origin"
printf '  spec.llm.model: %s\n' "$llm_model"
printf '  spec.llm.credentials: {type: carewright-openai, secretRef: {name: carewright-llm-credentials}}\n'
if [[ "$expose_minio_console" == 1 ]]; then
  console_host="$(kube get route minio-console -n "$namespace" -o jsonpath='{.spec.host}')"
  printf '  MinIO console: https://%s\n' "$console_host"
fi

if [[ "$operator_managed_security" == 1 ]]; then
  printf '  spec.security: {managedSecrets: true}\n'
  printf '  Default-named application Secrets are generated/reused; custom references must exist.\n'
  printf '  Local provider files default to disabled; synthetic deployments may explicitly opt in with spec.security.localCredentialFiles: true (NON-SECRET config channel).\n'
else
  printf '  spec.serviceTokens: {type: carewright-service-tokens, secretRef: {name: carewright-service-tokens}}\n'
  printf '  writer spec.approvalSigning: {type: carewright-approval-signing, secretRef: {name: carewright-approval-signing-key}}\n'

  printf '  writer spec.sessionSigning: {secretRef: {name: carewright-session-signing-key}}\n'
  printf '  ingester spec.signing: {secretRef: {name: carewright-ingester-signing-key}}\n'
fi
