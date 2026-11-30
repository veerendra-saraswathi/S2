// One flight's geometry on a map: the permit's area, the planned area and the track flown.
// Loaded lazily (FlightPage), like the main map, so MapLibre stays out of the first bundle.

import "maplibre-gl/dist/maplibre-gl.css";

import * as maplibregl from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import { useEffect, useRef, useState } from "react";

import { AREA_COLORS, type AreaLayer } from "../lib/compliance";
import { bounds, type Feature } from "../lib/geo";
import { ErrorBox } from "./ui";

const TILES = import.meta.env.VITE_MAP_TILES ?? "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const ATTRIBUTION = import.meta.env.VITE_MAP_ATTRIBUTION ?? "© OpenStreetMap contributors";

maplibregl.setWorkerUrl(workerUrl);

function collection(layers: AreaLayer[], kind: AreaLayer["kind"]) {
  return {
    type: "FeatureCollection" as const,
    features: layers.filter((l) => l.kind === kind).map((l) => ({ type: "Feature" as const, geometry: l.geometry, properties: { label: l.label } })),
  };
}

export default function AreaMap({ layers }: { layers: AreaLayer[] }) {
  const container = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (!container.current) return;
    let instance: maplibregl.Map;
    try {
      instance = new maplibregl.Map({
        container: container.current,
        center: [78.35, 17.44],
        zoom: 15,
        style: {
          version: 8,
          sources: { base: { type: "raster", tiles: [TILES], tileSize: 256, attribution: ATTRIBUTION } },
          layers: [{ id: "base", type: "raster", source: "base" }],
        },
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return;
    }
    instance.addControl(new maplibregl.NavigationControl(), "top-right");
    instance.on("load", () => {
      const data = (kind: AreaLayer["kind"]) => collection(layers, kind) as Parameters<maplibregl.GeoJSONSource["setData"]>[0];
      instance.addSource("permit", { type: "geojson", data: data("permit") });
      instance.addSource("planned", { type: "geojson", data: data("planned") });
      instance.addSource("track", { type: "geojson", data: data("track") });
      instance.addLayer({ id: "permit", type: "line", source: "permit", paint: { "line-color": AREA_COLORS.permit, "line-width": 2, "line-dasharray": [3, 2] } });
      instance.addLayer({ id: "planned-fill", type: "fill", source: "planned", paint: { "fill-color": AREA_COLORS.planned, "fill-opacity": 0.12 } });
      instance.addLayer({ id: "planned", type: "line", source: "planned", paint: { "line-color": AREA_COLORS.planned, "line-width": 2 } });
      instance.addLayer({ id: "track", type: "line", source: "track", paint: { "line-color": AREA_COLORS.track, "line-width": 3 } });
      const box = bounds(layers.map((l) => ({ type: "Feature", geometry: l.geometry, properties: {} }) as unknown as Feature));
      if (box) instance.fitBounds(box, { padding: 40, maxZoom: 18, duration: 0 });
    });
    return () => instance.remove();
  }, [layers]);

  return (
    <div className="space-y-2">
      <ErrorBox error={error ? new Error(`The map could not start: ${error}`) : undefined} />
      <div ref={container} className="h-80 w-full overflow-hidden rounded-lg border border-stone-200 dark:border-stone-800" role="region" aria-label="Flight areas and track" />
    </div>
  );
}
