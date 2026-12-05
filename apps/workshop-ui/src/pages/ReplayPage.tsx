// Replay one object's recorded positions over a window, optionally against a flight's
// planned area and permit, with the flight alerts recorded for it in that window. It reads
// stored records only.

import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";

import { addMarkerImages, baseStyle, HYDERABAD, maplibregl } from "../components/mapBase";
import { Badge, Button, Empty, ErrorBox, Loading } from "../components/ui";
import { ALERT_COLORS, ALERT_SUBJECT_TYPE, alertSpans, openAt } from "../lib/alerts";
import { useAuth } from "../lib/auth";
import { AREA_COLORS } from "../lib/compliance";
import { baseAltitude, clockOf, durationOf, sampleAt, SPEEDS, toSamples, trailUntil } from "../lib/replay";
import type { GeoJsonGeometry } from "../lib/types";
import { useResource } from "../lib/useResource";

const DEFAULT_WINDOW_MS = 10 * 60_000;

type Collection = { type: "FeatureCollection"; features: { type: "Feature"; geometry: GeoJsonGeometry; properties: Record<string, unknown> }[] };
const collection = (geometries: (GeoJsonGeometry | null | undefined)[], properties: Record<string, unknown> = {}): Collection => ({
  type: "FeatureCollection",
  features: geometries.filter((g): g is GeoJsonGeometry => !!g).map((geometry) => ({ type: "Feature", geometry, properties })),
});
type SourceData = Parameters<maplibregl.GeoJSONSource["setData"]>[0];

