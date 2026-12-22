# A1 Kind feasibility spike — initial local runtime evidence

**Date:** December 2, 2026. **Code baseline:** main `cd5da7439978d1d3075e8cd33308799281e64d9e`.
**Tracker:** RHAI-57509 / Track A A1. **State:** exploratory, incomplete; **no go/no-go
or supported-environment decision has been made**. See the separate
[kind-dependency-inventory.md](kind-dependency-inventory.md) for the source inventory.

This is not release acceptance evidence. The full A1 pipeline/browser/restart and
developer-loop tests have not passed merely because this document now exists.

## Isolation and environment

- Separate Kind cluster: `carewright-a1`; the two pre-existing stopped Kind
  containers/clusters were not started, removed or modified.
- Separate kubeconfig: `/tmp/carewright-a1-20261202/kubeconfig`, context
  `kind-carewright-a1`. Every cluster mutation explicitly targeted that file/context.
- The user's normal kubeconfig SHA-256 was identical before/after, and its original
  OpenShift context remained selected.
- macOS ARM64 client; Podman machine: AppleHV, 6 CPUs, 18 GiB RAM, 100 GiB disk.
  Podman client 6.0.0; Linux/ARM64 server 5.6.2; rootful inside the VM, systemd/cgroup v2.
  This is **not** evidence for rootless Podman or every macOS/container-runtime variant.
- Linux kernel reported by the node: `6.15.10-200.fc42.aarch64`.
- Installed Kind 0.30.0 could not list clusters against this Podman client: its
  `.Labels` template expected a map but received a slice. Downloaded checksum-verified
  **Kind 0.33.0** to the private temporary tools directory; no installed binary replaced.
- Single-node Kubernetes **v1.36.4**, containerd 2.3.4, using the cached Kind node digest
  `sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed`.
- Default Kind CNI disabled; **Calico v3.33.1** installed from its pinned upstream
  manifest. Default local-path StorageClass `standard`.
- API bound to loopback. Reserved local ingress NodePort mappings: 18880 -> 30080,
  18443 -> 30443; no application Ingress/browser entry has been implemented yet.
- Kind reported **Ready after 2m20s**. This involved a cached node image and installation
  of Calico while readiness was pending; it is not a cold-download benchmark.

## Completed checks

| Check | Observed result | Limits of the claim |
|---|---|---|
| Kubernetes and CNI startup | Node Ready; Calico, CoreDNS and local-path provisioner running | One node / the runtime configuration above only |
| Agent Sandbox | Repository-pinned v0.5.4 controller and Sandbox CRD installed; controller rolled out | Not all upstream features tested |
| OpenShell gateway | Repository-pinned Helm chart/gateway **0.1.3** installed; gateway Ready; 1 Gi PVC Bound on `standard` | Synthetic-only unauthenticated plaintext mode, matching the current development posture; A3 remains open |
| No OpenShift bootstrap prerequisites | Installation used neither SCC namespace UID annotations nor an SCC grant, OLM, or Route resources | The existing bootstrap script was **not** ported; these were manual exploratory steps |
| Actual sandbox execution | CLI-created sandbox ran the Carewright Python image, Python 3.12.14, and a synthetic HTTP server | Does not exercise the clinical pipeline or provider credentials |
| Architecture/emulation | Guest application reported `x86_64` while host/node are ARM64; current Carewright Python base executed successfully under emulation | Not native ARM64 image support, not a full component-image audit, not generation performance evidence |
| Gateway HTTP service path | Exposed synthetic sandbox service returned HTTP 200 through the OpenShell gateway | Not the complete writer/ingester UI or workflow path |
| Workspace access | Synthetic marker was written and read in the `/sandbox` PVC mount | Not backup/restore or cluster deletion survival |
| Synthetic ingress/egress enforcement | All **15** baseline/policy probe rows passed, detailed below | Not the actual application access matrix, A2/A3 verification, or full OpenShell egress-policy verification |
| Gateway-only restart | StatefulSet restart completed; same sandbox ID, same workload Pod UID, same main-process instance ID; workspace marker and HTTP service remained available | Only gateway restart; not a sandbox/decision-engine/writer/SonataFlow restart, full-stack recovery or backup restore |
| Main-branch operator/SDK integration | Built unchanged main operator with Go 1.26.5; ran only `--controllers=sandboxrequest`, namespace-scoped; actual SandboxRequest reached `Ready=True`, `SandboxServicesReady`; its SDK-created service returned HTTP 200 through the gateway | SDK **v0.1.9** against gateway **0.1.3** basic create/observe/service path only. No provider/rotation/finalizer/replacement coverage; no claim that full pipeline controllers work without Route API |

