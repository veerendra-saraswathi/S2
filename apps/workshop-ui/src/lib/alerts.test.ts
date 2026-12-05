import { describe, expect, it } from "vitest";

import { DRN3 } from "../test/fixtures";
import { contains, flightAlerts, reportingAlerts, sortAlerts, worstByObject, type FlightContext } from "./alerts";
import type { Feature } from "./geo";
import type { OntologyObject } from "./types";

const NOW = new Date(2026, 11, 5, 15, 0);
const at = (h: number, m = 0) => new Date(2026, 11, 5, h, m).toISOString();
// A 0.01° square around (78.35, 17.44).
const SQUARE = {
  type: "Polygon",
  coordinates: [
    [
      [78.345, 17.435],
      [78.355, 17.435],
      [78.355, 17.445],
      [78.345, 17.445],
      [78.345, 17.435],
    ],
  ],
};
const INSIDE: [number, number] = [78.35, 17.44];
const OUTSIDE: [number, number] = [78.36, 17.44];

function drone(point: [number, number] = INSIDE, extra: Partial<Feature["properties"]> = {}): Feature {
  return {
    type: "Feature",
    geometry: { type: "Point", coordinates: point },
    properties: { objectType: "CommercialDrone", key: "DRN-1", title: "Garuda-1", color: "#000", status: "READY", live: true, stale: false, ageS: 1, speedMps: 8, ...extra },
  };
}

function flight(props: Record<string, unknown> = {}, key = "FLT-1"): OntologyObject {
  return {
    ...DRN3,
    object_type: "Flight",
    primary_key: key,
    properties: { status: "AUTHORISED", plannedStart: at(14), plannedEnd: at(16), plannedCeilingM: 120, plannedArea: SQUARE, ...props },
  };
}

function permit(props: Record<string, unknown> = {}): OntologyObject {
  return {
    ...DRN3,
    object_type: "FlightAuthorisation",
    primary_key: "AUTH-1",
    properties: { status: "GRANTED", windowStart: at(13), windowEnd: at(17), ceilingM: 100, area: SQUARE, ...props },
  };
}

const ctx = (over: Partial<FlightContext> = {}): FlightContext => ({ heightM: 50, flights: [flight()], permits: { "FLT-1": permit() }, ...over });
const codes = (f: Feature, c: FlightContext) => flightAlerts(f, c, NOW).map((a) => a.code);

describe("point in polygon", () => {
  it("knows inside from outside, and holes", () => {
    expect(contains(SQUARE, INSIDE)).toBe(true);
    expect(contains(SQUARE, OUTSIDE)).toBe(false);
    const holed = { type: "Polygon", coordinates: [...SQUARE.coordinates, [[78.349, 17.439], [78.351, 17.439], [78.351, 17.441], [78.349, 17.441], [78.349, 17.439]]] };
    expect(contains(holed, INSIDE)).toBe(false);
    expect(contains({ type: "MultiPolygon", coordinates: [SQUARE.coordinates] }, INSIDE)).toBe(true);
    expect(contains({ type: "LineString", coordinates: [] }, INSIDE)).toBeNull();
  });
});

