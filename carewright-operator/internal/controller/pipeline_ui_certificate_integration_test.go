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
package controller

import (
	"context"
	"fmt"
	"path/filepath"
	"testing"
	"time"

	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/util/wait"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/config"
	"sigs.k8s.io/controller-runtime/pkg/envtest"
	metricsserver "sigs.k8s.io/controller-runtime/pkg/metrics/server"
)

func awaitManagedUI(t *testing.T, ctx context.Context, description string, check func() error) {
	t.Helper()
	var last error
	err := wait.PollUntilContextTimeout(ctx, 50*time.Millisecond, 15*time.Second, true, func(context.Context) (bool, error) { last = check(); return last == nil, nil })
	if err != nil {
		t.Fatalf("%s: %v (%v)", description, err, last)
	}
}

// Certificate status and issuance are simulated. The API server, manager,
// ownership watches, CRD validation, generation tracking and Secret events are real.
func managedUIEnvironment(t *testing.T) (context.Context, client.Client) {
	t.Helper()
	testEnv := &envtest.Environment{
		UseExistingCluster:    ptrTo(false),
		BinaryAssetsDirectory: getFirstFoundEnvTestBinaryDir(),
		CRDDirectoryPaths:     []string{filepath.Join("..", "..", "config", "crd", "bases"), filepath.Join("testdata", "crds"), filepath.Join("testdata", "cert-manager-crds")},
		ErrorIfCRDPathMissing: true,
	}
	restConfig, err := testEnv.Start()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := testEnv.Stop(); err != nil {
			t.Error(err)
		}
	})
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	scheme := securityTestScheme(t)
	api, err := client.New(restConfig, client.Options{Scheme: scheme})
	if err != nil {
		t.Fatal(err)
	}
	const namespace = "managed-ui"
	if err := api.Create(ctx, &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: namespace}}); err != nil {
		t.Fatal(err)
	}
	manager, err := ctrl.NewManager(restConfig, ctrl.Options{Scheme: scheme, Metrics: metricsserver.Options{BindAddress: "0"}, HealthProbeBindAddress: "0",
		// Other tests start these controller names against a separate envtest server.
		Controller: config.Controller{SkipNameValidation: ptrTo(true)}})
	if err != nil {
		t.Fatal(err)
	}
	ingesterController := &CPGIngesterReconciler{Client: manager.GetClient(), Scheme: scheme}
	writerController := &CarePlanWriterReconciler{Client: manager.GetClient(), Scheme: scheme}
	if err := ingesterController.SetupWithManager(manager); err != nil {
		t.Fatal(err)
	}
	if err := writerController.SetupWithManager(manager); err != nil {
		t.Fatal(err)
	}
	if !ingesterController.exposureOptions.CertificatesAvailable || ingesterController.exposureOptions.RoutesAvailable {
		t.Fatal("incorrect optional-API discovery")
	}
	done := make(chan error, 1)
	go func() { done <- manager.Start(ctx) }()
	t.Cleanup(func() {
		cancel()
		select {
		case err := <-done:
			if err != nil {
				t.Error(err)
			}
		case <-time.After(10 * time.Second):
			t.Error("manager did not stop")
		}
	})
	return ctx, api
}

func TestManagedUIIssuanceControlPlane(t *testing.T) {
	ctx, api := managedUIEnvironment(t)
	ingester, writer := exposureTestPipelines("managed-ui")
	ingester.Spec.Exposure = managedExposureSpec()
	writer.Spec.Exposure = managedExposureSpec()
	for _, owner := range []client.Object{ingester, writer} {
		t.Run(owner.GetName(), func(t *testing.T) { verifyManagedUIIssuance(t, ctx, api, owner) })
	}
}

