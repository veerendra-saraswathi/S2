// The flight-compliance record (S1.a's flight-compliance pack), read for display: what is
// valid, what expires next, and what the pre-flight gate will look at.
//
// This shows the record; it decides nothing. The gate (S1.a's policies/s2/compliance)
// decides, and its readings of the company rules are mirrored here only so the page can
// say what the gate will see. If they differ, the gate is right.

import type { GeoJsonGeometry, OntologyObject } from "./types";

/** One flight's geometry, as the flight page draws it (components/AreaMap). */
export type AreaLayer = { kind: "permit" | "planned" | "track"; label: string; geometry: GeoJsonGeometry };

export const AREA_COLORS = { permit: "#0f766e", planned: "#185FA5", track: "#dc2626" } as const;

/** A certificate or policy expiring within this many days is flagged. */
export const EXPIRING_DAYS = 30;

/** The gate's company readings of IN-MX-1 (policies/s2/compliance/authorise.rego). */
export const FLIGHT_CRITICAL_KINDS = new Set(["FLIGHT_CONTROLLER", "PROPULSION", "POWER", "NAVIGATION", "ACTUATOR", "COMMS", "AIRFRAME"]);
export const CLOSED_ANOMALY_STATUSES = new Set(["DISMISSED", "RESOLVED"]);
export const INSPECTION_INTERVAL_DAYS = 90;

const DAY_MS = 86_400_000;

export type Validity = { state: "valid" | "expiring" | "lapsed" | "unknown"; daysLeft: number | null };

/** Days from today (UTC) to a date, counting the date itself as still valid. */
function daysUntil(date: string, today: Date): number | null {
  const end = Date.parse(`${date}T00:00:00Z`);
  if (Number.isNaN(end)) return null;
  const start = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate());
  return Math.round((end - start) / DAY_MS);
}

/** Whether something valid until `validUntil` (YYYY-MM-DD, valid through that day) still holds. */
export function validity(validUntil: unknown, today: Date = new Date()): Validity {
  if (typeof validUntil !== "string") return { state: "unknown", daysLeft: null };
  const daysLeft = daysUntil(validUntil, today);
  if (daysLeft === null) return { state: "unknown", daysLeft: null };
  if (daysLeft < 0) return { state: "lapsed", daysLeft };
  return { state: daysLeft < EXPIRING_DAYS ? "expiring" : "valid", daysLeft };
}

export function validityLabel(v: Validity): string {
  if (v.state === "unknown") return "no expiry on record";
  if (v.state === "lapsed") return `lapsed ${-v.daysLeft!} day${v.daysLeft === -1 ? "" : "s"} ago`;
  if (v.daysLeft === 0) return "expires today";
  return `${v.state === "expiring" ? "expires" : "valid"} in ${v.daysLeft} day${v.daysLeft === 1 ? "" : "s"}`;
}

export const VALIDITY_TONE = { valid: "green", expiring: "amber", lapsed: "red", unknown: "stone" } as const;

export type Expiring = { kind: string; key: string; validUntil: string; validity: Validity };

/** Everything with an expiry, soonest first; lapsed items lead. */
export function expiries(groups: { kind: string; objects: OntologyObject[] }[], today: Date = new Date()): Expiring[] {
  return groups
    .flatMap(({ kind, objects }) =>
      objects
        .filter((o) => typeof o.properties.validUntil === "string")
        .map((o) => ({ kind, key: o.primary_key, validUntil: String(o.properties.validUntil), validity: validity(o.properties.validUntil, today) })),
    )
    .sort((a, b) => (a.validity.daysLeft ?? 0) - (b.validity.daysLeft ?? 0));
}

/** The first that has not lapsed: what expires next. */
export function nextExpiry(items: Expiring[]): Expiring | undefined {
  return items.find((i) => i.validity.state === "valid" || i.validity.state === "expiring");
}

/** The aircraft's active registration, or undefined when there is not exactly one. */
export function activeRegistration(registrations: OntologyObject[]): OntologyObject | undefined {
  const active = registrations.filter((r) => r.properties.status === "ACTIVE");
  return active.length === 1 ? active[0] : undefined;
}

export type Inspection = { last?: string; dueBy?: string; validity: Validity };

/** The last INSPECTION and when the next falls due, as the gate counts it. */
export function inspection(records: OntologyObject[], today: Date = new Date()): Inspection {
  const last = records
    .filter((r) => r.properties.kind === "INSPECTION" && typeof r.properties.doneOn === "string")
    .map((r) => String(r.properties.doneOn))
    .sort()
    .at(-1);
  if (!last) return { validity: { state: "lapsed", daysLeft: null } };
  const due = new Date(Date.parse(`${last}T00:00:00Z`) + INSPECTION_INTERVAL_DAYS * DAY_MS).toISOString().slice(0, 10);
  return { last, dueBy: due, validity: validity(due, today) };
}

export type OpenAnomaly = { subsystem: OntologyObject; anomaly: OntologyObject };

/** Anomalies the gate counts against flight: open, on a flight-critical subsystem. */
export function openCriticalAnomalies(subsystems: { subsystem: OntologyObject; anomalies: OntologyObject[] }[]): OpenAnomaly[] {
  return subsystems.flatMap(({ subsystem, anomalies }) =>
    FLIGHT_CRITICAL_KINDS.has(String(subsystem.properties.kind))
      ? anomalies.filter((a) => !CLOSED_ANOMALY_STATUSES.has(String(a.properties.status))).map((anomaly) => ({ subsystem, anomaly }))
      : [],
  );
}

export type Comparison = { label: string; planned: string; flown: string; within: boolean | null };

/** What was planned beside what was flown, line by line. `within` is null until flown. */
export function planVersusFlown(flight: OntologyObject): Comparison[] {
  const p = flight.properties;
  const flown = typeof p.takeoffAt === "string";
  const num = (v: unknown) => (typeof v === "number" ? v : null);
  const ceiling = num(p.plannedCeilingM);
  const peak = num(p.maxAltitudeM);
  const start = Date.parse(String(p.plannedStart));
  const end = Date.parse(String(p.plannedEnd));
  const takeoff = Date.parse(String(p.takeoffAt));
  const landed = Date.parse(String(p.landedAt));
  return [
    {
      label: "Height",
      planned: ceiling === null ? "no ceiling" : `up to ${ceiling} m`,
      flown: peak === null ? "—" : `${peak} m at most`,
      within: !flown || peak === null ? null : ceiling !== null && peak <= ceiling,
    },
    {
      label: "Time",
      planned: `${String(p.plannedStart ?? "?")} to ${String(p.plannedEnd ?? "?")}`,
      flown: flown ? `${String(p.takeoffAt)} to ${String(p.landedAt ?? "?")}` : "—",
      within: !flown ? null : start <= takeoff && landed <= end,
    },
  ];
}
