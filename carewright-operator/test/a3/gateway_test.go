// Copyright 2026. Licensed under the Apache License, Version 2.0.
package a3

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/apimachinery/pkg/util/wait"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/tools/clientcmd"
	"sigs.k8s.io/controller-runtime/pkg/client"
)

const audience = "carewright-openshell-controller"

type evidenceRow struct {
	ID       string `json:"id"`
	Passed   bool   `json:"passed"`
	Observed string `json:"observed"`
}
type evidence struct {
	SchemaVersion   int           `json:"schemaVersion"`
	Environment     string        `json:"environment"`
	Namespace       string        `json:"namespace"`
	RunID           string        `json:"runID"`
	CandidateSHA    string        `json:"candidateSHA"`
	GatewayVersion  string        `json:"gatewayVersion"`
	ControllerImage string        `json:"controllerImage"`
	StartedAt       time.Time     `json:"startedAt"`
	CompletedAt     time.Time     `json:"completedAt"`
	Passed          bool          `json:"passed"`
	Rows            []evidenceRow `json:"rows"`
}
type probeResult struct {
	Probe       string `json:"probe"`
	Passed      bool   `json:"passed"`
	Code        string `json:"grpcCode"`
	Fingerprint string `json:"fingerprint"`
	ExpiresAt   int64  `json:"expiresAt"`
}
type acceptance struct {
	t                                 *testing.T
	ctx                               context.Context
	kube                              kubernetes.Interface
	objects                           client.Client
	sandboxes                         dynamic.ResourceInterface
	namespace, runID, image, endpoint string
	report                            *evidence
	requests                          []string
	audienceChanged                   bool
}

