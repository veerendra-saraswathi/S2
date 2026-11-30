import { screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ActionExecution, OntologyObject } from "../lib/types";
import { fakeApi, renderPage } from "../test/fixtures";
import { AircraftPage } from "./AircraftPage";
import { FlightPage } from "./FlightPage";

// MapLibre needs WebGL, which jsdom lacks: stand the map in with its list of layers.
vi.mock("../components/AreaMap", () => ({
  default: ({ layers }: { layers: { label: string }[] }) => <p>map of {layers.map((l) => l.label).join(", ")}</p>,
}));

const obj = (object_type: string, primary_key: string, properties: Record<string, unknown>): OntologyObject => ({
  object_type,
  primary_key,
  properties,
  version: 1,
  created_at: "2026-11-30T00:00:00Z",
  updated_at: "2026-11-30T00:00:00Z",
});

const day = (offset: number) => new Date(Date.now() + offset * 86_400_000).toISOString().slice(0, 10);

const DRONE = obj("CommercialDrone", "DRN-0002", { callSign: "Garuda-2", model: "X8-Inspector", status: "READY" });
const SQUARE = { type: "Polygon", coordinates: [[[78.348, 17.439], [78.351, 17.439], [78.351, 17.442], [78.348, 17.442], [78.348, 17.439]]] };
const FLIGHT = obj("Flight", "FLT-DEMO-0007", {
  purpose: "SITL sortie",
  status: "FLOWN",
  commercial: true,
  plannedZone: "YELLOW",
  plannedStart: "2026-11-30T12:05:28Z",
  plannedEnd: "2026-11-30T13:05:28Z",
  plannedCeilingM: 60,
  plannedArea: SQUARE,
  takeoffAt: "2026-11-30T12:05:33.546Z",
  landedAt: "2026-11-30T12:07:21.146Z",
  maxAltitudeM: 30.1,
  statusNote: "Closed from telemetry. It went outside its authorisation; see its occurrence.",
});

function aircraftApi(links: Record<string, OntologyObject[]>) {
  return fakeApi({
    object: vi.fn(async () => DRONE),
    linked: vi.fn(async (_type: string, key: string, link: string) => (link === "anomalies" ? (links[`anomalies:${key}`] ?? []) : (links[link] ?? []))),
  });
}

describe("an aircraft's compliance page", () => {
  it("shows what is valid, what expires next, and what the gate will refuse on", async () => {
    const api = aircraftApi({
      registrations: [obj("AircraftRegistration", "REG-DRN-0002", { uin: "UA-DEMO-0002", category: "SMALL", status: "ACTIVE" })],
      typeCertificates: [obj("TypeCertificate", "TC-DEMO-X8", { model: "X8-Inspector", validUntil: day(12) })],
      insurancePolicies: [obj("InsurancePolicy", "POL-OLD", { insurer: "Demo", validUntil: day(-3) }), obj("InsurancePolicy", "POL-NEW", { insurer: "Demo", validUntil: day(200) })],
      maintenanceRecords: [obj("MaintenanceRecord", "MX-1", { kind: "INSPECTION", doneOn: day(-5) })],
      subsystems: [obj("Subsystem", "SUB-NAV", { name: "Navigation", kind: "NAVIGATION" })],
      "anomalies:SUB-NAV": [obj("Anomaly", "ANM-1", { status: "OPEN" })],
      flights: [FLIGHT],
    });
    renderPage(<AircraftPage />, { api, path: "/aircraft/:key", route: "/aircraft/DRN-0002" });

    expect(await screen.findByRole("heading", { name: "Garuda-2" })).toBeInTheDocument();
    const glance = screen.getByRole("list", { name: "At a glance" });
    expect(within(glance).getByText(/Next to expire/)).toHaveTextContent("Type certificate TC-DEMO-X8, expires in 12 days");
    expect(within(glance).getByText(/1 lapsed: Insurance POL-OLD/)).toBeInTheDocument();
    expect(within(glance).getByText(/1 open anomaly\(ies\) on flight-critical subsystems/)).toBeInTheDocument();
    expect(within(glance).queryByText(/No active registration/)).not.toBeInTheDocument();

    expect(screen.getByText("UA-DEMO-0002")).toBeInTheDocument();
    const insurance = screen.getByRole("list", { name: "Insurance" });
    expect(within(insurance).getByText(/lapsed 3 days ago/)).toBeInTheDocument();
    expect(within(insurance).getByText(/valid in 200 days/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "FLT-DEMO-0007" })).toHaveAttribute("href", "/flights/FLT-DEMO-0007");
  });

  it("says plainly when the gate will refuse every flight", async () => {
    renderPage(<AircraftPage />, { api: aircraftApi({}), path: "/aircraft/:key", route: "/aircraft/DRN-0002" });
    const glance = await screen.findByRole("list", { name: "At a glance" });
    expect(within(glance).getByText(/No active registration: the gate refuses every flight \(IN-REG-1\)/)).toBeInTheDocument();
    expect(within(glance).getByText(/No inspection within 90 days/)).toBeInTheDocument();
    expect(within(glance).getByText("Nothing on record expires.")).toBeInTheDocument();
  });
});

