import { describe, expect, it } from "vitest";

import { activeRegistration, expiries, inspection, nextExpiry, openCriticalAnomalies, planVersusFlown, validity, validityLabel } from "./compliance";
import type { OntologyObject } from "./types";

const obj = (object_type: string, primary_key: string, properties: Record<string, unknown>): OntologyObject => ({
  object_type,
  primary_key,
  properties,
  version: 1,
  created_at: "2026-11-30T00:00:00Z",
  updated_at: "2026-11-30T00:00:00Z",
});

const TODAY = new Date("2026-11-30T15:00:00Z");

describe("validity", () => {
  it("counts the last day as valid, and flags the last 30", () => {
    expect(validity("2026-11-30", TODAY)).toEqual({ state: "expiring", daysLeft: 0 });
    expect(validity("2026-12-29", TODAY)).toEqual({ state: "expiring", daysLeft: 29 });
    expect(validity("2026-12-30", TODAY)).toEqual({ state: "valid", daysLeft: 30 });
    expect(validity("2026-11-29", TODAY)).toEqual({ state: "lapsed", daysLeft: -1 });
  });

  it("does not guess a missing or unreadable date", () => {
    expect(validity(undefined, TODAY).state).toBe("unknown");
    expect(validity("next spring", TODAY).state).toBe("unknown");
  });

  it("says it in words", () => {
    expect(validityLabel(validity("2026-11-30", TODAY))).toBe("expires today");
    expect(validityLabel(validity("2026-12-01", TODAY))).toBe("expires in 1 day");
    expect(validityLabel(validity("2027-03-31", TODAY))).toBe("valid in 121 days");
    expect(validityLabel(validity("2026-11-28", TODAY))).toBe("lapsed 2 days ago");
  });
});

describe("what expires next", () => {
  it("orders lapsed first, then soonest, and picks the first not lapsed", () => {
    const items = expiries(
      [
        { kind: "Insurance", objects: [obj("InsurancePolicy", "POL-OLD", { validUntil: "2026-03-31" }), obj("InsurancePolicy", "POL-NEW", { validUntil: "2027-03-31" })] },
        { kind: "Type certificate", objects: [obj("TypeCertificate", "TC-1", { validUntil: "2026-12-20" }), obj("TypeCertificate", "TC-X", {})] },
      ],
      TODAY,
    );
    expect(items.map((i) => i.key)).toEqual(["POL-OLD", "TC-1", "POL-NEW"]);
    expect(nextExpiry(items)?.key).toBe("TC-1");
  });
});

describe("the record the gate reads", () => {
  it("takes the one active registration, and none when two claim it", () => {
    const old = obj("AircraftRegistration", "REG-0", { status: "DEREGISTERED" });
    const reg = obj("AircraftRegistration", "REG-1", { status: "ACTIVE" });
    expect(activeRegistration([old, reg])?.primary_key).toBe("REG-1");
    expect(activeRegistration([reg, { ...reg, primary_key: "REG-2" }])).toBeUndefined();
  });

  it("finds the last inspection and when the next is due", () => {
    const records = [
      obj("MaintenanceRecord", "MX-1", { kind: "INSPECTION", doneOn: "2026-09-01" }),
      obj("MaintenanceRecord", "MX-2", { kind: "REPAIR", doneOn: "2026-11-20" }),
      obj("MaintenanceRecord", "MX-3", { kind: "INSPECTION", doneOn: "2026-10-15" }),
    ];
    expect(inspection(records, TODAY)).toEqual({ last: "2026-10-15", dueBy: "2027-01-13", validity: { state: "valid", daysLeft: 44 } });
    expect(inspection([records[1]], TODAY).validity.state).toBe("lapsed");
  });

  it("counts open anomalies on flight-critical subsystems only, a missing status as open", () => {
    const nav = obj("Subsystem", "SUB-NAV", { kind: "NAVIGATION" });
    const cam = obj("Subsystem", "SUB-CAM", { kind: "PAYLOAD" });
    const found = openCriticalAnomalies([
      { subsystem: nav, anomalies: [obj("Anomaly", "AN-1", { status: "RESOLVED" }), obj("Anomaly", "AN-2", { status: "CONFIRMED" }), obj("Anomaly", "AN-3", {})] },
      { subsystem: cam, anomalies: [obj("Anomaly", "AN-4", { status: "OPEN" })] },
    ]);
    expect(found.map((f) => f.anomaly.primary_key)).toEqual(["AN-2", "AN-3"]);
  });
});

describe("planned and flown", () => {
  const planned = { plannedStart: "2026-11-30T12:00:00Z", plannedEnd: "2026-11-30T13:00:00Z", plannedCeilingM: 25 };

  it("has nothing to judge before the flight", () => {
    expect(planVersusFlown(obj("Flight", "F", planned)).map((r) => r.within)).toEqual([null, null]);
  });

  it("marks what went outside", () => {
    const flown = { ...planned, takeoffAt: "2026-11-30T12:05:00Z", landedAt: "2026-11-30T12:09:00Z", maxAltitudeM: 30.1 };
    const [height, time] = planVersusFlown(obj("Flight", "F", flown));
    expect(height).toMatchObject({ planned: "up to 25 m", flown: "30.1 m at most", within: false });
    expect(time.within).toBe(true);
  });
});
