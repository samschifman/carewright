package controller

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
	corev1 "k8s.io/api/core/v1"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/yaml"
)

func securityReviewOwners() []client.Object {
	return []client.Object{
		securityTestWriter(),
		&appsv1alpha1.CPGIngester{ObjectMeta: metav1.ObjectMeta{Name: "ingester", Namespace: "test"}, Spec: appsv1alpha1.CPGIngesterSpec{Security: &appsv1alpha1.PipelineSecuritySpec{LocalCredentialFiles: ptrTo(true)}}},
	}
}

func TestDefaultSecurityDoesNotConfigureLocalFiles(t *testing.T) {
	for _, owner := range securityReviewOwners() {
		t.Run(owner.GetName(), func(t *testing.T) {
			ctx := context.Background()
			scheme := securityTestScheme(t)
			c := fake.NewClientBuilder().WithScheme(scheme).Build()
			var components []sandboxComponent
			var sandbox appsv1alpha1.PipelineSandboxSpec
			switch p := owner.(type) {
			case *appsv1alpha1.CarePlanWriter:
				p.Spec.Security = nil
			case *appsv1alpha1.CPGIngester:
				p.Spec.Security = nil
			}
			if err := preparePipelineSecurity(ctx, c, owner); err != nil {
				t.Fatal(err)
			}
			switch p := owner.(type) {
			case *appsv1alpha1.CarePlanWriter:
				components = carePlanWriterComponents(p, nil)
				sandbox = p.Spec.Sandbox
			case *appsv1alpha1.CPGIngester:
				components = cpgIngesterComponents(p)
				sandbox = p.Spec.Sandbox
			}
			if _, err := reconcileComponentSandboxes(ctx, c, scheme, owner, sandbox, "https://workflow.test", components); err != nil {
				t.Fatal(err)
			}
			var requests appsv1alpha1.SandboxRequestList
			if err := c.List(ctx, &requests); err != nil {
				t.Fatal(err)
			}
			if len(requests.Items) != len(components) {
				t.Fatal("missing sandbox requests")
			}
			for _, request := range requests.Items {
				for _, registration := range request.Spec.ProviderRegistrations {
					if registration.Type == localCredentialProfile || len(registration.LocalCredentials) != 0 {
						t.Fatal("omitted security opted into non-secret local files")
					}
				}
				for _, argument := range request.Spec.Command {
					if argument == localCredentialBootstrap {
						t.Fatal("omitted security installed the local file loader")
					}
				}
			}
		})
	}
}

func TestLocalFileValidationAllowsNonHexBrowserCredentials(t *testing.T) {
	for _, owner := range securityReviewOwners() {
		t.Run(owner.GetName(), func(t *testing.T) {
			ctx := context.Background()
			c := fake.NewClientBuilder().WithScheme(securityTestScheme(t)).Build()
			if err := preparePipelineSecurity(ctx, c, owner); err != nil {
				t.Fatal(err)
			}
			// BFF receiver/callback tokens and browser signing keys never use files.
			for name, keys := range pipelineSecurityReferences(owner) {
				var secret corev1.Secret
				if err := c.Get(ctx, client.ObjectKey{Namespace: "test", Name: name}, &secret); err != nil {
					t.Fatal(err)
				}
				for _, key := range keys {
					switch key {
					case "SERVICE_TOKEN_ACP_BFF", "SERVICE_TOKEN_CPG_BFF", "SESSION_SIGNING_KEY", "CPG_SIGNING_KEY":
						secret.Data[key] = []byte("existing-non-hex-browser-credential")
					}
				}
				if err := c.Update(ctx, &secret); err != nil {
					t.Fatal(err)
				}
			}
			if err := preparePipelineSecurity(ctx, c, owner); err != nil {
				t.Fatalf("browser-only credential incorrectly constrained to file format: %v", err)
			}
		})
	}
}

