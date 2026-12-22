# CareWright operator

The operator deploys the CPG Ingester and Care Plan Writer pipelines on OpenShift. It creates OpenShell sandboxes for backend components, Kubernetes Deployments and Services for the BFFs and UIs, UI Routes, and SonataFlow workflows. The [detailed end-to-end guide](docs/openshift-e2e.md) covers recovery and troubleshooting; this README is a concise walkthrough using the validated development configuration.

The UI exposure layer also supports standard Kubernetes HTTPS Ingress, optional
base-domain hostname generation, and cert-manager certificate provisioning. Route
and Certificate watches are enabled only when their APIs exist. See
[UI exposure configuration and limits](docs/ui-exposure.md). This does not yet
establish full Kubernetes workload compatibility; the walkthrough below remains
the validated OpenShift path.

Run the commands below from the **CareWright monorepo root**. They target `jrao-carewright`; to use another namespace, copy the [operator overlay](config/overlays/jrao-carewright) and change its namespace, `WATCH_NAMESPACE`, and namespace-qualified service URLs before applying it. Keep this operator-managed path separate from the component `deploy/` scripts in the same namespace. You need `oc` logged in with cluster-admin access, plus `helm`, `jq`, `curl`, `openssl`, a default StorageClass, and OpenShift OVN-Kubernetes. This walkthrough explicitly retains development MinIO storage and an unauthenticated, cluster-internal OpenShell gateway; do not use it for production or real patient data.

## 1. Install the prerequisites

Keep your Enmaas API key in a local file **outside the repository**. Pass its absolute path, not the key itself:

```sh
ARTIFACT_STORE_BACKEND=minio \
OPENSHELL_DEV_INSECURE=1 \
LLM_ORIGIN=https://api.enmaas.devshift.net \
LLM_MODEL=gpt-6-sol \
LLM_API_KEY_FILE=/absolute/path/to/enmaas-api-key \
carewright-operator/scripts/bootstrap-prerequisites.sh --namespace jrao-carewright
```

