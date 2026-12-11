# A1: OpenShift dependency inventory for a local operator deployment

- **Date:** December 2, 2026
- **Baseline:** upstream `main`, `cd5da7439978d1d3075e8cd33308799281e64d9e`
- **Tracker:** RHAI-57509, release-plan Track A / A1
- **Status:** source inventory, **not** a Kind feasibility result or environment decision.
- **Scope:** tracked operator code, bootstrap, prerequisite charts, platform configuration,
  existing deployment scripts/manifests, tests, and active operational instructions.
  Untracked local ODF/provider helpers and historical `dev_docs/` proposals are not
  evidence of what ships on `main`.

## Follow-up evidence

The first live local runtime checks are recorded in [kind-feasibility.md](kind-feasibility.md).
They demonstrate the pinned OpenShell/Agent Sandbox stack, basic main-branch
SandboxRequest reconciliation and synthetic CNI enforcement on one Kind/Podman
configuration. They do not complete A1 or supersede the inventory baseline below. The working
bootstrap branch now selects MinIO on Kubernetes and ODF/NooBaa on OpenShift,
with an explicit MinIO override for existing OpenShift installs. This is a
follow-up implementation, not a claim that ODF provisioning shipped in the
baseline. The December 10 live installer attempt is blocked by upstream
SonataFlow images; see that evidence before claiming full bootstrap success.

## Executive assessment

The application algorithms do not appear intrinsically coupled to OpenShift. The
coupling is concentrated in exposure, controller watches, prerequisite installation,
security/bootstrap conventions, environment-specific endpoints, and older deployment
scripts. Replacing only `oc` with `kubectl`, or only Routes with Ingresses, is **not**
sufficient.

The tables below enumerate distinct executable dependencies and deployment assumptions,
not every textual occurrence of “OpenShift.” **Low/medium/high are source-based estimates,
not measured effort or verified support claims.** Preserve the OpenShift path; add an
explicit environment-specific implementation only where necessary. Do not port the
superseded full-system application deployment paths merely to make the inventory empty.

## 1. Operator runtime and its tests

| ID | Dependency and current behavior | Source locations | Local treatment / effort |
|---|---|---|---|
| O1 | UI exposure always creates `route.openshift.io/v1 Route`, edge TLS and HTTP-to-HTTPS redirect. No selectable Ingress/NodePort implementation exists. | `carewright-operator/internal/controller/pipeline_exposure.go:43,217–241`; `carewright-operator/api/v1alpha1/component_types.go:43–69` | Add a bounded exposure configuration and standard Kubernetes alternative. Include hosts, TLS Secret/origin and controller selection as needed. **Medium**, shared by both pipelines. |
| O2 | Both pipeline controllers unconditionally register ownership watches for Route. Avoiding Route creation alone leaves an absent-API watch/informer problem on plain Kubernetes. | `carewright-operator/internal/controller/cpgingester_controller.go:178–193`; `carewright-operator/internal/controller/careplanwriter_controller.go:165–179` | Discover/gate Route support when configuring the manager/controllers; watch the chosen exposure resource. Test startup with the Route API genuinely absent. **Low–medium**, coupled to O1. |
| O3 | UI URL discovery assumes `Route.status.ingress[].host`, prefixes `https://`, and emits Route-specific conditions. Both reconciles wait for a nonempty exposure URL; the UI URL also supplies default browser origins. | `carewright-operator/internal/controller/pipeline_exposure.go:244–249,315–344`; `cpgingester_controller.go:153–173`; `careplanwriter_controller.go:121–160`; `pipeline_security.go:57–76,83–87` (all controller paths under `carewright-operator/internal/controller/`) | Compute the selected exposure's browser origin, including ports; do not require an Ingress status address when a configured local hostname is authoritative. Preserve exact-origin/session checks. **Medium**, part of O1 rather than a separate architectural refactor. |
| O4 | Generated RBAC and envtest/exposure expectations are Route-specific; envtest installs a stub Route CRD, masking its absence. Existing Kind E2E tests validate manager/metrics only. | `carewright-operator/internal/controller/{cpgingester,careplanwriter}_controller.go:59,57` respectively; `carewright-operator/config/rbac/role.yaml:94–104`; `internal/controller/suite_test.go:67–71`; `internal/controller/testdata/crds/route.openshift.io_routes.yaml`; `internal/controller/pipeline_exposure_test.go:110–133`; `test/e2e/e2e_test.go:140–173` (last five paths relative to `carewright-operator/`) | Retain Route grants for OpenShift (the grant alone is not a runtime API dependency), add chosen portable-resource grants and tests for both modes/Route absence, and exercise actual pipeline setup in Kind. **Low–medium** for unit changes; full E2E work is larger. |

