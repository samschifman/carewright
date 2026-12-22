# Pipeline UI exposure: OpenShift Routes and Kubernetes Ingress

Both `CPGIngester` and `CarePlanWriter` accept the same optional `spec.exposure`
configuration. This controls only the browser-facing UI endpoint. UI and BFF
Deployments/Services, internal workflow addresses, and application security
contracts remain unchanged.

This feature removes the operator's mandatory Route API dependency. It is **not**
a complete Kubernetes/Kind deployment guide or proof that every application image,
SonataFlow runtime, external integration or browser workflow works locally.
Prerequisite bootstrap generalization and full-topology validation are separate
changes. The OpenShift deployment walkthrough remains supported.

## Selection and backwards compatibility

| `spec.exposure.mode` | Behavior |
| --- | --- |
| omitted / `auto` | Use Route when `route.openshift.io/v1` is served; otherwise use HTTPS Ingress with the settings below. |
| `route` | Require the Route API; preserve OpenShift edge TLS and HTTP-to-HTTPS redirect. OpenShift may allocate the hostname if `host` is omitted. |
| `ingress` | Create a `networking.k8s.io/v1` Ingress even if Routes are available. Configure a hostname or base domain, and an existing TLS Secret or managed certificate. |

The manager discovers Route and cert-manager Certificate support when each
pipeline controller starts. It registers ownership watches only for those optional
APIs that exist, and always watches Ingresses. Discovery failures other than an
absent API stop setup. Restart the operator after installing or removing either
optional API. SonataFlow and CareWright CRDs remain prerequisites.

Existing OpenShift CRs need no new fields: they continue to use Routes and
router-managed TLS. Existing router-assigned `spec.host` values are preserved.
`status.endpoints.ui` continues to report an HTTPS origin. Ingress-specific fields
are rejected if `auto` selects Route; explicitly choose `ingress` to use them on
OpenShift.

## Trust boundary: who may edit pipeline exposure

**Pipeline CR editors must be trusted namespace administrators.** Anyone allowed
to create, patch or update a `CPGIngester` or `CarePlanWriter` can ask the
operator, using its own service account, to create their Route/Ingress and
request a Certificate. This is delegated infrastructure authority, not a
restricted self-service API for less-trusted tenants.

In particular, `spec.exposure` currently has **no annotation denylist, hostname
or base-domain allowlist, IngressClass allowlist, or issuer allowlist**:

- `annotations` is passed through to the selected endpoint controller. On
  ingress-nginx, enabled `configuration-snippet`/`server-snippet` annotations can
  inject NGINX configuration. Other controller-specific keys can also carry
  security-sensitive settings. Preserving controller-added annotations does
  not validate or sanitize annotation values.
- `host`/`baseDomain` can request any syntactically valid hostname. DNS ownership,
  routing policy and domain authorization are administrator responsibilities;
  generated names are not a tenant-isolation control.
- `certificate.issuerRef` can select any namespace-local Issuer or ClusterIssuer
  accepted by cert-manager and its installed approval/issuer policy. The
  operator does not restrict which ClusterIssuers a pipeline editor may request.

Do **not** delegate pipeline editing to less-trusted users without additional
admission/authorization policy restricting annotation keys and values, allowed
hostnames/domains and IngressClasses, and permitted issuer references. Disabling
snippet annotations in the ingress controller is useful defense in depth, not a
replacement for that policy. Limit pipeline-CR write access with RBAC and review
issuer/ingress-controller policy before multi-tenant use. `WATCH_NAMESPACE`
limits the watch scope; it does not narrow the installed ClusterRole or turn this
API into a tenant security boundary. Namespace-scoped operator RBAC remains a
separate design change.

### Explicit Route host authorization

