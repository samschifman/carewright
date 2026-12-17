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
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	"sigs.k8s.io/yaml"
)

func TestBootstrapArtifactBackend(t *testing.T) {
	for _, tc := range []struct {
		name, setup, failure string
		contains, excludes   []string
	}{
		{name: "local defaults to MinIO", setup: `platform=kubernetes`, contains: []string{"minio http://minio.carewright.svc.cluster.local:9000 carewright-minio carewright-artifact-credentials minio.carewright.svc.cluster.local 9000"}},
		{name: "OpenShift defaults to MinIO without ODF", setup: `platform=openshift`, contains: []string{"minio http://minio.carewright.svc.cluster.local:9000 carewright-minio carewright-artifact-credentials minio.carewright.svc.cluster.local 9000"}, excludes: []string{"carewright-odf"}},
		{name: "OpenShift explicit ODF opt in", setup: `platform=openshift; artifact_backend=odf`, contains: []string{"odf http://s3.openshift-storage.svc.cluster.local:80 carewright-odf carewright-odf-credentials s3.openshift-storage.svc.cluster.local 80"}},
		{name: "OpenShift explicit MinIO", setup: `platform=openshift; artifact_backend=minio`, contains: []string{"minio http://minio."}, excludes: []string{"carewright-odf"}},
		{name: "ODF is not silently emulated on Kind", setup: `platform=kubernetes; artifact_backend=odf`, failure: "ODF backend requires OpenShift"},
		{name: "HTTPS default port", setup: `platform=openshift; artifact_backend=odf; odf_endpoint=https://s3.example.test`, contains: []string{"s3.example.test 443"}},
		{name: "HTTPS explicit port", setup: `platform=openshift; artifact_backend=odf; odf_endpoint=https://s3.example.test:09443/`, contains: []string{"s3.example.test 9443"}},
		{name: "custom ODF namespace", setup: `platform=openshift; artifact_backend=odf; odf_namespace=odf-test`, contains: []string{"http://s3.odf-test.svc.cluster.local:80"}},
		{name: "endpoint credentials prohibited", setup: `platform=openshift; artifact_backend=odf; odf_endpoint=https://key:password@s3.example.test`, failure: "URL origin without a path or credentials"},
		{name: "endpoint path prohibited", setup: `platform=openshift; artifact_backend=odf; odf_endpoint=https://s3.example.test/bucket`, failure: "URL origin without a path or credentials"},
		{name: "invalid port prohibited", setup: `platform=openshift; artifact_backend=odf; odf_endpoint=https://s3.example.test:65536`, failure: "invalid port"},
		{name: "zero port prohibited", setup: `platform=openshift; artifact_backend=odf; odf_endpoint=https://s3.example.test:0`, failure: "invalid port"},
		{name: "ODF console flag rejected", setup: `platform=openshift; artifact_backend=odf; expose_minio_console=1`, failure: "EXPOSE_MINIO_CONSOLE requires"},
		{name: "ODF endpoint ignored would be unsafe", setup: `platform=kubernetes; odf_endpoint=http://s3.example.test`, failure: "ODF_S3_ENDPOINT requires"},
		{name: "ODF endpoint alone does not opt OpenShift into ODF", setup: `platform=openshift; odf_endpoint=http://s3.example.test`, failure: "ODF_S3_ENDPOINT requires"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			output, err := bootstrapRun(t, tc.setup, `configure_artifact_store; printf '%s %s %s %s %s %s\n' "$artifact_backend" "$artifact_endpoint" "$artifact_profile" "$artifact_secret_name" "$artifact_host" "$artifact_port"`)
			bootstrapExpect(t, output, err, tc.failure, tc.contains, tc.excludes)
		})
	}
}

