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
	"time"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	. "github.com/onsi/ginkgo/v2"
	. "github.com/onsi/gomega"
	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	networkingv1 "k8s.io/api/networking/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	clientgoscheme "k8s.io/client-go/kubernetes/scheme"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/cache"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/config"
	metricsserver "sigs.k8s.io/controller-runtime/pkg/metrics/server"
)

const (
	exposureTestIngesterOrigin = "CPG_PUBLIC_ORIGIN"
	exposureTestWriterOrigin   = "ACP_PUBLIC_ORIGIN"
)

// No test of exposure may connect to a developer's OpenShell gateway.
type exposureTestOpenShellFactory struct{}

func (exposureTestOpenShellFactory) NewClient(appsv1alpha1.SandboxGatewaySpec) (*OpenShellClientSession, error) {
	return nil, fmt.Errorf("OpenShell execution is intentionally disabled in exposure envtest")
}

func exposureTestPipelines(namespace string) (*appsv1alpha1.CPGIngester, *appsv1alpha1.CarePlanWriter) {
	component := appsv1alpha1.ComponentSpec{Image: "example.invalid/component:synthetic"}
	python := appsv1alpha1.PythonComponentSpec{ComponentSpec: component}
	metadata := func(name string) metav1.ObjectMeta { return metav1.ObjectMeta{Name: name, Namespace: namespace} }
	ingester := &appsv1alpha1.CPGIngester{ObjectMeta: metadata("ingester"), Spec: appsv1alpha1.CPGIngesterSpec{
		Ingestion:   appsv1alpha1.CPGIngestionComponentSpec{ComponentSpec: component},
		LLMAnalysis: appsv1alpha1.CPGLLMAnalysisComponentSpec{PythonComponentSpec: python},
		Assembly:    python, Delivery: python, BFF: python, UI: component,
	}}
	writer := &appsv1alpha1.CarePlanWriter{ObjectMeta: metadata("writer"), Spec: appsv1alpha1.CarePlanWriterSpec{
		PatientData: python, LLMReasoning: appsv1alpha1.CarePlanLLMReasoningComponentSpec{PythonComponentSpec: python},
		DecisionEngine: python, FHIRGeneration: python, FHIRServer: python, BFF: python, UI: component, MCP: python,
		DecisionService: appsv1alpha1.DecisionServiceComponentSpec{ComponentSpec: component},
	}}
	return ingester, writer
}

