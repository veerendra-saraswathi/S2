// The operations map's alerts: what a live drone is doing that its flight record does not
// allow. Read against S1.a's flight-compliance pack (Flight, FlightAuthorisation) when it is
// loaded; without it, only "not reporting" applies.
//
// These are display checks, worked out in the browser from what the Workshop can read. They
// decide nothing and send nothing: the record, the gate and the closer stay the authority.

import type { Feature } from "./geo";
import type { GeoJsonGeometry, OntologyObject } from "./types";

export type Severity = "breach" | "warning";

export type AlertCode =
  | "NOT_REPORTING"
  | "NO_FLIGHT"
  | "OUTSIDE_TIME"
  | "NOT_AUTHORISED"
  | "OUTSIDE_PLANNED_AREA"
  | "PERMIT_NOT_GRANTED"
  | "OUTSIDE_PERMIT_WINDOW"
  | "OUTSIDE_PERMIT_AREA"
  | "ABOVE_CEILING";

export type Alert = {
  objectType: string;
  key: string;
  title: string;
  severity: Severity;
  code: AlertCode;
  message: string;
  /** The flight the alert is about, when there is one. */
  flight?: string;
};

/** Above this height (m above take-off) a drone counts as flying. */
export const AIRBORNE_ABOVE_M = 2;
/** Without a height reading, moving faster than this (m/s) counts as flying. */
export const AIRBORNE_FASTER_THAN_MPS = 1;

/** What the map read about one live object: its flights, their permits, its height. */
export type FlightContext = {
  /** Height above the take-off point, from the latest reading; null if none is recent. */
  heightM: number | null;
  flights: OntologyObject[];
  /** The permit each flight is authorised by, by flight key. */
  permits: Record<string, OntologyObject | undefined>;
};

// --------------------------------------------------------------------------- geometry

type Ring = number[][];