The generated manager role grants `create` and `update` on
`route.openshift.io`'s **`routes/custom-host` authorization subresource**, in
addition to ordinary Route CRUD. OpenShift checks `create` when a Route supplies
an explicit `spec.host`, and `update` when an existing hostname changes (see
[the upstream host-assignment authorization code](https://github.com/openshift/library-go/blob/f0d3d4bb04b027d6bfdaa0742d6b0b0af474e4f9/pkg/route/hostassignment/assignment.go)).
Do not remove that rule from a custom installation role if pipelines may set or
change `spec.exposure.host`. These permissions are not a DNS/domain allowlist.

## Kubernetes Ingress prerequisites

Install/configure an Ingress controller and, optionally, an IngressClass. Configure
DNS for your chosen base domain (typically a wildcard record) to reach that
controller, and make HTTPS port 443 reachable from the browser. For Kind, arrange
host-to-cluster port mappings separately.

For automatic TLS, install cert-manager **before starting the CareWright
operator** and configure a ready `Issuer` in the pipeline namespace or a
`ClusterIssuer`. Its solver must work with your DNS/Ingress setup. For example,
public ACME issuance cannot issue certificates for a private `.test` domain;
local development needs an appropriately configured development CA/issuer and
browser trust in that CA. CareWright does not create an issuer or a trust root.

The operator does not install an ingress controller or cert-manager, modify DNS,
configure certificate solvers, or change operating-system/browser trust. Do not
disable Secure cookies or relax CSRF/SMART checks to compensate for missing TLS.

## Automatic hostname and TLS provisioning

Add this block to a complete CPGIngester or CarePlanWriter manifest:

```yaml
spec:
  exposure:
    mode: ingress
    baseDomain: carewright.test
    ingressClassName: local # replace with an installed class, or omit for its default
    certificate:
      issuerRef:
        name: local-ca # must already exist and support issuance for this domain
        kind: ClusterIssuer
```

The operator generates a hostname of the form
`<pipeline-name>-<namespace>-<short-hash>.<baseDomain>`. The hash distinguishes
pipeline kinds, namespaces and names; the generated first label is shortened to
respect DNS limits. The hostname is stable across reconciliations and recreation
of the same pipeline identity. Read the exact URL from `status.endpoints.ui`.

It also creates a pipeline-owned cert-manager `Certificate`, requesting that
hostname and targeting the deterministically named `<pipeline-name>-ui-tls`
Secret (shortened when necessary). **cert-manager**, not CareWright, creates the
private key/TLS Secret and handles renewal. The Certificate's `secretTemplate`
labels identify the pipeline and Certificate on the generated Secret. No new
cert-manager Go dependency is needed by the operator.

Set `host` to override hostname generation while retaining automatic TLS. Set
`issuerRef.kind: Issuer` (the default when omitted) for a namespace-local issuer.
Only cert-manager's built-in `Issuer` and `ClusterIssuer` kinds in group
`cert-manager.io` are supported; external issuer groups are not configurable.

## Existing hostname and TLS Secret

Alternatively, create a `kubernetes.io/tls` Secret in the **pipeline namespace**
with a certificate for your chosen hostname. Keep private keys outside the
repository. Reference it instead of requesting a Certificate:

```yaml
spec:
  exposure:
    mode: ingress
    host: ingester.carewright.test
    ingressClassName: local
    tlsSecretName: ingester-ui-tls
```

Use a distinct hostname/Secret for the writer. `baseDomain` can also generate a
hostname with `tlsSecretName`, provided that existing certificate covers the
generated hostname. This path does not require cert-manager. The operator never
writes or deletes the referenced Secret; validity, issuance and rotation remain
the administrator's responsibility. Managed-TLS readiness validation below does
not apply to this unmanaged-Secret mode.

These are **partial manifest snippets**, not standalone pipeline resources. Both
pipelines retain their existing component, gateway, credential, and integration
configuration. `mode: auto` with Ingress settings works on servers without Routes;
choose explicit `ingress` to select Ingress on either platform.

### Fields

- `host`: concrete DNS hostname, without a scheme, port, path, IP address or
  wildcard. Overrides hostname generation. Ingress uses `/` with `Prefix`
  matching, targeting the UI Service's `http` port.
- `baseDomain`: concrete DNS domain for automatic hostname generation. Must leave
  enough room for an additional generated DNS label. Ignored for generation when
  an explicit `host` is supplied; only valid in Ingress mode.
- `ingressClassName`: optional; omit to use the installed default IngressClass.
- `tlsSecretName`: existing namespace-local TLS Secret name. Mutually exclusive
  with `certificate`.
- `certificate.issuerRef`: required `name`, optional `kind` (`Issuer` by default,
  or `ClusterIssuer`). Requests issuance into an operator-named Secret.
- `annotations`: optional string map applied to the selected Route/Ingress. Use
  this for settings supported by the chosen controller. In particular,
  **TLS configuration alone does not configure an HTTP-to-HTTPS redirect in the
  portable Ingress spec**. Configure redirect/rejection of plaintext traffic in
  your controller or its documented annotations, and verify it in the browser.
  Do not add ingress-shim certificate annotations alongside `certificate`; use
  one certificate-management mechanism per endpoint.

### Annotation ownership

The operator merges `spec.exposure.annotations` over the current endpoint
annotations. User-supplied keys take precedence; keys added by the router or
other tooling (such as `openshift.io/host.generated`) are preserved unless the
spec explicitly manages the same key. Removing a previously managed key from
the spec removes only that key from the Route/Ingress.

The endpoint's reserved `apps.carewright.io/exposure-annotation-keys` annotation
stores a stable JSON list of the spec-managed key **names**, not their values.
Do not set that key in `spec.exposure.annotations` or edit it on generated
endpoints. A malformed tracking value fails reconciliation rather than guessing
which annotations are safe to delete; an administrator must review and repair
it. On upgrade, older endpoints without tracking retain unknown annotations:
only keys supplied during subsequent reconciliations can be identified and
pruned automatically. Review any already-removed legacy spec keys separately.

Ingress requires one of `host`/`baseDomain` and one of
`tlsSecretName`/`certificate`. Route mode rejects `baseDomain`, `ingressClassName`,
`tlsSecretName` and `certificate` rather than silently ignoring them. This API
uses standard HTTPS port 443; NodePort exposure, custom public ports, Gateway API
and other exposure modes are outside this change.

## Endpoint reporting, browser origins and readiness

For Ingress, `status.endpoints.ui` is `https://<resolved-host>`. The configured or
generated hostname is authoritative even when a local controller does not
populate `Ingress.status.loadBalancer`. The operator does not invent a hostname
from an address or wait forever for that optional status. The endpoint is
reported while issuance is pending so it can be used for DNS/issuer setup.

The BFF receives the current exposure origin in the same reconciliation:
`CPG_PUBLIC_ORIGIN` for the ingester and `ACP_PUBLIC_ORIGIN` for the writer.
Existing explicit `spec.publicOrigin` (ingester) and `spec.smart.publicOrigin`
(writer) overrides still take precedence. Keep overrides, SMART redirect URI,
issuer allowlists, EHR registration and actual browser URLs consistent. No
application authentication, cookie, issuer or origin checks are weakened.

- Invalid/unavailable exposure configuration reports `Exposed=False` and
  `Ready=False`, reason `InvalidExposure`. Configuration errors, including a
  missing requested Certificate API, are detected before creating dependencies.
- Managed TLS adds `TLSReady`. It stays false until the Certificate has a current
  generation's `Ready=True` condition and its labeled namespace-local Secret
  contains a matching key/certificate pair, a certificate covering the hostname,
  and currently valid serving dates. Reasons are `CertificatePending`,
  `TLSSecretPending`, and `CertificateReady`. Secret creation, rotation and
  deletion trigger reconciliation, including when application-key management is
  disabled. Certificate/exposure errors clear readiness.
- Ingress is created even while issuance is pending, allowing HTTP01 solvers to
  use it. `Exposed` and overall `Ready` remain false while managed TLS is pending.
- Once managed TLS is ready (or with an existing Secret reference), Ingress uses
  `IngressProgressing` until UI/BFF Deployments are available, then
  `Exposed=True`, reason `IngressConfigured`.
- `TLSReady` checks serving material, **not** issuer-chain/browser trust.
  `IngressConfigured` is also **not** proof that an ingress controller is
  installed or that DNS, redirects or external connectivity work. Verify these
  separately; other pipeline conditions also gate overall readiness.
- Route exposure retains Route-specific conditions. When a requested hostname
  changes, old Route status is not published as the new UI origin while waiting
  for the router to report the matching host.

## Ownership and changing modes

The operator refuses to adopt an existing Route, Ingress or Certificate unless
controlled by that pipeline. Before requesting issuance it checks the target
Secret using an uncached API reader. An existing Secret without a matching owned
Certificate, expected pipeline/Certificate labels, or with an unrelated owner
reference blocks issuance rather than risking overwriting unrelated keys. Even an
orphaned Secret with matching labels requires explicit administrator review.
Existing `tlsSecretName` references are unmanaged and are not subject to adoption.

On an exposure-mode switch the operator creates/updates the selected endpoint
and removes only the obsolete endpoint controlled by the same pipeline, using a
UID precondition. Foreign endpoints are not deleted. It never queries Route
objects on a server without that API.

Removing `certificate` from a pipeline with an existing owned Certificate is
**deliberately blocked**. First review Certificate/Secret retention and remove
the owned Certificate separately: cert-manager installations with Secret owner
references enabled may garbage-collect its serving Secret when the Certificate
is deleted. CareWright never deletes TLS Secrets directly. Pipeline deletion uses
ordinary Kubernetes owner-reference garbage collection for its Certificate and
endpoint; Secret retention likewise depends on cert-manager configuration.

Switching modes is an explicit endpoint migration, **not** a guaranteed
zero-downtime operation. Review DNS, certificate retention, SMART registration and
explicit origin overrides before changing modes.

## Verification scope

Controller tests cover both exposure modes, generated hostname stability/limits,
issuer configuration, optional APIs, Certificate spec/default preservation,
ownership and Secret collision guards, TLS validity/readiness, endpoint updates,
BFF origins, allocated/stale Route hosts, and unavailable/malformed configuration.
Generated RBAC includes Route, Ingress and Certificate permissions, plus only
`create`/`update` on `routes/custom-host`. Annotation tests cover external-key
preservation, managed-key updates/removal, deterministic tracking, unchanged
reconciliation, upgrade behavior, and reserved/malformed tracking rejection.

The default envtest suite intentionally installs neither Route nor Certificate
CRDs. It starts all three controllers, reconciles both pipelines using existing
TLS Secret references, and checks UI origins, BFF environment and CRD validation.
A separate isolated envtest server includes a test-only Certificate CRD and starts
both pipeline controllers to exercise generated hosts, Certificate watches,
Secret creation/deletion/reissuance events, and real API generation changes.
Certificate issuance/readiness, workload readiness and SonataFlow readiness are
**simulated**; no cert-manager issuer or application images run in these tests.
This is control-plane coverage, not live issuance, browser/TLS, workload-image or
clinical-pipeline end-to-end validation.