The operator's Go client/scheme setup is standard Kubernetes/controller-runtime, not an
OpenShift SDK dependency (`carewright-operator/cmd/main.go:27–45,93–97`).

## 2. Operator prerequisite bootstrap

Every row in this section refers to `carewright-operator/scripts/bootstrap-prerequisites.sh`.

| ID | Dependency and current behavior | Lines | Local treatment / effort |
|---|---|---|---|
| B1 | Hard requirement on the `oc` binary and `oc whoami`; Kubernetes CRUD, rollout, exec, apply and port-forward commands are also hardwired to `oc`. | 85,130–133 and throughout | Use an explicit Kubernetes CLI parameter/wrapper for standard commands and a portable connection/access preflight. Keep OpenShift-only actions in their branch. **Low** mechanically. `oc`'s presence is distinct from needing an OpenShift server. |
| B2 | NetworkPolicy enforcement check queries `network.operator.openshift.io/cluster`, recognizes `OVNKubernetes`, and otherwise requires a manual override. | 224–230 | Verify the installed CNI with equivalent positive/negative probes; install/configure a different enforcing CNI only if needed. The December 10 follow-up passed these checks with the installed kindnet. Do not use the override as proof of enforcement. **Medium**, because runtime enforcement must be demonstrated. |
| B3 | SonataFlow installer assumes OLM: `Subscription`, `OperatorGroup`, `ClusterServiceVersion`, PackageManifest discovery in `openshift-marketplace`, `logic-operator[-rhel8]`, and an `openshift-serverless-logic` default namespace. OLM is not inherently exclusive to OpenShift, but these packages/catalogs are OpenShift environment assumptions. | 28–31,244–319 | Install a pinned upstream SonataFlow operator directly, then preserve the same CR contracts. The early return already permits a preinstalled healthy operator/CRDs. Verify runtime image/profile/version compatibility, not only CRD existence. **Medium**. |
| B4 | Gateway installation requires OpenShift namespace `sa.scc.uid-range` and supplementary-group annotations, fails if no UID range exists, and derives Helm `runAsUser`/`fsGroup` values from them. | 558–565,590–591 | Derive these only on OpenShift; use validated chart defaults or explicit compatible UID/GID settings locally. Confirm PVC permissions. **Low–medium**. |
| B5 | Gateway setup unconditionally calls `oc adm policy add-scc-to-user privileged` for its sandbox ServiceAccount. | 593 | Skip SCC administration off OpenShift. Separately verify actual OpenShell/Agent Sandbox admission, capabilities and runtime requirements on the chosen Kind/Podman setup. Do **not** assume either that privilege is required or that removing the command proves compatibility. **Low** code change, **high/unknown** runtime risk. |
| B6 | Optional cross-namespace image-pull grant uses OpenShift `system:image-puller` via `oc policy add-role-to-user`. It is attempted if the configured source namespace exists. | 25,723–731 | Disable/remove this branch for local Quay pulls; configure registry credentials with normal Kubernetes image-pull Secrets if needed. It is already unnecessary for public external images. **Low**, conditional branch. |
| B7 | Optional MinIO console exposure creates/validates a Route and prints a Route-derived URL. Default is disabled. | 33,495–519,762–764 | Leave disabled in the reference topology; administrative port-forward if needed. Only implement portable exposure if deliberately in scope. **Low**. |
| B8 | The shipped overlay/parent CRs select one named cluster namespace, gateway/workspace/store DNS names, inference endpoint and a separately hosted embedding service; the manager watch namespace is fixed to `jrao-carewright`. These are deployment-instance assumptions, not OpenShift APIs. | Overlay files rather than script: `carewright-operator/config/overlays/jrao-carewright/{kustomization.yaml:4,41–42,cpgingester.yaml:5–25,careplanwriter.yaml:5–40}` | Supply a local overlay/values set, including matching OpenShell profile endpoint allowlists. Do not mutate generated SandboxRequests. **Low** configuration work, plus endpoint verification. |

