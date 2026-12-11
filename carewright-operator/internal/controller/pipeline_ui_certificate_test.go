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
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"math/big"
	"reflect"
	"strings"
	"testing"
	"time"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"
)

func managedExposureSpec() *appsv1alpha1.UIExposureSpec {
	return &appsv1alpha1.UIExposureSpec{Mode: exposureIngress, BaseDomain: "carewright.test", Certificate: &appsv1alpha1.UIExposureCertificateSpec{
		IssuerRef: appsv1alpha1.UICertificateIssuerReference{Name: "local-ca", Kind: "ClusterIssuer"},
	}}
}

func certificateTestOwner() *appsv1alpha1.CPGIngester {
	return &appsv1alpha1.CPGIngester{ObjectMeta: metav1.ObjectMeta{Name: "ingester", Namespace: "development", UID: "pipeline-uid"}, Spec: appsv1alpha1.CPGIngesterSpec{Exposure: managedExposureSpec()}}
}

func resolvedManagedExposure(t *testing.T, owner client.Object) appsv1alpha1.UIExposureSpec {
	t.Helper()
	spec, err := resolveUIExposure(owner, managedExposureSpec(), false)
	if err != nil {
		t.Fatal(err)
	}
	return spec
}

func TestGeneratedUIHostnames(t *testing.T) {
	owner := certificateTestOwner()
	spec := resolvedManagedExposure(t, owner)
	if !strings.HasPrefix(spec.Host, "ingester-development-") || !strings.HasSuffix(spec.Host, ".carewright.test") || spec.TLSSecretName != "ingester-ui-tls" {
		t.Fatalf("unexpected generated settings: %+v", spec)
	}
	if owner.Spec.Exposure.Host != "" || owner.Spec.Exposure.TLSSecretName != "" {
		t.Fatal("mutated user configuration")
	}
	if !reflect.DeepEqual(spec, resolvedManagedExposure(t, owner)) {
		t.Fatal("hostname/Secret name is unstable")
	}
	other := owner.DeepCopy()
	other.UID = "replacement-uid"
	if resolvedManagedExposure(t, other).Host != spec.Host {
		t.Fatal("recreation changed the stable hostname")
	}
	other.Namespace = "other"
	if resolvedManagedExposure(t, other).Host == spec.Host {
		t.Fatal("namespaces collided")
	}
	writer := &appsv1alpha1.CarePlanWriter{ObjectMeta: owner.ObjectMeta}
	if resolvedManagedExposure(t, writer).Host == spec.Host {
		t.Fatal("pipeline kinds collided")
	}
	other = owner.DeepCopy()
	other.Name = strings.Repeat("long.", 35) + "name"
	other.Namespace = strings.Repeat("n", 63)
	long := resolvedManagedExposure(t, other)
	if !validUIHostname(long.Host) || len(strings.Split(long.Host, ".")[0]) > 63 {
		t.Fatal("generated an invalid long hostname")
	}
	a := owner.DeepCopy()
	a.Name = "a-b"
	a.Namespace = "c"
	b := owner.DeepCopy()
	b.Name = "a"
	b.Namespace = "b-c"
	if resolvedManagedExposure(t, a).Host == resolvedManagedExposure(t, b).Host {
		t.Fatal("ambiguous concatenations collided")
	}
	explicit := managedExposureSpec()
	explicit.Host = "explicit.example.test"
	explicit.Certificate.IssuerRef.Kind = ""
	got, err := resolveUIExposure(owner, explicit, false)
	if err != nil || got.Host != explicit.Host || got.Certificate.IssuerRef.Kind != uiIssuerKind {
		t.Fatalf("explicit/default issuer settings incorrect: %+v %v", got, err)
	}
	if explicit.Certificate.IssuerRef.Kind != "" {
		t.Fatal("mutated issuer configuration")
	}
}

