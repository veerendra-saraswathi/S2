import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { JsonSchema } from "../lib/types";
import { ParamForm } from "./ParamForm";

const SCHEMA = {
  type: "object",
  required: ["flightId", "plannedCeilingM"],
  properties: { flightId: { type: "string", minLength: 1 }, plannedCeilingM: { type: "number" }, plannedArea: { type: "object" } },
} as JsonSchema;

describe("the action form", () => {
  it("sends a fixed object as it is, and shows it as set from the map", async () => {
    const area = { type: "Polygon", coordinates: [[[78.3, 17.4], [78.31, 17.4], [78.31, 17.41], [78.3, 17.4]]] };
    const onSubmit = vi.fn();
    render(<ParamForm schema={SCHEMA} fixed={{ plannedArea: area, plannedCeilingM: 60 }} submitLabel="Plan" onSubmit={onSubmit} />);
    expect(screen.getByLabelText(/Planned Area/)).toHaveValue("set from the map");
    expect(screen.getByLabelText(/Planned Ceiling M/)).toHaveValue("60");
    await userEvent.type(screen.getByLabelText(/Flight Id/), "FLT-9");
    await userEvent.click(screen.getByRole("button", { name: "Plan" }));
    expect(onSubmit).toHaveBeenCalledWith({ flightId: "FLT-9", plannedCeilingM: 60, plannedArea: area });
  });
});
