#!/usr/bin/env bash
# Real cluster acceptance, reusable on OpenShift and Kind. Creates only a fresh
# dedicated namespace and its own Helm release; never changes kubectl context.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
: "${KUBECONFIG:?Set an explicit single-file KUBECONFIG}"
: "${KUBE_CONTEXT:?Set KUBE_CONTEXT explicitly}"
: "${A3_ENVIRONMENT:?Set kind or openshift}"
: "${A3_CONTROLLER_IMAGE:?Set the candidate test-manager image (includes /a3-probe)}"
: "${A3_PROBE_IMAGE:?Set the synthetic a3-probe image}"
[[ "$A3_ENVIRONMENT" == kind || "$A3_ENVIRONMENT" == openshift ]] || exit 2
[[ "$A3_CONTROLLER_IMAGE" == quay.io/carewright/* && "$A3_PROBE_IMAGE" == quay.io/carewright/* ]] || exit 2
export A3_RUN_ID="${A3_RUN_ID:-$(openssl rand -hex 4)}"
export A3_NAMESPACE="${A3_NAMESPACE:-a3-$A3_RUN_ID}"
[[ "$A3_RUN_ID" =~ ^[a-z0-9]{1,12}$ && "$A3_NAMESPACE" =~ ^a3-[a-z0-9-]+$ ]] || { echo 'Use a fresh a3- namespace and simple run id' >&2; exit 2; }
export A3_GATEWAY_RELEASE="${A3_NAMESPACE}-openshell"
export A3_CANDIDATE_SHA="${A3_CANDIDATE_SHA:-$(git rev-parse HEAD)}"
export A3_EVIDENCE_DIR="${A3_EVIDENCE_DIR:-$(pwd)/test-results/a3-$A3_ENVIRONMENT-$A3_RUN_ID}"
mkdir -p "$A3_EVIDENCE_DIR"
A3_EVIDENCE_DIR="$(cd "$A3_EVIDENCE_DIR" && pwd)"; export A3_EVIDENCE_DIR
kube_cli="${KUBECTL:-kubectl}"
kube() { "$kube_cli" --context "$KUBE_CONTEXT" "$@"; }
created=0
cleanup() {
  local status=$?
  trap - EXIT
  if ((created)); then
    # These resources are all synthetic. Never dump Secrets or token files.
    kube -n "$A3_NAMESPACE" get pods,deployments,statefulsets,sandboxrequests -o json >"$A3_EVIDENCE_DIR/resources.json" 2>/dev/null || true
    kube -n "$A3_NAMESPACE" get events -o json >"$A3_EVIDENCE_DIR/events.json" 2>/dev/null || true
    if [[ "${A3_KEEP_RESOURCES:-0}" != 1 ]]; then
      helm --kube-context "$KUBE_CONTEXT" uninstall "$A3_GATEWAY_RELEASE" -n "$A3_NAMESPACE" --wait --timeout 2m >/dev/null 2>&1 || true
      if [[ "${OPENSHELL_ENABLE_PUBLIC_DISCOVERY:-0}" == 1 ]]; then
        kube delete clusterrolebinding "$A3_GATEWAY_RELEASE-issuer-discovery" --ignore-not-found >/dev/null || status=1
      fi
      kube delete namespace "$A3_NAMESPACE" --wait=false >/dev/null || status=1
    fi
  fi
  exit "$status"
}
trap cleanup EXIT
# Exit before mutations if either prerequisite or ownership check fails.
kube get crd sandboxes.agents.x-k8s.io sandboxrequests.apps.carewright.io >/dev/null
if kube get namespace "$A3_NAMESPACE" >/dev/null 2>&1; then echo 'Refusing to reuse an existing namespace' >&2; exit 1; fi
kube create namespace "$A3_NAMESPACE"
created=1
kube label namespace "$A3_NAMESPACE" "carewright.io/a3-run=$A3_RUN_ID" pod-security.kubernetes.io/enforce=privileged
for attempt in 1 2; do
  CAREWRIGHT_NAMESPACE="$A3_NAMESPACE" OPENSHELL_RELEASE="$A3_GATEWAY_RELEASE" \
    OPENSHELL_VERSION=0.1.12 OPENSHELL_PLATFORM="$A3_ENVIRONMENT" scripts/bootstrap-openshell.sh \
    >"$A3_EVIDENCE_DIR/bootstrap-$attempt.log" 2>&1
done
kube kustomize config/tests/gateway-a3 | sed "s/a3-placeholder/$A3_NAMESPACE/g" >"$A3_EVIDENCE_DIR/controller.yaml"
# Image replacement is structural, not shell/YAML interpolation of user data.
kube create --dry-run=client --validate=false -f "$A3_EVIDENCE_DIR/controller.yaml" -o json | \
  jq -s --arg image "$A3_CONTROLLER_IMAGE" '{apiVersion: "v1", kind: "List", items: [.[] | if .kind == "List" then .items[] else . end]} | (.items[] | select(.kind == "Deployment") | .spec.template.spec.containers[] | select(.name == "manager") | .image) = $image' >"$A3_EVIDENCE_DIR/controller-images.json"
kube apply -f "$A3_EVIDENCE_DIR/controller-images.json"
kube -n "$A3_NAMESPACE" rollout status deployment/a3-controller-manager --timeout=3m
A3_RUN=1 go test ./test/a3 -run '^TestA3GatewayAcceptance$' -count=1 -v -timeout=26m \
  | tee "$A3_EVIDENCE_DIR/acceptance.log"
NAMESPACE="$A3_NAMESPACE" ENVIRONMENT="$A3_ENVIRONMENT" \
  A3_EVIDENCE_FILE="$A3_EVIDENCE_DIR/gateway-a3.json" \
  bash ../tests/security/access-matrix.sh --gateway-only | tee "$A3_EVIDENCE_DIR/access-matrix.md"
