/*
Copyright 2026.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package bootstrap_test

import (
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

func bootstrapSource(t *testing.T) string {
	t.Helper()
	data, err := os.ReadFile("../../scripts/bootstrap-prerequisites.sh")
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

// Exercise actual Bash functions without running top-level installation actions.
func bootstrapFunction(t *testing.T, source, name string) string {
	t.Helper()
	start := strings.Index(source, "\n"+name+"() {")
	if start < 0 {
		t.Fatalf("missing Bash function %s", name)
	}
	tail := source[start+1:]
	firstLine := strings.SplitN(tail, "\n", 2)[0]
	if strings.HasSuffix(firstLine, "}") {
		return firstLine + "\n"
	}
	end := strings.Index(tail, "\n}\n")
	if end < 0 {
		t.Fatalf("unterminated Bash function %s", name)
	}
	return tail[:end+3]
}

func bootstrapRun(t *testing.T, setup, body string, env ...string) (string, error) {
	t.Helper()
	source := bootstrapSource(t)
	start := strings.Index(source, "\nnamespace=")
	end := strings.Index(source, "\nusage() {")
	program := "set -Eeuo pipefail\n" + source[start:end] + "\n"
	for _, match := range regexp.MustCompile(`(?m)^([a-z_][a-z0-9_]*)\(\) \{`).FindAllStringSubmatch(source, -1) {
		program += bootstrapFunction(t, source, match[1]) + "\n"
	}
	// Fail-closed mocks: tests must never contact a developer's real cluster.
	program += `
kube() { echo 'unexpected Kubernetes call' >&2; exit 97; }
helm_cluster() { echo 'unexpected Helm call' >&2; exit 97; }
openshift() { echo 'unexpected OpenShift call' >&2; exit 97; }
` + setup + "\n" + body
	command := exec.Command("/bin/bash", "-c", program)
	command.Env = append([]string{"PATH=" + os.Getenv("PATH"), "HOME=" + t.TempDir()}, env...)
	output, err := command.CombinedOutput()
	return string(output), err
}

func bootstrapExpect(t *testing.T, output string, err error, failure string, contains, excludes []string) {
	t.Helper()
	if failure == "" && err != nil {
		t.Fatalf("unexpected failure: %v\n%s", err, output)
	}
	if failure != "" && (err == nil || !strings.Contains(output, failure)) {
		t.Fatalf("expected failure containing %q, got %v\n%s", failure, err, output)
	}
	for _, text := range contains {
		if !strings.Contains(output, text) {
			t.Errorf("missing %q in:\n%s", text, output)
		}
	}
	for _, text := range excludes {
		if strings.Contains(output, text) {
			t.Errorf("unexpected %q in:\n%s", text, output)
		}
	}
}

// Mock executables exercise the real command arrays and argument boundaries.
func bootstrapMockClients(t *testing.T) (string, string) {
	t.Helper()
	dir := t.TempDir()
	log := filepath.Join(dir, "calls")
	mock := `#!/bin/bash
set -eu
{ printf '%s' "${0##*/}"; printf '\t<%s>' "$@"; printf '\n'; } >> "$CALL_LOG"
while [[ "${1:-}" == --kubeconfig || "${1:-}" == --context || "${1:-}" == --kube-context ]]; do shift 2; done
case "${0##*/}" in
 helm)
  case "$*" in
   'status test -n carewright') exit 0 ;;
   status*) [[ "${MOCK_HELM_RELEASE:-0}" == 1 ]] ;;
   list*) printf '[{"chart":"helm-chart-%s"}]' "${MOCK_HELM_CHART_VERSION:-0.1.3}" ;;
   'get values '*)
    printf '{"fullnameOverride":"carewright-openshell","server":{"sandboxNamespace":"carewright","disableTls":true,"auth":{"allowUnauthenticatedUsers":%s}}}' "${MOCK_HELM_UNAUTHENTICATED:-true}" ;;
   *) echo 'unexpected Helm call' >&2; exit 98 ;;
  esac
  exit ;;
 openshell)
  [[ "$*" == --version ]] || exit 98
  echo 'openshell 0.1.3'; exit ;;
 curl) echo 'unexpected download or HTTP request' >&2; exit 98 ;;
