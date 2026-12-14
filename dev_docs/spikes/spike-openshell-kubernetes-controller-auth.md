# Spike: Kubernetes ServiceAccount tokens for OpenShell controller authentication

> **Decision update — December 11, 2026:** the user selected Kubernetes tokens
> with gateway role checks disabled and requested reverting the bespoke mTLS
> implementation. The risk findings below are retained as investigation history,
> not a deployment prohibition. Production token-file reading is now implemented;
> current configuration and outstanding acceptance work are documented in
> [controller authentication](../../carewright-operator/docs/openshell-controller-auth.md).
> Broad access by any valid issuer/audience identity is explicitly accepted for
> this implementation; subject-based least privilege remains deferred.

**Date:** December 11, 2026

**Initial scope:** OpenShell gateway **0.1.3**, SDK Go **0.1.9**, temporary Kubernetes
**1.33** API server (envtest). No live-cluster changes. No production controller,
bootstrap, mTLS configuration, or CI workflow changes.

**Latest-release follow-up:** gateway **0.1.12**, also tested on December 11;
the same authorization gap was reproduced. See the follow-up below.

## Decision summary

**Authentication works with real Kubernetes-issued tokens. A secure,
controller-specific management authorization configuration has not been found
in the pinned gateway's built-in OIDC settings.** Do not implement the controller
file-token mode and call A3 complete until that authorization gap is resolved.

This is not a conclusion that Kubernetes tokens are cryptographically
incompatible or inherently unsafe. It is a limitation of the tested gateway
identity-to-permission integration. Keep the mTLS implementation parked while
choosing whether to add the missing gateway integration; do not replace it with
authentication-only issuer trust.

## Method and reproducibility

The opt-in harness is
`carewright-operator/internal/gatewayauth/kube_token_investigation_test.go`.
It is independent of the mTLS test helpers and PKI bootstrap library, so removing
the mTLS commit does not require discarding this investigation.

The test runs the actual native gateway release binary, not a JWT-validator
fixture. The downloaded macOS ARM64 gateway archive was checked against the
release checksum:

```text
a0cff0699f4a608a644805dbbf898c42caa59856274ff3cc2cdd6b3af4bacabe
openshell-gateway-aarch64-apple-darwin.tar.gz
```

The isolated API server signs **pod-bound TokenRequest** credentials for two
ServiceAccounts, `controller` and `unrelated`, both in `gateway-auth-test`.
The requested lifetime is 600 seconds. Discovery and JWKS come directly from
that API server, not a mock identity provider. API-server and gateway TLS are
verified. No client certificate is supplied to the gateway, and mTLS user
fallback and anonymous management access are disabled.

Tokens, generated private keys, kubeconfig, gateway database and logs exist
only under temporary directories. No token values are printed. The harness
uses an experimental per-RPC file reader; this is **not** a new supported
production controller authentication mode.

From `carewright-operator/`, using a checksum-verified native 0.1.3 binary and
installed envtest assets:

```sh
OPENSHELL_GATEWAY_TEST_BINARY=/absolute/path/to/openshell-gateway \
KUBEBUILDER_ASSETS=/absolute/path/to/kubernetes-1.33-assets \
go test -race ./internal/gatewayauth \
  -run '^TestGatewayKubeTokenInvestigation$' -count=1 -v -timeout=4m
```

A passing investigation means the assertions below were reproduced, **including
unsafe configurations being demonstrated unsafe**. It is not an A3 acceptance
or supported-deployment test. With no gateway binary configured, it skips.

## Observations

| Probe | Observed result | Interpretation |
| --- | --- | --- |
| Anonymous discovery before explicit discovery grant | HTTP 403 | Native OIDC initialization cannot assume anonymous metadata access to a Kubernetes API server. |
| Verified HTTPS discovery/JWKS after public-discovery RBAC grant | Gateway starts and validates API-server signatures | Kubernetes can serve as the gateway's existing JWT issuer without Keycloak. |
| Controller token, correct audience | `GetCurrentUser`: `system:serviceaccount:gateway-auth-test:controller`, provider `oidc`, no roles under `roles_claim="roles"` | Real ServiceAccount JWT authentication works. |
| No token on sandbox creation | gRPC `Unauthenticated` | Reachable API authentication refusal, not network denial or TLS failure. |
| Wrong audience, invalid signature, malformed token | gRPC `Unauthenticated` | Negative JWT checks exercised against the real gateway. |
| Both role names empty | Controller creates a workspace; its sandbox-create reaches the real driver and persists an AgentSandbox CR | Authentication-only mode admits management operations. |
| Unrelated SA, same issuer/audience, both roles empty | Unrelated SA also creates a workspace | Authentication-only mode does not confine management access to the controller. |
| Both role names configured normally | Controller authenticates but workspace and sandbox creation receive `PermissionDenied` | A normal projected token does not supply the gateway role claims needed by this policy. |
| Replacing token file atomically in one SDK client | Validated identity changes to unrelated SA, then back to controller with a fresh token | File reload and token replacement do not inherently require rebuilding SDK connections or an OAuth client-secret exchange. |
| Removing token file | RPC fails rather than retaining the previous token | Experimental file reader fails closed. |
| Delete token's bound Pod | Kubernetes TokenReview rejects token; gateway still accepts it | User OIDC path performs offline JWT verification, not live bound-object validation. |
| Map `roles_claim="aud"`; mint unrelated SA token with audiences `[gateway-audience, openshell-admin]` | Unrelated SA creates workspace as administrator | Audience-as-role is an unsafe workaround, not a supported solution. |

