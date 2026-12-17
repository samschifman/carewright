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
	"bytes"
	"encoding/json"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	appsv1 "k8s.io/api/apps/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/util/yaml"
)

func bootstrapNode(arch, osName string, cordoned bool) map[string]any {
	return map[string]any{
		"metadata": map[string]any{"labels": map[string]any{"kubernetes.io/arch": arch, "kubernetes.io/os": osName}},
		"spec":     map[string]any{"unschedulable": cordoned},
		"status":   map[string]any{"nodeInfo": map[string]any{"architecture": arch, "operatingSystem": osName}},
	}
}

func TestBootstrapNodeArchitectures(t *testing.T) {
	for _, tc := range []struct {
		name, requested, failure, want string
		nodes                          []map[string]any
	}{
		{name: "amd64 cluster even from ARM laptop", nodes: []map[string]any{bootstrapNode("amd64", "linux", false)}, want: "amd64"},
		{name: "arm64 cluster", nodes: []map[string]any{bootstrapNode("arm64", "linux", false)}, want: "arm64"},
		{name: "mixed inventory sorted and unique", nodes: []map[string]any{bootstrapNode("arm64", "linux", false), bootstrapNode("amd64", "linux", false), bootstrapNode("arm64", "linux", false)}, want: "amd64 arm64"},
		{name: "mixed inventory explicit arm target", requested: "arm64", nodes: []map[string]any{bootstrapNode("arm64", "linux", false), bootstrapNode("amd64", "linux", false)}, want: "amd64 arm64"},
		{name: "cordoned nodes ignored", nodes: []map[string]any{bootstrapNode("amd64", "linux", true), bootstrapNode("arm64", "linux", false)}, want: "arm64"},
		{name: "Windows nodes ignored", nodes: []map[string]any{bootstrapNode("amd64", "windows", false), bootstrapNode("arm64", "linux", false)}, want: "arm64"},
		{name: "no nodes", failure: "Cannot determine consistently labelled", nodes: []map[string]any{}},
		{name: "all cordoned", failure: "Cannot determine consistently labelled", nodes: []map[string]any{bootstrapNode("amd64", "linux", true)}},
		{name: "requested architecture absent", requested: "amd64", failure: "No schedulable Linux amd64 node", nodes: []map[string]any{bootstrapNode("arm64", "linux", false)}},
		{name: "unlabelled architecture", failure: "Cannot determine consistently labelled", nodes: []map[string]any{{"metadata": map[string]any{}, "status": map[string]any{"nodeInfo": map[string]any{"architecture": "arm64", "operatingSystem": "linux"}}}}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			inventory, err := json.Marshal(map[string]any{"items": tc.nodes})
			if err != nil {
				t.Fatal(err)
			}
			output, err := bootstrapRun(t, `kube() { [[ "$*" == 'get nodes -o json' ]] || exit 97; printf '%s' "$NODE_INVENTORY"; }`,
				`discover_cluster_architectures; printf 'architectures=%s\n' "$cluster_architectures"`,
				"NODE_INVENTORY="+string(inventory), "SONATAFLOW_NODE_ARCH="+tc.requested)
			var contains []string
			if tc.want != "" {
				contains = []string{"architectures=" + tc.want}
			}
			bootstrapExpect(t, output, err, tc.failure, contains, nil)
		})
	}
}

// This installer deliberately puts the proxy first: image replacement must use
// named fields, never container indices or broad sed substitutions over CRDs.
const sonataflowImageFixture = `apiVersion: apps/v1
kind: Deployment
metadata:
  name: sonataflow-operator-controller-manager
  namespace: sonataflow-operator-system
spec:
  selector:
    matchLabels:
      app: sonataflow
  template:
    metadata:
      labels:
        app: sonataflow
    spec:
      imagePullSecrets:
        - name: existing-quay-pull
      nodeSelector:
        storage: local
      containers:
        - name: kube-rbac-proxy
          image: gcr.io/kubebuilder/kube-rbac-proxy:v0.13.1
          args: [--upstream=http://127.0.0.1:8080/]
        - name: manager
          image: quay.io/carewright/reviewed-sonataflow:10.2.0
          args: [--leader-elect]
          env:
            - name: RELATED_IMAGE_DEVMODE
              value: quay.io/carewright/reviewed-runtime:10.2.0
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: unrelated-controller-config
  namespace: sonataflow-operator-system
data:
  image: preserve-this-literal
`

