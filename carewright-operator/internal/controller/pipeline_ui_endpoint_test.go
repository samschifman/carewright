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
	"strings"
	"testing"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	appsv1 "k8s.io/api/apps/v1"
	networkingv1 "k8s.io/api/networking/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"
)

func ingressExposure() *appsv1alpha1.UIExposureSpec {
	return &appsv1alpha1.UIExposureSpec{Mode: exposureIngress, Host: "ui.example.test", IngressClassName: "local", TLSSecretName: "ui-tls"}
}

func TestResolveUIExposure(t *testing.T) {
	for _, tc := range []struct {
		name, mode, failure string
		spec                *appsv1alpha1.UIExposureSpec
		routes              bool
	}{
		{name: "omitted preserves OpenShift", routes: true, mode: exposureRoute},
		{name: "omitted on Kubernetes requires configuration", failure: "requires spec.exposure.host"},
		{name: "auto chooses Ingress", mode: exposureIngress, spec: &appsv1alpha1.UIExposureSpec{Host: "ui.example.test", TLSSecretName: "ui-tls"}},
		{name: "explicit Ingress on OpenShift", routes: true, mode: exposureIngress, spec: ingressExposure()},
		{name: "Route without its API fails", spec: &appsv1alpha1.UIExposureSpec{Mode: exposureRoute}, failure: "requires the Route API"},
		{name: "unknown mode fails", spec: &appsv1alpha1.UIExposureSpec{Mode: "nodeport"}, failure: "must be auto, route, or ingress"},
		{name: "Ingress without TLS fails", spec: &appsv1alpha1.UIExposureSpec{Mode: exposureIngress, Host: "ui.example.test"}, failure: "requires spec.exposure.host"},
		{name: "Ingress without host fails", spec: &appsv1alpha1.UIExposureSpec{Mode: exposureIngress, TLSSecretName: "ui-tls"}, failure: "requires spec.exposure.host"},
		{name: "auto Route does not ignore Ingress config", routes: true, spec: &appsv1alpha1.UIExposureSpec{TLSSecretName: "ui-tls"}, failure: "require spec.exposure.mode=ingress"},
		{name: "invalid TLS Secret name", spec: &appsv1alpha1.UIExposureSpec{Mode: exposureIngress, Host: "ui.test", TLSSecretName: "../secret"}, failure: "valid Secret name"},
		{name: "invalid IngressClass name", spec: &appsv1alpha1.UIExposureSpec{Mode: exposureIngress, Host: "ui.test", TLSSecretName: "tls", IngressClassName: "../class"}, failure: "valid IngressClass name"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			got, err := resolveUIExposure(&appsv1alpha1.CPGIngester{}, tc.spec, tc.routes)
			if tc.failure != "" {
				if err == nil || !strings.Contains(err.Error(), tc.failure) {
					t.Fatalf("got %+v, %v; want %s", got, err, tc.failure)
				}
				return
			}
			if err != nil || got.Mode != tc.mode {
				t.Fatalf("got %+v, %v; want mode %s", got, err, tc.mode)
			}
		})
	}
	for _, host := range []string{"https://ui.test", "ui.test:8443", "ui.test/path", "*.test", "127.0.0.1", "UPPER.test"} {
		t.Run(host, func(t *testing.T) {
			spec := ingressExposure()
			spec.Host = host
			if _, err := resolveUIExposure(&appsv1alpha1.CPGIngester{}, spec, false); err == nil {
				t.Fatal("accepted invalid hostname")
			}
		})
	}
}

type failingRouteMapper struct{ meta.RESTMapper }

func (failingRouteMapper) RESTMapping(schema.GroupKind, ...string) (*meta.RESTMapping, error) {
	return nil, apierrors.NewForbidden(schema.GroupResource{Group: routeGVK.Group, Resource: "routes"}, "", fmt.Errorf("synthetic forbidden discovery"))
}

func TestRouteAPIDiscovery(t *testing.T) {
	mapper := meta.NewDefaultRESTMapper([]schema.GroupVersion{routeGVK.GroupVersion()})
	if got, err := hasRouteAPI(mapper); err != nil || got {
		t.Fatalf("missing API: got %v, %v", got, err)
	}
	mapper.Add(routeGVK, meta.RESTScopeNamespace)
	if got, err := hasRouteAPI(mapper); err != nil || !got {
		t.Fatalf("present API: got %v, %v", got, err)
	}
	if got, err := hasRouteAPI(failingRouteMapper{}); err == nil || got {
		t.Fatalf("discovery error must not fall back: got %v, %v", got, err)
	}
}

type routeRejectingClient struct {
	client.Client
	t *testing.T
}

