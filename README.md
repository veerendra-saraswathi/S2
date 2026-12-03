<div align="center">

# Samanvaya 2 (S2)

**An open-source enterprise data operating system and operational digital twin for civilian industry**

[![CI](https://github.com/veerendra-saraswathi/S2/actions/workflows/ci.yml/badge.svg)](https://github.com/veerendra-saraswathi/S2/actions/workflows/ci.yml)
![Licence](https://img.shields.io/badge/licence-Apache--2.0-2ea44f)
![Status](https://img.shields.io/badge/status-Phases%203%20and%204%20in%20progress-f59e0b)
![Python](https://img.shields.io/badge/python-3.13-3776ab?logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18%20%2B%20PostGIS-336791?logo=postgresql&logoColor=white)
![Kafka](https://img.shields.io/badge/Apache%20Kafka-KRaft-231f20?logo=apachekafka&logoColor=white)
![OPA](https://img.shields.io/badge/policy-Open%20Policy%20Agent-7d9199)

[What it is](#what-it-is) · [Civilian use](#civilian-use) · [Features](#features) · [Architecture](#architecture) · [Measured](#measured) · [Samanvaya family](#the-samanvaya-family) · [Quick start](#quick-start) · [Roadmap](#roadmap)

</div>

## What it is

Industrial operators hold their picture of the world in pieces: drone and robot telemetry in one place, asset records in an ERP, work orders in a CMMS, measurements in SCADA, maps in a GIS. S2 joins those pieces into one typed model of the business, called an **ontology**, that people and software can query, act on and audit.

```mermaid
flowchart LR
    subgraph SRC["Where the data lives today"]
        direction TB
        s1["UAV and UGV telemetry"]:::src
        s2["ERP and CMMS records"]:::src
        s3["SCADA and sensors"]:::src
        s4["GIS and imagery"]:::src
    end

    subgraph S2P["Samanvaya 2"]
        direction TB
        p1["Ingest and store"]:::ingest
        p2["Ontology: objects, links, actions"]:::core
        p3["Policy, tenancy and audit"]:::gov
        p1 --> p2
        p3 -.- p2
    end

    subgraph USE["Who uses it"]
        direction TB
        u1["Operators and supervisors"]:::use
        u2["Applications and dashboards"]:::use
        u3["AI agents, propose only"]:::use
    end

    SRC --> p1
    p2 --> USE
    USE -->|"governed actions"| p2
    p2 -->|"write-back"| s2

    classDef src fill:#475569,stroke:#1e293b,color:#ffffff
    classDef ingest fill:#0891b2,stroke:#155e75,color:#ffffff
    classDef core fill:#2563eb,stroke:#1e3a8a,color:#ffffff
    classDef gov fill:#b45309,stroke:#78350f,color:#ffffff
    classDef use fill:#15803d,stroke:#14532d,color:#ffffff
```

Three ideas carry the design:

| | Idea | What it means in practice |
|---|---|---|
| 🧩 | **Model the business, not the tables** | A drone, a substation and the fact that one inspects the other are first-class, typed things with an API, whatever systems the data came from. |
| 🛡️ | **Every change is a governed action** | Nobody edits state directly. A change is a named action with validated parameters, a policy decision, and where required a second person's approval. |
| 🔗 | **Everything is on the record** | Each action, approval and denial is written to an append-only, hash-chained audit log that can be re-verified at any time. |

## Civilian use

S2 is built for civilian commercial work only:

- **Energy and utilities:** inspection of lines, substations and wind turbines
- **Civil infrastructure:** bridges, tunnels, highways, solar farms
- **Manufacturing and warehouse logistics**
- **Precision agriculture and forestry**
- **Survey, search and rescue, and disaster response**

S2 does not build, and will not accept changes that add:

- targeting, tracking or surveillance of people
- weapons or payload release
- electronic attack
- any path from S2 or an AI agent into a vehicle's control loop

The full rule, shared by every Samanvaya repository, is in [S1.a's Civilian use section](https://github.com/veerendra-saraswathi/S1.a#civilian-use).

## Features

### Ontology
- **Object, link and action types**, defined as code in YAML **packs** and applied through the API. Applying is idempotent: a removed property is deprecated rather than dropped, and a change that would reinterpret stored data is refused.
- **Typed properties:** text, numbers, dates, JSON, a map point or shape (PostGIS), a media reference, or a **time-series** bound to a metric in TimescaleDB.
- **Links in both directions.** For example, `inspects` / `inspectedBy`, with cardinality.
- **Shipped packs:**
  - [`core-fleet`](ontologies/core-fleet/pack.yaml): `CommercialDrone`, `GroundRobot`, `InspectionMission`, `WorkOrder`, four actions and three triage rules
  - [`energy-grid`](ontologies/energy-grid/pack.yaml): `Substation`, `WindTurbine`
  - S1.a's `drone-engineering` pack adds requirements, builds, test runs and anomalies on top.

### Governed actions, approvals and audit
- **One path for every change.** A request's parameters are checked against a JSON Schema. One OPA decision then covers both who may act and whether the object's state allows it. Edits, queued write-backs and the audit entry commit in one transaction.
- **Fail closed.** If OPA is unreachable, or returns anything but a clean allow, nothing runs.
- **Four-eyes approval.** An action can require a second person. Approving it re-runs the policy against current state, and requesters cannot approve their own requests.
- **Policies see more than the target.** An action's `policy_context` loads the objects its parameters name, so a policy can check, say, the test run a build step cites. With `follow` it sees linked objects whole, two hops deep (a drone's subsystems and the anomalies against them), and is told when a list was cut short. `covered_by` asks PostGIS whether one object's geometry lies inside another's, such as a flight's track inside its permitted area. `series` summarises an object's telemetry over windows the parameters give (count, min, max, first and last above a threshold), so a policy judges on what S2 holds, not on figures the caller supplies.
- **Documents.** `POST /v1/documents` keeps a file (a certificate, a permit) in the object store under its SHA-256, and records name it as `s2-document:sha256:<hex>`. A record naming one that is not stored is refused. `GET /v1/documents/{sha256}` serves it only after checking the bytes still hash to it, and markings decide who may read it. Because the reference goes through an action into the audit chain, the chain commits to the file.
- **Audit chain.** An append-only, per-tenant hash chain of every request, approval, refusal and execution. `GET /v1/audit/verify` re-walks it. Each decision's audit entry cites the exact input its policy was given and the revision of the policies that made it, both kept append-only, so the decision can be re-run later on exactly what made it, and entries can be re-hashed outside the database. The action executor anchors each chain's Merkle root in a write-once (S3 Object Lock) bucket, `GET /v1/audit/proofs` proves any entry against an anchor, and each anchor carries a consistency proof that it extends the one before, so the anchored history can be checked to have only grown ([audit-hash.md](docs/architecture/audit-hash.md)).

### Access control and tenancy
- **Sign-in through Keycloak (OIDC).** Tokens are verified by signature, issuer, audience and expiry. Realm roles gate the admin endpoints.
- **Tenant isolation** through PostgreSQL row-level security on every ontology row. The engine refuses to run as a role that could bypass it.
- **Security markings on reads.** A property, series, link or audit entry marked `internal` does not exist for anyone not cleared for it ([ADR 0010](docs/architecture/adr/0010-markings-on-reads.md)).

### Telemetry
- **MQTT → Kafka → TimescaleDB.** Readings are keyed by tenant, object type, primary key and metric, so ingestion never waits on the ontology.
- **Telemetry contract v1**, frozen: a JSON Schema plus 68 conformance cases ([contracts/telemetry/v1](contracts/telemetry/v1/README.md)). The bridge is strict, so anything off-contract goes to `s2.telemetry.dlq` instead of being stored.
- **A hardened broker.** Every listener requires a login and enforces a per-user topic ACL. Gateways connect over TLS on 8883, and plain 1883 is bound to localhost.
- **Scales out.** `s2.telemetry.raw` has 4 partitions, read by two sinks. Each sink writes a batch as one `unnest` insert per table, with at most 0.1 s of batch wait. Inserts are idempotent, so replays are harmless.

### Write-back to enterprise systems
- **Outbox and executor.** Write-backs are queued in the same transaction as the change. The `action-executor` then delivers them at least once, with leased claims, retries with backoff and dead letters.
- **Connectors:** `http`, `log`, IBM Maximo and SAP PM. Maximo and SAP PM are tested against API fakes, not yet against real systems.

### Lakehouse
- **Iceberg datasets** on S3-compatible storage (SeaweedFS), with **branches** that can be previewed and promoted.
- **Sync into objects** through the API, with per-value provenance in the audit log, and **lineage** in Dagster.

### Workshop
The operator workspace at <http://localhost:5173> ([its README](apps/workshop-ui/README.md)) has these views:
- the ontology explorer and object pages, with live series, links and history
- **triage** queues from the packs' rules, a **map** of the fleet, an **approvals** queue and the **audit** log
- **Traceability:**
  - a build's gate journey: `BUILT` → `SIM_PASSED` → `BENCH_PASSED` → `CLEARED_FOR_FLIGHT`, with the run that earned each step, flagging any step the evidence no longer supports
  - each requirement with the builds that implement it and the runs that verify it

### Governed AI agents
- **An agent on a local model** (Ollama) works the triage queues and **proposes** actions with a rationale ([ADR 0015](docs/architecture/adr/0015-governed-agents.md)).
- **Agents cannot commit a change.** An action open to agents must require approval, and neither the agent nor the person it acts for may approve the proposal. This is enforced at definition time, in policy and by a database constraint.

## Status

Phases 1 and 2 are done; 3 and 4 are in progress.

| Area | State |
|---|---|
| Ontology engine: registry, objects, links, governed actions, `policy_context`, audit chain | 🟢 Built and tested |
| Ingestion: strict MQTT bridge on contract v1, Kafka (4 partitions), two TimescaleDB sinks, telemetry simulator | 🟢 Built, tested, and soaked for an hour at 100 drones |
| MQTT broker: logins, topic ACLs, TLS for gateways | 🟢 Built and tested against real gateways |
| Policies (OPA / Rego) for actions, with four-eyes approval | 🟢 Built and tested |
| Read-side access control (markings) | 🟢 Enforced on the Compose stack for objects, links, series and audit entries |
| Action executor (write-back delivery) | 🟢 Delivering on the Compose stack. Maximo and SAP PM adapters tested against fakes only |
| Lakehouse: Iceberg, branches, sync into objects, Dagster lineage | 🟢 Run on the Compose stack. No dbt or incremental sync yet |
| Workshop UI | 🟢 Clicked through against the real engine, including the traceability views. Polls rather than streaming; no timeline or 3D view yet |
| Local stack (Docker Compose) | 🟢 Runs on Docker Desktop for macOS |
| Governed AI agents | 🟡 Tested with a scripted model; not yet run against a real model on the stack |
| Helm chart (ontology engine only) | 🟡 Written, not yet linted or installed |
| Predictive models and what-if simulation | ⚪ Not started |

What was verified, and how, is recorded in [docs/scaffold-verification.md](docs/scaffold-verification.md).

## Architecture

The [specification](docs/architecture/spec.md) describes seven layers. This is where each one stands today.

| # | Layer | In this repository | State |
|---|---|---|---|
| 1 | Ingestion and connector fabric | `services/ingestion-connectors`, `contracts/` | 🟢 MQTT telemetry path on contract v1. CDC and batch ingestion not yet |
| 2 | Lakehouse and lineage | `services/pipeline-orchestrator` | 🟢 Iceberg datasets and branches, sync with provenance, Dagster lineage. No dbt yet |
| 3 | Operational ontology | `services/ontology-engine`, `ontologies/` | 🟢 Object types, properties, links, actions, instances, triage rules |
| 4 | Time-series, geospatial, media | TimescaleDB and PostGIS, read through the engine | 🟡 Time-series and one geometry per object. Media indexing later |
| 5 | AI, simulation, governed agents | `services/agent-runtime`, `services/ai-simulation` | 🟡 Governed agents (propose only). Models and simulation later |
| 6 | Workshop application builder | `apps/workshop-ui` | 🟡 A fixed set of views, built and in use. Composable dashboards not yet |
| 7 | Security, access control, audit | `packages/s2-common`, `policies/`, engine, broker | 🟡 OIDC, roles, policy on actions, tenant isolation, markings, audit chain, broker ACLs and TLS. [Known gaps](docs/architecture/overview.md#security-model-and-known-gaps) |

### What runs today

Two paths meet at the ontology engine. Telemetry flows in from the field and lands in TimescaleDB. People, pipelines and agents act through the engine, which is the only writer of ontology state.

```mermaid
flowchart LR
    gw["field gateways<br/>(S1.a) or telemetry-sim"]:::ingest -->|"MQTT, TLS 8883"| mqtt[("Mosquitto<br/>logins + ACL")]:::ingest
    mqtt --> bridge["mqtt-bridge<br/>contract v1, strict"]:::ingest
    bridge -->|"s2.telemetry.raw<br/>4 partitions"| kafka[("Kafka")]:::ingest
    bridge -.->|"off-contract"| dlq[("s2.telemetry.dlq")]:::ingest
    kafka --> sink["timeseries-sink ×2"]:::ingest
    sink --> tsdb[("TimescaleDB")]:::store

    user(["Operator, in the Workshop"]):::use -->|"sign in"| kc["Keycloak"]:::gov
    user -->|"REST + token"| engine["ontology-engine"]:::core
    agent["agent-runtime<br/>local model"]:::use -->|"proposals"| engine
    pipe["pipelines<br/>Iceberg + Dagster"]:::ingest -->|"sync with provenance"| engine
    engine -->|"allow or deny"| opa["OPA"]:::gov
    engine -->|"ontology, audit, outbox"| pg[("PostgreSQL + PostGIS")]:::store
    engine -->|"time-series reads"| tsdb
    pg -->|"outbox"| exec["action-executor"]:::ingest
    exec -->|"write-backs"| ext(["ERP, CMMS"]):::planned

    classDef ingest fill:#0891b2,stroke:#155e75,color:#ffffff
    classDef core fill:#2563eb,stroke:#1e3a8a,color:#ffffff
    classDef gov fill:#b45309,stroke:#78350f,color:#ffffff
    classDef store fill:#6d28d9,stroke:#4c1d95,color:#ffffff
    classDef use fill:#15803d,stroke:#14532d,color:#ffffff
    classDef planned fill:#94a3b8,stroke:#475569,color:#0f172a,stroke-dasharray: 5 5
```

Colour key:
- teal: ingestion and delivery
- blue: the ontology engine
- amber: identity and policy
- violet: storage
- green: people and agents
- grey dashed: external systems, reached through fakes so far

### What happens when someone requests an action

```mermaid
sequenceDiagram
    autonumber
    actor C as Caller
    participant E as ontology-engine
    participant O as OPA
    participant D as PostgreSQL

    C->>E: POST /v1/actions/groundDrone/apply
    E->>E: Validate parameters (JSON Schema)
    E->>D: Read the target and its policy_context objects
    E->>O: May this actor do this, to this object, now?
    alt Denied
        rect rgba(220, 38, 38, 0.12)
            E->>D: Audit the denial
            E-->>C: 403 with the reasons
        end
    else Allowed, approval required
        rect rgba(245, 158, 11, 0.15)
            E->>D: Record as pending approval, audit the request
            E-->>C: 202, waiting for a second person
        end
    else Allowed
        rect rgba(22, 163, 74, 0.12)
            E->>D: Apply edits, queue write-backs, audit (one transaction)
            E-->>C: 200
        end
    end
```

More detail is in the [architecture overview](docs/architecture/overview.md) and the [decision records](docs/architecture/adr/README.md) (ADRs 0001–0015).

## Measured

All of these were measured on one Mac with Docker Desktop, driven by S1.a's gateway and tools. Method and conditions are in [S1.a's benchmarks](https://github.com/veerendra-saraswathi/S1.a/blob/main/docs/benchmarks.md).

| What | Result |
|---|---|
| End-to-end latency, gateway to stored row, at 10 Hz per drone, quiet host | p95 146, 175, 246 and 293 ms at 3, 10, 50 and 100 drones, against a 500 ms target |
| Sink throughput, before and after one `unnest` insert per table | 864 → 398 ms for a 9,000-row batch (10.4k → 22.6k rows/s) |
| One hour at 100 drones, over TLS, 4 partitions, two sinks | 3,511,364 messages delivered and all stored, none dead-lettered, memory flat. Every minute of the second half was inside 500 ms. The first half was not, because the host stalled, so the timing result is inconclusive |
| A real autopilot through the strict bridge | One ArduCopter SITL sortie: 1,565 messages published, delivered and stored, none dead-lettered |
| Broker access control | Wrong password, no login and an untrusted certificate refused; messages to another tenant's topic dropped, none stored |

## The Samanvaya family

| Repository | Role | How it meets S2 |
|---|---|---|
| Samanvaya 0.5 | Operates a mixed fleet from one screen | Not yet aligned with telemetry contract v1. A difference becomes v2 |
| [S1.a](https://github.com/veerendra-saraswathi/S1.a) | Records what was required, built, tested and flown | Publishes telemetry on contract v1 (it holds a pinned copy and checks it on every push), applies the `drone-engineering` pack, and submits bench and build records through governed actions |
| S2 (this repository) | The ontology, governance and data platform | — |
| [S.1apo](https://github.com/veerendra-saraswathi/S.1apo) | Delivers signed releases to every node, including air-gapped ones | Deploys S2. Its S2 integration (a delivery pack and policy, and an approval for each rollout) is on a branch, not yet merged |
| [S.1aip](https://github.com/veerendra-saraswathi/S.1aip) | The governed AI layer | Planned: agents that act only through S2's actions and approvals |

## Terminology

The example below is the demo data that `make seed` loads.

```mermaid
flowchart LR
    drone["<b>CommercialDrone</b><br/>DRN-0001<br/>callSign: Garuda-1<br/>status: READY<br/>position: geopoint<br/>batteryVoltage: timeseries"]:::obj
    sub["<b>Substation</b><br/>SS-HYD-07<br/>voltageKv: integer<br/>location: geopoint"]:::obj
    act{{"<b>groundDrone</b><br/>parameters: droneId, reason<br/>policy: s2/actions/ground_drone"}}:::act
    log[("Audit log<br/>hash-chained")]:::audit

    drone -->|"inspects"| sub
    sub -.->|"inspectedBy"| drone
    act ==>|"sets status to GROUNDED"| drone
    act -->|"records"| log

    classDef obj fill:#2563eb,stroke:#1e3a8a,color:#ffffff
    classDef act fill:#b45309,stroke:#78350f,color:#ffffff
    classDef audit fill:#6d28d9,stroke:#4c1d95,color:#ffffff
```

| Term | Meaning |
|---|---|
| **Ontology** | The typed model of the business: what kinds of things exist, how they relate, and what may be done to them. |
| **Object type** | A class of thing, such as `CommercialDrone` or `Substation`. Each real drone or substation is an **object** of that type, identified by its primary key. |
| **Property** | A typed field on an object type: text, number, date, a map point or shape, a media reference, or a time-series. A time-series property is a pointer to a metric in TimescaleDB, not a stored value. |
| **Link type** | A named relationship between two object types, readable in both directions (`inspects` / `inspectedBy`). |
| **Action type** | A governed change: a schema for its parameters, the edits it makes, the write-backs it queues, and the policy that guards it. |
| **Pack** | Ontology as code. A YAML file under [`ontologies/`](ontologies/README.md) that defines object, link and action types and is applied through the API. |
| **Governed action** | An action request that has passed parameter validation and a policy decision, and has been audited. This is the only way ontology state changes. |
| **Four-eyes approval** | Some actions need a second person. The requester cannot approve their own request. |
| **Policy** | A rule written in Rego and evaluated by OPA that allows or denies an action, with reasons. |
| **Write-back** | A message to an external system (ERP, CMMS, fleet) produced by an action. It is queued in an **outbox** in the same transaction as the change, to be delivered afterwards. |
| **Audit chain** | An append-only log in which each entry carries a hash of the one before it, so any edit, reordering or gap is detectable. |
| **Tenant** | One customer organisation. PostgreSQL row-level security keeps each tenant's ontology data invisible to the others. |
| **Operational digital twin** | The live, queryable picture of physical assets that results: current state, history, position and relationships. |

## Tech stack

| Concern | Technology | Role in S2 |
|---|---|---|
| API and domain logic | Python 3.13, FastAPI, Pydantic, SQLAlchemy 2, Alembic | The ontology engine and its database migrations |
| Ontology store | PostgreSQL 18 with PostGIS | Definitions, objects (JSONB), links, geometry, audit log, outbox |
| Time-series | TimescaleDB | Telemetry readings and positions |
| Field messaging | MQTT (Eclipse Mosquitto) | Telemetry from vehicles and sensors, with logins, topic ACLs and TLS |
| Event log | Apache Kafka (KRaft, no ZooKeeper) | Durable, replayable log between ingestion and storage |
| Identity | Keycloak (OpenID Connect) | Login, tokens, roles, tenant claim |
| Policy | Open Policy Agent, Rego | Allow or deny on every action |
| Object storage | SeaweedFS (S3-compatible) | Iceberg data and metadata files; later, inspection media |
| User interface | React, TypeScript, Vite, Tailwind CSS, MapLibre GL, oidc-client-ts | The Workshop: explorer, map, live series, actions, approvals, audit |
| Packaging and tooling | uv workspace, pnpm, Ruff, pytest | One monorepo for services, packages and the UI |
| Deployment | Docker Compose (local), Helm (Kubernetes) | Local stack today; chart for the engine |
| Lakehouse | Apache Iceberg (PyIceberg, SQL catalog in PostgreSQL), Dagster | Versioned datasets, branches, sync and lineage |
| Contracts | JSON Schema 2020-12 | Telemetry contract v1, tested in S2 and in every producer |
| Continuous integration | GitHub Actions | Lint, tests, policy tests |

Planned for later phases, per the specification: dbt (Phase 2), CesiumJS 3D views (Phase 3), MLflow and simulation (Phase 4).

## Quick start

Requirements: Docker with Compose v2.24 or newer, `make`, `curl`. About 6 GB of free memory and a few spare CPU cores for the full stack; Kafka is slow to start on a machine that is already busy.

```bash
make up      # build and start everything; the first run pulls images
make seed    # apply the ontology packs, create demo drones and substations
make sim     # start publishing synthetic telemetry
```

Then try the slice. Dev users are `admin`, `operator`, `supervisor`, `approver`, `auditor` and `viewer`; each password is the user name followed by `-dev`. All but `approver` and `viewer` hold `marking:internal`, the clearance for data marked `internal`; `admin` and `auditor` also hold `marking:pii`, for personal data ([ADR 0010](docs/architecture/adr/0010-markings-on-reads.md)). A stack created before these markings needs `make dev-markings` once.

```bash
API=http://localhost:8000
OPERATOR=$(make -s token AS=operator)
auth() { echo "Authorization: Bearer $1"; }

# An object, with its position and properties
curl -s -H "$(auth $OPERATOR)" $API/v1/objects/CommercialDrone/DRN-0003

# Its telemetry, straight from TimescaleDB (the simulator degrades this drone's actuators)
curl -s -H "$(auth $OPERATOR)" "$API/v1/objects/CommercialDrone/DRN-0003/timeseries/actuatorHealth?limit=5"

# actuatorHealth is marked `internal`. The viewer is not cleared for it, so it does not exist for them (404)
curl -s -H "$(auth $(make -s token AS=viewer))" "$API/v1/objects/CommercialDrone/DRN-0003/timeseries/actuatorHealth?limit=5"

# Follow a link, in either direction
curl -s -H "$(auth $OPERATOR)" $API/v1/objects/CommercialDrone/DRN-0001/links/inspects
curl -s -H "$(auth $OPERATOR)" $API/v1/objects/Substation/SS-HYD-07/links/inspectedBy

# A governed action: validated, policy-checked, applied, queued for write-back, audited
curl -s -X POST -H "$(auth $OPERATOR)" -H 'Content-Type: application/json' \
  -d '{"parameters": {"droneId": "DRN-0003", "reason": "actuator health trending down"}}' \
  $API/v1/actions/groundDrone/apply

# The same request as a viewer is denied by policy, and the denial is audited too
curl -s -X POST -H "$(auth $(make -s token AS=viewer))" -H 'Content-Type: application/json' \
  -d '{"parameters": {"droneId": "DRN-0002", "reason": "just testing"}}' \
  $API/v1/actions/groundDrone/apply

# Returning the drone to service needs a second person
EXEC=$(curl -s -X POST -H "$(auth $OPERATOR)" -H 'Content-Type: application/json' \
  -d '{"parameters": {"droneId": "DRN-0003"}}' $API/v1/actions/returnDroneToService/apply \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
curl -s -X POST -H "$(auth $(make -s token AS=approver))" $API/v1/action-executions/$EXEC/approve

# The audit chain, and proof it has not been altered
AUDITOR=$(make -s token AS=auditor)
curl -s -H "$(auth $AUDITOR)" "$API/v1/audit?limit=5"
curl -s -H "$(auth $AUDITOR)" $API/v1/audit/verify
```

After an action, `make outbox` shows its write-back go from `pending` to `delivered`. By default the executor's connectors only record the write-back in its log (`docker logs s2-action-executor`); [the executor's README](services/action-executor/README.md) shows how to point one at a real system. A stack created before Phase 2 needs `make executor-role` once, after `make up`.

The lakehouse: `make lakehouse-demo` writes the demo asset register to an Iceberg table and syncs it into the drones (serial numbers and firmware appear); [its README](services/pipeline-orchestrator/README.md) walks through a change on a branch, previewed, promoted and synced. `make pipelines-ui` starts Dagster at <http://localhost:3000>.

The Workshop UI is at <http://localhost:5173>: sign in as `operator` to browse the fleet, watch DRN-0003 appear in **Triage → Degrading actuators** as its actuators degrade (run `make sim`), and ground it from there; as `approver` to decide the return to service. See [its README](apps/workshop-ui/README.md).

Interactive API documentation: <http://localhost:8000/docs>. Keycloak console: <http://localhost:8080> (`admin` / `admin_dev`).

`make help` lists every target. `make down` stops the stack; `make nuke` also deletes its data.

## Repository layout

```
services/
  ontology-engine/        FastAPI: registry, objects, actions, audit; Alembic migrations
  ingestion-connectors/   mqtt-bridge (MQTT -> Kafka, contract v1), timeseries-sink (Kafka -> TimescaleDB)
  action-executor/        outbox relay; http, log, Maximo and SAP PM connectors
  pipeline-orchestrator/  Iceberg datasets, branches, sync into objects, Dagster
  agent-runtime/          governed agent on local Ollama: proposes from triage (Phase 4)
  ai-simulation/          stub: model bindings, what-if simulation            (Phase 4)
packages/
  s2-common/              settings, OIDC token verification, OPA client, logging
  s2-codegen/             typed Python and TypeScript clients, generated from ontology packs
apps/
  workshop-ui/            the Workshop: explorer, triage, map, approvals, audit, traceability
ontologies/               ontology-as-code packs (YAML): core-fleet, energy-grid
contracts/
  telemetry/v1/           frozen telemetry contract: JSON Schema and conformance cases
policies/                 OPA policies and their tests
tools/
  telemetry-sim/          synthetic UAV / UGV telemetry publisher
deploy/
  docker-compose/         the local stack and its support files
  helm/s2/                Kubernetes chart (ontology engine)
docs/
  architecture/           spec, overview, decision records (adr/)
```

## Development

Python 3.13 with [uv](https://docs.astral.sh/uv/) (it installs the interpreter if you lack it); Node 22+ with pnpm for the UI.

```bash
make sync         # create .venv with every workspace package, editable
make lint         # ruff check + format check
make test         # unit tests; database and policy tests skip unless configured
make test-stack   # every test, using the running Compose stack as the backend
make policy-test  # Rego unit tests (needs the opa binary)
make ui           # Workshop UI dev server on http://localhost:5173
```

The integration tests use a real PostgreSQL and a real OPA; how to point them at one is described at the top of [services/ontology-engine/tests/conftest.py](services/ontology-engine/tests/conftest.py). To change the ontology schema, edit the models and add an Alembic revision (see [services/ontology-engine/README.md](services/ontology-engine/README.md)). To add object types or actions, edit or add a pack under [ontologies/](ontologies/README.md).

## Roadmap

```mermaid
flowchart LR
    p1["<b>Phase 1</b><br/>Foundation and ontology kernel"]:::done
    p2["<b>Phase 2</b><br/>Lineage, actions and write-back"]:::done
    p3["<b>Phase 3</b><br/>Workshop UI and spatial twin"]:::now
    p4["<b>Phase 4</b><br/>Predictive AI, simulation, governed agents"]:::now
    p1 --> p2 --> p3 --> p4

    classDef done fill:#475569,stroke:#1e293b,color:#ffffff
    classDef now fill:#15803d,stroke:#14532d,color:#ffffff
    classDef next fill:#2563eb,stroke:#1e3a8a,color:#ffffff
    classDef later fill:#94a3b8,stroke:#475569,color:#0f172a
```

- **Phase 1 (done):** monorepo, local stack, ontology registry, telemetry path, governed actions, audit chain.
- **Phase 2 (done but dbt):** the action executor delivers queued write-backs (built, with Maximo and SAP PM adapters); the lakehouse with dataset branching and lineage (built; dbt and incremental sync to come); access control on reads (built).
- **Phase 3 (in progress, paused for Phase 4):** the Workshop UI. Built: ontology explorer, objects with live series, triage queues from rules in packs, map, actions, approval queue, audit log, traceability views for builds and requirements, and flight-compliance views (an aircraft's record and what expires next; a flight's plan beside what was flown, with its permit, planned area and track on a map). Still to do: live updates instead of polling, timeline view across objects, the 3D view (CesiumJS).
- **Hardening, alongside the phases (done):** telemetry contract v1 frozen with a strict bridge, broker logins, ACLs and TLS, 4 telemetry partitions with two sinks, and `policy_context` for gate policies, with `follow` for linked objects two hops deep.
- **Phase 4 (in progress):** built: governed AI agents that propose from triage queues on a local model, and anchoring of the audit chain in a write-once bucket. Next: predictive models bound to object types, what-if simulation.

## Security notes for the local stack

The Compose stack is for development on one machine. It uses default passwords, plaintext Kafka, a public Keycloak client that allows the password grant, and a superuser connection to the telemetry database, and an executor database role that bypasses row-level security (by design: it serves every tenant) with a default password. None of that is acceptable beyond localhost. The MQTT broker is the one hardened piece: logins and a per-user topic ACL on every listener, TLS on 8883 for gateways, plain 1883 on localhost only, with a development CA and passwords that `make up` generates (`deploy/docker-compose/mosquitto/README.md`). Known gaps in the platform itself (markings not yet applied to write-back payloads or telemetry outside the API, no row-level security on telemetry, audit anchors kept in the stack's own object store rather than an independent one) are listed in the [overview](docs/architecture/overview.md#security-model-and-known-gaps).

## Licence

[Apache License 2.0](LICENSE).
