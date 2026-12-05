// What the 2D and 3D maps both read: every type with a position, its objects, and the
// newest fixes of the types that report positions live.

import { useMemo } from "react";

import type { Api } from "./api";
import { toFeatures, withLive } from "./geo";
import { geoProperty } from "./ontology";
import type { ObjectType, OntologyObject } from "./types";
import { useResource } from "./useResource";

export const LIVE_REFRESH_MS = 2_000;
export const OBJECTS_REFRESH_MS = 10_000;

export function useMapData(api: Api) {
  const types = useResource("object-types", () => api.objectTypes());
  const mapped = useMemo(() => (types.data ?? []).filter((t) => t.status !== "deprecated" && geoProperty(t)), [types.data]);
  const names = mapped.map((t) => t.api_name).join(",");

  const objects = useResource(
    mapped.length ? `map:${names}` : null,
    async () => {
      const lists = await Promise.allSettled(mapped.map((t) => api.objects(t.api_name, { limit: 1000 })));
      // A type the caller is not cleared for answers 404: it is simply not on the map.
      return mapped.flatMap((type, i) => {
        const list = lists[i];
        return list.status === "fulfilled" ? [{ type, objects: list.value }] : [];
      }) as { type: ObjectType; objects: OntologyObject[] }[];
    },
    OBJECTS_REFRESH_MS,
  );
  // Every type's newest fixes, polled. A type without a telemetry store or without
  // readable positions answers an error; it is simply not live.
  const live = useResource(
    mapped.length ? `live:${names}` : null,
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
  const stored = useMemo(() => (objects.data ?? []).flatMap(({ type, objects: list }) => toFeatures(type, list)), [objects.data]);
  const features = useMemo(
    () => (live.data ?? []).reduce((all, { type, latest }) => withLive(all, type, latest), stored),
    [stored, live.data],
  );
  return { types, mapped, objects, live, stored, features };
}