const odfMocks = `
platform=openshift; artifact_backend=odf; temporary_dir="$HOME"
configure_artifact_store
kube() {
  printf 'kube %s\n' "$*" >&2
  case "$*" in
    'get crd '*) printf '{"spec":{"versions":[{"name":"v1alpha1","served":true,"schema":{"openAPIV3Schema":{"properties":{"spec":{"properties":{"allow_bucket_creation":{"type":"boolean"},"default_resource":{"type":"string"}}}}}}}]}}' ;;
    'get noobaa.noobaa.io '*) printf '{"items":[{"status":{"phase":"%s"}}]}' "${system_phase:-Ready}" ;;
    'get backingstore.'*) printf '{"status":{"phase":"%s","mode":{"modeCode":"%s"}}}' "${backing_phase:-Ready}" "${backing_mode:-OPTIMAL}" ;;
    'get service s3 '*) [[ "${has_s3_service:-1}" == 1 ]] ;;
    'get noobaaaccount.'*)
      [[ "${has_account:-0}" == 1 ]] || return 1
      printf '{"metadata":{"labels":{"app.kubernetes.io/managed-by":"%s","carewright.io/namespace":"carewright"}},"spec":{"allow_bucket_creation":true,"default_resource":"noobaa-default-backing-store"}}' "${account_owner:-carewright-bootstrap}" ;;
    'get secret noobaa-account-'*)
      [[ "${orphan_secret:-0}" == 1 || "${has_account:-0}" == 1 ]] || return 1
      printf '{"data":{"AWS_ACCESS_KEY_ID":"c3ludGhldGljLWtleQ==","AWS_SECRET_ACCESS_KEY":"c3ludGhldGljLXNlY3JldA=="}}' ;;
    '-n carewright get secret carewright-odf-credentials') [[ "${has_credentials:-0}" == 1 ]] ;;
    'get secret carewright-odf-credentials '*)
      printf '{"metadata":{"labels":{"app.kubernetes.io/managed-by":"%s"},"annotations":{"carewright.io/odf-account":"%s"}}}' "${credential_owner:-carewright-bootstrap}" "${credential_source:-openshift-storage/carewright}" ;;
    'create -f -') cat >"$HOME/account.yaml"; has_account=1 ;;
    'create -f - -o name') cat >"$HOME/job.yaml"; printf 'job.batch/carewright-odf-buckets-test' ;;
    'create -f '*'/odf-credentials.json') cp "$temporary_dir/odf-credentials.json" "$HOME/created-secret.json" ;;
    'patch secret carewright-odf-credentials '*) cp "$temporary_dir/odf-credentials-patch.json" "$HOME/patched-secret.json" ;;
    'wait --for=condition=Complete '*) [[ "${bucket_job_ready:-1}" == 1 ]] ;;
    'wait '*|'delete job.batch/carewright-odf-buckets-test '*) return 0 ;;
    *) echo 'unexpected ODF test call' >&2; exit 97 ;;
  esac
}
`

func TestBootstrapODFPreflightReadOnly(t *testing.T) {
	for _, tc := range []struct {
		name, setup, failure string
	}{
		{"fresh healthy ODF", "", ""},
		{"unready NooBaa system rejected", `system_phase=Configuring`, "No ready ODF/NooBaa system"},
		{"unready backing store rejected", `backing_phase=Rejected`, "Ready and OPTIMAL"},
		{"low capacity backing store rejected", `backing_mode=LOW_CAPACITY`, "Ready and OPTIMAL"},
		{"missing default S3 service rejected", `has_s3_service=0`, "No ODF S3 Service"},
		{"owned account reusable", `has_account=1; has_credentials=1`, ""},
		{"foreign account rejected", `has_account=1; account_owner=someone-else`, "refusing to adopt or modify"},
		{"orphan Secret rejected", `orphan_secret=1`, "credential Secret already exists without its account"},
		{"unowned destination rejected", `has_account=1; has_credentials=1; credential_owner=someone-else`, "different owner/source"},
		{"different account source rejected", `has_account=1; has_credentials=1; credential_source=other/account`, "different owner/source"},
		{"no NooBaa CRD", `kube() { return 1; }`, "compatible NooBaaAccount CRD"},
		{"unsupported CRD field names", `kube() { echo '{"spec":{"versions":[{"name":"v1alpha1","served":true,"schema":{"openAPIV3Schema":{"properties":{"spec":{"properties":{"allowBucketCreate":{"type":"boolean"}}}}}}}]}}'; }`, "compatible NooBaaAccount CRD"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			output, err := bootstrapRun(t, odfMocks+tc.setup, "preflight_artifact_store")
			bootstrapExpect(t, output, err, tc.failure, nil, []string{"kube create", "kube patch", "kube delete", "noobaa-admin", "c3ludGhldGlj"})
		})
	}
}

