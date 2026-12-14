# SandboxRequest controller authentication to OpenShell

## Chosen mechanism and boundary

The operator bootstrap pins **OpenShell 0.1.12** (latest stable verified on
December 11, 2026). The Go SDK remains at v0.1.9; the management RPCs exercised
by the token tests work with 0.1.12, but this is not a complete workload-runtime
compatibility certification.

The default controller mode is `serviceaccount`: kubelet projects a short-lived,
Pod-bound Kubernetes ServiceAccount JWT with audience
`carewright-openshell-controller`. The SDK rereads its stable file path on **every
RPC**, including after projected-volume symlink swaps. No controller client
certificate, client secret, token exchange, Keycloak, or additional token issuer
is needed. Missing/empty/unreadable token files fail closed; the gateway validates
signature, issuer, audience, and expiration through OIDC discovery/JWKS.

**Deliberate authentication-only decision (December 11, 2026): gateway role
checks are disabled.** Both `admin_role` and `user_role` are empty. This is not
controller-only authorization: **any valid JWT from that issuer with the expected
audience can exercise broad management authority**, including workspace and
sandbox creation and provider/profile management. Kubernetes RoleBindings do
not add gateway roles. Never map `aud` to gateway roles: token audiences are
caller-requested, not privilege grants. Subject-to-role mapping/allowlisting
is deferred, not implicitly implemented by this change.

Restrict who can create Pods with privileged ServiceAccounts, mint tokens through
`serviceaccounts/token`, read credentials, modify controller Pods/configuration,
and reach gateway management. An audience narrows intended token recipients;
it is not a ServiceAccount allowlist. A compromised workload's ordinary API
server token normally has a different audience, but a workload able to obtain
a valid gateway-audience token is not separated by gateway authorization.
The real-gateway tests explicitly demonstrate this limitation with an unrelated
ServiceAccount; their administrator mints the test tokens, not an arbitrary Pod.

The gateway performs **offline JWT validation**, not management TokenReview.
Deleting a bound Pod invalidates its token at Kubernetes TokenReview but does
not immediately revoke it at this gateway. Use short lifetimes (600 seconds
requested in the projection), account for issuer clock skew/expiry policy, and
contain token exposure. Projected-token renewal is kubelet's responsibility;
file-generation replacement is unit/contract tested, and the A3 acceptance suite
observes actual kubelet renewal and a second creation after original-token expiry.

## Architecture and TLS

```mermaid
flowchart LR
    API["Kubernetes API server / SA issuer"] -->|"Pod-bound TokenRequest"| K["kubelet"]
    K -->|"renewed projected token file"| C["SandboxRequest controller"]
    C -->|"HTTPS + Bearer JWT"| G["OpenShell gateway 0.1.12"]
    G -->|"HTTPS discovery + public JWKS"| API
    G -->|"Kubernetes API: sandbox resources"| API
    CLI["Administrative CLI: short-lived bootstrap SA token"] -->|"verified HTTPS / port-forward"| G
    P["Sandbox service proxy: no management token"] -->|"verified HTTPS; service routes only"| G
    S["Supervisor: separate gateway sandbox JWT identity"] --> G
    CA["Chart development PKI or external server PKI"] -->|"server certificate / public trust bundle"| G
    CA -->|"public gateway trust only"| C
```

Server-verified TLS remains mandatory for controller bearer credentials. Removing
mTLS does **not** remove server TLS. `server.disableTls=false`,
`server.tls.enableMtls=false`, and `openshell.gateway.mtls_auth.enabled=false`;
anonymous user management is explicitly disabled. A CA is still needed for
server trust, but it is not a new controller identity issuer. The chart's
certificate hook supplies development server PKI and sandbox JWT signing keys.
The upstream hook also creates a client TLS Secret used by its sandbox trust
contract; the controller receives no client certificate/key and the gateway
does not enable mTLS-user authentication. Existing old mTLS Secrets are not
automatically deleted by a source-code revert; inventory them before cleanup.

Production provisioning may replace the script completely. Supply the same
connection ConfigMap, public gateway CA, token projection and gateway OIDC/TLS
settings; **no controller logic changes**. The external-PKI bootstrap mode
`OPENSHELL_TLS_MODE=external` disables chart issuance and requires existing:

