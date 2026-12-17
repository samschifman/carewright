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
	"maps"
	"strconv"
	"strings"
	"time"

	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	networkingv1 "k8s.io/api/networking/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	meta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/client-go/tools/record"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/handler"
	logf "sigs.k8s.io/controller-runtime/pkg/log"
	"sigs.k8s.io/controller-runtime/pkg/reconcile"

	appsv1alpha1 "carewright.io/carewright-operator/api/v1alpha1"
)

// CarePlanWriterReconciler reconciles a CarePlanWriter object
type CarePlanWriterReconciler struct {
	exposureOptions uiExposureOptions
	client.Client
	Scheme   *runtime.Scheme
	Recorder record.EventRecorder
}

const (
	writeTargetConditionType   = "WriteTargetConfigured"
	noWriteTargetIssuersReason = "NoWriteTargetIssuers"
)

// +kubebuilder:rbac:groups=apps.carewright.io,resources=careplanwriters,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups=apps.carewright.io,resources=careplanwriters/status,verbs=get;update;patch
// +kubebuilder:rbac:groups=apps.carewright.io,resources=careplanwriters/finalizers,verbs=update
// +kubebuilder:rbac:groups=apps.carewright.io,resources=sandboxrequests,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups=sonataflow.org,resources=sonataflows,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups=aistor.min.io,resources=objectstores,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups="",resources=configmaps;secrets,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups="",resources=services,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups="",resources=events,verbs=create;patch
// +kubebuilder:rbac:groups=apps,resources=deployments,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups=networking.k8s.io,resources=networkpolicies,verbs=get;list;watch;delete
// +kubebuilder:rbac:groups=agents.x-k8s.io,resources=sandboxes,verbs=get;list;watch
// +kubebuilder:rbac:groups=networking.k8s.io,resources=ingresses,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups=cert-manager.io,resources=certificates,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups=route.openshift.io,resources=routes,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups=route.openshift.io,resources=routes/custom-host,verbs=create;update

