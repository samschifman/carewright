# Mock Electronic Health Record

A mock EHR built on [Medplum](https://www.medplum.com/) that provides a clinical-feeling environment for demoing the acp-writer SMART on FHIR app.

## Architecture

The mock-EHR uses Medplum as the FHIR server, replacing the previous HAPI FHIR setup. Medplum provides FHIR R4, OAuth, and SMART on FHIR App Launch out of the box.

| Component | Image | Port | Purpose |
|---|---|---|---|
| PostgreSQL | `postgres:16` | 5432 | Medplum data store |
| Redis | `redis:7` | 6379 | Medplum cache/queue |
| Medplum Server | `medplum/medplum-server:5.1.27` | 8103 | FHIR R4 + OAuth + SMART |
| Mock-EHR App | (Phase 2) | 3000 | Clinical EHR UI |

## Getting Started

Medplum is prerequisite infrastructure for the operator-managed pipelines, not an
application component managed by `CPGIngester` or `CarePlanWriter`. Keep its
[prerequisite chart and loader](deploy/) and configure the writer's SMART client
and exact browser origin as described in the [operator deployment guide](../carewright-operator/README.md).
The chart still has OpenShift-specific exposure defaults; it is not yet a
complete Kubernetes/Kind EHR installer.

The retained `scripts/run-slice-local.sh` evaluation harness explicitly manages
its own Medplum prerequisites for synthetic data. The component-only
`deploy/compose-medplum.yml` fixture is also retained, but neither is a complete
application installation path. See the [deployment migration note](../docs/deployment-migration.md).

## Patient Data

Hand-crafted FHIR Transaction Bundles in `data/`:

| Bundle | Patient | Scenario | Expected DMN Path |
|---|---|---|---|
| `patient-bundle-medication.json` | James Reynolds, 55yo M | Hypertension (BP 142/92) + Type 2 Diabetes, on Metformin | `start_medication` |
| `patient-bundle-lifestyle.json` | Maria Chen, 45yo F | Hypertension (BP 125/80), no comorbidities | `lifestyle_only` |

## Data Loading

The `deploy/load-medplum.sh` script automates the full Medplum setup:

1. Waits for the Medplum server to be healthy
2. Changes the seeded super admin password (if `MEDPLUM_SUPERADMIN_PASSWORD` is set)
3. Creates a "CareView EHR" project
4. Loads all patient bundles from `data/`
5. Creates demo practitioner users
6. Registers the acp-writer as a SMART on FHIR app

The script is environment-agnostic — it takes `MEDPLUM_BASE_URL` as input and works in the retained synthetic evaluation harness and in a Kubernetes/OpenShift Job.

### Required environment variables

| Variable | Purpose |
|---|---|
| `MEDPLUM_ADMIN_PASSWORD` | Password for the CareView EHR project admin |
| `MEDPLUM_PRACTITIONER_PASSWORD` | Password for demo practitioner users (Dr. Mitchell, Dr. Park) |
| `MEDPLUM_SUPERADMIN_PASSWORD` | New password for the Medplum seeded super admin (optional, recommended) |
| `MEDPLUM_ADMIN_EMAIL` | Admin email (default: `admin@careview.example`) |

On OpenShift, these come from the `medplum-user-credentials` Kubernetes Secret. For local dev, set them as environment variables or in a `.env` file.

## Demo Users

After loading:

| User | Email | Role |
|---|---|---|
| Dr. Sarah Mitchell | `sarah.mitchell@careview.example` | Primary demo practitioner |
| Dr. James Park | `james.park@careview.example` | Secondary demo practitioner |

Passwords are configured via environment variables — see above.

## Verifying

After the data is loaded:

```bash
# Authenticate (get a token)
CODE=$(curl -sf -X POST http://localhost:8103/auth/login \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"$MEDPLUM_ADMIN_EMAIL\",\"password\":\"$MEDPLUM_ADMIN_PASSWORD\",\"codeChallengeMethod\":\"plain\",\"codeChallenge\":\"verify\"}" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['code'])")

TOKEN=$(curl -sf -X POST http://localhost:8103/oauth2/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=authorization_code&code=$CODE&code_verifier=verify" \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# List patients
curl -sf http://localhost:8103/fhir/R4/Patient \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# Patient 1 conditions (hypertension + diabetes)
curl -sf "http://localhost:8103/fhir/R4/Condition?patient=patient-1" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# Patient 1 blood pressure (142/92)
curl -sf "http://localhost:8103/fhir/R4/Observation?patient=patient-1&category=vital-signs" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool

# Patient IPS (International Patient Summary)
curl -sf "http://localhost:8103/fhir/R4/Patient/patient-1/\$summary" \
  -H "Authorization: Bearer $TOKEN" | python3 -m json.tool
```

## SMART on FHIR

The loader registers acp-writer with `launchUri=<writer-origin>/api/v1/launch` and `redirectUri=<writer-origin>/api/v1/launch/callback`.

1. Sign in to the mock-EHR and select a patient.
2. Click **Generate Care Plan**. The writer BFF validates the issuer, creates one-time state/PKCE and redirects to Medplum.
3. The EHR UI's `/oauth` route uses Medplum's login and scope-consent components. Medplum validates the registered client redirect URI.
4. The BFF exchanges the code and reads the IPS server-side, then discards the access token and creates a patient-scoped HttpOnly session.
5. Review the exact generated artifact. Signed approval binding controls publication back to FHIR.

Every **Generate Care Plan** launch starts a new run. To return to a patient's existing runs and care plans without starting one (reviews, demos), open the patient's **Care Plans** tab and click **Open Care Plan Writer**. It is the same sign-in and consent, sent to the writer's review launch address (`<launchUri>/review`); the writer then creates the session and starts no run. A writer that predates the review address answers 404, so the button never starts a run by accident.

### SMART client credentials

The loader stores `SMART_CLIENT_ID` and `SMART_CLIENT_SECRET` in Kubernetes Secret `smart-client-credentials`. The writer BFF consumes them through individual `secretKeyRef` environment entries. No browser or UI document root receives the secret; `/smart-config.json` returns 404. The deprecated JSON Secret key is retained only for migration and must never be mounted into a UI. Local `SMART_CONFIG_DIR` writes a mode-600 `smart-client.env` for the backend, not browser configuration.

The loader's ServiceAccount is limited to the named Secret and does not print client credentials. After registration or rotation restart the writer BFF. Use `launch openid fhirUser patient/*.read user/Practitioner.read` with Medplum 5.1.27: the summary also needs access to its practitioner author. That provider's PKCE token branch does not enforce the confidential client secret; PKCE and single-use codes remain required. See [security](../docs/security.md).

## Cluster prerequisites and image builds

The [prerequisite chart](deploy/chart/), Medplum loader, server configuration,
synthetic fixtures, and component Containerfiles remain. The legacy shell
installation/teardown wrappers are retired. See
[building component images](../docs/component-images.md) for the loader/UI build
contexts and the [operator guide](../carewright-operator/README.md) for configuring
the writer that consumes this infrastructure.

The application operator/bootstrap does **not** install this EHR stack, register
its SMART client, or seed its users/patients. The chart still contains
OpenShift-specific defaults, including exposure and storage settings, and needs
environment-specific review. It is not a general Kubernetes/Kind EHR installer.

## Version Pinning

All Medplum components are pinned to version **5.1.27**. See `dev_docs/ui/mock-ehr-design.md` for the version pinning rationale and upgrade process.

The OAuth page redirects only to an allowlist of exact writer UI origins (comma-separated, `scheme://host[:port]`); an empty allowlist refuses authorization, and only the fixed `/api/v1/launch/callback` path is accepted. The allowlist is a **deploy-time** setting: the UI reads `smartRedirectOrigins` from `/config.json`, so one published image serves any deployment. When `/config.json` supplies the key, its value replaces anything compiled into the image, and an empty or malformed value refuses every redirect. The `VITE_SMART_REDIRECT_ORIGINS` build argument remains as the fallback for independent UI development, where no `/config.json` is mounted. See [security](../docs/security.md) for the Medplum login-API probe and deployment requirements.

When using the prerequisite chart, set `acpWriterOrigin` explicitly to the
operator-managed writer's actual browser origin; do not rely on the legacy
writer hostname fallback. The chart uses that origin for the loader's launch
and callback URIs and the OAuth page's default redirect allowlist.
`mockEhrApp.smartRedirectOrigins` can add origins but must include the registered
writer origin. Configure the writer's `spec.smart` credentials, public origin,
issuer allowlist, redirect URI, and write-target issuers to match.

The loader registers a new SMART client on each run. Verify that the expected
`smart-client-credentials` Secret was refreshed successfully, then restart any
writer BFF consuming its values as environment variables; the removed wrappers
no longer do that automatically. The Secret must be available in the writer's
namespace. Keep it out of UI mounts and version control.
