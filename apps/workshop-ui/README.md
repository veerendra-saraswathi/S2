# Workshop UI

The operator workspace for S2: browse the ontology, see the fleet on a map and its telemetry live, run governed actions, decide approvals, read the audit log. Design: [ADR 0013](../../docs/architecture/adr/0013-workshop-ui.md).

React, TypeScript, Vite, Tailwind CSS, React Router, `oidc-client-ts` (sign-in), MapLibre GL (map).

## Run it

With the Compose stack (`make up`) it runs as the `workshop-ui` container: open <http://localhost:5173> and sign in with a dev user (`operator`, `supervisor`, `approver`, `auditor`, `viewer`; password is the name followed by `-dev`).

For hot reload while working on it, stop the container and run the dev server instead (needs Node 22 and pnpm):

```bash
docker stop s2-workshop-ui
pnpm install          # from the repository root
make ui               # http://localhost:5173
make ui-test          # Vitest + Testing Library
pnpm --filter workshop-ui build
```

Both proxy `/api` to the ontology engine (`S2_API_URL`, default `http://localhost:8000`), so the browser sees one origin.

## What is where

| View | Path | Shows |
|---|---|---|
| Ontology | `/` | object types, with their markings, series, position and backing dataset |
| A type | `/types/:type` | its objects, paged |
| An object | `/objects/:type/:key` | properties (and the dataset column each came from), live series, links, the actions for its type, its history (auditors) |
| Triage | `/triage` | work queues from the packs' triage rules, by severity; why each object is there; the rule's actions inline. Urgent items are counted in the navigation |
| Map | `/map` | every object with a position, coloured by type; live drones as arrows by heading, faded after 15 s silent; permits, planned areas and tracks as layers, today's bold; the open flight alerts S1.a's monitor recorded (`FlightAlert`), each drone ringed by its worst and each alert's start marked; "Monitor stopped" while a triage queue over `MonitorLease` lists the monitor's lapsed lease; click to open. Display only: nothing is sent to any vehicle |
| 3D view | `/map/3d` | the same in CesiumJS: drones at their height above take-off with 5-minute trails, permits and flights as volumes up to their ceiling. No Ion token, no terrain |
| Replay | `/replay/:type/:key` | an object's positions over a window (`?start&end`, or a flight's), with the alerts open at each moment lit; linked from a flight's page and the map's live list |
| Mission planner | `/plan` | draw an area and route, set height, speed and window, choose a permit; checks the route against the plan and permit; exports a QGroundControl `.plan` and KML for the pilot's own ground station, or records a planned flight. Nothing is uploaded to a vehicle |
| Approvals | `/approvals` | the queue of actions awaiting a second person; approve or reject (not your own) |
| Audit | `/audit` | entries with provenance and redaction marked, and the chain's verification (auditors, admins) |
| A build's gate journey | `/builds/:key` | `BUILT` → `SIM_PASSED` → `BENCH_PASSED` → `CLEARED_FOR_FLIGHT`: each step's execution, who took it and why, and the run that earned it with its kind, verdict and note; a step whose run does not support it today flagged; a status moved back behind the gate's record flagged; the commit and artifact digest; every run of the build; refusals with the policy's reasons (auditors, admins). Linked from a `SoftwareBuild`'s page |
| A requirement's traceability | `/requirements/:key` | the builds that implement it with their gate status and the latest verifying run's verdict, and every verifying run with the build it tested. Linked from a `Requirement`'s page |

The two traceability views read the drone-engineering pack's types (`SoftwareBuild`, `TestRun`, `Requirement`). A build's steps come from `GET /v1/action-executions?param=buildId=<key>`, which returns only the executions naming it.

The UI shows what the API allows: a property you are not cleared for is absent, a marked series says "not available to you", and a refused action shows the policy's reasons.

## Configuration (build time)

| Variable | Default |
|---|---|
| `VITE_OIDC_AUTHORITY` | `http://localhost:8080/realms/s2` |
| `VITE_OIDC_CLIENT_ID` | `s2-workshop` |
| `VITE_MAP_TILES` | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` |
| `VITE_MAP_ATTRIBUTION` | `© OpenStreetMap contributors` |
