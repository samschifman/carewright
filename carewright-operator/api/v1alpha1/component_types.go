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

package v1alpha1

import (
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

// PipelineSandboxSpec contains OpenShell settings shared by a pipeline's components.
// +kubebuilder:validation:XValidation:rule="!has(self.gateway) || !(has(self.gateway.name) && has(self.gateway.endpoint))",message="gateway.name and gateway.endpoint are mutually exclusive"
type PipelineSandboxSpec struct {
	// Gateway selects the OpenShell gateway used by generated SandboxRequests.
	// +optional
	Gateway SandboxGatewaySpec `json:"gateway,omitempty"`

	// Workspace is the OpenShell workspace containing the pipeline's sandboxes.
	// +kubebuilder:default="default"
	// +optional
	Workspace string `json:"workspace,omitempty"`

	// ApprovalMode controls how OpenShell handles tool approval requests.
	// +kubebuilder:validation:Enum=manual;auto
	// +optional
	ApprovalMode string `json:"approvalMode,omitempty"`
}

// UIExposureSpec selects the browser-facing endpoint for a pipeline UI.
// +kubebuilder:validation:XValidation:rule="self.mode != 'ingress' || ((has(self.host) || has(self.baseDomain)) && (has(self.tlsSecretName) || has(self.certificate)))",message="ingress exposure requires host or baseDomain, and tlsSecretName or certificate"
// +kubebuilder:validation:XValidation:rule="!(has(self.tlsSecretName) && has(self.certificate))",message="tlsSecretName and certificate are mutually exclusive"
// +kubebuilder:validation:XValidation:rule="self.mode != 'route' || (!has(self.ingressClassName) && !has(self.tlsSecretName) && !has(self.certificate) && !has(self.baseDomain))",message="baseDomain, ingressClassName, tlsSecretName and certificate apply only to ingress exposure"
type UIExposureSpec struct {
	// Mode selects route, ingress, or auto (Route when its API is available,
	// otherwise Ingress). Existing OpenShift resources keep Route exposure.
	// +kubebuilder:default=auto
	// +kubebuilder:validation:Enum=auto;route;ingress
	// +optional
	Mode string `json:"mode,omitempty"`

	// Host is a DNS hostname, without scheme, port or path. Overrides BaseDomain
	// generation. Route may allocate a hostname when this is omitted.
	// +kubebuilder:validation:MaxLength=253
	// +kubebuilder:validation:MinLength=1
	// +optional
	Host string `json:"host,omitempty"`

	// BaseDomain generates a stable pipeline/namespace-specific hostname when
	// Host is omitted. DNS for this domain must already reach the Ingress controller.
	// +kubebuilder:validation:MinLength=1
	// +kubebuilder:validation:MaxLength=253
	// +optional
	BaseDomain string `json:"baseDomain,omitempty"`

	// Certificate requests cert-manager issuance into an operator-named TLS
	// Secret. Mutually exclusive with an existing TLSSecretName.
	// +optional
	Certificate *UIExposureCertificateSpec `json:"certificate,omitempty"`

	// IngressClassName selects an installed Ingress controller's class.
	// Omit to use the cluster's default IngressClass.
	// +kubebuilder:validation:MinLength=1
	// +optional
	IngressClassName string `json:"ingressClassName,omitempty"`

	// TLSSecretName names an existing namespace-local kubernetes.io/tls Secret.
	// Required for Ingress unless Certificate is configured; never overwritten.
	// Route retains router-managed edge TLS.
	// +kubebuilder:validation:MinLength=1
	// +optional
	TLSSecretName string `json:"tlsSecretName,omitempty"`

	// Annotations supplies controller-specific exposure settings, such as an
	// Ingress controller's HTTP-to-HTTPS redirect configuration.
	// +optional
	Annotations map[string]string `json:"annotations,omitempty"`
}

// UIExposureCertificateSpec requests a cert-manager Certificate, not a private key.
type UIExposureCertificateSpec struct {
	// IssuerRef selects a preconfigured built-in cert-manager issuer. Namespace-
	// local Issuers must be in the pipeline namespace. No issuer is created.
	IssuerRef UICertificateIssuerReference `json:"issuerRef"`
}

// UICertificateIssuerReference identifies the issuer trusted for a UI certificate.
type UICertificateIssuerReference struct {
	// Name is the Issuer/ClusterIssuer resource name.
	// +kubebuilder:validation:MinLength=1
	// +kubebuilder:validation:MaxLength=253
	Name string `json:"name"`

	// Kind selects a namespace-local Issuer or cluster-scoped ClusterIssuer.
	// +kubebuilder:default=Issuer
	// +kubebuilder:validation:Enum=Issuer;ClusterIssuer
	// +optional
	Kind string `json:"kind,omitempty"`
}

// ComponentSpec describes the runtime shared by every pipeline component.
type ComponentSpec struct {
	// Image is the complete container image reference, including its registry and tag or digest.
	// +kubebuilder:validation:MinLength=1
	Image string `json:"image"`

	// Command overrides the component's operator-supplied startup command.
	// +optional
	Command []string `json:"command,omitempty"`

	// PolicyRef selects the OpenShell policy for a sandboxed component; it has no effect on UI or BFF Deployments.
	// +optional
	PolicyRef *corev1.ConfigMapKeySelector `json:"policyRef,omitempty"`

	// Resources sets CPU, memory, and GPU limits for this component's workload.
	// +optional
	Resources SandboxResources `json:"resources,omitempty"`

	// ExtraProviders attaches additional OpenShell credential providers to a sandboxed component.
	// Domain-specific providers should be configured on their corresponding integration.
	// +optional
	ExtraProviders []string `json:"extraProviders,omitempty"`

	// ExtraEnv contains non-secret environment variables that do not yet have first-class fields.
	// +optional
	ExtraEnv map[string]string `json:"extraEnv,omitempty"`
}

// PythonComponentSpec describes Python runtime settings shared by service components.
type PythonComponentSpec struct {
	ComponentSpec `json:",inline"`

	// PythonPath is translated to PYTHONPATH.
	// +optional
	PythonPath string `json:"pythonPath,omitempty"`
}

// ProviderSourceSpec registers an OpenShell provider from a Secret in the
// pipeline's namespace. Secret keys must match the selected provider profile's
// credential names; values are never copied into a custom resource.
// +kubebuilder:validation:XValidation:rule="self.secretRef.name.size() > 0",message="secretRef.name is required"
type ProviderSourceSpec struct {
	// Type is an OpenShell provider profile ID.
	// +kubebuilder:validation:MinLength=1
	Type string `json:"type"`

	// Config holds non-secret OpenShell provider settings.
	// +optional
	Config map[string]string `json:"config,omitempty"`

	// SecretRef names the Secret containing provider credentials.
	SecretRef corev1.LocalObjectReference `json:"secretRef"`
}

// ManagedObjectStoreSpec requests a MinIO ObjectStore from the installed
// aistor.min.io operator. Omit this field when URL selects external storage.
type ManagedObjectStoreSpec struct {
	// Name is the ObjectStore resource name. It defaults to <pipeline>-artifacts.
	// Pipelines may use the same name to share one namespace-local object store.
	// +optional
	Name string `json:"name,omitempty"`

	// StorageSize is the requested capacity of each persistent volume.
	// +kubebuilder:default="5Gi"
	// +optional
	StorageSize resource.Quantity `json:"storageSize,omitempty"`

	// StorageClassName selects the Kubernetes storage class. The cluster default
	// is used when this field is empty.
	// +optional
	StorageClassName string `json:"storageClassName,omitempty"`

	// Servers is the number of MinIO servers. One creates a development store;
	// production distributed stores should use four or more.
	// +kubebuilder:default=1
	// +kubebuilder:validation:Minimum=1
	// +optional
	Servers int32 `json:"servers,omitempty"`

	// VolumesPerServer is the number of persistent volumes attached per server.
	// +kubebuilder:default=1
	// +kubebuilder:validation:Minimum=1
	// +optional
	VolumesPerServer int32 `json:"volumesPerServer,omitempty"`
}

// ArtifactStoreSpec configures the object store shared by pipeline components.
// +kubebuilder:validation:XValidation:rule="!(has(self.url) && has(self.managed))",message="url and managed are mutually exclusive"
// +kubebuilder:validation:XValidation:rule="!(has(self.credentialsProvider) && has(self.credentials))",message="credentialsProvider and credentials are mutually exclusive"
type ArtifactStoreSpec struct {
	// URL is the artifact store endpoint.
	// +optional
	URL string `json:"url,omitempty"`

	// ArtifactBucket contains non-PHI pipeline artifacts.
	// +kubebuilder:default="cpg-artifacts"
	// +optional
	ArtifactBucket string `json:"artifactBucket,omitempty"`

	// PHIBucket contains artifacts with protected health information.
	// +optional
	PHIBucket string `json:"phiBucket,omitempty"`

	// CredentialsProvider is an OpenShell provider that supplies
	// ARTIFACT_STORE_ACCESS_KEY and ARTIFACT_STORE_SECRET_KEY.
	// +optional
	CredentialsProvider string `json:"credentialsProvider,omitempty"`

	// Credentials registers a provider from a namespace-local Secret.
	// +optional
	Credentials *ProviderSourceSpec `json:"credentials,omitempty"`

	// Managed requests a MinIO ObjectStore from the installed MinIO operator.
	// The controller publishes its generated in-cluster endpoint to components.
	// +optional
	Managed *ManagedObjectStoreSpec `json:"managed,omitempty"`
}

// ObservabilitySpec configures tracing shared by pipeline components.
type ObservabilitySpec struct {
	// MLflowTrackingURI is translated to MLFLOW_TRACKING_URI.
	// +optional
	MLflowTrackingURI string `json:"mlflowTrackingURI,omitempty"`
}

// LLMConfigSpec configures the model endpoint shared by LLM-enabled components.
// +kubebuilder:validation:XValidation:rule="!(has(self.credentialsProvider) && has(self.credentials))",message="credentialsProvider and credentials are mutually exclusive"
type LLMConfigSpec struct {
	// URL is the LiteLLM-compatible endpoint.
	// +optional
	URL string `json:"url,omitempty"`

	// Model is the model identifier sent to the endpoint.
	// +kubebuilder:default="default"
	// +optional
	Model string `json:"model,omitempty"`

	// CredentialsProvider is an OpenShell provider that supplies LLM_API_KEY.
	// +optional
	CredentialsProvider string `json:"credentialsProvider,omitempty"`

	// Credentials registers a provider from a namespace-local Secret.
	// +optional
	Credentials *ProviderSourceSpec `json:"credentials,omitempty"`

	// RequestTimeoutSeconds is the maximum duration of an LLM request.
	// +kubebuilder:default=600
	// +kubebuilder:validation:Minimum=1
	// +optional
	RequestTimeoutSeconds int32 `json:"requestTimeoutSeconds,omitempty"`
}

// PipelineReference identifies another pipeline resource in the same namespace.
type PipelineReference struct {
	// Name is the metadata.name of the referenced pipeline resource.
	// +kubebuilder:validation:MinLength=1
	Name string `json:"name"`
}

// WorkloadStatus captures status shared by the aggregate application resources.
type WorkloadStatus struct {
	// ObservedGeneration is the most recent generation reconciled by the controller.
	// +optional
	ObservedGeneration int64 `json:"observedGeneration,omitempty"`

	// Conditions summarize the current availability and reconciliation state.
	// +optional
	// +listType=map
	// +listMapKey=type
	Conditions []metav1.Condition `json:"conditions,omitempty"`

	// Endpoints contains operator-published addresses for pipeline entry points.
	// Internal component wiring is intentionally not exposed as desired state.
	// +optional
	Endpoints map[string]string `json:"endpoints,omitempty"`
}

// SecretSourceSpec selects credentials used directly by a BFF Deployment.
// +kubebuilder:validation:XValidation:rule="has(self.secretRef.name) && size(self.secretRef.name) > 0",message="secretRef.name is required"
type SecretSourceSpec struct {
	SecretRef corev1.LocalObjectReference `json:"secretRef"`
}

// SmartClientSpec configures server-side SMART OAuth; credentials never reach the UI.
type SmartClientSpec struct {
	// +optional
	Credentials *SecretSourceSpec `json:"credentials,omitempty"`
	// +optional
	IssAllowlist []string `json:"issAllowlist,omitempty"`
	// WriteTargetIssuers lists the SMART issuers whose patient ids are valid in
	// the configured FHIR target. Both the BFF and the fhir-server receive the
	// same value as ACP_WRITE_TARGET_ISSUERS. Leave empty when no SMART issuer
	// writes to the FHIR target; the write gate then refuses SMART approvals.
	// +optional
	WriteTargetIssuers []string `json:"writeTargetIssuers,omitempty"`
	// +optional
	RedirectURI string `json:"redirectURI,omitempty"`
	// +optional
	PublicOrigin string `json:"publicOrigin,omitempty"`
	// +optional
	Scopes string `json:"scopes,omitempty"`
	// +optional
	InternalFHIRBase string `json:"internalFHIRBase,omitempty"`
}

// PipelineSecuritySpec configures application-key generation and opt-in local files.
// Neither option provisions external LLM, object-store, or SMART credentials.
type PipelineSecuritySpec struct {
	// ManagedSecrets creates missing namespace-shared bootstrap-compatible Secrets.
	// Defaults to true. Set false to supply application Secrets externally.
	// Existing Secrets and explicit custom references are never overwritten.
	// +kubebuilder:default=true
	// +optional
	ManagedSecrets *bool `json:"managedSecrets,omitempty"`
	// LocalCredentialFiles copies scoped credentials through
	// NON-SECRET OpenShell provider config into files and process environments.
	// Defaults to false; set true only to opt into this non-secret delivery exception.
	// Experimental; use only with synthetic data in a trusted gateway workspace.
	// +kubebuilder:default=false
	// +optional
	LocalCredentialFiles *bool `json:"localCredentialFiles,omitempty"`
}
