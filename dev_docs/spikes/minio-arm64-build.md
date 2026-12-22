# MinIO: native ARM64 rebuild and publication

**Date:** December 11, 2026. **Scope:** the prerequisites bootstrap's MinIO
server and bundled S3 client, not the application operator or ODF deployment.

> **Registry follow-up — December 15, 2026:** the image was copied from the
> original personal registry to the public `quay.io/carewright` mirror without
> changing its digest or layers. Image references below now use that mirror;
> the December 11 build/runtime validation describes the original publication
> of the identical content, not a new cluster run against the mirror.
> On December 15 the mirror also passed a complete anonymous pull with
> `skopeo copy --src-no-creds --all --preserve-digests`; its downloaded manifest
> hash and Linux/ARM64 config matched the pinned artifact.

## Published image

```text
quay.io/carewright/minio:RELEASE.2025-10-15T17-29-55Z-arm64-9e49d5e7a648-20261211
```

Immutable reference:

```text
quay.io/carewright/minio@sha256:2f38488b47178bdf5f553fe46e0c85ee54bb61217263c8f0e4f1e2aa8e3eb4f0
```

An authenticated push succeeded. Pulling the immutable digest with an explicitly
empty registry auth file also succeeded, and the pulled image passed restricted
`minio --version` and `mc --version` checks. Repository visibility and existing
tags were not changed. The image is **Linux/ARM64 only**, not multiarch, and is an
**unofficial community rebuild**, not a MinIO-published ARM64 artifact.

Image config/ID:

```text
28ee9183e14f3cd0f1e90ad1ce5500054beb49b61814836b55593223c2319cee
```

The bootstrap now auto-selects this immutable reference on a homogeneous ARM64
Linux cluster and pins newly created MinIO/S3-client Pods to that architecture.
`MINIO_IMAGE_ARM64` can override the native default; `MINIO_IMAGE` takes precedence
over all automatic selection. Mixed clusters require an explicitly supplied
multiarch image supporting all eligible Linux nodes. To pin the image explicitly:

```sh
export MINIO_IMAGE='quay.io/carewright/minio@sha256:2f38488b47178bdf5f553fe46e0c85ee54bb61217263c8f0e4f1e2aa8e3eb4f0'
# Run scripts/bootstrap-prerequisites.sh with the normal explicit context,
# namespace, synthetic/dev credentials and network-policy acknowledgement.
```

The bootstrap's existing amd64 default was **not** changed to an ARM-only image.
No existing MinIO server or data was upgraded. On a bootstrap-managed Deployment,
changing `MINIO_IMAGE` can update its image on rerun; this build does not establish
a safe storage upgrade/rollback procedure for an existing server. Perform
appropriate data/version review before changing a non-disposable deployment.
The general registry policy still prefers reviewed `quay.io/carewright` mirrors.

## Source and version decision

