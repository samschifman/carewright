# Deploying CPG-to-ACP on OpenShift

This guide covers deploying the full CPG-to-ACP system to an OpenShift cluster with MaaS and OpenShell.

> **Deployment paths:** This guide describes the existing script/Helm-based deployment. The Kubernetes operator is maintained in [`carewright-operator/`](../carewright-operator/) and has a separate external-prerequisites bootstrap plus CR-based pipeline deployment path. For that path, follow the [operator end-to-end OpenShift guide](../carewright-operator/docs/openshift-e2e.md). Do not run both deployment paths in the same namespace; they would manage overlapping application resources.

> **Browser sessions and SMART launch need the operator path.** The scripts and Helm charts in this guide do not deliver the application credentials added for sessions and service-to-service calls: the per-receiver service tokens, the approval and session signing keys, and the writer's SMART settings (client credentials, issuer allowlist, public origin). Without them the script-deployed writer BFF cannot give a browser a session, so SMART launch from the mock EHR does not complete on this path. Those settings are wired only for the operator-managed pipelines (`spec.serviceTokens`, `spec.approvalSigning`, `spec.sessionSigning`, `spec.smart`); see [Track B application credentials](#track-b-application-credentials) and the [operator guide](../carewright-operator/docs/openshift-e2e.md). The script path is scheduled for retirement in favour of the operator ([release plan](../dev_docs/release-plan.md), A6).

## Prerequisites

Before deploying, ensure:

| Prerequisite | How to check |
|---|---|
| `oc` CLI installed and logged in | `oc whoami` |
| `helm` CLI installed | `helm version` |
| `envsubst` available | `which envsubst` (part of `gettext`) |
| `python3` available | `python3 --version` |
| `quay.io/carewright` push secret in namespace | `oc get secret carewright-quay-push-secret` |
| `openshell` CLI installed | `openshell --version` |
| MaaS gateway available | `oc get svc maas-default-gateway-openshift-default -n openshift-ingress` |

**Namespace name constraint:** the namespace name plus Helm release prefixes form Route hostnames, which are subject to a 63-character DNS label limit. The longest prefix is `cpg-mock-ehr-medplum-server-` (28 chars), so **keep namespace names under 35 characters**.

## MaaS Setup

MaaS (Model as a Service) provides governed LLM inference on OpenShift AI. The steps below describe the in-cluster MaaS option; use the EnMaaS alternative below when that gateway is unavailable. MaaS setup is **platform-level work outside the scope of this project** — work with your cluster administrator or platform team as needed.

### EnMaaS alternative

If the in-cluster MaaS controller or gateway is unavailable, deployments can use the OpenAI-compatible EnMaaS gateway instead. Skip the MaaS namespace-whitelist and `ExternalModel` setup below, and set the gateway origin, route segment, and model in `deploy/config/cluster.env`:

```bash
MAAS_GATEWAY_URL=https://api.enmaas.devshift.net
MAAS_ROUTE_SEGMENT=
LLM_MODEL_DEFAULT=<model-id-enabled-for-your-account>
```

Use the bare gateway origin without `/v1`; the LLM client adds `/v1` to its base URL. Put the EnMaaS API key in the existing `OPENAI_API_KEY` entry in `deploy/config/secrets.env`, then run `setup-secrets.sh` to update the `llm-credentials` Secret. The OpenShell policies allow the configured gateway hostname on HTTPS port 443. Confirm the gateway and selected model are reachable from a pod in the deployment namespace before deploying. Keep the key in the Secret; do not put it in `cluster.env`, a command line, or the evidence log.

### 1. Whitelist your namespace for MaaS inference

The MaaS gateway uses a Kubernetes `Gateway` resource with a namespace selector on its listener — only namespaces in the selector's `values` list can create `HTTPRoute` resources that the gateway will accept. Pods in non-whitelisted namespaces receive 403 responses.

A cluster-admin must edit the gateway to add your namespace:

```bash
oc edit gateway maas-default-gateway -n openshift-ingress
```

Add your namespace to the `values` list under `spec.listeners[].allowedRoutes.namespaces.selector`:

```yaml
spec:
  listeners:
  - name: http
    port: 80
    protocol: HTTP
    allowedRoutes:
      namespaces:
        from: Selector
        selector:
          matchExpressions:
          - key: kubernetes.io/metadata.name
            operator: In
            values:
            - openshift-ingress
            - redhat-ods-applications
            - <your-namespace>          # add this line
```