describe("flight alerts", () => {
  it("raises nothing for a drone flying its authorised flight inside its plan and permit", () => {
    expect(codes(drone(), ctx())).toEqual([]);
  });

  it("raises nothing for a drone on the ground", () => {
    expect(codes(drone(), ctx({ heightM: 0.5, flights: [] }))).toEqual([]);
    // No height reading: speed decides.
    expect(codes(drone(INSIDE, { speedMps: 0 }), ctx({ heightM: null, flights: [] }))).toEqual([]);
    expect(codes(drone(INSIDE, { speedMps: 5 }), ctx({ heightM: null, flights: [] }))).toEqual(["NO_FLIGHT"]);
  });

  it("flags flying with no flight, and flying outside today's planned time", () => {
    expect(codes(drone(), ctx({ flights: [] }))).toEqual(["NO_FLIGHT"]);
    const [late] = flightAlerts(drone(), ctx({ flights: [flight({ plannedStart: at(9), plannedEnd: at(10) })] }), NOW);
    expect(late.code).toBe("OUTSIDE_TIME");
    expect(late.severity).toBe("breach");
    expect(late.flight).toBe("FLT-1");
    // A refused flight does not count as a plan.
    expect(codes(drone(), ctx({ flights: [flight({ status: "REFUSED" })] }))).toEqual(["NO_FLIGHT"]);
  });

  it("judges against the flight that started last when several cover now", () => {
    // An earlier, lower flight still covers now; the newer one, with a higher ceiling, is flown.
    const older = flight({ plannedStart: at(13), plannedCeilingM: 40 }, "FLT-OLD");
    const newer = flight({ plannedStart: at(14, 30) }, "FLT-NEW");
    const permits = { "FLT-OLD": permit(), "FLT-NEW": permit() };
    expect(codes(drone(), ctx({ flights: [older, newer], permits }))).toEqual([]);
    expect(codes(drone(), ctx({ flights: [newer, older], permits }))).toEqual([]);
    // A newer flight that has not started yet does not replace the one flying now.
    const later = flight({ plannedStart: at(15, 30) }, "FLT-LATER");
    const [alert] = flightAlerts(drone(), ctx({ flights: [older, later], permits }), NOW);
    expect([alert.code, alert.flight]).toEqual(["ABOVE_CEILING", "FLT-OLD"]);
  });

  it("flags a flight that is only planned", () => {
    expect(codes(drone(), ctx({ flights: [flight({ status: "PLANNED" })] }))).toEqual(["NOT_AUTHORISED"]);
  });

  it("warns outside the planned area but inside the permit", () => {
    const small = { type: "Polygon", coordinates: [[[78.349, 17.439], [78.3495, 17.439], [78.3495, 17.4395], [78.349, 17.4395], [78.349, 17.439]]] };
    const alerts = flightAlerts(drone(), ctx({ flights: [flight({ plannedArea: small })] }), NOW);
    expect(alerts.map((a) => [a.code, a.severity])).toEqual([["OUTSIDE_PLANNED_AREA", "warning"]]);
  });

  it("flags leaving the permit's area, window or grant", () => {
    expect(codes(drone(OUTSIDE), ctx())).toEqual(["OUTSIDE_PLANNED_AREA", "OUTSIDE_PERMIT_AREA"]);
    expect(codes(drone(), ctx({ permits: { "FLT-1": permit({ windowEnd: at(14, 30) }) } }))).toEqual(["OUTSIDE_PERMIT_WINDOW"]);
    expect(codes(drone(), ctx({ permits: { "FLT-1": permit({ status: "REVOKED" }) } }))).toEqual(["PERMIT_NOT_GRANTED"]);
  });

  it("flags height above the lower of the planned and permitted ceilings", () => {
    expect(codes(drone(), ctx({ heightM: 99 }))).toEqual([]);
    const [high] = flightAlerts(drone(), ctx({ heightM: 110 }), NOW);
    expect(high.code).toBe("ABOVE_CEILING");
    expect(high.message).toBe("110 m above take-off, ceiling 100 m");
    // Without a permit, the plan's ceiling applies.
    expect(codes(drone(), ctx({ heightM: 110, permits: {} }))).toEqual([]);
    expect(codes(drone(), ctx({ heightM: 130, permits: {} }))).toEqual(["ABOVE_CEILING"]);
  });

  it("judges only live, fresh fixes", () => {
    expect(codes(drone(INSIDE, { stale: true }), ctx({ flights: [] }))).toEqual([]);
    expect(codes(drone(INSIDE, { live: undefined }), ctx({ flights: [] }))).toEqual([]);
  });
});

describe("reporting and ordering", () => {
  it("warns when a live object stops reporting", () => {
    expect(reportingAlerts(drone(INSIDE, { stale: true, ageS: 42.4 }))).toMatchObject([{ code: "NOT_REPORTING", severity: "warning", message: "No position for 42 s" }]);
    expect(reportingAlerts(drone())).toEqual([]);
  });

  it("puts breaches first and keeps the worst per object", () => {
    const warn = reportingAlerts(drone(INSIDE, { stale: true, title: "A" }))[0];
    const breach = flightAlerts(drone(INSIDE, { title: "Z", key: "DRN-2" }), ctx({ flights: [] }), NOW)[0];
    expect(sortAlerts([warn, breach]).map((a) => a.code)).toEqual(["NO_FLIGHT", "NOT_REPORTING"]);
    const worst = worstByObject([warn, { ...breach, key: "DRN-1" }, warn]);
    expect(worst.get("CommercialDrone/DRN-1")).toBe("breach");
  });
});