func TestGeneratedExposureValidation(t *testing.T) {
	for _, tc := range []struct {
		name   string
		change func(*appsv1alpha1.UIExposureSpec)
	}{
		{"oversized explicit host label", func(s *appsv1alpha1.UIExposureSpec) { s.Host = strings.Repeat("a", 64) + ".test" }},
		{"wildcard base domain", func(s *appsv1alpha1.UIExposureSpec) { s.BaseDomain = "*.test" }},
		{"URL instead of domain", func(s *appsv1alpha1.UIExposureSpec) { s.BaseDomain = "https://example.test" }},
		{"IP instead of domain", func(s *appsv1alpha1.UIExposureSpec) { s.BaseDomain = "127.0.0.1" }},
		{"oversized domain label", func(s *appsv1alpha1.UIExposureSpec) { s.BaseDomain = strings.Repeat("a", 64) + ".test" }},
		{"no room for generated label", func(s *appsv1alpha1.UIExposureSpec) {
			s.BaseDomain = strings.Repeat(strings.Repeat("a", 62)+".", 4)[:250]
		}},
		{"issuer name missing", func(s *appsv1alpha1.UIExposureSpec) { s.Certificate.IssuerRef.Name = "" }},
		{"issuer name invalid", func(s *appsv1alpha1.UIExposureSpec) { s.Certificate.IssuerRef.Name = "../issuer" }},
		{"unsupported issuer kind", func(s *appsv1alpha1.UIExposureSpec) { s.Certificate.IssuerRef.Kind = "OtherIssuer" }},
		{"manual and managed TLS", func(s *appsv1alpha1.UIExposureSpec) { s.TLSSecretName = "manual-tls" }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := managedExposureSpec()
			tc.change(s)
			if _, err := resolveUIExposure(certificateTestOwner(), s, false); err == nil {
				t.Fatal("accepted invalid configuration")
			}
		})
	}
}

// Synthetic serving keys are created only in memory and never printed/written.
func syntheticUITLSData(host string, before, after time.Time) (map[string][]byte, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	serial, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 120))
	if err != nil {
		return nil, err
	}
	template := &x509.Certificate{SerialNumber: serial, Subject: pkix.Name{CommonName: host}, DNSNames: []string{host}, NotBefore: before, NotAfter: after, KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		return nil, err
	}
	private, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		return nil, err
	}
	return map[string][]byte{corev1.TLSCertKey: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), corev1.TLSPrivateKeyKey: pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: private})}, nil
}

func syntheticManagedUISecret(t *testing.T, owner client.Object, spec appsv1alpha1.UIExposureSpec) *corev1.Secret {
	t.Helper()
	now := time.Now()
	data, err := syntheticUITLSData(spec.Host, now.Add(-time.Hour), now.Add(time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	return &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: spec.TLSSecretName, Namespace: owner.GetNamespace(), Labels: map[string]string{managedByLabel: managedByValue, pipelineLabel: string(owner.GetUID()), uiCertificateLabel: uiCertificateName(owner)}}, Type: corev1.SecretTypeTLS, Data: data}
}

func assertUICertificateRequest(t *testing.T, certificate *unstructured.Unstructured, owner client.Object, spec appsv1alpha1.UIExposureSpec) {
	t.Helper()
	if !metav1.IsControlledBy(certificate, owner) {
		t.Fatal("missing pipeline ownership")
	}
	issuer, _, _ := unstructured.NestedString(certificate.Object, "spec", "issuerRef", "name")
	group, _, _ := unstructured.NestedString(certificate.Object, "spec", "issuerRef", "group")
	names, _, _ := unstructured.NestedStringSlice(certificate.Object, "spec", "dnsNames")
	secretName, _, _ := unstructured.NestedString(certificate.Object, "spec", "secretName")
	if issuer != "local-ca" || group != certificateGVK.Group || len(names) != 1 || names[0] != spec.Host || secretName != spec.TLSSecretName {
		t.Fatal("incorrect Certificate request")
	}
}