StorageClass discovery and namespace creation in this bootstrap are already ordinary
Kubernetes operations (lines 183–189,215–221). The generic MinIO/PVC implementation is
not itself OpenShift-only. ODF/NooBaa provisioning is **not implemented in this tracked
bootstrap** and need not be installed to make the Kind path work.

## 3. Mock-EHR / Medplum prerequisites that a local operator path still needs

This chart is prerequisite infrastructure, not an application deployment path to
blindly discard under A6. Do not confuse portability of the loader itself with
portability of its current deployment wrapper.

| ID | Dependency and current behavior | Source locations | Local treatment / effort |
|---|---|---|---|
| E1 | Medplum server Route is **unconditional**. Mock-EHR app Route is conditional on `mockEhrApp.route.enabled`. Both use OpenShift edge TLS; the server Route also uses an HAProxy-specific timeout annotation. | `mock-EHR/deploy/chart/templates/medplum-server-route.yaml:1–20`; `mock-ehr-app-route.yaml:1–20` | Add a coherent exposure mode with route-disabled support and local HTTPS Ingress/proxy configuration for the browser-required endpoints. Setting the existing app flag to false does not remove the server Route. **Medium**. |
| E2 | Medplum server `baseUrl`, `appBaseUrl` and storage URL default to a literal ROSA domain. Explicit server values do override these defaults. | `mock-EHR/deploy/chart/templates/medplum-server-configmap.yaml:1–2,15–18` | Explicit local public URLs; share one authoritative exposure configuration rather than re-deriving unrelated names. **Low**. |
| E3 | Mock-EHR browser `/config.json` hardcodes that ROSA Medplum hostname independently of the server URL values. Changing `medplumServer.baseUrl` or `clusterDomain` alone does not fix the browser. | `mock-EHR/deploy/chart/templates/mock-ehr-app-configmap.yaml:13` | Render a parameterized browser-reachable Medplum API URL. **Low**, but a definite browser-flow blocker. |
| E4 | Default writer origin is derived as `https://acp-ui-<namespace>.<clusterDomain>`; loader has a further `apps.example.com` fallback. The exact origin feeds SMART launch/callback registration and the OAuth allowlist. Current explicit `acpWriterOrigin`/`SMART_WRITER_ORIGIN` settings can avoid the defaults. | `mock-EHR/deploy/chart/templates/_helpers.tpl:10–15,25–35`; `loader-job.yaml:3,35–38`; `mock-EHR/deploy/smart-lib.sh:61–65,85–99`; `mock-EHR/deploy/deploy.sh:55–71` | Set the local writer origin explicitly and keep registration, browser allowlist and writer `spec.smart` aligned; no need to replace OAuth/session logic. **Low** configuration, **medium** end-to-end validation. |
| E5 | Postgres PVC explicitly requests `gp3-csi`, an AWS/ROSA deployment assumption rather than an OpenShift API. | `mock-EHR/deploy/chart/values.yaml:16–18`; `templates/postgres-pvc.yaml:13` | Override with a verified local StorageClass. Prefer omitting the class when selecting the cluster default; `storageClassName: ""` explicitly means no dynamic class rather than “use default.” **Low**. |
| E6 | EHR wrapper sources the old `deploy/lib.sh`, inherits `oc whoami`/project preflight, builds by default with `setup-openshift.sh`, and uses hardwired `oc` for Secret detection, loader waiting and consumer restarts. | `mock-EHR/deploy/deploy.sh:32–33,51–53,75–89,121–134`; `mock-EHR/deploy/smart-lib.sh:108,150–170`; `mock-EHR/deploy/setup-openshift.sh:43–121` | Have the canonical prerequisite bootstrap consume published images and install the chart/loader using portable operations. Retain the useful SMART setup behavior; do not drag BuildConfigs or the full old application deploy framework into Kind. **Medium** integration. |