The tested workload container ran as non-root UID/GID 10001, with
`allowPrivilegeEscalation: false` and all capabilities dropped; the pod specified
`RuntimeDefault` seccomp. It was not a privileged workload. This observation does
not establish a security boundary against privileged cluster/node infrastructure.

### Synthetic NetworkPolicy probes

Used a small HTTP server, a labelled allowed client, an unlabelled same-namespace
client, an other-namespace client, and an otherwise allowed client selected by a
deny-all-egress policy. All used synthetic traffic and the Carewright Python image.

1. **Eight positive baseline rows:** each of four clients reached the server via its
   Service DNS and direct pod IP before test policies were applied; each returned 200.
2. **Two allowed rows after policy:** the allowed caller still reached both addresses,
   returning 200.
3. **Four ingress-negative rows:** unlabelled same-namespace and other-namespace callers
   were denied via both Service DNS and direct pod IP.
4. **One egress-negative row:** the otherwise allowed caller with deny-all egress could
   not reach the direct pod IP, avoiding DNS failure as the explanation.

Negative network operations used a three-second timeout; end-to-end invocation times
were approximately 3.64–3.74 seconds. Probe execution failure was not accepted as
isolation. An initial 100m CPU limit made the emulated Python probe exceed its outer
exec deadline; increased client limits to 1 CPU and reran **all** baseline and policy
rows successfully. No failed invocation was counted as a passed negative probe.

### Restart transport detail

The old workstation port-forward retained a stale connection across gateway Pod
replacement. Reconnected on loopback port **19082** before checking SDK state and HTTP.
This was a local port-forward transport issue, not evidence of lost gateway data.

### Resource snapshot (not a full-stack/peak measurement)

After the checks, Podman reported the Kind node container at approximately **1.597 GB**
RAM, with 589 PIDs. This excludes proof of peak use, VM overhead, and the host-side
operator process, and does not include the clinical services, SonataFlow, Medplum,
MinIO, embedding model, Docling workload or generation load. It must not be used as
an estimate of the complete system's laptop requirement.

## Current dependency/policy stop: SonataFlow image source

Downloaded and inspected the official Apache KIE **10.2.0** operator installer:
`apache-kie-10.2.0-incubating-sonataflow-operator.yaml`. It references:

- `docker.io/apache/incubator-kie-sonataflow-operator:10.2.0`;
- Docker Hub images for the devmode runtime, builder and related services;
- `gcr.io/kubebuilder/kube-rbac-proxy:v0.13.1` for its proxy.

The public `quay.io/carewright` repository inventory did not contain SonataFlow
operator/runtime mirrors. Private repositories were not enumerated. Under the
repository's no-Docker-Hub-at-deploy-time rule, the installer was **not applied**.
Need either the appropriate published Carewright mirrors or an explicit user-approved
upstream-image exception for this isolated exploratory spike. Do not silently turn
that exception into the supported release installation contract.

## Still required before A1 can exit

- Agree an explicit remaining effort/time limit and complete the SonataFlow operator
  and runtime compatibility test, respecting the image-source decision above.
- Test the OpenShell features actually used by the pipelines: provider profiles,
  signed storage access, scoped local credential files, callbacks, service proxy,
  update/replacement, finalizer cleanup and the complete installed version combination.
- Implement bounded portable exposure and absent-Route handling, then deploy both full
  pipeline controllers (the selected SandboxRequest-only run deliberately avoids
  those known dependencies).
- Supply local MinIO, Medplum/SMART, MLflow, real inference and real embedding endpoints;
  configure browser-reachable HTTPS and coherent origins.
