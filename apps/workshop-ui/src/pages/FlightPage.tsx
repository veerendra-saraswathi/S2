import { lazy, Suspense } from "react";
import { Link, useParams } from "react-router";

import { Badge, Card, Empty, ErrorBox, Loading, stamp, who } from "../components/ui";
import { useAuth } from "../lib/auth";
import { AREA_COLORS, type AreaLayer, planVersusFlown } from "../lib/compliance";
import type { GeoJsonGeometry, OntologyObject } from "../lib/types";
import { replayPath } from "../lib/replay";
import { useResource } from "../lib/useResource";
import { flightTone } from "./AircraftPage";

const AreaMap = lazy(() => import("../components/AreaMap"));

const GATE_ACTIONS = new Set(["planFlight", "attachAuthorisation", "authoriseFlight", "recordTrack", "closeFlight", "closeFlightWithExceedance"]);

/** One flight (flight-compliance pack): its plan beside what was flown, its areas and track, and the gate's decisions. */
export function FlightPage() {
  const { key = "" } = useParams();
  const { api, user } = useAuth();
  const me = user?.profile.sub;
  const linked = (link: string) => () => api.linked("Flight", key, link);
  const flight = useResource(`flight:${key}`, () => api.object("Flight", key), 15_000);
  const aircraft = useResource(`flight-aircraft:${key}`, linked("flownBy"));
  const pilot = useResource(`flight-pilot:${key}`, linked("pilotedBy"));
  const build = useResource(`flight-build:${key}`, linked("flewBuild"));
  const permits = useResource(`flight-permit:${key}`, linked("authorisedBy"));
  const tracks = useResource(`flight-tracks:${key}`, linked("tracks"), 15_000);
  const occurrences = useResource(`flight-occ:${key}`, linked("occurrences"), 15_000);
  const executions = useResource(`flight-exec:${key}`, () => api.executions({ param: { flightId: key }, limit: 100 }), 15_000);

  const all = [flight, aircraft, pilot, build, permits, tracks, occurrences, executions];
  const failure = all.find((r) => r.error)?.error;
  if (failure) {
    return (
      <div className="space-y-4">
        <Breadcrumb title={key} />
        <ErrorBox error={failure} />
      </div>
    );
  }
  if (all.some((r) => !r.data)) return <Loading />;

  const f = flight.data!;
  const p = f.properties;
  const permit = permits.data![0];
  const layers: AreaLayer[] = [
    ...(permit?.properties.area ? [{ kind: "permit" as const, label: `Permit ${permit.primary_key}`, geometry: permit.properties.area as GeoJsonGeometry }] : []),
    ...(p.plannedArea ? [{ kind: "planned" as const, label: "Planned area", geometry: p.plannedArea as GeoJsonGeometry }] : []),
    ...tracks.data!.filter((t) => t.properties.path).map((t) => ({ kind: "track" as const, label: `Track ${t.primary_key}`, geometry: t.properties.path as GeoJsonGeometry })),
  ];
  // Replay what the drone did: from a minute before take-off to a minute after landing, or
  // over the planned window if it has not flown.
  const drone = aircraft.data![0];
  const flewFrom = Date.parse(String(p.takeoffAt ?? p.plannedStart));
  const flewTo = Date.parse(String(p.landedAt ?? p.plannedEnd));
  const replay =
    drone && !Number.isNaN(flewFrom) && !Number.isNaN(flewTo)
      ? replayPath(drone.object_type, drone.primary_key, flewFrom - 60_000, flewTo + 60_000, key)
      : null;
  const decisions = executions.data!.filter((e) => GATE_ACTIONS.has(e.action));

  return (
    <div className="space-y-4">
      <Breadcrumb title={key} />
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">{String(p.purpose ?? key)}</h1>
          <p className="text-sm text-stone-500">
            Flight <span className="font-mono">{key}</span> · {String(p.plannedZone ?? "no")} zone · {p.commercial === false ? "non-commercial" : "commercial"} ·{" "}
            <Link to={`/objects/Flight/${encodeURIComponent(key)}`} className="hover:underline">
              object and actions
            </Link>
          </p>
        </div>
        <Badge tone={flightTone(p.status)}>{String(p.status ?? "")}</Badge>
      </header>
      {p.statusNote ? <p className="text-sm">{String(p.statusNote)}</p> : null}

      {occurrences.data!.length > 0 && (
        <div role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950 dark:text-red-200">
          {occurrences.data!.map((o) => (
            <div key={o.primary_key}>
              <Link to={`/objects/Occurrence/${encodeURIComponent(o.primary_key)}`} className="font-mono font-medium hover:underline">
                {o.primary_key}
              </Link>{" "}
              ({String(o.properties.severity ?? "")}): {String(o.properties.summary ?? "")}
            </div>
          ))}
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Card title="Planned and flown">
            <table className="w-full text-left text-sm" aria-label="Planned and flown">
              <thead className="text-xs text-stone-500">
                <tr>
                  <th className="py-1 font-medium" />
                  <th className="py-1 font-medium">Planned</th>
                  <th className="py-1 font-medium">Flown</th>
                  <th className="py-1 font-medium" />
                </tr>
              </thead>
              <tbody>
                {planVersusFlown(f).map((row) => (
                  <tr key={row.label} className="border-t border-stone-100 dark:border-stone-800">
                    <td className="py-1 text-stone-500">{row.label}</td>
                    <td className="py-1">{row.planned}</td>
                    <td className="py-1">{row.flown}</td>
                    <td className="py-1">{row.within === null ? null : <Badge tone={row.within ? "green" : "red"}>{row.within ? "inside" : "outside"}</Badge>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>

          <Card
            title="Areas and track"
            actions={
              replay && (
                <Link to={replay} className="text-sm hover:underline">
                  Replay
                </Link>
              )
            }
          >
            {layers.length === 0 ? (
              <Empty>No area or track on record.</Empty>
            ) : (
              <>
                <Suspense fallback={<Loading label="Loading the map…" />}>
                  <AreaMap layers={layers} />
                </Suspense>
                <ul className="mt-2 flex flex-wrap gap-4 text-xs" aria-label="Map key">
                  {layers.map((l) => (
                    <li key={l.label} className="flex items-center gap-1.5">
                      <span aria-hidden="true" className="h-1 w-4 rounded" style={{ background: AREA_COLORS[l.kind] }} />
                      {l.label}
                    </li>
                  ))}
                </ul>
                <p className="mt-1 text-xs text-stone-500">Whether the track stayed inside is PostGIS's answer at closing; the map only draws it.</p>
              </>
            )}
          </Card>

          <Card title="Decisions">
            {decisions.length === 0 ? (
              <Empty>No actions on this flight yet.</Empty>
            ) : (
              <ol className="space-y-1 text-sm" aria-label="Decisions">
                {[...decisions].reverse().map((e) => (
                  <li key={e.id}>
                    <span className="font-medium">{e.action}</span> <Badge tone={e.status === "succeeded" ? "green" : e.status === "pending_approval" ? "amber" : "red"}>{e.status}</Badge>{" "}
                    <span className="text-stone-500">
                      {stamp(e.created_at)} by {who(e.actor_type, e.actor_id, me)}
                    </span>
                  </li>
                ))}
              </ol>
            )}
            <p className="mt-2 text-xs text-stone-500">Refusals are not executions: an auditor finds them, with every reason, in the audit log.</p>
          </Card>
        </div>

        <div className="space-y-4">
          <Card title="Record">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
              <dt className="text-stone-500">Aircraft</dt>
              <dd>
                <Linked objects={aircraft.data!} path={(k) => `/aircraft/${encodeURIComponent(k)}`} />
              </dd>
              <dt className="text-stone-500">Pilot</dt>
              <dd>
                <Linked objects={pilot.data!} path={(k) => `/objects/RemotePilot/${encodeURIComponent(k)}`} />
              </dd>
              <dt className="text-stone-500">Build</dt>
              <dd>
                <Linked objects={build.data!} path={(k) => `/builds/${encodeURIComponent(k)}`} />
              </dd>
              <dt className="text-stone-500">Permit</dt>
              <dd>
                {permit ? (
                  <>
                    <Linked objects={[permit]} path={(k) => `/objects/FlightAuthorisation/${encodeURIComponent(k)}`} /> {String(permit.properties.status ?? "")}
                    {permit.properties.permissionRef ? <div className="text-xs text-stone-500">ref {String(permit.properties.permissionRef)}</div> : null}
                  </>
                ) : (
                  "none (green zone)"
                )}
              </dd>
              <dt className="text-stone-500">Track</dt>
              <dd>
                {tracks.data!.length ? `${tracks.data!.map((t) => `${t.primary_key} (${String(t.properties.pointCount ?? "?")} positions)`).join(", ")}` : "not recorded"}
              </dd>
            </dl>
          </Card>
        </div>
      </div>
    </div>
  );
}

function Linked({ objects, path }: { objects: OntologyObject[]; path: (key: string) => string }) {
  if (objects.length === 0) return <>—</>;
  return (
    <>
      {objects.map((o) => (
        <Link key={o.primary_key} to={path(o.primary_key)} className="font-mono hover:underline">
          {o.primary_key}
        </Link>
      ))}
    </>
  );
}

function Breadcrumb({ title }: { title: string }) {
  return (
    <nav className="text-sm text-stone-500">
      <Link to="/types/Flight" className="hover:underline">
        Flight
      </Link>{" "}
      / {title}
    </nav>
  );
}