esac
case "$*" in
 'config current-context') printf '%s' "${MOCK_CONTEXT-kind-local}" ;;
 'get --raw=/apis') [[ "${MOCK_DISCOVERY_FAIL:-0}" != 1 ]] || exit 1; printf '%s' "$MOCK_APIS" ;;
 'get nodes -o json')
  [[ "${MOCK_NODES_DENIED:-0}" != 1 ]] || exit 1
  if [[ -n "${MOCK_NODES:-}" ]]; then printf '%s' "$MOCK_NODES"
  else echo '{"items":[{"metadata":{"labels":{"kubernetes.io/arch":"amd64","kubernetes.io/os":"linux"}},"status":{"nodeInfo":{"architecture":"amd64","operatingSystem":"linux"}}}]}'
  fi ;;
 'get crd '*) [[ "${MOCK_HAS_SONATAFLOW:-0}" == 1 ]] ;;
 'rollout status deployment/sonataflow-operator-controller-manager '*) [[ "${MOCK_SONATAFLOW_READY:-1}" == 1 ]] ;;
 'get deployments -A -o json')
  printf '{"items":[{"metadata":{"name":"sonataflow-operator"},"status":{"availableReplicas":%s}}]}' "${MOCK_SONATAFLOW_READY:-1}" ;;
 'get network.operator.openshift.io '*) printf 'OVNKubernetes' ;;
 'get storageclass -o json')
  if [[ "${MOCK_STORAGE_CLASS:-standard}" == none ]]; then echo '{"items":[]}'
  else echo '{"items":[{"metadata":{"name":"standard","annotations":{"storageclass.kubernetes.io/is-default-class":"true"}}}]}'
  fi ;;
 'get storageclass '*) [[ "${MOCK_STORAGE_CLASS:-standard}" != none ]] ;;
 '-n carewright get statefulset '*|'-n carewright get service '*) [[ "${MOCK_GATEWAY_CONFLICT:-0}" == 1 ]] ;;
 '-n carewright get configmap '*) exit 1 ;;
 'get namespace '*) exit 1 ;;
 'create namespace '*) echo 'mock refused cluster mutation' >&2; exit 99 ;;
esac
`
	for _, name := range []string{"kubectl", "oc", "helm", "openshell", "curl"} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(mock), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	return dir, log
}

func TestBootstrapClusterTargeting(t *testing.T) {
	for _, tc := range []struct {
		name, setup, apis, failure string
		contains, excludes         []string
	}{
		{name: "explicit Kubernetes target with spaces", apis: `{"groups":[]}`,
			setup:    `kube_context='kind local'; kubeconfig_file='/private/config with spaces'; platform=kubernetes`,
			contains: []string{"platform=kubernetes namespace=sonataflow-operator-system", "kubectl\t<--kubeconfig>\t</private/config with spaces>\t<--context>\t<kind local>", "helm\t<--kubeconfig>\t</private/config with spaces>\t<--kube-context>\t<kind local>"}, excludes: []string{"current-context", "use-context", "oc\t"}},
		{name: "current context frozen for Helm too", apis: `{"groups":[]}`,
			contains: []string{"kubectl\t<config>\t<current-context>", "kubectl\t<--context>\t<kind-local>\t<get>\t<pods>", "helm\t<--kube-context>\t<kind-local>"}, excludes: []string{"--kubeconfig", "use-context", "oc\t"}},
		{name: "OpenShift discovery and extension targeting", apis: `{"groups":[{"name":"config.openshift.io"}]}`,
			setup:    `kube_context=openshift-test; kubeconfig_file=/private/openshift-config`,
			contains: []string{"platform=openshift namespace=openshift-serverless-logic", "oc\t<--kubeconfig>\t</private/openshift-config>\t<--context>\t<openshift-test>\t<adm>\t<policy>"}},
		{name: "explicit oc works as generic client", apis: `{"groups":[]}`, setup: `kube_cli=oc`, contains: []string{"oc\t<--context>\t<kind-local>\t<get>\t<pods>"}},
		{name: "Kubernetes does not require oc", apis: `{"groups":[]}`,
			setup:    `require() { [[ "$1" != oc ]] || die 'oc must not be required'; command -v "$1" >/dev/null; }`,
			contains: []string{"platform=kubernetes"}, excludes: []string{"oc\t"}},
		{name: "platform mismatch fails closed", apis: `{"groups":[]}`, setup: `platform=openshift`, failure: "Requested platform openshift but discovered kubernetes"},
		{name: "cannot bypass OpenShift security", apis: `{"groups":[{"name":"config.openshift.io"}]}`, setup: `platform=kubernetes`, failure: "Requested platform kubernetes but discovered openshift"},
		{name: "discovery failure is not Kubernetes", apis: `{"groups":[]}`, setup: `export MOCK_DISCOVERY_FAIL=1`, failure: "Cannot discover cluster APIs"},
		{name: "invalid discovery fails closed", apis: `{}`, failure: "Invalid cluster API discovery response"},
		{name: "empty context fails closed", apis: `{"groups":[]}`, setup: `export MOCK_CONTEXT=''`, failure: "No Kubernetes context selected"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir, log := bootstrapMockClients(t)
			source := bootstrapSource(t)
			wrappers := bootstrapFunction(t, source, "kube") + bootstrapFunction(t, source, "helm_cluster") + bootstrapFunction(t, source, "openshift")
			output, err := bootstrapRun(t, wrappers+tc.setup, `