func TestBootstrapODFBucketJobAndCredentials(t *testing.T) {
	output, err := bootstrapRun(t, odfMocks, `
preflight_artifact_store
ensure_odf
cat "$HOME/account.yaml"
cat "$HOME/job.yaml"
# Keys never appear in the diagnostic output.
jq -e '.data.AWS_ACCESS_KEY_ID == .data.ARTIFACT_STORE_ACCESS_KEY and .data.AWS_SECRET_ACCESS_KEY == .data.ARTIFACT_STORE_SECRET_KEY' "$HOME/created-secret.json" >/dev/null
`)
	bootstrapExpect(t, output, err, "", []string{"allow_bucket_creation: true", "default_resource: noobaa-default-backing-store", "ODF buckets ready", "carewright-odf-credentials", "automountServiceAccountToken: false", "mc cp", "mc cat", "mc rm"}, []string{"noobaa-admin", "minio-credentials", "PersistentVolumeClaim", "c3ludGhldGlj", "--insecure"})

	// Parse the generated manifest as Kubernetes sees it and run its actual shell
	// with a local S3-client stub, including failure propagation for the PHI bucket.
	start := strings.Index(output, "apiVersion: batch/v1")
	end := strings.Index(output[start:], "\n#") // no following YAML document expected
	jobYAML := output[start:]
	if end >= 0 {
		jobYAML = jobYAML[:end]
	}
	var job batchv1.Job
	if err := yaml.Unmarshal([]byte(jobYAML), &job); err != nil {
		t.Fatalf("invalid bucket Job YAML: %v\n%s", err, jobYAML)
	}
	if len(job.Spec.Template.Spec.Containers) != 1 {
		t.Fatal("expected one S3-check container")
	}
	if job.Spec.Template.Spec.NodeSelector["kubernetes.io/os"] != "linux" {
		t.Fatal("S3-check Job must target Linux nodes")
	}
	container := job.Spec.Template.Spec.Containers[0]
	if container.EnvFrom[0].SecretRef.Name != "carewright-odf-credentials" || job.Spec.Template.Spec.AutomountServiceAccountToken == nil || *job.Spec.Template.Spec.AutomountServiceAccountToken {
		t.Fatal("bucket Job must use dedicated credentials without an API token")
	}
	// Test only the S3 loop, replacing the job's scratch directory with a private fixture.
	for _, fail := range []string{"", "cpg-phi"} {
		t.Run("write failure="+fail, func(t *testing.T) {
			dir := t.TempDir()
			mock := `#!/bin/sh
printf '%s\n' "$*" >>"$CALL_LOG"
case "$1" in
 cp) case "$3" in *"${FAIL_BUCKET:-never-match}"/*) exit 42;; esac ;;
 cat) printf synthetic-bootstrap-probe ;;
esac
`
			if err := os.WriteFile(filepath.Join(dir, "mc"), []byte(mock), 0o700); err != nil {
				t.Fatal(err)
			}
			program := strings.ReplaceAll(container.Args[0], "/tmp/", dir+"/")
			command := exec.Command("/bin/sh", "-ec", program)
			command.Env = []string{"PATH=" + dir + ":" + os.Getenv("PATH"), "CALL_LOG=" + filepath.Join(dir, "calls"), "FAIL_BUCKET=" + fail,
				"S3_ENDPOINT=http://s3.example.test:80", "AWS_ACCESS_KEY_ID=synthetic-key", "AWS_SECRET_ACCESS_KEY=synthetic-secret", "ARTIFACT_BUCKET=cpg-artifacts", "PHI_BUCKET=cpg-phi", "HOSTNAME=synthetic-job"}
			result, runErr := command.CombinedOutput()
			if (fail == "") != (runErr == nil) {
				t.Fatalf("unexpected result: %v %s", runErr, result)
			}
			calls, _ := os.ReadFile(filepath.Join(dir, "calls"))
			for _, bucket := range []string{"cpg-artifacts", "cpg-phi"} {
				if !strings.Contains(string(calls), "cp "+dir+"/probe carewright/"+bucket+"/") {
					t.Errorf("missing write check for %s: %s", bucket, calls)
				}
			}
		})
	}
}

