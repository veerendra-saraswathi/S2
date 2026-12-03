# s2-codegen

Typed clients for the S2 ontology, generated from ontology packs.

A pack says what a `CommercialDrone`, a `Flight` or a `groundDrone` action is. Code
that talks to S2 (connectors, gateways, agents, the Workshop) should not have to restate
that by hand in URL strings and dictionaries. s2-codegen reads the same pack files the
ontology engine applies and writes one client module that knows every object type,
property, link, time series and action in them.

```bash
uv run s2-codegen python     --pack ontologies/core-fleet/pack.yaml -o fleet_client.py
uv run s2-codegen typescript --pack ontologies/core-fleet/pack.yaml -o fleet_client.ts
uv run s2-codegen python     --pack ... -o fleet_client.py --check   # exit 1 if stale
```

Give packs in dependency order: a pack's `requires` must come before it. Packs from
other repositories work the same way, for example S1.a's `drone-engineering` and
`flight-compliance` after `core-fleet`.

## The Python client

One module, standard library only, Python 3.10 or later. It can be copied into any
repository and run on a site with no package index.

```python
from fleet_client import Ontology, S2Error

onto = Ontology.connect("http://localhost:8000", token)
drone = onto.commercial_drone.get("DRN-001")  # CommercialDrone, typed fields
drone.status  # Literal["READY", "IN_MISSION", ...]
onto.commercial_drone.battery_voltage("DRN-001")  # Timeseries
onto.commercial_drone.assigned_to("DRN-001")  # list[InspectionMission]
onto.commercial_drone.patch("DRN-001", grounded_reason=None)  # None clears, omitted keeps

ex = onto.actions.propose_grounding(
    drone_id="DRN-001",
    reason="actuator health below 0.8",
    rationale="from the degrading-actuators queue",
    idempotency_key=trace_id,
)
ex.pending  # True: a second person decides
```

Names are snake_case in Python. The wire keeps the packs' camelCase. Action arguments
are keyword-only, and required parameters are required arguments.

## The TypeScript client

One module, no dependencies (it uses `fetch`). Names stay as the packs spell them, and
objects keep S2's wire shape.

```ts
const onto = createOntology(httpTransport({ baseUrl: "/api", token: () => auth.token }));
const d = await onto.objects.CommercialDrone.get("DRN-001");   // d.properties.status is a union
await onto.actions.proposeGrounding({ droneId: "DRN-001", reason: "..." }, { rationale, idempotencyKey });
```

The Workshop carries one, generated from S2's own packs:
`apps/workshop-ui/src/lib/ontology.gen.ts`. `make codegen` regenerates it, and the
tests fail while it is stale.

## What the clients hold S2 to

Both clients check every object S2 returns against the packs: the object type, every
property that is required and not marked, enum values, and (in Python) each value's
type. A mismatch raises `ContractError`, which means the packs and the running S2 have
drifted apart. Properties S2 adds later are ignored, because adding is always safe. A
marked property a reader is not cleared for is simply absent (`None`, or `undefined`
in TypeScript).

Refusals arrive as `S2Error` with the HTTP status. For a policy refusal (403),
`reasons` gives the policy's reasons.

## What it refuses

- A pack whose `requires` is not given before it, a link or action naming a type no
  given pack defines, or a type defined twice.
- Two things that would get the same generated name, for example properties `callSign`
  and `callSIGN`, or a reverse link called `get`. Rename one in its pack.

Each generated file records the generator's version and each pack's name, version and
SHA-256, so it is clear which packs a client came from.
