// The 3D view's data, worked out without a globe: which areas become volumes, how high,
// and where a drone and its recent trail sit above the ground.

import type { Feature } from "./geo";
import type { Sample } from "./replay";
import type { ObjectType, OntologyObject, PropertyType } from "./types";

/** A number property naming a ceiling (ceilingM, plannedCeilingM), in metres above ground. */
export function ceilingProperty(type: ObjectType): PropertyType | undefined {
  return type.properties.find(
    (p) => (p.data_type === "double" || p.data_type === "integer") && /ceiling/i.test(p.api_name) && p.status !== "deprecated",
  );
}

export type Volume = {
  objectType: string;
  key: string;
  title: string;
  color: string;
  /** Outer rings of each polygon, [lon, lat] pairs. */
  rings: [number, number][][];
  /** Top of the volume in metres above ground; null for an area with no ceiling (drawn flat). */
  ceilingM: number | null;
  current?: boolean;
};

/** Areas as volumes: each polygon feature of the type, up to its object's ceiling. */
export function toVolumes(type: ObjectType, objects: OntologyObject[], features: Feature[]): Volume[] {
  const ceiling = ceilingProperty(type);
  const byKey = new Map(objects.map((o) => [o.primary_key, o]));
  return features
    .filter((f) => f.properties.objectType === type.api_name)
    .flatMap((f) => {
      const g = f.geometry;
      const polygons =
        g.type === "Polygon" ? [g.coordinates as number[][][]] : g.type === "MultiPolygon" ? (g.coordinates as number[][][][]) : [];
      if (!polygons.length) return [];
      const value = ceiling ? byKey.get(f.properties.key)?.properties[ceiling.api_name] : undefined;
      return [
        {
          objectType: type.api_name,
          key: f.properties.key,
          title: f.properties.title,
          color: f.properties.color,
          rings: polygons.map((rings) => rings[0].map(([lon, lat]) => [lon, lat] as [number, number])),
          ceilingM: typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null,
          current: f.properties.current,
        },
      ];
    });
}

/**
 * A recent trail in 3D: each fix at its altitude above the lowest fix of the window, which
 * for a flight is about the take-off point. Without a known take-off height, `groundM`
 * (the altitude the drone reports on the ground) can be given instead.
 */
export function trail3d(samples: Sample[], groundM?: number | null): [number, number, number][] {
  const alts = samples.map((s) => s.altM).filter((a): a is number => a !== null);
  const ground = groundM ?? (alts.length ? Math.min(...alts) : null);
  return samples.map((s) => [s.lon, s.lat, ground !== null && s.altM !== null ? Math.max(0, s.altM - ground) : 0]);
}

/**
 * How high to draw a live drone: its autopilot's height above take-off when known,
 * otherwise its altitude above the lowest fix of its recent trail, otherwise on the ground.
 */
export function heightOf(relativeAltitudeM: number | null, altM: number | null | undefined, trail: Sample[]): { heightM: number; source: "autopilot" | "trail" | "unknown" } {
  if (relativeAltitudeM !== null && Number.isFinite(relativeAltitudeM)) return { heightM: Math.max(0, relativeAltitudeM), source: "autopilot" };
  const alts = trail.map((s) => s.altM).filter((a): a is number => a !== null);
  if (altM != null && alts.length) return { heightM: Math.max(0, altM - Math.min(...alts)), source: "trail" };
  return { heightM: 0, source: "unknown" };
}