- `<release>-server-tls`: `tls.crt`, `tls.key`, `ca.crt`; certificate SANs cover
  the gateway Service FQDN and `127.0.0.1` if using the default port-forward CLI.
- `<release>-client-tls`: the upstream sandbox TLS/trust Secret, including the
  correct server `ca.crt`; management mTLS stays disabled.
- `<release>-jwt-keys`: `signing.pem`, `public.pem`, `kid` for the gateway's separate
  sandbox JWT issuer. These are not Kubernetes token-signing keys.

Use chart/cert-manager integration or your platform PKI for lifecycle automation.
Restart the gateway when changing its server certificate, issuer trust or OIDC
configuration; hot reload is not assumed. The controller reloads its gateway CA
on new per-operation SDK clients. Rotate trust with overlapping bundles and then
rotate server leaves; do not use an insecure verification bypass.

## Bootstrap and controller deployment

`scripts/bootstrap-prerequisites.sh` delegates gateway provisioning to
`scripts/bootstrap-openshell.sh`, the same gateway-only entry point used by Kind
acceptance. It requires Python 3 in addition to kubectl/oc, Helm, jq and OpenSSL.
It configures issuer discovery from the cluster,
trusted issuer HTTPS, audience validation, no anonymous management, and no role
checks. It uses the 0.1.12 chart at
`oci://quay.io/ai-openshell/charts/openshell`. Gateway, supervisor and sandbox
runtime images are pinned together under `quay.io/carewright/openshell-{gateway,supervisor,sandbox}:0.1.12`.
**Mirror those vendor images before deployment**; the script does not publish
registry content and the local native-binary tests do not prove those mirrors
are available. For example, using an already-authenticated registry workstation:

```sh
for image in gateway supervisor sandbox; do
  skopeo copy --all "docker://quay.io/ai-openshell/$image:0.1.12" \
    "docker://quay.io/carewright/openshell-$image:0.1.12"
done
```

The gateway must reach the issuer's discovery/JWKS URLs without credentials.
If your cluster does not already publish them, explicitly review and opt into
`OPENSHELL_ENABLE_PUBLIC_DISCOVERY=1`. This creates a cluster-scoped binding of
`system:service-account-issuer-discovery` to `system:unauthenticated`: **public
metadata/verification keys only**, not minting rights. Remove the binding
`<release>-issuer-discovery` when no longer needed; it affects the whole cluster,
not just the namespace. Discovery checks use anonymous impersonation, not the
bootstrap administrator's credentials. Default issuer trust is the namespace's
`kube-root-ca.crt`; override `OPENSHELL_ISSUER_CA_FILE` when the issuer HTTPS
endpoint uses a different CA. Separately review issuer/JWKS reachability from
the gateway network. Bootstrap reads discovery through the authenticated
Kubernetes API, requires HTTPS issuer/JWKS URLs, and pins only the advertised
JWKS origin when it differs from the issuer origin. Kind commonly advertises
a node API IP for JWKS and a Service DNS name for its issuer; the exact-origin
allowlist permits this without disabling HTTPS trust or allowing arbitrary origins.

Include `config/components/gateway-serviceaccount` in the deployment overlay
(already enabled in `config/overlays/jrao-carewright`). It mounts:

- ConfigMap `carewright-openshell-connection`, key `endpoint`: HTTPS origin;
- ConfigMap `carewright-openshell-gateway-ca`, key `ca.crt`: public PEM trust;
- a dedicated `serviceAccountToken` projection, audience
  `carewright-openshell-controller`, lifetime 600 seconds, whole-volume mount
  without `subPath`. The controller retains its separate Kubernetes API token.

Custom deployment environment:

```sh
OPENSHELL_AUTH_MODE=serviceaccount
OPENSHELL_GATEWAY_ENDPOINT=https://RELEASE.NAMESPACE.svc.cluster.local:8080
OPENSHELL_SERVICE_ACCOUNT_TOKEN_FILE=/var/run/carewright/openshell-token/token
OPENSHELL_GATEWAY_CA_FILE=/var/run/carewright/openshell-trust/ca.crt
```