describe("a flight's page", () => {
  const CLOSE: ActionExecution = {
    id: "e-close",
    action: "closeFlightWithExceedance",
    action_type_version: 1,
    status: "succeeded",
    parameters: { flightId: FLIGHT.primary_key },
    actor_type: "user",
    actor_id: "operator",
    on_behalf_of: null,
    rationale: null,
    approved_by: null,
    policy_decision_id: null,
    error: null,
    created_at: "2026-11-30T12:07:40Z",
    completed_at: "2026-11-30T12:07:40Z",
    writebacks: [],
  };

  it("sets the plan beside what was flown, with its areas, track, occurrence and decisions", async () => {
    const links: Record<string, OntologyObject[]> = {
      flownBy: [DRONE],
      pilotedBy: [obj("RemotePilot", "PLT-DEMO-1", { status: "ACTIVE" })],
      flewBuild: [obj("SoftwareBuild", "BLD-FC-2026.11.4", { status: "CLEARED_FOR_FLIGHT" })],
      authorisedBy: [obj("FlightAuthorisation", "AUTH-FLT-DEMO-0007", { status: "GRANTED", area: SQUARE, permissionRef: "DEMO-AUTH" })],
      tracks: [obj("FlightTrack", "TRK-FLT-DEMO-0007", { pointCount: 1001, path: { type: "LineString", coordinates: [[78.3489, 17.4401], [78.3498, 17.441]] } })],
      occurrences: [obj("Occurrence", "OCC-FLT-DEMO-0007-1", { severity: "INCIDENT", summary: "its track left its planned area" })],
    };
    const api = fakeApi({
      object: vi.fn(async () => FLIGHT),
      linked: vi.fn(async (_t: string, _k: string, link: string) => links[link] ?? []),
      executions: vi.fn(async () => [CLOSE]),
    });
    renderPage(<FlightPage />, { api, path: "/flights/:key", route: "/flights/FLT-DEMO-0007" });

    expect(await screen.findByRole("heading", { name: "SITL sortie" })).toBeInTheDocument();
    expect(api.executions).toHaveBeenCalledWith({ param: { flightId: "FLT-DEMO-0007" }, limit: 100 });
    expect(screen.getByRole("alert")).toHaveTextContent("OCC-FLT-DEMO-0007-1 (INCIDENT): its track left its planned area");

    const table = screen.getByRole("table", { name: "Planned and flown" });
    expect(within(table).getByText("up to 60 m")).toBeInTheDocument();
    expect(within(table).getByText("30.1 m at most")).toBeInTheDocument();

    expect(await screen.findByText("map of Permit AUTH-FLT-DEMO-0007, Planned area, Track TRK-FLT-DEMO-0007")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "DRN-0002" })).toHaveAttribute("href", "/aircraft/DRN-0002");
    expect(screen.getByRole("link", { name: "BLD-FC-2026.11.4" })).toHaveAttribute("href", "/builds/BLD-FC-2026.11.4");
    expect(screen.getByText("TRK-FLT-DEMO-0007 (1001 positions)")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Decisions" })).getByText("closeFlightWithExceedance")).toBeInTheDocument();
  });
});