Changes take effect within seconds — no pod restart required.

**Verify whitelisting:**

```bash
# From a pod in your namespace (or via port-forward to the gateway):
curl -s -o /dev/null -w "%{http_code}" \
  http://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local:80/<route-segment>/v1/models

# 200 = whitelisted, 403 = not whitelisted, connection refused = gateway unreachable
```

> **Tip:** If you see 403 errors during deployment or pipeline runs and all CRs look correct, namespace whitelisting is the most common cause.

### 2. Create the provider API key secret

The `ExternalProvider` (next step) references a K8s Secret containing your upstream LLM provider's API key. Create it before applying the ExternalProvider CR:

```bash
oc create secret generic llm-credentials \
  --from-literal=LLM_API_KEY=<your-openai-api-key> \
  -n <your-namespace>
```

> **Note:** The cpg-to-acp deploy framework also creates this same `llm-credentials` secret via `setup-secrets.sh`. If you run `setup-secrets.sh` first (step 4 in the Quick Start below), this step is already done. Either way, the secret must exist before the ExternalProvider CR is applied.

### 3. Create an ExternalModel

An `ExternalModel` CR registers a specific model through a provider, making it available on the MaaS gateway. The CR combines the provider reference, credentials, and target model in a single resource.

```yaml
apiVersion: maas.opendatahub.io/v1alpha1
kind: ExternalModel
metadata:
  name: gpt-4o
  namespace: <your-namespace>
  labels:
    app.kubernetes.io/part-of: cpg-to-acp
spec:
  provider: openai
  endpoint: api.openai.com
  targetModel: gpt-4o                    # model name sent to the upstream provider
  credentialRef:
    name: openai-provider-key            # K8s Secret created in step 2
```

The model name in the gateway URL path matches the CR `metadata.name`. For example, the model above is accessible at `http://maas-default-gateway-...:80/gpt-4o/v1/chat/completions`.

### 4. Verify MaaS access

```bash
# Check the MaaS gateway service exists
oc get svc maas-default-gateway-openshift-default -n openshift-ingress

# Check your ExternalModel status
oc get externalmodels.maas.opendatahub.io -n <your-namespace>

# Test inference (from a pod in your namespace, or via port-forward)
curl -X POST \
  http://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local:80/<model-name>/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "<model-name>", "messages": [{"role": "user", "content": "Hello"}]}'
```

Replace `<model-name>` with the ExternalModel CR name (e.g. `gpt-4o`).