func (c routeRejectingClient) Get(ctx context.Context, key client.ObjectKey, obj client.Object, opts ...client.GetOption) error {
	if obj.GetObjectKind().GroupVersionKind().Group == routeGVK.Group {
		c.t.Fatal("Kubernetes exposure attempted a Route API read")
	}
	return c.Client.Get(ctx, key, obj, opts...)
}

func TestIngressExposureWithoutRouteAPI(t *testing.T) {
	ctx := context.Background()
	scheme := securityTestScheme(t)
	for _, owner := range []client.Object{
		&appsv1alpha1.CPGIngester{ObjectMeta: metav1.ObjectMeta{Name: "ingester", Namespace: "test", UID: "ingester-uid"}},
		&appsv1alpha1.CarePlanWriter{ObjectMeta: metav1.ObjectMeta{Name: "writer", Namespace: "test", UID: "writer-uid"}},
	} {
		t.Run(owner.GetName(), func(t *testing.T) {
			c := routeRejectingClient{Client: fake.NewClientBuilder().WithScheme(scheme).WithStatusSubresource(&appsv1.Deployment{}).WithObjects(owner).Build(), t: t}
			spec := *ingressExposure()
			spec.Annotations = map[string]string{"example.test/redirect": "true"}
			component := appsv1alpha1.ComponentSpec{Image: "example.invalid/ui:synthetic"}
			got, err := reconcileUIExposure(ctx, c, scheme, owner, component, spec, uiExposureOptions{})
			if err != nil || got.URL != "https://ui.example.test" || got.Ready {
				t.Fatalf("unexpected initial exposure: %+v %v", got, err)
			}
			key := client.ObjectKey{Namespace: owner.GetNamespace(), Name: dependencyResourceName(owner.GetName(), "ui")}
			var ingress networkingv1.Ingress
			if err := c.Get(ctx, key, &ingress); err != nil {
				t.Fatal(err)
			}
			if !metav1.IsControlledBy(&ingress, owner) || ingress.Spec.IngressClassName == nil || *ingress.Spec.IngressClassName != "local" ||
				ingress.Spec.TLS[0].SecretName != "ui-tls" || ingress.Spec.TLS[0].Hosts[0] != spec.Host ||
				ingress.Spec.Rules[0].Host != spec.Host || ingress.Spec.Rules[0].HTTP.Paths[0].Backend.Service.Name != key.Name ||
				ingress.Annotations["example.test/redirect"] != "true" {
				t.Fatalf("incorrect Ingress: %+v", ingress)
			}
			uid, version := ingress.UID, ingress.ResourceVersion
			var deployment appsv1.Deployment
			if err := c.Get(ctx, key, &deployment); err != nil {
				t.Fatal(err)
			}
			deployment.Status.ObservedGeneration = deployment.Generation
			deployment.Status.AvailableReplicas = 1
			if err := c.Status().Update(ctx, &deployment); err != nil {
				t.Fatal(err)
			}
			got, err = reconcileUIExposure(ctx, c, scheme, owner, component, spec, uiExposureOptions{})
			if err != nil || !got.Ready || got.URL != "https://ui.example.test" {
				t.Fatalf("configured hostname must not wait for LB status: %+v %v", got, err)
			}
			if err := c.Get(ctx, key, &ingress); err != nil {
				t.Fatal(err)
			}
			if ingress.UID != uid || ingress.ResourceVersion != version {
				t.Fatal("unchanged reconciliation rewrote the Ingress")
			}
			spec.Host = "updated.example.test"
			spec.TLSSecretName = "updated-tls"
			spec.IngressClassName = ""
			spec.Annotations = nil
			if _, err := reconcileUIExposure(ctx, c, scheme, owner, component, spec, uiExposureOptions{}); err != nil {
				t.Fatal(err)
			}
			if err := c.Get(ctx, key, &ingress); err != nil {
				t.Fatal(err)
			}
			if ingress.Spec.Rules[0].Host != spec.Host || ingress.Spec.IngressClassName != nil || len(ingress.Annotations) != 0 || ingress.Spec.TLS[0].SecretName != spec.TLSSecretName {
				t.Fatal("Ingress did not track changed configuration")
			}
		})
	}
}

