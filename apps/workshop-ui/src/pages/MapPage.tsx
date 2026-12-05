import "maplibre-gl/dist/maplibre-gl.css";

import * as maplibregl from "maplibre-gl";
// MapLibre runs its tile work in a module worker that it locates relative to its own file,
// which Vite's bundling moves. Let Vite build the worker and tell MapLibre where it is.
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { Badge, Empty, ErrorBox, Loading, statusTone } from "../components/ui";
import { flightAlerts, reportingAlerts, sortAlerts, worstByObject, type FlightContext } from "../lib/alerts";
import { useAuth } from "../lib/auth";
import { bounds, describeFix, STALE_AFTER_S, toFeatures, withLive, type Feature } from "../lib/geo";
import { geoProperty } from "../lib/ontology";
import { useResource } from "../lib/useResource";

// Raster tiles: OpenStreetMap by default (fine for development; see its tile usage policy),
// or any XYZ source through VITE_MAP_TILES.
const TILES = import.meta.env.VITE_MAP_TILES ?? "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const ATTRIBUTION = import.meta.env.VITE_MAP_ATTRIBUTION ?? "© OpenStreetMap contributors";
const HYDERABAD: [number, number] = [78.38, 17.44];

maplibregl.setWorkerUrl(workerUrl);

// The live layer's markers, drawn once as signed-distance images so the type's colour can tint them.
const ICON_PX = 32;
function icon(draw: (g: CanvasRenderingContext2D) => void): ImageData | null {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = ICON_PX;
  const g = canvas.getContext("2d");
  if (!g) return null;
  g.fillStyle = "#000";
  draw(g);
  return g.getImageData(0, 0, ICON_PX, ICON_PX);
}
const ARROW = () =>
  icon((g) => {
    // Points up (north); MapLibre turns it by the heading.
    g.beginPath();
    g.moveTo(16, 2);
    g.lineTo(28, 29);
    g.lineTo(16, 22);
    g.lineTo(4, 29);
    g.closePath();
    g.fill();
  });
const DOT = () =>
  icon((g) => {
    g.beginPath();
    g.arc(16, 16, 9, 0, 2 * Math.PI);
    g.fill();
  });

const LIVE_REFRESH_MS = 2_000;
const CLICKABLE = ["shapes-fill", "shapes-line", "objects", "live"];
const ALERT_REFRESH_MS = 5_000;
/** At most this many live objects are checked against their flights per round. */
const ALERT_CHECK_LIMIT = 25;
const ALERT_COLORS = { breach: "#dc2626", warning: "#d97706" } as const;
const HIDDEN_KEY = "workshop.map.hidden";

// Dim what has a time window that misses today (an old flight, a lapsed permit).
const DIMMED: maplibregl.ExpressionSpecification = ["==", ["get", "current"], false];
const IS_POLYGON: maplibregl.ExpressionSpecification = ["match", ["geometry-type"], ["Polygon", "MultiPolygon"], true, false];
const IS_POINT: maplibregl.ExpressionSpecification = ["match", ["geometry-type"], ["Point", "MultiPoint"], true, false];

function loadHidden(): Set<string> {
  try {
    return new Set(JSON.parse(localStorage.getItem(HIDDEN_KEY) ?? "[]") as string[]);
  } catch {
    return new Set();
  }
}

