# Build individual component images

Component Containerfiles and their build contexts are retained independently of
application deployment. Local builds use Podman (or equivalent Docker commands)
and do not create cluster resources. Legacy OpenShift BuildConfig/ImageStream
setup wrappers are retired.

Run examples from the repository root. Set an explicit tag for the source being
built:

```bash
TAG="$(git rev-parse --short HEAD)"
podman build -f cpg-ingester/deploy/pods/Containerfile.ingestion \
  -t "localhost/cpg-ingester-ingestion:$TAG" .
podman build -f acp-writer/deploy/pods/Containerfile.bff \
  -t "localhost/acp-writer-bff:$TAG" .
```

For another image, substitute the Containerfile, image name, and context from the
tables below. Paths are relative to the repository root. Shared Python/UI inputs
are why most application builds require the **repository root** as context; do
not switch them to a component subdirectory.

## Operator-managed workload images

| Image name | Containerfile | Build context |
|---|---|---|
| `cpg-ingester-ingestion` | `cpg-ingester/deploy/pods/Containerfile.ingestion` | `.` |
| `cpg-ingester-llm` | `cpg-ingester/deploy/pods/Containerfile.llm-analysis` | `.` |
| `cpg-ingester-assembly` | `cpg-ingester/deploy/pods/Containerfile.assembly` | `.` |
| `cpg-ingester-delivery` | `cpg-ingester/deploy/pods/Containerfile.delivery` | `.` |
| `cpg-ingester-bff` | `cpg-ingester/deploy/pods/Containerfile.bff` | `.` |
| `cpg-ingester-ui` | `cpg-ingester/ui/Containerfile` | `.` |
| `acp-writer-patient-data` | `acp-writer/deploy/pods/Containerfile.patient-data` | `.` |
| `acp-writer-llm` | `acp-writer/deploy/pods/Containerfile.llm-reasoning` | `.` |
| `acp-writer-decision` | `acp-writer/deploy/pods/Containerfile.decision-engine` | `.` |
| `acp-writer-fhir-gen` | `acp-writer/deploy/pods/Containerfile.fhir-generation` | `.` |
| `acp-writer-fhir-srv` | `acp-writer/deploy/pods/Containerfile.fhir-server` | `.` |
| `acp-writer-bff` | `acp-writer/deploy/pods/Containerfile.bff` | `.` |
| `acp-writer-ui` | `acp-writer/ui/Containerfile` | `.` |
| `acp-writer-mcp` | `acp-writer/deploy/pods/Containerfile.mcp` | `.` |
| `decision-service` | `acp-writer/decision-service/deploy/Containerfile` | `acp-writer/decision-service` |
| `carewright-operator` | `carewright-operator/Dockerfile` | `carewright-operator` |

For example, the decision runtime and operator use their own contexts:

```bash
podman build -f acp-writer/decision-service/deploy/Containerfile \
  -t "localhost/decision-service:$TAG" acp-writer/decision-service
podman build -f carewright-operator/Dockerfile \
  -t "localhost/carewright-operator:$TAG" carewright-operator
```

## Prerequisite, evaluation, and independent component images

| Image name | Containerfile | Build context |
|---|---|---|
| `medplum-loader` | `mock-EHR/deploy/Containerfile.loader` | `mock-EHR` |
| `mock-ehr-app` | `mock-EHR/ui/Containerfile` | `mock-EHR/ui` |
| `litellm` | `platform/litellm/deploy/Containerfile` | `platform/litellm` |
| `automation` | `automation/deploy/Containerfile` | `.` |
| `cpg-ingester` (monolith) | `cpg-ingester/deploy/Containerfile` | `.` |
| `acp-writer` (monolith) | `acp-writer/deploy/Containerfile` | `.` |

Keep build inputs such as the Medplum loader/data, LiteLLM config, dependency
manifests, UI/nginx config, shared contracts, and decision-service Java sources.
No component credential files belong in images or version control. Retaining an
image build does not make that component an operator-managed service; notably,
the separate automation receiver and EHR are not installed by the application
operator.

## Publish and select an image

The existing [component publishing workflow](../.github/workflows/publish-images.yml)
builds the split ingester/writer and mock-EHR image matrices. The
[operator workflow](../.github/workflows/publish-operator-image.yml) builds the
operator separately. Preserve their Containerfile/context inputs. They can also
be dispatched for pre-merge images; use their reported tags rather than assuming
that every image uses the same tag or that a local build has been published.

For a local image you want to publish, authenticate with your registry tooling,
tag it under an authorized repository, and push it explicitly. Do not put registry
passwords or tokens into checked-in files or command-line arguments.

Building or pushing does **not** deploy an image. Select the published full image
reference in the corresponding parent pipeline CR, or update the operator
Deployment image for an operator change. A local Kind cluster alternatively needs
images loaded into its nodes with matching image-pull configuration. A successful
host-architecture build is not proof of multi-platform support or a healthy
operator-managed deployment. Full Kind workload/browser validation remains
separate from this cleanup.