func TestExposureOwnershipAndModeSwitching(t *testing.T) {
	ctx := context.Background()
	scheme := securityTestScheme(t)
	owner := &appsv1alpha1.CPGIngester{ObjectMeta: metav1.ObjectMeta{Name: "ingester", Namespace: "test", UID: types.UID("owner")}}
	for _, foreign := range []bool{false, true} {
		t.Run(fmt.Sprintf("foreign=%t", foreign), func(t *testing.T) {
			route := routeObject()
			route.SetName("ingester-ui")
			route.SetNamespace("test")
			route.SetUID("route-uid")
			if !foreign {
				if err := controllerutil.SetControllerReference(owner, route, scheme); err != nil {
					t.Fatal(err)
				}
			}
			c := fake.NewClientBuilder().WithScheme(scheme).WithObjects(owner, route).Build()
			if _, err := reconcileUIEndpoint(ctx, c, scheme, owner, *ingressExposure(), true); err != nil {
				t.Fatal(err)
			}
			err := c.Get(ctx, client.ObjectKeyFromObject(route), route)
			if foreign && err != nil {
				t.Fatal("deleted a foreign Route")
			}
			if !foreign && !apierrors.IsNotFound(err) {
				t.Fatal("obsolete controlled Route was not removed")
			}
			if foreign {
				return
			}
			if _, err := reconcileUIEndpoint(ctx, c, scheme, owner, appsv1alpha1.UIExposureSpec{Mode: exposureRoute}, true); err != nil {
				t.Fatal(err)
			}
			if err := c.Get(ctx, client.ObjectKeyFromObject(route), &networkingv1.Ingress{}); !apierrors.IsNotFound(err) {
				t.Fatal("obsolete controlled Ingress was not removed")
			}
		})
	}
	for _, routeMode := range []bool{false, true} {
		var foreign client.Object = &networkingv1.Ingress{ObjectMeta: metav1.ObjectMeta{Name: "ingester-ui", Namespace: "test"}}
		spec := *ingressExposure()
		if routeMode {
			foreign = routeObject()
			foreign.SetName("ingester-ui")
			foreign.SetNamespace("test")
			spec = appsv1alpha1.UIExposureSpec{Mode: exposureRoute}
		}
		c := fake.NewClientBuilder().WithScheme(scheme).WithObjects(owner, foreign).Build()
		if _, err := reconcileUIEndpoint(ctx, c, scheme, owner, spec, routeMode); err == nil || !strings.Contains(err.Error(), "not managed by CareWright") {
			t.Fatalf("foreign endpoint was adopted: %v", err)
		}
	}
}

func TestUIExposureConditions(t *testing.T) {
	for _, tc := range []struct {
		name, mode, url, reason string
		ready                   bool
	}{
		{name: "Route pending", mode: exposureRoute, reason: "RoutePending"},
		{name: "Route ready", mode: exposureRoute, url: "https://ui.test", ready: true, reason: "RouteReady"},
		{name: "Ingress progressing", mode: exposureIngress, url: "https://ui.test", reason: "IngressProgressing"},
		{name: "Ingress configured", mode: exposureIngress, url: "https://ui.test", ready: true, reason: "IngressConfigured"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var conditions []metav1.Condition
			setUIExposureCondition(&conditions, 4, uiExposureSummary{Mode: tc.mode, Created: true, Ready: tc.ready, URL: tc.url})
			got := meta.FindStatusCondition(conditions, "Exposed")
			if got == nil || got.Reason != tc.reason || got.ObservedGeneration != 4 || (got.Status == metav1.ConditionTrue) != tc.ready {
				t.Fatalf("incorrect condition: %+v", got)
			}
		})
	}
}

func TestRouteHostUpdatesDoNotPublishStaleOrigin(t *testing.T) {
	ctx := context.Background()
	scheme := securityTestScheme(t)
	owner := &appsv1alpha1.CPGIngester{ObjectMeta: metav1.ObjectMeta{Name: "ingester", Namespace: "test", UID: "owner"}}
	route := routeObject()
	route.SetName("ingester-ui")
	route.SetNamespace("test")
	route.Object["spec"] = map[string]any{"host": "allocated.example.test"}
	route.Object["status"] = map[string]any{"ingress": []any{map[string]any{"host": "allocated.example.test"}}}
	if err := controllerutil.SetControllerReference(owner, route, scheme); err != nil {
		t.Fatal(err)
	}
	c := fake.NewClientBuilder().WithScheme(scheme).WithObjects(owner, route).Build()
	url, err := reconcileUIEndpoint(ctx, c, scheme, owner, appsv1alpha1.UIExposureSpec{Mode: exposureRoute}, true)
	if err != nil || url != "https://allocated.example.test" {
		t.Fatalf("allocated host not preserved: %s %v", url, err)
	}
	if err := c.Get(ctx, client.ObjectKeyFromObject(route), route); err != nil {
		t.Fatal(err)
	}
	if route.Object["spec"].(map[string]any)["host"] != "allocated.example.test" {
		t.Fatal("erased router-assigned host")
	}
	url, err = reconcileUIEndpoint(ctx, c, scheme, owner, appsv1alpha1.UIExposureSpec{Mode: exposureRoute, Host: "updated.example.test"}, true)
	if err != nil || url != "" {
		t.Fatalf("published stale Route status for changed host: %s %v", url, err)
	}
}
