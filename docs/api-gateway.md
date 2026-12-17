# API Gateway for Pod-Split Services

> This document describes the earlier separate API-gateway topology, not the
> current application installer. Legacy deployment wrappers are retired. Use the
> [operator guide](../carewright-operator/README.md) for generated BFF/workflow
> endpoint wiring; the operator does not install the separate gateway described
> below.

This document describes the API gateway that provides a unified REST interface to the acp-writer pod-split deployment. External callers see one URL; the gateway routes each request to the correct backend pod by path.

## Why an API Gateway?

The acp-writer is decomposed into 5 pods by security profile (see [Agent Security with OpenShell](openshell-agent-security.md)). Each pod runs a subset of the API — Patient Data handles `/api/v1/scan`, the Decision Engine handles `/api/v1/decisions/*`, and so on.

Without a gateway, every caller needs to know which pod handles which endpoint. The cpg-ingester Delivery agent would need separate URLs for guideline registration (LLM Reasoning pod) and DMN model deployment (Decision Engine pod). The UI would need to know that care plan approval goes to the FHIR Server pod while recommendation search goes to LLM Reasoning.

The API gateway makes the pod split transparent. Callers send all requests to `http://acp-writer-api:8080`, and the gateway routes by path.

## Architecture

```mermaid
graph LR
    subgraph callers["Callers"]
        DEL[cpg-ingester<br/>Delivery]
        UI[acp-writer UI]
        MCP[MCP Proxy]
    end

    subgraph gw["API Gateway"]
        NGX["Nginx<br/><i>Path-based routing</i>"]
    end

    subgraph pods["acp-writer Pods"]
        PAT[Patient Data<br/><i>/api/v1/scan</i>]
        LLM[LLM Reasoning<br/><i>/api/v1/guidelines<br/>/api/v1/knowledge/*<br/>/api/v1/resolve<br/>/api/v1/compose</i>]
        DMN[Decision Engine<br/><i>/api/v1/decisions/*<br/>/api/v1/execute</i>]
        FHG[FHIR Generation<br/><i>/api/v1/generate-bundle</i>]
        FHS[FHIR Server<br/><i>/api/v1/careplans<br/>/api/v1/write</i>]
    end

    DEL -->|POST /api/v1/guidelines<br/>POST /api/v1/decisions/models<br/>POST /api/v1/knowledge/...| NGX
    UI -->|GET/POST /api/v1/careplans<br/>GET /api/v1/decisions/models| NGX
    MCP -->|various| NGX

    NGX --> PAT
    NGX --> LLM
    NGX --> DMN
    NGX --> FHG
    NGX --> FHS
```

## Routing Table

All requests go to `http://acp-writer-api:8080`. The gateway routes by path prefix:

| Path | Backend Pod | Purpose |
|---|---|---|
| `/api/v1/scan` | `acp-patient-data` | Extract patient data from FHIR IPS Bundle |
| `/api/v1/decisions/` | `acp-decision-engine` | Deploy, list, evaluate DMN models |
| `/api/v1/execute` | `acp-decision-engine` | Execute DMN models (pipeline step) |
| `/api/v1/guidelines` | `acp-llm-reasoning` | Register/list clinical practice guidelines |
| `/api/v1/knowledge/` | `acp-llm-reasoning` | Ingest and search recommendations |
| `/api/v1/resolve` | `acp-llm-reasoning` | Resolve applicable guidelines (pipeline step) |
| `/api/v1/retrieve` | `acp-llm-reasoning` | Retrieve recommendations (pipeline step) |
| `/api/v1/compose` | `acp-llm-reasoning` | Compose care plan brief (pipeline step) |
| `/api/v1/review-fhir` | `acp-llm-reasoning` | Review FHIR bundle (pipeline step) |
| `/api/v1/generate-bundle` | `acp-fhir-generation` | Generate FHIR Bundle + validate |
| `/api/v1/careplans` | `acp-fhir-server` | Care plan CRUD and lifecycle |
| `/api/v1/write` | `acp-fhir-server` | Write FHIR Bundle to server |
| `/health` | Gateway (direct) | Gateway health check |

## Implementation

The gateway is an Nginx reverse proxy deployed as a Kubernetes Deployment + ConfigMap + Service:

- **ConfigMap** (`acp-writer-api-gateway`) — contains `nginx.conf` with the routing rules
- **Deployment** (`acp-writer-api`) — runs the UBI9 Nginx image, mounts the config
- **Service** (`acp-writer-api`) — ClusterIP on port 8080

Timeouts are set to 600 seconds to accommodate LLM inference calls (plan composition, FHIR generation).

## Callers

| Caller | Env Var | Value |
|---|---|---|
| cpg-ingester Delivery | `ACP_WRITER_URL` | `http://acp-writer-api:8080` |
| acp-writer UI | `API_URL` | `http://acp-writer-api:8080` |
| acp-writer MCP Proxy | `FHIR_SERVER_URL` | `http://acp-writer-api:8080` (optional — can call pods directly) |

## Relationship to Other Gateways

The REST gateway design and OpenShell operate at different levels:

| Gateway | Level | Purpose |
|---|---|---|
| **API Gateway** (this doc) | HTTP path routing | Unifies pod-split services behind one URL |
| **[OpenShell](openshell-agent-security.md)** | Network/kernel | Enforces per-pod network policies at the kernel level |

The API gateway design handles infrastructure routing; OpenShell handles network-level security. Legacy standalone MCP gateway manifests are retired; the operator-managed writer MCP component is unchanged.

## Deployment

The earlier gateway deployment is not part of the operator-managed application
path. Do not apply a separate routing layer based on this design description;
configure clients against the operator-reported BFF endpoints instead.

## Further Reading

- [Agent Security with OpenShell](openshell-agent-security.md) — why the pods are split
- [acp-writer OpenAPI spec](../acp-writer/api/openapi.yaml) — full API surface definition
