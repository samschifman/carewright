#!/usr/bin/env bash
# Test real pinned gateway authentication with an isolated envtest API server.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
version=0.1.12
export OPENSHELL_GATEWAY_TEST_VERSION="$version"
temporary="$(mktemp -d)"
trap 'rm -r -- "$temporary"' EXIT
download_binary() {
  local product="$1" target="$2" asset base expected actual
  asset="$product-$target.tar.gz"
  base="https://github.com/ai-openshell/openshell/releases/download/v$version"
  curl --fail --location --silent --show-error "$base/$asset" -o "$temporary/$asset"
  curl --fail --location --silent --show-error "$base/$product-checksums-sha256.txt" -o "$temporary/$product-checksums"
  expected="$(awk -v asset="$asset" '$2 == asset || $2 == "*" asset {print $1}' "$temporary/$product-checksums")"
  [[ "$expected" =~ ^[a-fA-F0-9]{64}$ ]] || { echo 'Missing release checksum' >&2; exit 1; }
  actual="$(openssl dgst -sha256 "$temporary/$asset" | awk '{print $NF}')"
  [[ "$expected" == "$actual" ]] || { echo 'Release checksum mismatch' >&2; exit 1; }
  tar -xzf "$temporary/$asset" -C "$temporary"
}
case "$(uname -s)/$(uname -m)" in
  Darwin/arm64) gateway_target=aarch64-apple-darwin; cli_target="$gateway_target" ;;
  Linux/x86_64) gateway_target=x86_64-unknown-linux-gnu; cli_target=x86_64-unknown-linux-musl ;;
  Linux/aarch64|Linux/arm64) gateway_target=aarch64-unknown-linux-gnu; cli_target=aarch64-unknown-linux-musl ;;
  *) echo 'Unsupported test host' >&2; exit 1 ;;
esac
if [[ -z "${OPENSHELL_GATEWAY_TEST_BINARY:-}" ]]; then
  download_binary openshell-gateway "$gateway_target"
  export OPENSHELL_GATEWAY_TEST_BINARY="$temporary/openshell-gateway"
fi
if [[ -z "${OPENSHELL_CLI_TEST_BINARY:-}" ]]; then
  download_binary openshell "$cli_target"
  export OPENSHELL_CLI_TEST_BINARY="$temporary/openshell"
fi
[[ -x "$OPENSHELL_CLI_TEST_BINARY" ]] || { echo 'CLI binary is not executable' >&2; exit 1; }
[[ -x "$OPENSHELL_GATEWAY_TEST_BINARY" ]] || { echo 'Gateway binary is not executable' >&2; exit 1; }
if [[ -z "${KUBEBUILDER_ASSETS:-}" ]]; then
  make setup-envtest
  export KUBEBUILDER_ASSETS
  KUBEBUILDER_ASSETS="$(bin/setup-envtest use "$(go list -m -f '{{ .Version }}' k8s.io/api | awk -F'[v.]' '{printf "1.%s", $3}')" --bin-dir "$(pwd)/bin" -p path)"
fi
helm pull oci://quay.io/ai-openshell/charts/openshell --version "$version" --destination "$temporary"
OPENSHELL_CHART_TEST_ARCHIVE="$temporary/openshell-$version.tgz" bash scripts/test-openshell-auth.sh
go test -race ./internal/gatewayauth -run '^TestGatewayKubeTokenInvestigation$' -count=1 -v -timeout=4m