// Reconcile manages sandboxed processing components and regular UI/BFF Deployments.
func (r *CarePlanWriterReconciler) Reconcile(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	log := logf.FromContext(ctx)

	var writer appsv1alpha1.CarePlanWriter
	if err := r.Get(ctx, req.NamespacedName, &writer); err != nil {
		if apierrors.IsNotFound(err) {
			return ctrl.Result{}, nil
		}
		return ctrl.Result{}, err
	}

	exposureConfig, err := resolveUIExposure(&writer, writer.Spec.Exposure, r.exposureOptions.RoutesAvailable)
	if err != nil {
		return ctrl.Result{}, reportUIExposureFailure(ctx, r.Client, &writer, err)
	}

	if exposureConfig.Certificate != nil && !r.exposureOptions.CertificatesAvailable {
		return ctrl.Result{}, reportUIExposureFailure(ctx, r.Client, &writer, fmt.Errorf("managed UI TLS requires cert-manager.io/v1 Certificate; install cert-manager and restart the operator"))
	}

	artifactStore, err := reconcileArtifactStore(ctx, r.Client, &writer, writer.Spec.ArtifactStore)
	if err != nil {
		return ctrl.Result{}, err
	}
	effective := writer.DeepCopy()
	effective.Spec.ArtifactStore = artifactStore.Spec
	if err := preparePipelineSecurity(ctx, r.Client, effective); err != nil {
		return ctrl.Result{}, reportPipelineSecurityFailure(ctx, r.Client, &writer, err)
	}

	knownEndpoints, err := componentServiceURLs(ctx, r.Client, &writer)
	if err != nil {
		return ctrl.Result{}, err
	}
	knownEndpoints["bff"] = bffServiceURL(&writer)

	template := pipelineWorkflowTemplate{
		WorkflowYAML: carePlanWriterWorkflowYAML,
		PropsYAML:    carePlanWriterPropsYAML,
		Replacements: map[string]string{
			"http://acp-patient-data:8080":    "patient-data",
			"http://acp-llm-reasoning:8080":   "llm-reasoning",
			"http://acp-decision-engine:8080": "decision-engine",
			"http://acp-fhir-generation:8080": "fhir-generation",
			"http://acp-fhir-server:8080":     "fhir-server",
			"http://acp-bff:8080":             "bff",
		},
	}
	components := carePlanWriterComponents(effective, knownEndpoints)
	workflow, err := reconcilePipelineWorkflow(ctx, r.Client, r.Scheme, effective, template, knownEndpoints, len(components)+1)
	if err != nil {
		return ctrl.Result{}, err
	}
	if !workflow.Ready {
		return ctrl.Result{RequeueAfter: 2 * time.Second}, nil
	}
	components = carePlanWriterComponents(effective, knownEndpoints)

	summary, err := reconcileComponentSandboxes(ctx, r.Client, r.Scheme, effective, effective.Spec.Sandbox, workflow.URL, components)
	if err != nil {
		return ctrl.Result{}, err
	}
	exposure, err := reconcileUIExposure(ctx, r.Client, r.Scheme, &writer, writer.Spec.UI, exposureConfig, r.exposureOptions)
	if err != nil {
		return ctrl.Result{}, reportUIExposureFailure(ctx, r.Client, &writer, err)
	}
	effective.Status.Endpoints = maps.Clone(effective.Status.Endpoints)
	if effective.Status.Endpoints == nil {
		effective.Status.Endpoints = map[string]string{}
	}
	effective.Status.Endpoints["ui"] = exposure.URL

	bff, err := reconcileBFFDeployment(ctx, r.Client, r.Scheme, effective, carePlanWriterBFFComponent(effective, summary.Endpoints, workflow.URL), effective.Spec.ArtifactStore)
	if err != nil {
		return ctrl.Result{}, err
	}
	summary.Desired++
	summary.Endpoints["bff"] = bff.URL
	if bff.Ready {
		summary.Ready++
	}
	workflow, err = reconcilePipelineWorkflow(ctx, r.Client, r.Scheme, effective, template, summary.Endpoints, summary.Desired)
	if err != nil {
		return ctrl.Result{}, err
	}
	before := writer.DeepCopy()
	markPipelineSecurityReady(&writer)
	writer.Status.ObservedGeneration = writer.Generation
	writer.Status.Endpoints = maps.Clone(summary.Endpoints)
	if artifactStore.URL != "" {
		writer.Status.Endpoints["artifactStore"] = artifactStore.URL
	}
	if workflow.Created {
		writer.Status.Endpoints["workflow"] = workflow.URL
	}
	if exposure.URL != "" {
		writer.Status.Endpoints["ui"] = exposure.URL
	}
	meta.SetStatusCondition(&writer.Status.Conditions, metav1.Condition{
		Type:               "Accepted",
		Status:             metav1.ConditionTrue,
		ObservedGeneration: writer.Generation,
		Reason:             "SpecAccepted",
		Message:            "The CarePlanWriter components have been reconciled",
	})
	setPipelineReadyCondition(&writer.Status.Conditions, writer.Generation, summary, workflow)
	exposure.Ready = exposure.Ready && bff.Ready
	setUIExposureCondition(&writer.Status.Conditions, writer.Generation, exposure)
	setWriteTargetCondition(&writer.Status.Conditions, writer.Generation, writer.Spec.Smart)
	r.warnNoWriteTarget(&writer, before.Status.Conditions)
	if err := r.Status().Patch(ctx, &writer, client.MergeFrom(before)); err != nil {
		return ctrl.Result{}, err
	}

	log.Info("reconciled CarePlanWriter components", "generation", writer.Generation, "ready", summary.Ready, "desired", summary.Desired)

	if exposure.URL == "" || !exposure.Ready {
		return ctrl.Result{RequeueAfter: 2 * time.Second}, nil
	}
	return ctrl.Result{}, nil
}

func setWriteTargetCondition(conditions *[]metav1.Condition, generation int64, smart *appsv1alpha1.SmartClientSpec) {
	if smart == nil {
		meta.RemoveStatusCondition(conditions, writeTargetConditionType)
		return
	}
	condition := metav1.Condition{
		Type:               writeTargetConditionType,
		Status:             metav1.ConditionTrue,
		ObservedGeneration: generation,
		Reason:             "WriteTargetIssuersSet",
		Message:            "SMART write-target issuers are configured for the BFF and fhir-server",
	}
	if len(smart.WriteTargetIssuers) == 0 {
		condition.Status = metav1.ConditionFalse
		condition.Reason = "NoWriteTargetIssuers"
		condition.Message = "spec.smart is configured without spec.smart.writeTargetIssuers; SMART approvals will be refused until it is set"
	}
	meta.SetStatusCondition(conditions, condition)
}

