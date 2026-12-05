// The operations map in 3D: permits and planned areas as volumes up to their ceilings, live
// drones at their height with a drop line to the ground and their last minutes as a trail.
// It reads only; nothing here reaches a vehicle.
//
// The globe is a smooth ellipsoid (no terrain), so heights are drawn above the take-off
// point, not above sea level. Base imagery is the same XYZ tiles as the 2D map; Cesium ion
// (which needs an account) is not used.

import "../components/cesiumBase";
import "cesium/Build/Cesium/Widgets/widgets.css";

import * as Cesium from "cesium";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { Empty, ErrorBox, Loading } from "../components/ui";
import { useAuth } from "../lib/auth";
import { describeFix, STALE_AFTER_S } from "../lib/geo";
import { toSamples, type Sample } from "../lib/replay";
import { heightOf, toVolumes, trail3d, type Volume } from "../lib/scene3d";
import { ATTRIBUTION, HYDERABAD, TILES } from "../lib/tiles";
import { useMapData } from "../lib/useMapData";
import { useResource } from "../lib/useResource";

Cesium.Ion.defaultAccessToken = "";

const TRAIL_MS = 5 * 60_000;
const HEIGHTS_REFRESH_MS = 5_000;
/** At most this many live drones get a height reading and a trail per round. */
const DETAIL_LIMIT = 25;

const color = (css: string, alpha = 1) => Cesium.Color.fromCssColorString(css).withAlpha(alpha);
const link = (objectType: string, key: string) =>
  objectType === "Flight" ? `/flights/${encodeURIComponent(key)}` : `/objects/${encodeURIComponent(objectType)}/${encodeURIComponent(key)}`;