The explicit `ARTIFACT_STORE_BACKEND=minio` above matches the existing overlay
and is also the default on both Kubernetes and OpenShift. ODF/NooBaa is opt-in
with `ARTIFACT_STORE_BACKEND=odf`; it requires an existing healthy ODF/MCG
installation and has not yet been live-validated on OpenShift. It creates a
dedicated account for both buckets and prints different S3 URL/profile/Secret
inputs. Update both pipeline CRs before applying them; no data migration or
manifest rewrite is automatic. See
[storage backend selection](docs/bootstrap-prerequisites.md#storage-backend-selection).

With the MinIO override, the script creates or reuses the namespace, Agent Sandbox and SonataFlow operators, SonataFlowPlatform, MinIO and its `cpg-artifacts` and `cpg-phi` buckets, the OpenShell gateway and service proxy, credential Secrets, and the OpenShell provider profiles. It waits for the prerequisites and prints their URLs and Secret names. It does **not** install the CareWright operator or create pipeline CRs. See the [bootstrap reference](docs/bootstrap-prerequisites.md) for overrides and rerun behavior.

The bootstrap also accepts an explicitly targeted Kubernetes cluster, with
OpenShift-only SCC/OLM/registry steps guarded or replaced by a supplied SonataFlow
installer. Fresh manifest installs select SonataFlow controller images from the
cluster's Linux node architecture and pin controller scheduling accordingly;
OpenShift OLM remains vendor-managed. See [Kubernetes prerequisites](docs/bootstrap-prerequisites.md#kubernetes--kind-prerequisites-example).
For the operator UI, configure [HTTPS Ingress exposure](docs/ui-exposure.md)
with a hostname or base domain and existing TLS Secret or cert-manager issuer.
This is **not yet full Kind deployment validation**: actual workloads, browser
access, and end-to-end pipeline execution still need a live cluster test. The
OpenShift walkthrough below remains unchanged.

`LLM_ORIGIN` must be a bare origin, without `/v1`. Its host and port must match the OpenShell `carewright-openai` profile and `spec.llm.url` in **both** pipeline CRs. `LLM_MODEL` is a bootstrap hint; set the model in both CRs too. The key is stored in the namespace Secret `carewright-llm-credentials`, not in a CR or component environment variable.

## 2. Install the CRDs and operator

```sh
oc apply -k carewright-operator/config/crd
oc apply -k carewright-operator/config/overlays/jrao-carewright
oc -n jrao-carewright rollout status deployment/carewright-operator-controller-manager --timeout=5m
```

Wait for `deployment/carewright-operator-controller-manager` to become available before creating pipeline CRs. The overlay scopes its controllers to `jrao-carewright` with `WATCH_NAMESPACE`. At this point, the CRDs and operator should be present; pipeline sandboxes and workflows will appear only after the next steps.

## 3. Create the CPG Ingester

Apply the [complete CPGIngester manifest](config/overlays/jrao-carewright/cpgingester.yaml):

```sh
oc apply -f carewright-operator/config/overlays/jrao-carewright/cpgingester.yaml
```

Its key settings look like this (the checked-in manifest includes additional component options):

```yaml
apiVersion: apps.carewright.io/v1alpha1
kind: CPGIngester
metadata:
  name: cpg-ingester
  namespace: jrao-carewright
spec:
  sandbox:
    gateway:
      endpoint: http://jrao-carewright-openshell.jrao-carewright.svc.cluster.local:8080
      insecure: true
    workspace: default
  artifactStore:
    url: http://minio.jrao-carewright.svc.cluster.local:9000
    artifactBucket: cpg-artifacts
    phiBucket: cpg-phi
    credentials:
      type: carewright-minio
      secretRef:
        name: carewright-artifact-credentials
  llm:
    url: https://api.enmaas.devshift.net
    model: gpt-6-sol
    requestTimeoutSeconds: 600
    credentials:
      type: carewright-openai
      secretRef:
        name: carewright-llm-credentials
  carePlanWriterRef:
    name: care-plan-writer
  ingestion:
    image: quay.io/carewright/cpg-ingester-ingestion:latest
  llmAnalysis:
    image: quay.io/carewright/cpg-ingester-llm:latest
  assembly:
    image: quay.io/carewright/cpg-ingester-assembly:latest
  delivery:
    image: quay.io/carewright/cpg-ingester-delivery:latest
  bff:
    image: quay.io/carewright/cpg-ingester-bff:latest
  ui:
    image: quay.io/carewright/cpg-ingester-ui:latest
```

The operator creates the ingester's SandboxRequests, SonataFlow workflow, BFF/UI Deployments and Services, and UI Route. `carePlanWriterRef` can resolve after the writer is created in step 4, but do not start an ingestion run until both pipelines are available.

With BPMN-capable component images, process items in a CPG also produce automation templates. The creator, validator, and reviewer run inside the existing `llm-analysis` sandbox; they do not require a new CR or sandbox. The operator's embedded workflow forwards the previous analysis/generation results and automation review data needed by those components. Engine preflight remains optional and disabled when `BPMN_PREFLIGHT_URL` is unset.

## 4. Create the Care Plan Writer

Apply the [complete CarePlanWriter manifest](config/overlays/jrao-carewright/careplanwriter.yaml):

```sh
oc apply -f carewright-operator/config/overlays/jrao-carewright/careplanwriter.yaml
```

It uses the same gateway, artifact store, and LLM credentials, and also configures the embedding endpoint in `spec.llmReasoning.embedding`. The operator creates its SandboxRequests, SonataFlow workflow, BFF/UI resources, and UI Route. Change endpoint, model, or bucket settings in **both** manifests if you customized the bootstrap; do not edit the generated children.

The writer BFF receives published BPMN templates through the existing ingester notification, registers them with its decision-engine service, and reloads published artifacts when the BFF starts. The operator's writer workflow passes a stable `careplan_id` through bundle generation and FHIR approval. The separate automation receiver is not deployed by this operator; approved plans can still be stored without publication to that service.

The operator adds outbound access to `rxnav.nlm.nih.gov:443` only for the
FHIR-generation sandbox, which uses the public RxNorm API to verify medication
codes. This is a declarative host/port allowance, not unrestricted internet
access; existing OpenShell policy enforcement remains enabled. No RxNav
credential provider is required. Network failures leave affected codes marked
as unverifiable rather than verified. Other terminology endpoints are not added
by this rule.

To show BPMN and DMN in Trisotech DES viewers instead of bpmn.io and dmn-js, set
`spec.ui.extraEnv.TRISOTECH_DES_URL` (a plain `https://` URL) on both CRs. See
[BPMN and DMN viewer](../deploy/README.md#bpmn-and-dmn-viewer-trisotech-des) for the DES-side
requirements.

## 5. Check the generated resources

```sh
oc -n jrao-carewright get cpgingester,careplanwriter,sandboxrequest,sonataflow
oc -n jrao-carewright get route cpg-ingester-ui care-plan-writer-ui
oc -n jrao-carewright get deployment/minio,statefulset/jrao-carewright-openshell
```

The ingester and writer CR status report component readiness and generated endpoints. A Ready CR means its components are available, **not** that a pipeline run completed. Investigate any failed component before treating a deployment as ready; the [detailed guide](docs/openshift-e2e.md) notes a known writer MCP image failure.

## 6. Run a synthetic end-to-end test

Forward the ingester BFF and upload the repository's synthetic guideline from another terminal:

```sh
oc -n jrao-carewright port-forward service/cpg-ingester-bff 18081:80
```

```sh
curl -fsS -F 'pdf=@cpg-ingester/data/synthetic-hypertension-cpg.pdf;type=application/pdf' \
  http://127.0.0.1:18081/api/v1/upload
```

Open the `cpg-ingester-ui` Route from step 5 and submit the manifest/artifact review gates. The upload response contains a `runId`; poll `GET /api/v1/runs/<runId>` until it reports `completed`. That delivers the guideline to Care Plan Writer. Then use the [writer smoke-test commands](docs/openshift-e2e.md#3-run-the-synthetic-cpg-to-careplan-smoke-test) to submit the synthetic IPS bundle, complete its review gate in the `care-plan-writer-ui` Route, and verify a completed run with a `careplanId`.

For upgrades and failures—including provider endpoint mismatches and image tag behavior—use the [detailed guide](docs/openshift-e2e.md). Delete pipeline CRs before removing the operator or gateway so the SandboxRequest finalizers can clean up sandboxes and providers.

## Local development

The operator uses the independently released `github.com/ai-openshell/sdk-go` module, pinned to `v0.1.9` in `go.mod`. SDK updates do not upgrade an existing OpenShell gateway or change the bootstrap gateway version. Validate gateway compatibility separately before upgrading a deployment; the SDK migration alone is not a claim of live-cluster compatibility. Local and CI lint use the same Go-1.26-capable golangci-lint version.

Go 1.26+ is required. From `carewright-operator/`, run `make test` or `make run` against a cluster with prerequisites installed. Set `WATCH_NAMESPACE` when running a local controller so it does not reconcile unrelated namespaces. Use `go run ./cmd/main.go --controllers=sandboxrequest` to run only the SandboxRequest controller. The operator image is published by [the build workflow](../.github/workflows/publish-operator-image.yml) on changes to `carewright-operator/**` on `main`. The workflow can also be dispatched with a PR number or from a branch to publish a `pr-<PR-number>-<short-sha>` or `branch-<branch-name>-<short-sha>` pre-merge image; these runs do not update `latest`.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](../LICENSE).

## Application sessions and credentials

Application-key generation is **enabled by default**; local provider files are
**disabled unless explicitly opted into** with
`spec.security.localCredentialFiles: true`. The synthetic `jrao-carewright`
pipeline manifests opt in explicitly. Set `spec.security.managedSecrets: false`
to supply application keys externally. Provider files expose selected keys through
a **NON-SECRET** config channel and require review before use. Without them,
provide another local credential delivery mechanism; key generation alone does
not make keys available for local validation. See
[Managed application security](docs/managed-application-security.md) for defaults,
migration, ownership, rotation, and production-security gates.


By default, the operator creates missing built-in application Secrets (`carewright-service-tokens`, `carewright-approval-signing-key`, `carewright-session-signing-key`, and `carewright-ingester-signing-key`) and preserves existing values. Bootstrap defers their creation by default; set `OPERATOR_MANAGED_SECURITY=0` for the legacy script-generation path. Explicit custom Secret names must already exist. It imports credential-only `carewright-service-tokens` and `carewright-approval-signing` OpenShell profiles, granting no endpoint access. Both pipelines reference `spec.serviceTokens`. Writer alone references `spec.approvalSigning` and `spec.sessionSigning`; ingester uses `spec.signing`. Browser signing fields contain plain Secret references. Validate these profiles against the installed gateway before deploying; local gateway validation and cluster runtime probes are not substitutes for each other.

Writer `spec.smart` supplies Secret-backed credentials (`SMART_CLIENT_ID`, `SMART_CLIENT_SECRET`), issuer allowlist, exact public origin/redirect URI, scopes, and optional internal FHIR base. Set `spec.smart.writeTargetIssuers` to the issuers whose patient ids are valid in `spec.fhirTarget.url`; the operator derives `ACP_WRITE_TARGET_ISSUERS` from it for both the BFF and the fhir-server sandbox. Without it, SMART approvals are refused (`issuer-not-write-target` / `destination-mismatch`), and the controller reports `WriteTargetConfigured=False` with a `NoWriteTargetIssuers` warning event. This is a required upgrade step for existing operator-managed CarePlanWriters that already use `spec.smart`. Medplum must register the UI Route's `/api/v1/launch` and `/api/v1/launch/callback` paths. Backend secrets never enter the UI. The BFF receives individual Secret keys; only the FHIR publication sandbox receives the signing provider. Workflow pods receive token references, and callback components receive the workflow origin. Reconcile uses a single BFF replica and Recreate updates; custom BFF commands must retain one worker and disable access logging.

From the repository root, run `carewright-operator/scripts/ingester-launch-link.sh <namespace> <cpgingester-name>` to mint an operator session link. Its token remains in the pod; the printed URL is a ten-minute, single-use bearer credential. Sign out from the UI to revoke the session. Run `tests/security/access-matrix.sh` for deployment boundaries and record the manual clinician launch/review/logout path. See the root `docs/security.md` for the full access/secret inventory and accepted gaps.

Writer security references are `spec.serviceTokens`, `spec.approvalSigning` and `spec.sessionSigning`; ingester references are `spec.serviceTokens` and `spec.signing`. The browser signing fields and `spec.smart.credentials` contain a plain `secretRef` without a provider type. Set `spec.smart.publicOrigin` to the writer UI origin before reconciliation. See [security configuration and credential gate](../docs/security.md#deployment-configuration-and-credential-gate).