func TestUICertificateLifecycleAndReadiness(t *testing.T) {
	ctx := context.Background()
	scheme := securityTestScheme(t)
	owner := certificateTestOwner()
	spec := resolvedManagedExposure(t, owner)
	c := fake.NewClientBuilder().WithScheme(scheme).WithStatusSubresource(certificateObject()).WithObjects(owner).Build()
	options := uiExposureOptions{CertificatesAvailable: true, SecretReader: c}
	state, err := reconcileUICertificate(ctx, c, scheme, owner, spec, options)
	if err != nil || state.Ready || !state.Managed || state.Reason != certificatePendingReason {
		t.Fatalf("initial certificate state: %+v %v", state, err)
	}
	certificate := certificateObject()
	key := client.ObjectKey{Namespace: owner.Namespace, Name: uiCertificateName(owner)}
	if err := c.Get(ctx, key, certificate); err != nil {
		t.Fatal(err)
	}
	assertUICertificateRequest(t, certificate, owner, spec)
	version := certificate.GetResourceVersion()
	if _, err := reconcileUICertificate(ctx, c, scheme, owner, spec, options); err != nil {
		t.Fatal(err)
	}
	if err := c.Get(ctx, key, certificate); err != nil {
		t.Fatal(err)
	}
	if certificate.GetResourceVersion() != version {
		t.Fatal("unchanged certificate was rewritten")
	}
	var secrets corev1.SecretList
	if err := c.List(ctx, &secrets); err != nil || len(secrets.Items) != 0 {
		t.Fatal("operator must not generate a private key/Secret")
	}
	certificate.Object["status"] = map[string]any{"conditions": []any{map[string]any{"type": "Ready", "status": "True", "observedGeneration": certificate.GetGeneration()}}}
	if err := c.Status().Update(ctx, certificate); err != nil {
		t.Fatal(err)
	}
	state, err = reconcileUICertificate(ctx, c, scheme, owner, spec, options)
	if err != nil || state.Ready || state.Reason != tlsSecretPendingReason {
		t.Fatalf("missing Secret counted as ready: %+v %v", state, err)
	}
	secret := syntheticManagedUISecret(t, owner, spec)
	if err := c.Create(ctx, secret); err != nil {
		t.Fatal(err)
	}
	state, err = reconcileUICertificate(ctx, c, scheme, owner, spec, options)
	if err != nil || !state.Ready {
		t.Fatalf("issued certificate not ready: %+v %v", state, err)
	}
	before := secret.DeepCopy()
	if err := c.Get(ctx, client.ObjectKeyFromObject(secret), secret); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(before.Data, secret.Data) || before.ResourceVersion != secret.ResourceVersion {
		t.Fatal("operator changed serving credentials")
	}
	secret.Data[corev1.TLSPrivateKeyKey] = []byte("synthetic-invalid-key")
	if err := c.Update(ctx, secret); err != nil {
		t.Fatal(err)
	}
	state, err = reconcileUICertificate(ctx, c, scheme, owner, spec, options)
	if err != nil || state.Ready || state.Reason != tlsSecretPendingReason {
		t.Fatalf("invalid key counted as ready: %+v %v", state, err)
	}
}

