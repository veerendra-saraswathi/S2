// What every MapLibre map in the Workshop shares: the worker, the base tiles and the marker
// images. Imported only by lazily loaded pages, so MapLibre stays out of the first bundle.

import "maplibre-gl/dist/maplibre-gl.css";

import * as maplibregl from "maplibre-gl";
// MapLibre runs its tile work in a module worker that it locates relative to its own file,
// which Vite's bundling moves. Let Vite build the worker and tell MapLibre where it is.
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";

maplibregl.setWorkerUrl(workerUrl);

export { maplibregl };

// Raster tiles: OpenStreetMap by default (fine for development; see its tile usage policy),
// or any XYZ source through VITE_MAP_TILES.
export const TILES = import.meta.env.VITE_MAP_TILES ?? "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
export const ATTRIBUTION = import.meta.env.VITE_MAP_ATTRIBUTION ?? "© OpenStreetMap contributors";
export const HYDERABAD: [number, number] = [78.38, 17.44];

export function baseStyle(): maplibregl.StyleSpecification {
  return {
    version: 8,
    sources: { base: { type: "raster", tiles: [TILES], tileSize: 256, attribution: ATTRIBUTION } },
    layers: [{ id: "base", type: "raster", source: "base" }],
  };
}

// Markers, drawn as signed-distance images so a layer can tint them.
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

/** Add "arrow" (points north; turn it by heading) and "dot" to a map. False if the canvas is unavailable. */
export function addMarkerImages(map: maplibregl.Map): boolean {
  const arrow = icon((g) => {
    g.beginPath();
    g.moveTo(16, 2);
    g.lineTo(28, 29);
    g.lineTo(16, 22);
    g.lineTo(4, 29);
    g.closePath();
    g.fill();
  });
  const dot = icon((g) => {
    g.beginPath();
    g.arc(16, 16, 9, 0, 2 * Math.PI);
    g.fill();
  });
  if (!arrow || !dot) return false;
  map.addImage("arrow", arrow, { sdf: true });
  map.addImage("dot", dot, { sdf: true });
  return true;
}