var _ = Describe("Pipeline exposure without OpenShift APIs", func() {
	It("starts all controllers and reconciles both pipelines without a Route CRD", func() {
		const namespace = "route-free-manager-test"
		testScheme := runtime.NewScheme()
		Expect(clientgoscheme.AddToScheme(testScheme)).To(Succeed())
		Expect(appsv1alpha1.AddToScheme(testScheme)).To(Succeed())
		apiClient, err := client.New(cfg, client.Options{Scheme: testScheme})
		Expect(err).NotTo(HaveOccurred())
		Expect(apiClient.Create(ctx, &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: namespace}})).To(Succeed())
		DeferCleanup(func() {
			Expect(apiClient.Delete(ctx, &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: namespace}})).To(Succeed())
		})
		manager, err := ctrl.NewManager(cfg, ctrl.Options{
			// A separate envtest test also starts managers with these controller names.
			Controller: config.Controller{SkipNameValidation: ptrTo(true)},
			Scheme:     testScheme, Metrics: metricsserver.Options{BindAddress: "0"}, HealthProbeBindAddress: "0",
			Cache: cache.Options{DefaultNamespaces: map[string]cache.Config{namespace: {}}},
		})
		Expect(err).NotTo(HaveOccurred())
		_, err = manager.GetRESTMapper().RESTMapping(routeGVK.GroupKind(), routeGVK.Version)
		Expect(meta.IsNoMatchError(err)).To(BeTrue(), "this test must never install a stub Route API")
		ingesterController := &CPGIngesterReconciler{Client: manager.GetClient(), Scheme: testScheme}
		writerController := &CarePlanWriterReconciler{Client: manager.GetClient(), Scheme: testScheme}
		Expect(ingesterController.SetupWithManager(manager)).To(Succeed())
		Expect(writerController.SetupWithManager(manager)).To(Succeed())
		Expect((&SandboxRequestReconciler{Client: manager.GetClient(), Scheme: testScheme,
			ClientFactory: exposureTestOpenShellFactory{}}).SetupWithManager(manager)).To(Succeed())
		Expect(ingesterController.exposureOptions.RoutesAvailable).To(BeFalse())
		Expect(writerController.exposureOptions.RoutesAvailable).To(BeFalse())
		Expect(ingesterController.exposureOptions.CertificatesAvailable).To(BeFalse(), "cert-manager must remain optional")
		Expect(writerController.exposureOptions.CertificatesAvailable).To(BeFalse())
		managerCtx, stop := context.WithCancel(ctx)
		done := make(chan error, 1)
		go func() { done <- manager.Start(managerCtx) }()
		DeferCleanup(func() {
			stop()
			Eventually(done, 15*time.Second).Should(Receive(Succeed()))
		})

		ingester, writer := exposureTestPipelines(namespace)
		Expect(apiClient.Create(ctx, ingester)).To(Succeed())
		Expect(apiClient.Create(ctx, writer)).To(Succeed())
		owners := []client.Object{ingester, writer}
		for _, owner := range owners {
			Eventually(func(g Gomega) {
				g.Expect(apiClient.Get(ctx, client.ObjectKeyFromObject(owner), owner)).To(Succeed())
				condition := meta.FindStatusCondition(*pipelineConditions(owner), "Exposed")
				g.Expect(condition).NotTo(BeNil())
				g.Expect(condition.Reason).To(Equal("InvalidExposure"))
			}, 15*time.Second).Should(Succeed())
		}
		// Fail before credentials, workflow or application workload creation.
		var workflows corev1.ConfigMapList
		Expect(apiClient.List(ctx, &workflows, client.InNamespace(namespace))).To(Succeed())
		Expect(workflows.Items).To(BeEmpty())
		var deployments appsv1.DeploymentList
		Expect(apiClient.List(ctx, &deployments, client.InNamespace(namespace))).To(Succeed())
		Expect(deployments.Items).To(BeEmpty())

		for _, owner := range owners {
			invalid := owner.DeepCopyObject().(client.Object)
			switch pipeline := invalid.(type) {
			case *appsv1alpha1.CPGIngester:
				pipeline.Spec.Exposure = &appsv1alpha1.UIExposureSpec{Mode: exposureIngress}
			case *appsv1alpha1.CarePlanWriter:
				pipeline.Spec.Exposure = &appsv1alpha1.UIExposureSpec{Mode: exposureIngress}
			}
			Expect(apierrors.IsInvalid(apiClient.Update(ctx, invalid))).To(BeTrue(), "CRD must reject explicit Ingress without host/TLS")
			exposure := ingressExposure()
			exposure.Mode = exposureAuto
			exposure.Host = owner.GetName() + ".example.test"
			switch pipeline := owner.(type) {
			case *appsv1alpha1.CPGIngester:
				pipeline.Spec.Exposure = exposure
			case *appsv1alpha1.CarePlanWriter:
				pipeline.Spec.Exposure = exposure
			}
			Expect(apiClient.Update(ctx, owner)).To(Succeed())
		}

		for _, owner := range owners {
			Eventually(func(g Gomega) {
				workflow := sonataFlowObject()
				g.Expect(apiClient.Get(ctx, client.ObjectKey{Namespace: namespace, Name: workflowResourceName(owner)}, workflow)).To(Succeed())
				// Simulate only SonataFlow's control-plane readiness; no runtime or
				// image compatibility is implied by this exposure-focused test.
				workflow.Object["status"] = map[string]any{"observedGeneration": workflow.GetGeneration(),
					"conditions": []any{map[string]any{"type": "Running", "status": "True"}}}
				g.Expect(apiClient.Status().Update(ctx, workflow)).To(Succeed())
				var ingress networkingv1.Ingress
				g.Expect(apiClient.Get(ctx, client.ObjectKey{Namespace: namespace, Name: dependencyResourceName(owner.GetName(), "ui")}, &ingress)).To(Succeed())
				g.Expect(metav1.IsControlledBy(&ingress, owner)).To(BeTrue())
				g.Expect(ingress.Spec.Rules[0].Host).To(Equal(owner.GetName() + ".example.test"))
			}, 20*time.Second).Should(Succeed())
			Eventually(func(g Gomega) {
				g.Expect(apiClient.Get(ctx, client.ObjectKeyFromObject(owner), owner)).To(Succeed())
				var endpoints map[string]string
				switch pipeline := owner.(type) {
				case *appsv1alpha1.CPGIngester:
					endpoints = pipeline.Status.Endpoints
				case *appsv1alpha1.CarePlanWriter:
					endpoints = pipeline.Status.Endpoints
				}
				g.Expect(endpoints).To(HaveKeyWithValue("ui", "https://"+owner.GetName()+".example.test"))
				var bff appsv1.Deployment
				g.Expect(apiClient.Get(ctx, client.ObjectKey{Namespace: namespace, Name: dependencyResourceName(owner.GetName(), "bff")}, &bff)).To(Succeed())
				key := exposureTestIngesterOrigin
				if _, ok := owner.(*appsv1alpha1.CarePlanWriter); ok {
					key = exposureTestWriterOrigin
				}
				g.Expect(bff.Spec.Template.Spec.Containers[0].Env).To(ContainElement(corev1.EnvVar{Name: key, Value: "https://" + owner.GetName() + ".example.test"}))
			}, 15*time.Second).Should(Succeed())

			// Changing exposure must not leave the BFF pinned to its previous
			// CSRF/SMART origin while status advertises the new endpoint.
			Eventually(func(g Gomega) {
				g.Expect(apiClient.Get(ctx, client.ObjectKeyFromObject(owner), owner)).To(Succeed())
				before := owner.DeepCopyObject().(client.Object)
				switch pipeline := owner.(type) {
				case *appsv1alpha1.CPGIngester:
					pipeline.Spec.Exposure.Host = "updated-" + owner.GetName() + ".example.test"
				case *appsv1alpha1.CarePlanWriter:
					pipeline.Spec.Exposure.Host = "updated-" + owner.GetName() + ".example.test"
				}
				g.Expect(apiClient.Patch(ctx, owner, client.MergeFrom(before))).To(Succeed())
			}, 15*time.Second).Should(Succeed())
			Eventually(func(g Gomega) {
				var bff appsv1.Deployment
				g.Expect(apiClient.Get(ctx, client.ObjectKey{Namespace: namespace, Name: dependencyResourceName(owner.GetName(), "bff")}, &bff)).To(Succeed())
				key := exposureTestIngesterOrigin
				if _, ok := owner.(*appsv1alpha1.CarePlanWriter); ok {
					key = exposureTestWriterOrigin
				}
				g.Expect(bff.Spec.Template.Spec.Containers[0].Env).To(ContainElement(corev1.EnvVar{Name: key, Value: "https://updated-" + owner.GetName() + ".example.test"}))
			}, 15*time.Second).Should(Succeed())
		}
	})
})
