#!/usr/bin/env bash
# Shared gateway provisioning for OpenShift bootstrap and Kind acceptance.
# Uses kube(), exists(), log(), die() and settings from bootstrap-openshell.sh.

prepare_gateway_auth() {
  [[ "${OPENSHELL_AUTH_MODE:-serviceaccount}" == serviceaccount ]] || die 'Bootstrap supports serviceaccount authentication only'
  [[ "$gateway_tls_mode" == chart || "$gateway_tls_mode" == external ]] || die 'OPENSHELL_TLS_MODE must be chart or external'
  kube get --raw /.well-known/openid-configuration >"$temporary_dir/issuer.json"
  gateway_jwks_origins="$(openshell_oidc_origins "$temporary_dir/issuer.json")" || die 'Invalid Kubernetes issuer/JWKS metadata'
  gateway_issuer="$(jq -er '.issuer | select(startswith("https://"))' "$temporary_dir/issuer.json")" || die 'Kubernetes issuer must use HTTPS'
}

provision_gateway_auth() {
  local path
  if [[ "${OPENSHELL_ENABLE_PUBLIC_DISCOVERY:-0}" == 1 ]]; then
    # Public keys/metadata only, never token issuance or management permission.
    kube create clusterrolebinding "${release}-issuer-discovery" \
      --clusterrole=system:service-account-issuer-discovery --group=system:unauthenticated \
      --dry-run=client -o yaml | kube apply -f -
  fi
  # Gateway OIDC discovery is anonymous. Do not silently publish metadata.
  for path in /.well-known/openid-configuration /openid/v1/jwks; do
    kube --as=system:anonymous --as-group=system:unauthenticated get --raw "$path" >/dev/null ||
      die 'Issuer discovery/JWKS is not anonymous; review OPENSHELL_ENABLE_PUBLIC_DISCOVERY=1 or provide public issuer metadata'
  done
  if [[ -n "${OPENSHELL_ISSUER_CA_FILE:-}" ]]; then
    cp "$OPENSHELL_ISSUER_CA_FILE" "$temporary_dir/issuer-ca.crt"
  else
    kube -n "$namespace" get configmap kube-root-ca.crt -o json | jq -er '.data["ca.crt"]' >"$temporary_dir/issuer-ca.crt"
  fi
  kube -n "$namespace" create configmap carewright-openshell-issuer-ca \
    --from-file="ca.crt=$temporary_dir/issuer-ca.crt" --dry-run=client -o yaml | kube apply -f -
  kube -n "$namespace" create serviceaccount "${release}-bootstrap" --dry-run=client -o yaml | kube apply -f -
}

ensure_openshell() {
  local uid_range group_range run_uid=10001 run_gid=10001 current_chart needs_install=1
  if [[ "$platform" == openshift ]]; then
    uid_range="$(kube get namespace "$namespace" -o jsonpath='{.metadata.annotations.openshift\.io/sa\.scc\.uid-range}')"
    group_range="$(kube get namespace "$namespace" -o jsonpath='{.metadata.annotations.openshift\.io/sa\.scc\.supplemental-groups}')"
    run_uid="${uid_range%%/*}"
    run_gid="${group_range%%/*}"
    [[ "$run_uid" =~ ^[0-9]+$ ]] || die "Namespace $namespace has no OpenShift UID range"
    if [[ ! "$run_gid" =~ ^[0-9]+$ ]]; then run_gid="$run_uid"; fi
  fi
  prepare_gateway_auth
  openshell_auth_values >"$temporary_dir/gateway-values.json"

  if helm status "$release" -n "$namespace" >/dev/null 2>&1; then
    current_chart="$(helm list -n "$namespace" --filter "^${release}$" -o json | jq -r '.[0].chart // empty')"
    helm get values "$release" -n "$namespace" -o json >"$temporary_dir/current-values.json"
    if [[ "$current_chart" == *"-$openshell_version" ]] &&
       jq -e --slurpfile desired "$temporary_dir/gateway-values.json" '
         .fullnameOverride == $desired[0].fullnameOverride and
         .server == $desired[0].server and .gatewayConfig == $desired[0].gatewayConfig and
         .pkiInitJob == $desired[0].pkiInitJob and
         .global == $desired[0].global and .gateway == $desired[0].gateway and
         .supervisor == $desired[0].supervisor and .sandboxRuntime == $desired[0].sandboxRuntime
       ' "$temporary_dir/current-values.json" >/dev/null; then
      needs_install=0
      log "Reusing authenticated OpenShell Helm release $release ($openshell_version)"
    else
      [[ "${OPENSHELL_MIGRATE_GATEWAY:-0}" == 1 ]] || die 'Gateway settings/version changed; drain requests, back up data, then set OPENSHELL_MIGRATE_GATEWAY=1'
      [[ "$(kube -n "$namespace" get sandboxes.agents.x-k8s.io -o json | jq '.items | length')" == 0 ]] || die 'Drain all sandboxes before gateway migration'
      kube get crd sandboxrequests.apps.carewright.io --ignore-not-found -o name >"$temporary_dir/sandboxrequest-crd"
      if [[ -s "$temporary_dir/sandboxrequest-crd" ]]; then
        [[ "$(kube -n "$namespace" get sandboxrequests.apps.carewright.io -o json | jq '.items | length')" == 0 ]] || die 'Drain SandboxRequests before gateway migration'
      fi
    fi
  fi
  if [[ "$gateway_tls_mode" == external ]]; then
    exists secret "${release}-server-tls" || die 'External TLS requires <release>-server-tls (tls.crt, tls.key, ca.crt)'
    exists secret "${release}-client-tls" || die 'External TLS requires <release>-client-tls for sandbox server trust'
    exists secret "${release}-jwt-keys" || die 'External TLS requires <release>-jwt-keys (signing.pem, public.pem, kid)'
  fi
  provision_gateway_auth
  if ((needs_install)); then
    log "Installing OpenShell $openshell_version with Kubernetes issuer validation (authentication-only)"
    helm upgrade --install "$release" oci://quay.io/ai-openshell/charts/openshell \
      --version "$openshell_version" --namespace "$namespace" --wait --timeout 10m \
      --reset-values -f "$temporary_dir/gateway-values.json"
  fi
  if [[ "$platform" == openshift ]]; then
    local -a oc_args=()
    [[ -z "${KUBE_CONTEXT:-}" ]] || oc_args+=(--context "$KUBE_CONTEXT")
    oc "${oc_args[@]}" adm policy add-scc-to-user privileged -z "${release}-sandbox" -n "$namespace" >/dev/null
  fi
  kube rollout status "statefulset/$release" -n "$namespace" --timeout=300s
  # Export public gateway trust only. No controller client certificate or key.
  kube -n "$namespace" get secret "${release}-server-tls" -o json | jq -er '.data["ca.crt"]' | openssl base64 -d -A >"$temporary_dir/gateway-ca.crt"
  [[ -s "$temporary_dir/gateway-ca.crt" ]] || die 'Gateway CA is missing'
  kube -n "$namespace" create configmap carewright-openshell-gateway-ca \
    --from-file="ca.crt=$temporary_dir/gateway-ca.crt" --dry-run=client -o yaml | kube apply -f -
  kube -n "$namespace" create configmap carewright-openshell-connection \
    --from-literal="endpoint=https://$release.$namespace.svc.cluster.local:8080" \
    --dry-run=client -o yaml | kube apply -f -
}

