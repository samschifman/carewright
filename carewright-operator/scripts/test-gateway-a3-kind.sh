#!/usr/bin/env bash
# Disposable real Kind cluster. All runtime images are loaded under Carewright
# names; no registry pushes, existing cluster changes or global kubeconfig edits.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
kind_cli="${KIND:-kind}"
engine="${CONTAINER_ENGINE:-docker}"
version=0.1.12
agent_version=v0.5.4
run_id="$(openssl rand -hex 4)"
cluster="a3-$run_id"
temporary="$(mktemp -d)"
export KUBECONFIG="$temporary/kubeconfig"
export KUBE_CONTEXT="kind-$cluster"
export KUBECTL=kubectl
export A3_RUN_ID="$run_id"
export A3_ENVIRONMENT=kind
export A3_EVIDENCE_DIR="${A3_EVIDENCE_DIR:-$(pwd)/test-results/a3-kind-$run_id}"
mkdir -p "$A3_EVIDENCE_DIR"
A3_EVIDENCE_DIR="$(cd "$A3_EVIDENCE_DIR" && pwd)"; export A3_EVIDENCE_DIR
created=0
cleanup() {
  local status=$?
  trap - EXIT
  if ((created)); then
    "$kind_cli" export logs --name "$cluster" "$A3_EVIDENCE_DIR/kind-logs" >/dev/null 2>&1 || true
    if [[ "${A3_KEEP_RESOURCES:-0}" != 1 ]]; then "$kind_cli" delete cluster --name "$cluster" >/dev/null || status=1; fi
  fi
  if [[ "${A3_KEEP_RESOURCES:-0}" == 1 ]]; then printf 'Retained test kubeconfig: %s\n' "$KUBECONFIG"
  else rm -r -- "$temporary"; fi
  exit "$status"
}
trap cleanup EXIT
for tool in "$kind_cli" "$engine" kubectl helm go curl jq openssl; do command -v "$tool" >/dev/null; done
if [[ "$engine" == podman ]]; then export KIND_EXPERIMENTAL_PROVIDER=podman; fi
# Pulling/mapping upstream test artifacts happens on the workstation, not in
# workload manifests. This does not publish or assert availability of mirrors.
node_source="${A3_KIND_NODE_SOURCE:-docker.io/kindest/node:v1.34.11@sha256:44e222ee2132dab25ff87301682f89eb82c7880ea3a1bf543bfe9708fd08d67d}"
node_image=quay.io/carewright/kindest-node:a3-v1.34.11
"$engine" pull "$node_source"
"$engine" tag "$node_source" "$node_image"
created=1
"$kind_cli" create cluster --name "$cluster" --image "$node_image" --kubeconfig "$KUBECONFIG" --wait 180s
load_image() {
  local name="$1" archive="$temporary/image.tar"
  if [[ "$engine" == podman ]]; then "$engine" save --format docker-archive -o "$archive" "$name"
  else "$engine" save -o "$archive" "$name"; fi
  "$kind_cli" load image-archive --name "$cluster" "$archive"
  rm -- "$archive"
}
for image in gateway supervisor sandbox; do
  source="quay.io/ai-openshell/$image:$version"
  target="quay.io/carewright/openshell-$image:$version"
  "$engine" pull "$source"
  "$engine" tag "$source" "$target"
  load_image "$target"
done
curl -fsSL "https://github.com/kubernetes-sigs/agent-sandbox/releases/download/$agent_version/sandbox.yaml" -o "$temporary/agent-sandbox.yaml"
index=0
while read -r source; do
  target="quay.io/carewright/a3-agent-sandbox-$index:$agent_version"
  "$engine" pull "$source"
  "$engine" tag "$source" "$target"
  load_image "$target"
  # Sources are trusted pinned release references, not user substitutions.
  SOURCE="$source" TARGET="$target" python3 - "$temporary/agent-sandbox.yaml" <<'PY'
import os, pathlib, sys
p=pathlib.Path(sys.argv[1]); p.write_text(p.read_text().replace(os.environ['SOURCE'], os.environ['TARGET']))
PY
  index=$((index+1))
done < <(awk '$1 == "image:" && NF > 1 {gsub(/"/, "", $2); print $2}' "$temporary/agent-sandbox.yaml" | sort -u)
kubectl --context "$KUBE_CONTEXT" apply -f "$temporary/agent-sandbox.yaml"
kubectl --context "$KUBE_CONTEXT" -n agent-sandbox-system rollout status deployment/agent-sandbox-controller --timeout=180s
kubectl --context "$KUBE_CONTEXT" apply -k config/crd
arch="$("$engine" info --format '{{.Architecture}}' 2>/dev/null || true)"
if [[ "$arch" != arm64 && "$arch" != amd64 ]]; then
  case "$(uname -m)" in arm64|aarch64) arch=arm64;; x86_64) arch=amd64;; *) exit 1;; esac
fi
CGO_ENABLED=0 GOOS=linux GOARCH="$arch" go build -o "$temporary/manager" ./cmd
CGO_ENABLED=0 GOOS=linux GOARCH="$arch" go build -o "$temporary/a3-probe" ./test/a3probe
sha="$(git rev-parse --short HEAD)"
export A3_CONTROLLER_IMAGE="quay.io/carewright/carewright-operator:a3-$sha"
export A3_PROBE_IMAGE="quay.io/carewright/a3-probe:a3-$sha"
"$engine" build -f test/a3/Containerfile.manager -t "$A3_CONTROLLER_IMAGE" "$temporary"
# OpenShell's normal filesystem policy and Landlock probe expect a standard
# directory skeleton. Keep it minimal, but do not disable runtime protections.
mkdir -p "$temporary/rootfs"/{usr,lib,lib64,etc,opt,bin,sbin,sandbox,tmp,run,var/tmp,home/sandbox}
chmod 1777 "$temporary/rootfs/tmp" "$temporary/rootfs/var/tmp"
"$engine" build -f test/a3probe/Containerfile -t "$A3_PROBE_IMAGE" "$temporary"
load_image "$A3_CONTROLLER_IMAGE"
load_image "$A3_PROBE_IMAGE"
OPENSHELL_ENABLE_PUBLIC_DISCOVERY=1 scripts/test-gateway-a3.sh