- Run one guideline through ingestion/review, then one synthetic patient through
  writer review/approval and Medplum readback from the documented browser entry.
- Targeted **decision-engine and SonataFlow** restarts and state-survival observations.
  Gateway restart above does not substitute for these tests.
- Required isolation probes against the real deployment, not only the synthetic CNI
  target; gateway authentication refusal remains A3 work.
- Measure one component's edit/build/redeploy cycle and full-topology resource use.
- Publish the final obstacles/costs and make explicit decision 5: OpenShift+Kind, or
  an owner-approved OpenShift-only scope. This initial evidence supports continuing
  the spike; it is not yet a “go.”

## Local artifacts and continuation

Private scratch directory: `/tmp/carewright-a1-20261202/` (mode 0700). It contains
checksummed temporary tools, `kind.yaml`, downloaded prerequisite manifests, Helm
values, synthetic test manifests/scripts, an isolated kubeconfig and JSON evidence.
Do not commit the kubeconfig, generated gateway keys, CLI configuration or arbitrary
cluster resource dumps. These scratch artifacts are exploratory and may disappear
with temporary-directory cleanup; summarize public/non-secret results here.

Explicit cluster command prefix:

```sh
kubectl --kubeconfig /tmp/carewright-a1-20261202/kubeconfig \
  --context kind-carewright-a1 get pods -A
```

Installed OpenShell release: `openshell`, namespace `carewright-a1`. The CLI wrapper
`/tmp/carewright-a1-20261202/bin/os-local` uses only a temporary HOME/config/cache and
loopback endpoint 19082. It requires a live port-forward:

```sh
kubectl --kubeconfig /tmp/carewright-a1-20261202/kubeconfig \
  --context kind-carewright-a1 -n carewright-a1 \
  port-forward pod/openshell-0 19082:8080 --address 127.0.0.1
```

The built host-side test controller is in the temporary `bin/` directory. Its scoped
launch used the isolated kubeconfig, `WATCH_NAMESPACE=carewright-a1`,
`--controllers=sandboxrequest`, metrics disabled and health bound to loopback 18091.
This is a source compatibility check, not a replacement installation path.

The temporary host-side controller and our loopback port-forwards were stopped
after collecting evidence. Restart the explicit port-forward above before using
the temporary CLI wrapper.

Existing stopped clusters and the original OpenShift kubeconfig remain unchanged.
The new cluster is intentionally retained for subsequent A1 work; removal should be
an explicit action against **only** `carewright-a1` using the temporary Kind binary.

## December 10, 2026: generalized bootstrap against a new Kind cluster

**Scope:** the generalized script has now been invoked against a real Kind
cluster, but **only its fail-closed preflight ran**. A complete prerequisite
installation has **not** succeeded or been attempted past the missing
SonataFlow prerequisite. This does not change the incomplete A1 status above.
The December 2 runtime checks remain historical manual-install evidence, not
validation of the generalized script.

### Target and isolation

- User-created cluster/context: `kind-kind`, one Ready node `kind-control-plane`.
- Kubernetes `v1.34.0`, containerd `2.1.3`, ARM64; node capacity 6 CPUs and about
  18 GiB RAM. This is capacity, not measured full-stack resource use.
- Installed Kind client: `v0.30.0`. Existing networking was retained:
  `docker.io/kindest/kindnetd:v20250512-df8de77b` plus kube-proxy.
- Default StorageClass: `standard` (`rancher.io/local-path`,
  `WaitForFirstConsumer`). Initially only system namespaces/workloads existed;
  no Agent Sandbox or SonataFlow CRDs were installed.
- Every cluster operation selected `kind-kind` explicitly. A private minified
  kubeconfig was saved under `/tmp/carewright-bootstrap-kind-20261210.kwGGB4/`;
  it contains credentials and must not be committed. No context switch or
  recreation of this or any other cluster was performed.
- Code under test: uncommitted `codex/generalize-bootstrap` changes based on
  fetched main `cd5da7439978d1d3075e8cd33308799281e64d9e`.

### Actual script preflight

