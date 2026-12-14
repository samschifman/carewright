#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")/.."
source scripts/lib/openshell-auth.sh
temporary="$(mktemp -d)"
trap 'rm -r -- "$temporary"' EXIT
release=auth-test namespace=auth-test gateway_issuer=https://kubernetes.default.svc
gateway_audience=carewright-openshell-controller storage_class=standard
run_uid=10001 run_gid=10001 gateway_tls_mode=chart
openshell_auth_values >"$temporary/values.json"
jq -e '
  .server.disableTls == false and .server.tls.enableMtls == false and
  .server.auth.allowUnauthenticatedUsers == false and
  .gatewayConfig["openshell.gateway.auth"].allow_unauthenticated_users == false and
  .gatewayConfig["openshell.gateway.mtls_auth"].enabled == false and
  .server.oidc.adminRole == "" and .server.oidc.userRole == "" and
  .server.oidc.audience == "carewright-openshell-controller" and
  .server.oidc.caConfigMapName == "carewright-openshell-issuer-ca" and
  .pkiInitJob.enabled == true
' "$temporary/values.json" >/dev/null
gateway_tls_mode=external
openshell_auth_values | jq -e '.pkiInitJob.enabled == false' >/dev/null
printf 'fixture-only-token\n' >"$temporary/token"
printf 'fixture-only-public-ca\n' >"$temporary/ca.crt"
openshell_cli_credentials "$temporary/xdg" https://127.0.0.1:18080 "$gateway_issuer" "$temporary/token" "$temporary/ca.crt"
profile="$temporary/xdg/openshell/gateways/carewright-bootstrap"
jq -e '.auth_mode == "oidc" and .gateway_endpoint == "https://127.0.0.1:18080"' "$profile/metadata.json" >/dev/null
jq -e '.access_token == "fixture-only-token" and .client_credentials == false' "$profile/oidc_token.json" >/dev/null
[[ ! -e "$profile/mtls/tls.key" && ! -e "$profile/mtls/tls.crt" ]]
# Portable permission assertion: no group/other permission on the credential file.
python3 - "$profile/oidc_token.json" <<'PYMODE'
import os, sys
assert os.stat(sys.argv[1]).st_mode & 0o077 == 0
PYMODE
if [[ -n "${OPENSHELL_CHART_TEST_ARCHIVE:-}" ]]; then
  helm template "$release" "$OPENSHELL_CHART_TEST_ARCHIVE" --namespace "$namespace" \
    --set agentSandbox.preflight.enabled=false -f "$temporary/values.json" >"$temporary/render.yaml"
  for setting in 'allow_unauthenticated_users = false' 'disable_tls = false' 'enabled = false' \
    'admin_role = ""' 'user_role = ""' 'audience = "carewright-openshell-controller"' \
    'ca_bundle = "/etc/openshell-tls/oidc-ca/ca.crt"' \
    'quay.io/carewright/openshell-gateway:0.1.12' \
    'quay.io/carewright/openshell-supervisor:0.1.12' \
    'quay.io/carewright/openshell-sandbox:0.1.12'; do
    grep -F "$setting" "$temporary/render.yaml" >/dev/null || { echo "Missing rendered setting: $setting" >&2; exit 1; }
  done
  ! grep -F 'client_ca_path =' "$temporary/render.yaml"
fi
printf 'OpenShell token bootstrap contract checks passed\n'
