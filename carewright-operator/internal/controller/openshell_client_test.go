// Copyright 2026. Licensed under the Apache License, Version 2.0.

package controller

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	"carewright.io/carewright-operator/internal/gatewayauth"
	openshellv1 "github.com/ai-openshell/sdk-go/openshell/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
)

func gatewayEnvironment(t *testing.T) {
	t.Helper()
	for _, name := range []string{"OPENSHELL_SERVICE_ACCOUNT_TOKEN_FILE", "OPENSHELL_GATEWAY_ENDPOINT", "OPENSHELL_OIDC_ISSUER", "OPENSHELL_OIDC_CLIENT_ID", "OPENSHELL_OIDC_AUDIENCE", "OPENSHELL_OIDC_CLIENT_SECRET_FILE", "OPENSHELL_GATEWAY_CA_FILE", "OPENSHELL_OIDC_SCOPES", "OPENSHELL_AUTH_MODE", "OPENSHELL_DEV_INSECURE", "OPENSHELL_GATEWAY_INSECURE"} {
		t.Setenv(name, "")
	}
	t.Setenv("OPENSHELL_AUTH_MODE", "oidc")
	t.Setenv("OPENSHELL_GATEWAY_ENDPOINT", "https://gateway.test:8080")
	t.Setenv("OPENSHELL_OIDC_ISSUER", "https://issuer.test/realm")
	t.Setenv("OPENSHELL_OIDC_CLIENT_ID", "controller")
	t.Setenv("OPENSHELL_OIDC_AUDIENCE", "openshell")
	t.Setenv("OPENSHELL_OIDC_CLIENT_SECRET_FILE", "/missing/client-secret")
}

func TestGatewayFactoryRejectsUntrustedRequests(t *testing.T) {
	gatewayEnvironment(t)
	factory := &SDKOpenShellClientFactory{}
	for _, gateway := range []appsv1alpha1.SandboxGatewaySpec{
		{Name: "registered-cli-gateway"}, {Endpoint: "https://attacker.test"}, {Endpoint: "http://gateway.test:8080"}, {Insecure: true},
	} {
		if _, err := factory.NewClient(gateway); !errors.Is(err, gatewayauth.ErrConfiguration) {
			t.Fatalf("request was not refused: %v", err)
		}
	}
	// Construction is lazy and must not read credentials or call the issuer.
	session, err := factory.NewClient(appsv1alpha1.SandboxGatewaySpec{})
	if err != nil {
		t.Fatal(err)
	}
	closeSession(session)
}

func TestGatewayFactoryNeverFallsBackToAnonymous(t *testing.T) {
	gatewayEnvironment(t)
	t.Setenv("OPENSHELL_OIDC_CLIENT_SECRET_FILE", "")
	if _, err := (&SDKOpenShellClientFactory{}).NewClient(appsv1alpha1.SandboxGatewaySpec{}); !errors.Is(err, gatewayauth.ErrConfiguration) {
		t.Fatalf("missing credentials did not fail closed: %v", err)
	}
	t.Setenv("OPENSHELL_OIDC_CLIENT_SECRET_FILE", "/missing/sensitive-path")
	t.Setenv("OPENSHELL_GATEWAY_CA_FILE", "/missing/sensitive-ca")
	_, err := (&SDKOpenShellClientFactory{}).NewClient(appsv1alpha1.SandboxGatewaySpec{})
	if !errors.Is(err, gatewayauth.ErrTLS) || strings.Contains(err.Error(), "sensitive") {
		t.Fatalf("TLS setup failure was not sanitized: %v", err)
	}
}

func TestGatewayStatusSuppressesSensitiveDetails(t *testing.T) {
	for _, tt := range []struct {
		name   string
		cause  error
		reason string
	}{
		{"unauthenticated", &openshellv1.StatusError{Code: openshellv1.ErrorUnauthenticated, Message: "sensitive-token"}, "GatewayAuthenticationFailed"},
		{"permission", &openshellv1.StatusError{Code: openshellv1.ErrorPermissionDenied, Message: "sensitive-token"}, "GatewayPermissionDenied"},
		{"configuration", fmt.Errorf("sensitive-path: %w", gatewayauth.ErrConfiguration), "GatewayConfigurationInvalid"},
		{"tls", fmt.Errorf("sensitive-path: %w", gatewayauth.ErrTLS), "GatewayTLSConfigurationInvalid"},
		{"upstream", &openshellv1.StatusError{Code: openshellv1.ErrorUnavailable, Message: "sensitive-token"}, "LookupFailed"},
	} {
		t.Run(tt.name, func(t *testing.T) {
			scheme := runtime.NewScheme()
			if err := appsv1alpha1.AddToScheme(scheme); err != nil {
				t.Fatal(err)
			}
			request := &appsv1alpha1.SandboxRequest{ObjectMeta: metav1.ObjectMeta{Name: "request", Namespace: "test", Generation: 2}}
			c := fake.NewClientBuilder().WithScheme(scheme).WithStatusSubresource(request).WithObjects(request).Build()
			r := SandboxRequestReconciler{Client: c, Scheme: scheme}
			_, err := r.fail(context.Background(), request, "LookupFailed", tt.cause)
			if err == nil || strings.Contains(err.Error(), "sensitive") {
				t.Fatalf("unsafe returned error: %v", err)
			}
			var observed appsv1alpha1.SandboxRequest
			if err := c.Get(context.Background(), types.NamespacedName{Name: request.Name, Namespace: request.Namespace}, &observed); err != nil {
				t.Fatal(err)
			}
			if observed.Status.Phase != "Error" || len(observed.Status.Conditions) != 1 {
				t.Fatal("error status not recorded")
			}
			condition := observed.Status.Conditions[0]
			if condition.Reason != tt.reason || strings.Contains(condition.Message, "sensitive") || condition.ObservedGeneration != 2 {
				t.Fatalf("unsafe condition: %+v", condition)
			}
		})
	}
}

func TestGatewayLocalCredentialSanitizerPreservesAuthClassification(t *testing.T) {
	request := &appsv1alpha1.SandboxRequest{Spec: appsv1alpha1.SandboxRequestSpec{ProviderRegistrations: []appsv1alpha1.SandboxProviderRegistration{{LocalCredentials: map[string]corev1.SecretKeySelector{"TOKEN": {LocalObjectReference: corev1.LocalObjectReference{Name: "credentials"}, Key: "token"}}}}}}
	upstream := &openshellv1.StatusError{Code: openshellv1.ErrorUnauthenticated, Message: "sensitive"}
	safe := sanitizeLocalCredentialError(request, fmt.Errorf("profile: %w", upstream))
	reason, err := gatewayauth.Failure(safe)
	if reason != "GatewayAuthenticationFailed" || err == nil || strings.Contains(safe.Error(), "sensitive") {
		t.Fatalf("auth classification lost: %v", safe)
	}
}