configure_cluster
printf 'platform=%s namespace=%s\n' "$platform" "$sonataflow_operator_namespace"
kube get pods
helm_cluster status test -n "$namespace"
if [[ "$platform" == openshift ]]; then openshift adm policy test; fi
[[ "$KUBECONFIG" == /inherited/one:/inherited/two ]]
`, "PATH="+dir+":"+os.Getenv("PATH"), "CALL_LOG="+log, "MOCK_APIS="+tc.apis, "KUBECONFIG=/inherited/one:/inherited/two")
			calls, _ := os.ReadFile(log)
			bootstrapExpect(t, output+string(calls), err, tc.failure, tc.contains, tc.excludes)
		})
	}
}

func TestBootstrapNetworkPolicyGate(t *testing.T) {
	for _, tc := range []struct{ platform, cni, confirmed, failure string }{
		{"kubernetes", "", "0", "Cannot confirm ingress and egress"},
		{"kubernetes", "", "1", ""},
		{"openshift", "OVNKubernetes", "0", ""},
		{"openshift", "OtherCNI", "0", "Cannot confirm ingress and egress"},
		{"openshift", "OtherCNI", "1", ""},
	} {
		t.Run(tc.platform+tc.cni+tc.confirmed, func(t *testing.T) {
			output, err := bootstrapRun(t, `if [[ "$platform" == openshift ]]; then kube() { printf '%s' "$TEST_CNI"; }; fi`, "ensure_network_policy_cni", "BOOTSTRAP_PLATFORM="+tc.platform, "TEST_CNI="+tc.cni, "CONFIRM_NETWORK_POLICY_ENFORCEMENT="+tc.confirmed)
			bootstrapExpect(t, output, err, tc.failure, nil, nil)
		})
	}
}

func TestBootstrapSonataFlowPaths(t *testing.T) {
	for _, tc := range []struct {
		name, setup, failure string
		contains, excludes   []string
	}{
		{name: "fresh Kubernetes requires installer", setup: `platform=kubernetes`, failure: "Kubernetes requires a preinstalled SonataFlow", excludes: []string{"apply", "subscriptions"}},
		{name: "manifest waits for both CRDs and controller", setup: `platform=kubernetes; sonataflow_operator_manifest=/reviewed/mirrored.yaml`, contains: []string{"kube apply --server-side --field-manager=carewright-bootstrap -f", "crd/sonataflows.sonataflow.org crd/sonataflowplatforms.sonataflow.org", "deployment/sonataflow-operator-controller-manager -n sonataflow-operator-system"}, excludes: []string{"subscriptions", "packagemanifest"}},
		{name: "preinstalled Kubernetes operator reused", setup: `platform=kubernetes; has_crds=1`, contains: []string{"Reusing ready SonataFlow", "rollout status"}, excludes: []string{"apply", "subscriptions"}},
		{name: "unhealthy preinstalled operator fails", setup: `platform=kubernetes; has_crds=1; ready=0`, failure: "SonataFlow operator controller is not ready", excludes: []string{"apply", "subscriptions"}},
		{name: "custom controller location", setup: `platform=kubernetes; has_crds=1; sonataflow_operator_namespace=custom; sonataflow_operator_deployment=custom-controller`, contains: []string{"deployment/custom-controller -n custom"}},
		{name: "console exposure fails before mutations", setup: `platform=kubernetes; expose_minio_console=1; has_crds=1`, failure: "requires OpenShift Routes", excludes: []string{"kube "}},
		{name: "OpenShift manifest bypasses OLM", setup: `platform=openshift; sonataflow_operator_manifest=/reviewed/mirrored.yaml`, contains: []string{"kube apply --server-side --field-manager=carewright-bootstrap -f"}, excludes: []string{"subscriptions", "packagemanifest"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			setup := `
