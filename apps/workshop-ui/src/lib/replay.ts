// Replay: where an object was at any moment of a recorded window, from its stored fixes.
// Pure functions, so the page only has to move a clock.

import type { PositionPoint } from "./types";

export type Sample = {
  /** Milliseconds since the epoch. */
  t: number;
  lon: number;
  lat: number;
  altM: number | null;
  headingDeg: number | null;
  speedMps: number | null;
};

/** Fixes as samples, oldest first, dropping any with an unreadable time. */
export function toSamples(points: PositionPoint[]): Sample[] {
  return points
    .map((p) => ({ t: Date.parse(p.time), lon: p.lon, lat: p.lat, altM: p.alt_m, headingDeg: p.heading_deg, speedMps: p.speed_mps }))
    .filter((s) => !Number.isNaN(s.t))
    .sort((a, b) => a.t - b.t);
}

/** Index of the last sample at or before t; -1 if t is before the first. */
export function lastAtOrBefore(samples: Sample[], t: number): number {
  let lo = 0;
  let hi = samples.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (samples[mid].t <= t) {
      found = mid;
      lo = mid + 1;
    } else hi = mid - 1;
  }
  return found;
}

/** A gap longer than this between fixes is not bridged: the object is shown at its last fix. */
export const MAX_INTERPOLATION_GAP_MS = 10_000;

const lerp = (a: number, b: number, f: number) => a + (b - a) * f;
const lerpOrNull = (a: number | null, b: number | null, f: number) => (a === null || b === null ? (a ?? b) : lerp(a, b, f));

/** Turn from a to b the short way round, by fraction f, in degrees [0, 360). */
function lerpHeading(a: number | null, b: number | null, f: number): number | null {
  if (a === null || b === null) return a ?? b;
  const delta = ((((b - a) % 360) + 540) % 360) - 180;
  return (a + delta * f + 360) % 360;
}

/**
 * Where the object was at t: interpolated between the fixes either side, or held at the
 * last fix across a long gap and after the last fix. Null before the first fix.
 */
export function sampleAt(samples: Sample[], t: number): Sample | null {
  const i = lastAtOrBefore(samples, t);
  if (i < 0) return null;
  const a = samples[i];
  if (a.t === t || i === samples.length - 1) return a;
  const b = samples[i + 1];
  if (b.t - a.t > MAX_INTERPOLATION_GAP_MS) return a;
  const f = (t - a.t) / (b.t - a.t);
  return {
    t,
    lon: lerp(a.lon, b.lon, f),
    lat: lerp(a.lat, b.lat, f),
    altM: lerpOrNull(a.altM, b.altM, f),
    headingDeg: lerpHeading(a.headingDeg, b.headingDeg, f),
    speedMps: lerpOrNull(a.speedMps, b.speedMps, f),
  };
}

/** The path flown up to t, ending at the object's position at t. */
export function trailUntil(samples: Sample[], t: number): [number, number][] {
  const i = lastAtOrBefore(samples, t);
  if (i < 0) return [];
  const trail = samples.slice(0, i + 1).map((s) => [s.lon, s.lat] as [number, number]);
  const now = sampleAt(samples, t);
  if (now && now.t !== samples[i].t) trail.push([now.lon, now.lat]);
  return trail;
}

/**
 * Heights relative to the lowest fix of the window, which for a recorded flight is about
 * the take-off point. The fixes carry altitude above sea level; this is what a flat map
 * without terrain can show honestly.
 */
export function baseAltitude(samples: Sample[]): number | null {
  const alts = samples.map((s) => s.altM).filter((a): a is number => a !== null);
  return alts.length ? Math.min(...alts) : null;
}

export const SPEEDS = [1, 10, 60] as const;

/** "14:05:09" in local time. */
export function clockOf(t: number): string {
  return new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

/** "4 min 05 s" for a duration in milliseconds. */
export function durationOf(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  const m = Math.floor(s / 60);
  return m ? `${m} min ${String(s % 60).padStart(2, "0")} s` : `${s} s`;
}

/** A link to replay `key` over [start, end], optionally against a flight's areas. */
export function replayPath(type: string, key: string, start: string | number, end: string | number, flight?: string): string {
  const iso = (v: string | number) => new Date(v).toISOString();
  const q = new URLSearchParams({ start: iso(start), end: iso(end), ...(flight ? { flight } : {}) });
  return `/replay/${encodeURIComponent(type)}/${encodeURIComponent(key)}?${q}`;
}