func TestUICertificateStaleGenerationAndDisableRequiresReview(t *testing.T) {
	ctx := context.Background()
	scheme := securityTestScheme(t)
	owner := certificateTestOwner()
	spec := resolvedManagedExposure(t, owner)
	c := fake.NewClientBuilder().WithScheme(scheme).WithStatusSubresource(certificateObject()).WithObjects(owner).Build()
	options := uiExposureOptions{CertificatesAvailable: true, SecretReader: c}
	if _, err := reconcileUICertificate(ctx, c, scheme, owner, spec, options); err != nil {
		t.Fatal(err)
	}
	certificate := certificateObject()
	key := client.ObjectKey{Namespace: owner.Namespace, Name: uiCertificateName(owner)}
	if err := c.Get(ctx, key, certificate); err != nil {
		t.Fatal(err)
	}
	certificate.Object["status"] = map[string]any{"conditions": []any{map[string]any{"type": "Ready", "status": "True", "observedGeneration": certificate.GetGeneration()}}}
	if err := c.Status().Update(ctx, certificate); err != nil {
		t.Fatal(err)
	}
	var state uiTLSState
	var err error
	// An old Ready condition must not survive a Certificate spec generation change.
	if err := c.Get(ctx, key, certificate); err != nil {
		t.Fatal(err)
	}
	certificate.SetGeneration(certificate.GetGeneration() + 1)
	if err := c.Update(ctx, certificate); err != nil {
		t.Fatal(err)
	}
	state, err = reconcileUICertificate(ctx, c, scheme, owner, spec, options)
	if err != nil || state.Ready || state.Reason != certificatePendingReason {
		t.Fatalf("stale condition counted as ready: %+v %v", state, err)
	}
	manual := spec
	manual.Certificate = nil
	if _, err := reconcileUICertificate(ctx, c, scheme, owner, manual, options); err == nil {
		t.Fatal("silently disabled managed certificate without retention review")
	}
}

func TestUICertificateOwnershipGuards(t *testing.T) {
	for _, tc := range []struct {
		name                                              string
		certificate, controlled, secret, labels, ownerRef bool
	}{
		{name: "foreign Certificate", certificate: true},
		{name: "existing Secret before Certificate", secret: true},
		{name: "orphaned labelled Secret", secret: true, labels: true},
		{name: "foreign Secret with owned Certificate", certificate: true, controlled: true, secret: true},
		{name: "foreign Secret owner despite matching labels", certificate: true, controlled: true, secret: true, labels: true, ownerRef: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx := context.Background()
			scheme := securityTestScheme(t)
			owner := certificateTestOwner()
			spec := resolvedManagedExposure(t, owner)
			objects := []client.Object{owner}
			if tc.certificate {
				certificate := certificateObject()
				certificate.SetName(uiCertificateName(owner))
				certificate.SetNamespace(owner.Namespace)
				certificate.SetUID("certificate-uid")
				if tc.controlled {
					if err := controllerutil.SetControllerReference(owner, certificate, scheme); err != nil {
						t.Fatal(err)
					}
				}
				objects = append(objects, certificate)
			}
			secret := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: spec.TLSSecretName, Namespace: owner.Namespace}, Data: map[string][]byte{"synthetic": []byte("not-a-key")}}
			if tc.labels {
				secret.Labels = map[string]string{managedByLabel: managedByValue, pipelineLabel: string(owner.UID), uiCertificateLabel: uiCertificateName(owner)}
			}
			if tc.ownerRef {
				secret.OwnerReferences = []metav1.OwnerReference{{UID: "unrelated", APIVersion: "v1", Kind: "Secret", Name: "other"}}
			}
			if tc.secret {
				objects = append(objects, secret)
			}
			c := fake.NewClientBuilder().WithScheme(scheme).WithObjects(objects...).Build()
			_, err := reconcileUICertificate(ctx, c, scheme, owner, spec, uiExposureOptions{CertificatesAvailable: true, SecretReader: c})
			if err == nil {
				t.Fatal("accepted a conflicting/orphaned resource")
			}
			if tc.secret {
				var after corev1.Secret
				if err := c.Get(ctx, client.ObjectKeyFromObject(secret), &after); err != nil || !reflect.DeepEqual(secret.Data, after.Data) {
					t.Fatal("modified/deleted a foreign Secret")
				}
			}
		})
	}
}