**Local render verification performed:** rendered the chart with
`mockEhrApp.route.enabled=false`, explicit local Medplum URLs, explicit local writer
origin, a local StorageClass and loader disabled. The rendered server configuration
accepted the local URL, but the server Route and hardcoded ROSA browser URL remained.
This verifies E1/E3 without claiming a live install.

## 4. OpenShift-hosted service assumptions (not application API coupling)

| ID | Dependency and current behavior | Source locations | Local treatment / effort |
|---|---|---|---|
| P1 | Legacy environment defaults point at the OpenShift AI MaaS gateway Service in `openshift-ingress`; its setup guide requires namespace whitelisting and an `ExternalModel` from `maas.opendatahub.io`. | `deploy/config/cluster.env.template:30–34`; `deploy/README.md:41–115`; consumers derive `LLM_BASE_URL` in `deploy/lib.sh:29–40` | Use a reachable OpenAI-compatible endpoint or the existing LiteLLM chart. The operator already accepts `spec.llm.url` and its bootstrap accepts `LLM_ORIGIN`; external inference does not require installing MaaS on Kind. Match endpoint origins to provider policies. **Low** for endpoint configuration. |
| P2 | The committed writer overlay's embedding URL points to `qwen3-embedding-predictor.gpt-oss.svc.cluster.local`, outside this deployment's namespace/cluster. | `carewright-operator/config/overlays/jrao-carewright/careplanwriter.yaml:37–44` | Configure a reachable real embedding service/model. Provider code supports an OpenAI-compatible endpoint and a local sentence-transformers option. Do not silently accept the fake-provider default as a successful release setup. **Low** configuration if a service exists; serving a local model is separate resource work. |
| P3 | Platform instructions assume RHOAI-managed MLflow on OpenShift, and the old writer chart defaults to a specific cluster MLflow Route. Local MLflow is only described through compose, not an existing `platform/mlflow` Kubernetes chart. | `platform/mlflow/README.md:7–20`; `acp-writer/deploy/chart/values.yaml:26–27`; `carewright-operator/api/v1alpha1/component_types.go` (`ObservabilitySpec`) | Supply an external reachable tracking URI or a small local Kubernetes MLflow deployment. The API/config contract remains MLflow; no application rewrite implied. Keep PHI-safe tracing and required telemetry enabled. **Low–medium** deployment work. |

## 5. Other OpenShift-dependent executable paths still in the repository

These must be accounted for, but most are scheduled for A6 retirement rather than
porting. The MCP branch requires an explicit scope decision: do not silently remove
its tool-governance boundary if that interface is included in the local capability set.

