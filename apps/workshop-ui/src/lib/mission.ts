// Mission planning: an area and a route drawn on the map, checked against a permit, and
// written out as files for the pilot's own ground control station (QGroundControl .plan,
// KML). Nothing here talks to a vehicle: the pilot reviews the file and loads it.

import { contains } from "./alerts";
import type { GeoJsonGeometry, OntologyObject } from "./types";

export type LonLat = [number, number];

export type MissionDraft = {
  /** The area the flight will stay in: a ring of corners, unclosed. */
  area: LonLat[];
  /** Waypoints in order; the first is where the drone takes off. */
  route: LonLat[];
  /** Flight height above the take-off point, metres. */
  heightM: number;
  /** Cruise speed, m/s. */
  speedMps: number;
};

// --------------------------------------------------------------------------- measures

const EARTH_M = 6_371_008.8;
const rad = (d: number) => (d * Math.PI) / 180;

/** Great-circle distance in metres. */
export function distanceM([lon1, lat1]: LonLat, [lon2, lat2]: LonLat): number {
  const a = Math.sin(rad(lat2 - lat1) / 2) ** 2 + Math.cos(rad(lat1)) * Math.cos(rad(lat2)) * Math.sin(rad(lon2 - lon1) / 2) ** 2;
  return 2 * EARTH_M * Math.asin(Math.sqrt(a));
}

export function routeLengthM(route: LonLat[]): number {
  return route.slice(1).reduce((sum, p, i) => sum + distanceM(route[i], p), 0);
}

/** Area in square metres (small polygons: equirectangular projection about the centre). */
export function areaM2(ring: LonLat[]): number {
  if (ring.length < 3) return 0;
  const lat0 = rad(ring.reduce((s, p) => s + p[1], 0) / ring.length);
  const xy = ring.map(([lon, lat]) => [rad(lon) * Math.cos(lat0) * EARTH_M, rad(lat) * EARTH_M]);
  let twice = 0;
  for (let i = 0; i < xy.length; i++) {
    const [x1, y1] = xy[i];
    const [x2, y2] = xy[(i + 1) % xy.length];
    twice += x1 * y2 - x2 * y1;
  }
  return Math.abs(twice) / 2;
}

/** The drawn area as a closed GeoJSON Polygon, or null with fewer than three corners. */
export function areaPolygon(area: LonLat[]): GeoJsonGeometry | null {
  if (area.length < 3) return null;
  return { type: "Polygon", coordinates: [[...area, area[0]]] };
}

// --------------------------------------------------------------------------- containment

function cross(o: LonLat, a: LonLat, b: LonLat): number {
  return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
}

/** Whether segments ab and cd properly cross (touching at an end does not count). */
export function segmentsCross(a: LonLat, b: LonLat, c: LonLat, d: LonLat): boolean {
  const d1 = cross(c, d, a);
  const d2 = cross(c, d, b);
  const d3 = cross(a, b, c);
  const d4 = cross(a, b, d);
  return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
}

function rings(geometry: GeoJsonGeometry): LonLat[][] {
  if (geometry.type === "Polygon") return geometry.coordinates as LonLat[][];
  if (geometry.type === "MultiPolygon") return (geometry.coordinates as LonLat[][][]).flat();
  return [];
}

/**
 * Whether a path (open, or closed when `closed`) lies inside a polygon: every point inside
 * and no edge crossing the polygon's boundary. Null if the outer geometry is not a polygon.
 */
export function pathInside(path: LonLat[], outer: GeoJsonGeometry, closed = false): boolean | null {
  const boundary = rings(outer);
  if (!boundary.length || !path.length) return boundary.length ? true : null;
  if (path.some((p) => contains(outer, p) === false)) return false;
  const edges = path.map((p, i) => [p, path[(i + 1) % path.length]] as [LonLat, LonLat]).slice(0, closed ? path.length : path.length - 1);
  for (const ring of boundary) {
    for (let i = 0; i + 1 < ring.length; i++) {
      if (edges.some(([a, b]) => segmentsCross(a, b, ring[i], ring[i + 1]))) return false;
    }
  }
  return true;
}

// --------------------------------------------------------------------------- checks

export type Check = { label: string; ok: boolean | null; detail: string };

