# Bootstrap the external prerequisites

Run `scripts/bootstrap-prerequisites.sh` **before** installing the
carewright-operator or creating CPGIngester/CarePlanWriter resources. For the
full tested sequence, including operator installation and review-gated sample
runs, see [the OpenShift end-to-end guide](openshift-e2e.md). The script
prepares an **existing development Kubernetes or OpenShift cluster**; it does
not create a Kind cluster. It installs OpenShell 0.1.3 with unauthenticated
plaintext access on its *cluster-internal* Service. Do not use this configuration
on a shared production cluster or with real patient data.

**Portable prerequisites are not full Kind support.** The pipeline controllers
support [HTTPS Ingress exposure](ui-exposure.md) without the Route API, but this
script does not install a browser-facing ingress controller or configure its
DNS/TLS issuer. Full workload and browser validation remains separate; bootstrap
success alone does not establish the A1 go/no-go decision.

The installer needs Bash, `kubectl` or `oc`, `helm`, `jq`, `curl`, `openssl`,
standard shell utilities, valid cluster credentials, and cluster-admin permissions.
OpenShift additionally needs `oc` for SCC and internal-registry role grants.
A default StorageClass (or explicit `STORAGE_CLASS`) is required. OpenShift
OVN-Kubernetes is recognized automatically. On plain Kubernetes, or a different
OpenShift CNI, independently verify ingress **and** egress NetworkPolicy
enforcement before setting `CONFIRM_NETWORK_POLICY_ENFORCEMENT=1`. That flag is
an operator acknowledgement, **not** a network test performed by bootstrap.
Do not infer enforcement merely from accepting NetworkPolicy objects or from
a CNI's name. Some Kind versions include a policy controller in the default CNI:
the [December 10 Kind probe](../../dev_docs/spikes/kind-feasibility.md#december-10-2026-generalized-bootstrap-against-a-new-kind-cluster)
passed ingress and egress checks with the installed kindnet, without replacing
it. Verify your actual version and environment; a separate CNI is not an
unconditional requirement. The OpenShell CLI is
downloaded from the matching tagged GitHub release and checksum-verified if a
matching CLI is not already installed. Set `OPENSHELL_CLI` to a matching binary
to avoid the download.

## Cluster selection and platform-specific steps

| Setting | Behavior |
| --- | --- |
| `--kubeconfig FILE` | Use one explicit kubeconfig for Kubernetes, Helm, and OpenShift-specific commands. Otherwise inherit `KUBECONFIG` (including merged files) or the clients' default. |
| `--context NAME` / `KUBE_CONTEXT` | Select the same context for all three clients; the flag takes precedence. If omitted, resolve the current context once and pass it explicitly for the rest of the run. |
| `--platform auto\|openshift\|kubernetes` / `BOOTSTRAP_PLATFORM` | Default `auto`: discover the `config.openshift.io` API group. An explicit value must agree with discovery; discovery/auth failures stop the run rather than selecting Kubernetes. |
| `KUBE_CLI` | Binary name or path, without extra arguments. Defaults to `kubectl` if installed, otherwise `oc`. No `oc` binary is required on plain Kubernetes. |

The script never runs `config use-context` or rewrites kubeconfig. Prefer explicit
`--kubeconfig` **and** `--context` for local work while also using a remote cluster.
On OpenShift it retains namespace SCC UID/group selection, the sandbox
`privileged` SCC grant, OLM installation, optional console Route, and existing
internal-registry pull grants. On Kubernetes it uses the OpenShell chart's
security-context defaults and skips SCC annotations/grants and OpenShift registry
roles. It does not change Pod Security Admission or relax cluster security
policies: the cluster must already permit the pinned gateway/sandbox runtime.
Images must be pullable by the target nodes; skipping an OpenShift image-puller
grant does not configure registry credentials or load host Podman images into
Kind's containerd.

## Validation before installation

Before creating the target namespace or installing prerequisites, bootstrap
checks cluster/platform selection, the CNI acknowledgement, an LLM credential
source, Linux node architectures, the StorageClass, storage-backend compatibility,
and existing gateway compatibility. Fresh SonataFlow manifest installs also
select and render controller/proxy images at this stage. If SonataFlow CRDs
already exist, it also checks the operator's readiness at this stage; CRDs alone
are not sufficient. A wrong-version or differently configured Helm gateway, an
incompatible non-Helm gateway, an unhealthy existing SonataFlow operator, or a
missing StorageClass stops the run before prerequisite installation or an
OpenShell CLI download starts.

Readiness and gateway checks are repeated when those dependencies are reused.
This is not an atomic installer or rollback mechanism: new installations can
still fail later (for example, on an image pull or storage provisioning error).
Fix that failure and rerun; do not assume a failed install removed resources.

## SonataFlow platform readiness and optional services

New platforms use `spec.services: {}`. The optional `dataIndex` and `jobService`
objects are deliberately **absent**, not set to `enabled: false`: the pinned
SonataFlow 10.2.0 controller still creates their workloads when those objects
are present. Keeping an empty services block also avoids inheriting those
services from a cluster platform. Bootstrap does not require either service.

For reused platforms, bootstrap preserves configuration, waits for the current
`observedGeneration` and `Succeed=True`, and waits for Deployments/StatefulSets
controlled by that platform to roll out. `Succeed=True` alone is not proof that
optional service workloads are healthy. A platform with explicitly disabled
service objects stops with an actionable error rather than returning false-ready.
If a previous bootstrap created those objects, review their workloads and data
first, then remove the disabled service configuration and any unwanted owned
workloads as a separate administrator operation. Removing the configuration
alone does not guarantee the old controller will delete existing workloads.
Bootstrap does not silently rewrite or delete an existing platform or its data.

## OpenShift example

Run the deployment examples below from the **monorepo root**.

For a fresh namespace, put the LLM key in a local file outside this repository
and run. The default storage backend is **MinIO on both OpenShift and Kubernetes**,
matching the checked-in OpenShift walkthrough and pipeline overlay:

```sh
OPENSHELL_DEV_INSECURE=1 \
LLM_ORIGIN=https://api.enmaas.devshift.net \
LLM_MODEL=gpt-6-sol \
LLM_API_KEY_FILE=/private/path/to/llm-api-key \
carewright-operator/scripts/bootstrap-prerequisites.sh --namespace jrao-carewright
```

## Storage backend selection

`ARTIFACT_STORE_BACKEND=auto` (the default) selects **MinIO on both Kubernetes
and OpenShift**. ODF/NooBaa S3 is opt-in with `ARTIFACT_STORE_BACKEND=odf` and
requires an existing healthy ODF/Multicloud Object Gateway installation. The ODF
path has mock regression coverage but has **not yet been live-validated on
OpenShift**; keep it opt-in until that validation is complete. `odf` on plain
Kubernetes is rejected; bootstrap does not install ODF, emulate it, or silently
fall back to MinIO when explicit ODF selection fails. A StorageClass is still
needed by sandbox workspaces even when artifact storage uses ODF.

| Setting | Default / purpose |
| --- | --- |
| `ARTIFACT_STORE_BACKEND` | `auto` (MinIO on both platforms), `minio`, or explicit `odf` |
| `ODF_NAMESPACE` | `openshift-storage`; namespace containing the existing NooBaa system |
| `ODF_ACCOUNT_NAME` | Target CareWright namespace; dedicated NooBaaAccount created in `ODF_NAMESPACE` |
| `ODF_BACKING_STORE` | `noobaa-default-backing-store`; must be `Ready` with mode `OPTIMAL` |
| `ODF_S3_ENDPOINT` | `http://s3.<ODF_NAMESPACE>.svc.cluster.local:80`; override with a bare S3 origin |
| `ARTIFACT_BUCKET` / `PHI_BUCKET` | `cpg-artifacts` / `cpg-phi`; use unique names on shared ODF systems |
| `MINIO_IMAGE` | Explicit MinIO server / ODF S3-client image override; otherwise select a pinned amd64/arm64 default from cluster node architecture. Must include `/usr/bin/mc` and a shell. Mixed clusters require a suitable explicit image. |
| `MINIO_IMAGE_ARM64` | Override only the pinned native ARM64 Carewright mirror. |

### ODF account, buckets, and verification

Before any installation, the ODF path verifies the installed NooBaaAccount
`v1alpha1` schema (`allow_bucket_creation` and `default_resource`), a ready
NooBaa system, a healthy backing store, and ownership of reused account/credential
resources. It requires permissions in **both** the application namespace and
`ODF_NAMESPACE`. It never reads `noobaa-admin`.

The script creates a bootstrap-labelled **dedicated NooBaaAccount** with bucket
creation enabled on that backing store, waits for it to become Ready, and copies
its operator-generated `noobaa-account-<account>` Secret into the application
namespace as `carewright-odf-credentials`. Credentials remain in private
files/stdin or Kubernetes Secrets, never bootstrap output or host command-line
arguments. Only a destination Secret already owned by this bootstrap and tied
to the same source account can be refreshed; reruns pick up source key rotation.
Foreign accounts, orphaned source Secrets, and differently owned destinations
are rejected, not adopted.

A short-lived Job uses that **same account** to create both buckets and verify
write/read/delete of a unique synthetic probe object in **each** bucket. Missing
permissions, image failures, unhealthy storage and failed S3 operations stop
bootstrap. Successful Jobs are deleted; failed Jobs remain briefly for diagnosis
(with a 10-minute TTL). The image must be suitable for the node architecture and
OpenShift's restricted security context. The Job has no API token, a read-only
root filesystem, dropped capabilities and no privilege escalation.

This intentionally does **not** create two independent ObjectBucketClaims:
those claims can yield separate bucket-scoped accounts, while the pipeline API
has one shared S3 credential reference. Buckets created here are owned by the
one dedicated account and are not OBC-managed. The account may create additional
buckets; it is not a two-bucket-only IAM policy. Review this scope before any
production use. Bootstrap does not grant access to another account's buckets or
change bucket policies. For another namespace on a shared ODF system, choose
unoccupied bucket names, for example:

```sh
ARTIFACT_STORE_BACKEND=odf \
ARTIFACT_BUCKET=carewright-dev-artifacts \
PHI_BUCKET=carewright-dev-phi \
OPENSHELL_DEV_INSECURE=1 \
LLM_API_KEY_FILE=/private/path/to/llm-api-key \
carewright-operator/scripts/bootstrap-prerequisites.sh \
  --platform openshift --context <openshift-context> --namespace carewright-dev
```

The default endpoint is **cluster-internal HTTP**, consistent with this
synthetic-only development bootstrap; this does not establish transport security
for PHI. An HTTPS override keeps certificate verification enabled. A private CA
must already be trusted by **all** clients (the bucket Job, BFFs, and OpenShell
sandbox/proxy path); bootstrap does not distribute custom CA bundles and never
adds an insecure TLS bypass. Do not use an untrusted-certificate endpoint or
assume a successful HTTP probe proves HTTPS readiness.

ODF output uses the existing external S3 operator API, with no controller/API
change required:

```yaml
artifactStore:
  url: http://s3.openshift-storage.svc.cluster.local:80
  artifactBucket: cpg-artifacts
  phiBucket: cpg-phi
  credentials:
    type: carewright-odf
    secretRef:
      name: carewright-odf-credentials
```

Use the printed endpoint, profile and Secret in **both** pipeline CRs. Bootstrap
does not rewrite CRs, copy existing objects, remove MinIO/PVCs, delete accounts or
migrate credentials/providers already used by running pipelines. Existing MinIO
resources and the `carewright-minio` profile/Secret remain available for an
explicit rollback. The checked-in `jrao-carewright` overlay still references
MinIO, matching the default on both platforms. If opting into ODF, edit both
CRs to match the ODF output before applying them. Do not switch only the
URL while keeping MinIO credentials.

## Kubernetes / Kind prerequisites example

First provide an existing cluster with working DNS, dynamic storage, and a CNI
whose ingress/egress enforcement you have independently tested. Then either:

- Preinstall a compatible SonataFlow Operator and both CRDs. Bootstrap waits for
  `deployment/sonataflow-operator-controller-manager` in
  `sonataflow-operator-system` by default; set `SONATAFLOW_OPERATOR_NAMESPACE`
  and `SONATAFLOW_OPERATOR_DEPLOYMENT` for another installation.
- Set `SONATAFLOW_OPERATOR_MANIFEST` to a **reviewed local file or mirrored
  manifest URL**. It must include its namespace/RBAC, compatible CRDs (including
  the `sonataflow.org/v1alpha08` platform API), operator/controller configuration,
  and approved image references. The script selects the controller image for the
  **cluster node architecture**, renders a temporary installer, and applies it only
  when the two CRDs are not both present. It uses server-side apply to avoid
  large-CRD annotation limits without forcing field ownership. It waits for their
  establishment and that Deployment's rollout. It does not upgrade or image-patch
  a preinstalled operator on rerun.

There is deliberately **no default upstream SonataFlow installer on Kubernetes**.
Review and mirror the operator, sidecars, and every runtime/builder/service image
referenced in its configuration, not just the Deployment image, under the
project's `quay.io/carewright` registry policy. The manifest variable does not
validate registry access or the architecture/version of arbitrary image overrides.
Only the selected controller Deployment's `manager` and `kube-rbac-proxy` image
fields and pull policies are rewritten; runtime/builder/service references,
image pull Secrets, and other resources are preserved. OpenShift can also use
this explicit manifest path instead of OLM. If CRDs already exist without a ready
matching controller, bootstrap stops rather than silently replacing it.

### SonataFlow architecture selection

Read-only preflight reads nodes from the **selected kubeconfig/context**, using
reported Linux `status.nodeInfo.architecture` and matching `kubernetes.io/arch`
and `kubernetes.io/os` labels. It excludes cordoned/non-Linux nodes and fails if
it cannot read a usable, consistently labelled inventory. It never uses the
workstation's `uname` for container-image selection. Node read permission is
therefore required even when reusing an existing operator. The OpenShell CLI
still uses the workstation architecture, because it executes locally.

For a **fresh manifest-based install**:

| Setting | Behavior |
| --- | --- |
| `SONATAFLOW_NODE_ARCH` | Auto-selects a homogeneous `amd64` or `arm64` cluster. Mixed clusters require an explicit available `amd64` or `arm64` target; unsupported architectures fail closed. |
| `SONATAFLOW_OPERATOR_IMAGE_AMD64` | Required reviewed amd64 controller image. No default is invented under an unpublished Carewright mirror or Docker Hub. |
| `SONATAFLOW_OPERATOR_IMAGE_ARM64` | Defaults to the public Carewright mirror of the unofficial SonataFlow **10.2.0** rebuild, `quay.io/carewright/sonataflow-operator@sha256:297050432f231e9a4d0e77f094f9c2f5ea84ad7e763bef0454a3b7c71d43cc37`. Override for another reviewed compatible release. |
| `SONATAFLOW_RBAC_PROXY_IMAGE` | Required reviewed multiarch or target-architecture proxy image. Do not retain the unavailable `gcr.io/kubebuilder/kube-rbac-proxy:v0.13.1`. |

The rendered Deployment gets Linux/selected-architecture node selectors, keeping
other selectors. This prevents an ARM-only controller landing on an amd64 node
in a mixed cluster. Both containers get `imagePullPolicy: Always`. Rendering is
offline via the selected client's embedded Kustomize (including the Kubernetes
1.33 client), before creating cluster resources; the original installer is never
edited. Deployment annotations record the selected controller/proxy references
and pull policy; no additional resource is needed for image selection. Missing/ambiguous Deployments or missing named
containers fail during preflight. The supplied installer must use container
names `manager` and `kube-rbac-proxy` and match the selected controller's
CRD/config/runtime version. The built-in ARM64 image is **10.2.0 only**, not a
version-independent substitute for arbitrary installers.