has_crds=0; ready=1; sonataflow_operator_namespace=sonataflow-operator-system
discover_cluster_architectures() { cluster_architectures=arm64; }
prepare_sonataflow_manifest() { sonataflow_node_arch=arm64; sonataflow_prepared_manifest="$HOME/rendered.yaml"; echo synthetic > "$sonataflow_prepared_manifest"; }
sonataflow_crds_exist() { [[ "$has_crds" == 1 ]]; }
kube() { echo "kube $*"; if [[ "$1" == rollout ]]; then [[ "$ready" == 1 ]]; fi; }
` + tc.setup
			output, err := bootstrapRun(t, setup, "preflight_platform_options\nensure_sonataflow_operator")
			bootstrapExpect(t, output, err, tc.failure, tc.contains, tc.excludes)
		})
	}
}

func TestBootstrapOpenShiftSonataFlowOLMPreserved(t *testing.T) {
	setup := `
platform=openshift; sonataflow_operator_namespace=openshift-serverless-logic
sonataflow_crds_exist() { return 1; }
kube() {
 echo "kube $*" >&2
 case "$*" in
  'get subscriptions.'*) echo '{"items":[]}' ;;
  'get packagemanifest '*) echo '{"status":{"channels":[{"name":"stable"}],"catalogSource":"redhat-operators"}}' ;;
  'get operatorgroups.'*) echo '{"items":[]}' ;;
  'get subscription '*) printf 'logic.v1' ;;
  'get csv '*) printf 'Succeeded' ;;
  'create -f -') cat ;;
 esac
}
`
	output, err := bootstrapRun(t, setup, `temporary_dir="$HOME"; ensure_sonataflow_operator`)
	bootstrapExpect(t, output, err, "", []string{"openshift-marketplace", "kind: OperatorGroup", "kind: Subscription", "installPlanApproval: Automatic", "name: logic-operator", "crd/sonataflowplatforms.sonataflow.org"}, nil)
}

func TestBootstrapOpenShellPlatformSecurity(t *testing.T) {
	for _, tc := range []struct {
		name, setup, failure string
		contains, excludes   []string
	}{
		{name: "Kubernetes uses chart security defaults", setup: `platform=kubernetes`, contains: []string{"helm upgrade --install", "server.disableTls=true", "server.auth.allowUnauthenticatedUsers=true", "statefulset/test-openshell"}, excludes: []string{"get namespace", "runAsUser", "fsGroup", "add-scc"}},
		{name: "OpenShift retains UID group and SCC", setup: `platform=openshift`, contains: []string{"securityContext.runAsUser=1000770000", "podSecurityContext.fsGroup=1000880000", "add-scc-to-user privileged -z test-openshell-sandbox -n carewright"}},
		{name: "OpenShift supplemental group fallback", setup: `platform=openshift; group_range_value=''`, contains: []string{"podSecurityContext.fsGroup=1000770000"}},
		{name: "missing OpenShift UID fails", setup: `platform=openshift; uid_range_value=''`, failure: "has no OpenShift UID range", excludes: []string{"helm upgrade", "add-scc"}},
		{name: "Helm gateway reused", setup: `platform=kubernetes; installed=1`, contains: []string{"Reusing OpenShell Helm release"}, excludes: []string{"helm upgrade", "add-scc"}},
		{name: "non-Helm gateway not adopted", setup: `platform=kubernetes; compatible=1`, contains: []string{"Reusing compatible non-Helm"}, excludes: []string{"helm upgrade", "add-scc"}},
		{name: "incompatible chart not upgraded", setup: `platform=kubernetes; installed=1; chart=helm-chart-0.1.1`, failure: "upgrade it separately", excludes: []string{"helm upgrade"}},
		{name: "unowned gateway not overwritten", setup: `platform=kubernetes; conflicting=1`, failure: "refusing to replace it", excludes: []string{"helm upgrade"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			setup := `