export function ReplayPage() {
  const { type = "", key = "" } = useParams();
  const [search, setSearch] = useSearchParams();
  const { api } = useAuth();

  const end = Date.parse(search.get("end") ?? "") || Date.now();
  const start = Date.parse(search.get("start") ?? "") || end - DEFAULT_WINDOW_MS;
  const flightKey = search.get("flight");

  const positions = useResource(`replay:${type}/${key}/${start}/${end}`, () =>
    api.positions(type, key, { start: new Date(start).toISOString(), end: new Date(end).toISOString(), limit: 10_000 }),
  );
  const areas = useResource(flightKey ? `replay-areas:${flightKey}` : null, async () => {
    const [flight, permits] = await Promise.all([api.object("Flight", flightKey!), api.linked("Flight", flightKey!, "authorisedBy").catch(() => [])]);
    return {
      planned: flight.properties.plannedArea as GeoJsonGeometry | undefined,
      permit: permits[0]?.properties.area as GeoJsonGeometry | undefined,
      permitKey: permits[0]?.primary_key,
    };
  });

  // The alerts S1.a's flight monitor recorded for this drone (FlightAlert, link flightAlerts).
  const recorded = useResource(type === ALERT_SUBJECT_TYPE ? `replay-alerts:${type}/${key}` : null, () =>
    api.linked(type, key, "flightAlerts").catch(() => []),
  );
  const spans = useMemo(() => alertSpans(recorded.data ?? [], start, end), [recorded.data, start, end]);

  const samples = useMemo(() => toSamples(positions.data?.points ?? []), [positions.data]);
  const base = useMemo(() => baseAltitude(samples), [samples]);
  const first = samples[0]?.t ?? start;
  const last = samples.at(-1)?.t ?? end;

  const [t, setT] = useState(first);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<(typeof SPEEDS)[number]>(10);
  // A new recording starts at its first fix.
  useEffect(() => {
    setT(first);
    setPlaying(false);
  }, [first]);

  // The clock: advance t by wall time × speed while playing; stop at the last fix.
  useEffect(() => {
    if (!playing) return;
    let frame = 0;
    let previous = performance.now();
    const tick = (now: number) => {
      const step = (now - previous) * speed;
      previous = now;
      setT((was) => {
        const next = Math.min(was + step, last);
        if (next >= last) setPlaying(false);
        return next;
      });
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, speed, last]);

  const here = sampleAt(samples, t);

  const container = useRef<HTMLDivElement>(null);
  const map = useRef<maplibregl.Map | null>(null);
  const [ready, setReady] = useState(false);
  const [mapError, setMapError] = useState<string>();

  useEffect(() => {
    if (!container.current || map.current) return;
    try {
      const instance = new maplibregl.Map({ container: container.current, center: HYDERABAD, zoom: 14, style: baseStyle() });
      instance.addControl(new maplibregl.NavigationControl(), "top-right");
      instance.on("load", () => {
        const empty = collection([]) as SourceData;
        for (const id of ["permit", "planned", "track", "trail", "alerts", "here"]) instance.addSource(id, { type: "geojson", data: empty });
        instance.addLayer({ id: "permit", type: "line", source: "permit", paint: { "line-color": AREA_COLORS.permit, "line-width": 2, "line-dasharray": [3, 2] } });
        instance.addLayer({ id: "planned-fill", type: "fill", source: "planned", paint: { "fill-color": AREA_COLORS.planned, "fill-opacity": 0.12 } });
        instance.addLayer({ id: "planned", type: "line", source: "planned", paint: { "line-color": AREA_COLORS.planned, "line-width": 2 } });
        instance.addLayer({ id: "track", type: "line", source: "track", paint: { "line-color": "#78716c", "line-width": 2, "line-opacity": 0.4 } });
        instance.addLayer({ id: "trail", type: "line", source: "trail", layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": AREA_COLORS.track, "line-width": 3 } });
        // Where each alert began: solid while it is open at the replay's moment, faint otherwise.
        instance.addLayer({
          id: "alerts",
          type: "circle",
          source: "alerts",
          paint: {
            "circle-radius": 7,
            "circle-color": ["match", ["get", "severity"], "breach", ALERT_COLORS.breach, ALERT_COLORS.warning],
            "circle-opacity": ["case", ["get", "open"], 0.9, 0.2],
            "circle-stroke-width": 2,
            "circle-stroke-color": "#ffffff",
            "circle-stroke-opacity": ["case", ["get", "open"], 1, 0.3],
          },
        });
        if (addMarkerImages(instance)) {
          instance.addLayer({
            id: "here",
            type: "symbol",
            source: "here",
            layout: {
              "icon-image": ["case", ["has", "heading"], "arrow", "dot"],
              "icon-size": 1,
              "icon-rotate": ["coalesce", ["get", "heading"], 0],
              "icon-rotation-alignment": "map",
              "icon-allow-overlap": true,
            },
            paint: { "icon-color": "#1c1917" },
          });
        }
        setReady(true);
      });
      map.current = instance;
    } catch (err) {
      setMapError(err instanceof Error ? err.message : String(err));
    }
    return () => {
      map.current?.remove();
      map.current = null;
      setReady(false);
    };
  }, []);

  // The whole recording and the flight's areas: once per load, and fit the view to them.
  useEffect(() => {
    const instance = map.current;
    if (!instance || !ready) return;
    const line: GeoJsonGeometry | null = samples.length > 1 ? { type: "LineString", coordinates: samples.map((s) => [s.lon, s.lat]) } : null;
    (instance.getSource("track") as maplibregl.GeoJSONSource).setData(collection([line]) as SourceData);
    (instance.getSource("planned") as maplibregl.GeoJSONSource).setData(collection([areas.data?.planned]) as SourceData);
    (instance.getSource("permit") as maplibregl.GeoJSONSource).setData(collection([areas.data?.permit]) as SourceData);
    if (samples.length) {
      const lons = samples.map((s) => s.lon);
      const lats = samples.map((s) => s.lat);
      instance.fitBounds(
        [
          [Math.min(...lons), Math.min(...lats)],
          [Math.max(...lons), Math.max(...lats)],
        ],
        { padding: 60, maxZoom: 17, duration: 0 },
      );
    }
  }, [ready, samples, areas.data]);

  // The moment: the trail so far and the marker.
  useEffect(() => {
    const instance = map.current;
    if (!instance || !ready) return;
    const trail = trailUntil(samples, t);
    (instance.getSource("trail") as maplibregl.GeoJSONSource | undefined)?.setData(
      collection([trail.length > 1 ? { type: "LineString", coordinates: trail } : null]) as SourceData,
    );
    (instance.getSource("alerts") as maplibregl.GeoJSONSource | undefined)?.setData({
      type: "FeatureCollection",
      features: spans
        .filter((s) => s.where)
        .map((s) => ({ type: "Feature", geometry: s.where!, properties: { severity: s.severity, open: openAt(s, t) } })),
    } as SourceData);
    (instance.getSource("here") as maplibregl.GeoJSONSource | undefined)?.setData(
      collection([here ? { type: "Point", coordinates: [here.lon, here.lat] } : null], here?.headingDeg != null ? { heading: here.headingDeg } : {}) as SourceData,
    );
  }, [ready, samples, t, here, spans]);

  const setWindow = (ms: number) => {
    const now = Date.now();
    setSearch((was) => {
      const next = new URLSearchParams(was);
      next.set("start", new Date(now - ms).toISOString());
      next.set("end", new Date(now).toISOString());
      return next;
    });
  };

  return (
    <div className="space-y-3">
      <nav className="text-sm text-stone-500">
        <Link to="/map" className="hover:underline">
          Map
        </Link>{" "}
        / Replay
      </nav>
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">
            Replay{" "}
            <Link to={`/objects/${encodeURIComponent(type)}/${encodeURIComponent(key)}`} className="font-mono hover:underline">
              {key}
            </Link>
          </h1>
          <p className="text-sm text-stone-500">
            {clockOf(start)} to {clockOf(end)}, {new Date(start).toLocaleDateString()}
            {flightKey && (
              <>
                {" "}
                · against flight{" "}
                <Link to={`/flights/${encodeURIComponent(flightKey)}`} className="font-mono hover:underline">
                  {flightKey}
                </Link>
                {areas.data?.permitKey && ` and permit ${areas.data.permitKey}`}
              </>
            )}
            . Recorded positions only; nothing here reaches a vehicle.
          </p>
        </div>
        {!flightKey && (
          <div className="flex gap-2 text-xs">
            <Button kind="secondary" onClick={() => setWindow(10 * 60_000)}>Last 10 min</Button>
            <Button kind="secondary" onClick={() => setWindow(60 * 60_000)}>Last hour</Button>
          </div>
        )}
      </header>
      <ErrorBox error={positions.error ?? areas.error ?? recorded.error ?? (mapError ? new Error(`The map could not start: ${mapError}`) : undefined)} />
      {positions.loading && !positions.data && <Loading label="Loading positions…" />}
      {positions.data && samples.length === 0 && <Empty>No positions were recorded for {key} in this window.</Empty>}
      <div ref={container} className="h-[60vh] w-full overflow-hidden rounded-xl border border-stone-200 dark:border-stone-800" role="region" aria-label="Replay map" />
      {samples.length > 0 && (
        <section aria-label="Replay controls" className="space-y-2">
          <div className="flex flex-wrap items-center gap-3">
            <Button onClick={() => (t >= last ? (setT(first), setPlaying(true)) : setPlaying((p) => !p))}>{playing ? "Pause" : t >= last ? "Replay" : "Play"}</Button>
            <label className="flex items-center gap-1 text-sm">
              Speed
              <select value={speed} onChange={(e) => setSpeed(Number(e.target.value) as (typeof SPEEDS)[number])} className="rounded border border-stone-300 bg-transparent px-1 dark:border-stone-700">
                {SPEEDS.map((s) => (
                  <option key={s} value={s}>
                    {s}×
                  </option>
                ))}
              </select>
            </label>
            <span className="text-sm tabular-nums">
              {clockOf(t)} · {durationOf(t - first)} of {durationOf(last - first)}
            </span>
          </div>
          <input
            type="range"
            aria-label="Time"
            className="w-full"
            min={first}
            max={last}
            step={100}
            value={t}
            onChange={(e) => {
              setPlaying(false);
              setT(Number(e.target.value));
            }}
          />
          {here && (
            <p className="text-sm tabular-nums text-stone-600 dark:text-stone-300">
              {here.altM !== null && base !== null ? `${Math.round(here.altM - base)} m above the lowest point of the window (${Math.round(here.altM)} m AMSL)` : "no altitude"}
              {here.speedMps !== null && ` · ${here.speedMps.toFixed(1)} m/s`}
              {here.headingDeg !== null && ` · heading ${Math.round(here.headingDeg)}°`}
              {` · ${samples.length} positions`}
            </p>
          )}
        </section>
      )}
      {spans.length > 0 && (
        <section aria-label="Alerts in this window" className="space-y-1">
          <h2 className="text-sm font-semibold">Alerts in this window</h2>
          <ul className="divide-y divide-stone-100 text-sm dark:divide-stone-800">
            {spans.map((s) => {
              const open = openAt(s, t);
              return (
                <li key={s.id} className={`flex flex-wrap items-baseline gap-2 py-1 ${open ? "" : "text-stone-400"}`}>
                  <Badge tone={s.severity === "breach" ? "red" : "amber"}>{s.severity === "breach" ? "Breach" : "Warning"}</Badge>
                  <button
                    type="button"
                    className="tabular-nums hover:underline"
                    title="Go to when it began"
                    onClick={() => {
                      setPlaying(false);
                      setT(Math.max(first, Math.min(s.from, last)));
                    }}
                  >
                    {clockOf(s.from)}–{s.to === null ? "open" : clockOf(s.to)}
                  </button>
                  <span>{s.message}</span>
                  {open && <span className="text-xs font-medium">open now</span>}
                  {s.acknowledged && <Badge tone="stone">Acknowledged</Badge>}
                  <Link to={`/objects/FlightAlert/${encodeURIComponent(s.id)}`} className="text-xs text-stone-500 hover:underline">
                    alert
                  </Link>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </div>
  );
}
