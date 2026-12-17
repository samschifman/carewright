#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
SCRIPT_PATH="$SCRIPT_DIR/run-slice-local.sh"
TEST_ROOT="$(mktemp -d)"
FAKE_BIN="$TEST_ROOT/bin"
mkdir -p "$FAKE_BIN"
trap 'rm -rf "$TEST_ROOT"' EXIT

cat > "$FAKE_BIN/podman-compose" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ "$#" -eq 3 && "$1" == "-f" && "$3" == "config" ]]
[[ "$2" == "$ROOT_DIR/compose.slice.yml" ]]
STUB
chmod +x "$FAKE_BIN/podman-compose"

compose_assignment="$(sed -n 's/^COMPOSE_SLICE=/COMPOSE_SLICE=/p' "$SCRIPT_PATH")"
[[ -n "$compose_assignment" ]]
export ROOT_DIR
eval "$compose_assignment"
PATH="$FAKE_BIN:$PATH" podman-compose "${COMPOSE_SLICE[@]}" config

# Config discovery/cleanup must never fall back to a default project or file.
if grep -Eq 'podman-compose[[:space:]]+(down|up|build|run|exec|logs|stop)' "$SCRIPT_PATH"; then
  echo 'FAIL: slice runner invokes Compose without its explicit configuration' >&2
  exit 1
fi
if ! grep -Fq 'PROJECT="slice-local"' "$SCRIPT_PATH"; then
  echo 'FAIL: slice runner no longer scopes its evaluation project' >&2
  exit 1
fi

echo 'PASS: the standalone slice configuration is selected and no implicit Compose project is managed'