release=test-openshell; storage_class=standard
installed=0; compatible=0; conflicting=0; created=0; chart=helm-chart-0.1.3
uid_range_value=1000770000/10000; group_range_value=1000880000/10000
exists() { [[ "$conflicting" == 1 || ( "$1" == service && ( "$created" == 1 || "$installed" == 1 || "$compatible" == 1 ) ) ]]; }
gateway_compatible() { [[ "$compatible" == 1 ]]; }
kube() {
 echo "kube $*" >&2
 case "$*" in
  *uid-range*) printf '%s' "$uid_range_value" ;;
  *supplemental-groups*) printf '%s' "$group_range_value" ;;
 esac
}
openshift() { echo "openshift $*" >&2; }
helm_cluster() {
 echo "helm $*" >&2
 case "$1" in
  upgrade) created=1 ;;
  status) [[ "$installed" == 1 ]] ;;
  list) printf '[{"chart":"%s"}]' "$chart" ;;
  get) echo '{"fullnameOverride":"test-openshell","server":{"sandboxNamespace":"carewright","disableTls":true,"auth":{"allowUnauthenticatedUsers":true}}}' ;;
 esac
}
` + tc.setup
			output, err := bootstrapRun(t, setup, "ensure_openshell")
			bootstrapExpect(t, output, err, tc.failure, tc.contains, tc.excludes)
		})
	}
}

func TestBootstrapImagePullGrantIsOpenShiftOnly(t *testing.T) {
	output, err := bootstrapRun(t, "platform=kubernetes", "ensure_image_pull")
	bootstrapExpect(t, output, err, "", []string{"Skipping OpenShift"}, nil)
	output, err = bootstrapRun(t, `
