# SonataFlow 10.2.0: local ARM64 rebuild and Quay publication

**Date:** December 11, 2026. **Scope:** the SonataFlow prerequisite controller,
not the CareWright application operator or full pipeline deployment.

> **Registry follow-up — December 15, 2026:** the image was copied from the
> original personal registry to the public `quay.io/carewright` mirror without
> changing its digest or layers. Image references below now use that mirror;
> the December 11 build/runtime validation describes the original publication
> of the identical content, not a new cluster run against the mirror.
> On December 15 the mirror also passed a complete anonymous pull with
> `skopeo copy --src-no-creds --all --preserve-digests`; its downloaded manifest
> hash and Linux/ARM64 config matched the pinned artifact.

## Published artifact

```text
quay.io/carewright/sonataflow-operator:10.2.0-arm64-116e8d86d846-20261211
```

Immutable reference:

```text
quay.io/carewright/sonataflow-operator@sha256:297050432f231e9a4d0e77f094f9c2f5ea84ad7e763bef0454a3b7c71d43cc37
```

- Platform: **Linux/ARM64**; static `aarch64` ELF binary.
- Source: Apache `incubator-kie-tools`, tag `10.2.0`, commit
  `116e8d86d846f04dbb884d05a556876d455cd3ee`.
- Module: `packages/sonataflow-operator`.
- Compiler: explicitly selected **Go 1.26.5**, cross-compiling from macOS ARM64.
- This is an **unofficial community rebuild**, not an Apache-published ARM64 image.
- Originally published to the user-approved personal registry; the December 15
  follow-up moved the default reference to the project registry without a rebuild.
- Push succeeded and an authenticated pull of the immutable digest succeeded.
  **Initially, anonymous registry inspection was denied.** The user subsequently
  made the repository public; an anonymous pull of the immutable digest succeeded
  on December 11 using an explicitly empty auth file. No Kubernetes pull Secret
  is needed for this public artifact. No credentials were copied to Kubernetes;
  the agent did not change repository visibility.

## Source and build changes

The upstream release build helper
`images/modules/org.apache.kie.sonataflow.operatorBuilder/install.sh` hard-codes
`GOOS=linux GOARCH=amd64`. The ARM64 build compiled the same source with
`GOARCH=arm64`. No controller logic or dependency manifests were changed.

As in upstream's release-version generation, `api/version/version.go` was set to
`operatorVersion = "10.2.0"` and `platformTagVersion = "10.2.0"` rather than the
source tag's development placeholders (`0.0.0` / `main`). Those are the only
modified upstream source lines. All four upstream workspace modules were retained.

Build command, from the upstream operator module, with the output placed in an
isolated image context:

```sh
GOTOOLCHAIN=go1.26.5 CGO_ENABLED=0 GOOS=linux GOARCH=arm64 \
  go build -trimpath -buildvcs=false -ldflags=-buildid= \
  -o /absolute/path/to/image/manager cmd/main.go
```

The runtime uses the same UBI Micro 9.5 family as upstream, pinned by digest, with
UID/GID `65532:65532`, Apache license/notice files and build provenance included.
The image context contains only the binary, Containerfile, notices and provenance;
no kubeconfig, registry authentication, private key or application credential files.
The resulting manager binary SHA-256 is:

```text
be8117a889c45a3fed4e51eba02318b96e7d806d8a0812727fff0898b54f6d9e
```

Containerfile used:

```dockerfile
FROM registry.access.redhat.com/ubi9/ubi-micro@sha256:839f16991579b023d4452eadd0efa925e438f8b73063afe4f75bdc6cf7a09b12
LABEL org.opencontainers.image.title="SonataFlow Operator ARM64 community rebuild" \
      org.opencontainers.image.description="Unofficial Linux/ARM64 rebuild of Apache KIE SonataFlow Operator 10.2.0" \
      org.opencontainers.image.source="https://github.com/apache/incubator-kie-tools" \
      org.opencontainers.image.revision="116e8d86d846f04dbb884d05a556876d455cd3ee" \
      org.opencontainers.image.version="10.2.0-arm64-116e8d86d846-20261211" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --chmod=0755 manager /usr/local/bin/manager
COPY LICENSE NOTICE LICENSE-upstream-distribution /licenses/sonataflow-operator/
COPY build-provenance.json /usr/share/sonataflow-operator/build-provenance.json
WORKDIR /usr/local/bin
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/manager"]
```

`build-provenance.json` records the source commit, compiler, exact compile command,
version substitutions, runtime base, image tag and binary checksum; it is available
inside the image at `/usr/share/sonataflow-operator/build-provenance.json`.

## Verification performed