func TestLocalFileValidationStillRejectsMalformedDeliveredKeys(t *testing.T) {
	for _, owner := range securityReviewOwners() {
		keys := map[string]string{}
		// Enumerate the actual delivery selectors, not the broader caller-token list.
		var components []sandboxComponent
		switch p := owner.(type) {
		case *appsv1alpha1.CarePlanWriter:
			components = carePlanWriterComponents(p, nil)
		case *appsv1alpha1.CPGIngester:
			components = cpgIngesterComponents(p)
		}
		for _, component := range components {
			for _, key := range localComponentCredentialKeys(component.Name) {
				source := serviceTokenSecret
				if key == approvalSigningKey {
					source = "carewright-approval-signing-key"
				}
				keys[key] = source
			}
		}
		for key, source := range keys {
			for _, value := range []string{"short", strings.Repeat("z", 64)} {
				t.Run(owner.GetName()+"/"+key+"/"+value[:5], func(t *testing.T) {
					ctx := context.Background()
					c := fake.NewClientBuilder().WithScheme(securityTestScheme(t)).Build()
					current := owner.DeepCopyObject().(client.Object)
					if err := preparePipelineSecurity(ctx, c, current); err != nil {
						t.Fatal(err)
					}
					var secret corev1.Secret
					if err := c.Get(ctx, client.ObjectKey{Namespace: "test", Name: source}, &secret); err != nil {
						t.Fatal(err)
					}
					secret.Data[key] = []byte(value)
					if err := c.Update(ctx, &secret); err != nil {
						t.Fatal(err)
					}
					if err := preparePipelineSecurity(ctx, c, current); err == nil {
						t.Fatal("malformed locally delivered credential accepted")
					}
				})
			}
		}
	}
}

func TestSecurityFailureClearedAfterOptOut(t *testing.T) {
	for _, owner := range securityReviewOwners() {
		t.Run(owner.GetName(), func(t *testing.T) {
			ctx := context.Background()
			owner.SetGeneration(1)
			c := fake.NewClientBuilder().WithScheme(securityTestScheme(t)).WithStatusSubresource(owner).WithObjects(owner).Build()
			if err := reportPipelineSecurityFailure(ctx, c, owner, os.ErrNotExist); err == nil {
				t.Fatal("expected missing credential failure")
			}
			if err := c.Get(ctx, client.ObjectKeyFromObject(owner), owner); err != nil {
				t.Fatal(err)
			}
			if !meta.IsStatusConditionFalse(*pipelineConditions(owner), "SecurityReady") {
				t.Fatal("failure condition not recorded")
			}
			disabled := &appsv1alpha1.PipelineSecuritySpec{ManagedSecrets: ptrTo(false), LocalCredentialFiles: ptrTo(false)}
			switch p := owner.(type) {
			case *appsv1alpha1.CarePlanWriter:
				p.Spec.Security = disabled
			case *appsv1alpha1.CPGIngester:
				p.Spec.Security = disabled
			}
			owner.SetGeneration(2)
			if err := c.Update(ctx, owner); err != nil {
				t.Fatal(err)
			}
			if err := preparePipelineSecurity(ctx, c, owner); err != nil {
				t.Fatal(err)
			}
			before := owner.DeepCopyObject().(client.Object)
			markPipelineSecurityReady(owner)
			meta.SetStatusCondition(pipelineConditions(owner), metav1.Condition{Type: readyCondition, Status: metav1.ConditionTrue, ObservedGeneration: owner.GetGeneration(), Reason: "PipelineReady"})
			if err := c.Status().Patch(ctx, owner, client.MergeFrom(before)); err != nil {
				t.Fatal(err)
			}
			if err := c.Get(ctx, client.ObjectKeyFromObject(owner), owner); err != nil {
				t.Fatal(err)
			}
			if meta.FindStatusCondition(*pipelineConditions(owner), "SecurityReady") != nil {
				t.Fatal("stale security condition survived opt-out and readiness recovery")
			}
			ready := meta.FindStatusCondition(*pipelineConditions(owner), readyCondition)
			if ready == nil || ready.Status != metav1.ConditionTrue || ready.ObservedGeneration != 2 {
				t.Fatal("workload readiness was not preserved")
			}
			var secrets corev1.SecretList
			if err := c.List(ctx, &secrets); err != nil {
				t.Fatal(err)
			}
			if len(secrets.Items) != 0 {
				t.Fatal("disabled security generated Secrets")
			}
		})
	}
}

func TestSyntheticDeploymentOptsIntoLocalCredentialFiles(t *testing.T) {
	for _, name := range []string{"careplanwriter", "cpgingester"} {
		t.Run(name, func(t *testing.T) {
			raw, err := os.ReadFile(filepath.Join("..", "..", "config", "overlays", "jrao-carewright", name+".yaml"))
			if err != nil {
				t.Fatal(err)
			}
			var pipeline struct {
				Spec struct {
					Security *appsv1alpha1.PipelineSecuritySpec `json:"security"`
				} `json:"spec"`
			}
			if err := yaml.Unmarshal(raw, &pipeline); err != nil {
				t.Fatal(err)
			}
			if pipeline.Spec.Security == nil || pipeline.Spec.Security.LocalCredentialFiles == nil || !*pipeline.Spec.Security.LocalCredentialFiles {
				t.Fatal("synthetic deployment must explicitly opt into the non-secret file exception")
			}
		})
	}
}
