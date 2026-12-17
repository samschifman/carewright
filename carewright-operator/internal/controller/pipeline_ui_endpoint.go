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
	"encoding/json"
	"fmt"
	"maps"
	"slices"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	networkingv1 "k8s.io/api/networking/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"
)

const (
	exposureAuto    = "auto"
	exposureRoute   = "route"
	exposureIngress = "ingress"

	uiAnnotationKeysAnnotation = "apps.carewright.io/exposure-annotation-keys"
)

// hasRouteAPI treats only a missing API as absence. Discovery/authentication
// errors must not silently select a different public endpoint implementation.
func hasRouteAPI(mapper meta.RESTMapper) (bool, error) {
	return hasExposureAPI(mapper, routeGVK)
}

func hasExposureAPI(mapper meta.RESTMapper, gvk schema.GroupVersionKind) (bool, error) {
	_, err := mapper.RESTMapping(gvk.GroupKind(), gvk.Version)
	if meta.IsNoMatchError(err) {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("discover %s API: %w", gvk.Kind, err)
	}
	return true, nil
}

func resolveUIExposure(owner client.Object, spec *appsv1alpha1.UIExposureSpec, routesAvailable bool) (appsv1alpha1.UIExposureSpec, error) {
	resolved := appsv1alpha1.UIExposureSpec{}
	if spec != nil {
		resolved = *spec.DeepCopy()
	}
	if resolved.Mode == "" || resolved.Mode == exposureAuto {
		resolved.Mode = exposureIngress
		if routesAvailable {
			resolved.Mode = exposureRoute
		}
	}
	switch resolved.Mode {
	case exposureRoute:
		if !routesAvailable {
			return resolved, fmt.Errorf("spec.exposure.mode=route requires the Route API; configure ingress exposure on this cluster")
		}
		if resolved.IngressClassName != "" || resolved.TLSSecretName != "" || resolved.BaseDomain != "" || resolved.Certificate != nil {
			return resolved, fmt.Errorf("baseDomain, ingressClassName, tlsSecretName and certificate require spec.exposure.mode=ingress")
		}
	case exposureIngress:
		if err := resolveIngressConfiguration(owner, &resolved); err != nil {
			return resolved, err
		}
	default:
		return resolved, fmt.Errorf("spec.exposure.mode must be auto, route, or ingress")
	}
	if _, reserved := resolved.Annotations[uiAnnotationKeysAnnotation]; reserved {
		return resolved, fmt.Errorf("spec.exposure.annotations key %q is reserved for the operator", uiAnnotationKeysAnnotation)
	}
	if resolved.Host != "" && !validUIHostname(resolved.Host) {
		return resolved, fmt.Errorf("spec.exposure.host must be a concrete DNS hostname without a scheme, port or path")
	}
	return resolved, nil
}

func reconcileUIEndpoint(ctx context.Context, c client.Client, scheme *runtime.Scheme, owner client.Object, exposure appsv1alpha1.UIExposureSpec, routesAvailable bool) (string, error) {
	name := dependencyResourceName(owner.GetName(), "ui")
	if exposure.Mode == exposureRoute {
		return reconcileUIRoute(ctx, c, scheme, owner, exposure, name)
	}
	ingress := &networkingv1.Ingress{ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: owner.GetNamespace()}}
	_, err := controllerutil.CreateOrUpdate(ctx, c, ingress, func() error {
		if ingress.ResourceVersion != "" && !metav1.IsControlledBy(ingress, owner) {
			return fmt.Errorf("ingress %s/%s already exists and is not managed by CareWright", ingress.Namespace, ingress.Name)
		}
		setPipelineResourceLabels(ingress, owner, "ui")
		if err := reconcileUIEndpointAnnotations(ingress, exposure.Annotations); err != nil {
			return err
		}
		ingress.Spec = networkingv1.IngressSpec{
			TLS: []networkingv1.IngressTLS{{Hosts: []string{exposure.Host}, SecretName: exposure.TLSSecretName}},
			Rules: []networkingv1.IngressRule{{Host: exposure.Host, IngressRuleValue: networkingv1.IngressRuleValue{
				HTTP: &networkingv1.HTTPIngressRuleValue{Paths: []networkingv1.HTTPIngressPath{{
					Path: "/", PathType: ptrTo(networkingv1.PathTypePrefix),
					Backend: networkingv1.IngressBackend{Service: &networkingv1.IngressServiceBackend{Name: name, Port: networkingv1.ServiceBackendPort{Name: "http"}}},
				}}},
			}}},
		}
		if exposure.IngressClassName != "" {
			ingress.Spec.IngressClassName = ptrTo(exposure.IngressClassName)
		}
		return controllerutil.SetControllerReference(owner, ingress, scheme)
	})
	if err != nil {
		return "", fmt.Errorf("reconcile UI Ingress: %w", err)
	}
	// Never even GET Route on a server that does not serve its API.
	if routesAvailable {
		route := routeObject()
		route.SetName(name)
		route.SetNamespace(owner.GetNamespace())
		if err := deleteObsoleteUIEndpoint(ctx, c, owner, route); err != nil {
			return "", err
		}
	}
	// A configured DNS hostname is authoritative, including on local controllers
	// that never populate status.loadBalancer. This is configuration, not a probe.
	return "https://" + exposure.Host, nil
}

