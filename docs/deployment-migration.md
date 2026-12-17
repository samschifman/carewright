# Deployment migration: retiring legacy application launchers

The CareWright operator is the canonical application deployment path. Start with
[the operator guide](../carewright-operator/README.md) for prerequisites, pipeline
resources, session/security configuration, and readiness checks. The
[OpenShift end-to-end guide](../carewright-operator/docs/openshift-e2e.md) describes
the development deployment and its known limits.

This cleanup does **not** establish full Kubernetes/Kind support. Portable
bootstrap and UI exposure are implemented, but full workload health,
EHR/SMART browser integration, end-to-end pipeline execution, and recovery still
need validation. See [bootstrap prerequisites](../carewright-operator/docs/bootstrap-prerequisites.md)
and [HTTPS Ingress exposure](../carewright-operator/docs/ui-exposure.md).

## Removed entrypoints

The following full-system deployment files and their obsolete tests are removed,
not archived as another executable deployment path:

- `compose.yml` — the default local application/demo stack and split-service profiles.
- `compose.orchestrated.yml` — the full-system SonataFlow development overlay.
- `compose.acp-dev.yml` — the writer/BFF development overlay.
- `scripts/demo-up.sh`, `scripts/demo-down.sh`, and `scripts/demo-backup.sh`, plus
  their shared `scripts/demo-common.sh` helper.
- `scripts/render-workflows-for-compose.py` — the Compose-only workflow renderer.

The legacy script-based cluster deployment path is also removed:

- Root `deploy/install.sh`, `deploy/deploy-all.sh`, `deploy/teardown-all.sh`, and
  `deploy/verify-all.sh`.
- Root `deploy/setup/` namespace, OpenShell, and Secret setup scripts, plus the
  obsolete `deploy/lib.sh` helper and cluster/secrets environment templates.
- `cpg-ingester` and `acp-writer` component `deploy.sh`, `teardown.sh`, `verify.sh`,
  `setup-images.sh`, and `openshell/deploy.sh` wrappers.
- `mock-EHR` installation/teardown/verification and OpenShift BuildConfig setup
  wrappers, their unused `smart-lib.sh` helper, and wrapper-only tests. Security
  checks for the retained EHR chart now run directly against rendered manifests.
- `deploy/load-published-artifacts.sh`, its wrapper-only test, and
  `scripts/run-e2e-openshift.sh`, which targeted the retired topology rather than
  the operator-managed deployment.

The audited **40 obsolete manifests/templates** are also removed:

- The application Helm charts in `cpg-ingester/deploy/chart/`,
  `acp-writer/deploy/chart/`, `acp-writer/deploy/chart-pods/`, and
  `acp-writer/decision-service/deploy/chart/` (24 files).
- The old policy templates, router fragments, and target policy under
  `cpg-ingester/deploy/openshell/` and `acp-writer/deploy/openshell/` (12 files).
- `deploy/openshell-router/deploy.yaml`, `deploy/openshell/gateway.toml.tmpl`, and
  `deploy/platform/minio.yaml` (3 files).
- The standalone writer UI manifest `acp-writer/ui/deploy/acp-dev.yaml` (1 file).

The operator does not read those old component policy templates: it generates
its default filesystem policy and endpoint-specific network access from the
pipeline/SandboxRequest specifications. Custom `policyRef` ConfigMaps remain
supported. Bootstrap's current service-proxy/provider templates remain intact;
removing the old manifests does not disable the operator's security enforcement
or change any live installation.

There is no replacement default Compose command, legacy cluster wrapper, or one-command local demo.
Application configuration now belongs in operator custom resources and referenced
Kubernetes Secrets, not in a second application deployment topology. Do not mix
competing manually managed workloads and operator-managed applications in one namespace.

## Retiring standalone MCP manifests

The six legacy standalone MCP integration manifests are removed:

- `deploy/mcp-gateway/gateway.yaml.tmpl` and `deploy/mcp-gateway/virtual-servers.yaml`.
- `acp-writer/deploy/mcp/acp-writer-mcp.yaml.tmpl` and `acp-writer/deploy/mcp/registration.yaml`.
- `mock-EHR/deploy/mcp/mock-ehr-mcp.yaml.tmpl` and `mock-EHR/deploy/mcp/registration.yaml`.