**Registry access remains required.** The three pinned bootstrap image defaults
are published under `quay.io/carewright`; the immutable references are listed
below. They are digest-preserving copies of the previously tested images, not
new builds. On **December 15, 2026**, all three were pulled from these mirrors
with `skopeo copy --src-no-creds --all --preserve-digests`; the downloaded
manifest SHA-256 values matched the pins, and image configs reported the expected
Linux architectures. These registry checks are not new cluster/runtime tests.
Other private overrides still need valid pull Secrets;
bootstrap does not copy local Podman logins, create registry credentials, change
repository visibility, or install emulation. The separate RBAC proxy still
requires an explicit reviewed image; mirroring the controller does not supply it.
See the [ARM64 build record](../../dev_docs/spikes/sonataflow-arm64-build.md)
for provenance and the proxy digest used in the isolated Kind test.

| Default | Platform | Immutable reference |
| --- | --- | --- |
| MinIO | Linux/amd64 | `quay.io/carewright/minio@sha256:9c25bac3d44ef57943e1ed9ca808a6c6c04d128a5e38937db6818a16a4aa5473` |
| MinIO native rebuild | Linux/arm64 | `quay.io/carewright/minio@sha256:2f38488b47178bdf5f553fe46e0c85ee54bb61217263c8f0e4f1e2aa8e3eb4f0` |
| SonataFlow 10.2.0 native rebuild | Linux/arm64 | `quay.io/carewright/sonataflow-operator@sha256:297050432f231e9a4d0e77f094f9c2f5ea84ad7e763bef0454a3b7c71d43cc37` |

