import { describe, expect, it } from "vitest";

import { DRN3 } from "../test/fixtures";
import { areaM2, areaPolygon, checkDraft, distanceM, pathInside, routeLengthM, segmentsCross, toKml, toQgcPlan, type LonLat, type MissionDraft } from "./mission";
import type { OntologyObject } from "./types";

// A square permit 0.01° a side around (78.35, 17.44), and a smaller plan inside it.
const PERMIT_AREA = {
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
const AREA: LonLat[] = [
  [78.347, 17.437],
  [78.353, 17.437],
  [78.353, 17.443],
  [78.347, 17.443],
];
const ROUTE: LonLat[] = [
  [78.348, 17.438],
  [78.352, 17.438],
  [78.352, 17.442],
];
const draft = (over: Partial<MissionDraft> = {}): MissionDraft => ({ area: AREA, route: ROUTE, heightM: 60, speedMps: 5, ...over });
const permit = (props: Record<string, unknown> = {}): OntologyObject => ({
  ...DRN3,
  object_type: "FlightAuthorisation",
  primary_key: "AUTH-1",
  properties: { status: "GRANTED", ceilingM: 100, area: PERMIT_AREA, windowStart: "2026-12-06T09:00:00Z", windowEnd: "2026-12-06T12:00:00Z", ...props },
});
const NOW = new Date("2026-12-05T12:00:00Z");
const WINDOW = { start: "2026-12-06T10:00:00Z", end: "2026-12-06T11:00:00Z" };
const failing = (checks: ReturnType<typeof checkDraft>) => checks.filter((c) => c.ok === false).map((c) => c.label);

describe("measures", () => {
  it("measures distance, route length and area", () => {
    // 0.001° of latitude is about 111 m.
    expect(distanceM([78.35, 17.44], [78.35, 17.441])).toBeCloseTo(111.2, 0);
    expect(routeLengthM(ROUTE)).toBeGreaterThan(800);
    expect(routeLengthM([[78, 17]])).toBe(0);
    // 0.006° × 0.006° near 17.44° N: about 637 m × 667 m.
    expect(areaM2(AREA) / 1e3).toBeCloseTo(424.8, -1);
    expect(areaM2(AREA.slice(0, 2))).toBe(0);
  });

  it("closes the drawn area into a polygon", () => {
    expect(areaPolygon(AREA)!.coordinates).toEqual([[...AREA, AREA[0]]]);
    expect(areaPolygon(AREA.slice(0, 2))).toBeNull();
  });
});

describe("containment", () => {
  it("tells crossing segments from touching ones", () => {
    expect(segmentsCross([0, 0], [2, 2], [0, 2], [2, 0])).toBe(true);
    expect(segmentsCross([0, 0], [1, 1], [1, 1], [2, 0])).toBe(false);
    expect(segmentsCross([0, 0], [1, 0], [0, 1], [1, 1])).toBe(false);
  });

  it("finds a path inside, and one that leaves", () => {
    expect(pathInside(ROUTE, PERMIT_AREA)).toBe(true);
    expect(pathInside(AREA, PERMIT_AREA, true)).toBe(true);
    expect(pathInside([...ROUTE, [78.36, 17.44]], PERMIT_AREA)).toBe(false);
    expect(pathInside(ROUTE, { type: "Point", coordinates: [78, 17] })).toBeNull();
  });

  it("catches a leg that leaves a concave area with both ends inside", () => {
    const notch = {
      type: "Polygon",
      coordinates: [
        [
          [0, 0],
          [4, 0],
          [4, 4],
          [2, 1],
          [0, 4],
          [0, 0],
        ],
      ],
    };
    expect(pathInside([[0.5, 3], [3.5, 3]], notch)).toBe(false);
    expect(pathInside([[0.5, 0.5], [3.5, 0.5]], notch)).toBe(true);
  });
});

describe("checks", () => {
  it("passes a plan inside a granted permit, below its ceiling and inside its window", () => {
    const checks = checkDraft(draft(), permit(), WINDOW, NOW);
    expect(failing(checks)).toEqual([]);
    expect(checks.map((c) => c.label)).toEqual([
      "Something to fly",
      "Route inside the area",
      "Time",
      "Permit granted",
      "Height",
      "Inside the permit's area",
      "Inside the permit's window",
    ]);
  });

  it("flags each way a plan can fail", () => {
    expect(failing(checkDraft(draft({ area: [], route: [] }), null, null, NOW))).toEqual(["Something to fly"]);
    expect(failing(checkDraft(draft({ heightM: 120 }), permit(), WINDOW, NOW))).toEqual(["Height"]);
    expect(failing(checkDraft(draft({ route: [...ROUTE, [78.36, 17.44]] }), permit(), WINDOW, NOW))).toEqual(["Route inside the area", "Inside the permit's area"]);
    expect(failing(checkDraft(draft(), permit({ status: "REVOKED" }), WINDOW, NOW))).toEqual(["Permit granted"]);
    expect(failing(checkDraft(draft(), permit(), { start: "2026-12-06T11:30:00Z", end: "2026-12-06T13:00:00Z" }, NOW))).toEqual(["Inside the permit's window"]);
    expect(failing(checkDraft(draft(), permit(), { start: "2026-12-04T10:00:00Z", end: "2026-12-04T11:00:00Z" }, NOW))).toContain("Time");
  });

  it("does not judge what is not on record", () => {
    const none = checkDraft(draft(), null, null, NOW);
    expect(none.find((c) => c.label === "Permit")!.ok).toBeNull();
    expect(checkDraft(draft(), permit({ ceilingM: undefined }), null, NOW).find((c) => c.label === "Height")!.ok).toBeNull();
  });
});

describe("exports", () => {
  it("writes a QGroundControl plan: take off, waypoints, return; the area as a fence", () => {
    const plan = toQgcPlan(draft()) as {
      fileType: string;
      mission: { items: { command: number; doJumpId: number; frame: number; params: (number | null)[] }[]; plannedHomePosition: number[]; cruiseSpeed: number };
      geoFence: { polygons: { inclusion: boolean; polygon: number[][] }[] };
    };
    expect(plan.fileType).toBe("Plan");
    expect(plan.mission.items.map((i) => i.command)).toEqual([22, 16, 16, 20]);
    expect(plan.mission.items.map((i) => i.doJumpId)).toEqual([1, 2, 3, 4]);
    expect(plan.mission.items[1].params).toEqual([0, 0, 0, null, 17.438, 78.352, 60]);
    expect(plan.mission.items.every((i) => i.frame === 3)).toBe(true);
    expect(plan.mission.plannedHomePosition).toEqual([17.438, 78.348, 0]);
    expect(plan.mission.cruiseSpeed).toBe(5);
    expect(plan.geoFence.polygons[0]).toEqual({ version: 1, inclusion: true, polygon: AREA.map(([lon, lat]) => [lat, lon]) });
    // An area alone: a fence, no mission.
    expect((toQgcPlan(draft({ route: [] })) as typeof plan).mission.items).toEqual([]);
  });

  it("writes KML with the area on the ground and the route at height, escaping the name", () => {
    const kml = toKml(draft(), "Survey <north> & east");
    expect(kml).toContain("<name>Survey &lt;north&gt; &amp; east</name>");
    expect(kml).toContain("<altitudeMode>relativeToGround</altitudeMode><coordinates>78.348,17.438,60 ");
    expect(kml).toContain("<name>Planned area</name>");
    expect(toKml(draft({ area: [] }), "x")).not.toContain("Planned area");
  });
});
