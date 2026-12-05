// Plan a mission on the map: draw the area and the route, check them against a permit, and
// either download them for the pilot's own ground control station or record them as a
// planned flight through the planFlight action (which the gate and its approvals govern).
// Nothing here talks to a vehicle.

import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import { baseStyle, HYDERABAD, maplibregl } from "../components/mapBase";
import { ParamForm, type Values } from "../components/ParamForm";
import { Badge, Button, Card, ErrorBox } from "../components/ui";
import { useAuth } from "../lib/auth";
import { AREA_COLORS } from "../lib/compliance";
import { areaPolygon, checkDraft, toKml, toQgcPlan, type LonLat, type MissionDraft } from "../lib/mission";
import type { ActionExecution, GeoJsonGeometry, OntologyObject } from "../lib/types";
import { useResource } from "../lib/useResource";

const DRAFT_KEY = "workshop.plan.draft";
type Mode = "area" | "route";

type Saved = MissionDraft & { permit: string; start: string; end: string; name: string };

/** "2026-12-06T10:00" for a datetime-local input, in local time. */
function localInput(t: number): string {
  const d = new Date(t);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fresh(): Saved {
  const hour = Math.ceil(Date.now() / 3_600_000) * 3_600_000;
  return { area: [], route: [], heightM: 60, speedMps: 5, permit: "", start: localInput(hour), end: localInput(hour + 3_600_000), name: "Survey" };
}

function load(): Saved {
  try {
    return { ...fresh(), ...(JSON.parse(localStorage.getItem(DRAFT_KEY) ?? "{}") as Partial<Saved>) };
  } catch {
    return fresh();
  }
}

function download(filename: string, body: string, type: string) {
  const url = URL.createObjectURL(new Blob([body], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

const collection = (features: { geometry: GeoJsonGeometry; properties?: Record<string, unknown> }[]) =>
  ({ type: "FeatureCollection", features: features.map((f) => ({ type: "Feature", properties: {}, ...f })) }) as Parameters<maplibregl.GeoJSONSource["setData"]>[0];

export function PlanPage() {
  const { api } = useAuth();
  const [draft, setDraft] = useState<Saved>(load);
  const [mode, setMode] = useState<Mode>("area");
  const modeRef = useRef(mode);
  modeRef.current = mode;
  useEffect(() => localStorage.setItem(DRAFT_KEY, JSON.stringify(draft)), [draft]);
  const update = (patch: Partial<Saved>) => setDraft((d) => ({ ...d, ...patch }));

  const types = useResource("object-types", () => api.objectTypes());
  const hasPermits = (types.data ?? []).some((t) => t.api_name === "FlightAuthorisation");
  const permits = useResource(hasPermits ? "plan-permits" : null, () => api.objects("FlightAuthorisation", { limit: 1000 }));
  const actions = useResource("action-types", () => api.actionTypes());
  const planFlight = actions.data?.find((a) => a.api_name === "planFlight");

  // Granted permits whose window has not ended first, newest first.
  const choices = useMemo(() => {
    const now = Date.now();
    const usable = (p: OntologyObject) => p.properties.status === "GRANTED" && Date.parse(String(p.properties.windowEnd)) > now;
    return [...(permits.data ?? [])].sort(
      (a, b) => Number(usable(b)) - Number(usable(a)) || String(b.properties.windowStart).localeCompare(String(a.properties.windowStart)),
    );
  }, [permits.data]);
  const permit = choices.find((p) => p.primary_key === draft.permit) ?? null;
  const when = { start: new Date(draft.start).toISOString(), end: new Date(draft.end).toISOString() };
  const checks = checkDraft(draft, permit, when);
  const blocked = checks.some((c) => c.ok === false);

  // --- the map ------------------------------------------------------------------
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<maplibregl.Map | null>(null);
  const [ready, setReady] = useState(false);
  const [mapError, setMapError] = useState<string>();

  useEffect(() => {
    if (!container.current || map.current) return;
    try {
      const instance = new maplibregl.Map({ container: container.current, center: HYDERABAD, zoom: 14, style: baseStyle() });
      instance.addControl(new maplibregl.NavigationControl(), "top-right");
      instance.getCanvas().style.cursor = "crosshair";
      instance.on("load", () => {
        for (const id of ["permit", "area", "route", "corners", "waypoints"]) instance.addSource(id, { type: "geojson", data: collection([]) });
        instance.addLayer({ id: "permit-fill", type: "fill", source: "permit", paint: { "fill-color": AREA_COLORS.permit, "fill-opacity": 0.08 } });
        instance.addLayer({ id: "permit", type: "line", source: "permit", paint: { "line-color": AREA_COLORS.permit, "line-width": 2, "line-dasharray": [3, 2] } });
        instance.addLayer({ id: "area-fill", type: "fill", source: "area", paint: { "fill-color": AREA_COLORS.planned, "fill-opacity": 0.15 } });
        instance.addLayer({ id: "area", type: "line", source: "area", paint: { "line-color": AREA_COLORS.planned, "line-width": 2 } });
        instance.addLayer({ id: "corners", type: "circle", source: "corners", paint: { "circle-radius": 4, "circle-color": AREA_COLORS.planned, "circle-stroke-color": "#fff", "circle-stroke-width": 1.5 } });
        instance.addLayer({ id: "route", type: "line", source: "route", layout: { "line-join": "round" }, paint: { "line-color": "#1c1917", "line-width": 2.5 } });
        instance.addLayer({
          id: "waypoints",
          type: "circle",
          source: "waypoints",
          paint: {
            "circle-radius": ["case", ["get", "takeoff"], 8, 5],
            "circle-color": ["case", ["get", "takeoff"], "#16a34a", "#1c1917"],
            "circle-stroke-color": "#fff",
            "circle-stroke-width": 1.5,
          },
        });
        setReady(true);
      });
      instance.on("click", (event) => {
        const point: LonLat = [Number(event.lngLat.lng.toFixed(7)), Number(event.lngLat.lat.toFixed(7))];
        setDraft((d) => (modeRef.current === "area" ? { ...d, area: [...d.area, point] } : { ...d, route: [...d.route, point] }));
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

  // Draw the draft and the chosen permit.
  useEffect(() => {
    const instance = map.current;
    if (!instance || !ready) return;
    const set = (id: string, data: ReturnType<typeof collection>) => (instance.getSource(id) as maplibregl.GeoJSONSource).setData(data);
    const polygon = areaPolygon(draft.area);
    set("area", collection(polygon ? [{ geometry: polygon }] : draft.area.length === 2 ? [{ geometry: { type: "LineString", coordinates: draft.area } }] : []));
    set("corners", collection(draft.area.map((p) => ({ geometry: { type: "Point", coordinates: p } }))));
    set("route", collection(draft.route.length > 1 ? [{ geometry: { type: "LineString", coordinates: draft.route } }] : []));
    set("waypoints", collection(draft.route.map((p, i) => ({ geometry: { type: "Point", coordinates: p }, properties: { takeoff: i === 0 } }))));
    const area = permit?.properties.area as GeoJsonGeometry | undefined;
    set("permit", collection(area ? [{ geometry: area }] : []));
  }, [ready, draft.area, draft.route, permit]);

  // Go to the permit when one is chosen and nothing is drawn yet.
  useEffect(() => {
    const instance = map.current;
    const area = permit?.properties.area as GeoJsonGeometry | undefined;
    if (!instance || !ready || !area || draft.area.length || draft.route.length) return;
    const points = (area.type === "Polygon" ? (area.coordinates as LonLat[][]).flat() : []) as LonLat[];
    if (!points.length) return;
    const lons = points.map((p) => p[0]);
    const lats = points.map((p) => p[1]);
    instance.fitBounds(
      [
        [Math.min(...lons), Math.min(...lats)],
        [Math.max(...lons), Math.max(...lats)],
      ],
      { padding: 60, maxZoom: 17, duration: 0 },
    );
    // Only on choosing a permit, not on every redraw.
  }, [ready, permit?.primary_key]);

  // --- recording it as a planned flight -------------------------------------------
  const [recording, setRecording] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>();
  const [result, setResult] = useState<{ execution: ActionExecution; status: number }>();
  async function record(values: Values) {
    setBusy(true);
    setError(undefined);
    try {
      const { data, status } = await api.applyAction("planFlight", values, crypto.randomUUID());
      setResult({ execution: data, status });
      setRecording(false);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }
  const polygon = areaPolygon(draft.area);
  const fixed: Values = {
    plannedCeilingM: draft.heightM,
    plannedStart: when.start,
    plannedEnd: when.end,
    ...(polygon ? { plannedArea: polygon } : {}),
  };

  const file = draft.name.trim().replace(/[^\w.-]+/g, "-") || "plan";

  return (
    <div className="space-y-3">
      <nav className="text-sm text-stone-500">
        <Link to="/map" className="hover:underline">
          Map
        </Link>{" "}
        / Plan a flight
      </nav>
      <header>
        <h1 className="text-xl font-semibold">Plan a flight</h1>
        <p className="text-sm text-stone-500">
          Click the map to add {mode === "area" ? "corners of the area the flight will stay in" : "waypoints, starting where the drone takes off"}.
          Check the plan against a permit, then download it for the pilot&apos;s own ground control station, or record it as a planned flight. Nothing
          here is sent to a vehicle: the pilot reviews the file and decides.
        </p>
      </header>
      <ErrorBox error={types.error ?? permits.error ?? (mapError ? new Error(`The map could not start: ${mapError}`) : undefined)} />

      <div className="flex flex-wrap items-center gap-2 text-sm" role="group" aria-label="Drawing">
        <Button kind={mode === "area" ? "primary" : "secondary"} aria-pressed={mode === "area"} onClick={() => setMode("area")}>
          Area ({draft.area.length})
        </Button>
        <Button kind={mode === "route" ? "primary" : "secondary"} aria-pressed={mode === "route"} onClick={() => setMode("route")}>
          Route ({draft.route.length})
        </Button>
        <Button kind="secondary" onClick={() => update(mode === "area" ? { area: draft.area.slice(0, -1) } : { route: draft.route.slice(0, -1) })}>
          Undo
        </Button>
        <Button kind="secondary" onClick={() => update(mode === "area" ? { area: [] } : { route: [] })}>
          Clear {mode}
        </Button>
      </div>
      <div ref={container} className="h-[55vh] w-full overflow-hidden rounded-xl border border-stone-200 dark:border-stone-800" role="region" aria-label="Planning map" />

      <div className="grid gap-3 md:grid-cols-2">
        <Card title="The plan">
          <div className="grid grid-cols-2 gap-3 text-sm">
            <label className="col-span-2 block">
              Name
              <input className="mt-1 w-full rounded-md border border-stone-300 bg-transparent px-2 py-1 dark:border-stone-700" value={draft.name} onChange={(e) => update({ name: e.target.value })} />
            </label>
            <label className="block">
              Height above take-off (m)
              <input
                type="number"
                min={1}
                className="mt-1 w-full rounded-md border border-stone-300 bg-transparent px-2 py-1 dark:border-stone-700"
                value={draft.heightM}
                onChange={(e) => update({ heightM: Math.max(0, Number(e.target.value) || 0) })}
              />
            </label>
            <label className="block">
              Speed (m/s)
              <input
                type="number"
                min={1}
                className="mt-1 w-full rounded-md border border-stone-300 bg-transparent px-2 py-1 dark:border-stone-700"
                value={draft.speedMps}
                onChange={(e) => update({ speedMps: Math.max(0, Number(e.target.value) || 0) })}
              />
            </label>
            <label className="block">
              From
              <input type="datetime-local" className="mt-1 w-full rounded-md border border-stone-300 bg-transparent px-2 py-1 dark:border-stone-700" value={draft.start} onChange={(e) => update({ start: e.target.value })} />
            </label>
            <label className="block">
              To
              <input type="datetime-local" className="mt-1 w-full rounded-md border border-stone-300 bg-transparent px-2 py-1 dark:border-stone-700" value={draft.end} onChange={(e) => update({ end: e.target.value })} />
            </label>
            {hasPermits && (
              <label className="col-span-2 block">
                Permit
                <select className="mt-1 w-full rounded-md border border-stone-300 bg-transparent px-2 py-1 dark:border-stone-700" value={draft.permit} onChange={(e) => update({ permit: e.target.value })}>
                  <option value="">None (green zone)</option>
                  {choices.map((p) => (
                    <option key={p.primary_key} value={p.primary_key}>
                      {p.primary_key} · {String(p.properties.status)} · {String(p.properties.zone ?? "")} · up to {String(p.properties.ceilingM ?? "?")} m
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        </Card>

        <Card title="Checks">
          <ul className="space-y-1 text-sm">
            {checks.map((c) => (
              <li key={c.label} className="flex items-baseline gap-2">
                <Badge tone={c.ok === null ? "stone" : c.ok ? "green" : "red"}>{c.ok === null ? "n/a" : c.ok ? "ok" : "no"}</Badge>
                <span className="font-medium">{c.label}</span>
                <span className="text-stone-500">{c.detail}</span>
              </li>
            ))}
          </ul>
          <p className="mt-2 text-xs text-stone-500">
            These checks help the planner; the pre-flight gate decides. Heights are above the take-off point.
          </p>
        </Card>
      </div>

      <Card title="Use it">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            kind="secondary"
            disabled={draft.route.length < 2 && draft.area.length < 3}
            onClick={() => download(`${file}.plan`, `${JSON.stringify(toQgcPlan(draft), null, 2)}\n`, "application/json")}
          >
            Download .plan (QGroundControl)
          </Button>
          <Button kind="secondary" disabled={draft.route.length < 2 && draft.area.length < 3} onClick={() => download(`${file}.kml`, toKml(draft, draft.name), "application/vnd.google-earth.kml+xml")}>
            Download .kml
          </Button>
          {planFlight && (
            <Button disabled={blocked} onClick={() => setRecording((r) => !r)} aria-expanded={recording}>
              {recording ? "Cancel" : "Record as a planned flight"}
            </Button>
          )}
          {blocked && planFlight && <span className="text-xs text-stone-500">Fix the failing checks to record it.</span>}
        </div>
        <p className="mt-2 text-xs text-stone-500">
          The .plan file holds the route as a mission (take off at the green waypoint, fly the rest at {draft.heightM} m, return to launch) and the area as an
          inclusion fence. Open it in QGroundControl and check it there before loading anything.
        </p>
        {recording && planFlight && (
          <div className="mt-3">
            <ParamForm schema={planFlight.parameters} fixed={fixed} submitLabel={planFlight.requires_approval ? "Request" : "Plan flight"} busy={busy} onSubmit={record} />
          </div>
        )}
        <div className="mt-2 space-y-2">
          <ErrorBox error={error} />
          {result && (
            <p role="status" className="text-sm">
              {result.status === 202 ? (
                <>
                  <Badge tone="amber">awaiting approval</Badge> Sent to the{" "}
                  <Link className="underline" to="/approvals">
                    approval queue
                  </Link>
                  .
                </>
              ) : (
                <>
                  <Badge tone="green">planned</Badge>{" "}
                  {typeof result.execution.parameters.flightId === "string" && (
                    <Link className="underline" to={`/flights/${encodeURIComponent(result.execution.parameters.flightId)}`}>
                      open {result.execution.parameters.flightId}
                    </Link>
                  )}
                </>
              )}
            </p>
          )}
        </div>
      </Card>
    </div>
  );
}
