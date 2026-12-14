import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AlgorithmPicker } from "../components/AlgorithmPicker";
import { cellKey, constraintsSet, perTables, plainConstraints, rowNames, splitKinds } from "../lib/constraints";
import { groupOptions } from "../lib/algorithms";

const opt = (extra: Record<string, unknown> = {}) => ({ type: "integer", default: 1, ...extra });
const properties: Record<string, Record<string, unknown>> = {
  route_search: opt({ type: "string", title: "Route search", "x-main": true }),
  max_metal: opt({ title: "Highest metal", "x-main": true }),
  power_mode: opt({ type: "string", title: "Power mode", "x-main": true, "x-section": "Power", "x-group": "Power" }),
  ...Object.fromEntries(Array.from({ length: 10 }, (_, i) => [`knob_${i}`, opt({ title: `Knob ${i}` })])),
  "constraints.defaults.top_wire.min_width": opt({ type: "number", title: "Min width", "x-kind": "constraint", "x-group": "Defaults" }),
  "constraints.defaults.relays.min_width": opt({ type: "number", title: "Relay min width", "x-kind": "constraint", "x-group": "Defaults" }),
  "constraints.floorplan.halo": opt({ type: "number", title: "Halo", "x-kind": "constraint", "x-group": "Floorplan" }),
  "constraints.nets.*.top_wire.width": opt({ type: "number", title: "Wire width", "x-kind": "constraint", "x-per": "nets", "x-field": "top_wire.width", "x-group": "Per nets" }),
  "constraints.nets.*.top_wire.layer": opt({ type: "string", title: "Wire layer", "x-kind": "constraint", "x-per": "nets", "x-field": "top_wire.layer", "x-group": "Per nets" }),
  "constraints.nets.*.shield": opt({ type: "boolean", title: "Shield", "x-kind": "constraint", "x-per": "nets", "x-field": "shield", "x-group": "Per nets" }),
};
const alg = {
  name: "ATLAS_ROUTER", label: "ATLAS_ROUTER", description: "", available: true, default: true,
  options_schema: { type: "object", properties, "x-prefixed": true },
};

function Harness() {
  const [params, setParams] = useState<Record<string, unknown>>({ router: alg.name });
  return (
    <>
      <AlgorithmPicker field="router" backend="analace-kernel" algorithms={[alg]} params={params} onChange={setParams} />
      <pre data-testid="params">{JSON.stringify(params)}</pre>
    </>
  );
}
const sent = () => (JSON.parse(screen.getByTestId("params").textContent!) as { options?: Record<string, unknown> }).options ?? {};

describe("constraints lib", () => {
  it("splits options from constraints and builds one table per collection", () => {
    const k = splitKinds(alg.options_schema);
    expect(k.constraints).toHaveLength(6);
    expect(k.options).toHaveLength(13);
    expect(plainConstraints(alg.options_schema, k.constraints)).toHaveLength(3);
    const [t] = perTables(alg.options_schema, k.constraints);
    expect(t!.scope).toBe("nets");
    expect(t!.columns.map((c) => c.field)).toEqual(["top_wire.width", "top_wire.layer", "shield"]);
    expect(cellKey(t!.columns[0]!, "vout")).toBe("constraints.nets.vout.top_wire.width");
    const v = { "constraints.nets.vout.top_wire.width": 0.5, "constraints.nets.vin.shield": true, "constraints.nets.vout.top_wire.layer": "M3", "other": 1 };
    expect(rowNames(t!, v)).toEqual(["vout", "vin"]);
    expect(constraintsSet(v, alg.options_schema, k.constraints)).toBe(3);
  });
  it("opens the main options group and folds the rest", () => {
    const groups = groupOptions({ type: "object", properties: Object.fromEntries(splitKinds(alg.options_schema).options.map((k) => [k, properties[k]!])) })!;
    expect(groups[0]).toMatchObject({ id: "main", open: true });
    expect(groups[0]!.keys).toEqual(["route_search", "max_metal", "power_mode"]);
    expect(groups.slice(1).every((g) => !g.open)).toBe(true);
  });
});

describe("router with options and constraints", () => {
  it("shows the main options open, a collapsed Constraints section with groups, and per-net rows", async () => {
    render(<Harness />);
    const main = screen.getByTestId("optgroup-main");
    expect(main).toHaveAttribute("open");
    expect(within(main).getByText("Route search")).toBeInTheDocument();
    const cons = screen.getByTestId("constraints-router");
    expect(cons).not.toHaveAttribute("open");
    expect(within(cons).getByText("(6)")).toBeInTheDocument();
    // constraints are not among the options
    expect(within(main).queryByText("Min width")).toBeNull();
    expect(within(cons).getByTestId("optgroup-c:Defaults")).toBeInTheDocument();
    expect(within(cons).getByTestId("optgroup-c:Floorplan")).toBeInTheDocument();

    // a per-net table: add a net, set its width, a choice and a flag
    await userEvent.click(within(cons).getByText(/Per nets/));
    await userEvent.type(screen.getByLabelText("new nets name"), "vout");
    await userEvent.click(screen.getByRole("button", { name: /Add row/ }));
    expect(screen.getByTestId("per-row-vout")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("vout Wire width"), "0.5");
    await userEvent.selectOptions(screen.getByLabelText("vout Shield"), "true");
    expect(sent()).toEqual({ "router.constraints.nets.vout.top_wire.width": 0.5, "router.constraints.nets.vout.shield": true });
    await userEvent.click(screen.getByLabelText("remove vout"));
    expect(sent()).toEqual({});
  });

  it("refuses a net name with a dot and filters the constraints", async () => {
    render(<Harness />);
    const cons = screen.getByTestId("constraints-router");
    await userEvent.click(within(cons).getByText(/Per nets/));
    await userEvent.type(screen.getByLabelText("new nets name"), "a.b");
    expect(screen.getByRole("alert")).toHaveTextContent(/no dots/);
    expect(screen.getByRole("button", { name: /Add row/ })).toBeDisabled();
  });
});
