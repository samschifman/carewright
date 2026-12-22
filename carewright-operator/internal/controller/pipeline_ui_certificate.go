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
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"net"
	"strings"
	"time"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/util/validation"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"
)

var certificateGVK = schema.GroupVersionKind{Group: "cert-manager.io", Version: "v1", Kind: "Certificate"}

const (
	uiIssuerKind             = "Issuer"
	uiClusterIssuerKind      = "ClusterIssuer"
	uiTLSReadyCondition      = "TLSReady"
	uiCertificateLabel       = "apps.carewright.io/ui-certificate"
	certificatePendingReason = "CertificatePending"
	tlsSecretPendingReason   = "TLSSecretPending"
)

type uiExposureOptions struct {
	RoutesAvailable       bool
	CertificatesAvailable bool
	// Use the uncached API reader for Secret collision checks and TLS readiness.
	SecretReader client.Reader
}

type uiTLSState struct {
	Managed bool
	Ready   bool
	Reason  string
}

func resolveIngressConfiguration(owner client.Object, spec *appsv1alpha1.UIExposureSpec) error {
	if spec.BaseDomain != "" && !validUIHostname(spec.BaseDomain) {
		return fmt.Errorf("spec.exposure.baseDomain must be a concrete DNS domain")
	}
	if spec.Host == "" && spec.BaseDomain != "" {
		host, err := generatedUIHostname(owner, spec.BaseDomain)
		if err != nil {
			return err
		}
		spec.Host = host
	}
	if spec.Host == "" {
		return fmt.Errorf("HTTPS Ingress requires spec.exposure.host or spec.exposure.baseDomain")
	}
	if spec.Certificate != nil {
		if spec.TLSSecretName != "" {
			return fmt.Errorf("spec.exposure.tlsSecretName and certificate are mutually exclusive")
		}
		issuer := &spec.Certificate.IssuerRef
		if issuer.Name == "" || len(validation.IsDNS1123Subdomain(issuer.Name)) != 0 {
			return fmt.Errorf("spec.exposure.certificate.issuerRef.name must be a valid Issuer name")
		}
		if issuer.Kind == "" {
			issuer.Kind = uiIssuerKind
		}
		if issuer.Kind != uiIssuerKind && issuer.Kind != uiClusterIssuerKind {
			return fmt.Errorf("spec.exposure.certificate.issuerRef.kind must be Issuer or ClusterIssuer")
		}
		spec.TLSSecretName = uiCertificateName(owner)
	}
	if spec.TLSSecretName == "" {
		return fmt.Errorf("HTTPS Ingress requires spec.exposure.host and spec.exposure.tlsSecretName, or generated host/certificate configuration")
	}
	if len(validation.IsDNS1123Subdomain(spec.TLSSecretName)) != 0 {
		return fmt.Errorf("spec.exposure.tlsSecretName must be a valid Secret name")
	}
	if spec.IngressClassName != "" && len(validation.IsDNS1123Subdomain(spec.IngressClassName)) != 0 {
		return fmt.Errorf("spec.exposure.ingressClassName must be a valid IngressClass name")
	}
	return nil
}

func validUIHostname(host string) bool {
	if host == "" || len(validation.IsDNS1123Subdomain(host)) != 0 || net.ParseIP(host) != nil {
		return false
	}
	for _, label := range strings.Split(host, ".") {
		if len(validation.IsDNS1123Label(label)) != 0 {
			return false
		}
	}
	return true
}

func generatedUIHostname(owner client.Object, domain string) (string, error) {
	kind := "ingester"
	if _, writer := owner.(*appsv1alpha1.CarePlanWriter); writer {
		kind = "writer"
	}
	identity := kind + "/" + owner.GetNamespace() + "/" + owner.GetName()
	hash := shortHash(identity)
	budget := min(63, 253-len(domain)-1)
	if budget < len(hash)+2 {
		return "", fmt.Errorf("spec.exposure.baseDomain is too long for a generated hostname; supply a shorter domain or explicit host")
	}
	prefix := strings.ReplaceAll(owner.GetName()+"-"+owner.GetNamespace(), ".", "-")
	prefix = strings.Trim(prefix[:min(len(prefix), budget-len(hash)-1)], "-")
	if prefix == "" {
		prefix = "u"
	}
	return prefix + "-" + hash + "." + domain, nil
}