platform=openshift; image_source_namespace=images; release=test-openshell
kube() { return 0; }
openshift() { echo "$*" >&2; }
`, "ensure_image_pull")
	bootstrapExpect(t, output, err, "", []string{"system:image-puller system:serviceaccount:carewright:test-openshell-sandbox -n images", "system:image-puller system:serviceaccount:carewright:default -n images"}, nil)
}

func TestBootstrapCLIValidation(t *testing.T) {
	for _, tc := range []struct {
		args         []string
		env, failure string
	}{
		{args: []string{"--help"}},
		{args: []string{"--context"}, failure: "--context requires a value"},
		{args: []string{"--namespace", "--help"}, failure: "--namespace requires a value"},
		{args: []string{"--platform", "other"}, failure: "Platform must be auto"},
		{args: []string{"--bogus"}, failure: "Unknown argument"},
		{failure: "Set OPENSHELL_DEV_INSECURE=1"},
		{env: "EXPOSE_MINIO_CONSOLE=2", failure: "EXPOSE_MINIO_CONSOLE must be 0 or 1"},
		{env: "SONATAFLOW_NODE_ARCH=ppc64le", failure: "SONATAFLOW_NODE_ARCH must be amd64 or arm64"},
		{env: "SONATAFLOW_OPERATOR_IMAGE_AMD64=invalid image", failure: "SonataFlow images must be single image references"},
	} {
		t.Run(strings.Join(tc.args, " ")+tc.env, func(t *testing.T) {
			args := append([]string{"../../scripts/bootstrap-prerequisites.sh"}, tc.args...)
			command := exec.Command("/bin/bash", args...)
			command.Env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + t.TempDir()}
			if tc.env != "" {
				command.Env = append(command.Env, tc.env)
			}
			output, err := command.CombinedOutput()
			bootstrapExpect(t, string(output), err, tc.failure, nil, nil)
		})
	}
}

func TestBootstrapFreshKubernetesFailsBeforeMutation(t *testing.T) {
	dir, log := bootstrapMockClients(t)
	command := exec.Command("/bin/bash", "../../scripts/bootstrap-prerequisites.sh", "--context", "kind-isolated", "--platform", "kubernetes")
	command.Env = []string{"PATH=" + dir + ":" + os.Getenv("PATH"), "HOME=" + t.TempDir(), "CALL_LOG=" + log, `MOCK_APIS={"groups":[]}`, "OPENSHELL_DEV_INSECURE=1"}
	output, err := command.CombinedOutput()
	calls, _ := os.ReadFile(log)
	bootstrapExpect(t, string(output)+string(calls), err, "Kubernetes requires a preinstalled SonataFlow", []string{"kubectl\t<--context>\t<kind-isolated>"}, []string{"<create>", "<apply>", "helm\t", "<adm>", "Downloading"})
}

// Wrapping a background client in a plain Bash function can orphan the actual
// port-forward on cleanup. The stored PID must belong to the exec'd client.
func TestBootstrapPortForwardCleanupOwnsClient(t *testing.T) {
	output, err := bootstrapRun(t, `
