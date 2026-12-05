// The map's data: every object with a geometry, as GeoJSON, coloured by its type.

import { geoProperty, titleOf } from "./ontology";
import type { GeoJsonGeometry, LatestPositions, ObjectType, OntologyObject } from "./types";

export type Feature = {
  type: "Feature";
  geometry: GeoJsonGeometry;
  properties: { objectType: string; key: string; title: string; color: string; status: string } & Partial<Live>;
};

/** What the live layer adds to a feature: its newest fix from telemetry. */
export type Live = {
  live: true;
  /** Degrees clockwise from north; 0 when the fix carries none (hasHeading false). */
  heading: number;
  hasHeading: boolean;
  /** Metres above mean sea level (the gateway sends GLOBAL_POSITION_INT.alt), or null. */
  altM: number | null;
  speedMps: number | null;
  /** Seconds between the fix and the server's clock at the answer. */
  ageS: number;
  stale: boolean;
  time: string;
};

/** A fix older than this is drawn dimmed: the object may have stopped reporting. */
export const STALE_AFTER_S = 15;

export const DEFAULT_COLOR = "#78716c";

export function toFeatures(type: ObjectType, objects: OntologyObject[]): Feature[] {
  const geo = geoProperty(type);
  if (!geo) return [];
  const status = type.properties.find((p) => p.api_name === "status");
  return objects.flatMap((object) => {
    const geometry = object.properties[geo.api_name] as GeoJsonGeometry | undefined;
    if (!geometry || typeof geometry !== "object" || !geometry.type) return [];
    return [
      {
        type: "Feature" as const,
        geometry,
        properties: {
          objectType: type.api_name,
          key: object.primary_key,
          title: titleOf(type, object),
          color: type.ui.color ?? DEFAULT_COLOR,
          status: status ? String(object.properties[status.api_name] ?? "") : "",
        },
      },
    ];
  });
}

/** [[west, south], [east, north]] around every point of every feature, or null. */
export function bounds(features: Feature[]): [[number, number], [number, number]] | null {
  const points: number[][] = [];
  const walk = (c: unknown): void => {
    if (Array.isArray(c) && typeof c[0] === "number") points.push(c as number[]);
    else if (Array.isArray(c)) c.forEach(walk);
  };
  features.forEach((f) => walk(f.geometry.coordinates));
  if (points.length === 0) return null;
  const lons = points.map((p) => p[0]);
  const lats = points.map((p) => p[1]);
  return [
    [Math.min(...lons), Math.min(...lats)],
    [Math.max(...lons), Math.max(...lats)],
  ];
}

/**
 * Put each object of `type` at its newest fix. Objects with a fix move there and carry it;
 * objects without one keep their stored position. A fix for an object that is not (yet)
 * registered still appears, titled by its key, since telemetry can arrive before the record.
 */
export function withLive(features: Feature[], type: ObjectType, latest: LatestPositions): Feature[] {
  const asOf = Date.parse(latest.as_of);
  const fixes = new Map(latest.positions.map((p) => [p.primary_key, p]));
  const seen = new Set<string>();
  const live = (base: Feature["properties"], key: string): Feature => {
    const fix = fixes.get(key)!;
    const ageS = Math.max(0, (asOf - Date.parse(fix.time)) / 1000);
    return {
      type: "Feature",
      geometry: { type: "Point", coordinates: [fix.lon, fix.lat] },
      properties: {
        ...base,
        live: true,
        heading: fix.heading_deg ?? 0,
        hasHeading: fix.heading_deg !== null,
        altM: fix.alt_m,
        speedMps: fix.speed_mps,
        ageS,
        stale: ageS > STALE_AFTER_S,
        time: fix.time,
      },
    };
  };
  const moved = features.map((f) => {
    if (f.properties.objectType !== type.api_name || !fixes.has(f.properties.key)) return f;
    seen.add(f.properties.key);
    return live(f.properties, f.properties.key);
  });
  const unregistered = latest.positions
    .filter((p) => !seen.has(p.primary_key))
    .map((p) =>
      live({ objectType: type.api_name, key: p.primary_key, title: p.primary_key, color: type.ui.color ?? DEFAULT_COLOR, status: "" }, p.primary_key),
    );
  return [...moved, ...unregistered];
}

/** "12 s", "3 min", "2 h": how long ago a fix was taken. */
export function formatAge(seconds: number): string {
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min`;
  return `${Math.round(seconds / 3600)} h`;
}

/** One line for a live object: altitude, speed and the fix's age, as far as they are known. */
export function describeFix(p: Partial<Live>): string {
  const parts = [
    p.altM != null ? `${Math.round(p.altM)} m AMSL` : null,
    p.speedMps != null ? `${p.speedMps.toFixed(1)} m/s` : null,
    p.ageS != null ? `${formatAge(p.ageS)} ago` : null,
  ];
  return parts.filter(Boolean).join(" · ");
}