| ID | Dependency and current behavior | Source locations | Disposition / effort if retained |
|---|---|---|---|
| L1 | Additional Route templates, edge-TLS assumptions, and HAProxy timeout annotation in split-writer chart. | `acp-writer/deploy/chart/templates/route.yaml`; `acp-writer/deploy/chart-pods/templates/route.yaml`; `cpg-ingester/deploy/chart/templates/route.yaml`; `acp-writer/ui/deploy/acp-dev.yaml:76–91` | Full application charts are retirement candidates. The standalone UI dev manifest needs a local exposure only if retained for that permitted development purpose. **Low–medium** per retained surface. |
| L2 | OpenShift ImageStreams/BuildConfigs, `oc start-build`, Build/CSV-specific polling and image-tag/build pruning. | `acp-writer/deploy/setup-images.sh:54–111`; `cpg-ingester/deploy/setup-images.sh:47–95`; `mock-EHR/deploy/setup-openshift.sh:43–121`; `deploy/lib.sh:293–445` | Use existing published Quay images for installation. Existing Containerfiles remain build inputs; choose a measured local component build/push/redeploy loop for A1. Do not implement an OpenShift build-service substitute in Kind. **Low** to avoid; porting the old build framework is unnecessary. |
| L3 | Old preflight/project creation, CLI-bound deploy/verify/teardown/loader operations, and route-host discovery in E2E checks. | `deploy/lib.sh:45–89`; `deploy/install.sh:16,51`; `scripts/run-e2e-openshift.sh:20–21`; full file list below | Port only responsibilities needed by the canonical operator lifecycle/verification path; retire superseded full-system entrypoints. Generic `oc get/exec/apply` operations are CLI coupling, not new platform APIs. **Medium** consolidation, not a runtime architecture rewrite. |
| L4 | Egress policies select namespace `openshift-dns` and DNS port **5353**. Ingester also allows MaaS HTTP via namespace `openshift-ingress`. | `acp-writer/deploy/chart-pods/templates/networkpolicies.yaml:18–22,48–52,82–86,119–123,153–157,193–197`; `cpg-ingester/deploy/chart/templates/networkpolicies.yaml:17–21,52–68,98–102,133–137,171–175` | Do not reuse these unchanged. For any retained policy, identify actual local DNS endpoints/ports and ingress/model callers and prove DNS plus isolation. Operator OpenShell policies are a separate mechanism. **Low–medium** config, runtime tests required. |
| L5 | Old MinIO PVC and hand-written OpenShell StatefulSet pin `gp3-csi`. Old setup also binds `system:openshift:scc:privileged`. | `deploy/platform/minio.yaml:16`; `deploy/setup/setup-openshell.sh:108–120,275` | Retire in favor of canonical bootstrap; if reused, parameterize storage and handle admission by environment. **Low** mechanical changes. Do not confuse standard TokenReview RBAC in the same script with an OpenShift-specific API. |
| L6 | MCP Gateway fixes `GatewayClass=openshift-default`, assumes the generated Service name `cpg-gateway-openshift-default`, and exposes it through a Route. Gateway API and Kuadrant MCP CRDs/controllers are additional dependencies, but are not intrinsically OpenShift API groups. | `deploy/mcp-gateway/gateway.yaml.tmpl:10,35,43–56`; `deploy/mcp-gateway/virtual-servers.yaml`; `deploy/setup/setup-namespace.sh:159–166`; component MCP registration manifests | If in local scope, install a compatible gateway/MCP stack, parameterize its class/backend address and provide portable exposure. Otherwise explicitly bound the A1 capability and assess security implications; do not expose draft MCP endpoints ungoverned. **Medium/high**, not a simple Route rename. |
| L7 | A legacy target sandbox policy hardcodes a ROSA wildcard and cluster MLflow hostname. | `acp-writer/deploy/openshell/target-policy.yaml:27–31` | Retire if obsolete; otherwise derive exact allowed endpoints from configuration without broadening access. **Low**. |
| L8 | Prompt-evaluation operational instructions derive workspace with `oc project -q`, acquire an OpenShift bearer token via `oc whoami -t`, and point at a specific managed MLflow Route. Recorded verification JSON/HANDOFF also contain that URI. | `docs/prompt-evaluation.md:55–76,165`; `shared/prompt-eval/HANDOFF.md:21–22`; `shared/prompt-eval/VERIFICATION.json:16` | Environment-specific evaluation runbook, not a pipeline runtime dependency. Supply correct local/external MLflow authentication/workspace instructions if that workflow moves; preserve historical receipts as evidence. **Low** docs/config work, separate from the A1 application spike. |
| L9 | Access-matrix live execution already branches Routes versus Ingresses, but its dry-run exposure example always emits `get routes`. | `tests/security/access-matrix.sh:165–170` | Small reporting correction when adapting tests; the real Kind branch already uses `ingresses,services`. **Low**, not a live-execution blocker. |

### Hardwired `oc` script families

The following executable files use `oc` directly; entries cover standard Kubernetes
operations as well as platform-only ones. Many of these are legacy consumers of
`deploy/lib.sh`, so porting that helper alone would not eliminate all calls.

- **Operator prerequisites:** `carewright-operator/scripts/bootstrap-prerequisites.sh`.
- **Root lifecycle and shared setup:** `deploy/{install.sh,lib.sh,deploy-all.sh,verify-all.sh,teardown-all.sh,load-published-artifacts.sh}`;
  `deploy/setup/{setup-namespace.sh,setup-openshell.sh,setup-secrets.sh}`. Some thin
  orchestrators delegate all their CLI behavior to the listed helpers/children.
