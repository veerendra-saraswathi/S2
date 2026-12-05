// Import this before "cesium": it tells Cesium where its workers and assets are served
// (vite.config.ts copies them to /cesium/), and keeps it off Cesium ion, which needs an
// account. Only the 3D view imports it.

declare global {
  interface Window {
    CESIUM_BASE_URL?: string;
  }
}

window.CESIUM_BASE_URL = "/cesium/";

export {};