Their separate MCP Gateway governance guide and navigation links are also removed.
These templates are not inputs to operator reconciliation. This is script and
manifest cleanup only: **the operator-managed writer MCP component, `spec.mcp`,
Python servers/tool catalog, dependencies, container build, and image publishing
remain unchanged**. There is no CRD/API migration or automatic deletion of the
operator's MCP SandboxRequest in this change. Removing that runtime is a separate
follow-up requiring coordinated operator changes.

Previously installed standalone MCP resources are not deleted by removing tracked
files. Inventory any such Deployments, Services, Routes, gateway registrations,
and virtual servers before an administrator-reviewed cleanup. Removing these
manifests does not migrate their gateway governance to the operator or REST APIs.
Historical design documents remain point-in-time records.

## Retained development and prerequisite tools

| Tool or artifact | Scope |
|---|---|
| `compose.slice.yml` and `scripts/run-slice-local.sh` | Synthetic slice/prompt evaluation only, retained pending evaluation-owner sign-off |
| `scripts/slice_automation_guard.py` | Evaluation acceptance checks used by the slice runner and tests |
| `mock-EHR/deploy/compose-medplum.yml` | Component-only Medplum development fixture; not a complete application deployment |
| Operator prerequisite bootstrap, prerequisite charts, and Medplum loader | Infrastructure provisioning; EHR exposure still has OpenShift assumptions |
| Component Containerfiles and image-publishing workflows | Build inputs for workloads, independent of the retired launchers; see [image build commands](component-images.md) |
| Component workflow sources and operator-embedded copies | Reconciliation inputs kept synchronized by tests; workflow deduplication is a separate migration |
| Medplum and isolated inference charts, bootstrap proxy/provider templates | Retained prerequisite inputs, not replacement application charts |
| Component CLI tools, Python services, UI development servers, and unit tests | Independent component development, not full-system deployment |

The retained slice configuration is self-contained. Its runner explicitly selects
that file and the `slice-local` project; it no longer depends on the removed base
file or stops a default Compose project. Host-published slice ports bind to
loopback. It retains the evaluation services, state mounts, caller/receiver
credentials, and tracing configuration. Development-only credentials, permissive
fixture settings, and prompt capture make it unsuitable for production or real
patient data. It is not an operator readiness or Kubernetes compatibility test.
The runner still manages its own evaluation project's lifecycle and can rebuild
its images; do not run it alongside services using the same host ports.

## Existing local data and backups

Removing tracked launchers does not stop containers, remove images or volumes,
change local credential files, or alter a cluster. This cleanup does not execute
the retained evaluation runner either.

Before changing an existing local environment, inventory its containers, project
names, volumes, credentials, and backups with your container tooling. Existing
local backups remain local artifacts; there is no automatic restore/import of
the old demo snapshots, databases, jobs, or artifacts into operator-managed
pipelines. Do not import patient data or credentials into synthetic evaluation
fixtures. Plan and validate any required data migration separately, and keep
credential files and backup contents out of version control.

## Follow-up scope

This cleanup removes executable legacy deployment wrappers and the audited
obsolete application manifests/templates, including standalone MCP integration
manifests, not application runtime code, operator APIs/controllers, every
prerequisite chart, or monolith entrypoints. Component workflow sources and
operator-embedded copies remain synchronized by tests. Workflow-source
deduplication, runtime MCP retirement, and any evaluation-harness replacement
remain separate migrations. The old standalone
API smoke script has not been rewritten into an operator deployment test by
this manifest cleanup.

Bootstrap plus operator still does not provision the entire EHR/SMART,
inference/embedding, MLflow, separate automation receiver, or native Kubernetes
Ingress/DNS/TLS setup. Closing those gaps and proving full Kind workload/browser
health remain Track A work. No removed wrapper is a claimed substitute for those
missing integrations. Old wrapper-managed environments require an explicit
cleanup/data migration plan; removing scripts does not retire their live
resources. Historical `dev_docs/` references are point-in-time records, not
current launch instructions.