release=test-openshell; openshell_health_port=18081; temporary_dir="$HOME"
kube_command=(/bin/bash -c 'echo "$$" > "$1"; exec sleep 60' _ "$HOME/child-pid")
trap cleanup EXIT
`, `
start_gateway_port_forward
for _ in {1..100}; do [[ -s "$HOME/child-pid" ]] && break; sleep 0.01; done
[[ "$(cat "$HOME/child-pid")" == "$port_forward_pid" ]]
pid="$port_forward_pid"
cleanup
trap - EXIT
! kill -0 "$pid" 2>/dev/null
`)
	bootstrapExpect(t, output, err, "", nil, nil)
}

// Drive the real entry point, not only extracted functions, to prove failures
// are caught before any namespace, installation, or external download starts.
func TestBootstrapEntryPointPreflight(t *testing.T) {
	for _, tc := range []struct {
		name, apis, failure string
		env                 []string
		allowFirstMutation  bool
		useManifest         bool
	}{
		{name: "manifest amd64 image missing", failure: "Set SONATAFLOW_OPERATOR_IMAGE_AMD64", useManifest: true, env: []string{"MOCK_HAS_SONATAFLOW=0"}},
		{name: "manifest proxy missing", failure: "Set SONATAFLOW_RBAC_PROXY_IMAGE", useManifest: true, env: []string{"MOCK_HAS_SONATAFLOW=0", "SONATAFLOW_OPERATOR_IMAGE_AMD64=quay.io/carewright/controller:reviewed"}},
		{name: "node discovery forbidden", failure: "Cannot discover node architectures", env: []string{"MOCK_NODES_DENIED=1"}},
		{name: "unusable node inventory", failure: "Cannot determine consistently labelled", env: []string{`MOCK_NODES={"items":[]}`}},
		{name: "valid preflight reaches guarded namespace creation", failure: "mock refused cluster mutation", allowFirstMutation: true},
		{name: "OpenShift explicit ODF rejects missing compatible CRD", apis: `{"groups":[{"name":"config.openshift.io"}]}`, failure: "compatible NooBaaAccount CRD", env: []string{"ARTIFACT_STORE_BACKEND=odf"}},
		{name: "OpenShift defaults to MinIO without ODF", apis: `{"groups":[{"name":"config.openshift.io"}]}`, failure: "mock refused cluster mutation", allowFirstMutation: true},
		{name: "OpenShift explicit MinIO reaches guarded namespace creation", apis: `{"groups":[{"name":"config.openshift.io"}]}`, failure: "mock refused cluster mutation", allowFirstMutation: true, env: []string{"ARTIFACT_STORE_BACKEND=minio"}},
		{name: "unhealthy Kubernetes SonataFlow", failure: "SonataFlow operator controller is not ready",
			env: []string{"MOCK_SONATAFLOW_READY=0"}},
		{name: "unhealthy OpenShift SonataFlow", apis: `{"groups":[{"name":"config.openshift.io"}]}`,
			failure: "SonataFlow CRDs exist but no ready operator controller was found", env: []string{"MOCK_SONATAFLOW_READY=0"}},
		{name: "incompatible Helm gateway version", failure: "upgrade it separately",
			env: []string{"MOCK_HELM_RELEASE=1", "MOCK_HELM_CHART_VERSION=0.1.1"}},
		{name: "incompatible OpenShift Helm gateway", apis: `{"groups":[{"name":"config.openshift.io"}]}`,
			failure: "upgrade it separately", env: []string{"MOCK_HELM_RELEASE=1", "MOCK_HELM_CHART_VERSION=0.1.1"}},
		{name: "incompatible Helm gateway authentication", failure: "different gateway settings",
			env: []string{"MOCK_HELM_RELEASE=1", "MOCK_HELM_UNAUTHENTICATED=false"}},
		{name: "unowned conflicting gateway", failure: "refusing to replace it",
			env: []string{"MOCK_GATEWAY_CONFLICT=1"}},
		{name: "missing default StorageClass", failure: "No default StorageClass",
			env: []string{"MOCK_STORAGE_CLASS=none"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir, log := bootstrapMockClients(t)
			home := t.TempDir()
			keyFile := filepath.Join(home, "synthetic-key")
			kubeconfig := filepath.Join(home, "config with spaces")
			for _, path := range []string{keyFile, kubeconfig} {
				if err := os.WriteFile(path, []byte("synthetic fixture only\n"), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			if tc.useManifest {
				tc.env = append(tc.env, "SONATAFLOW_OPERATOR_MANIFEST="+keyFile)
			}
			apis := tc.apis
			if apis == "" {
				apis = `{"groups":[]}`
			}
			command := exec.Command("/bin/bash", "../../scripts/bootstrap-prerequisites.sh",
				"--context", "isolated-bootstrap-test", "--kubeconfig", kubeconfig)
			command.Env = append([]string{
				"PATH=" + dir + ":" + os.Getenv("PATH"), "HOME=" + home, "CALL_LOG=" + log, "MOCK_APIS=" + apis,
				"MOCK_HAS_SONATAFLOW=1", "OPENSHELL_DEV_INSECURE=1", "CONFIRM_NETWORK_POLICY_ENFORCEMENT=1",
				"LLM_API_KEY_FILE=" + keyFile, "OPENSHELL_CLI=" + filepath.Join(dir, "openshell"),
			}, tc.env...)
			output, err := command.CombinedOutput()
			calls, readErr := os.ReadFile(log)
			if readErr != nil {
				t.Fatal(readErr)
			}
			contains := []string{"<--kubeconfig>\t<" + kubeconfig + ">\t<--context>\t<isolated-bootstrap-test>"}
			excludes := []string{"<apply>", "<patch>", "<set>", "<exec>", "<upgrade>", "<adm>", "curl\t"}
			if tc.allowFirstMutation {
				contains = append(contains, "openshell\t<--version>", "<create>\t<namespace>\t<carewright>")
			} else {
				excludes = append(excludes, "<create>", "openshell\t")
			}
			bootstrapExpect(t, string(output)+string(calls), err, tc.failure, contains, excludes)
		})
	}
}
