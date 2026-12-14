#!/usr/bin/env bash
# Shared auth contract for OpenShift bootstrap and isolated release tests.
# Caller supplies jq, oc, die, temporary_dir, namespace and release. Never xtrace.

openshell_auth_values() {
  jq -n --arg release "$release" --arg ns "$namespace" \
    --arg issuer "$gateway_issuer" --arg audience "$gateway_audience" \
    --argjson jwks_origins "${gateway_jwks_origins:-[]}" \
    --arg storage "$storage_class" --argjson uid "$run_uid" --argjson gid "$run_gid" \
    --argjson chart_pki "$([[ "$gateway_tls_mode" == chart ]] && echo true || echo false)" '
    {fullnameOverride: $release,
     global: {image: {registry: "quay.io"}},
     gateway: {image: {repository: "carewright/openshell-gateway"}},
     supervisor: {image: {repository: "carewright/openshell-supervisor"}},
     sandboxRuntime: {image: {repository: "carewright/openshell-sandbox"}},
     server: {sandboxNamespace: $ns, workspaceStorageClass: $storage,
       disableTls: false, telemetryEnabled: false,
       auth: {allowUnauthenticatedUsers: false},
       tls: {enableMtls: false, clientCaSecretName: "",
         certSecretName: ($release + "-server-tls"), clientTlsSecretName: ($release + "-client-tls")},
       oidc: {issuer: $issuer, audience: $audience, jwksAllowedOrigins: $jwks_origins, rolesClaim: "roles",
         adminRole: "", userRole: "", caConfigMapName: "carewright-openshell-issuer-ca"}},
     gatewayConfig: {"openshell.gateway.auth": {allow_unauthenticated_users: false},
       "openshell.gateway.mtls_auth": {enabled: false},
       "openshell.gateway.oidc": {admin_role: "", user_role: ""}},
     pkiInitJob: {enabled: $chart_pki},
     securityContext: {runAsUser: $uid}, podSecurityContext: {fsGroup: $gid}}'
}

# Write the 0.1.12 CLI format into an isolated XDG_CONFIG_HOME. No credential
# values appear in argv, environment, stdout, Helm values, or the user's profile.
# The caller must mint a fresh short-lived token before each invocation.
openshell_cli_credentials() {
  local root="$1" endpoint="$2" issuer="$3" token_file="$4" ca_file="$5"
  local directory="$root/openshell/gateways/carewright-bootstrap"
  (umask 077
    mkdir -p "$directory/mtls" || return 1
    jq -n --arg endpoint "$endpoint" \
      '{name:"carewright-bootstrap",gateway_endpoint:$endpoint,is_remote:true,gateway_port:8080,auth_mode:"oidc"}' >"$directory/metadata.json" || return 1
    jq -n --rawfile token "$token_file" --arg issuer "$issuer" \
      '{access_token:($token|rtrimstr("\n")),issuer:$issuer,client_id:"",client_credentials:false}' >"$directory/oidc_token.json" || return 1
    cp "$ca_file" "$directory/mtls/ca.crt"
  )
}

# Pin only the JWKS origin advertised by authenticated Kubernetes discovery.
# Kind commonly advertises an API-server IP distinct from its issuer Service.
openshell_oidc_origins() {
  python3 - "$1" <<'PYORIGINS'
import json, sys
from urllib.parse import urlsplit
metadata = json.load(open(sys.argv[1], encoding="utf-8"))
def origin(value):
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("issuer and JWKS metadata must use trusted HTTPS URLs")
    return "https://" + url.netloc
issuer, jwks = origin(metadata["issuer"]), origin(metadata["jwks_uri"])
print(json.dumps([] if issuer == jwks else [jwks]))
PYORIGINS
}
