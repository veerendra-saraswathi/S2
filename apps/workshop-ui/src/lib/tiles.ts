// Base map tiles for both the 2D map (MapLibre) and the 3D view (Cesium): OpenStreetMap by
// default (fine for development; see its tile usage policy), or any XYZ source through
// VITE_MAP_TILES.

export const TILES = import.meta.env.VITE_MAP_TILES ?? "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
export const ATTRIBUTION = import.meta.env.VITE_MAP_ATTRIBUTION ?? "© OpenStreetMap contributors";
export const HYDERABAD: [number, number] = [78.38, 17.44];