// TestA3GatewayAcceptance runs only in an explicitly selected, dedicated test
// namespace. No envtest, fake gateway or manually patched status is used.
func TestA3GatewayAcceptance(t *testing.T) {
	if os.Getenv("A3_RUN") != "1" {
		t.Skip("use scripts/test-gateway-a3.sh with an isolated namespace")
	}
	required := func(name string) string {
		t.Helper()
		v := os.Getenv(name)
		if v == "" {
			t.Fatalf("set %s", name)
		}
		return v
	}
	ns, runID := required("A3_NAMESPACE"), required("A3_RUN_ID")
	report := &evidence{SchemaVersion: 1,
		Environment:     required("A3_ENVIRONMENT"),
		Namespace:       ns,
		RunID:           runID,
		CandidateSHA:    required("A3_CANDIDATE_SHA"),
		GatewayVersion:  "0.1.12",
		ControllerImage: required("A3_CONTROLLER_IMAGE"),
		StartedAt:       time.Now().UTC(),
		Rows:            []evidenceRow{}}
	if report.Environment != "kind" && report.Environment != "openshift" {
		t.Fatal("invalid environment")
	}
	output := required("A3_EVIDENCE_DIR")
	if err := os.MkdirAll(output, 0700); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		report.CompletedAt = time.Now().UTC()
		report.Passed = !t.Failed() && len(report.Rows) == 7
		data, err := json.MarshalIndent(report, "", "  ")
		if err != nil {
			t.Error(err)
			return
		}
		if err = os.WriteFile(filepath.Join(output, "gateway-a3.json"), append(data, '\n'), 0600); err != nil {
			t.Error(err)
		}
	})
	loading := &clientcmd.ClientConfigLoadingRules{ExplicitPath: required("KUBECONFIG")}
	overrides := &clientcmd.ConfigOverrides{CurrentContext: required("KUBE_CONTEXT")}
	config, err := clientcmd.NewNonInteractiveDeferredLoadingClientConfig(loading, overrides).ClientConfig()
	if err != nil {
		t.Fatal("cannot load explicit test kubeconfig")
	}
	kube, err := kubernetes.NewForConfig(config)
	if err != nil {
		t.Fatal(err)
	}
	scheme := runtime.NewScheme()
	if err = appsv1alpha1.AddToScheme(scheme); err != nil {
		t.Fatal(err)
	}
	objects, err := client.New(config, client.Options{Scheme: scheme})
	if err != nil {
		t.Fatal(err)
	}
	dyn, err := dynamic.NewForConfig(config)
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 22*time.Minute)
	defer cancel()
	namespace, err := kube.CoreV1().Namespaces().Get(ctx, ns, metav1.GetOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if namespace.Labels["carewright.io/a3-run"] != runID {
		t.Fatal("refusing to mutate a namespace not owned by this test run")
	}
	release := required("A3_GATEWAY_RELEASE")
	gateway, err := kube.AppsV1().StatefulSets(ns).Get(ctx, release, metav1.GetOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if gateway.Labels["app.kubernetes.io/version"] != report.GatewayVersion {
		t.Fatal("gateway version differs from candidate pin")
	}
	a := &acceptance{t: t,
		ctx:     ctx,
		kube:    kube,
		objects: objects,
		sandboxes: dyn.Resource(schema.GroupVersionResource{Group: "agents.x-k8s.io",
			Version:  "v1beta1",
			Resource: "sandboxes"}).Namespace(ns),
		namespace: ns,
		runID:     runID,
		image:     required("A3_PROBE_IMAGE"),
		endpoint:  "https://" + release + "." + ns + ".svc.cluster.local:8080",
		report:    report}
	initial, err := a.sandboxes.List(ctx, metav1.ListOptions{})
	if err != nil {
		t.Fatal(err)
	}
	if len(initial.Items) != 0 {
		t.Fatal("test namespace contains existing sandboxes")
	}
	t.Cleanup(a.cleanup)
	controllerImage := a.controllerPod().Spec.Containers[0].Image
	if controllerImage != report.ControllerImage {
		t.Fatal("deployed controller image differs from evidence candidate")
	}
	a.refusal("anonymous-refusal", "")
	a.refusal("wrong-audience-refusal", "/var/run/secrets/kubernetes.io/serviceaccount/token")
	a.refusal("malformed-token-refusal", "/invalid/token")
	// Break only our test controller, then observe its real reconcile condition.
	a.audienceChanged = true
	a.setAudience("a3-wrong-audience")
	first := a.createRequest("first")
	a.waitAuthenticationFailure(first)
	a.row("controller-authentication-failure-status", "Ready=False; reason=GatewayAuthenticationFailed")
	a.setAudience(audience)
	a.audienceChanged = false
	controller := a.controllerPod()
	state := a.tokenState(controller.Name)
	if state.ExpiresAt > time.Now().Add(11*time.Minute).Unix() {
		t.Fatal("token lifetime exceeds the short-lived acceptance window")
	}
	a.waitReady(first)
	a.assertRunningWorkload()
	a.row("controller-create", "deployed controller Ready=True; AgentSandbox and owned workload Pod running")
	// Observe real kubelet renewal, and outlive the original token so a cached
	// credential cannot pass the second creation during its remaining lifetime.
	a.until(12*time.Minute, func() bool {
		current := a.tokenState(controller.Name)
		return current.Fingerprint != state.Fingerprint &&
			current.ExpiresAt > state.ExpiresAt &&
			time.Now().Unix() > state.ExpiresAt+10
	}, "kubelet renewal/original-token expiry not observed")
	same := a.controllerPod()
	if same.UID != controller.UID ||
		same.Status.ContainerStatuses[0].RestartCount != controller.Status.ContainerStatuses[0].RestartCount {
		t.Fatal("controller restarted during renewal")
	}
	second := a.createRequest("renewed")
	a.waitReady(second)
	a.row("kubelet-rotation", "same controller Pod created second sandbox after original token expiry")
}
func (a *acceptance) row(id, observed string) {
	a.t.Helper()
	a.report.Rows = append(a.report.Rows, evidenceRow{ID: id, Passed: true, Observed: observed})
	a.t.Logf("PASS %s: %s", id, observed)
}
func (a *acceptance) until(timeout time.Duration, condition func() bool, message string) {
	a.t.Helper()
	if err := wait.PollUntilContextTimeout(a.ctx,
		2*time.Second,
		timeout,
		true,
		func(context.Context) (bool, error) {
			return condition(), nil
		}); err != nil {
		a.t.Fatal(message)
	}
}
func ptr[T any](v T) *T { return &v }
func (a *acceptance) refusal(id, tokenFile string) {
	a.t.Helper()
	name := "a3-" + strings.TrimSuffix(id, "-refusal")
	args := []string{"-mode=refusal",
		"-endpoint=" + a.endpoint,
		"-ca-file=/trust/ca.crt",
		"-image=" + a.image,
		"-sandbox=" + name + "-" + a.runID}
	if tokenFile != "" {
		args = append(args, "-token-file="+tokenFile)
	}
	pod := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: name,
		Namespace: a.namespace},
		Spec: corev1.PodSpec{RestartPolicy: corev1.RestartPolicyNever,
			Containers: []corev1.Container{{Name: "probe",
				Image:           a.image,
				ImagePullPolicy: corev1.PullIfNotPresent,
				Args:            args,
				SecurityContext: &corev1.SecurityContext{AllowPrivilegeEscalation: ptr(false),
					ReadOnlyRootFilesystem: ptr(true),
					Capabilities:           &corev1.Capabilities{Drop: []corev1.Capability{"ALL"}},
					RunAsNonRoot:           ptr(true),
					SeccompProfile:         &corev1.SeccompProfile{Type: corev1.SeccompProfileTypeRuntimeDefault}},
				VolumeMounts: []corev1.VolumeMount{{Name: "trust",
					MountPath: "/trust",
					ReadOnly:  true}}}},
			Volumes: []corev1.Volume{configMapVolume("trust", "carewright-openshell-gateway-ca")}}}

	if id == "malformed-token-refusal" {
		cm := &corev1.ConfigMap{ObjectMeta: metav1.ObjectMeta{Name: "a3-invalid-token",
			Namespace: a.namespace},
			Data: map[string]string{"token": "not-a-jwt"}}
		if _, err := a.kube.CoreV1().ConfigMaps(a.namespace).Create(a.ctx, cm, metav1.CreateOptions{}); err != nil {
			a.t.Fatal(err)
		}
		pod.Spec.Volumes = append(pod.Spec.Volumes, configMapVolume("invalid", cm.Name))
		pod.Spec.Containers[0].VolumeMounts = append(pod.Spec.Containers[0].VolumeMounts,
			corev1.VolumeMount{Name: "invalid",
				MountPath: "/invalid",
				ReadOnly:  true})
	}
	if _, err := a.kube.CoreV1().Pods(a.namespace).Create(a.ctx, pod, metav1.CreateOptions{}); err != nil {
		a.t.Fatal(err)
	}
	a.until(3*time.Minute, func() bool {
		p, err := a.kube.CoreV1().Pods(a.namespace).Get(a.ctx, name, metav1.GetOptions{})
		return err == nil && (p.Status.Phase == corev1.PodSucceeded || p.Status.Phase == corev1.PodFailed)
	}, "refusal Pod did not complete; startup/network errors cannot pass")
	data, err := a.kube.CoreV1().Pods(a.namespace).GetLogs(name, &corev1.PodLogOptions{}).DoRaw(a.ctx)
	if err != nil {
		a.t.Fatal("cannot read refusal result")
	}
	var value probeResult
	if json.Unmarshal(data, &value) != nil || !value.Passed || value.Code != "Unauthenticated" {
		a.t.Fatalf("%s did not return explicit gRPC Unauthenticated", id)
	}
	pod, err = a.kube.CoreV1().Pods(a.namespace).Get(a.ctx, name, metav1.GetOptions{})
	if err != nil || pod.Status.Phase != corev1.PodSucceeded {
		a.t.Fatal("refusal probe failed")
	}
	a.row(id, "unlabelled in-namespace Pod: gRPC Unauthenticated (16), verified TLS")
}
func (a *acceptance) updateAudience(ctx context.Context, value string) error {
	deployment, err := a.kube.AppsV1().Deployments(a.namespace).Get(ctx, "a3-controller-manager", metav1.GetOptions{})
	if err != nil {
		return err
	}
	found := false
	for i := range deployment.Spec.Template.Spec.Volumes {
		v := &deployment.Spec.Template.Spec.Volumes[i]
		if v.Name != "openshell-controller-token" || v.Projected == nil {
			continue
		}
		for j := range v.Projected.Sources {
			if token := v.Projected.Sources[j].ServiceAccountToken; token != nil {
				token.Audience = value
				found = true
			}
		}
	}
	if !found {
		return fmt.Errorf("production projected-token volume missing")
	}
	if _, err = a.kube.AppsV1().Deployments(a.namespace).Update(ctx, deployment, metav1.UpdateOptions{}); err != nil {
		return err
	}
	return nil
}