- **Ingester:** `cpg-ingester/deploy/{deploy.sh,setup-images.sh,verify.sh,teardown.sh}`
  and `cpg-ingester/deploy/openshell/deploy.sh`.
- **Writer:** `acp-writer/deploy/{deploy.sh,setup-images.sh,verify.sh,teardown.sh}`
  and `acp-writer/deploy/openshell/deploy.sh`.
- **EHR:** `mock-EHR/deploy/{deploy.sh,setup-openshift.sh,smart-lib.sh,verify.sh,teardown.sh}`.
- **Legacy full E2E:** `scripts/run-e2e-openshift.sh`.
- **Related script mocks/tests:** `deploy/tests/test-load-published-artifacts.sh` and
  `mock-EHR/deploy/tests/test-smart-lib.sh` encode this CLI contract.

By contrast, `carewright-operator/scripts/ingester-launch-link.sh`,
`tests/security/access-matrix.sh` and the credential probe already use a configurable
Kubernetes CLI. The in-cluster Medplum loader publishes its Secret using the standard
Kubernetes ServiceAccount/API, not an OpenShift-only client
(`mock-EHR/deploy/load-medplum.sh:289–350`).

## 6. Local feasibility risks that are not OpenShift API dependencies

These are necessary to answer A1 honestly even after every direct dependency above is
removed. Their feasibility has **not** been established by this source inventory.

1. **OpenShell + Agent Sandbox on the actual container runtime/host:** validate the
   pinned gateway, Agent Sandbox and standalone SDK combination, sandbox creation,
   providers/files, egress enforcement, callbacks, cleanup and process restarts.
   The bootstrap pins gateway `0.1.3` and Agent Sandbox `v0.5.4`; the SDK is `v0.1.9`.
   Podman rootless versus rootful and a macOS Linux VM must be named, not treated as
   interchangeable. The upstream v0.1.3 Kubernetes guide describes a non-privileged
   default, so the repository's unconditional privileged-SCC grant is not proof that
   that permission is an upstream requirement.
2. **CPU architecture and images:** bootstrap pins an explicitly documented amd64
   MinIO digest (`bootstrap-prerequisites.sh:15`; `carewright-operator/docs/bootstrap-prerequisites.md:97–101`).
   The operator image workflow builds amd64+arm64, but component publishing runs on
   `ubuntu-latest` without an explicit multi-architecture build matrix. Verify actual
   manifests for every chosen image, especially on Apple Silicon; select supported
   images or explicitly measure an amd64/emulation target. Do not infer component
   support from the operator image alone. (`.github/workflows/publish-images.yml:103–158`;
   `.github/workflows/publish-operator-image.yml:98–104`.)
3. **NetworkPolicy + nested networking:** verify the installed CNI and change it
   only if needed; prove positive connectivity and the required negative probes,
   and test OpenShell's own
   policy/proxy behavior separately. Plain application connectivity is not evidence
   of isolation.
4. **Local HTTPS and browser/cluster addressing:** provide trusted browser TLS,
   reachable EHR authorization endpoints, exact callback origins and usable BFF-side
   FHIR addresses. Internal `.svc.cluster.local` names are standard Kubernetes DNS,
   not browser-reachable endpoints or an OpenShift dependency. Keep Secure cookies
   and the origin/issuer checks; no blanket insecure-mode workaround.
5. **PV provisioning, permissions and restart semantics:** confirm local dynamic
   provisioning for MinIO, gateway and Postgres and target restarts with volumes
   intact. Persistence through cluster deletion is not automatic backup/restore.
6. **SonataFlow runtime build/profile and resources:** the current embedded workflows
   use the dev profile; operator installation alone is not proof that its build/runtime
   path works locally or fits laptop memory/disk. Measure the full stack plus Docling,
   images and embedding/inference choices. Durable workflow recovery remains an A8
   requirement, not something a portable installer solves.