Invoked the real `bootstrap-prerequisites.sh` entry point with explicit
`--platform kubernetes`, `--context kind-kind`, the private `--kubeconfig`,
`--namespace carewright-bootstrap-test`, and the development-gateway opt-in.
No SonataFlow manifest, LLM key, or NetworkPolicy acknowledgement was supplied.

It discovered Kubernetes using `kubectl` and exited **1** at:

```text
Kubernetes requires a preinstalled SonataFlow operator or SONATAFLOW_OPERATOR_MANIFEST with reviewed, mirrored operator AND runtime images
```

The namespace and CRD inventories were identical immediately before/after this
invocation; prerequisite installation had not started. The target namespace was
not created. This verifies real-cluster discovery/targeting and the missing-
SonataFlow guard, **not** successful bootstrap, CNI validation by the script, or
LLM access. The CNI probes below were performed separately afterward.

### Installed kindnet: 15 synthetic network checks passed

The installed kindnet started a `kube-network-policies` controller and its
containerd NRI plugin. Therefore, the earlier assumption that Kind necessarily
requires a separate CNI must not be carried forward. Its actual ingress/egress
behavior was verified rather than inferred from accepting policy objects.

The kindnet source corresponding to the deployed image revision includes the
[policy controller and NRI plugin](https://github.com/kubernetes-sigs/kind/blob/df8de77b/images/kindnetd/cmd/kindnetd/main.go).
This observation and the following results apply to this version/environment,
not every Kind version or host/runtime configuration.

Five non-root synthetic probe Pods in two dedicated namespaces exercised a
constant-response HTTP server. All used the digest-pinned project mirror:

```text
quay.io/carewright/python@sha256:d53b5871c590091e7593a6549dbd7778ae63a81844492dd8b4c53c868191a126
```

The workload reported Python `3.12.14`, architecture `x86_64`, on the ARM64 node;
this does not establish native ARM64 image support. Pods had no ServiceAccount
token, dropped all capabilities, disabled privilege escalation, used
`RuntimeDefault` seccomp and a read-only root filesystem, and had a 1 CPU limit.

| Phase | Checks | Result |
| --- | --- | --- |
| Before policies | Four clients each reach server Service DNS and direct Pod IP | 8/8 HTTP 200 |
| Allowed after policies | Labelled allowed client reaches both addresses | 2/2 HTTP 200 |
| Ingress denied | Same-namespace and other-namespace blocked clients each try both addresses | 4/4 network timeouts |
| Egress denied | Otherwise ingress-allowed client with deny-all egress tries direct Pod IP | 1/1 network timeout |

Negative operations used a three-second socket timeout inside the container.
Exec failures or outer command deadlines were not counted as network denials.
The direct-IP egress test avoided treating a DNS failure as proof of enforcement.
These are synthetic CNI probes, **not** the application's access matrix or
OpenShell's own egress-policy/provider tests. They justify an explicit CNI
acknowledgement for this tested setup, not automatic acknowledgement by CNI name.

The two probe namespaces were dedicated to this run:
`cw-bootstrap-netcheck-20261210` and `cw-bootstrap-netcheck-peer-20261210`.
Their ownership labels were checked before cleanup. Both namespaces were then
deleted, the original namespace/CRD inventories were confirmed restored, and the
node remained Ready. No user workload or CNI configuration was modified.

### December 10: approved upstream installer attempt and runtime gate

The user subsequently approved upstream SonataFlow installer/images for this
**isolated Kind test**. This is not a change to the supported registry policy.
Downloaded the official Apache KIE **10.2.0** installer into the private evidence
directory and invoked the generalized bootstrap with explicit platform, context,
kubeconfig and namespace `carewright-bootstrap-test`. The run used an explicitly
synthetic LLM key file; no inference or patient-data operation was attempted.
Backend auto-selection correctly chose **MinIO** on Kubernetes.

The real installation exposed three distinct issues:

1. Agent Sandbox **v0.5.4** installed successfully and its controller rolled out.
   The client-side SonataFlow apply then failed because the two large CRDs
   exceeded Kubernetes' 262144-byte annotation limit. The bootstrap manifest path
   was changed to **server-side apply without force-conflicts**.
2. The retry installed the missing CRDs. Applying the Deployment over the first
   attempt's client-side field ownership then reported a `POD_NAMESPACE` fieldRef
   ownership conflict. The installer stopped rather than taking ownership by force.
   This was a partial-install retry, not a clean server-side install result.
3. The already-created upstream Deployment cannot become ready in this environment:
   `gcr.io/kubebuilder/kube-rbac-proxy:v0.13.1` returns **not found**, and the
   `docker.io/apache/incubator-kie-sonataflow-operator:10.2.0` manager repeatedly
   terminates with `runtime: lfstack.push invalid packing` / `fatal error:
   lfstack.push`. Its stack is `asm_amd64` on the ARM64 node. Registry inspection
   confirmed that this operator tag is a single-image manifest, not a multi-platform
   index. This is observed runtime incompatibility, not merely a slow rollout.

An upstream `quay.io/brancz/kube-rbac-proxy:v0.13.1` manifest was inspected and
includes ARM64, but **was not substituted or deployed**: it would not resolve the
separate operator crash. A compatible reviewed native operator/image set is still
needed before completing the full bootstrap. No readiness guard was bypassed and
no arbitrary GC/emulation workaround or forced field ownership was introduced.

The namespace, Agent Sandbox resources, SonataFlow CRDs/RBAC/configuration and
failed operator Deployment remain for diagnosis. Bootstrap did **not** reach
MinIO, OpenShell, the service proxy, profile import, SonataFlowPlatform creation,
or its final ready message. No MinIO deployment or artifact buckets were created
by these entry-point attempts. ODF changes have only mocked/schema-contract
coverage here; no remote OpenShift cluster was mutated or live ODF result claimed.

Private evidence directory: `/tmp/carewright-bootstrap-kind-20261210.kwGGB4/`.
It contains the private kubeconfig, preflight log and inventory comparisons,
synthetic probe/policy manifests, the probe driver, `network-results.json` with
all 15 passing rows, the supplied SonataFlow manifest, image manifest inspection,
and `bootstrap-install-1.log` / `bootstrap-install-2.log`. Do not commit the
kubeconfig, synthetic credential file, or raw resource dumps. The original
December 2 scratch directory was no longer present on this host; its commands
above must not be assumed runnable without recreating that state.

Still untested on this new cluster: successful full bootstrap and rerun,
OpenShell/MinIO/SonataFlow integration through the script, actual pipeline
controllers, browser launch/review, storage signing, workflow restarts, and the
rest of A1 acceptance.

## December 11, 2026: SonataFlow controller ARM64 blocker resolved

Built the exact Apache KIE 10.2.0 SonataFlow controller source for Linux/ARM64 and
published a source-versioned community rebuild to the personal registry, as explicitly
requested by the user. The rebuilt controller plus a valid upstream ARM64 proxy
reached **2/2 Ready with zero restarts** on `kind-kind`. An isolated synthetic
`SonataFlowPlatform` reconciled to `Succeed=True` and was then cleaned up after
ownership/UID checks. The native controller remains installed.

The image was also pulled back by its published immutable digest and its startup
checked. Anonymous pulls are denied, so other clusters need registry pull access;
no credentials were copied into Kind. This resolves the December 10 controller
startup gate, **not** the full prerequisites-bootstrap or workflow-runtime test.
See [build, publication, verification and limitations](sonataflow-arm64-build.md).


## December 11, 2026: native ARM64 MinIO image validated

Built native static ARM64 MinIO and `mc` binaries and published a new versioned
image in the personal registry (now mirrored under `quay.io/carewright/minio`;
see the December 15 follow-up below). The MinIO source is deliberately the patched
`RELEASE.2025-10-15T17-29-55Z`, not the amd64 default's September 2025 release;
the latter still needs a separate security update/review. See the
[MinIO build and test record](minio-arm64-build.md) for provenance, the security
advisory and immutable reference.

On `kind-kind`, the current bootstrap's actual node discovery automatically
selected the published ARM64 digest. Its MinIO functions created the server,
PVC and both buckets with ARM64 scheduling. A second call reused Deployment,
PVC and credential Secret UIDs. Both synthetic bucket objects survived Pod
replacement, and the published image pulled with `Always` and no Pod pull
Secrets. Only a temporary, labelled probe namespace was used, and cleanup
checked its UID before deletion. Restricted local-container/client tests also
passed, including read-only root filesystems, non-root UID and dropped caps.

This removes the native ARM64 MinIO image blocker; it does **not** establish a
full prerequisites entrypoint pass or full A1 completion. OpenShell, service
proxy, profiles and complete bootstrap rerun remain to be exercised together.
No existing application resources/data were changed; no ODF-on-Kubernetes path
was tested or is required.

## December 11, 2026: complete prerequisites bootstrap and rerun passed

This supersedes the **prerequisites-only** outstanding full-entrypoint checks
above. It does not establish application/operator portability or A1 completion.
The user had recreated the Podman-backed Kind cluster: this run used a fresh,
private kubeconfig for `kind-kind` and did not change the global current context.
The node was Linux **ARM64**, Kubernetes **v1.34.0**, containerd **2.1.3**, with
the default `standard` local-path StorageClass. No remote cluster was targeted.

### Method and a real defect caught by independent checks

Before installing anything, 15 synthetic NetworkPolicy checks passed on this
actual cluster: eight pre-policy reachability checks, two allowed-after-policy
checks, four denied ingress checks and one denied egress check. Negative cases
required real curl timeout exit 28 / HTTP `000`, not DNS or exec failures.
Probe namespaces were removed after ownership/UID checks. Only then was
`CONFIRM_NETWORK_POLICY_ENFORCEMENT=1` supplied to bootstrap.

Ran the **whole** `scripts/bootstrap-prerequisites.sh` entrypoint, not extracted
functions or mocks. The first run installed Agent Sandbox and the architecture-
rendered SonataFlow controller on the initially clean cluster, plus all
namespace prerequisites. It returned exit 0, but independent checks found an
unready `sonataflow-platform-data-index-service` Deployment. The platform's
`Succeed=True` condition had been insufficient: pinned SonataFlow 10.2.0
`internal/controller/platform/k8s.go` creates services when their spec objects
are present (`IsServiceSetInSpec`), even when `enabled: false`.

Bootstrap now creates `services: {}` rather than disabled service objects. It
also waits for the current observed generation and rolls out any Deployments/
StatefulSets controlled by a reused platform. Existing disabled service objects
fail with an explanatory error; the script does not silently rewrite/delete an
existing platform. Added regression cases for absent/disabled/enabled services,
owned-workload readiness, unrelated-workload exclusion, stale generation,
unsuccessful reconciliation and inventory failure. The initial disposable test
platform and its unwanted dependents were removed after ownership/UID checks.

### Successful installation and exact unchanged rerun

The corrected entrypoint ran in **a new namespace**,
`carewright-bootstrap-verify2-z69xrq`, with the now-installed, ready cluster
controllers. It completed in **30 seconds, exit 0**. The exact same runner then
completed unchanged in **6 seconds, exit 0**. No post-install patch was used to
make the corrected namespace healthy.

| Check | Result |
| --- | --- |
| Agent Sandbox controller | Ready |
| SonataFlow controller and RBAC proxy | Ready; native ARM64 controller selected/rendered on initial install |
| Native MinIO | Automatically selected ARM64 digest; 1/1 Ready, zero restarts |
| OpenShell 0.1.3 | Helm gateway 1/1 Ready, zero restarts; matching checksum-verified CLI |
| OpenShell service proxy | 1/1 Ready, zero restarts; all nine HTTP/policy checks passed |
| Persistent storage | MinIO 5 GiB and gateway 1 GiB PVCs Bound |
| SonataFlowPlatform | Current generation observed; `Succeed=True`; no optional data-index/jobs workloads created |
| Gateway profile API | Four expected profiles present; S3 endpoint, all four credential aliases and SigV4 signing validated |
| Both artifact buckets | Synthetic write/read before rerun, read/delete after rerun |
| Rerun stability | All 19 namespace resource UIDs/config hashes, eight Secret UIDs/data hashes, three Pod UIDs, two controller UIDs/configs, and four profile versions/configs unchanged |

After the unchanged rerun, nine additional checks exercised the installed
service proxy: both allowed client-label classes received HTTP 200 from
`/healthz`, 404 from `/`, and 308 for a service path missing its trailing slash.
An unlabelled MinIO client had a passing local health baseline but timed out
with exit 28 / HTTP `000` against both proxy Service DNS and its direct Pod IP.
The two temporary allowed-client Pods were deleted after UID/ownership checks.
These checks validate the proxy/policy, not forwarding to a real sandbox service.

The four profiles are `carewright-minio`, `carewright-openai`,
`carewright-service-tokens` and `carewright-approval-signing`. The normal default
`OPERATOR_MANAGED_SECURITY=1` was retained: application Secret generation is
intentionally deferred to the application operator. No real LLM key, inference,
clinical data or application pipeline was used.

The runner used explicit `--platform kubernetes`, `--context kind-kind`,
`--kubeconfig`, `--namespace`, `OPENSHELL_DEV_INSECURE=1`, the verified CNI
acknowledgement, and a synthetic `LLM_API_KEY_FILE`. The host OpenShell 0.1.9
installation was not modified; `OPENSHELL_CLI` selected private CLI 0.1.3.
`OPENSHELL_LOCAL_PORT=19380` avoided collisions. There was **no** MinIO or
SonataFlow architecture override, exercising native automatic selection.

The reviewed upstream installer was Apache KIE 10.2.0, SHA256
`8ee590e9ccbe401387befe3ae94fa31bcd8ddd16beab1b7b6b961dd8ddb89a7f`.
The approved public controller/proxy exception used the ARM64 controller digest
and proxy digest in the [SonataFlow build record](sonataflow-arm64-build.md).
MinIO used the public native digest in the [MinIO build record](minio-arm64-build.md).
This does not change the production Carewright registry policy.

Private evidence: `/tmp/carewright-full-bootstrap-20261211.Z69xRQ/`.
`bootstrap-install-1.log` records the false-green initial attempt;
`bootstrap-install-2.log` / `bootstrap-install-3.log` and corresponding result
JSON files record the corrected install and rerun. `snapshot-before.json` and
`snapshot-after.json` contain only configuration and credential **hashes**, not
Secret values; `network-results.json` records all 15 network tests and `proxy-results.json`
records the nine installed-proxy checks. The private
kubeconfig, synthetic credential input and raw logs must not be committed.
The successful stack remains available in the verification namespace. The
initial `carewright-bootstrap-verify-z69xrq` namespace still contains its
synthetic MinIO/OpenShell/proxy prerequisites, but its faulty test platform and
optional service dependents were removed. Neither namespace holds user data.

Validation after the fix also passed: `bash -n`,
`USE_EXISTING_CLUSTER=false go test ./api/... ./internal/... -count=1`,
`./bin/golangci-lint run ./internal/bootstrap/...` (zero issues), and
`git diff --check`.

**Limits:** this is a successful local ARM64 prerequisites install/reuse test,
not a claim of universal Kubernetes, amd64, OpenShift/ODF, real inference,
workflow-runtime or application/operator end-to-end testing. ODF was deliberately
not tested on Kubernetes. The gateway remains an unauthenticated, plaintext
**development** configuration. The amd64 MinIO default's security update remains
separate from this ARM64 result.

## December 15, 2026: bootstrap review follow-up

The three prerequisite image defaults (amd64/arm64 MinIO and arm64 SonataFlow)
were copied byte-for-byte to public `quay.io/carewright` repositories with their
immutable digests preserved. Anonymous full-image pulls from all three mirrors
succeeded on December 15, with matching downloaded manifest hashes and expected
Linux architectures. References in this record now point to those
mirrors; the earlier Kind results used identical content at the original
personal-registry locations. This publication update is not a new Kind or
OpenShift validation run. Bootstrap now defaults to MinIO on **both** platforms;
ODF remains explicit opt-in until live OpenShift validation is recorded. See the
[bootstrap reference](../../carewright-operator/docs/bootstrap-prerequisites.md)
for mirror digests and the inventory required to remove an abandoned environment.