**OpenShift OLM and preinstalled controllers:** their images are not rewritten.
OLM retains vendor-managed controller/proxy selection and reconciliation; do not
inject the community ARM build into a Red Hat subscription. Existing controllers
must pass readiness checks. Image/architecture changes to an existing installation
remain a separate, explicit administrator operation, not a bootstrap upgrade.

The following is a template; replace paths/image placeholders with reviewed
artifacts. For homogeneous Linux node inventories, bootstrap selects the
existing amd64 MinIO default or the verified native ARM64 rebuild automatically,
using the remote nodes rather than the workstation architecture. Automatic
single-architecture defaults also pin newly created MinIO/server and S3-client
Job scheduling to Linux and that architecture. Explicit `MINIO_IMAGE` overrides
win; on a mixed/unsupported inventory an explicit image supporting all eligible
Linux nodes is required. All selected images must include `/usr/bin/mc` and a
shell. See the [ARM64 build record](../../dev_docs/spikes/minio-arm64-build.md).
Bootstrap does not install emulation or mirror images.

```sh
# Only after independent ingress AND egress enforcement tests have passed:
OPENSHELL_DEV_INSECURE=1 \
CONFIRM_NETWORK_POLICY_ENFORCEMENT=1 \
LLM_API_KEY_FILE=/private/path/to/llm-api-key \
MINIO_IMAGE='quay.io/carewright/minio:<verified-tag-or-digest>' \
SONATAFLOW_OPERATOR_MANIFEST=/absolute/path/to/reviewed-mirrored-sonataflow.yaml \
SONATAFLOW_OPERATOR_IMAGE_AMD64='quay.io/carewright/sonataflow-operator:<verified-amd64-tag>' \
SONATAFLOW_OPERATOR_IMAGE_ARM64='quay.io/carewright/sonataflow-operator:<verified-arm64-tag>' \
SONATAFLOW_RBAC_PROXY_IMAGE='quay.io/carewright/kube-rbac-proxy:<verified-multiarch-tag>' \
carewright-operator/scripts/bootstrap-prerequisites.sh \
  --platform kubernetes \
  --kubeconfig /absolute/path/to/local-kubeconfig \
  --context kind-carewright-local \
  --namespace carewright-local
```