| Check | Result |
| --- | --- |
| ELF inspection | Statically linked ARM `aarch64`, not an amd64 binary in an ARM-labelled image |
| Source unit checks | `go test ./api/version ./internal/controller/cfg -count=1` passed; the version package has no tests, configuration tests passed |
| Restricted local container | `--help` succeeded with no network, read-only root filesystem, dropped capabilities, no privilege escalation and the image's non-root user |
| Kind controller rollout | On ARM64 `kind-kind` / Kubernetes v1.34.0: SonataFlow controller Pod **2/2 Ready**, zero restarts at observation |
| Actual CR reconciliation | A synthetic `SonataFlowPlatform` reached `Succeed=True`, reported `cluster: kubernetes` and `goVersion: go1.26.5` |
| Probe cleanup | Deleted only the synthetic platform after checking its UID and ownership label |
| Published artifact | Pushed to Quay, pulled back by immutable digest with existing registry authentication, verified `linux/arm64` and identical image ID; pulled-image `--help` passed |

The Kind readiness test used the locally built image loaded with
`kind load image-archive --name kind` and `imagePullPolicy: Never`. It therefore
**did not prove an unauthenticated Kubernetes pull**. A later anonymous Podman
pull verified public registry access after the user changed visibility.
The existing failed SonataFlow test Deployment was image-patched only after its
UID and prior image references were checked. The native controller remains running
in `sonataflow-operator-system`.

The unavailable upstream proxy reference was independently replaced for this local
test with the verified ARM64-capable upstream image:

```text
quay.io/brancz/kube-rbac-proxy@sha256:738c854322f56d63ebab75de5210abcdd5e0782ce2d30c0ecd4620f63b24694d
```

This proxy replacement uses the user-approved upstream-image exception for the
isolated Kind test. It was not rebuilt or mirrored to the user's repository.
No CareWright operator, application pipeline or ODF resource was installed/tested.

## Limits and remaining prerequisite work

This resolves the observed **SonataFlow controller startup** blocker on this ARM64
Kind node. It is not a full bootstrap pass, a workflow execution test, or native
ARM64 verification of SonataFlow's builder/devmode/data-index/job-service images.
Those referenced images were not replaced by this controller build. Gateway,
MinIO and the rest of the generalized bootstrap still need their live install and
rerun checks. The initial build did not change bootstrap selection; see the
subsequent architecture-aware bootstrap update below.

Private build/evidence directory:
`/tmp/carewright-sonataflow-arm64-20261211.Z2n62N/`. It contains the sparse source,
build logs/context/provenance, image archive, published-pull receipt, restricted
container logs, UID-guarded local patch/rollback files and successful platform
status. The source and Containerfile above preserve the essential reconstruction
inputs if that temporary directory is removed.

A temporary ARM64 variant of the reviewed upstream installer is at
`/tmp/carewright-sonataflow-arm64-20261211.Z2n62N/sonataflow-10.2.0-arm64.yaml`.
Only its manager and proxy references were replaced with the immutable references
above. It is an opt-in local artifact, not a new checked-in/default installer.
The initial pull-credential requirement was subsequently removed by the user's
visibility change; see the verified anonymous-pull update above.


## December 11 follow-up: architecture-aware bootstrap selection

At the user's request, the prerequisites script now discovers the target
cluster's Linux node architectures using its explicit context/kubeconfig, not
the workstation architecture. A fresh manifest-based install selects a reviewed
amd64 image or this immutable ARM64 rebuild, requires an explicit reviewed proxy
image, and renders Linux/architecture node selectors plus `Always` pull policies.
Mixed clusters require an explicit available architecture. It does not rewrite
OpenShift OLM-managed or existing ready controllers, modify CRDs/runtime images
for architecture, copy credentials, or make this repository public. The default
ARM64 image is compatible with the reviewed **10.2.0** installer, not arbitrary
versions. The amd64 controller/proxy mirror inputs are explicit until suitable
approved images are published; no Docker Hub fallback was introduced.

Validation of this update:

- Node-selection and entry-point preflight regression tests use fail-closed mocks.
- Offline named-container rendering tests passed with real Kubernetes **1.33**
  and **1.36** clients, including preservation of pull Secrets/runtime environment
  and rejection of absent controller/proxy containers or wrong Deployments.
- A read-only query of `kind-kind` reported `arm64`; the complete reviewed
  10.2.0 installer then rendered successfully with the immutable ARM64 controller
  and the previously validated proxy digest. **It was not applied** by this check.
- Evidence: `/tmp/carewright-sonataflow-selection-20261211.iho_qce0/`.
- Branch rebased onto fetched upstream main `42a36c9`; the unrelated stash was
  preserved. Native ARM64 MinIO image/bootstrap-function validation was
  subsequently completed; see the [MinIO build record](minio-arm64-build.md).
  Full prerequisites entrypoint installation/rerun remains outstanding.
  No ODF-on-Kubernetes test is required or intended.