func uiCertificateName(owner client.Object) string {
	return dependencyResourceName(owner.GetName(), "ui-tls")
}

func pipelineUIExposure(owner client.Object) *appsv1alpha1.UIExposureSpec {
	switch p := owner.(type) {
	case *appsv1alpha1.CPGIngester:
		return p.Spec.Exposure
	case *appsv1alpha1.CarePlanWriter:
		return p.Spec.Exposure
	}
	return nil
}

func certificateObject() *unstructured.Unstructured {
	object := &unstructured.Unstructured{}
	object.SetGroupVersionKind(certificateGVK)
	return object
}

// reconcileUICertificate delegates private-key creation and renewal to cert-manager.
// It never writes or deletes a TLS Secret, nor creates an Issuer or trust root.
func reconcileUICertificate(ctx context.Context, c client.Client, scheme *runtime.Scheme, owner client.Object, spec appsv1alpha1.UIExposureSpec, options uiExposureOptions) (uiTLSState, error) {
	state := uiTLSState{Managed: spec.Certificate != nil, Ready: spec.Certificate == nil, Reason: certificatePendingReason}
	if !options.CertificatesAvailable {
		if state.Managed {
			return state, fmt.Errorf("managed UI TLS requires cert-manager.io/v1 Certificate")
		}
		return state, nil
	}
	certificate := certificateObject()
	certificate.SetName(uiCertificateName(owner))
	certificate.SetNamespace(owner.GetNamespace())
	err := c.Get(ctx, client.ObjectKeyFromObject(certificate), certificate)
	if err != nil && !apierrors.IsNotFound(err) {
		return state, fmt.Errorf("read UI Certificate: %w", err)
	}
	if spec.Certificate == nil {
		// Deleting a Certificate can garbage-collect its key on installations
		// enabling Secret owner refs. Require an explicit retention review.
		if err == nil && metav1.IsControlledBy(certificate, owner) {
			return state, fmt.Errorf("review/remove the existing managed UI Certificate separately before disabling certificate provisioning; its TLS Secret retention depends on cert-manager configuration")
		}
		return state, nil
	}
	certificateExists := err == nil
	if certificateExists && !metav1.IsControlledBy(certificate, owner) {
		return state, fmt.Errorf("UI Certificate %s/%s already exists and is not managed by this pipeline", owner.GetNamespace(), certificate.GetName())
	}
	reader := options.SecretReader
	if reader == nil {
		reader = c
	}
	var secret corev1.Secret
	err = reader.Get(ctx, client.ObjectKey{Namespace: owner.GetNamespace(), Name: spec.TLSSecretName}, &secret)
	if err != nil && !apierrors.IsNotFound(err) {
		return state, fmt.Errorf("read UI TLS Secret metadata")
	}
	secretExists := err == nil
	if secretExists && (!certificateExists || !isManagedUISecret(&secret, owner, certificate)) {
		return state, fmt.Errorf("UI TLS Secret %s/%s already exists and is not managed by this pipeline's Certificate; refusing issuance into it", secret.Namespace, secret.Name)
	}
	_, err = controllerutil.CreateOrUpdate(ctx, c, certificate, func() error {
		if certificate.GetResourceVersion() != "" && !metav1.IsControlledBy(certificate, owner) {
			return fmt.Errorf("refusing to adopt an unrelated UI Certificate")
		}
		setPipelineResourceLabels(certificate, owner, "ui-certificate")
		// Preserve webhook-defaulted/private-key settings to avoid a spec-write
		// loop on real cert-manager installations. Only these fields are ours.
		current, _, err := unstructured.NestedMap(certificate.Object, "spec")
		if err != nil {
			return fmt.Errorf("invalid existing UI Certificate spec")
		}
		if current == nil {
			current = map[string]any{}
		}
		managed := map[string]any{
			"secretName": spec.TLSSecretName,
			"dnsNames":   []any{spec.Host},
			"issuerRef":  map[string]any{"name": spec.Certificate.IssuerRef.Name, "kind": spec.Certificate.IssuerRef.Kind, "group": certificateGVK.Group},
			"secretTemplate": map[string]any{"labels": map[string]any{
				managedByLabel: managedByValue, pipelineLabel: string(owner.GetUID()), uiCertificateLabel: certificate.GetName(),
			}},
		}
		for key, value := range managed {
			current[key] = value
		}
		certificate.Object["spec"] = current
		return controllerutil.SetControllerReference(owner, certificate, scheme)
	})
	if err != nil {
		return state, fmt.Errorf("reconcile UI Certificate: %w", err)
	}
	if !uiCertificateReady(certificate) {
		return state, nil
	}
	if !secretExists || !validUITLSSecret(&secret, spec.Host) {
		state.Reason = tlsSecretPendingReason
		return state, nil
	}
	state.Ready = true
	state.Reason = "CertificateReady"
	return state, nil
}