The image references above are **placeholders, not claims that those mirrors
have been published**. Supply reviewed artifacts that actually exist. Only the
controller variable for the selected architecture is needed; omit the ARM64
override only when using the pinned Carewright 10.2.0 ARM64 rebuild.
Omit `SONATAFLOW_OPERATOR_MANIFEST` and image settings if the operator is already
installed and ready.
A fresh Kubernetes cluster without either option fails before namespace creation
or prerequisite installation. `EXPOSE_MINIO_CONSOLE=1` is rejected on Kubernetes
before installation; for local console access, use an explicitly targeted
loopback port-forward instead:

```sh
kubectl --kubeconfig /absolute/path/to/local-kubeconfig \
  --context kind-carewright-local -n carewright-local \
  port-forward --address 127.0.0.1 service/minio 9001:9001
```

## Shared resources and reruns

If the namespace already contains `llm-api-key` with `OPENAI_API_KEY` or
`LLM_API_KEY`, `LLM_API_KEY_FILE` is optional. The script creates
`carewright-llm-credentials` with the `LLM_API_KEY` key for operator-managed
provider registration. It never prints key values. Existing credential Secrets
are reused on the MinIO path; on rerun it adds or refreshes the two AWS-named aliases in
`carewright-artifact-credentials` from its existing `ARTIFACT_STORE_*` keys,
without changing those legacy keys. A missing MinIO root password is
generated and stored in the `minio-credentials` Secret. For this first-pass
development setup, `carewright-artifact-credentials` copies those root
credentials under both the legacy `ARTIFACT_STORE_*` keys and the AWS-named
keys required for OpenShell SigV4 signing when that Secret is absent. An
existing compatible Secret is reused, including one backed by a separately
scoped MinIO account. Use a scoped account before treating this as
production-ready.