func reconcileUIRoute(ctx context.Context, c client.Client, scheme *runtime.Scheme, owner client.Object, exposure appsv1alpha1.UIExposureSpec, name string) (string, error) {
	route := routeObject()
	route.SetName(name)
	route.SetNamespace(owner.GetNamespace())
	_, err := controllerutil.CreateOrUpdate(ctx, c, route, func() error {
		if route.GetResourceVersion() != "" && !metav1.IsControlledBy(route, owner) {
			return fmt.Errorf("route %s/%s already exists and is not managed by CareWright", route.GetNamespace(), route.GetName())
		}
		setPipelineResourceLabels(route, owner, "ui")
		if err := reconcileUIEndpointAnnotations(route, exposure.Annotations); err != nil {
			return err
		}
		host := exposure.Host
		if host == "" {
			// OpenShift may populate spec.host on admission. Preserve that
			// allocation when the user has not requested a particular host.
			host, _, _ = unstructured.NestedString(route.Object, "spec", "host")
		}
		route.Object["spec"] = map[string]any{
			"to":             map[string]any{"kind": "Service", "name": name, "weight": int64(100)},
			"port":           map[string]any{"targetPort": "http"},
			"tls":            map[string]any{"termination": "edge", "insecureEdgeTerminationPolicy": "Redirect"},
			"wildcardPolicy": "None",
		}
		if host != "" {
			route.Object["spec"].(map[string]any)["host"] = host
		}
		return controllerutil.SetControllerReference(owner, route, scheme)
	})
	if err != nil {
		return "", fmt.Errorf("reconcile UI Route: %w", err)
	}
	ingress := &networkingv1.Ingress{ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: owner.GetNamespace()}}
	if err := deleteObsoleteUIEndpoint(ctx, c, owner, ingress); err != nil {
		return "", err
	}
	return routeURL(route), nil
}

// reconcileUIEndpointAnnotations owns only the keys supplied through exposure.
// Track names (never values) so removed spec keys can be pruned without erasing
// router/controller annotations. Untracked keys on older endpoints are preserved.
func reconcileUIEndpointAnnotations(endpoint client.Object, desired map[string]string) error {
	if _, reserved := desired[uiAnnotationKeysAnnotation]; reserved {
		return fmt.Errorf("spec.exposure.annotations key %q is reserved for the operator", uiAnnotationKeysAnnotation)
	}
	existing := endpoint.GetAnnotations()
	var previous []string
	if raw, tracked := existing[uiAnnotationKeysAnnotation]; tracked {
		if err := json.Unmarshal([]byte(raw), &previous); err != nil || previous == nil {
			return fmt.Errorf("UI endpoint annotation %q must contain a JSON array of managed keys; repair it before retrying", uiAnnotationKeysAnnotation)
		}
	}
	annotations := maps.Clone(existing)
	if annotations == nil {
		annotations = map[string]string{}
	}
	for _, key := range previous {
		delete(annotations, key)
	}
	keys := make([]string, 0, len(desired))
	for key, value := range desired {
		annotations[key] = value
		keys = append(keys, key)
	}
	if len(keys) == 0 {
		delete(annotations, uiAnnotationKeysAnnotation)
	} else {
		slices.Sort(keys)
		encoded, err := json.Marshal(keys)
		if err != nil {
			return fmt.Errorf("encode managed UI annotation keys: %w", err)
		}
		annotations[uiAnnotationKeysAnnotation] = string(encoded)
	}
	if len(annotations) == 0 {
		annotations = nil
	}
	endpoint.SetAnnotations(annotations)
	return nil
}

func deleteObsoleteUIEndpoint(ctx context.Context, c client.Client, owner client.Object, endpoint client.Object) error {
	if err := c.Get(ctx, client.ObjectKeyFromObject(endpoint), endpoint); err != nil {
		return client.IgnoreNotFound(err)
	}
	if !metav1.IsControlledBy(endpoint, owner) {
		return nil
	}
	uid := endpoint.GetUID()
	if err := c.Delete(ctx, endpoint, client.Preconditions{UID: &uid}); err != nil && !apierrors.IsNotFound(err) {
		return fmt.Errorf("delete obsolete UI endpoint: %w", err)
	}
	return nil
}

func reportUIExposureFailure(ctx context.Context, c client.Client, owner client.Object, cause error) error {
	before := owner.DeepCopyObject().(client.Object)
	if spec := pipelineUIExposure(owner); spec != nil && spec.Certificate != nil {
		meta.SetStatusCondition(pipelineConditions(owner), metav1.Condition{
			Type: uiTLSReadyCondition, Status: metav1.ConditionFalse, ObservedGeneration: owner.GetGeneration(),
			Reason: "CertificateUnavailable", Message: "Managed UI TLS configuration or certificate resources are unavailable",
		})
	}
	for _, kind := range []string{"Exposed", readyCondition} {
		meta.SetStatusCondition(pipelineConditions(owner), metav1.Condition{
			Type: kind, Status: metav1.ConditionFalse, ObservedGeneration: owner.GetGeneration(),
			Reason: "InvalidExposure", Message: cause.Error(),
		})
	}
	if err := c.Status().Patch(ctx, owner, client.MergeFrom(before)); err != nil {
		return err
	}
	return cause
}