// warnNoWriteTarget emits the NoWriteTargetIssuers warning only when the
// WriteTargetConfigured condition has just transitioned to False, so repeated
// reconciles do not spam the API server.
func (r *CarePlanWriterReconciler) warnNoWriteTarget(writer *appsv1alpha1.CarePlanWriter, before []metav1.Condition) {
	if r.Recorder == nil {
		return
	}
	current := meta.FindStatusCondition(writer.Status.Conditions, writeTargetConditionType)
	if current == nil || current.Status != metav1.ConditionFalse || current.Reason != noWriteTargetIssuersReason {
		return
	}
	previous := meta.FindStatusCondition(before, writeTargetConditionType)
	if previous != nil && previous.Status == metav1.ConditionFalse && previous.Reason == noWriteTargetIssuersReason {
		return
	}
	r.Recorder.Eventf(writer, corev1.EventTypeWarning, noWriteTargetIssuersReason,
		"spec.smart is configured without spec.smart.writeTargetIssuers; SMART approvals will be refused until it is set")
}

// SetupWithManager sets up the controller with the Manager.
func (r *CarePlanWriterReconciler) SetupWithManager(mgr ctrl.Manager) error {
	routesAvailable, err := hasRouteAPI(mgr.GetRESTMapper())
	if err != nil {
		return err
	}
	certificatesAvailable, err := hasExposureAPI(mgr.GetRESTMapper(), certificateGVK)
	if err != nil {
		return err
	}
	r.exposureOptions = uiExposureOptions{RoutesAvailable: routesAvailable, CertificatesAvailable: certificatesAvailable, SecretReader: mgr.GetAPIReader()}
	r.Recorder = mgr.GetEventRecorderFor("careplanwriter")
	controller := ctrl.NewControllerManagedBy(mgr).
		For(&appsv1alpha1.CarePlanWriter{}).
		Watches(&corev1.Secret{}, handler.EnqueueRequestsFromMapFunc(func(ctx context.Context, object client.Object) []reconcile.Request {
			return pipelinesForSecuritySecret(ctx, r.Client, object, true)
		})).
		Owns(&appsv1alpha1.SandboxRequest{}).
		Owns(sonataFlowObject()).
		Owns(&corev1.ConfigMap{}).
		Owns(&corev1.Service{}).
		Owns(&appsv1.Deployment{}).
		Owns(&networkingv1.Ingress{}).
		Named("careplanwriter")
	if routesAvailable {
		controller = controller.Owns(routeObject())
	}
	if certificatesAvailable {
		controller = controller.Owns(certificateObject())
	}
	return controller.Complete(r)
}