On a fresh cluster, the script installs the pinned Agent Sandbox controller and
the SonataFlow Operator (from OpenShift OperatorHub by default on OpenShift,
or the supplied manifest as described above). It then provisions the selected
artifact-store backend: a MinIO PVC/Deployment/Service and buckets, or an account
and buckets in the existing ODF system. It installs OpenShell from its pinned
Helm chart; imports the selected `carewright-minio` or `carewright-odf` profile
and the `carewright-openai` **profile**; creates a cluster-only
`openshell-service-proxy` Deployment and Service for sandbox HTTP; creates a
`SonataFlowPlatform`; and grants the sandbox and default workload ServiceAccounts
image-pull access from `IMAGE_SOURCE_NAMESPACE` on OpenShift if that namespace exists. Provider *instances*
are deliberately not created here: the SandboxRequest controller creates them
from the referenced Secrets when pipeline CRs use `credentials`.

OpenShell 0.1.3 returns sandbox service URLs below `openshell.localhost`. That
name resolves to loopback in ordinary Pods, so the operator detects the
bootstrap-managed Service and publishes in-cluster URLs through it. No extra
operator setting is required. `OPENSHELL_SERVICE_PROXY_URL` can override the
proxy base URL for a custom deployment.

The proxy accepts `/<sandbox>--<service>/...`, restores the gateway's virtual
Host header, and forwards to the OpenShell gateway Service. It has no public
Route. A NetworkPolicy limits callers to operator-managed pipeline Pods and
OpenShell supervisors. Requests still traverse the gateway and supervisor;
they do not connect directly to sandbox workload Pods. `OPENSHELL_SERVICE_PROXY_IMAGE`
overrides the default Red Hat UBI Nginx image if your cluster needs a mirror.

Application-key creation is deferred to the operator by default
(`OPERATOR_MANAGED_SECURITY=1`). On pipeline CRs, `spec.security.managedSecrets`
defaults to true, while `spec.security.localCredentialFiles` defaults to false.
The synthetic `jrao-carewright` manifests explicitly enable local files; other
deployments must supply an alternative local credential delivery mechanism or
make a deliberate opt-in. Provider files expose selected keys via a **NON-SECRET**
config channel: review [Managed application security](managed-application-security.md)
before deployment or upgrade. Set `OPERATOR_MANAGED_SECURITY=0` for legacy
script-based application-key generation. External LLM/storage credentials are
not skipped by this setting.

