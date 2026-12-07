import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { addMarkerImages, baseStyle, HYDERABAD, maplibregl } from "../components/mapBase";
import { Badge, Empty, ErrorBox, Loading, statusTone } from "../components/ui";
import {
  ALERT_COLORS,
  ALERT_SUBJECT_TYPE,
  ALERT_TYPE,
  alertFeatures,
  mergeAlerts,
  MONITOR_LEASE_TYPE,
  monitorStopped,
  recordedAlert,
  reportingAlerts,
  sortAlerts,
  worstByObject,
} from "../lib/alerts";
import { useAuth } from "../lib/auth";
import { bounds, describeFix, STALE_AFTER_S, type Feature } from "../lib/geo";
import { replayPath } from "../lib/replay";
import type { OntologyObject } from "../lib/types";
import { LIVE_REFRESH_MS, useMapData } from "../lib/useMapData";
import { useResource } from "../lib/useResource";

const CLICKABLE = ["shapes-fill", "shapes-line", "objects", "live"];
const ALERT_REFRESH_MS = 5_000;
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
  const { types, mapped, objects, live, features } = useMapData(api);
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
  // Recorded alerts are drawn from the open ones below, not from every FlightAlert on record.
  const mapFeatures = useMemo(() => features.filter((f) => f.properties.objectType !== ALERT_TYPE), [features]);
  const shown = useMemo(
    () => mapFeatures.filter((f) => !hidden.has(f.properties.objectType) && !(todayOnly && f.properties.current === false)),
    [mapFeatures, hidden, todayOnly],
  );
  // Alerts: the open ones S1.a's flight monitor recorded (FlightAlert objects, read from the
  // triage queues over that type), and any live object that has stopped reporting.
  const hasAlerts = (types.data ?? []).some((t) => t.api_name === ALERT_TYPE);
  const queues = useResource(hasAlerts ? "alert-queues" : null, async () => {
    const all = await api.triageQueues();
    const over = (type: string) => all.filter((q) => q.rule.object_type === type).map((q) => q.rule.api_name);
    return { alerts: over(ALERT_TYPE), lease: over(MONITOR_LEASE_TYPE) };
  });
  const recorded = useResource(
    queues.data?.alerts.length ? `alerts:${queues.data.alerts.join(",")}` : null,
    async () => {
      const answers = await Promise.all((queues.data?.alerts ?? []).map((name) => api.triageQueue(name)));
      const byKey = new Map<string, OntologyObject>();
      for (const queue of answers) for (const item of queue.items ?? []) byKey.set(item.object.primary_key, item.object);
      return [...byKey.values()];
    },
    ALERT_REFRESH_MS,
  );
  // Whether anything is recording alerts at all: a queue over the monitor's lease lists it
  // once it has lapsed.
  const stopped = useResource(
    queues.data?.lease.length ? `lease:${queues.data.lease.join(",")}` : null,
    async () => {
      const answers = await Promise.all((queues.data?.lease ?? []).map((name) => api.triageQueue(name)));
      return monitorStopped(answers.flatMap((queue) => (queue.items ?? []).map((item) => item.object)));
    },
    ALERT_REFRESH_MS,
  );
  const titles = useMemo(
    () => new Map(mapFeatures.filter((f) => f.properties.objectType === ALERT_SUBJECT_TYPE).map((f) => [f.properties.key, f.properties.title])),
    [mapFeatures],
  );
  const alerts = useMemo(
    () => sortAlerts(mergeAlerts((recorded.data ?? []).map((a) => recordedAlert(a, titles)), mapFeatures.flatMap(reportingAlerts))),
    [recorded.data, titles, mapFeatures],
  );
  const worst = useMemo(() => worstByObject(alerts), [alerts]);
  const drawn = useMemo(
    () => [
      ...shown.map((f) => {
        const alert = worst.get(`${f.properties.objectType}/${f.properties.key}`);
        return alert ? { ...f, properties: { ...f.properties, alert } } : f;
      }),
      // Each open alert, where it began.
      ...(hidden.has(ALERT_TYPE) ? [] : alertFeatures(recorded.data ?? [])),
    ],
    [shown, worst, hidden, recorded.data],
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
        style: baseStyle(),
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
        if (addMarkerImages(instance)) {
          instance.addLayer({
            id: "live",
            type: "symbol",
            source: "objects",
            filter: ["has", "live"],
            layout: {
              "icon-image": ["case", ["get", "hasHeading"], "arrow", "dot"],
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
      const box = bounds(mapFeatures);
      if (box && !fitted.current) {
        instance.fitBounds(box, { padding: 60, maxZoom: 14, duration: 0 });
        fitted.current = true;
      }
    };
    if (instance.isStyleLoaded() && instance.getSource("objects")) apply();
    else instance.once("load", apply);
  }, [mapFeatures, drawn, objects.data, live.data]);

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
          <Link to="/map/3d" className="text-sm hover:underline">
            3D view
          </Link>
          <Link to="/plan" className="text-sm hover:underline">
            Plan a flight
          </Link>
        </div>
      </header>
      <ErrorBox error={types.error ?? objects.error ?? live.error ?? recorded.error ?? (mapError ? new Error(`The map could not start: ${mapError}`) : undefined)} />
      {types.loading && !types.data && <Loading />}
      {types.data && mapped.length === 0 && <Empty>No object type has a position property.</Empty>}
      <div ref={container} className="h-[70vh] w-full overflow-hidden rounded-xl border border-stone-200 dark:border-stone-800" aria-label="Map of objects" role="region" />
      {(objects.data || live.data) && (
        <p className="text-xs text-stone-500">
          {shown.length} of {mapFeatures.length} object(s) shown, {liveRows.length} live · positions refreshed every {LIVE_REFRESH_MS / 1000} s
        </p>
      )}
      {hasAlerts && (
        <section aria-label="Alerts" className="space-y-1">
          <h2 className="text-sm font-semibold">
            Alerts {alerts.length > 0 && <span className="font-normal text-stone-500">({alerts.length})</span>}
          </h2>
          {stopped.data && (
            <p role="status" className="flex flex-wrap items-baseline gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm dark:border-red-900 dark:bg-red-950">
              <Badge tone="red">Monitor stopped</Badge>
              <span>
                {stopped.data.lastRan
                  ? `The flight monitor has not run since ${new Date(stopped.data.lastRan).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
                  : "The flight monitor is not running"}
                , so no new alerts are being recorded. Drones not reporting are still shown. Start it with <code>make monitor</code> in S1.a.
              </span>
            </p>
          )}
          {alerts.length === 0 && stopped.data ? null : alerts.length === 0 ? (
            <p className="text-xs text-stone-500">
              None open. S1.a&apos;s flight monitor checks each live drone every few seconds: still reporting, flying only within a flight
              planned for now, that flight authorised, inside its planned area and its permit&apos;s area and window, and below the lower
              ceiling, by the autopilot&apos;s height above take-off. What it finds is recorded as a flight alert, listed here until it
              ends; acknowledge one in Triage.
            </p>
          ) : (
            <ul className="divide-y divide-stone-100 text-sm dark:divide-stone-800">
              {alerts.map((a) => (
                <li key={a.id ?? `${a.objectType}/${a.key}/${a.code}`} className="flex flex-wrap items-baseline gap-2 py-1">
                  <Badge tone={a.severity === "breach" ? "red" : "amber"}>{a.severity === "breach" ? "Breach" : "Warning"}</Badge>
                  <Link to={`/objects/${a.objectType}/${encodeURIComponent(a.key)}`} className="font-medium hover:underline">
                    {a.title}
                  </Link>
                  <span>{a.message}</span>
                  {a.since && <span className="text-xs text-stone-500 tabular-nums">since {new Date(a.since).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>}
                  {a.acknowledged && <Badge tone="stone">Acknowledged</Badge>}
                  {a.id && (
                    <Link to={`/objects/${ALERT_TYPE}/${encodeURIComponent(a.id)}`} className="text-xs text-stone-500 hover:underline">
                      alert
                    </Link>
                  )}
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
                <th className="py-1 pr-3 font-medium">
                  <span className="sr-only">Replay</span>
                </th>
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
                  <td className="py-1 pr-3 text-xs">
                    <Link to={replayPath(p.objectType, p.key, Date.now() - 10 * 60_000, Date.now())} className="text-stone-500 hover:underline">
                      Replay last 10 min
                    </Link>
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