func TestBootstrapODFReuseAndFailure(t *testing.T) {
	for _, tc := range []struct {
		name, setup, failure string
		contains, excludes   []string
	}{
		{name: "rotated source refreshes owned destination", setup: `has_account=1; has_credentials=1`, contains: []string{"kube patch secret", "ODF buckets ready"}, excludes: []string{"kube create -f -\n", "minio-credentials"}},
		{name: "read write check failure is not readiness", setup: `bucket_job_ready=0`, failure: "ODF bucket initialization/access verification failed", excludes: []string{"ODF buckets ready", "kube delete"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			output, err := bootstrapRun(t, odfMocks+tc.setup, "ensure_odf")
			bootstrapExpect(t, output, err, tc.failure, tc.contains, tc.excludes)
		})
	}
}

func TestBootstrapStorageDispatch(t *testing.T) {
	for _, backend := range []string{"minio", "odf"} {
		output, err := bootstrapRun(t, `artifact_backend=`+backend+`
ensure_minio() { echo minio-path; }
ensure_odf() { echo odf-path; }
`, "ensure_artifact_store")
		bootstrapExpect(t, output, err, "", []string{backend + "-path"}, nil)
	}
}

// The Secret format remains a ProviderSource contract, not backend-specific API.
func TestBootstrapODFSecretContract(t *testing.T) {
	output, err := bootstrapRun(t, odfMocks, `ensure_odf >/dev/null; cat "$HOME/created-secret.json"`)
	if err != nil {
		t.Fatal(err, output)
	}
	start := strings.Index(output, "{\n")
	var secret corev1.Secret
	if start < 0 {
		t.Fatal("missing Secret JSON", output)
	}
	if err := json.Unmarshal([]byte(output[start:]), &secret); err != nil {
		t.Fatal(err)
	}
	if secret.Name != "carewright-odf-credentials" || secret.Namespace != "carewright" || string(secret.Data["AWS_ACCESS_KEY_ID"]) != "synthetic-key" || string(secret.Data["ARTIFACT_STORE_SECRET_KEY"]) != "synthetic-secret" {
		t.Fatal("incorrect S3 provider Secret contract")
	}
}