The script reuses compatible resources on rerun. It updates an existing
selected S3 profile if its credential declarations or S3 SigV4
signing settings differ from the bootstrap template. It updates the image of a
MinIO Deployment it created when `MINIO_IMAGE` changes, but does not replace
the Deployment, its storage, or the image of a separately managed MinIO
Deployment. It does not perform a gateway-version migration. When upgrading an
existing 0.1.1 Helm release to 0.1.3, first back up any sandbox workspace data
you need and delete the old sandboxes, then upgrade the chart with
`--reset-then-reuse-values` so the new `gatewayConfig.openshell.version = 2`
default is included. `--reuse-values` alone can omit that header and prevent
the gateway from starting. A compatible
non-Helm OpenShell gateway can be reused without being adopted into Helm; set
`OPENSHELL_RELEASE` if its name differs from `<namespace>-openshell`. The script
stops with a conflict message when it cannot safely reuse a resource. The SonataFlow package, channel, and catalog source
can be overridden with `SONATAFLOW_PACKAGE`, `SONATAFLOW_CHANNEL`, and
`SONATAFLOW_SOURCE` if auto-discovery does not fit your cluster. The pinned MinIO defaults are architecture-specific. `amd64` retains the public
`quay.io/carewright/minio` mirror digest from `RELEASE.2025-09-07T16-13-09Z`.
A homogeneous `arm64` cluster automatically selects the native ARM64 rebuild
with MinIO `RELEASE.2025-10-15T17-29-55Z` and bundled `mc` at
`quay.io/carewright/minio@sha256:2f38488b47178bdf5f553fe46e0c85ee54bb61217263c8f0e4f1e2aa8e3eb4f0`.
The identical image content at its original registry location passed the actual
MinIO bootstrap functions on ARM64 Kind; the Carewright mirror passed anonymous
pulling on December 15 as recorded above. This is not multiarch and does not
replace the amd64 default.
`MINIO_IMAGE` overrides selection explicitly; `MINIO_IMAGE_ARM64` overrides only
the native ARM64 default.
Overrides must contain `/usr/bin/mc` for bucket initialization. Mixed or
unsupported node inventories require an explicit image supporting all eligible
Linux nodes; bootstrap will not silently choose one single-architecture image.
The ARM64 build intentionally uses a patched release rather than reproducing the
amd64 default's September 2025 version, which still needs a separate security
update/review.
See the [ARM64 build/verification record](../../dev_docs/spikes/minio-arm64-build.md)
for the security advisory, source/provenance, test limits and usage.
`STORAGE_CLASS`,
`MINIO_STORAGE`, `AGENT_SANDBOX_VERSION`, `AGENT_SANDBOX_MANIFEST` (a
local or mirrored manifest), `OPENSHELL_VERSION`, `LLM_ORIGIN`,
`LLM_MODEL`, and `IMAGE_SOURCE_NAMESPACE` are also configurable. Set
`EXPOSE_MINIO_CONSOLE=1` with `ARTIFACT_STORE_BACKEND=minio` on OpenShift for an
optional HTTPS MinIO console Route. The ODF path creates no MinIO server, PVC,
Service or console Route.

The final output gives the gateway URL, selected S3 URL and buckets, workspace,
and the `credentials` references for later pipeline CRs. For example, with the
explicit MinIO override on OpenShift:

```yaml
artifactStore:
  url: http://minio.jrao-carewright.svc.cluster.local:9000
  artifactBucket: cpg-artifacts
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
```