func carePlanWriterComponents(writer *appsv1alpha1.CarePlanWriter, endpoints map[string]string) []sandboxComponent {
	artifactEnv, externalArtifactProvider := artifactStoreInputs(writer.Spec.ArtifactStore)
	var artifactSource *appsv1alpha1.ProviderSourceSpec
	if writer.Spec.ArtifactStore != nil {
		artifactSource = writer.Spec.ArtifactStore.Credentials
	}
	artifactProvider, artifactRegistration := managedProvider(writer, "artifact", externalArtifactProvider, artifactSource)
	artifactAccess := artifactStoreNetworkAccess(artifactEnv["ARTIFACT_STORE_URL"], artifactProvider)
	observabilityEnv := observabilityInputs(writer.Spec.Observability)
	llmEnv, externalLLMProvider := llmInputs(writer.Spec.LLM)
	var llmSource *appsv1alpha1.ProviderSourceSpec
	if writer.Spec.LLM != nil {
		llmSource = writer.Spec.LLM.Credentials
	}
	llmProvider, llmRegistration := managedProvider(writer, "llm", externalLLMProvider, llmSource)
	inferenceAccess := networkAccessForURL("inference", llmEnv["LITELLM_URL"])
	// FHIR generation verifies medication codes using the public RxNorm API.
	rxnavAccess := networkAccessForURL("rxnav", "https://rxnav.nlm.nih.gov")
	baseEnv := mergedEnv(artifactEnv, observabilityEnv)

	pythonEnv := func(spec appsv1alpha1.PythonComponentSpec) map[string]string {
		env := mergedEnv(baseEnv, nil)
		setIfNotEmpty(env, "PYTHONPATH", spec.PythonPath)
		return env
	}
	llmPythonEnv := func(spec appsv1alpha1.PythonComponentSpec) map[string]string {
		env := pythonEnv(spec)
		return mergedEnv(env, llmEnv)
	}

	decisionServiceURL := endpoints["decision-service"]
	decisionEngineURL := endpoints["decision-engine"]
	fhirServerURL := endpoints["fhir-server"]
	decisionServiceAccess := networkAccessForURL("decision-service", decisionServiceURL)
	decisionEngineAccess := networkAccessForURL("decision-engine", decisionEngineURL)
	fhirServerAccess := networkAccessForURL("fhir-server", fhirServerURL)
	reasoningEnv := llmPythonEnv(writer.Spec.LLMReasoning.PythonComponentSpec)
	setIfNotEmpty(reasoningEnv, "DECISION_ENGINE_URL", decisionEngineURL)
	embeddingProvider := ""
	var embeddingRegistration *appsv1alpha1.SandboxProviderRegistration
	var embeddingAccess []appsv1alpha1.SandboxNetworkAccessSpec
	if embedding := writer.Spec.LLMReasoning.Embedding; embedding != nil {
		setIfNotEmpty(reasoningEnv, "EMBEDDING_PROVIDER", embedding.Provider)
		setIfNotEmpty(reasoningEnv, "EMBEDDING_MODEL", embedding.Model)
		setIfNotEmpty(reasoningEnv, "EMBEDDING_BASE_URL", embedding.URL)
		embeddingProvider = embedding.CredentialsProvider
		embeddingProvider, embeddingRegistration = managedProvider(writer, "embedding", embeddingProvider, embedding.Credentials)
		embeddingAccess = networkAccessForURL("embedding", embedding.URL)
	}

	decisionEnv := pythonEnv(writer.Spec.DecisionEngine)
	setIfNotEmpty(decisionEnv, "KOGITO_URL", decisionServiceURL)

	fhirGenerationEnv := llmPythonEnv(writer.Spec.FHIRGeneration)
	if transparency := writer.Spec.AITransparency; transparency != nil {
		fhirGenerationEnv["ACP_CAPTURE_PROMPTS"] = strconv.FormatBool(transparency.CapturePrompts)
		setIfNotEmpty(fhirGenerationEnv, "LLM_MODEL_CARD_URL", transparency.ModelCardURL)
	}

	fhirEnv := pythonEnv(writer.Spec.FHIRServer)
	if smart := writer.Spec.Smart; smart != nil {
		setIfNotEmpty(fhirEnv, "ACP_WRITE_TARGET_ISSUERS", strings.Join(smart.WriteTargetIssuers, ","))
	}
	fhirProvider := ""
	var fhirRegistration *appsv1alpha1.SandboxProviderRegistration
	var fhirTargetAccess []appsv1alpha1.SandboxNetworkAccessSpec
	if target := writer.Spec.FHIRTarget; target != nil {
		setIfNotEmpty(fhirEnv, "FHIR_SERVER_URL", target.URL)
		fhirProvider = target.CredentialsProvider
		fhirProvider, fhirRegistration = managedProvider(writer, "fhir", fhirProvider, target.Credentials)
		fhirTargetAccess = networkAccessForURL("fhir-target", target.URL)
	}
	if transparency := writer.Spec.AITransparency; transparency != nil && transparency.Reviewer != nil {
		reviewer := transparency.Reviewer
		setIfNotEmpty(fhirEnv, "ACP_REVIEWER_DISPLAY", reviewer.Display)
		setIfNotEmpty(fhirEnv, "ACP_REVIEWER_REFERENCE", reviewer.Reference)
		setIfNotEmpty(fhirEnv, "ACP_REVIEWER_ID_SYSTEM", reviewer.IdentifierSystem)
		setIfNotEmpty(fhirEnv, "ACP_REVIEWER_ID_VALUE", reviewer.IdentifierValue)
	}

	mcpEnv := llmPythonEnv(writer.Spec.MCP)
	setIfNotEmpty(mcpEnv, "KOGITO_URL", decisionServiceURL)
	setIfNotEmpty(mcpEnv, "FHIR_SERVER_URL", fhirServerURL)
	decisionServiceEnv := map[string]string{}
	setIfNotEmpty(decisionServiceEnv, "JAVA_OPTS_APPEND", writer.Spec.DecisionService.JavaOptions)

	return []sandboxComponent{
		{Name: "patient-data", Port: 8080, Spec: writer.Spec.PatientData.ComponentSpec, Command: pythonServiceCommand("acp_writer.services.patient_data:app", "8080"), Env: pythonEnv(writer.Spec.PatientData), Providers: []string{artifactProvider}, Registrations: providerRegistrations(artifactRegistration), NetworkAccess: artifactAccess},
		{Name: "llm-reasoning", Port: 8080, Spec: writer.Spec.LLMReasoning.ComponentSpec, Command: pythonServiceCommand("acp_writer.services.llm_reasoning:app", "8080"), Env: reasoningEnv, Providers: []string{artifactProvider, llmProvider, embeddingProvider}, Registrations: providerRegistrations(artifactRegistration, llmRegistration, embeddingRegistration), NetworkAccess: combinedNetworkAccess(artifactAccess, inferenceAccess, embeddingAccess, decisionEngineAccess)},
		{Name: "decision-engine", Port: 8080, Spec: writer.Spec.DecisionEngine.ComponentSpec, Command: pythonServiceCommand("acp_writer.services.decision_engine:app", "8080"), Env: decisionEnv, Providers: []string{artifactProvider}, Registrations: providerRegistrations(artifactRegistration), NetworkAccess: combinedNetworkAccess(artifactAccess, decisionServiceAccess)},
		{Name: "fhir-generation", Port: 8080, Spec: writer.Spec.FHIRGeneration.ComponentSpec, Command: pythonServiceCommand("acp_writer.services.fhir_generation:app", "8080"), Env: fhirGenerationEnv, Providers: []string{artifactProvider, llmProvider}, Registrations: providerRegistrations(artifactRegistration, llmRegistration), NetworkAccess: combinedNetworkAccess(artifactAccess, inferenceAccess, rxnavAccess)},
		{Name: "fhir-server", Port: 8080, Spec: writer.Spec.FHIRServer.ComponentSpec, Command: pythonServiceCommand("acp_writer.services.fhir_server:app", "8080"), Env: fhirEnv, Providers: []string{artifactProvider, fhirProvider}, Registrations: providerRegistrations(artifactRegistration, fhirRegistration), NetworkAccess: combinedNetworkAccess(artifactAccess, fhirTargetAccess)},
		{Name: "mcp", Port: 8090, Spec: writer.Spec.MCP.ComponentSpec, Command: pythonServiceCommand("acp_writer.mcp_proxy:app", "8090"), Env: mcpEnv, Providers: []string{llmProvider}, Registrations: providerRegistrations(llmRegistration), NetworkAccess: combinedNetworkAccess(inferenceAccess, decisionServiceAccess, fhirServerAccess)},
		{Name: "decision-service", Port: 8081, Spec: writer.Spec.DecisionService.ComponentSpec, Command: []string{"java", "-jar", "/app/quarkus-run.jar"}, Env: decisionServiceEnv},
	}
}