The old amd64 image is MinIO `RELEASE.2025-09-07T16-13-09Z`. It predates the
high-severity [GHSA-jjjj-jwhf-8rgr fix](https://github.com/minio/minio/security/advisories/GHSA-jjjj-jwhf-8rgr).
Rather than reproduce that known issue, this new ARM64 candidate uses the
[patched 2025-10-15 release](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z).
This is a deliberate **version change as well as an architecture rebuild**.
It is not a comprehensive vulnerability scan or a production-readiness claim;
the unchanged amd64 default still needs a separate patched-image update/review.

| Input | Exact version |
| --- | --- |
| MinIO source | `minio/minio`, tag `RELEASE.2025-10-15T17-29-55Z`, commit `9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a` |
| `mc` source | `minio/mc`, tag `RELEASE.2025-08-13T08-35-41Z`, commit `7394ce0dd2a80935aded936b09fa12cbb3cb8096` — the same source version embedded in the old image |
| Toolchain | Explicit `GOTOOLCHAIN=go1.26.5`; `CGO_ENABLED=0 GOOS=linux GOARCH=arm64` |
| Runtime | ARM64 UBI 9.7 Minimal, pinned below; supplies `/bin/sh` and standard utilities |
| Source edits | None in either checkout; release metadata passed through upstream linker-flag generators |

Both binaries are statically linked **aarch64 ELF** executables, not amd64
binaries in a relabelled image. The old amd64 `mc --version` crashed under local
emulation, so it was subsequently inspected without executing it; native builds
do not depend on that emulation.

Binary SHA-256:

```text
minio  40fcfe40ffc52e64beed0a314b09ac285a0eff3e1d86eaab7caa79c99f94ac4f
mc     803a1bb5ceaed22387512463d4b524ab3929bbbbc6bd7e66d8024eddec361346
```

## Reconstruction

Clone the exact tags above, verify both commit IDs, and create a separate image
context directory. From the MinIO checkout:

```sh
flags=$(GOTOOLCHAIN=go1.26.5 MINIO_RELEASE=RELEASE \
  go run buildscripts/gen-ldflags.go 2025-10-15T17:29:55Z)
GOTOOLCHAIN=go1.26.5 CGO_ENABLED=0 GOOS=linux GOARCH=arm64 \
  go build -p 4 -tags kqueue -trimpath -buildvcs=false \
  -ldflags "$flags -buildid=" -o /absolute/path/to/image/minio .
```

From the `mc` checkout:

```sh
flags=$(GOTOOLCHAIN=go1.26.5 MC_RELEASE=RELEASE \
  go run buildscripts/gen-ldflags.go 2025-08-13T08:35:41Z)
GOTOOLCHAIN=go1.26.5 CGO_ENABLED=0 GOOS=linux GOARCH=arm64 \
  go build -p 4 -trimpath -buildvcs=false \
  -ldflags "$flags -buildid=" -o /absolute/path/to/image/mc .
```

Copy the upstream MinIO `dockerscripts/docker-entrypoint.sh` unchanged into that
context. It is byte-identical to the old image's entrypoint, so bootstrap's
`args: [server, /data, --console-address, ':9001']` remains compatible. Also include
both components' LICENSE/CREDITS files under the names below, exact `git archive`
source tarballs named `minio-source.tar.gz` and `mc-source.tar.gz`, and
`build-provenance.json` recording the inputs, compiler, flags and binary hashes.

Containerfile used:

```dockerfile
FROM registry.access.redhat.com/ubi9/ubi-minimal@sha256:799439b4e4a2c1d6fb1cc72a7f25b7450a9655ff8c753a63cffa3de548cc31a0
LABEL org.opencontainers.image.title="MinIO ARM64 community rebuild" \
      org.opencontainers.image.description="Unofficial native ARM64 MinIO 2025-10-15 with mc 2025-08-13, built using Go 1.26.5" \
      org.opencontainers.image.source="https://github.com/minio/minio" \
      org.opencontainers.image.revision="9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a" \
      org.opencontainers.image.version="RELEASE.2025-10-15T17-29-55Z-arm64" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"
ENV MINIO_ACCESS_KEY_FILE=access_key \
    MINIO_SECRET_KEY_FILE=secret_key \
    MINIO_ROOT_USER_FILE=access_key \
    MINIO_ROOT_PASSWORD_FILE=secret_key \
    MINIO_KMS_SECRET_KEY_FILE=kms_master_key \
    MINIO_CONFIG_ENV_FILE=config.env \
    MC_CONFIG_DIR=/tmp/.mc \
    HOME=/tmp \
    MINIO_UPDATE=off
RUN mkdir -p /data && chown 10001:0 /data && chmod 0775 /data
COPY --chmod=0755 minio mc docker-entrypoint.sh /usr/bin/
COPY minio-LICENSE minio-CREDITS mc-LICENSE mc-CREDITS minio-source.tar.gz mc-source.tar.gz build-provenance.json /usr/share/carewright/minio/
EXPOSE 9000 9001
USER 10001:0
ENTRYPOINT ["/usr/bin/docker-entrypoint.sh"]
CMD ["minio"]
```

Build using `podman build --platform linux/arm64 --network none` against this
context. Build metadata and source archives are available in the image at
`/usr/share/carewright/minio/`; AGPLv3 licensing is preserved. The build context
contains no registry credentials, kubeconfig, LLM key or test credential file.

## Verification

- Local container: reported `linux/arm64`, `aarch64`, UID **10001**, correct server
  and client versions; both `--version` commands succeeded with no network,
  read-only root filesystem, dropped capabilities and no privilege escalation.
- Isolated Podman server: ready under the same restrictions, with a disposable
  data volume and synthetic-only credentials. Bucket creation rerun succeeded.
- Both `cpg-artifacts` and `cpg-phi`: synthetic object write/read/delete passed
  using a separate non-root, read-only-rootfs client sharing only the server's
  isolated network namespace. No ODF system was involved.
- Podman restart: marker objects in both buckets survived, then were deleted.
  The server and its disposable volume were cleaned up.
- Actual bootstrap functions on ARM64 `kind-kind`: `ensure_minio` provisioned the
  server and both buckets in an isolated labelled namespace. A second call
  reused the Deployment, PVC and credential Secret UIDs. Both objects survived
  Pod replacement and were deleted. Namespace cleanup checked its UID and owner.
- Published artifact: anonymous immutable-digest pull returned the same image ID;
  both pulled-image version checks passed natively. An isolated Kind rerun also
  pulled the published digest with `imagePullPolicy: Always` and no Pod pull
  Secrets, then passed the bootstrap rerun and restart-persistence checks.
- Final live check used the updated script's actual node discovery and automatic
  MinIO selection, without `MINIO_IMAGE`. It selected the published ARM64 digest,
  created an `arm64` node selector, and passed the same pull/rerun/persistence
  checks. Evidence: `kind-auto-selected-smoke-result.json` in the private directory.
- The first published-reference test needed a test-harness correction: forcing a
  new Pod removed its scratch `mc` alias. The corrected client setup recreates
  that alias after replacement; the repeated test passed. The initial failed
  attempt's log is retained separately and was not counted as success.

Private build/evidence directory:
`/tmp/carewright-minio-arm64-20261211.HAuBoL/`. It includes source checkouts,
Containerfile/context/provenance, linker flags and build logs, native image
archive, anonymous-pull receipt, synthetic smoke scripts, and summarized test
results. Test credentials are outside the image context and must never be copied
into the repository or an image.

These checks validate **MinIO image compatibility and the MinIO bootstrap
functions**, not a complete invocation of the prerequisites entrypoint, OpenShell
profiles, pipeline execution, an ODF-on-Kubernetes path, or an existing-data upgrade.
The remaining full bootstrap and idempotent-rerun checks still need completion.
