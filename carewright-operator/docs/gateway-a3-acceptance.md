# A3 gateway authentication acceptance

This suite exercises the **deployed controller and real OpenShell 0.1.12**.
It uses synthetic workloads only; it needs no LLM, MinIO or SonataFlow.
It complements the faster native gateway/API-server contract tests in
`scripts/test-gateway-serviceaccount.sh`.

## Required observations

| Evidence row | Required observation |
| --- | --- |
| `anonymous-refusal` | Unlabelled in-namespace Pod's sandbox-creation RPC without a credential returns gRPC `Unauthenticated` (16), over verified TLS. |
| `wrong-audience-refusal` | The same RPC with an ordinary default-ServiceAccount API-audience token returns `Unauthenticated`. |
| `malformed-token-refusal` | The same RPC with a malformed JWT returns `Unauthenticated`. |
| `controller-authentication-failure-status` | Deliberately wrong audience on this test controller produces `Ready=False / GatewayAuthenticationFailed` on its request. |
| `controller-create` | Restoring the audience lets that deployed controller reach `Ready=True`, with a sandbox ID and an AgentSandbox-owned Ready workload Pod. |
| `kubelet-rotation` | Kubelet actually replaces the projected token; after the original JWT expires, the **same controller Pod without restart** creates a second Ready sandbox. |
| `controller-delete` | Controller deletion completes request finalizers and removes native AgentSandbox resources. |

Timeout, DNS/TLS failure, Pod startup failure, `PermissionDenied`, and invalid
RPC arguments **cannot** pass a refusal row. No fake gateway, status patch or
manual token-file replacement is used for acceptance. The real-token expiry
wait takes roughly ten minutes; do not replace it with a shorter artificial
file-rotation test.

The test manager image contains the normal production `/manager` plus the
**test-only** `/a3-probe` observer. The observer emits a token SHA-256 fingerprint
and expiry, never its value. It does not validate tokens itself. The synthetic
sandbox image contains a static HTTP responder and a minimal filesystem
directory skeleton required by the normal OpenShell/Landlock checks. These
helpers are not added to production images and do not disable runtime protection.

## Disposable Kind run (also CI)

From `carewright-operator/`, with Go, Docker or Podman, Kind, kubectl, Helm,
Python 3, curl, jq and OpenSSL available:

```sh
scripts/test-gateway-a3-kind.sh
# For Podman:
CONTAINER_ENGINE=podman KIND=/path/to/kind scripts/test-gateway-a3-kind.sh
```

CI's `gateway-a3` job installs checksum-verified Kind v0.33.0 and runs the same
script. The script creates a randomly named cluster and a **private kubeconfig**;
it never selects a global context or reuses existing clusters. It installs the
AgentSandbox controller and operator CRDs, builds candidate manager/probe
images, loads them and the pinned gateway images under local Carewright names,
and invokes the generic runner. Upstream image pulls/tagging happen on the
workstation only; this neither pushes images nor proves production mirrors
exist. The Kind node is pinned by release and digest in the script.

Both Kind and OpenShift call `scripts/bootstrap-openshell.sh`, including its
OIDC/TLS values and exported public connection/trust ConfigMaps. Acceptance
calls bootstrap twice to verify compatible-release reuse. Platform-specific
UID/SCC handling is separate from the common authentication configuration.

## OpenShift run

Use a **dedicated test cluster/project boundary**, synthetic data, an explicit
single-file kubeconfig and context, installed AgentSandbox controller and
SandboxRequest CRD, and cluster-admin bootstrap privileges. Build and publish
candidate **test-only** manager/probe images under `quay.io/carewright`; use the
Containerfiles in `test/a3/` and `test/a3probe/`. The latter build context needs
`a3-probe` and the `rootfs/` directory skeleton prepared by the Kind runner.
Mirror the pinned OpenShell vendor images first.

```sh
KUBECONFIG=/private/path/to/test-kubeconfig KUBE_CONTEXT=explicit-test-context \
A3_ENVIRONMENT=openshift \
A3_CONTROLLER_IMAGE=quay.io/carewright/carewright-operator:a3-CANDIDATE \
A3_PROBE_IMAGE=quay.io/carewright/a3-probe:a3-CANDIDATE \
scripts/test-gateway-a3.sh
```

If anonymous issuer discovery is not already available, review the cluster-wide
public-metadata permission before setting `OPENSHELL_ENABLE_PUBLIC_DISCOVERY=1`.
The generic runner refuses existing namespaces and checks a run-ownership label
before mutations. It installs only its namespaced controller RBAC, not the
regular cluster-wide operator role. It does not change another controller.
Normal cleanup removes its release, namespace and opted-in discovery binding;
Kind additionally deletes its cluster. `A3_KEEP_RESOURCES=1` retains resources
for diagnosis; remove only that run's resources afterward. Do not run full
prerequisite bootstrap just for this test.

## Evidence and Track B

The runner writes `test-results/a3-<environment>-<run>/gateway-a3.json`, bootstrap
logs, acceptance output, a Track B gateway table, and synthetic resource/event
diagnostics. No Secret dumps or token files are collected. CI retains artifacts
for seven days. Keep a reviewed copy in the release evidence store as needed;
raw generated artifacts are gitignored.

The JSON report includes schema version, environment, namespace, run ID,
candidate commit, observed gateway version, checked controller image, timestamps
and all seven required rows. `tests/security/gateway-evidence.py` refuses failed,
incomplete, duplicate, mismatched, future-dated or older-than-24-hour reports.
This is local test evidence, not a cryptographically attested report; accept only
reports from a trusted run of the candidate. Commit candidate changes before
release evidence collection. Freshness checks mean old CI artifacts must not
silently certify a later deployment.

```sh
# Standalone gateway portion of the Track B matrix (repository root):
NAMESPACE=a3-RUN ENVIRONMENT=kind \
A3_EVIDENCE_FILE=/private/path/to/gateway-a3.json \
tests/security/access-matrix.sh --gateway-only
```

The full Track B matrix consumes the same `A3_EVIDENCE_FILE` for the **matching
namespace, environment and candidate**. Missing evidence leaves its positive
and negative gateway rows `PENDING-A3`; invalid evidence fails. HTTP 401/403 or a
NetworkPolicy timeout is not substituted for gRPC evidence. A dedicated Kind
suite does not certify a different application namespace, OpenShift, a production
image mirror, or other Track B network/application boundaries. Rerun the suite
for each supported environment and retain those results before declaring A3
closed. Role/subject authorization remains deliberately deferred.