func carePlanWriterBFFComponent(writer *appsv1alpha1.CarePlanWriter, endpoints map[string]string, workflowURL string) sandboxComponent {
	artifactEnv, _ := artifactStoreInputs(writer.Spec.ArtifactStore)
	env := mergedEnv(artifactEnv, observabilityInputs(writer.Spec.Observability))
	setIfNotEmpty(env, "PYTHONPATH", writer.Spec.BFF.PythonPath)
	if writer.Spec.ArtifactStore != nil {
		setIfNotEmpty(env, "MINIO_ENDPOINT", writer.Spec.ArtifactStore.URL)
	}
	env["SONATAFLOW_URL"] = workflowOriginURL(workflowURL)
	env["SONATAFLOW_WORKFLOW_NAME"] = workflowResourceName(writer)
	setIfNotEmpty(env, "LLM_REASONING_URL", endpoints["llm-reasoning"])
	setIfNotEmpty(env, "DECISION_ENGINE_URL", endpoints["decision-engine"])
	setIfNotEmpty(env, "FHIR_SERVER_URL", endpoints["fhir-server"])
	return sandboxComponent{Name: "bff", Port: 8080, Spec: writer.Spec.BFF.ComponentSpec, Command: pythonServiceCommand("acp_writer.services.bff:app", "8080"), Env: env}
}