func TestBootstrapS3ProfileRendering(t *testing.T) {
	repo, err := filepath.Abs("../..")
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		platform, backend, profile, host string
		port                             int
	}{
		{"kubernetes", "auto", "carewright-minio", "minio.carewright.svc.cluster.local", 9000},
		{"openshift", "auto", "carewright-minio", "minio.carewright.svc.cluster.local", 9000},
		{"openshift", "odf", "carewright-odf", "s3.openshift-storage.svc.cluster.local", 80},
	} {
		t.Run(tc.platform+"/"+tc.backend, func(t *testing.T) {
			output, err := bootstrapRun(t, `platform=`+tc.platform+`; artifact_backend=`+tc.backend+`; repo_dir="$TEST_REPO"; temporary_dir="$HOME"`, `
configure_artifact_store >/dev/null
render_s3_profile
cat "$temporary_dir/$artifact_profile.yaml"
`, "TEST_REPO="+repo)
			bootstrapExpect(t, output, err, "", nil, []string{"__S3_", "__PROFILE_", "__NAMESPACE__"})
			var profile struct {
				ID        string `json:"id"`
				Endpoints []struct {
					Host    string `json:"host"`
					Port    int    `json:"port"`
					Signing string `json:"credential_signing"`
					Service string `json:"signing_service"`
					Region  string `json:"signing_region"`
				} `json:"endpoints"`
				Credentials []struct {
					EnvVars []string `json:"env_vars"`
				} `json:"credentials"`
			}
			if err := yaml.Unmarshal([]byte(output), &profile); err != nil {
				t.Fatal(err)
			}
			if profile.ID != tc.profile || len(profile.Endpoints) != 1 || profile.Endpoints[0].Host != tc.host || profile.Endpoints[0].Port != tc.port || profile.Endpoints[0].Signing != "sigv4" || profile.Endpoints[0].Service != "s3" || profile.Endpoints[0].Region != "us-east-1" {
				t.Fatalf("incorrect S3 profile: %s", output)
			}
			keys := map[string]bool{}
			for _, credential := range profile.Credentials {
				for _, key := range credential.EnvVars {
					keys[key] = true
				}
			}
			for _, key := range []string{"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "ARTIFACT_STORE_ACCESS_KEY", "ARTIFACT_STORE_SECRET_KEY"} {
				if !keys[key] {
					t.Errorf("missing %s", key)
				}
			}
		})
	}
}

func TestBootstrapMinIOArchitectureImages(t *testing.T) {
	for _, tc := range []struct {
		name, architectures, failure, wantImage, wantArch string
		env                                               []string
	}{
		{name: "amd64 selects Carewright mirror", architectures: "amd64", wantArch: "amd64", wantImage: "quay.io/carewright/minio@sha256:9c25bac3d44ef57943e1ed9ca808a6c6c04d128a5e38937db6818a16a4aa5473"},
		{name: "arm64 selects native Carewright mirror", architectures: "arm64", wantArch: "arm64", wantImage: "quay.io/carewright/minio@sha256:2f38488b47178bdf5f553fe46e0c85ee54bb61217263c8f0e4f1e2aa8e3eb4f0"},
		{name: "reviewed ARM64 mirror override", architectures: "arm64", wantArch: "arm64", wantImage: "quay.io/carewright/minio:reviewed-arm64", env: []string{"MINIO_IMAGE_ARM64=quay.io/carewright/minio:reviewed-arm64"}},
		{name: "explicit image wins on ARM64", architectures: "arm64", wantImage: "quay.io/carewright/minio:reviewed", env: []string{"MINIO_IMAGE=quay.io/carewright/minio:reviewed"}},
		{name: "mixed nodes require reviewed multiarch image", architectures: "amd64 arm64", failure: "require an explicit MINIO_IMAGE"},
		{name: "unsupported nodes fail closed", architectures: "ppc64le", failure: "require an explicit MINIO_IMAGE"},
		{name: "explicit multiarch image on mixed nodes", architectures: "amd64 arm64", wantImage: "quay.io/carewright/minio:multiarch", env: []string{"MINIO_IMAGE=quay.io/carewright/minio:multiarch"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			env := append([]string{"ARCHITECTURES=" + tc.architectures}, tc.env...)
			output, err := bootstrapRun(t, `cluster_architectures="$ARCHITECTURES"`, `select_minio_image; printf 'image=%s target=%s\n' "$minio_image" "$minio_node_arch"`, env...)
			var contains []string
			if tc.failure == "" {
				contains = []string{"image=" + tc.wantImage + " target=" + tc.wantArch}
			}
			bootstrapExpect(t, output, err, tc.failure, contains, nil)
		})
	}
}