func TestUITLSSecretValidation(t *testing.T) {
	now := time.Now()
	for _, tc := range []struct {
		name, certHost string
		before, after  time.Time
		ready          bool
	}{
		{"valid", "ui.test", now.Add(-time.Hour), now.Add(time.Hour), true},
		{"wrong hostname", "other.test", now.Add(-time.Hour), now.Add(time.Hour), false},
		{"expired", "ui.test", now.Add(-2 * time.Hour), now.Add(-time.Hour), false},
		{"not yet valid", "ui.test", now.Add(time.Hour), now.Add(2 * time.Hour), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			data, err := syntheticUITLSData(tc.certHost, tc.before, tc.after)
			if err != nil {
				t.Fatal(err)
			}
			if got := validUITLSSecret(&corev1.Secret{Type: corev1.SecretTypeTLS, Data: data}, "ui.test"); got != tc.ready {
				t.Fatal("incorrect serving-certificate readiness")
			}
		})
	}
	if validUITLSSecret(&corev1.Secret{Type: corev1.SecretTypeOpaque}, "ui.test") {
		t.Fatal("accepted an opaque Secret")
	}
}

func TestManagedTLSOptionalAPIAndStatus(t *testing.T) {
	owner := certificateTestOwner()
	spec := resolvedManagedExposure(t, owner)
	c := fake.NewClientBuilder().WithScheme(securityTestScheme(t)).Build()
	if _, err := reconcileUICertificate(context.Background(), c, c.Scheme(), owner, spec, uiExposureOptions{}); err == nil {
		t.Fatal("accepted issuance without cert-manager API")
	}
	spec.Certificate = nil
	if state, err := reconcileUICertificate(context.Background(), c, c.Scheme(), owner, spec, uiExposureOptions{}); err != nil || !state.Ready {
		t.Fatalf("manual Secret requires cert-manager: %+v %v", state, err)
	}
	var conditions []metav1.Condition
	setUIExposureCondition(&conditions, 3, uiExposureSummary{Mode: exposureIngress, Created: true, URL: "https://ui.test", TLS: uiTLSState{Managed: true, Reason: certificatePendingReason}})
	for _, kind := range []string{uiTLSReadyCondition, "Exposed", readyCondition} {
		if condition := meta.FindStatusCondition(conditions, kind); condition == nil || condition.Status != metav1.ConditionFalse {
			t.Fatalf("missing false %s condition", kind)
		}
	}
	setUIExposureCondition(&conditions, 3, uiExposureSummary{Mode: exposureIngress, Created: true, Ready: true, URL: "https://ui.test", TLS: uiTLSState{Managed: true, Ready: true, Reason: "CertificateReady"}})
	if meta.FindStatusCondition(conditions, uiTLSReadyCondition).Status != metav1.ConditionTrue {
		t.Fatal("ready certificate not reported")
	}
	setUIExposureCondition(&conditions, 4, uiExposureSummary{Mode: exposureRoute})
	if meta.FindStatusCondition(conditions, uiTLSReadyCondition) != nil {
		t.Fatal("stale TLS readiness survived unmanaged mode")
	}
}

func TestUITLSSecretWatchWithoutApplicationSecurity(t *testing.T) {
	owner := certificateTestOwner()
	owner.Spec.Security = &appsv1alpha1.PipelineSecuritySpec{ManagedSecrets: ptrTo(false), LocalCredentialFiles: ptrTo(false)}
	c := fake.NewClientBuilder().WithScheme(securityTestScheme(t)).WithObjects(owner).Build()
	secret := &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: uiCertificateName(owner), Namespace: owner.Namespace}}
	if len(pipelinesForSecuritySecret(context.Background(), c, secret, false)) != 1 {
		t.Fatal("TLS Secret event lost with application-key management disabled")
	}
	secret.Namespace = "other"
	if len(pipelinesForSecuritySecret(context.Background(), c, secret, false)) != 0 {
		t.Fatal("cross-namespace TLS Secret event matched")
	}
	var missing corev1.Secret
	if err := c.Get(context.Background(), client.ObjectKey{Namespace: owner.Namespace, Name: uiCertificateName(owner)}, &missing); !apierrors.IsNotFound(err) {
		t.Fatal("watch test unexpectedly created a Secret")
	}
}

