# 0017. Flight alerts: judged once, by a monitor outside the engine, and recorded as objects

Status: accepted (December 2026). Operations map, alert service A1–A5; one monitor at a time, A7; seeing that none runs, A8.

## Context

The operations map (M3) judged each live drone in the browser. `lib/alerts.ts` compared its position and height with its flight and permit: no flight planned, outside the planned time or area, permit not granted or out of its window or area, above the ceiling, not reporting. It worked for one person looking at one map, but:

- **Nothing was recorded.** Each open map worked the alerts out again, and an alert lasted as long as the tab did. No one could say when a breach began or ended, who saw it, or whether it was dealt with.
- **No one else could use them.** The triage queues, the flight closer and the evidence bundle could not cite an alert that existed only in a browser.
- **The rules were in the wrong place.** Flights, permits and their rules belong to S1.a's `flight-compliance` pack, not to S2's Workshop.

ADR 0014's triage rules can't express these checks. They test one object's properties and latest readings, with no geometry and no conditions across links, and they keep no history.

## Decision

**S1.a's flight monitor applies the rules, once, for the whole fleet** (`tools/flight-monitor` in S1.a). Every 5 s it reads each drone's newest position and height above take-off, then each live drone's flights for today and their permits. It judges them with the same rules the map used. It is a client of S2's public API, like the flight closer (C5 in S1.a's `docs/compliance-record.md`).

**Its findings are objects, written through governed actions.** `flight-compliance` 0.8.0 adds `FlightAlert`, linked to its drone (`raisedFor`) and, when there is one, to its flight (`alertOn`):

- The monitor opens an alert with `openFlightAlert`, or `openDroneAlert` for NO_FLIGHT, which has no flight to name. It closes one with `closeFlightAlert`, recording the last time the condition held and its worst value.
- An alert opens after two failing checks in a row and closes after three clear ones, so a single noisy reading neither opens nor closes one.
- `policies/s2/compliance/monitor.rego` lets only the `flight-monitor` role run those three actions. Only the monitor's service account, `s1a-monitor`, holds that role. It also checks that each code has its one severity, that an alert is opened only once, and that only an open alert closes.
- A person can't open or close an alert. An operator acknowledges one (`acknowledgeFlightAlert`) from the triage queues `openFlightBreaches` and `openFlightWarnings`.
- On start, the monitor takes up the alerts S2 still holds open, so a restart doesn't open them twice or leave them open for ever.
- **One monitor at a time** (pack 0.9.0, A7). A monitor must hold the tenant's `MonitorLease` to open or close an alert. The three actions name their monitor, and their `policy_context` gives `monitor.rego` the lease, so any other monitor is refused. The holder renews the lease every 20 s for 60 s at a time (`holdMonitorLease`). Another monitor reads the lease and stands by without asking until the lease lapses, or until the holder hands it over on stopping. Then it takes the lease and the open alerts.

**S2 gains one generic read.** `GET /v1/timeseries/{type}/{property}/latest` returns, for every object of a type, its newest reading within `within_s` seconds, in one query. The property's markings decide who may read it. Nothing in S2's engine knows about flights or permits.

**The map and replay show what was recorded.** The map lists open `FlightAlert`s, rings each drone by its worst one, and marks where each began. Replay lights the alerts that were open at its moment. The browser no longer applies the flight rules. It keeps only its own not-reporting check for drones no recorded alert covers.

**The record uses them.** The flight closer names the alerts recorded on a flight while it flew in the `Occurrence` it records. The evidence bundle carries the flight's alerts and the audit entries that opened and closed them.

**Display and record only.** The monitor reads telemetry and writes alerts. Nothing is sent to any vehicle.

## Consequences

- **Alerts are part of the record:** audited, kept, and on the hash chain like any action. "When did DRN-0002 go above its ceiling, and who acknowledged it?" now has an answer, and the bundle for that flight shows it.
- **An alert is advisory.** Unlike a flight's close, S2 doesn't check an alert against its own telemetry. The close still judges the flight on S2's telemetry. If the monitor saw a breach that the close doesn't find, the closer prints the disagreement for a person to look at.
- **Latency:** checks every 5 s and two failing checks to open, so an alert is recorded about 10 s after a breach begins. It is never sooner than that, by design.
- **One monitor per tenant, enforced by S2's policy.** A second monitor is a standby, and takes over within a minute of the first one stopping. The lease's times are the monitors' clocks, so its decisions re-run from their kept inputs. Hosts whose clocks disagree by more than about 40 s could overlap. Renewals add about 4,300 audit entries a day.
- **If no monitor runs, no alerts are recorded, and that is shown.** The triage queue `flightMonitorStopped` (pack 0.10.0, A8) lists the lease once it is past its expiry, judged by S2's clock. The map shows "Monitor stopped" over its alerts while it does. The map's own not-reporting check still shows silent drones.
- **Cost:** each check is one fleet-wide latest read per series, plus each live drone's flights and permits. That's fine for tens of drones. For thousands, the rules belong on the telemetry stream (ADR 0014's note), writing the same `FlightAlert` objects, so the map, the closer and the bundle would not change.
- **Clocks:** alerts carry the monitor's clock, and flights the telemetry's. On one host they agree. Elsewhere, the closer allows two checks (10 s) either side when it matches alerts to a flight.

## Alternatives considered

- **Keep the rules in the browser.** No record, no history, nothing for the closer or the bundle. This is what we had.
- **ADR 0014 triage rules.** They can't test a point against a permit's area or follow a flight to its permit, and they keep no history.
- **A unique open alert per drone, code and flight**, instead of a lease. The policy would have to see every alert on the drone, but `policy_context` follows at most 100 of a drone's links, so the check would stop seeing duplicates as a drone's history grows. It would also leave two monitors doing the same work.
- **Rules inside S2's engine.** That would make S2 depend on one pack's meaning. The monitor runs as a client, under its own identity and policy, the same way the flight closer does.
