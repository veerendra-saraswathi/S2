import { describe, expect, it } from "vitest";

import { baseAltitude, clockOf, durationOf, lastAtOrBefore, sampleAt, toSamples, trailUntil } from "./replay";

const T0 = Date.parse("2026-12-05T10:00:00Z");
const point = (s: number, lon: number, lat: number, alt: number | null = 600, heading: number | null = 90) => ({
  time: new Date(T0 + s * 1000).toISOString(),
  lon,
  lat,
  alt_m: alt,
  heading_deg: heading,
  speed_mps: 5,
});
// Out of order on purpose: samples come back sorted.
const samples = toSamples([point(2, 78.302, 17.4, 620), point(0, 78.3, 17.4, 600), point(1, 78.301, 17.4, 610), point(30, 78.4, 17.5, 640)]);

describe("replay", () => {
  it("sorts fixes and finds the last one at or before a time", () => {
    expect(samples.map((s) => s.t - T0)).toEqual([0, 1000, 2000, 30000]);
    expect(lastAtOrBefore(samples, T0 - 1)).toBe(-1);
    expect(lastAtOrBefore(samples, T0)).toBe(0);
    expect(lastAtOrBefore(samples, T0 + 1500)).toBe(1);
    expect(lastAtOrBefore(samples, T0 + 99_000)).toBe(3);
  });

  it("interpolates between close fixes", () => {
    const s = sampleAt(samples, T0 + 1500)!;
    expect(s.lon).toBeCloseTo(78.3015, 6);
    expect(s.altM).toBeCloseTo(615, 6);
  });

  it("holds the last fix across a long gap and after the end, and shows nothing before the start", () => {
    expect(sampleAt(samples, T0 + 10_000)!.lon).toBe(78.302);
    expect(sampleAt(samples, T0 + 99_000)!.lon).toBe(78.4);
    expect(sampleAt(samples, T0 - 1)).toBeNull();
  });

  it("turns the short way round between headings", () => {
    const turn = toSamples([point(0, 78.3, 17.4, 600, 350), point(2, 78.3, 17.4, 600, 10)]);
    expect(sampleAt(turn, T0 + 1000)!.headingDeg).toBeCloseTo(0, 6);
    const missing = toSamples([point(0, 78.3, 17.4, null, null), point(2, 78.3, 17.4, 610, 20)]);
    expect(sampleAt(missing, T0 + 1000)).toMatchObject({ altM: 610, headingDeg: 20 });
  });

  it("draws the trail up to the moment, ending where the object is", () => {
    expect(trailUntil(samples, T0 - 1)).toEqual([]);
    const trail = trailUntil(samples, T0 + 1500);
    expect(trail).toHaveLength(3);
    expect(trail[2][0]).toBeCloseTo(78.3015, 6);
    expect(trailUntil(samples, T0 + 2000)).toHaveLength(3);
  });

  it("measures heights from the lowest fix, and formats times", () => {
    expect(baseAltitude(samples)).toBe(600);
    expect(baseAltitude(toSamples([point(0, 0, 0, null)]))).toBeNull();
    expect(durationOf(245_000)).toBe("4 min 05 s");
    expect(durationOf(9_400)).toBe("9 s");
    expect(clockOf(T0)).toMatch(/\d{2}:\d{2}:\d{2}/);
  });
});