// Webhook defaults are not owned by CareWright and must not cause endless writes.
func TestUICertificatePreservesDefaultedSpec(t *testing.T) {
	ctx := context.Background()
	scheme := securityTestScheme(t)
	owner := certificateTestOwner()
	spec := resolvedManagedExposure(t, owner)
	c := fake.NewClientBuilder().WithScheme(scheme).WithObjects(owner).Build()
	options := uiExposureOptions{CertificatesAvailable: true, SecretReader: c}
	if _, err := reconcileUICertificate(ctx, c, scheme, owner, spec, options); err != nil {
		t.Fatal(err)
	}
	certificate := certificateObject()
	key := client.ObjectKey{Namespace: owner.Namespace, Name: uiCertificateName(owner)}
	if err := c.Get(ctx, key, certificate); err != nil {
		t.Fatal(err)
	}
	for field, value := range map[string]any{
		"duration":    "2160h0m0s",
		"renewBefore": "720h0m0s",
		"privateKey":  map[string]any{"rotationPolicy": "Always", "algorithm": "RSA", "size": int64(2048)},
		"usages":      []any{"digital signature", "key encipherment"},
	} {
		if err := unstructured.SetNestedField(certificate.Object, value, "spec", field); err != nil {
			t.Fatal(err)
		}
	}
	if err := c.Update(ctx, certificate); err != nil {
		t.Fatal(err)
	}
	before := certificate.DeepCopy()
	if _, err := reconcileUICertificate(ctx, c, scheme, owner, spec, options); err != nil {
		t.Fatal(err)
	}
	if err := c.Get(ctx, key, certificate); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(before.Object["spec"], certificate.Object["spec"]) || before.GetResourceVersion() != certificate.GetResourceVersion() {
		t.Fatal("reconciliation rewrote webhook/defaulted Certificate settings")
	}
}

func TestPipelineRejectsManagedTLSWithoutCertificateAPI(t *testing.T) {
	ingester, writer := exposureTestPipelines("no-cert-manager")
	ingester.Spec.Exposure = managedExposureSpec()
	writer.Spec.Exposure = managedExposureSpec()
	for _, owner := range []client.Object{ingester, writer} {
		t.Run(owner.GetName(), func(t *testing.T) {
			ctx := context.Background()
			scheme := securityTestScheme(t)
			c := fake.NewClientBuilder().WithScheme(scheme).WithStatusSubresource(owner).WithObjects(owner).Build()
			request := ctrl.Request{NamespacedName: client.ObjectKeyFromObject(owner)}
			var err error
			if _, ok := owner.(*appsv1alpha1.CPGIngester); ok {
				_, err = (&CPGIngesterReconciler{Client: c, Scheme: scheme}).Reconcile(ctx, request)
			} else {
				_, err = (&CarePlanWriterReconciler{Client: c, Scheme: scheme}).Reconcile(ctx, request)
			}
			if err == nil || !strings.Contains(err.Error(), "cert-manager") {
				t.Fatal("did not reject missing cert-manager API")
			}
			if err := c.Get(ctx, client.ObjectKeyFromObject(owner), owner); err != nil {
				t.Fatal(err)
			}
			for _, kind := range []string{uiTLSReadyCondition, "Exposed", readyCondition} {
				condition := meta.FindStatusCondition(*pipelineConditions(owner), kind)
				if condition == nil || condition.Status != metav1.ConditionFalse {
					t.Fatalf("missing false %s condition", kind)
				}
			}
			var secrets corev1.SecretList
			if err := c.List(ctx, &secrets); err != nil || len(secrets.Items) != 0 {
				t.Fatal("created credentials before detecting missing API")
			}
			var configs corev1.ConfigMapList
			if err := c.List(ctx, &configs); err != nil || len(configs.Items) != 0 {
				t.Fatal("created workflow config before detecting missing API")
			}
		})
	}
}
