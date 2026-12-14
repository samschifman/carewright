# Bootstrap the external prerequisites

Run `scripts/bootstrap-prerequisites.sh` **before** installing the
carewright-operator or creating CPGIngester/CarePlanWriter resources. For the
full tested sequence, including operator installation and review-gated sample
runs, see [the OpenShift end-to-end guide](openshift-e2e.md). The script
is for development OpenShift clusters: it installs OpenShell **0.1.12** with
verified server TLS and audience-bound Kubernetes ServiceAccount token
validation. Gateway role checks are deliberately disabled, so any accepted
issuer/audience token has broad management authority. Do not use this setup
as a production authorization boundary or with real patient data.

The SandboxRequest controller defaults to `serviceaccount`; the
`gateway-serviceaccount` component is enabled in the `jrao-carewright` overlay.
See [controller authentication](openshell-controller-auth.md) for issuer metadata
access, the authentication-only decision, replaceable server PKI, vendor-image
mirrors, CLI use, migration precautions, and remaining A3 acceptance work.
The gateway has native contract tests and a dedicated real-cluster
[A3 acceptance suite](gateway-a3-acceptance.md), including Kind CI. OpenShift
runtime acceptance remains a separate required run.

The installer needs `oc`, `helm`, `jq`, `curl`, `openssl`, Python 3, and cluster-admin
permissions. It checks for an OpenShift OVN-Kubernetes CNI, a default
StorageClass, and a logged-in `oc` session. A different CNI is allowed only
after independently verifying ingress **and** egress NetworkPolicy enforcement
and setting `CONFIRM_NETWORK_POLICY_ENFORCEMENT=1`. The OpenShell CLI is
downloaded from the matching tagged GitHub release and checksum-verified if a
matching CLI is not already installed. Set `OPENSHELL_CLI` to a matching binary
to avoid the download.

For a fresh namespace, put the LLM key in a local file outside this repository
and run:

```sh
LLM_ORIGIN=https://api.enmaas.devshift.net \
LLM_MODEL=gpt-6-sol \
LLM_API_KEY_FILE=/private/path/to/llm-api-key \
scripts/bootstrap-prerequisites.sh --namespace jrao-carewright
```

If the namespace already contains `llm-api-key` with `OPENAI_API_KEY` or
`LLM_API_KEY`, `LLM_API_KEY_FILE` is optional. The script creates
`carewright-llm-credentials` with the `LLM_API_KEY` key for operator-managed
provider registration. It never prints key values. Existing credential Secrets
are reused; on rerun it adds or refreshes the two AWS-named aliases in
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
the SonataFlow Operator from the available OpenShift OperatorHub catalog. It
then creates the MinIO PVC, Deployment, Service, `cpg-artifacts` and `cpg-phi`
buckets; installs OpenShell from its pinned Helm chart; imports the
`carewright-minio` and `carewright-openai` **profiles**; creates a cluster-only
`openshell-service-proxy` Deployment and Service for sandbox HTTP; creates a
`SonataFlowPlatform`; and grants the sandbox and default workload ServiceAccounts
image-pull access from `IMAGE_SOURCE_NAMESPACE` if that namespace exists. Provider *instances*
are deliberately not created here: the SandboxRequest controller creates them
from the referenced Secrets when pipeline CRs use `credentials`.

OpenShell returns sandbox service URLs below `openshell.localhost`. That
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

Gateway provisioning is shared with Kind through `scripts/bootstrap-openshell.sh`.
That gateway-only entry point requires an existing namespace, AgentSandbox CRD
and default StorageClass; it does not install MinIO, SonataFlow or LLM profiles.
It accepts `KUBECTL`, `KUBE_CONTEXT` and `OPENSHELL_PLATFORM=auto|kind|openshift`
without changing the global context. Authenticated discovery metadata pins any
cross-origin HTTPS JWKS origin exactly; Python 3 parses and validates those URLs.