export function Map3DPage() {
  const { api } = useAuth();
  const navigate = useNavigate();
  const { types, mapped, objects, live, stored, features } = useMapData(api);

  // Volumes: every polygon of every mapped type, up to its ceiling if the type has one.
  const volumes = useMemo<Volume[]>(
    () => (objects.data ?? []).flatMap(({ type, objects: list }) => toVolumes(type, list, stored)),
    [objects.data, stored],
  );
  const [todayOnly, setTodayOnly] = useState(false);
  const shownVolumes = useMemo(() => volumes.filter((v) => !todayOnly || v.current !== false), [volumes, todayOnly]);

  // Live drones: their height above take-off and their recent trail.
  const fresh = features.filter((f) => f.properties.live && !f.properties.stale).slice(0, DETAIL_LIMIT);
  const freshKey = fresh.map((f) => `${f.properties.objectType}/${f.properties.key}`).join(",");
  const detail = useResource(
    fresh.length ? `3d-detail:${freshKey}` : null,
    async () => {
      const now = Date.now();
      const entries = await Promise.all(
        fresh.map(async ({ properties: p }) => {
          const [height, positions] = await Promise.all([
            api
              .timeseries(p.objectType, p.key, "relativeAltitude", { start: new Date(now - 30_000).toISOString(), limit: 1 })
              .then((t) => t.points.at(-1)?.value ?? null)
              .catch(() => null),
            api
              .positions(p.objectType, p.key, { start: new Date(now - TRAIL_MS).toISOString(), limit: 3000 })
              .then((r) => toSamples(r.points))
              .catch(() => [] as Sample[]),
          ]);
          return [`${p.objectType}/${p.key}`, { height, trail: positions }] as const;
        }),
      );
      return new Map(entries);
    },
    HEIGHTS_REFRESH_MS,
  );

  const container = useRef<HTMLDivElement>(null);
  const viewer = useRef<Cesium.Viewer | null>(null);
  const layers = useRef<{ volumes: Cesium.CustomDataSource; drones: Cesium.CustomDataSource } | null>(null);
  const [viewerError, setViewerError] = useState<string>();
  const flown = useRef(false);

  useEffect(() => {
    if (!container.current || viewer.current) return;
    try {
      const instance = new Cesium.Viewer(container.current, {
        baseLayer: new Cesium.ImageryLayer(new Cesium.UrlTemplateImageryProvider({ url: TILES, credit: ATTRIBUTION, maximumLevel: 19 })),
        terrainProvider: new Cesium.EllipsoidTerrainProvider(),
        baseLayerPicker: false,
        geocoder: false,
        timeline: false,
        animation: false,
        navigationHelpButton: false,
        fullscreenButton: false,
        infoBox: false,
        sceneModePicker: true,
        homeButton: true,
      });
      instance.scene.globe.depthTestAgainstTerrain = false;
      instance.camera.setView({
        destination: Cesium.Cartesian3.fromDegrees(HYDERABAD[0] - 0.02, HYDERABAD[1] - 0.06, 4000),
        orientation: { heading: Cesium.Math.toRadians(20), pitch: Cesium.Math.toRadians(-35), roll: 0 },
      });
      const volumesSource = new Cesium.CustomDataSource("volumes");
      const dronesSource = new Cesium.CustomDataSource("drones");
      void instance.dataSources.add(volumesSource);
      void instance.dataSources.add(dronesSource);
      layers.current = { volumes: volumesSource, drones: dronesSource };
      // Click anything to open its page.
      instance.selectedEntityChanged.addEventListener((entity?: Cesium.Entity) => {
        const to = entity?.properties?.link?.getValue(Cesium.JulianDate.now()) as string | undefined;
        if (to) navigate(to);
      });
      viewer.current = instance;
    } catch (err) {
      setViewerError(err instanceof Error ? err.message : String(err));
    }
    return () => {
      viewer.current?.destroy();
      viewer.current = null;
      layers.current = null;
    };
  }, [navigate]);

  // Volumes: rebuilt when the record changes.
  useEffect(() => {
    const source = layers.current?.volumes;
    if (!source) return;
    source.entities.removeAll();
    for (const v of shownVolumes) {
      v.rings.forEach((ring, i) => {
        const strong = v.current === true;
        source.entities.add({
          id: `${v.objectType}/${v.key}/${i}`,
          name: v.title,
          properties: { link: link(v.objectType, v.key) },
          polygon: {
            hierarchy: new Cesium.PolygonHierarchy(Cesium.Cartesian3.fromDegreesArray(ring.flat())),
            height: 0,
            extrudedHeight: v.ceilingM ?? undefined,
            material: color(v.color, v.ceilingM ? (strong ? 0.22 : 0.1) : strong ? 0.3 : 0.15),
            outline: true,
            outlineColor: color(v.color, strong ? 0.9 : 0.45),
          },
        });
      });
    }
  }, [shownVolumes]);

  // Drones: rebuilt on every fix.
  useEffect(() => {
    const source = layers.current?.drones;
    if (!source) return;
    source.entities.removeAll();
    for (const f of features) {
      const p = f.properties;
      if (!p.live || f.geometry.type !== "Point") continue;
      const [lon, lat] = f.geometry.coordinates as [number, number];
      const d = detail.data?.get(`${p.objectType}/${p.key}`);
      const { heightM } = heightOf(d?.height ?? null, p.altM, d?.trail ?? []);
      const tint = color(p.color, p.stale ? 0.4 : 1);
      source.entities.add({
        id: `${p.objectType}/${p.key}`,
        name: p.title,
        properties: { link: link(p.objectType, p.key) },
        position: Cesium.Cartesian3.fromDegrees(lon, lat, heightM),
        point: { pixelSize: 12, color: tint, outlineColor: Cesium.Color.WHITE, outlineWidth: 2 },
        label: {
          text: `${p.title} · ${Math.round(heightM)} m`,
          font: "12px sans-serif",
          fillColor: Cesium.Color.BLACK,
          showBackground: true,
          backgroundColor: color("#ffffff", 0.8),
          pixelOffset: new Cesium.Cartesian2(0, -18),
          distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 20_000),
        },
      });
      // A drop line to the ground, to read the height against the map.
      source.entities.add({
        polyline: {
          positions: Cesium.Cartesian3.fromDegreesArrayHeights([lon, lat, 0, lon, lat, heightM]),
          width: 1,
          material: new Cesium.PolylineDashMaterialProperty({ color: tint }),
        },
      });
      const trail = d && d.trail.length > 1 ? trail3d(d.trail) : [];
      if (trail.length > 1) {
        source.entities.add({
          polyline: { positions: Cesium.Cartesian3.fromDegreesArrayHeights(trail.flat()), width: 3, material: color("#dc2626", p.stale ? 0.4 : 0.9) },
        });
      }
    }
  }, [features, detail.data]);

  // Once there is something to see, go to it: the live drones if any, else the areas.
  useEffect(() => {
    const instance = viewer.current;
    if (!instance || flown.current) return;
    const drones = features.filter((f) => f.properties.live && f.geometry.type === "Point").map((f) => f.geometry.coordinates as [number, number]);
    const points = drones.length ? drones : shownVolumes.flatMap((v) => v.rings.flat());
    if (!points.length) return;
    flown.current = true;
    const sphere = Cesium.BoundingSphere.fromPoints(points.map(([lon, lat]) => Cesium.Cartesian3.fromDegrees(lon, lat, 0)));
    instance.camera.flyToBoundingSphere(sphere, {
      duration: 0,
      offset: new Cesium.HeadingPitchRange(Cesium.Math.toRadians(20), Cesium.Math.toRadians(-30), Math.max(sphere.radius * 4, 1500)),
    });
  }, [features, shownVolumes]);

  const liveRows = features.filter((f) => f.properties.live).sort((a, b) => a.properties.title.localeCompare(b.properties.title));

  return (
    <div className="space-y-3">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">Map in 3D</h1>
          <p className="text-sm text-stone-500">
            Permits and planned areas rise to their ceilings; live drones sit at their height above take-off, with a dashed line to the
            ground and their last {TRAIL_MS / 60_000} minutes in red. They fade after {STALE_AFTER_S} s without a fix. Click anything to
            open it. This view only shows; it sends nothing to any vehicle.
          </p>
        </div>
        <div className="flex items-center gap-3 text-sm">
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={todayOnly} onChange={(e) => setTodayOnly(e.target.checked)} />
            Today&apos;s areas only
          </label>
          <Link to="/map" className="hover:underline">
            2D map
          </Link>
        </div>
      </header>
      <ErrorBox error={types.error ?? objects.error ?? live.error ?? (viewerError ? new Error(`The 3D view could not start: ${viewerError}`) : undefined)} />
      {types.loading && !types.data && <Loading />}
      {types.data && mapped.length === 0 && <Empty>No object type has a position property.</Empty>}
      <div ref={container} className="h-[70vh] w-full overflow-hidden rounded-xl border border-stone-200 dark:border-stone-800" role="region" aria-label="3D map" />
      <p className="text-xs text-stone-500">
        {shownVolumes.length} area(s), {liveRows.length} live · heights are above take-off on a smooth globe (no terrain)
      </p>
      {liveRows.length > 0 && (
        <ul aria-label="Live objects" className="text-sm">
          {liveRows.map(({ properties: p }) => {
            const d = detail.data?.get(`${p.objectType}/${p.key}`);
            const { heightM, source } = heightOf(d?.height ?? null, p.altM, d?.trail ?? []);
            return (
              <li key={`${p.objectType}/${p.key}`} className={p.stale ? "text-stone-400" : undefined}>
                <Link to={link(p.objectType, p.key)} className="font-medium hover:underline">
                  {p.title}
                </Link>{" "}
                · {source === "unknown" ? "height unknown" : `${Math.round(heightM)} m above take-off${source === "trail" ? " (from its trail)" : ""}`} ·{" "}
                {describeFix(p)}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