func (a *acceptance) setAudience(value string) {
	a.t.Helper()
	if err := a.updateAudience(a.ctx, value); err != nil {
		a.t.Fatal(err)
	}
	a.until(3*time.Minute, func() bool {
		d, err := a.kube.AppsV1().Deployments(a.namespace).Get(a.ctx, "a3-controller-manager", metav1.GetOptions{})
		return err == nil &&
			d.Status.ObservedGeneration >= d.Generation &&
			d.Status.UpdatedReplicas == 1 &&
			d.Status.Replicas == 1 &&
			d.Status.AvailableReplicas == 1
	}, "controller rollout failed")
}
func (a *acceptance) controllerPod() *corev1.Pod {
	a.t.Helper()
	var result *corev1.Pod
	a.until(2*time.Minute, func() bool {
		pods, err := a.kube.CoreV1().Pods(a.namespace).List(a.ctx,
			metav1.ListOptions{LabelSelector: "control-plane=controller-manager"})
		if err != nil {
			return false
		}
		for i := range pods.Items {
			p := &pods.Items[i]
			if p.DeletionTimestamp != nil {
				continue
			}
			for _, c := range p.Status.Conditions {
				if c.Type == corev1.PodReady && c.Status == corev1.ConditionTrue && len(p.Status.ContainerStatuses) > 0 {
					result = p
					return true
				}
			}
		}
		return false
	}, "controller Pod not ready")
	return result
}
func (a *acceptance) tokenState(pod string) probeResult {
	a.t.Helper()
	args := []string{}
	if v := os.Getenv("KUBE_CONTEXT"); v != "" {
		args = append(args, "--context", v)
	}
	args = append(args,
		"-n",
		a.namespace,
		"exec",
		pod,
		"-c",
		"manager",
		"--",
		"/a3-probe",
		"-mode=token-state",
		"-token-file=/var/run/carewright/openshell-token/token")
	cli := os.Getenv("KUBECTL")
	if cli == "" {
		cli = "kubectl"
	}
	data, err := exec.CommandContext(a.ctx, cli, args...).Output()
	if err != nil {
		a.t.Fatal("cannot observe controller token projection")
	}
	var state probeResult
	if json.Unmarshal(data, &state) != nil || !state.Passed || state.Fingerprint == "" {
		a.t.Fatal("invalid token-state result")
	}
	return state
}
func (a *acceptance) createRequest(suffix string) string {
	a.t.Helper()
	name := "a3-" + a.runID + "-" + suffix
	r := &appsv1alpha1.SandboxRequest{ObjectMeta: metav1.ObjectMeta{Name: name,
		Namespace: a.namespace},
		Spec: appsv1alpha1.SandboxRequestSpec{Image: a.image,
			Command: []string{"/usr/local/bin/a3-probe",
				"-mode=serve"},
			Resources: appsv1alpha1.SandboxResources{CPU: "100m",
				Memory: "128Mi"}}}
	if err := a.objects.Create(a.ctx, r); err != nil {
		a.t.Fatal(err)
	}
	a.requests = append(a.requests, name)
	return name
}
func (a *acceptance) waitReady(name string) {
	a.t.Helper()
	a.until(5*time.Minute, func() bool {
		var r appsv1alpha1.SandboxRequest
		if a.objects.Get(a.ctx, types.NamespacedName{Namespace: a.namespace, Name: name}, &r) != nil {
			return false
		}
		for _, c := range r.Status.Conditions {
			if c.Type == "Ready" &&
				c.Status == metav1.ConditionTrue &&
				c.ObservedGeneration == r.Generation &&
				r.Status.SandboxID != "" {
				return true
			}
		}
		return false
	}, "controller did not reach Ready=True; inspect retained synthetic status/events")
}
func (a *acceptance) assertRunningWorkload() {
	a.t.Helper()
	a.until(2*time.Minute, func() bool {
		sandboxes, err := a.sandboxes.List(a.ctx, metav1.ListOptions{})
		if err != nil || len(sandboxes.Items) == 0 {
			return false
		}
		owners := map[types.UID]bool{}
		for _, sb := range sandboxes.Items {
			owners[sb.GetUID()] = true
		}
		pods, err := a.kube.CoreV1().Pods(a.namespace).List(a.ctx, metav1.ListOptions{})
		if err != nil {
			return false
		}
		for _, p := range pods.Items {
			if p.Status.Phase != corev1.PodRunning {
				continue
			}
			owned := false
			for _, owner := range p.OwnerReferences {
				owned = owned || owners[owner.UID]
			}
			for _, c := range p.Status.Conditions {
				if owned && c.Type == corev1.PodReady && c.Status == corev1.ConditionTrue {
					return true
				}
			}
		}
		return false
	}, "no Ready workload Pod owned by an AgentSandbox")
}
func (a *acceptance) cleanup() {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()
	// A failed negative-status assertion must not strand finalizers behind the
	// deliberately invalid credential. Restore only this run-owned controller.
	if a.audienceChanged {
		if err := a.updateAudience(ctx, audience); err != nil {
			a.t.Error("cannot restore synthetic controller token audience")
		}
	}
	for _, name := range a.requests {
		r := &appsv1alpha1.SandboxRequest{ObjectMeta: metav1.ObjectMeta{Namespace: a.namespace, Name: name}}
		if err := a.objects.Delete(ctx, r); err != nil && !apierrors.IsNotFound(err) {
			a.t.Error("cannot delete synthetic SandboxRequest")
			return
		}
	}
	err := wait.PollUntilContextTimeout(ctx, 2*time.Second, 3*time.Minute, true, func(ctx context.Context) (bool, error) {
		for _, name := range a.requests {
			var r appsv1alpha1.SandboxRequest
			if err := a.objects.Get(ctx,
				types.NamespacedName{Namespace: a.namespace,
					Name: name},
				&r); !apierrors.IsNotFound(err) {
				return false, nil
			}
		}
		sandboxes, err := a.sandboxes.List(ctx, metav1.ListOptions{})
		return err == nil && len(sandboxes.Items) == 0, nil
	})
	if err != nil {
		a.t.Error("controller did not finalize sandbox deletion")
		return
	}
	a.row("controller-delete", "SandboxRequest finalizers completed; AgentSandbox resources removed")
}

func (a *acceptance) waitAuthenticationFailure(name string) {
	a.t.Helper()
	a.until(2*time.Minute, func() bool {
		var r appsv1alpha1.SandboxRequest
		if a.objects.Get(a.ctx, types.NamespacedName{Namespace: a.namespace, Name: name}, &r) != nil {
			return false
		}
		for _, c := range r.Status.Conditions {
			if c.Type == "Ready" &&
				c.Status == metav1.ConditionFalse &&
				c.Reason == "GatewayAuthenticationFailed" &&
				c.ObservedGeneration == r.Generation {
				return true
			}
		}
		return false
	}, "controller did not surface GatewayAuthenticationFailed")
}

func configMapVolume(name, source string) corev1.Volume {
	return corev1.Volume{
		Name: name,
		VolumeSource: corev1.VolumeSource{
			ConfigMap: &corev1.ConfigMapVolumeSource{
				LocalObjectReference: corev1.LocalObjectReference{Name: source},
			},
		},
	}
}
