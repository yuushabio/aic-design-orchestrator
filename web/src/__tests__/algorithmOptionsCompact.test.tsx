import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AlgorithmPicker } from "../components/AlgorithmPicker";
import { ATLAS_ROUTER } from "./aiclFixture";

// the AICL router schema, with the constraint fields grouped the way the kernel backend marks them
const schema = {
  ...ATLAS_ROUTER.options_schema,
  properties: {
    ...ATLAS_ROUTER.options_schema.properties,
    "constraints.min_space": { type: "number", default: 0.21, title: "Min space", description: "Spacing limit (um)", "x-group": "Constraints" },
    "constraints.min_width": { type: "number", default: 0.2, title: "Min width", "x-group": "Constraints" },
  },
};
const alg = { ...ATLAS_ROUTER, options_schema: schema };

function Harness() {
  const [params, setParams] = useState<Record<string, unknown>>({ router: alg.name });
  return (
    <>
      <AlgorithmPicker field="router" backend="aicl" algorithms={[alg]} params={params} onChange={setParams} />
      <pre data-testid="params">{JSON.stringify(params)}</pre>
    </>
  );
}
const params = () => JSON.parse(screen.getByTestId("params").textContent!) as Record<string, unknown>;

describe("a long algorithm option list", () => {
  it("shows the constraint group collapsed, the options as grid cells with tooltips, and a filter box", () => {
    render(<Harness />);
    const constraints = screen.getByTestId("optgroup-g:Constraints") as HTMLDetailsElement;
    expect(constraints.open).toBe(false);
    expect(constraints).toHaveTextContent("Constraints");
    expect(screen.getByLabelText("filter options")).toBeInTheDocument();
    const general = screen.getByTestId("optgroup-general");
    expect(within(general).getAllByTestId(/^field-/).length).toBeGreaterThan(1);
    expect(within(general).getAllByRole("img", { name: /^help:/ }).length).toBeGreaterThan(0);
  });

  it("filters across the groups and opens what matches", async () => {
    render(<Harness />);
    await userEvent.type(screen.getByLabelText("filter options"), "min space");
    const c = screen.getByTestId("optgroup-g:Constraints") as HTMLDetailsElement;
    expect(c.open).toBe(true);
    expect(within(c).getAllByTestId(/^field-/)).toHaveLength(1);
    expect(screen.queryByTestId("optgroup-general")).not.toBeInTheDocument();
  });

  it("marks a changed value, keeps the request keys flat and resets it", async () => {
    render(<Harness />);
    await userEvent.click(within(screen.getByTestId("optgroup-g:Constraints")).getByText("Constraints"));
    const input = screen.getByLabelText("Min space");
    await userEvent.clear(input);
    await userEvent.type(input, "0.3");
    expect(params()).toEqual({ router: "ATLAS_ROUTER", options: { "router.constraints.min_space": 0.3 } });
    expect(screen.getByTestId("field-constraints.min_space")).toHaveAttribute("data-changed", "true");
    await userEvent.click(screen.getByTestId("reset-all"));
    expect(params()).toEqual({ router: "ATLAS_ROUTER" });
  });
});