The script reuses compatible resources on rerun. It updates an existing
`carewright-minio` profile if its credential declarations or MinIO SigV4
signing settings differ from the bootstrap template. It updates the image of a
MinIO Deployment it created when `MINIO_IMAGE` changes, but does not replace
the Deployment, its storage, or the image of a separately managed MinIO
Deployment. Gateway settings/version changes require backups, draining both
sandboxes and SandboxRequests, and `OPENSHELL_MIGRATE_GATEWAY=1`; non-Helm
gateways require manual migration. Bootstrap uses `--reset-values` and its owned
values file so stale insecure/mTLS settings are not retained. Gateway,
supervisor and sandbox runtime images are versioned together; mirror
`quay.io/carewright/openshell-{gateway,supervisor,sandbox}:0.1.12` before rollout.
Read the upstream 0.1.12 migration/rollback restrictions before upgrading.

If issuer discovery is not already public, review
`OPENSHELL_ENABLE_PUBLIC_DISCOVERY=1` (a cluster-wide public-metadata binding,
not management or token issuance permission). `OPENSHELL_ISSUER_CA_FILE`
overrides the default Kubernetes API CA for issuer HTTPS. The script exports
public gateway trust and endpoint ConfigMaps for the operator and service proxy.
Use `OPENSHELL_TLS_MODE=external` with the resource contract in the auth guide
to replace development certificate issuance without controller changes.

The SonataFlow package, channel, and catalog source can be overridden with
`SONATAFLOW_PACKAGE`, `SONATAFLOW_CHANNEL`, and `SONATAFLOW_SOURCE` if
auto-discovery does not fit your cluster. The pinned
MinIO image defaults to the public `quay.io/jrao/minio` mirror pinned to an
`amd64` digest from the `RELEASE.2025-09-07T16-13-09Z` image. Set
`MINIO_IMAGE` to another pullable image for other architectures or registries;
it must include `/usr/bin/mc` for bucket initialization. `STORAGE_CLASS`,
`MINIO_STORAGE`, `AGENT_SANDBOX_VERSION`, `AGENT_SANDBOX_MANIFEST` (a
local or mirrored manifest), `OPENSHELL_VERSION`, `LLM_ORIGIN`,
`LLM_MODEL`, and `IMAGE_SOURCE_NAMESPACE` are also configurable. Set
`EXPOSE_MINIO_CONSOLE=1` for an optional HTTPS MinIO console Route; the in-cluster
MinIO API Service is always created.

The final output gives the gateway URL, MinIO URL and buckets, workspace, and
the `credentials` references for later pipeline CRs. For example:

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

## Application sessions and credentials

Bootstrap creates `carewright-service-tokens`, `carewright-approval-signing-key`, `carewright-session-signing-key` and `carewright-ingester-signing-key` if absent and validates the required keys on reuse. It imports credential-only `carewright-service-tokens` and `carewright-approval-signing` OpenShell profiles, granting no endpoint access. Both pipelines reference `spec.serviceTokens`. Writer alone references `spec.approvalSigning` and `spec.sessionSigning`; ingester uses `spec.signing`. Session and ingester signing fields are plain `secretRef` entries, without OpenShell providers. Validate these profiles against the installed gateway before deploying; local gateway validation and cluster runtime probes are not substitutes for each other.

Writer `spec.smart` supplies Secret-backed credentials (`SMART_CLIENT_ID`, `SMART_CLIENT_SECRET`), issuer allowlist, exact public origin/redirect URI, scopes, and optional internal FHIR base. Medplum must register the UI Route's `/api/v1/launch` and `/api/v1/launch/callback` paths. Backend secrets never enter the UI. The BFF receives individual Secret keys; only the FHIR publication sandbox receives the signing provider. Workflow pods receive token references, and callback components receive the workflow origin. Reconcile uses a single BFF replica and Recreate updates; custom BFF commands must retain one worker and disable access logging.

From the repository root, run `carewright-operator/scripts/ingester-launch-link.sh <namespace> <cpgingester-name>` to mint an operator session link. Its token remains in the pod; the printed URL is a ten-minute, single-use bearer credential. Sign out from the UI to revoke the session. Run `tests/security/access-matrix.sh` for deployment boundaries and record the manual clinician launch/review/logout path. See the root `docs/security.md` for the full access/secret inventory and accepted gaps.
