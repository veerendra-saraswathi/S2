// The generated ontology client (s2-codegen, `make codegen`): typed calls in, S2's
// wire format out, and answers held to the packs it was generated from.

import { describe, expect, it } from "vitest";

import { ContractError, createOntology, httpTransport, PACKS, S2Error, type RequestOptions, type Transport } from "./ontology.gen";

type Call = { method: string; path: string; options?: RequestOptions };

function fake(...replies: unknown[]): Transport & { calls: Call[] } {
  const calls: Call[] = [];
  return {
    calls,
    async request(method, path, options) {
      calls.push({ method, path, options });
      return replies.shift() ?? null;
    },
  };
}

const drone = (properties: Record<string, unknown> = {}) => ({
  object_type: "CommercialDrone",
  primary_key: "DRN-1",
  properties: { droneId: "DRN-1", callSign: "Kestrel", status: "READY", ...properties },
  version: 2,
  created_at: "2026-12-01T10:00:00Z",
  updated_at: "2026-12-02T10:00:00Z",
});

describe("generated ontology client", () => {
  it("names the packs it was generated from", () => {
    expect(PACKS["core-fleet"]).toMatch(/^\d+\.\d+\.\d+$/);
  });

  it("reads a typed object", async () => {
    const t = fake(drone({ position: { type: "Point", coordinates: [77.59, 12.97] } }));
    const d = await createOntology(t).objects.CommercialDrone.get("DRN-1");
    expect(t.calls[0]).toMatchObject({ method: "GET", path: "/v1/objects/CommercialDrone/DRN-1" });
    const status: "READY" | "IN_MISSION" | "GROUNDED" | "MAINTENANCE" = d.properties.status;
    expect(status).toBe("READY");
    expect(d.properties.position?.coordinates).toEqual([77.59, 12.97]);
  });

  it("refuses an answer the packs do not allow", async () => {
    const onto = (reply: unknown) => createOntology(fake(reply)).objects.CommercialDrone;
    await expect(onto(drone({ status: "LOST" })).get("DRN-1")).rejects.toBeInstanceOf(ContractError);
    await expect(onto(drone({ callSign: null })).get("DRN-1")).rejects.toThrow(/callSign: required/);
    await expect(onto({ ...drone(), object_type: "WorkOrder" }).get("DRN-1")).rejects.toThrow(/expected a CommercialDrone/);
  });

  it("follows links both ways and links forward", async () => {
    const mission = { object_type: "InspectionMission", primary_key: "MIS-1", properties: { missionId: "MIS-1", name: "Pylons", status: "ACTIVE" },
      version: 1, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" };
    const t = fake([mission], [drone()], null);
    const onto = createOntology(t);
    expect((await onto.objects.CommercialDrone.links.assignedTo("DRN-1"))[0].properties.name).toBe("Pylons");
    expect((await onto.objects.InspectionMission.links.assignedDrones("MIS-1"))[0].primary_key).toBe("DRN-1");
    await onto.objects.CommercialDrone.link.assignedTo("DRN/1", "MIS-1");
    expect(t.calls[2]).toEqual({ method: "POST", path: "/v1/objects/CommercialDrone/DRN%2F1/links/assignedTo", options: { body: { target_primary_key: "MIS-1" } } });
  });

  it("applies an action with its rationale and idempotency key", async () => {
    const t = fake({ id: "e1", action: "proposeGrounding", status: "pending_approval", parameters: {}, writebacks: [] });
    const ex = await createOntology(t).actions.proposeGrounding(
      { droneId: "DRN-1", reason: "actuator health below 0.8" },
      { rationale: "from the triage queue", idempotencyKey: "trace-1" },
    );
    expect(ex.status).toBe("pending_approval");
    expect(t.calls[0]).toEqual({
      method: "POST",
      path: "/v1/actions/proposeGrounding/apply",
      options: { body: { parameters: { droneId: "DRN-1", reason: "actuator health below 0.8" }, rationale: "from the triage queue" }, headers: { "Idempotency-Key": "trace-1" } },
    });
  });

  it("patches only what it is given", async () => {
    const t = fake(drone({ status: "GROUNDED" }));
    await createOntology(t).objects.CommercialDrone.patch("DRN-1", { status: "GROUNDED", groundedReason: null });
    expect(t.calls[0].options?.body).toEqual({ properties: { status: "GROUNDED", groundedReason: null } });
  });

  it("turns S2's refusals into S2Error with the policy's reasons", async () => {
    const fetcher = async () =>
      new Response(JSON.stringify({ detail: { message: "refused by policy", reasons: ["drone is armed"] } }), { status: 403 });
    const onto = createOntology(httpTransport({ baseUrl: "http://s2/", token: () => "t", fetch: fetcher as typeof fetch }));
    const err = await onto.actions.groundDrone({ droneId: "DRN-1", reason: "check rotor" }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(S2Error);
    expect((err as S2Error).status).toBe(403);
    expect((err as S2Error).reasons).toEqual(["drone is armed"]);
  });
});
