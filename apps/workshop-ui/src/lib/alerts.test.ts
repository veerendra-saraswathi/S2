import { describe, expect, it } from "vitest";

import { DRN3 } from "../test/fixtures";
import {
  alertFeatures,
  alertSpans,
  contains,
  mergeAlerts,
  monitorStopped,
  openAt,
  recordedAlert,
  reportingAlerts,
  sortAlerts,
  worstByObject,
} from "./alerts";
import type { Feature } from "./geo";
import type { OntologyObject } from "./types";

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

function drone(extra: Partial<Feature["properties"]> = {}): Feature {
  return {
    type: "Feature",
    geometry: { type: "Point", coordinates: INSIDE },
    properties: { objectType: "CommercialDrone", key: "DRN-1", title: "Garuda-1", color: "#000", status: "READY", live: true, stale: false, ageS: 1, speedMps: 8, ...extra },
  };
}

function alert(key: string, props: Record<string, unknown> = {}): OntologyObject {
  return {
    ...DRN3,
    object_type: "FlightAlert",
    primary_key: key,
    properties: {
      alertId: key,
      droneId: "DRN-1",
      flightId: "FLT-1",
      code: "ABOVE_CEILING",
      severity: "BREACH",
      status: "OPEN",
      message: "95 m above take-off, ceiling 90 m",
      firstAt: "2026-12-05T10:00:00Z",
      where: { type: "Point", coordinates: INSIDE },
      ...props,
    },
  };
}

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

describe("recorded alerts", () => {
  it("lists a FlightAlert against its drone, by the drone's title", () => {
    const a = recordedAlert(alert("ALT-1", { acknowledged: true }), new Map([["DRN-1", "Garuda-1"]]));
    expect(a).toMatchObject({
      objectType: "CommercialDrone",
      key: "DRN-1",
      title: "Garuda-1",
      severity: "breach",
      code: "ABOVE_CEILING",
      flight: "FLT-1",
      id: "ALT-1",
      since: "2026-12-05T10:00:00Z",
      acknowledged: true,
    });
    const noFlight = recordedAlert(alert("ALT-2", { code: "NO_FLIGHT", flightId: null, severity: "WARNING" }));
    expect([noFlight.title, noFlight.flight, noFlight.severity]).toEqual(["DRN-1", undefined, "warning"]);
  });

  it("draws each open alert where it began, ringed in its colour", () => {
    const [f] = alertFeatures([alert("ALT-1"), alert("ALT-2", { where: null })]);
    expect(f.geometry).toEqual({ type: "Point", coordinates: INSIDE });
    expect(f.properties).toMatchObject({ objectType: "FlightAlert", key: "ALT-1", alert: "breach", status: "ABOVE_CEILING" });
    expect(alertFeatures([alert("ALT-3", { where: SQUARE })])).toEqual([]);
  });

  it("keeps the browser's own not-reporting only where nothing recorded says it", () => {
    const own = reportingAlerts(drone({ stale: true, ageS: 30 }));
    const recorded = recordedAlert(alert("ALT-1", { code: "NOT_REPORTING", severity: "WARNING" }));
    expect(mergeAlerts([recorded], own)).toEqual([recorded]);
    expect(mergeAlerts([], own)).toEqual(own);
  });
});

describe("reporting and ordering", () => {
  it("warns when a live object stops reporting", () => {
    expect(reportingAlerts(drone({ stale: true, ageS: 42.4 }))).toMatchObject([{ code: "NOT_REPORTING", severity: "warning", message: "No position for 42 s" }]);
    expect(reportingAlerts(drone())).toEqual([]);
    expect(reportingAlerts(drone({ live: undefined, stale: true }))).toEqual([]);
  });

  it("puts breaches first and keeps the worst per object", () => {
    const warn = reportingAlerts(drone({ stale: true, title: "A" }))[0];
    const breach = recordedAlert(alert("ALT-1"), new Map([["DRN-1", "Z"]]));
    expect(sortAlerts([warn, breach]).map((a) => a.code)).toEqual(["ABOVE_CEILING", "NOT_REPORTING"]);
    const worst = worstByObject([warn, breach, warn]);
    expect(worst.get("CommercialDrone/DRN-1")).toBe("breach");
  });
});

describe("alerts in a replay", () => {
  const t = (hh: number, mm = 0) => Date.parse(`2026-12-05T${String(hh).padStart(2, "0")}:${String(mm).padStart(2, "0")}:00Z`);
  const closed = alert("ALT-C", { status: "CLOSED", firstAt: "2026-12-05T10:00:00Z", lastAt: "2026-12-05T10:05:00Z" });
  const open = alert("ALT-O", { firstAt: "2026-12-05T10:20:00Z", severity: "WARNING" });

  it("takes the alerts open at some moment of the window, oldest first", () => {
    expect(alertSpans([open, closed], t(9, 50), t(10, 30)).map((s) => s.id)).toEqual(["ALT-C", "ALT-O"]);
    expect(alertSpans([open, closed], t(10, 10), t(10, 15))).toEqual([]);
    expect(alertSpans([open, closed], t(11), t(12)).map((s) => s.id)).toEqual(["ALT-O"]); // still open
  });

  it("knows when each was open", () => {
    const [c, o] = alertSpans([closed, open], t(9), t(12));
    expect([openAt(c, t(10, 2)), openAt(c, t(10, 6)), openAt(c, t(9, 59))]).toEqual([true, false, false]);
    expect([openAt(o, t(10, 19)), openAt(o, t(11, 59))]).toEqual([false, true]);
    expect(o.severity).toBe("warning");
  });
});

describe("monitorStopped", () => {
  const lease = (properties: Record<string, unknown>): OntologyObject =>
    ({ object_type: "MonitorLease", primary_key: "flight-monitor", properties }) as OntologyObject;

  it("is null while no queue lists the lease", () => {
    expect(monitorStopped([])).toBeNull();
  });

  it("names the last holder and when it last ran", () => {
    expect(
      monitorStopped([lease({ holder: "host-123-ab12", renewedAt: "2026-12-07T12:25:25Z", expiresAt: "2026-12-07T12:25:25Z" })]),
    ).toEqual({ holder: "host-123-ab12", lastRan: "2026-12-07T12:25:25Z" });
  });
});
