import { cpSync, createReadStream, existsSync, statSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, extname, join, normalize, resolve } from "node:path";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

// CesiumJS (the 3D view) loads its workers, widgets and assets at run time from
// CESIUM_BASE_URL. Serve them from the package in development and copy them into the build,
// at /cesium/. They are fetched only when the 3D view is opened.
const CESIUM_PATH = "/cesium/";
const CESIUM_PARTS = ["Workers", "Assets", "Widgets", "ThirdParty"];
const TYPES: Record<string, string> = {
  ".js": "text/javascript",
  ".css": "text/css",
  ".json": "application/json",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".svg": "image/svg+xml",
  ".wasm": "application/wasm",
};

function cesiumStatic(): Plugin {
  const root = join(dirname(createRequire(import.meta.url).resolve("cesium/package.json")), "Build", "Cesium");
  let outDir = "dist";
  return {
    name: "cesium-static",
    configResolved(config) {
      outDir = resolve(config.root, config.build.outDir);
    },
    configureServer(server) {
      server.middlewares.use(CESIUM_PATH, (req, res, next) => {
        const path = normalize(decodeURIComponent((req.url ?? "/").split("?")[0]));
        const file = join(root, path);
        if (!file.startsWith(root) || !CESIUM_PARTS.some((part) => path.startsWith(`/${part}/`)) || !existsSync(file) || !statSync(file).isFile()) {
          return next();
        }
        res.setHeader("Content-Type", TYPES[extname(file)] ?? "application/octet-stream");
        createReadStream(file).pipe(res);
      });
    },
    closeBundle() {
      for (const part of CESIUM_PARTS) cpSync(join(root, part), join(outDir, CESIUM_PATH, part), { recursive: true });
    },
  };
}

// The dev server proxies /api to the ontology engine, so the browser talks to one
// origin and the API needs no CORS configuration.
const proxy = {
  "/api": {
    target: process.env.S2_API_URL ?? "http://localhost:8000",
    changeOrigin: true,
    rewrite: (path: string) => path.replace(/^\/api/, ""),
  },
};

export default defineConfig({
  plugins: [react(), tailwindcss(), cesiumStatic()],
  // The map pages are their own chunks (MapLibre, about 1 MB; Cesium, about 4 MB), loaded
  // only when opened.
  build: { chunkSizeWarningLimit: 5000 },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
  },
  server: {
    port: 5173,
    proxy,
  },
  // `vite preview` (the container image) serves the build with the same proxy.
  preview: { port: 5173, proxy },
});