func verifyManagedUIIssuance(t *testing.T, ctx context.Context, api client.Client, owner client.Object) {
	t.Helper()
	namespace := owner.GetNamespace()
	if err := api.Create(ctx, owner); err != nil {
		t.Fatal(err)
	}
	spec, err := resolveUIExposure(owner, pipelineUIExposure(owner), false)
	if err != nil {
		t.Fatal(err)
	}
	awaitManagedUI(t, ctx, "create generated endpoint and Certificate", func() error {
		workflow := sonataFlowObject()
		if err := api.Get(ctx, client.ObjectKey{Namespace: namespace, Name: workflowResourceName(owner)}, workflow); err != nil {
			return err
		}
		workflow.Object["status"] = map[string]any{"observedGeneration": workflow.GetGeneration(), "conditions": []any{map[string]any{"type": "Running", "status": "True"}}}
		if err := api.Status().Update(ctx, workflow); err != nil {
			return err
		}
		certificate := certificateObject()
		return api.Get(ctx, client.ObjectKey{Namespace: namespace, Name: uiCertificateName(owner)}, certificate)
	})
	awaitTLSCondition(t, ctx, api, owner, false)
	certificate := certificateObject()
	certificateKey := client.ObjectKey{Namespace: namespace, Name: uiCertificateName(owner)}
	if err := api.Get(ctx, certificateKey, certificate); err != nil {
		t.Fatal(err)
	}
	// A Ready condition alone is insufficient when serving material is missing.
	certificate.Object["status"] = map[string]any{"conditions": []any{map[string]any{"type": "Ready", "status": "True", "observedGeneration": certificate.GetGeneration()}}}
	if err := api.Status().Update(ctx, certificate); err != nil {
		t.Fatal(err)
	}
	awaitTLSCondition(t, ctx, api, owner, false)
	secret := syntheticManagedUISecret(t, owner, spec)
	if err := api.Create(ctx, secret); err != nil {
		t.Fatal(err)
	}
	for _, component := range []string{"ui", "bff"} {
		awaitManagedUI(t, ctx, "mark synthetic UI/BFF workload available", func() error {
			var deployment appsv1.Deployment
			if err := api.Get(ctx, client.ObjectKey{Namespace: namespace, Name: dependencyResourceName(owner.GetName(), component)}, &deployment); err != nil {
				return err
			}
			deployment.Status.ObservedGeneration = deployment.Generation
			deployment.Status.Replicas = 1
			deployment.Status.ReadyReplicas = 1
			deployment.Status.AvailableReplicas = 1
			return api.Status().Update(ctx, &deployment)
		})
	}
	awaitTLSCondition(t, ctx, api, owner, true)
	if err := api.Delete(ctx, secret); err != nil {
		t.Fatal(err)
	}
	awaitTLSCondition(t, ctx, api, owner, false)
	// Reissuance/rotation is performed by the simulated issuer, never our operator.
	secret = syntheticManagedUISecret(t, owner, spec)
	if err := api.Create(ctx, secret); err != nil {
		t.Fatal(err)
	}
	awaitTLSCondition(t, ctx, api, owner, true)
	// Real API generations must invalidate an old Ready condition on host changes.
	awaitManagedUI(t, ctx, "request changed UI host", func() error {
		if err := api.Get(ctx, client.ObjectKeyFromObject(owner), owner); err != nil {
			return err
		}
		before := owner.DeepCopyObject().(client.Object)
		pipelineUIExposure(owner).Host = "updated-" + owner.GetName() + ".example.test"
		return api.Patch(ctx, owner, client.MergeFrom(before))
	})
	awaitTLSCondition(t, ctx, api, owner, false)
	if err := api.Get(ctx, certificateKey, certificate); err != nil {
		t.Fatal(err)
	}
	if uiCertificateReady(certificate) {
		t.Fatal("previous Certificate Ready condition survived a changed generation")
	}
}

func awaitTLSCondition(t *testing.T, ctx context.Context, api client.Client, owner client.Object, ready bool) {
	t.Helper()
	awaitManagedUI(t, ctx, "observe managed TLS readiness", func() error {
		if err := api.Get(ctx, client.ObjectKeyFromObject(owner), owner); err != nil {
			return err
		}
		condition := meta.FindStatusCondition(*pipelineConditions(owner), uiTLSReadyCondition)
		if condition == nil || (condition.Status == metav1.ConditionTrue) != ready || condition.ObservedGeneration != owner.GetGeneration() {
			return fmt.Errorf("TLS readiness has not converged")
		}
		exposed := meta.FindStatusCondition(*pipelineConditions(owner), "Exposed")
		if exposed == nil || (exposed.Status == metav1.ConditionTrue) != ready || exposed.ObservedGeneration != owner.GetGeneration() {
			return fmt.Errorf("exposure readiness has not converged with TLS")
		}
		return nil
	})
}