/** The draft against a permit (when one is chosen) and the time it is planned for. */
export function checkDraft(draft: MissionDraft, permit: OntologyObject | null, window: { start: string; end: string } | null, now = new Date()): Check[] {
  const checks: Check[] = [];
  const hasArea = draft.area.length >= 3;
  const hasRoute = draft.route.length >= 2;
  checks.push({
    label: "Something to fly",
    ok: hasArea || hasRoute,
    detail: hasArea || hasRoute ? [hasArea && `an area of ${Math.round(areaM2(draft.area))} m²`, hasRoute && `a route of ${Math.round(routeLengthM(draft.route))} m`].filter(Boolean).join(" and ") : "draw an area (3+ corners) or a route (2+ waypoints)",
  });
  if (hasArea && hasRoute) {
    const inside = pathInside(draft.route, areaPolygon(draft.area)!);
    checks.push({ label: "Route inside the area", ok: inside, detail: inside ? "every leg stays inside the planned area" : "a waypoint or leg leaves the planned area" });
  }
  if (window) {
    const start = Date.parse(window.start);
    const end = Date.parse(window.end);
    const ok = !Number.isNaN(start) && !Number.isNaN(end) && start < end && end > now.getTime();
    checks.push({ label: "Time", ok, detail: ok ? "a window that ends in the future" : "start must be before end, and the end still ahead" });
  }
  if (!permit) {
    checks.push({ label: "Permit", ok: null, detail: "none chosen: needed in a yellow or red zone" });
    return checks;
  }
  const a = permit.properties;
  checks.push({ label: "Permit granted", ok: a.status === "GRANTED", detail: `${permit.primary_key} is ${String(a.status ?? "?")}` });
  const ceiling = typeof a.ceilingM === "number" ? a.ceilingM : null;
  checks.push({
    label: "Height",
    ok: ceiling === null ? null : draft.heightM <= ceiling,
    detail: ceiling === null ? "the permit records no ceiling" : `${draft.heightM} m planned, permit ceiling ${ceiling} m`,
  });
  const area = a.area as GeoJsonGeometry | undefined;
  if (area && (hasArea || hasRoute)) {
    const inside = [hasArea ? pathInside(draft.area, area, true) : true, hasRoute ? pathInside(draft.route, area) : true];
    const ok = inside.includes(null) ? null : inside.every(Boolean);
    checks.push({ label: "Inside the permit's area", ok, detail: ok ? "the area and route stay inside" : ok === null ? "the permit's area is not a polygon" : "part of the plan leaves the permit's area" });
  }
  if (window) {
    const from = Date.parse(String(a.windowStart));
    const until = Date.parse(String(a.windowEnd));
    const ok = !Number.isNaN(from) && !Number.isNaN(until) ? from <= Date.parse(window.start) && Date.parse(window.end) <= until : null;
    checks.push({ label: "Inside the permit's window", ok, detail: ok === null ? "the permit records no window" : ok ? "the planned time is covered" : `the permit runs ${String(a.windowStart)} to ${String(a.windowEnd)}` });
  }
  return checks;
}

// --------------------------------------------------------------------------- exports

// MAVLink: MAV_CMD_NAV_TAKEOFF 22, NAV_WAYPOINT 16, NAV_RETURN_TO_LAUNCH 20;
// MAV_FRAME_GLOBAL_RELATIVE_ALT 3; MAV_AUTOPILOT_ARDUPILOTMEGA 3; MAV_TYPE_QUADROTOR 2.
const TAKEOFF = 22;
const WAYPOINT = 16;
const RETURN_TO_LAUNCH = 20;
const RELATIVE_ALT = 3;

/**
 * A QGroundControl plan file: the route as a mission (take off at the first waypoint, fly
 * the rest, return to launch) at one height above take-off, and the area as an inclusion
 * geofence. The pilot opens it in QGroundControl, checks it and decides whether to load it.
 */
export function toQgcPlan(draft: MissionDraft, opts: { firmwareType?: number; vehicleType?: number } = {}): object {
  const [home] = draft.route.length ? draft.route : draft.area;
  const item = (n: number, command: number, params: (number | null)[]) => ({
    type: "SimpleItem",
    autoContinue: true,
    command,
    doJumpId: n,
    frame: RELATIVE_ALT,
    params,
    Altitude: draft.heightM,
    AltitudeMode: 1,
    AMSLAltAboveTerrain: null,
  });
  const items =
    draft.route.length >= 2
      ? [
          item(1, TAKEOFF, [0, 0, 0, null, draft.route[0][1], draft.route[0][0], draft.heightM]),
          ...draft.route.slice(1).map(([lon, lat], i) => item(i + 2, WAYPOINT, [0, 0, 0, null, lat, lon, draft.heightM])),
          { ...item(draft.route.length + 1, RETURN_TO_LAUNCH, [0, 0, 0, 0, 0, 0, 0]), Altitude: 0 },
        ]
      : [];
  return {
    fileType: "Plan",
    version: 1,
    groundStation: "QGroundControl",
    mission: {
      version: 2,
      firmwareType: opts.firmwareType ?? 3,
      vehicleType: opts.vehicleType ?? 2,
      cruiseSpeed: draft.speedMps,
      hoverSpeed: draft.speedMps,
      globalPlanAltitudeMode: 1,
      plannedHomePosition: home ? [home[1], home[0], 0] : [0, 0, 0],
      items,
    },
    geoFence: {
      version: 2,
      circles: [],
      polygons: draft.area.length >= 3 ? [{ version: 1, inclusion: true, polygon: draft.area.map(([lon, lat]) => [lat, lon]) }] : [],
    },
    rallyPoints: { version: 2, points: [] },
  };
}

const xml = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

/** The same plan as KML: the area as a polygon on the ground, the route at its height. */
export function toKml(draft: MissionDraft, name: string): string {
  const coords = (points: LonLat[], h: number) => points.map(([lon, lat]) => `${lon},${lat},${h}`).join(" ");
  const parts: string[] = [];
  if (draft.area.length >= 3) {
    parts.push(
      `<Placemark><name>Planned area</name><Polygon><altitudeMode>clampToGround</altitudeMode><outerBoundaryIs><LinearRing><coordinates>${coords([...draft.area, draft.area[0]], 0)}</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>`,
    );
  }
  if (draft.route.length >= 2) {
    parts.push(
      `<Placemark><name>Route at ${draft.heightM} m</name><LineString><altitudeMode>relativeToGround</altitudeMode><coordinates>${coords(draft.route, draft.heightM)}</coordinates></LineString></Placemark>`,
    );
  }
  return `<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>${xml(name)}</name>${parts.join("")}</Document></kml>\n`;
}