function inRing([x, y]: [number, number], ring: Ring): boolean {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function inPolygon(point: [number, number], rings: Ring[]): boolean {
  if (!rings.length || !inRing(point, rings[0])) return false;
  return !rings.slice(1).some((hole) => inRing(point, hole));
}

/** Whether a [lon, lat] lies inside a Polygon or MultiPolygon. Null for other geometries. */
export function contains(geometry: GeoJsonGeometry, point: [number, number]): boolean | null {
  if (geometry.type === "Polygon") return inPolygon(point, geometry.coordinates as Ring[]);
  if (geometry.type === "MultiPolygon") return (geometry.coordinates as Ring[][]).some((rings) => inPolygon(point, rings));
  return null;
}

// --------------------------------------------------------------------------- rules

function within(start: unknown, end: unknown, now: number): boolean | null {
  const from = Date.parse(String(start));
  const until = Date.parse(String(end));
  if (Number.isNaN(from) || Number.isNaN(until)) return null;
  return from <= now && now <= until;
}

function sameDay(iso: unknown, now: Date): boolean {
  const t = new Date(String(iso));
  return !Number.isNaN(t.getTime()) && t.toDateString() === now.toDateString();
}

/** The flight with the latest planned start; the first on record among equals. */
export function latestStarted(flights: OntologyObject[]): OntologyObject {
  const start = (f: OntologyObject) => Date.parse(String(f.properties.plannedStart));
  return flights.reduce((best, f) => (start(f) > start(best) ? f : best));
}

function clock(iso: unknown): string {
  const t = new Date(String(iso));
  return Number.isNaN(t.getTime()) ? "?" : t.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const isShape = (v: unknown): v is GeoJsonGeometry => typeof v === "object" && v !== null && "type" in v && "coordinates" in v;

/** A live object that has stopped reporting. Needs nothing but the fix. */
export function reportingAlerts(feature: Feature): Alert[] {
  const p = feature.properties;
  if (!p.live || !p.stale) return [];
  return [
    {
      objectType: p.objectType,
      key: p.key,
      title: p.title,
      severity: "warning",
      code: "NOT_REPORTING",
      message: `No position for ${Math.round(p.ageS ?? 0)} s`,
    },
  ];
}

/** A flying object against the flight it should be on, that flight's plan and its permit. */
export function flightAlerts(feature: Feature, context: FlightContext, now: Date = new Date()): Alert[] {
  const p = feature.properties;
  if (!p.live || p.stale || feature.geometry.type !== "Point") return [];
  const flying =
    context.heightM !== null ? context.heightM > AIRBORNE_ABOVE_M : (p.speedMps ?? 0) > AIRBORNE_FASTER_THAN_MPS;
  if (!flying) return [];

  const at = now.getTime();
  const point = feature.geometry.coordinates as [number, number];
  const alerts: Alert[] = [];
  const raise = (severity: Severity, code: AlertCode, message: string, flight?: string) =>
    alerts.push({ objectType: p.objectType, key: p.key, title: p.title, severity, code, message, flight });

  const live = context.flights.filter(
    (f) => f.properties.status !== "REFUSED" && within(f.properties.plannedStart, f.properties.plannedEnd, at) === true,
  );
  if (live.length === 0) {
    const todays = context.flights.filter((f) => f.properties.status !== "REFUSED" && sameDay(f.properties.plannedStart, now));
    if (todays.length) {
      const f = todays[0];
      raise(
        "breach",
        "OUTSIDE_TIME",
        `Flying outside its planned time: ${f.primary_key} is planned ${clock(f.properties.plannedStart)}–${clock(f.properties.plannedEnd)}`,
        f.primary_key,
      );
    } else {
      raise("breach", "NO_FLIGHT", "Flying with no flight planned for now");
    }
    return alerts;
  }

  // Judge against the flight planned for now. When the record holds more than one, the one
  // that started last: a newer plan for the same time replaces the earlier ones.
  const flight = latestStarted(live);
  const f = flight.properties;
  const id = flight.primary_key;
  if (f.status === "PLANNED") raise("breach", "NOT_AUTHORISED", `${id} is planned but not authorised`, id);

  if (isShape(f.plannedArea) && contains(f.plannedArea, point) === false) {
    raise("warning", "OUTSIDE_PLANNED_AREA", `Outside the planned area of ${id}`, id);
  }

  const permit = context.permits[id];
  const ceilings: number[] = [];
  const planned = num(f.plannedCeilingM);
  if (planned !== null) ceilings.push(planned);
  if (permit) {
    const a = permit.properties;
    const pid = permit.primary_key;
    if (a.status !== "GRANTED") raise("breach", "PERMIT_NOT_GRANTED", `Permit ${pid} is ${String(a.status ?? "not granted")}`, id);
    if (within(a.windowStart, a.windowEnd, at) === false) {
      raise("breach", "OUTSIDE_PERMIT_WINDOW", `Outside the window of permit ${pid} (${clock(a.windowStart)}–${clock(a.windowEnd)})`, id);
    }
    if (isShape(a.area) && contains(a.area, point) === false) raise("breach", "OUTSIDE_PERMIT_AREA", `Outside the area of permit ${pid}`, id);
    const granted = num(a.ceilingM);
    if (granted !== null) ceilings.push(granted);
  }
  if (context.heightM !== null && ceilings.length) {
    const ceiling = Math.min(...ceilings);
    if (context.heightM > ceiling) {
      raise("breach", "ABOVE_CEILING", `${Math.round(context.heightM)} m above take-off, ceiling ${ceiling} m`, id);
    }
  }
  return alerts;
}

/** Breaches first, then warnings; within each, by title. */
export function sortAlerts(alerts: Alert[]): Alert[] {
  const rank = { breach: 0, warning: 1 } as const;
  return [...alerts].sort((a, b) => rank[a.severity] - rank[b.severity] || a.title.localeCompare(b.title));
}

/** The worst severity per object, keyed "type/key", for the map's rings. */
export function worstByObject(alerts: Alert[]): Map<string, Severity> {
  const worst = new Map<string, Severity>();
  for (const a of alerts) {
    const id = `${a.objectType}/${a.key}`;
    if (a.severity === "breach" || !worst.has(id)) worst.set(id, a.severity);
  }
  return worst;
}