**Threat-model qualification:** the test uses the isolated API server's admin
client to request each SA's token. It does not prove that an arbitrary compromised
Pod can call TokenRequest for itself or another SA. The failure is that the
gateway also accepts an unrelated identity **if it obtains a valid token for the
expected audience**. Audience selection is possible through suitably authorized
TokenRequest/Pod-projection configuration; it must not be interpreted as an
administrator-granted role. Existing RBAC/admission restrictions may narrow who
can obtain such a token, but are not an exact-subject gateway authorization rule.

## Why built-in role configuration does not solve it

The pinned gateway extracts roles from a configured JSON-array claim path.
Its normal policy requires both admin and user role names to be configured,
or both empty. The API server's ordinary projected ServiceAccount token has no
gateway role array. Therefore:

1. Normal role enforcement rejects the legitimate controller.
2. Disabling role enforcement admits other correctly signed, correctly
   audience-bound identities too. Empty admin role also bypasses workspace
   membership checks; simply adding the controller as a workspace member does
   not fix authentication-only mode.
3. Using the token's audience array as the role array appears convenient but
   lets a requester include the configured admin-role string as another
   audience. The test demonstrates this escalation.

No built-in exact-subject-to-role mapping or controller-SA allowlist was found
in the pinned `OidcConfig` and authentication/authorization implementations.
This is scoped to the inspected 0.1.3 configuration, not a claim about all future
versions or every possible extension.

The gateway already has a Kubernetes TokenReview path for sandbox bootstrap.
That path binds the token to the expected sandbox ServiceAccount, live Pod UID,
Sandbox ownership and sandbox identity, and is scoped to sandbox bootstrap. It
is not a general controller management login. Its existence does not eliminate
the need for a management-identity policy.

## Discovery and lifecycle implications

- In this API server, unauthenticated metadata discovery initially returned 403.
  The harness grants only the existing public issuer-discovery role to
  `system:unauthenticated` in the **temporary** cluster. That is not a proposed
  automatic production RBAC change. A deployment must deliberately expose the
  public metadata to the verifier or use another reviewed discovery arrangement.
- The test sets the API server's advertised address to its loopback bind address
  so `issuer` and `jwks_uri` are reachable. Real cluster issuer/JWKS URLs, allowed
  origins, network access and private CA trust need environment verification.
- The tested user-auth path does not get TokenReview's live checks of bound
  objects. A valid JWT can remain accepted until its expiry,
  subject to the gateway's validation behavior. This was observed after bound
  Pod deletion; actual expiry and issuer-key rollover were not time-tested.
- No kubelet runs here. The harness proves TokenRequest issuance and simulated
  atomic file replacement, not Kubernetes's actual projected-volume renewal.
- Verified server TLS remains required even if controller client certificates
  are removed.

## Options to evaluate next

1. **Native management identity support (preferred investigation target):** add
   or obtain a supported gateway mapping from a validated Kubernetes subject
   to a restricted user role, plus workspace-admin membership where required.
   Alternatively implement explicit ServiceAccount management authentication
   using TokenReview and a gateway-owned allowlist/permission mapping. Neither
   is implemented by this spike. Keep trusted role assignment outside the Pod's
   token request, and explicitly authorize bootstrap/admin identities too.
2. **Reviewed authentication adapter:** validate the Kubernetes identity and
   enforce its permitted operations before presenting an identity that the
   gateway understands. This adds a service/trust boundary and operational work;
   it is not just a different controller environment setting.
3. **Retain mTLS:** use restricted certificate issuance and manage renewal, as
   already implemented. Its current broad management authority is separately
   documented; mTLS is not automatically workspace-level least privilege.

An external governance interceptor is not assumed to solve the gap. The pinned
interceptor API cannot rewrite the authenticated principal and only supports
an explicit set of mutation RPCs; it is not a blanket replacement for gateway
authentication/authorization. A complete adapter/extension design requires
separate review, fail-closed coverage and tests for all controller operations.

## Not proven / no rollout decision

- No live OpenShift or Kind deployment/projection test was run.
- The accepted sandbox-create reaches Kubernetes but then hits the expected
  missing gated-workload-Pod error and rollback: envtest has no AgentSandbox
  controller or kubelet. No successful running-workload lifecycle is claimed.
- Cross-issuer refusal and expiry/key-rollover behavior were not independently
  exercised by this harness; source validation is not equivalent to those tests.
- No service-account mode was added to the production controller or bootstrap.
- No mTLS rollback, token-route rollout or A3 closure is implied.