func isManagedUISecret(secret *corev1.Secret, owner client.Object, certificate *unstructured.Unstructured) bool {
	labels := secret.GetLabels()
	if labels[managedByLabel] != managedByValue || labels[pipelineLabel] != string(owner.GetUID()) || labels[uiCertificateLabel] != certificate.GetName() {
		return false
	}
	for _, reference := range secret.OwnerReferences {
		if reference.UID != certificate.GetUID() {
			return false
		}
	}
	return true
}

func uiCertificateReady(certificate *unstructured.Unstructured) bool {
	conditions, _, _ := unstructured.NestedSlice(certificate.Object, "status", "conditions")
	for _, item := range conditions {
		condition, ok := item.(map[string]any)
		if !ok {
			continue
		}
		generation, _, _ := unstructured.NestedInt64(condition, "observedGeneration")
		if condition["type"] == "Ready" && condition["status"] == "True" && generation >= certificate.GetGeneration() {
			return true
		}
	}
	return false
}

// Validate serving material without logging the certificate, key or parse errors.
// Trust in the issuing CA is deliberately the administrator/browser's decision.
func validUITLSSecret(secret *corev1.Secret, host string) bool {
	if secret.Type != corev1.SecretTypeTLS {
		return false
	}
	pair, err := tls.X509KeyPair(secret.Data[corev1.TLSCertKey], secret.Data[corev1.TLSPrivateKeyKey])
	if err != nil || len(pair.Certificate) == 0 {
		return false
	}
	leaf, err := x509.ParseCertificate(pair.Certificate[0])
	if err != nil || leaf.VerifyHostname(host) != nil {
		return false
	}
	now := time.Now()
	return !now.Before(leaf.NotBefore) && now.Before(leaf.NotAfter)
}

func setUITLSCondition(conditions *[]metav1.Condition, generation int64, state uiTLSState) {
	if !state.Managed {
		meta.RemoveStatusCondition(conditions, uiTLSReadyCondition)
		return
	}
	status := metav1.ConditionFalse
	message := "Waiting for a current Ready Certificate and valid namespace-local serving Secret"
	if state.Ready {
		status = metav1.ConditionTrue
		message = "cert-manager Certificate and serving Secret are ready; browser CA trust and external connectivity must be verified separately"
	}
	meta.SetStatusCondition(conditions, metav1.Condition{Type: uiTLSReadyCondition, Status: status, ObservedGeneration: generation, Reason: state.Reason, Message: message})
}
