// The operations map's alerts: what a live drone is doing that its flight record does not
// allow.
//
// They are recorded, not worked out here. S1.a's flight monitor checks every live drone
// against its flight, that flight's plan and its permit, and records what it finds as
// FlightAlert objects (S1.a's flight-compliance pack); the map reads the open ones from the
// triage queues over FlightAlert. The one check left in the browser is "not reporting",
// which needs nothing but the fix. None of this decides or sends anything: the record, the
// gate and the closer stay the authority.

import type { Feature } from "./geo";
import type { GeoJsonGeometry, OntologyObject } from "./types";

export type Severity = "breach" | "warning";

/** The object type whose alerts are recorded, and the type they are raised for. */
export const ALERT_TYPE = "FlightAlert";
export const ALERT_SUBJECT_TYPE = "CommercialDrone";

/** The lease the monitor holds while it runs (flight-compliance 0.9.0). A triage queue over
 * it lists the lease once it has lapsed: then no monitor is running, and none of the checks
 * above are being made. */
export const MONITOR_LEASE_TYPE = "MonitorLease";

export type MonitorStopped = {
  /** The monitor that held the lease last, and when it last renewed it. */
  holder: string;
  lastRan?: string;
};

export type Alert = {
  objectType: string;
  key: string;
  title: string;
  severity: Severity;
  code: string;
  message: string;
  /** The flight the alert is about, when there is one. */
  flight?: string;
  /** Set for a recorded alert: its FlightAlert key, since when, and whether acknowledged. */
  id?: string;
  since?: string;
  acknowledged?: boolean;
};

/** A map feature that carries an alert: drawn with a ring in the alert's colour. */
export type AlertFeature = Feature & { properties: Feature["properties"] & { alert: Severity } };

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

// --------------------------------------------------------------------------- alerts

export const ALERT_COLORS = { breach: "#dc2626", warning: "#d97706" } as const;

const severityOf = (value: unknown): Severity => (value === "WARNING" ? "warning" : "breach");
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

/** A recorded FlightAlert as the map lists it, titled by its drone's title where known. */
export function recordedAlert(alert: OntologyObject, titles: Map<string, string> = new Map()): Alert {
  const p = alert.properties;
  const drone = String(p.droneId ?? "");
  return {
    objectType: ALERT_SUBJECT_TYPE,
    key: drone,
    title: titles.get(drone) ?? drone,
    severity: severityOf(p.severity),
    code: String(p.code ?? ""),
    message: String(p.message ?? ""),
    flight: typeof p.flightId === "string" ? p.flightId : undefined,
    id: alert.primary_key,
    since: typeof p.firstAt === "string" ? p.firstAt : undefined,
    acknowledged: p.acknowledged === true,
  };
}

/** The monitor's lease, if a queue lists it as lapsed: recording stopped. */
export function monitorStopped(leases: OntologyObject[]): MonitorStopped | null {
  const lease = leases[0];
  if (!lease) return null;
  const p = lease.properties;
  return {
    holder: String(p.holder ?? lease.primary_key),
    lastRan: typeof p.renewedAt === "string" ? p.renewedAt : undefined,
  };
}

/** Recorded alerts, and the browser's own where nothing recorded says the same. */
export function mergeAlerts(recorded: Alert[], own: Alert[]): Alert[] {
  const said = new Set(recorded.map((a) => `${a.objectType}/${a.key}/${a.code}`));
  return [...recorded, ...own.filter((a) => !said.has(`${a.objectType}/${a.key}/${a.code}`))];
}

/** Open recorded alerts as points where each was first seen, for the map. */
export function alertFeatures(alerts: OntologyObject[]): AlertFeature[] {
  return alerts.flatMap((a) => {
    const where = a.properties.where;
    if (!isShape(where) || where.type !== "Point") return [];
    const severity = severityOf(a.properties.severity);
    return [
      {
        type: "Feature" as const,
        geometry: where,
        properties: {
          objectType: ALERT_TYPE,
          key: a.primary_key,
          title: String(a.properties.message ?? a.primary_key),
          color: ALERT_COLORS[severity],
          status: String(a.properties.code ?? ""),
          alert: severity,
        },
      },
    ];
  });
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

// --------------------------------------------------------------------------- replay

/** A recorded alert over time: from when it was first seen to when it ended (null: still open). */
export type AlertSpan = {
  id: string;
  code: string;
  severity: Severity;
  message: string;
  from: number;
  to: number | null;
  where: GeoJsonGeometry | null;
  acknowledged: boolean;
};

/** The alerts that were open at some moment of [start, end], oldest first. */
export function alertSpans(alerts: OntologyObject[], start: number, end: number): AlertSpan[] {
  return alerts
    .map((a) => {
      const p = a.properties;
      const closed = p.status === "CLOSED" ? Date.parse(String(p.lastAt)) : Number.NaN;
      return {
        id: a.primary_key,
        code: String(p.code ?? ""),
        severity: severityOf(p.severity),
        message: String(p.message ?? ""),
        from: Date.parse(String(p.firstAt)),
        to: Number.isNaN(closed) ? null : closed,
        where: isShape(p.where) ? p.where : null,
        acknowledged: p.acknowledged === true,
      };
    })
    .filter((s) => !Number.isNaN(s.from) && s.from <= end && (s.to === null || s.to >= start))
    .sort((a, b) => a.from - b.from);
}

/** Whether an alert was open at t. */
export function openAt(span: AlertSpan, t: number): boolean {
  return span.from <= t && (span.to === null || t <= span.to);
}