func TestBootstrapSonataFlowImageRendering(t *testing.T) {
	client, err := exec.LookPath("kubectl")
	if err != nil {
		t.Skip("offline rendering requires kubectl with embedded Kustomize")
	}
	for _, tc := range []struct {
		name, arch, requested, armImage, amdImage, proxy, failure string
		change                                                    func(string) string
	}{
		{name: "arm64 published default", arch: "arm64", proxy: "quay.io/carewright/reviewed-proxy:multiarch"},
		{name: "amd64 reviewed image", arch: "amd64", amdImage: "quay.io/carewright/reviewed-controller:amd64", proxy: "quay.io/carewright/reviewed-proxy:multiarch"},
		{name: "mixed cluster pinned ARM64 override", arch: "amd64 arm64", requested: "arm64", armImage: "quay.io/carewright/reviewed-controller:arm64", proxy: "quay.io/carewright/reviewed-proxy:multiarch"},
		{name: "mixed cluster needs target", arch: "amd64 arm64", failure: "Mixed or unsupported cluster architecture"},
		{name: "unsupported architecture", arch: "s390x", failure: "Mixed or unsupported cluster architecture"},
		{name: "amd64 must not receive ARM rebuild", arch: "amd64", failure: "Set SONATAFLOW_OPERATOR_IMAGE_AMD64"},
		{name: "proxy must be reviewed", arch: "arm64", failure: "Set SONATAFLOW_RBAC_PROXY_IMAGE"},
		{name: "missing manager fails before apply", arch: "arm64", proxy: "quay.io/carewright/proxy:multiarch", failure: "Cannot render architecture-specific", change: func(s string) string { return strings.Replace(s, "name: manager", "name: different-manager", 1) }},
		{name: "missing proxy fails before apply", arch: "arm64", proxy: "quay.io/carewright/proxy:multiarch", failure: "Cannot render architecture-specific", change: func(s string) string { return strings.Replace(s, "name: kube-rbac-proxy", "name: different-proxy", 1) }},
		{name: "wrong Deployment fails before apply", arch: "arm64", proxy: "quay.io/carewright/proxy:multiarch", failure: "Cannot render architecture-specific", change: func(s string) string {
			return strings.Replace(s, "name: sonataflow-operator-controller-manager", "name: unrelated-manager", 1)
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			input := filepath.Join(dir, "reviewed installer.yaml")
			fixture := sonataflowImageFixture
			if tc.change != nil {
				fixture = tc.change(fixture)
			}
			if err := os.WriteFile(input, []byte(fixture), 0o600); err != nil {
				t.Fatal(err)
			}
			output, err := bootstrapRun(t, `
sonataflow_operator_namespace=sonataflow-operator-system
sonataflow_operator_manifest="$INPUT"
temporary_dir="$RENDER_DIR"
cluster_architectures="$ARCHITECTURES"
kube() { [[ "$1" == kustomize ]] || { echo 'unexpected cluster call' >&2; exit 97; }; "$CLIENT" "$@"; }
`, `prepare_sonataflow_manifest`,
				"INPUT="+input, "RENDER_DIR="+dir, "ARCHITECTURES="+tc.arch, "CLIENT="+client,
				"SONATAFLOW_NODE_ARCH="+tc.requested, "SONATAFLOW_OPERATOR_IMAGE_AMD64="+tc.amdImage,
				"SONATAFLOW_OPERATOR_IMAGE_ARM64="+tc.armImage, "SONATAFLOW_RBAC_PROXY_IMAGE="+tc.proxy)
			bootstrapExpect(t, output, err, tc.failure, nil, []string{"unexpected cluster call"})
			original, err := os.ReadFile(input)
			if err != nil || string(original) != fixture {
				t.Fatalf("reviewed input must not be edited: %v", err)
			}
			if tc.failure != "" {
				return
			}
			rendered, err := os.ReadFile(filepath.Join(dir, "sonataflow-rendered.yaml"))
			if err != nil {
				t.Fatal(err)
			}
			arch := tc.requested
			if arch == "" {
				arch = tc.arch
			}
			managerImage := tc.amdImage
			if arch == "arm64" {
				managerImage = tc.armImage
				if managerImage == "" {
					managerImage = "quay.io/carewright/sonataflow-operator@sha256:297050432f231e9a4d0e77f094f9c2f5ea84ad7e763bef0454a3b7c71d43cc37"
				}
			}
			bootstrapCheckSonataFlowRendered(t, rendered, arch, managerImage, tc.proxy)
		})
	}
}

func bootstrapCheckSonataFlowRendered(t *testing.T, rendered []byte, arch, managerImage, proxyImage string) {
	t.Helper()
	decoder := yaml.NewYAMLOrJSONDecoder(bytes.NewReader(rendered), 4096)
	deployments, configMaps := 0, 0
	for {
		var raw json.RawMessage
		if err := decoder.Decode(&raw); err != nil {
			if err == io.EOF {
				break
			}
			t.Fatal(err)
		}
		var meta metav1.TypeMeta
		if err := json.Unmarshal(raw, &meta); err != nil {
			t.Fatal(err)
		}
		if meta.Kind == "ConfigMap" {
			configMaps++
			if !bytes.Contains(raw, []byte("preserve-this-literal")) {
				t.Fatal("unrelated resource changed")
			}
			continue
		}
		var deployment appsv1.Deployment
		if err := json.Unmarshal(raw, &deployment); err != nil {
			t.Fatal(err)
		}
		deployments++
		pod := deployment.Spec.Template.Spec
		if pod.NodeSelector["kubernetes.io/arch"] != arch || pod.NodeSelector["kubernetes.io/os"] != "linux" || pod.NodeSelector["storage"] != "local" {
			t.Fatalf("wrong scheduling: %v", pod.NodeSelector)
		}
		if len(pod.ImagePullSecrets) != 1 || pod.ImagePullSecrets[0].Name != "existing-quay-pull" {
			t.Fatal("preconfigured pull Secret was not preserved")
		}
		if len(pod.Containers) != 2 || pod.Containers[0].Image != proxyImage {
			t.Fatalf("wrong proxy/containers: %v", pod.Containers)
		}

		if pod.Containers[1].Image != managerImage || pod.Containers[1].Env[0].Value != "quay.io/carewright/reviewed-runtime:10.2.0" {
			t.Fatalf("wrong controller image or runtime env: %v", pod.Containers[1])
		}
		for _, container := range pod.Containers {
			if container.ImagePullPolicy != "Always" {
				t.Fatalf("wrong pull policy: %s", container.ImagePullPolicy)
			}
		}
	}
	if deployments != 1 || configMaps != 1 {
		t.Fatalf("unexpected rendered resources: deployments=%d configMaps=%d", deployments, configMaps)
	}
}