7. **Non-native CRDs are real prerequisites, not all OpenShift dependencies:**
   SonataFlow, Agent Sandbox and optional Kuadrant/MinIO operator CRDs need explicit
   installation decisions. The optional `aistor.min.io/ObjectStore` path can be avoided
   by configuring `spec.artifactStore.url` with the bootstrap MinIO deployment
   (`internal/controller/pipeline_dependencies.go:37,57–64`).
8. **Gateway authentication remains a separate A3 gap in both environments:** the
   current SDK connection uses `NoAuth()` and bootstrap permits unauthenticated
   plaintext access. Reproducing that development mode in Kind does not satisfy
   release authentication/security acceptance.

## 7. What does not need an OpenShift replacement

- FHIR, DMN/BPMN generation/evaluation, REST/MCP contracts, LangGraph, application
  service authentication and SMART/PKCE logic; no direct OpenShift client was found
  in their runtime implementations in this scan.
- Kubernetes Secrets, RBAC, Deployments, Services, StatefulSets, PVCs, NetworkPolicy,
  ServiceAccount tokens/TokenReview and `.svc.cluster.local` DNS as concepts.
- OpenShell's own SDK, Agent Sandbox, SonataFlow and optional MinIO/Kuadrant APIs as
  API groups: they are extra Kubernetes controllers, not OpenShift APIs themselves.
- S3-compatible artifact APIs: Kind can keep MinIO without an ODF emulator or
  application-specific ODF/MinIO branches.
- UBI/Red Hat base images, non-root users and group-writable image directories are
  not inherently OpenShift-only; image architecture/permissions still need testing.
- Quay publication and ordinary Containerfiles. Keep existing component-owned build
  inputs; do not require local OpenShift BuildConfigs.
- The Kind CI job's name is not proof of a full supported topology. Current tests do
  not substitute for A1's pipeline/browser/restart/isolation/developer-loop evidence.

## 8. Suggested bounded spike order (not a go/no-go decision)

1. **Runtime risk first:** create the declared Kind/Podman+CNI environment; verify a
   pinned upstream SonataFlow install and real OpenShell sandbox lifecycle using one
   small workload. Resolve architecture/admission/network problems before porting UI
   polish or any obsolete script.
2. **Portable operator surface:** implement O1–O4, portable bootstrap B1–B5 and a
   local overlay. Keep optional console exposure and internal-registry grants off.
3. **Prerequisites/browser path:** adapt the retained EHR chart E1–E5, provision
   MinIO/MLflow and real inference/embedding endpoints, register SMART and deliver
   credentials. Carry useful E6 behavior into the canonical bootstrap, not the old
   full-system framework.
4. **A1 evidence:** one guideline ingestion/review and one synthetic writer
   review/approval/Medplum readback, targeted decision-engine and SonataFlow restarts,
   both isolation probes, then a timed single-component edit/build/redeploy cycle.
5. Write `dev_docs/spikes/kind-feasibility.md` with measured time/memory, architecture,
   runtime, obstacles and effort, an explicit go/no-go, and record decision 5. This
   inventory deliberately does **not** claim that exit test has passed.

## Verification and external cross-checks

Performed: tracked-file searches, call-site/template inspection, and local Helm render.
Not performed: cluster creation, image-manifest audit, software installation, live
CNI/OpenShell/SonataFlow test, browser flow, or recovery test. No runtime code changed.

Official documentation consulted to bound the proposed alternatives (documentation is
not compatibility proof for this repository's exact image/version combination):

- Kind rootless Docker/Podman: `https://kind.sigs.k8s.io/docs/user/rootless/`
- Kind custom CNI configuration: `https://kind.sigs.k8s.io/docs/user/configuration/`
- Upstream SonataFlow installation: `https://kiegroup.github.io/kogito-docs/serverlessworkflow/latest/cloud/operator/install-serverless-operator.html`
- OpenShell **v0.1.3** Kubernetes deployment: `https://docs.nvidia.com/openshell/v0.1.3/kubernetes/setup`
- OpenShell **v0.1.3** system requirements: `https://docs.nvidia.com/openshell/v0.1.3/reference/requirements/`
