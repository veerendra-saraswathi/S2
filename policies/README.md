# Policies

Open Policy Agent policies, in Rego. Every governed action is decided here: who may request or approve it, and whether the state of the world allows it.

```
s2/actions/
  common.rego         baseline rules every action policy includes
  standard.rego       the default policy: baseline only        (policy_path s2/actions/standard)
  ground_drone.rego   baseline + rules for groundDrone         (policy_path s2/actions/ground_drone)
  actions_test.rego   unit tests
```

## Contract with the ontology engine

An action type's `policy_path` names a package. The engine posts the input below to it and executes the action only if the package's `allow` is `true` and its `deny` set is empty. An undefined result, a missing `allow`, or an unreachable OPA all mean no.

```json
{
  "stage": "request",
  "actor": {"id": "…", "type": "user", "roles": ["operator"], "tenant_id": "…"},
  "requested_by": "…",
  "action": {"api_name": "groundDrone", "version": 1, "requires_approval": false, "agent_access": "none"},
  "parameters": {"droneId": "DRN-0003", "reason": "…"},
  "target": {"object_type": "CommercialDrone", "primary_key": "DRN-0003", "properties": {"status": "READY"}},
  "context": {}
}
```

`stage` is `request` when the action is asked for and `approval` when a pending one is approved; at approval `actor` is the approver and `requested_by` the original requester. `target` is `null` when the action has no target object or the object does not exist.

`context` holds the objects an action type declares in `policy_context`, for a policy that needs more than the target: the evidence a step names, say. Each entry is `{object_type, key, links}`; `key` may reference parameters, and the policy sees `input.context.<name>` as `{object_type, primary_key, properties, links: {<link name>: [far primary keys]}}`, or `null` when the object does not exist. Links may be forward or reverse names, and at most 500 keys are shown per link. A pack is refused at registration if a context names an unknown type, an unknown link or an undeclared parameter. `context` is `{}` for an action that declares none.

```yaml
policy_context:
  run: {object_type: TestRun, key: "{{ params.testRunId }}", links: [testsBuild]}
```

When a policy needs the linked objects themselves, not only their keys, an entry may also declare `follow`: a map from a link name to the links to follow one hop further from each object found there. Two hops at most. The policy then sees `followed: {<link>: [{object_type, primary_key, properties, followed?}]}`, and `truncated`. `truncated` is true when more than 100 objects sat behind one link, or more than 500 in all, and the list was cut short; a policy should refuse then rather than judge from part of the record. A follow that names an unknown link, at either hop, is refused at registration. An entry without `follow` looks exactly as before.

An entry may also name, in `covered_by`, other entries whose geometry should contain its own. S2 computes it in PostGIS (`ST_CoveredBy`: every point inside, the boundary counting as inside), and the policy sees `covered_by: {<entry>: true | false | null}`. `null` means either object or its geometry is missing; a policy should treat it as not covered. A `covered_by` that names anything but another entry of the same `policy_context` is refused at registration.

```yaml
policy_context:
  track:  {object_type: FlightTrack, key: "{{ params.trackId }}", covered_by: [flight]}
  flight: {object_type: Flight, key: "{{ params.flightId }}"}
```

An entry may also ask, in `series`, for summaries of the object's time-series properties over windows, computed by S2 from its telemetry store. A policy can then judge on what the object reported, not on figures the caller supplies. Each window is `[start + start_offset_s, end + end_offset_s)`, where `start` and `end` are RFC 3339 times, usually from the parameters. The policy sees `series: {<label>: {property, start, end, count, min, max, first_at, last_at, above?}}`. `above` appears when the window sets a threshold: it gives the count of points strictly above it and the first and last. A summary is `null` when there is no telemetry store, or the window can't be rendered or parsed, has no zone, runs backwards, or is longer than a day. A policy should refuse on `null`. A `series` that names anything but a time series of the entry's type is refused at registration. S1.a's closing policy uses it to judge a flight on the drone's height as S2 holds it:

```yaml
policy_context:
  drone:
    object_type: CommercialDrone
    key: "{{ params.droneId }}"
    series:
      flown:  {property: relativeAltitude, start: "{{ params.takeoffAt }}", end: "{{ params.landedAt }}", end_offset_s: 1, above: 1.0}
      before: {property: relativeAltitude, start: "{{ params.takeoffAt }}", end: "{{ params.takeoffAt }}", start_offset_s: -120, above: 1.0}
```

An object's positions, as its telemetry reported them, are read with `GET /v1/objects/{type}/{key}/positions?start=&end=&limit=` (newest `limit` in the window, oldest first). It serves types that declare a geopoint property, and that property's markings decide who may read them.

```yaml
policy_context:
  drone:
    object_type: CommercialDrone
    key: "{{ params.droneId }}"
    follow:
      registrations: []            # the registrations, with their properties
      subsystems: [anomalies]      # each subsystem, and the anomalies attributed to it
```

Reasons in `deny` are returned to the caller and written to the audit log, so write them for a person.

The baseline (`common.rego`) requires the `operator` role to request and the `approver` role to approve, forbids approving your own request, lets AI agents only propose actions that are both approval-gated and marked `agent_access: propose`, and never lets an agent approve.

## Writing a policy for a new action

```rego
package s2.actions.dispatch_inspection

import rego.v1

import data.s2.actions.common

deny contains reason if some reason in common.deny

deny contains "the drone is not ready" if not input.target.properties.status == "READY"

deny contains "dispatching needs the dispatcher role" if not common.has_role("dispatcher")

default allow := false

allow if {
	common.well_formed
	count(deny) == 0
}
```

Then set `policy_path: s2/actions/dispatch_inspection` on the action in its pack, and add tests.

### Make missing input deny

A rule that reads a field the input does not have is undefined, and an undefined `deny` rule denies nothing. Three habits keep a policy closed:

- Compare with `not x == y`, never `x != y`. The second is silently false when `x` is absent.
- Do not negate `in` or a function call directly. `not "r" in input.actor.roles` and `not startswith(input.x, "a")` deny nothing when the field is missing, because Rego resolves the reference before applying `not`. Negate a helper rule instead, as `common.has_role` does.
- Keep `common.well_formed` in `allow`. It refuses any input that lacks a field the baseline reads, whatever the individual rules do.

`actions_test.rego` has a test for each of these, including an empty input. Add one for every new rule that negates.

## Testing

```bash
opa test policies -v     # or: make policy-test
```

The local stack's OPA serves this directory as a bundle, built by the one-shot `policy-bundle` service, whose revision is the SHA-256 of the Rego (`s2_common.policy_bundle`). It does not watch the files. After editing a policy, run `make policy-reload`: it rebuilds the bundle under its new revision, and restarts OPA on it. That way a decision is never made by policies other than the revision it reports.

Every decision's audit entry records that revision (`details.policy.revision`). The first time the engine meets a revision, it reads the modules OPA serves, checks they give the revision, and keeps them, append-only, in `ontology.policy_bundle`. Auditors read them at `GET /v1/audit/policy-bundles/{revision}`, so any decision can be re-run later on exactly the policies that made it ([audit-hash.md](../docs/architecture/audit-hash.md#the-policies-that-decided)). Only Rego is bundled: a data file (`.json`, `.yaml`) would change decisions without changing the revision, so the bundle build refuses one.