No token is stored in an environment variable, CR, Helm value, or Git. A CR may
omit `spec.gateway.endpoint` or repeat the administrator-configured origin; it
cannot redirect credentials. This restriction also covers cleanup through old
status locations: drain requests before moving gateways. `gateway.name` is not
supported. Authenticated requests must set `insecure=false` (the Go zero default);
`OPENSHELL_GATEWAY_INSECURE=true` is always rejected. TLS configuration errors and gateway
authentication/permission failures produce safe SandboxRequest status reasons:
`GatewayTLSConfigurationInvalid`, `GatewayAuthenticationFailed`, and
`GatewayPermissionDenied`; invalid settings use `GatewayConfigurationInvalid`.
Other controllers can continue running when OpenShell configuration is missing.

For existing Helm releases, settings/version changes require drained sandboxes
**and** SandboxRequests, backups, and `OPENSHELL_MIGRATE_GATEWAY=1`. Non-Helm
releases require manual migration. OpenShell 0.1.12 requires matching supervisors;
rollback to older lease-based gateways after new installation records are
written has upstream limitations. Do not assume `helm rollback` reverses data
migrations. No live gateway upgrade has been performed by this implementation.

## Callers and compatibility modes

| Caller | Management authentication / boundary |
| --- | --- |
| SandboxRequest controller (create/get/delete, provider/profile registration, exposure and cleanup) | Renewable projected ServiceAccount bearer token; verified TLS |
| Bootstrap profile setup | Separate `<release>-bootstrap` SA; fresh 10-minute token per CLI invocation; isolated temporary CLI state; no Kubernetes RoleBindings granted to that SA |
| Human CLI over port-forward | `scripts/openshell-kube-cli.sh`; administrator must already have TokenRequest permission; not a new human authorization model |
| In-cluster service proxy | No management token; HTTPS upstream with server CA verification; only virtual-host application routes; application auth and NetworkPolicy still required |
| Sandbox supervisors | Existing separate gateway-minted sandbox JWT/bootstrap flow; not controller management credentials |
| Health/readiness/metrics | Separate listeners; not proof of management access; restrict exposure |
| Legacy root `deploy/` scripts, routers and other installations | **Not migrated**; separate deployment contract; their authentication must be inventoried before claiming project-wide closure |

The optional `oidc` controller mode still supports the earlier renewable
client-credentials provider using `config/components/gateway-oidc` and
`OPENSHELL_OIDC_{ISSUER,CLIENT_ID,AUDIENCE,CLIENT_SECRET_FILE,SCOPES}`. Select it
explicitly; do not combine its component/settings with `serviceaccount`.
Issuer HTTPS must be trusted by its SDK HTTP transport (system trust or an
administrator-installed combined CA bundle). The default bootstrap does not
provision an external OAuth client or token endpoint.

Explicit anonymous development mode remains available only with
`OPENSHELL_AUTH_MODE=none` **and** `OPENSHELL_DEV_INSECURE=1`; credential settings
cannot silently be discarded. Bootstrap no longer provisions that mode.

## Evidence and A3 acceptance

`scripts/test-gateway-serviceaccount.sh` downloads checksum-verified pinned native
gateway/CLI binaries, renders the real Helm chart, and runs the production SDK
auth provider against a real temporary Kubernetes API server. CI runs it in the
envtest job. Tests cover authentication refusal (gRPC `Unauthenticated`, not a
network timeout), invalid signature/audience/token format, projected-file
replacement and failure, authenticated CLI profile list/lint/import/export, accepted controller
sandbox persistence and rollback, broad unrelated-SA access, and offline
revocation limits. Role-enabled/unsafe-audience-mapping cases remain as regression
evidence, not the selected gateway configuration.

The [A3 acceptance suite](gateway-a3-acceptance.md) adds real in-namespace
refusal Pods, deployed-controller failure status and successful running-sandbox
lifecycle, actual kubelet renewal beyond original JWT expiry, finalizer cleanup,
shared Kind/OpenShift gateway bootstrap and validated Track B evidence. The
operator workflow runs it in a dedicated Kind job and retains its report.

**A3 closure still requires environment evidence.** A Kind pass does not replace
an OpenShift run or certify production mirror availability. See the acceptance
guide for commands, report freshness/scope checks and cleanup. The accepted
lack of gateway subject/role authorization is unchanged by these tests.