The `jrao-carewright` overlay targets `https://api.enmaas.devshift.net` with
model `gpt-6-sol` and a 600-second per-request timeout. For a fresh
bootstrap using that overlay, set `LLM_ORIGIN=https://api.enmaas.devshift.net`
and `LLM_MODEL=gpt-6-sol`, and provide an API key for that service.
Configure the bare origin here and in `spec.llm.url`: the application appends
`/v1` to inference requests. The profile ID remains `carewright-openai` for
compatibility, but its endpoint must match the origin. The bootstrap script
stops if an existing profile points to a different host; follow the
[explicit endpoint recovery steps](openshift-e2e.md#existing-namespace-endpoint-recovery)
before rerunning it with the new `LLM_ORIGIN`. Merely changing a pipeline CR's
URL does not change the gateway profile. On rerun an existing
`carewright-llm-credentials` Secret is reused even when
`LLM_API_KEY_FILE` points to a different file; rotate that Secret separately
if needed.

The script does **not** install carewright-operator, its CRDs, pipeline CRs,
SandboxRequests, per-sandbox egress policies, UI/BFF Deployments, or UI/workflow
Routes. Those are the operator's responsibility after bootstrap. The checked-in
pipeline samples still use managed MinIO and externally registered LLM
`credentialsProvider` names; change them to the printed external URL and
`credentials` blocks before applying them with this bootstrap setup.

## Removing an abandoned bootstrap environment

Bootstrap has **no teardown or automatic rollback**. Deleting the application
namespace is not a complete uninstall: ODF accounts/buckets and cluster-scoped
operator resources can outlive it. Inventory actual names and installation
sources first; shared or pre-existing resources must not be removed just because
bootstrap reused them.

1. Back up any artifacts, PHI, workspace/PVC data, and credentials needed for
   recovery under your retention policy. Stop new runs, delete the pipeline CRs,
   and wait for their SandboxRequests and finalizers to finish while the
   CareWright operator, OpenShell gateway, and prerequisite controllers remain
   running. Do not force-remove finalizers.
2. Review the inventory below. Remove only resources dedicated to the abandoned
   environment after confirming no other namespace or application uses them.
   Uninstall its OpenShell Helm release before removing its namespace. Inspect
   PVC/PV reclaim policies: deleting a namespace can destroy local MinIO and
   sandbox data, while a retained PV may require separate administrator cleanup.
3. Remove shared controllers/cluster-scoped resources **last**, and only if they
   were installed for this environment and no users remain. CRD deletion deletes
   custom resources cluster-wide; it is not namespace cleanup. Do not run a bulk
   delete against the supplied installer without reviewing every object.

| Location | Objects to inventory and removal considerations |
| --- | --- |
| Application namespace | `SonataFlowPlatform`, bootstrap MinIO Deployment/Service/`minio-data` PVC and optional console Route, OpenShell Helm release/workspace PVCs, service proxy Deployment/Service/NetworkPolicy, bootstrap credential Secrets, and any failed `carewright-odf-buckets-*` Jobs. Namespace deletion does not clean up the rows below. |
| `ODF_NAMESPACE` (default `openshift-storage`), **ODF opt-in only** | Dedicated `NooBaaAccount` named `ODF_ACCOUNT_NAME` (default: app namespace), labelled `app.kubernetes.io/managed-by=carewright-bootstrap` and `carewright.io/namespace=<app-namespace>`; its generated `noobaa-account-<account>` Secret. Confirm account ownership and all bucket consumers. Decide retention/removal of `ARTIFACT_BUCKET` and `PHI_BUCKET` through the supported ODF/S3 procedure **before** deleting/revoking the account. Buckets are not OBC-managed; do not assume account or namespace deletion removes their data. Verify the generated Secret's lifecycle after account removal; never delete a reused/shared Secret. The app namespace's copied `carewright-odf-credentials` Secret is not the source account. Do not remove the shared NooBaa system, backing store, S3 Service, or ODF installation. |
| SonataFlow manifest installation (Kubernetes or explicit manifest on OpenShift) | Exact resources in the reviewed `SONATAFLOW_OPERATOR_MANIFEST`: controller Deployment/configuration/ServiceAccounts and namespaced RBAC in `SONATAFLOW_OPERATOR_NAMESPACE` (default `sonataflow-operator-system`), plus ClusterRoles, ClusterRoleBindings and SonataFlow CRDs, including `sonataflows.sonataflow.org` and `sonataflowplatforms.sonataflow.org`. Names depend on the supplied installer. Inspect SonataFlow resources and controller use across **all** namespaces before removing anything. |
| OpenShift OLM installation | If installed solely for this environment, review the `carewright-sonataflow` Subscription, installed CSV, OperatorGroup and operator namespace (`openshift-serverless-logic` by default) through the supported OLM uninstall procedure. A reused Subscription/OperatorGroup is not bootstrap-owned. OLM uninstall may leave CRDs and operands; inventory them separately and preserve shared installations. |
| Agent Sandbox installation | `agent-sandbox-system` controller/workloads, RBAC and CRDs from the pinned or supplied `AGENT_SANDBOX_MANIFEST`, including `sandboxes.agents.x-k8s.io`. Remove only after all sandboxes in all namespaces are gone and no other users remain. |
| OpenShift access grants | Review bootstrap-added `privileged` SCC access for the gateway sandbox ServiceAccount and `system:image-puller` grants for that sandbox/default ServiceAccount in `IMAGE_SOURCE_NAMESPACE`. Remove only the abandoned namespace's subjects; never delete shared SCCs or role bindings wholesale. |

Use the **same explicit kubeconfig/context** as installation for inventory and
any administrator-approved removal. Metadata-only inventory examples (substitute
the actual context/namespaces/account; do not dump Secret data):

```sh
kubectl --context <target-context> -n <app-namespace> get sandboxrequests,sonataflows,sonataflowplatforms,pvc
kubectl --context <target-context> -n <odf-namespace> get noobaaaccounts.noobaa.io \
  -l 'app.kubernetes.io/managed-by=carewright-bootstrap,carewright.io/namespace=<app-namespace>'
kubectl --context <target-context> get sonataflows,sonataflowplatforms -A
kubectl --context <target-context> get sandboxes.agents.x-k8s.io -A
```

These are inventory commands, not a teardown script. Do not display credentials
or place them in shell arguments, tickets, or committed cleanup manifests.

## Application sessions and credentials

By default, the operator creates application Secrets after bootstrap. With
`OPERATOR_MANAGED_SECURITY=0`, bootstrap creates `carewright-service-tokens`,
`carewright-approval-signing-key`, `carewright-session-signing-key` and
`carewright-ingester-signing-key` if absent and validates the required keys on reuse. It imports credential-only `carewright-service-tokens` and `carewright-approval-signing` OpenShell profiles, granting no endpoint access. Both pipelines reference `spec.serviceTokens`. Writer alone references `spec.approvalSigning` and `spec.sessionSigning`; ingester uses `spec.signing`. Session and ingester signing fields are plain `secretRef` entries, without OpenShell providers. Validate these profiles against the installed gateway before deploying; local gateway validation and cluster runtime probes are not substitutes for each other.

Writer `spec.smart` supplies Secret-backed credentials (`SMART_CLIENT_ID`, `SMART_CLIENT_SECRET`), issuer allowlist, exact public origin/redirect URI, scopes, and optional internal FHIR base. Medplum must register the UI Route's `/api/v1/launch` and `/api/v1/launch/callback` paths. Backend secrets never enter the UI. The BFF receives individual Secret keys; only the FHIR publication sandbox receives the signing provider. Workflow pods receive token references, and callback components receive the workflow origin. Reconcile uses a single BFF replica and Recreate updates; custom BFF commands must retain one worker and disable access logging.

From the repository root, run `carewright-operator/scripts/ingester-launch-link.sh <namespace> <cpgingester-name>` to mint an operator session link. Its token remains in the pod; the printed URL is a ten-minute, single-use bearer credential. Sign out from the UI to revoke the session. Run `tests/security/access-matrix.sh` for deployment boundaries and record the manual clinician launch/review/logout path. See the root `docs/security.md` for the full access/secret inventory and accepted gaps.

## Bootstrap regression checks

Run from `carewright-operator/`:

```sh
bash -n scripts/bootstrap-prerequisites.sh
go test ./internal/bootstrap
```

The Go tests execute the Bash functions with fail-closed mock Kubernetes/Helm
clients, including OpenShift and Kubernetes paths, target propagation, discovery
failures, CNI acknowledgement, SonataFlow installation/readiness, and ownership
safeguards. Architecture tests cover remote amd64/arm64 nodes, mixed clusters,
cordoned/Windows nodes, missing node permissions/labels, and explicit-target
validation. Offline rendering tests use a real `kubectl kustomize` when available
(skipped if `kubectl` is absent), checking named-container image selection,
architecture scheduling, pull-policy/pull-Secret preservation, unrelated-resource
preservation, and fail-closed missing-container/Deployment behavior. These renders
were also verified with Kubernetes 1.33 and 1.36 clients. Storage tests cover backend defaults/overrides, ODF health/schema and
ownership gates, isolated credential copying/refresh, both bucket probes including
a PHI-bucket write failure, and S3 profile rendering. They parse the generated
Job as a Kubernetes object and execute its shell against a stub S3 client.
Entry-point tests also execute the complete script with mock clients:
invalid prerequisites must fail without a mutation or download attempt; a valid
preflight reaches a mock that refuses the first namespace-creation attempt.
They are included by `make test`. These checks do not install resources or
substitute for an end-to-end deployment on either platform.


### Full local bootstrap verification (December 11, 2026)

The complete entrypoint and an unchanged rerun passed on a Podman-backed
Linux/ARM64 Kind cluster (Kubernetes 1.34.0), using the approved public ARM64
MinIO/SonataFlow rebuilds and a compatible proxy. Independent checks confirmed
all prerequisite workloads Ready, both PVCs Bound, the current SonataFlowPlatform
generation successful with no unwanted optional service workloads, four gateway
profiles valid, and synthetic write/read/delete in both artifact buckets.
The rerun preserved resource/Pod/controller identities, configuration, credentials,
and profile versions. See the [full verification record and limits](../../dev_docs/spikes/kind-feasibility.md#december-11-2026-complete-prerequisites-bootstrap-and-rerun-passed).

This proves the local **development prerequisites** path, not full application
portability, real inference, or universal platform/architecture compatibility.
No live OpenShift/ODF test is implied by the local result.
