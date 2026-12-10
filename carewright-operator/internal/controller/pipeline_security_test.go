package controller

import (
	"strings"
	"testing"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	corev1 "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/tools/record"
)

func TestIngesterBrowserCredentialsAreSecretReferences(t *testing.T) {
	ingester := &appsv1alpha1.CPGIngester{Spec: appsv1alpha1.CPGIngesterSpec{
		PublicOrigin:  "https://ingester.test",
		ServiceTokens: &appsv1alpha1.ProviderSourceSpec{Type: "carewright-service-tokens", SecretRef: corev1.LocalObjectReference{Name: "tokens"}},
		Signing:       &appsv1alpha1.SecretSourceSpec{SecretRef: corev1.LocalObjectReference{Name: "signing"}},
	}}
	env := browserSecurityEnvironment(ingester)
	seen := map[string]bool{}
	for _, entry := range env {
		seen[entry.Name] = true
		switch entry.Name {
		case "CPG_PUBLIC_ORIGIN":
			if entry.Value != "https://ingester.test" {
				t.Fatal("incorrect browser origin")
			}
		case "SERVICE_TOKEN_CPG_BFF", "CPG_SIGNING_KEY":
			if entry.Value != "" || entry.ValueFrom == nil || entry.ValueFrom.SecretKeyRef == nil || entry.ValueFrom.SecretKeyRef.Key != entry.Name {
				t.Fatal("credential not supplied through individual Secret reference")
			}
		default:
			t.Fatalf("unexpected BFF credential: %s", entry.Name)
		}
	}
	for _, key := range []string{"CPG_PUBLIC_ORIGIN", "SERVICE_TOKEN_CPG_BFF", "CPG_SIGNING_KEY"} {
		if !seen[key] {
			t.Fatalf("missing %s", key)
		}
	}
	if seen["APPROVAL_SIGNING_KEY"] || seen["SESSION_SIGNING_KEY"] {
		t.Fatal("writer signing keys delivered to ingester")
	}
	for _, key := range pipelineTokenKeys(ingester) {
		if key == "CPG_SIGNING_KEY" {
			t.Fatal("signing key must not enter workflow environment")
		}
	}
}

func TestWriterWriteTargetIssuersReachBFFEnvironment(t *testing.T) {
	writer := &appsv1alpha1.CarePlanWriter{Spec: appsv1alpha1.CarePlanWriterSpec{
		Smart: &appsv1alpha1.SmartClientSpec{
			IssAllowlist:       []string{"https://ehr.test/fhir/R4/"},
			WriteTargetIssuers: []string{"https://ehr.test/fhir/R4/", "https://other.test/fhir/R4/"},
		},
	}}
	env := browserSecurityEnvironment(writer)
	found := false
	for _, entry := range env {
		if entry.Name == "ACP_WRITE_TARGET_ISSUERS" {
			found = true
			if entry.Value != "https://ehr.test/fhir/R4/,https://other.test/fhir/R4/" {
				t.Fatalf("unexpected write target issuers: %q", entry.Value)
			}
		}
	}
	if !found {
		t.Fatal("ACP_WRITE_TARGET_ISSUERS missing from BFF environment")
	}

	without := &appsv1alpha1.CarePlanWriter{Spec: appsv1alpha1.CarePlanWriterSpec{
		Smart: &appsv1alpha1.SmartClientSpec{IssAllowlist: []string{"https://ehr.test/fhir/R4/"}},
	}}
	for _, entry := range browserSecurityEnvironment(without) {
		if entry.Name == "ACP_WRITE_TARGET_ISSUERS" {
			t.Fatal("write targets must not default to the issuer allowlist")
		}
	}
}

func TestWriteTargetConditionFlagsMissingIssuers(t *testing.T) {
	var conditions []metav1.Condition
	setWriteTargetCondition(&conditions, 1, &appsv1alpha1.SmartClientSpec{
		IssAllowlist: []string{"https://ehr.test/fhir/R4/"},
	})
	cond := meta.FindStatusCondition(conditions, "WriteTargetConfigured")
	if cond == nil || cond.Status != metav1.ConditionFalse || cond.Reason != "NoWriteTargetIssuers" {
		t.Fatalf("expected NoWriteTargetIssuers condition, got %+v", cond)
	}

	setWriteTargetCondition(&conditions, 2, &appsv1alpha1.SmartClientSpec{
		WriteTargetIssuers: []string{"https://ehr.test/fhir/R4/"},
	})
	cond = meta.FindStatusCondition(conditions, "WriteTargetConfigured")
	if cond == nil || cond.Status != metav1.ConditionTrue || cond.Reason != "WriteTargetIssuersSet" {
		t.Fatalf("expected WriteTargetIssuersSet condition, got %+v", cond)
	}

	setWriteTargetCondition(&conditions, 3, nil)
	if meta.FindStatusCondition(conditions, "WriteTargetConfigured") != nil {
		t.Fatal("condition must be cleared when SMART is not configured")
	}
}

func TestWriteTargetWarningFiresOnceOnTransition(t *testing.T) {
	recorder := record.NewFakeRecorder(10)
	reconciler := &CarePlanWriterReconciler{Recorder: recorder}
	writer := &appsv1alpha1.CarePlanWriter{}
	smart := &appsv1alpha1.SmartClientSpec{IssAllowlist: []string{"https://ehr.test/fhir/R4/"}}

	setWriteTargetCondition(&writer.Status.Conditions, 1, smart)
	reconciler.warnNoWriteTarget(writer, nil)
	// A second reconcile with the same (already-False) condition must not warn again.
	reconciler.warnNoWriteTarget(writer, writer.Status.Conditions)

	if len(recorder.Events) != 1 {
		t.Fatalf("expected exactly one warning event, got %d", len(recorder.Events))
	}
	if event := <-recorder.Events; !strings.Contains(event, "NoWriteTargetIssuers") {
		t.Fatalf("unexpected event: %s", event)
	}

	configured := &appsv1alpha1.CarePlanWriter{}
	setWriteTargetCondition(&configured.Status.Conditions, 2, &appsv1alpha1.SmartClientSpec{
		WriteTargetIssuers: []string{"https://ehr.test/fhir/R4/"},
	})
	reconciler.warnNoWriteTarget(configured, nil)
	if len(recorder.Events) != 0 {
		t.Fatal("must not warn when write-target issuers are configured")
	}
}
