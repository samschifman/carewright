#!/usr/bin/env bash
# Administrative CLI over an already-established gateway port-forward. Uses a
# dedicated SA, not the workstation user's bearer token. No persistent login.
set -Eeuo pipefail
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$script_dir/lib/openshell-auth.sh"
namespace="${CAREWRIGHT_NAMESPACE:-carewright}"
release="${OPENSHELL_RELEASE:-$namespace-openshell}"
endpoint="${OPENSHELL_BOOTSTRAP_ENDPOINT:-https://127.0.0.1:18080}"
cli="${OPENSHELL_CLI:-openshell}"
version="${OPENSHELL_VERSION:-0.1.12}"
[[ "$("$cli" --version)" == "openshell $version" ]] || { echo "CLI must match $version" >&2; exit 1; }
[[ "$endpoint" == https://* ]] || { echo 'CLI endpoint must use verified HTTPS' >&2; exit 1; }
(($#)) || { echo 'Usage: openshell-kube-cli.sh <openshell arguments>' >&2; exit 2; }
temporary="$(mktemp -d)"
trap 'rm -r -- "$temporary"' EXIT
umask 077
oc -n "$namespace" create token "${release}-bootstrap" --audience=carewright-openshell-controller --duration=10m >"$temporary/token"
oc -n "$namespace" get configmap carewright-openshell-gateway-ca -o json | jq -er '.data["ca.crt"]' >"$temporary/ca.crt"
issuer="$(oc get --raw /.well-known/openid-configuration | jq -er .issuer)"
openshell_cli_credentials "$temporary/xdg" "$endpoint" "$issuer" "$temporary/token" "$temporary/ca.crt"
XDG_CONFIG_HOME="$temporary/xdg" OPENSHELL_GATEWAY_INSECURE=false OPENSHELL_NO_BROWSER=1 \
  "$cli" --gateway carewright-bootstrap --gateway-endpoint "$endpoint" "$@"
