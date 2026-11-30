import { Link, useParams } from "react-router";

import { Badge, Card, Empty, ErrorBox, Loading, statusTone } from "../components/ui";
import { useAuth } from "../lib/auth";
import {
  activeRegistration,
  expiries,
  inspection,
  INSPECTION_INTERVAL_DAYS,
  nextExpiry,
  openCriticalAnomalies,
  validity,
  validityLabel,
  VALIDITY_TONE,
  type Validity,
} from "../lib/compliance";
import type { OntologyObject } from "../lib/types";
import { useResource } from "../lib/useResource";

/** An aircraft's compliance record (flight-compliance pack): what is valid, and what expires next. */
export function AircraftPage() {
  const { key = "" } = useParams();
  const { api } = useAuth();
  const linked = (link: string) => () => api.linked("CommercialDrone", key, link);
  const drone = useResource(`aircraft:${key}`, () => api.object("CommercialDrone", key), 30_000);
  const registrations = useResource(`aircraft-reg:${key}`, linked("registrations"));
  const certificates = useResource(`aircraft-tc:${key}`, linked("typeCertificates"));
  const insurance = useResource(`aircraft-ins:${key}`, linked("insurancePolicies"));
  const maintenance = useResource(`aircraft-mx:${key}`, linked("maintenanceRecords"));
  const flights = useResource(`aircraft-flights:${key}`, linked("flights"), 30_000);
  const subsystems = useResource(`aircraft-subs:${key}`, async () => {
    const subs = await api.linked("CommercialDrone", key, "subsystems");
    return Promise.all(subs.map(async (subsystem) => ({ subsystem, anomalies: await api.linked("Subsystem", subsystem.primary_key, "anomalies") })));
  });

  const all = [drone, registrations, certificates, insurance, maintenance, flights, subsystems];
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

  const d = drone.data!;
  const registration = activeRegistration(registrations.data!);
  const items = expiries([
    { kind: "Type certificate", objects: certificates.data! },
    { kind: "Insurance", objects: insurance.data! },
  ]);
  const next = nextExpiry(items);
  const lapsed = items.filter((i) => i.validity.state === "lapsed");
  const due = inspection(maintenance.data!);
  const anomalies = openCriticalAnomalies(subsystems.data!);
  const title = String(d.properties.callSign ?? key);

  return (
    <div className="space-y-4">
      <Breadcrumb title={title} />
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">{title}</h1>
          <p className="text-sm text-stone-500">
            Compliance record of <span className="font-mono">{key}</span>
            {d.properties.model ? <> · {String(d.properties.model)}</> : null} ·{" "}
            <Link to={`/objects/CommercialDrone/${encodeURIComponent(key)}`} className="hover:underline">
              object and actions
            </Link>
          </p>
        </div>
        <Badge tone={statusTone(d.properties.status)}>{String(d.properties.status ?? "UNKNOWN")}</Badge>
      </header>

      <Card title="At a glance">
        <ul className="space-y-1 text-sm" aria-label="At a glance">
          <li>
            {next ? (
              <>
                Next to expire: <strong>{next.kind}</strong> <span className="font-mono">{next.key}</span>, {validityLabel(next.validity)} ({next.validUntil})
              </>
            ) : (
              "Nothing on record expires."
            )}
          </li>
          {lapsed.length > 0 && <li className="text-red-700 dark:text-red-400">{lapsed.length} lapsed: {lapsed.map((l) => `${l.kind} ${l.key}`).join(", ")}</li>}
          {!registration && <li className="text-red-700 dark:text-red-400">No active registration: the gate refuses every flight (IN-REG-1).</li>}
          {due.validity.state === "lapsed" && <li className="text-red-700 dark:text-red-400">No inspection within {INSPECTION_INTERVAL_DAYS} days: the gate refuses every flight (IN-MX-1).</li>}
          {anomalies.length > 0 && <li className="text-red-700 dark:text-red-400">{anomalies.length} open anomaly(ies) on flight-critical subsystems (IN-MX-1).</li>}
        </ul>
        <p className="mt-2 text-xs text-stone-500">This page shows the record. The pre-flight gate decides each flight, and its reasons are in the audit log.</p>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Registration">
          {registration ? (
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
              <dt className="text-stone-500">UIN</dt>
              <dd className="font-mono">{String(registration.properties.uin ?? "—")}</dd>
              <dt className="text-stone-500">Category</dt>
              <dd>{String(registration.properties.category ?? "—")}</dd>
              <dt className="text-stone-500">Status</dt>
              <dd>
                <Badge tone="green">ACTIVE</Badge>
              </dd>
            </dl>
          ) : (
            <Empty>{registrations.data!.length ? "No single active registration." : "No registration on record."}</Empty>
          )}
        </Card>

        <Card title="Maintenance">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-stone-500">Last inspection</dt>
            <dd>{due.last ?? "none on record"}</dd>
            <dt className="text-stone-500">Next due by</dt>
            <dd>
              {due.dueBy ?? "—"} <ValidityBadge v={due.validity} />
            </dd>
            <dt className="text-stone-500">Flight-critical anomalies</dt>
            <dd>
              {anomalies.length === 0
                ? "none open"
                : anomalies.map(({ subsystem, anomaly }) => (
                    <div key={anomaly.primary_key}>
                      <Link to={`/objects/Anomaly/${encodeURIComponent(anomaly.primary_key)}`} className="font-mono hover:underline">
                        {anomaly.primary_key}
                      </Link>{" "}
                      on {String(subsystem.properties.name ?? subsystem.primary_key)} ({String(anomaly.properties.status ?? "no status")})
                    </div>
                  ))}
            </dd>
          </dl>
        </Card>

        <ExpiryCard title="Type certificates" objects={certificates.data!} type="TypeCertificate" detail={(o) => `model ${String(o.properties.model ?? "?")}`} />
        <ExpiryCard title="Insurance" objects={insurance.data!} type="InsurancePolicy" detail={(o) => String(o.properties.insurer ?? "")} />
      </div>

      <Card title="Flights">
        {flights.data!.length === 0 ? (
          <Empty>No flights planned.</Empty>
        ) : (
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-stone-500">
              <tr>
                <th className="py-1 font-medium">Flight</th>
                <th className="py-1 font-medium">Purpose</th>
                <th className="py-1 font-medium">Zone</th>
                <th className="py-1 font-medium">Planned start</th>
                <th className="py-1 font-medium">Status</th>
              </tr>
            </thead>
            <tbody>
              {[...flights.data!]
                .sort((a, b) => String(b.properties.plannedStart).localeCompare(String(a.properties.plannedStart)))
                .map((f) => (
                  <tr key={f.primary_key} className="border-t border-stone-100 dark:border-stone-800">
                    <td className="py-1">
                      <Link to={`/flights/${encodeURIComponent(f.primary_key)}`} className="font-mono hover:underline">
                        {f.primary_key}
                      </Link>
                    </td>
                    <td className="py-1">{String(f.properties.purpose ?? "")}</td>
                    <td className="py-1">{String(f.properties.plannedZone ?? "—")}</td>
                    <td className="py-1">{String(f.properties.plannedStart ?? "")}</td>
                    <td className="py-1">
                      <Badge tone={flightTone(f.properties.status)}>{String(f.properties.status ?? "")}</Badge>
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}

export function flightTone(status: unknown): "green" | "amber" | "red" | "blue" | "stone" {
  switch (status) {
    case "AUTHORISED":
      return "green";
    case "PLANNED":
      return "amber";
    case "REFUSED":
      return "red";
    case "FLOWN":
    case "CLOSED":
      return "blue";
    default:
      return "stone";
  }
}

function ValidityBadge({ v }: { v: Validity }) {
  return <Badge tone={VALIDITY_TONE[v.state]}>{validityLabel(v)}</Badge>;
}

function ExpiryCard({ title, objects, type, detail }: { title: string; objects: OntologyObject[]; type: string; detail: (o: OntologyObject) => string }) {
  return (
    <Card title={title}>
      {objects.length === 0 ? (
        <Empty>None on record.</Empty>
      ) : (
        <ul className="space-y-1 text-sm" aria-label={title}>
          {objects.map((o) => (
            <li key={o.primary_key} className="flex flex-wrap items-center justify-between gap-2">
              <span>
                <Link to={`/objects/${type}/${encodeURIComponent(o.primary_key)}`} className="font-mono hover:underline">
                  {o.primary_key}
                </Link>{" "}
                <span className="text-stone-500">{detail(o)}</span>
              </span>
              <span className="text-xs text-stone-500">
                until {String(o.properties.validUntil ?? "?")} <ValidityBadge v={validity(o.properties.validUntil)} />
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function Breadcrumb({ title }: { title: string }) {
  return (
    <nav className="text-sm text-stone-500">
      <Link to="/types/CommercialDrone" className="hover:underline">
        Commercial drone
      </Link>{" "}
      / compliance / {title}
    </nav>
  );
}