export function MapPage() {
  const { api } = useAuth();
  const navigate = useNavigate();
  const types = useResource("object-types", () => api.objectTypes());
  const mapped = (types.data ?? []).filter((t) => t.status !== "deprecated" && geoProperty(t));
  const objects = useResource(
    mapped.length ? `map:${mapped.map((t) => t.api_name).join(",")}` : null,
    async () => {
      const lists = await Promise.allSettled(mapped.map((t) => api.objects(t.api_name, { limit: 1000 })));
      // A type the caller is not cleared for answers 404: it is simply not on the map.
      return mapped.flatMap((t, i) => {
        const list = lists[i];
        return list.status === "fulfilled" ? toFeatures(t, list.value) : [];
      });
    },
    10_000,
  );
  // The live layer: every type's newest fixes, polled. A type without a telemetry store or
  // without readable positions answers an error; it is simply not live.
  const live = useResource(
    mapped.length ? `live:${mapped.map((t) => t.api_name).join(",")}` : null,
    async () => {
      // Only point positions are tracked live; shapes (areas, tracks) are records, not fixes.
      const tracked = mapped.filter((t) => t.properties.some((p) => p.data_type === "geopoint" && p.status !== "deprecated"));
      const answers = await Promise.allSettled(tracked.map((t) => api.latestPositions(t.api_name)));
      return tracked.flatMap((t, i) => {
        const answer = answers[i];
        return answer.status === "fulfilled" ? [{ type: t, latest: answer.value }] : [];
      });
    },
    LIVE_REFRESH_MS,
  );
  const features = useMemo(
    () => (live.data ?? []).reduce((all, { type, latest }) => withLive(all, type, latest), objects.data ?? []),
    [objects.data, live.data],
  );
  // What the reader chose to see: types switched off in the legend, and "today only".
  const [hidden, setHidden] = useState<Set<string>>(loadHidden);
  const [todayOnly, setTodayOnly] = useState(false);
  const toggle = (name: string) =>
    setHidden((was) => {
      const next = new Set(was);
      if (!next.delete(name)) next.add(name);
      localStorage.setItem(HIDDEN_KEY, JSON.stringify([...next]));
      return next;
    });
  const shown = useMemo(
    () => features.filter((f) => !hidden.has(f.properties.objectType) && !(todayOnly && f.properties.current === false)),
    [features, hidden, todayOnly],
  );
  // Alerts: each fresh live object against its flights, their permits and its height.
  // Only with a flight record to check against (S1.a's flight-compliance pack).
  const hasFlights = (types.data ?? []).some((t) => t.api_name === "Flight");
  const fresh = features.filter((f) => f.properties.live && !f.properties.stale).slice(0, ALERT_CHECK_LIMIT);
  const freshKey = fresh.map((f) => `${f.properties.objectType}/${f.properties.key}`).join(",");
  const contexts = useResource(
    hasFlights && fresh.length ? `alerts:${freshKey}` : null,
    async () => {
      const since = new Date(Date.now() - 30_000).toISOString();
      const entries = await Promise.all(
        fresh.map(async ({ properties: p }) => {
          const [flights, height] = await Promise.all([
            api.linked(p.objectType, p.key, "flights").catch(() => []),
            api
              .timeseries(p.objectType, p.key, "relativeAltitude", { start: since, limit: 1 })
              .then((t) => t.points.at(-1)?.value ?? null)
              .catch(() => null),
          ]);
          const today = new Date().toDateString();
          const relevant = flights.filter((f) => new Date(String(f.properties.plannedStart)).toDateString() === today);
          const permits = Object.fromEntries(
            await Promise.all(
              relevant.map(async (f) => [f.primary_key, (await api.linked("Flight", f.primary_key, "authorisedBy").catch(() => []))[0]] as const),
            ),
          );
          const context: FlightContext = { heightM: height, flights: relevant, permits };
          return [`${p.objectType}/${p.key}`, context] as const;
        }),
      );
      return new Map(entries);
    },
    ALERT_REFRESH_MS,
  );
  const alerts = useMemo(
    () =>
      sortAlerts(
        features.flatMap((f) => {
          const context = contexts.data?.get(`${f.properties.objectType}/${f.properties.key}`);
          return [...reportingAlerts(f), ...(context ? flightAlerts(f, context) : [])];
        }),
      ),
    [features, contexts.data],
  );
  const worst = useMemo(() => worstByObject(alerts), [alerts]);
  const drawn = useMemo(
    () =>
      shown.map((f) => {
        const alert = worst.get(`${f.properties.objectType}/${f.properties.key}`);
        return alert ? { ...f, properties: { ...f.properties, alert } } : f;
      }),
    [shown, worst],
  );

  const liveRows = shown
    .filter((f) => f.properties.live)
    .sort((a, b) => a.properties.title.localeCompare(b.properties.title));

  const container = useRef<HTMLDivElement>(null);
  const map = useRef<maplibregl.Map | null>(null);
  const [mapError, setMapError] = useState<string>();
  const fitted = useRef(false);

  useEffect(() => {
    if (!container.current || map.current) return;
    try {
      const instance = new maplibregl.Map({
        container: container.current,
        center: HYDERABAD,
        zoom: 11,
        style: {
          version: 8,
          sources: { base: { type: "raster", tiles: [TILES], tileSize: 256, attribution: ATTRIBUTION } },
          layers: [{ id: "base", type: "raster", source: "base" }],
        },
      });
      instance.addControl(new maplibregl.NavigationControl(), "top-right");
      instance.on("load", () => {
        instance.addSource("objects", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
        // Areas (permits, planned areas) under lines (tracks, outlines) under points.
        instance.addLayer({
          id: "shapes-fill",
          type: "fill",
          source: "objects",
          filter: IS_POLYGON,
          paint: {
            "fill-color": ["get", "color"],
            "fill-opacity": ["case", DIMMED, 0.04, ["==", ["get", "current"], true], 0.22, 0.1],
          },
        });
        instance.addLayer({
          id: "shapes-line",
          type: "line",
          source: "objects",
          filter: ["!", IS_POINT],
          layout: { "line-join": "round", "line-cap": "round" },
          paint: {
            "line-color": ["get", "color"],
            "line-width": ["case", ["==", ["get", "current"], true], 3.5, 2],
            "line-opacity": ["case", DIMMED, 0.35, 0.9],
          },
        });
        instance.addLayer({
          id: "objects",
          type: "circle",
          source: "objects",
          filter: ["all", ["!", ["has", "live"]], IS_POINT],
          paint: {
            "circle-opacity": ["case", DIMMED, 0.35, 1],
            "circle-stroke-opacity": ["case", DIMMED, 0.35, 1],
            "circle-radius": 7,
            "circle-color": ["get", "color"],
            "circle-stroke-width": ["match", ["get", "status"], "GROUNDED", 3, 1.5],
            "circle-stroke-color": ["match", ["get", "status"], "GROUNDED", "#dc2626", "#ffffff"],
          },
        });
        // A ring around anything with an alert, under its marker: red for a breach, amber for a warning.
        instance.addLayer({
          id: "alert-ring",
          type: "circle",
          source: "objects",
          filter: ["all", ["has", "alert"], IS_POINT],
          paint: {
            "circle-radius": 15,
            "circle-color": "rgba(0,0,0,0)",
            "circle-stroke-width": 3,
            "circle-stroke-color": ["match", ["get", "alert"], "breach", ALERT_COLORS.breach, ALERT_COLORS.warning],
          },
        });
        const arrow = ARROW();
        const dot = DOT();
        if (arrow && dot) {
          instance.addImage("live-arrow", arrow, { sdf: true });
          instance.addImage("live-dot", dot, { sdf: true });
          instance.addLayer({
            id: "live",
            type: "symbol",
            source: "objects",
            filter: ["has", "live"],
            layout: {
              "icon-image": ["case", ["get", "hasHeading"], "live-arrow", "live-dot"],
              "icon-size": 0.9,
              "icon-rotate": ["get", "heading"],
              "icon-rotation-alignment": "map",
              "icon-allow-overlap": true,
            },
            paint: {
              "icon-color": ["get", "color"],
              "icon-halo-color": ["match", ["get", "status"], "GROUNDED", "#dc2626", "#ffffff"],
              "icon-halo-width": 2,
              "icon-opacity": ["case", ["get", "stale"], 0.35, 1],
            },
          });
        }
        instance.on("click", CLICKABLE, (event: maplibregl.MapLayerMouseEvent) => {
          const feature = event.features?.[0];
          if (feature) {
            const { objectType, key } = feature.properties as Feature["properties"];
            navigate(`/objects/${objectType}/${encodeURIComponent(key)}`);
          }
        });
        const hover = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 10 });
        instance.on("mousemove", CLICKABLE, (event: maplibregl.MapLayerMouseEvent) => {
          const feature = event.features?.[0];
          if (!feature) return;
          const properties = feature.properties as Feature["properties"];
          const fix = properties.live ? describeFix(properties) : "";
          instance.getCanvas().style.cursor = "pointer";
          hover
            .setLngLat(event.lngLat)
            .setText([properties.title, properties.status, fix].filter(Boolean).join(" · "))
            .addTo(instance);
        });
        instance.on("mouseleave", CLICKABLE, () => {
          instance.getCanvas().style.cursor = "";
          hover.remove();
        });
      });
      map.current = instance;
    } catch (err) {
      setMapError(err instanceof Error ? err.message : String(err));
    }
    return () => {
      map.current?.remove();
      map.current = null;
    };
  }, [navigate]);

  useEffect(() => {
    const instance = map.current;
    if (!instance || (!objects.data && !live.data)) return;
    const apply = () => {
      const source = instance.getSource("objects") as maplibregl.GeoJSONSource | undefined;
      source?.setData({ type: "FeatureCollection", features: drawn } as Parameters<maplibregl.GeoJSONSource["setData"]>[0]);
      const box = bounds(features);
      if (box && !fitted.current) {
        instance.fitBounds(box, { padding: 60, maxZoom: 14, duration: 0 });
        fitted.current = true;
      }
    };
    if (instance.isStyleLoaded() && instance.getSource("objects")) apply();
    else instance.once("load", apply);
  }, [features, drawn, objects.data, live.data]);

  return (
    <div className="space-y-3">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">Map</h1>
          <p className="text-sm text-stone-500">
            Every object with a position. Arrows are live, pointing where each is heading; they fade after {STALE_AFTER_S} s without a
            fix. Areas and tracks whose time window touches today are drawn bold; other days are faded. Click anything to open it.
            Grounded drones have a red ring. This map only shows; it sends nothing to any vehicle.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-xs" role="group" aria-label="Layers">
          {mapped.map((t) => {
            const on = !hidden.has(t.api_name);
            return (
              <button
                key={t.api_name}
                type="button"
                aria-pressed={on}
                onClick={() => toggle(t.api_name)}
                title={on ? `Hide ${t.display_name}` : `Show ${t.display_name}`}
                className={`flex items-center gap-1.5 rounded-full border px-2 py-0.5 ${on ? "border-stone-300 dark:border-stone-700" : "border-dashed border-stone-300 text-stone-400 dark:border-stone-700"}`}
              >
                <span aria-hidden="true" className="size-2.5 rounded-full" style={{ background: on ? (t.ui.color ?? "#78716c") : "transparent", border: `1px solid ${t.ui.color ?? "#78716c"}` }} />
                {t.display_name}
              </button>
            );
          })}
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={todayOnly} onChange={(e) => setTodayOnly(e.target.checked)} />
            Today only
          </label>
        </div>
      </header>
      <ErrorBox error={types.error ?? objects.error ?? live.error ?? (mapError ? new Error(`The map could not start: ${mapError}`) : undefined)} />
      {types.loading && !types.data && <Loading />}
      {types.data && mapped.length === 0 && <Empty>No object type has a position property.</Empty>}
      <div ref={container} className="h-[70vh] w-full overflow-hidden rounded-xl border border-stone-200 dark:border-stone-800" aria-label="Map of objects" role="region" />
      {(objects.data || live.data) && (
        <p className="text-xs text-stone-500">
          {shown.length} of {features.length} object(s) shown, {liveRows.length} live · positions refreshed every {LIVE_REFRESH_MS / 1000} s
        </p>
      )}
      {hasFlights && (
        <section aria-label="Alerts" className="space-y-1">
          <h2 className="text-sm font-semibold">
            Alerts {alerts.length > 0 && <span className="font-normal text-stone-500">({alerts.length})</span>}
          </h2>
          {alerts.length === 0 ? (
            <p className="text-xs text-stone-500">
              None. Each live drone is checked every {ALERT_REFRESH_MS / 1000} s: still reporting, flying only within a flight planned for
              now, that flight authorised, inside its planned area and its permit's area and window, and below the lower ceiling.
              Height is the autopilot&apos;s height above take-off.
            </p>
          ) : (
            <ul className="divide-y divide-stone-100 text-sm dark:divide-stone-800">
              {alerts.map((a) => (
                <li key={`${a.objectType}/${a.key}/${a.code}`} className="flex flex-wrap items-baseline gap-2 py-1">
                  <Badge tone={a.severity === "breach" ? "red" : "amber"}>{a.severity === "breach" ? "Breach" : "Warning"}</Badge>
                  <Link to={`/objects/${a.objectType}/${encodeURIComponent(a.key)}`} className="font-medium hover:underline">
                    {a.title}
                  </Link>
                  <span>{a.message}</span>
                  {a.flight && (
                    <Link to={`/flights/${encodeURIComponent(a.flight)}`} className="text-xs text-stone-500 hover:underline">
                      open {a.flight}
                    </Link>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {liveRows.length > 0 && (
        <section aria-label="Live objects" className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-stone-500">
              <tr>
                <th className="py-1 pr-3 font-medium">Object</th>
                <th className="py-1 pr-3 font-medium">Status</th>
                <th className="py-1 pr-3 font-medium">Latest fix</th>
              </tr>
            </thead>
            <tbody>
              {liveRows.map(({ properties: p }) => (
                <tr key={`${p.objectType}/${p.key}`} className={p.stale ? "text-stone-400" : undefined}>
                  <td className="py-1 pr-3">
                    <Link to={`/objects/${p.objectType}/${encodeURIComponent(p.key)}`} className="hover:underline">
                      {p.title}
                    </Link>
                  </td>
                  <td className="py-1 pr-3">{p.status ? <Badge tone={statusTone(p.status)}>{p.status}</Badge> : "—"}</td>
                  <td className="py-1 pr-3 tabular-nums">
                    {describeFix(p)}
                    {p.stale && " · not reporting"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