Once MaaS is verified, set the gateway URL and model in `deploy/config/cluster.env` (see [Configuration](#configuration) below):

```bash
MAAS_GATEWAY_URL=http://maas-default-gateway-openshift-default.openshift-ingress.svc.cluster.local:80
MAAS_ROUTE_SEGMENT=gpt-4o
LLM_MODEL_DEFAULT=gpt-4o
```

> **Port 80, not 443:** The MaaS gateway serves on port 80 (HTTP). The cpg-to-acp OpenShell network policies allow both ports 80 and 443 for LLM inference traffic. If you encounter connection failures from sandboxed pods, verify the port in your gateway URL matches the actual service port.

## Quick Start

```bash
# 1. Configure (one-time)
cp deploy/config/cluster.env.template deploy/config/cluster.env
# Edit cluster.env: set NAMESPACE, CLUSTER_DOMAIN, verify MaaS URLs

# 2. Create namespace
oc new-project <namespace>

# 3. Install the Quay robot push secret (one-time per namespace)
# See "Container Registry" below for how to obtain the secret from Quay.
oc apply -f /secure/path/carewright-quay-push-secret.yaml -n <namespace>

# 4. Provision OpenShell + SonataFlow (one-time per namespace, requires cluster-admin)
./deploy/setup/setup-openshell.sh --config deploy/config/cluster.env

# 5. Create application secrets (one-time)
cp deploy/config/secrets.env.template deploy/config/secrets.env
# Edit secrets.env: set OPENAI_API_KEY, MINIO_ROOT_PASSWORD, optionally Medplum creds
./deploy/setup/setup-secrets.sh --from-env deploy/config/secrets.env

# 6. Set up shared infrastructure (MinIO, router, MCP gateway)
./deploy/setup/setup-namespace.sh --config deploy/config/cluster.env

# 7. Deploy all components
#    This does not set up browser sessions or SMART launch for the writer;
#    see the note at the top of this guide.
./deploy/deploy-all.sh --config deploy/config/cluster.env

# 8. Verify
./deploy/verify-all.sh --config deploy/config/cluster.env --e2e
```

## Configuration

### `deploy/config/cluster.env`

Non-secret configuration. Template checked in; actual file gitignored.

| Variable | Description | Example |
|---|---|---|
| `NAMESPACE` | OpenShift project (max 35 chars) | `sschifma-cpg-to-acp` |
| `CLUSTER_DOMAIN` | Cluster domain for Route hostnames | `apps.rosa.agentic-mcp.jolf.p3.openshiftapps.com` |
| `SMART_WRITER_ORIGIN` | Used by `mock-EHR/deploy/deploy.sh` only (optional). The writer UI origin the mock EHR trusts for SMART launch: one value drives the SMART client the loader registers and the EHR authorization page's redirect allowlist. It configures the EHR side only; launch also needs a writer BFF configured with the same public origin and the SMART client credentials, which today means the operator-managed writer (`spec.smart`). Set it to that writer's UI route. Unset, it falls back to `https://acp-ui-<NAMESPACE>.<CLUSTER_DOMAIN>`, the script-deployed UI route, which cannot complete a launch | `https://care-plan-writer-ui-ns.apps.example.com` |
| `MAAS_GATEWAY_URL` | LLM gateway base URL (bare origin, no `/v1`) | `http://maas-default-gateway-...:80` or `https://api.enmaas.devshift.net` |
| `MAAS_ROUTE_SEGMENT` | Optional model path segment (leave empty for EnMaaS) | `gpt-5-6` |
| `LLM_MODEL_DEFAULT` | Model parameter in API payloads | `gpt-5.6-terra` |
| `ACP_WRITER_LLM_MODEL` | Override model for acp-writer (optional) | |
| `CPG_INGESTER_LLM_MODEL` | Override model for cpg-ingester (optional) | |
| `MLFLOW_TRACKING_URI` | MLflow tracking server | |
| `GIT_REPO` | Git repository for BuildConfigs | |
| `GIT_BRANCH` | Git branch to build from | `main` |
| `BUILD_TIMEOUT` | Build timeout in seconds (default 1200 = 20 min) | `1200` |
| `TRISOTECH_DES_URL` | Optional. Trisotech DES base URL for the BPMN and DMN viewers in the ingester and writer UIs; see [BPMN and DMN viewer](#bpmn-and-dmn-viewer-trisotech-des). Empty keeps bpmn.io/dmn-js | `https://<tenant>.trisotech.com` |

**Important:** All LLM URLs are bare origins/paths. `get_llm()` appends `/v1` automatically. Never include `/v1` in config values (it produces `/v1/v1`, a verified failure).

### BPMN and DMN viewer (Trisotech DES)

By default the ingester and writer UIs render BPMN with the embedded bpmn.io viewer, and the ingester renders DMN decision tables with dmn-js. Set `TRISOTECH_DES_URL` to a Trisotech Digital Enterprise Suite instance to show both in its viewers instead. Each UI's nginx serves the value as `/viewer-config.json` at startup, so published images need no rebuild. The UI POSTs the model XML unchanged as the multipart `model` field inside an embedded frame: BPMN to `<TRISOTECH_DES_URL>/modeler/bpmnviewer/`, DMN to `<TRISOTECH_DES_URL>/modeler/dmnviewer/`. DES lays out models without diagram information on import, and receives DMN 1.4 as-is (no conversion to 1.3 as for dmn-js).

| Deployment path | Where to set it |
|---|---|
| `deploy.sh` (Helm) | `TRISOTECH_DES_URL` in `cluster.env` → `pods.ui.env.trisotechUrl`; Helm rejects anything other than a plain `https://` URL |
| Operator | `spec.ui.extraEnv.TRISOTECH_DES_URL` on the `CPGIngester` and `CarePlanWriter` CRs |
| Local compose | `TRISOTECH_DES_URL` in the shell or `.env` before `podman compose up`; a local DES may use `http://localhost:<port>` |

Requirements on the DES instance:

- Users sign in to DES themselves; the request carries their DES session, not a Carewright credential.
- Before posting a model, the UI checks the DES session with a credentialed `GET <DES>/publicapi/login` (DES answers 200 either way; the response carries the user's email only when signed in). If signed out, the viewer shows a **Sign in** link that opens DES in a new tab, then loads the diagram on its own once the session exists. DES must allow the UI origins on `/publicapi` with credentialed CORS. If DES can't be reached, the viewer shows **Waiting for Trisotech Digital Enterprise Server…** and retries every 3 seconds. After about 30 seconds (DES down, untrusted certificate, CORS refused) it stops, posts nothing, and shows **Trisotech Digital Enterprise Server is not responding** with a **Try again** button. If DES answers with an unexpected response, the viewer posts anyway.
- DES must allow framing by the UI origins (`frame-ancestors`) and issue its session cookie with `SameSite=None; Secure`. Otherwise the browser does not send the session to the frame or the session check.
- BPMN and DMN XML leave the cluster for the DES instance. Writer BPMN can be patient-specific; configure only an instance approved for the data in the deployment.

### Secrets

Secrets are stored in K8s Secrets — never in config files, git, or command-line arguments.

LLM credentials are read from the environment by the LLM client factory in priority order: `LLM_API_KEY` (Helm), `LITELLM_API_KEY` (compose), then `OPENAI_API_KEY` (fallback). They must never be placed in pipeline state, because state is captured by MLflow tracing and LangGraph checkpoints. Keys exposed before this fix should be rotated, and pre-fix MLflow traces should be purged.

```bash
# Create/update secrets from a local file
./deploy/setup/setup-secrets.sh --from-env deploy/config/secrets.env

# Or interactively
./deploy/setup/setup-secrets.sh --interactive
```

| K8s Secret | Keys | Created by | Used by |
|---|---|---|---|
| `llm-credentials` | `LLM_API_KEY` | `setup-secrets.sh` | LLM-reasoning, llm-analysis, fhir-generation |
| `minio-credentials` | `MINIO_ROOT_USER/PASSWORD`, `ARTIFACT_STORE_ACCESS/SECRET_KEY` | `setup-secrets.sh` | MinIO, all service pods |
| `fhir-client-credentials` | `FHIR_CLIENT_ID`, `FHIR_CLIENT_SECRET` | `setup-secrets.sh` (optional) | fhir-server pod |
| `medplum-user-credentials` | `MEDPLUM_SUPERADMIN_PASSWORD`, `MEDPLUM_ADMIN_EMAIL/PASSWORD`, `MEDPLUM_PRACTITIONER_PASSWORD` | `setup-secrets.sh` (optional) | mock-EHR loader job |
| `smart-client-credentials` | `SMART_CLIENT_ID`, `SMART_CLIENT_SECRET` | mock-EHR loader job | Writer BFF environment only |

**Security notes:**
- `secrets.env` is gitignored and NOT allowlisted in gitleaks
- Helm pods inject secrets via `secretKeyRef` (never plain values in pod specs)
- OpenShell sandboxes receive secrets via `--env` at creation time (documented residual exposure — the values appear in the sandbox environment)
- Anyone with namespace access can read K8s Secrets via `oc get secret`

### Key rotation

Rotating a secret (e.g. the OpenAI API key) is a two-step process. There is no single command — OpenShell sandboxes bake secret values into their environment at creation time, so they must be recreated to pick up new values.

```bash
# 1. Update the K8s Secret
vi deploy/config/secrets.env                # edit the value(s) you're rotating
./deploy/setup/setup-secrets.sh --from-env deploy/config/secrets.env

# 2. Recreate sandboxes to pick up the new values
#    --skip-build avoids rebuilding images (only the secrets changed)
#    --tag <sha> must match the currently deployed image tag
acp-writer/deploy/deploy.sh --skip-build --tag <current-sha>
cpg-ingester/deploy/deploy.sh --skip-build --tag <current-sha>
```

**Why both steps are needed:**
- Helm pods use `secretKeyRef` and pick up new Secret values on pod restart (the deploy scripts trigger a rollout).
- OpenShell sandboxes receive secrets via `--env` at creation time. The old sandbox keeps the old value until it is deleted and recreated. `deploy.sh` tears down and recreates all sandboxes automatically.
- mock-EHR pods generally don't consume LLM/MinIO secrets directly, so they don't need restarting for most key rotations. If you rotated MinIO credentials, also re-run `mock-EHR/deploy/deploy.sh --skip-build --tag <sha>`.

## Deploying Components

### Deploy everything

```bash
./deploy/deploy-all.sh [--skip-build] [--skip-openshell] [--tag <sha>]
```

### Deploy one component

```bash
# Each component deploys independently
acp-writer/deploy/deploy.sh [--skip-build] [--skip-openshell] [--tag <sha>]
cpg-ingester/deploy/deploy.sh [--skip-build] [--skip-openshell] [--tag <sha>]
mock-EHR/deploy/deploy.sh [--skip-build] [--tag <sha>]
```

### Rollback

```bash
# Deploy a previous commit (one flag, no rebuild needed)
acp-writer/deploy/deploy.sh --skip-build --tag <old-sha>
```

## Container Registry

All container images are hosted on **quay.io/carewright**. This includes both project-built images (acp-writer, cpg-ingester, mock-EHR) and mirrored vendor images (postgres, redis, medplum, node, nginx). Using a single external registry makes images portable across clusters and available for local development without cluster access.

### Install the Quay robot push secret

OpenShift BuildConfigs need credentials to push project-built images to `quay.io/carewright`. The application secret setup script does **not** create this registry credential; install it separately in every deployment namespace and again after a `--full-wipe`.

1. Ask a `carewright` Quay organization administrator for a robot account with write access to the project-built image repositories.
2. In the Quay UI, open the `carewright` organization, select **Robot Accounts**, and download the robot account's **Kubernetes Secret**. If you cannot access the organization, ask an administrator to securely provide the downloaded manifest.
3. Set the downloaded manifest's `metadata.name` to `carewright-quay-push-secret`. BuildConfigs reference that exact name.
4. Apply the manifest to the target namespace:

   ```bash
   oc apply \
     -f /secure/path/carewright-quay-push-secret.yaml \
     -n <namespace>
   ```

5. Verify the secret type and the presence of its Docker configuration without printing the credential:

   ```bash
   oc get secret carewright-quay-push-secret \
     -n <namespace> \
     -o jsonpath='{.type}{"\n"}'
   # Expected: kubernetes.io/dockerconfigjson

   oc get secret carewright-quay-push-secret \
     -n <namespace> \
     -o jsonpath='{.data.\.dockerconfigjson}' \
     | grep -q . && echo "Quay credentials are present"
   ```

The downloaded YAML contains a registry credential. Store and transfer it securely, never commit it, and delete the local copy when it is no longer needed.

- **BuildConfigs** push to `quay.io/carewright` via `DockerImage` output (not ImageStreamTags). They require a push secret named `carewright-quay-push-secret` in the namespace.
- **Helm chart values** default to `quay.io/carewright` — deploy scripts no longer override `image.namespace` with the OpenShift namespace.
- **compose.yml** and **Containerfile base images** also pull from `quay.io/carewright`.

### GitHub Actions image publishing

The [image publishing workflow](../.github/workflows/publish-images.yml) builds changed components on pushes to `main` and publishes them to `quay.io/carewright` with the short commit SHA as the tag. A manual run builds all images. Configure the repository Actions variable `QUAY_USERNAME` with the robot username, the repository Actions secret `QUAY_TOKEN` with its token, and optionally the repository Actions variable `QUAY_NAMESPACE` with the target Quay namespace (the default is `carewright`). The robot needs write access to every image repository named in the workflow under that namespace. No registry credentials belong in the workflow file.

The workflow publishes six CPG Ingester images, nine ACP Writer images, and two mock EHR images. Changes under `shared/` rebuild both application components. OpenShift BuildConfigs remain available for cluster builds; they use the separate `carewright-quay-push-secret` Kubernetes Secret. For a full stack deployment at a new SHA, run the workflow manually to publish every component image at that tag. The optional `mock-ehr-mcp` and LiteLLM images are external to this workflow and must be mirrored or built in `quay.io/carewright` before those components are enabled.

To request images before merge, run the component workflow from `main` and provide either a PR number or a branch name as a workflow input. The workflow checks out the PR head or named branch and publishes every component image with an isolated tag:

```bash
# PR build: pr-<PR-number>-<short-sha>
gh workflow run publish-images.yml --ref main -f pr_number=<PR-number>

# Branch build: branch-<branch-name>-<short-sha>
gh workflow run publish-images.yml --ref main -f branch=<branch-name>
```

The `pr_number` and `branch` inputs are mutually exclusive. Branch names are sanitized and truncated for use in the image tag.

For an operator-managed pre-merge cluster test, request the operator image with the same PR number or branch. The [operator workflow](../.github/workflows/publish-operator-image.yml) uses the same tag naming convention. Then deploy the components and operator with the generated tag (for example, `--tag pr-123-a1b2c3d`) and the matching Quay namespace. These request-driven tags are isolated from the main SHA tags. The `latest` tag is updated only by an automated push to `main`, never by a PR or branch image build.

## Image Tagging

Images are tagged with the git SHA (`git rev-parse --short HEAD`). Mutable tags (`:phase3`, `:latest`) are not used in deploy paths.

- `imagePullPolicy: Always` in all templates
- Override with `--tag <sha>` on any deploy command
- **Never use `--skip-build` without `--tag`** — without `--tag`, IMAGE_TAG defaults to git HEAD, which may not match the built images (e.g. after a deploy-script-only commit). This causes `ImagePullBackOff`.

### `--skip-openshell` mode

By default, sandboxed pods run under OpenShell with security policies. Passing `--skip-openshell` to a component deploy script sets `openshellMode=false` in the Helm chart, which renders standard Kubernetes Deployments instead of OpenShell sandboxes. Services select the pods directly (not the openshell-router). Use this for environments without OpenShell.

## Teardown

```bash
# Remove one component
acp-writer/deploy/teardown.sh
cpg-ingester/deploy/teardown.sh
mock-EHR/deploy/teardown.sh

# Remove everything (components + shared infrastructure)
./deploy/teardown-all.sh --infra

# Full wipe (removes ImageStreams AND K8s Secrets — typed confirmation required)
./deploy/teardown-all.sh --full-wipe

# Full wipe without confirmation (for automation)
./deploy/teardown-all.sh --full-wipe --yes
```

Routine teardown preserves K8s Secrets and ImageStreams so you don't need to re-enter API keys or rebuild images on the next deploy. Only `--full-wipe` removes secrets.

### Cluster-scoped resources

`setup-openshell.sh` creates a ClusterRole and ClusterRoleBinding named `<namespace>-openshell-tokenreview`. These are **cluster-scoped**: deleting the namespace does *not* remove them. `teardown-all.sh --full-wipe` deletes them; if you delete a namespace without running `--full-wipe` first, clean them up manually:

```bash
oc delete clusterrolebinding <namespace>-openshell-tokenreview
oc delete clusterrole <namespace>-openshell-tokenreview
```

## Component Ownership

Each component owns its deployment:

```
acp-writer/deploy/
├── chart-pods/           # Helm chart
├── pods/                 # Containerfiles
├── orchestrator/         # SonataFlow workflow
├── openshell/
│   ├── deploy.sh         # OpenShell sandbox management
│   ├── policies/         # Security policies
│   └── router-fragment.conf.tmpl  # nginx routing fragment
├── setup-images.sh       # BuildConfigs (push to quay.io/carewright)
├── deploy.sh             # Full component deploy
├── verify.sh             # Post-deploy verification
└── teardown.sh           # Component teardown
```

A change to cpg-ingester's pods or policies touches zero files in acp-writer's tree.

The shared `deploy/` directory contains only:
- Config templates and secrets setup
- Shared helpers (`lib.sh`)
- Namespace infrastructure (MinIO, openshell-router, MCP gateway)
- Top-level orchestrators (thin loops over component scripts)

## Deploy Order

The recommended order is: mock-EHR → acp-writer → cpg-ingester.

This order ensures services are available when their consumers start. However, **any order must work** — connections are made lazily at request time, not at startup. If a component fails to start because a sibling is absent, that is a bug.

## Resource Footprint

| Component | Pods | CPU request | Memory request |
|---|---|---|---|
| acp-writer (+ decision-service) | ~8 | ~2.5 | ~3 Gi |
| cpg-ingester | ~7 | ~1.5 | ~4.5 Gi |
| mock-EHR | ~5 | ~1.5 | ~2.5 Gi |
| Shared infra | ~6 | ~1 | ~2 Gi |
| **Total** | **~26** | **~6.5 CPU** | **~12 Gi** |

Build resources: cpg-ingester ingestion image needs 2 CPU / 8Gi (Docling model download).

## OpenShell Port-Forward

The `openshell` CLI needs a port-forward to the controller:

```bash
oc port-forward pod/openshell-0 18080:8080 -n <namespace> &
```

The deploy scripts manage this automatically via `lib.sh`. The port-forward is left running on exit (harmless, avoids churn).

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `sleep infinity` instead of uvicorn | Command not passed correctly to sandbox | Ensure `sh -c "$command"` pattern (fixed in current scripts) |
| 502 through openshell-router | Sandbox not supervised / router config stale | Re-run component `openshell/deploy.sh`; check router ConfigMap |
| `command not found` in sandbox | zsh word-splitting | Scripts include `SH_WORD_SPLIT` shim |
| Build fails with OOM | Insufficient BuildConfig resources | Ingestion: 2 CPU / 8Gi; others: 1 CPU / 2Gi |
| Stale image after deploy | Mutable tag + IfNotPresent | Use SHA tags (default); `imagePullPolicy: Always` |
| `/v1/v1` in LLM URL | Config value ends with `/v1` | Remove `/v1` — `get_llm()` appends it |
| OpenShell policy denial | Short hostname doesn't match `**.svc.cluster.local` | Use FQDNs in all service URLs |
| `oc exec curl localhost:8080` returns 000 | Supervised process runs in sandbox namespace | Use routed path (via openshell-router), not localhost |
| Route hostname >63 chars | Namespace name too long | Keep namespace names under 35 characters |
| `ImagePullBackOff` after `--skip-build` | IMAGE_TAG defaulted to HEAD, not the built tag | Always pass `--tag <sha>` with `--skip-build` |
| BFF upload returns 404 | BFF in mock mode (`minio:false` or `sonataflow:false`) | Check `MINIO_ENDPOINT` and `SONATAFLOW_URL` in chart values |
| Parse completes but workflow stays in "parsing" | SonataFlow props CM missing → `/wait-parse` returns 404 | Verify props CM applied: `oc get cm cpgingester-props` |
| `nginx -t` fragment validation fails | Bad `server_name` in router fragment (e.g. empty `${NAMESPACE}`) | Check `envsubst` — variables must be exported (`set -a` in `load_config`) |

## Security Boundary

OpenShell enforcement covers the 9 sandboxes (5 acp-writer, 4 cpg-ingester). UI, BFF, MCP, decision-service, and mock-EHR pods run without OpenShell egress policies. This is by explicit decision — not an oversight.

## Loading Published Artifacts

After cpg-ingester publishes artifacts (DMN models, recommendations, guideline metadata) to MinIO, they must be loaded into acp-writer before care plan generation can use them. When `ACP_WRITER_BFF_URL` is set, the SonataFlow orchestrator notifies the writer after delivery and the writer registers the artifacts itself; failures appear as run warnings and leave the published artifacts in place. The helper below remains useful to load a published CPG manually, to recover from a failed notification, or in environments without the notification step:

```bash
./deploy/load-published-artifacts.sh --config deploy/config/cluster.env <cpg-id>
# Example: ./deploy/load-published-artifacts.sh --config deploy/config/cluster.env UNK-HTN-UNDATED
# Add --replace only when intentionally replacing a same-id DMN model owned by another CPG.
# ./deploy/load-published-artifacts.sh --config deploy/config/cluster.env --replace <cpg-id>
```

This loads the guideline metadata, recommendations (into the vector store), and DMN models (into the decision engine) from `cpg-artifacts/published/<cpg-id>/` in MinIO.
Object keys use only `/`-separated segments of `[A-Za-z0-9][A-Za-z0-9._-]*`: the CPG id must match `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`, metadata and recommendations are `metadata.json` / `recommendations.json`, DMN models are `dmn/<slug>-<12-hex>.dmn`, automation templates are `bpmn/<template-id>/<version>.*`, and uploaded documents are `uploads/<upload-id>/<safe-file-name>`.
The supplied CPG id is sent as the DMN models' `source_cpg`. If a model id is already owned by a different CPG, the decision engine rejects the upload with HTTP 409 unless `--replace` is supplied. The loader stops on any non-2xx response and reports the number of DMN models that were successfully loaded.

Run the cluster-free loader tests with `bash deploy/tests/test-load-published-artifacts.sh`.

### Automation templates

Loader step 4 registers published automation templates with the acp-writer decision engine. Template rejections are warnings and are counted in the loader summary; they do not turn optional template registration into a deployment failure. The automation service is not deployed on the cluster in this release, so cluster care-plan automation publications are `unconfigured` and remain stored with the CarePlan rather than being sent to a runtime.

## SonataFlow Workflow Configuration

Each workflow (cpg-ingester and acp-writer) requires a **props ConfigMap** that maps CloudEvent channels to HTTP callback endpoints (e.g. `mp.messaging.incoming.parse-done.path=/wait-parse`). Without these, async workflow steps complete but their callbacks are rejected with 404, and the workflow stalls.

The deploy scripts apply these automatically (`cpgingester-props.yaml` and `acpwriter-props.yaml` in each component's `orchestrator/` directory). If you deploy a workflow manually, apply its props CM first.

## Known Limitations

- OpenShell has no native K8s Secret mounting. Secrets are passed via `--env` at sandbox creation.
- The MaaS ExternalName service (`maas-model-*-backend:443`) does not work from pods (TLS/SNI failure). All traffic uses the MaaS gateway URL.
- `etcd` encryption at rest is not verified for this cluster. K8s Secrets may be stored in plaintext.
- **Notification depends on `ACP_WRITER_BFF_URL`:** when it is unset, cpg-ingester publishes artifacts to MinIO without notifying acp-writer. Use `deploy/load-published-artifacts.sh` in that case; a failed notification is reported as a run warning and does not fail delivery.
- **quay.io push secret required:** BuildConfigs push to `quay.io/carewright` and require a `carewright-quay-push-secret` in the namespace. This must be created before running `setup-images.sh`.

## Test Coverage

The framework was validated on virgin namespaces (August 2026): full setup sequence, single-shot `deploy-all.sh` (exit 0, zero manual actions), `verify-all.sh --e2e` (all checks including a DMN + LLM QA round trip), component teardown, `teardown-all.sh --infra` (zero orphans), and `--full-wipe` including cluster-scoped RBAC cleanup. The full application flow was exercised end-to-end: CPG upload → published artifacts → loaded into acp-writer → DMN-driven care plan → SMART launch in mock-EHR.

The following paths are **documented but have not been exercised** — expect rough edges on first use:

| Untested path | Notes |
|---|---|
| `teardown-all.sh --full-wipe --yes` (non-interactive) | The `--yes` propagation to component scripts was fixed after test 3 but not re-run |
| `--skip-openshell` mode | Helm-managed pods instead of OpenShell sandboxes |
| Rollback (`--skip-build --tag <old-sha>`) | Mechanism is the same as a normal skip-build deploy, but never run against a prior SHA |
| Key rotation end-to-end | Both steps work individually; the full rotate-and-verify sequence hasn't been run |
| `setup-secrets.sh --interactive` | Only `--from-env` has been used |
| Single-component update | Changing one component and verifying the others are untouched |
| Non-admin deploy | All testing ran with cluster-admin; a least-privilege role has not been derived |

### Track B application credentials

| Secret | Keys | Consumer |
| --- | --- | --- |
| `carewright-service-tokens` | Per-receiver `SERVICE_TOKEN_*` | BFFs, workflows and sandbox service callers |
| `carewright-approval-signing-key` | `APPROVAL_SIGNING_KEY` | Writer BFF and writer FHIR publication sandbox only |
| `carewright-session-signing-key` | `SESSION_SIGNING_KEY` | Writer BFF only |
| `carewright-ingester-signing-key` | `CPG_SIGNING_KEY` | Ingester BFF only |
| `smart-client-credentials` | `SMART_CLIENT_ID`, `SMART_CLIENT_SECRET` | Writer BFF only; never mount into UI docroot |

The operator bootstrap generates missing service/signing credentials without printing values. Both pipelines select `spec.serviceTokens`; writer alone selects `spec.approvalSigning` and `spec.sessionSigning`, while ingester selects `spec.signing`. The browser signing fields are plain `secretRef` entries. Writer `spec.smart.credentials` selects the SMART Secret, also with a plain `secretRef`. Register the writer UI origin's `/api/v1/launch` and `/api/v1/launch/callback` paths in Medplum. Existing environments need re-registration and BFF restart. See [security](../docs/security.md) for the required origins, one-worker constraint, rotation and environment probes. The retired chart no longer mounts browser SMART secrets; deployment artifacts outside the operator path need equivalent backend credential wiring before use.