## Primary references (pinned)

- [Gateway authentication documentation](https://github.com/ai-openshell/openshell/blob/v0.1.3/docs/how-it-works/gateways/authentication.mdx)
- [JWT validation and role extraction](https://github.com/ai-openshell/openshell/blob/v0.1.3/crates/openshell-server/src/auth/oidc.rs)
- [Global/method role policy](https://github.com/ai-openshell/openshell/blob/v0.1.3/crates/openshell-server/src/auth/authz.rs)
- [Workspace membership and admin bypass](https://github.com/ai-openshell/openshell/blob/v0.1.3/crates/openshell-server/src/auth/workspace_authz.rs)
- [Kubernetes sandbox TokenReview](https://github.com/ai-openshell/openshell/blob/v0.1.3/crates/openshell-driver-kubernetes/src/driver.rs)
- [Gateway interceptor contract](https://github.com/ai-openshell/openshell/blob/v0.1.3/proto/gateway_interceptor.proto)
- [Kubernetes ServiceAccount administration](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/)


## Latest stable release follow-up — December 11, 2026

The upstream `releases/latest` API reports **v0.1.12**, published
**December 8, 2026 at 21:06:04 UTC**, as the latest non-prerelease release.
The recent-release list was also checked: its rolling `dev` entry is a
prerelease, not a newer stable version. This is a dated observation, not a
claim that 0.1.12 will remain the latest release.

The checksum-verified native macOS ARM64 **0.1.12** gateway was tested against
the same real API-server issuer and negative authorization cases, using the
existing **0.1.9** Go SDK. The 0.1.12 archive checksum was:

```text
5b38d9f77a8ed0eee448dea8d2266dae0f4bbc880f6769e7604bf595c93ef6cc
openshell-gateway-aarch64-apple-darwin.tar.gz
```

The investigation harness now accepts `OPENSHELL_GATEWAY_TEST_VERSION`, default
`0.1.3`, and requires the binary's reported version to match exactly. For this
follow-up the command was:

```sh
OPENSHELL_GATEWAY_TEST_BINARY=/absolute/path/to/openshell-gateway-0.1.12 \
OPENSHELL_GATEWAY_TEST_VERSION=0.1.12 \
KUBEBUILDER_ASSETS=/absolute/path/to/kubernetes-1.33-assets \
go test -race ./internal/gatewayauth \
  -run '^TestGatewayKubeTokenInvestigation$' -count=1 -v -timeout=4m
```

All assertions reproduced under race detection:

| Check | Gateway 0.1.3 | Gateway 0.1.12 |
| --- | --- | --- |
| Real projected-token identity accepted | Yes | Yes |
| Anonymous create / wrong audience / invalid signature rejected | Yes | Yes |
| Per-RPC token file replacement accepted | Yes | Yes |
| Normal roles policy rejects role-less controller | Yes | Yes |
| Authentication-only policy admits unrelated correctly audience-bound SA | Yes | Yes |
| `aud`-as-role workaround permits admin-role injection | Yes | Yes |
| Offline token accepted after bound Pod deletion, despite TokenReview rejection | Yes | Yes |
| Authenticated create reaches AgentSandbox CR, then expected envtest workload limitation | Yes | Yes |

The 0.1.12 tagged source still extracts role arrays and requires the configured
admin/user roles. `OidcConfig` adds a useful issuer-specific `ca_bundle` option,
but no built-in ServiceAccount-subject-to-role mapping was found in that
configuration. Upgrading to this release **does not by itself resolve the
identity-to-permission integration gap** we tested.

The deployment pin is still **0.1.3**; no upgrade or mTLS rollback was performed.
The successful SDK calls here establish only compatibility of the exercised
investigation RPCs, not a complete SDK/gateway compatibility certification.
A real upgrade needs a separate gateway/chart/supervisor compatibility review:
0.1.12's release notes require coordinated gateway/supervisor upgrades for the
new application-ingress route-report protocol and describe rollback limitations
once newer installation records are written.

Primary follow-up sources:

- [Upstream latest stable release metadata](https://api.github.com/repos/ai-openshell/openshell/releases/latest)
- [Recent releases, including prerelease flags](https://api.github.com/repos/ai-openshell/openshell/releases?per_page=10)
- [0.1.12 release and upgrade notes](https://github.com/ai-openshell/openshell/releases/tag/v0.1.12)
- [0.1.12 gateway checksums](https://github.com/ai-openshell/openshell/releases/download/v0.1.12/openshell-gateway-checksums-sha256.txt)
- [0.1.12 OIDC configuration](https://github.com/ai-openshell/openshell/blob/v0.1.12/crates/openshell-core/src/config.rs)
- [0.1.12 JWT/role extraction](https://github.com/ai-openshell/openshell/blob/v0.1.12/crates/openshell-server/src/auth/oidc.rs)
- [0.1.12 role enforcement](https://github.com/ai-openshell/openshell/blob/v0.1.12/crates/openshell-server/src/auth/authz.rs)
