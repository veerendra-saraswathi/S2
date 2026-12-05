import { describe, expect, it } from "vitest";

import { DRN3, DRONE } from "../test/fixtures";
import { toFeatures } from "./geo";
import { toSamples } from "./replay";
import { ceilingProperty, heightOf, toVolumes, trail3d } from "./scene3d";
import type { ObjectType, OntologyObject } from "./types";

const prop = (api_name: string, data_type: string) =>
  ({ ...DRONE.properties[0], api_name, data_type, is_primary_key: false, status: "active" }) as ObjectType["properties"][number];
const PERMIT: ObjectType = {
  ...DRONE,
  api_name: "FlightAuthorisation",
  properties: [prop("area", "geoshape"), prop("ceilingM", "double"), prop("windowStart", "timestamp"), prop("windowEnd", "timestamp")],
};
const SQUARE = { type: "Polygon", coordinates: [[[78.3, 17.4], [78.31, 17.4], [78.31, 17.41], [78.3, 17.4]]] };
const permit = (key: string, props: Record<string, unknown>): OntologyObject => ({
  ...DRN3,
  object_type: "FlightAuthorisation",
  primary_key: key,
  properties: { area: SQUARE, ...props },
});

describe("3D volumes", () => {
  it("finds a ceiling property by name", () => {
    expect(ceilingProperty(PERMIT)?.api_name).toBe("ceilingM");
    expect(ceilingProperty(DRONE)).toBeUndefined();
  });

  it("raises each area to its object's ceiling, flat when it has none", () => {
    const objects = [permit("A-1", { ceilingM: 120 }), permit("A-2", {}), permit("A-3", { ceilingM: -5 })];
    const volumes = toVolumes(PERMIT, objects, toFeatures(PERMIT, objects));
    expect(volumes.map((v) => [v.key, v.ceilingM])).toEqual([
      ["A-1", 120],
      ["A-2", null],
      ["A-3", null],
    ]);
    expect(volumes[0].rings[0][0]).toEqual([78.3, 17.4]);
  });

  it("ignores points and other types' features", () => {
    const drone = toFeatures(DRONE, [DRN3]);
    expect(toVolumes(PERMIT, [], drone)).toEqual([]);
  });
});

describe("3D heights", () => {
  const T = Date.parse("2026-12-05T10:00:00Z");
  const fix = (s: number, alt: number | null) => ({ time: new Date(T + s * 1000).toISOString(), lon: 78.3, lat: 17.4, alt_m: alt, heading_deg: 0, speed_mps: 1 });
  const trail = toSamples([fix(0, 540), fix(1, 560), fix(2, 590)]);

  it("draws a trail above its lowest fix", () => {
    expect(trail3d(trail).map((p) => p[2])).toEqual([0, 20, 50]);
    expect(trail3d(trail, 530).map((p) => p[2])).toEqual([10, 30, 60]);
    expect(trail3d(toSamples([fix(0, null)]))[0][2]).toBe(0);
  });

  it("prefers the autopilot's height, then the trail's, then the ground", () => {
    expect(heightOf(42.4, 600, trail)).toEqual({ heightM: 42.4, source: "autopilot" });
    expect(heightOf(null, 590, trail)).toEqual({ heightM: 50, source: "trail" });
    expect(heightOf(null, undefined, trail)).toEqual({ heightM: 0, source: "unknown" });
    expect(heightOf(-3, 600, trail).heightM).toBe(0);
  });
});
