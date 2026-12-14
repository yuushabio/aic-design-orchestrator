import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SchemaForm } from "../components/SchemaForm";
import { countChanged, filterParams, groupName, isChanged, layoutParams } from "../lib/schemaGroups";
import type { JsonSchema } from "../api/types";

const p = (name: string, schema: Record<string, unknown> = {}, required = false) => ({ name, required, kind: "number" as const, schema });

// a long schema like the kernel router's: loose essentials, "Trunks" and constraint groups, plumbing
const props: Record<string, JsonSchema> = {
  flatten: { type: "boolean", default: true, title: "Flatten terminals", description: "Route flat." },
  seed: { type: "integer", default: 7, title: "Seed", description: "Base seed." },
  label: { type: "string", title: "Label" },
  out_dir: { type: "string", title: "Out dir" },
};
for (let i = 0; i < 6; i++) props[`trunk_${i}`] = { type: "integer", default: i, title: `Trunk ${i}`, "x-group": "Trunks" };
for (let i = 0; i < 4; i++) props[`constraints.c${i}`] = { type: "number", default: 1, title: `Constraint ${i}`, description: "Spacing limit", "x-group": "Constraints" };
props["legacy"] = { type: "string", title: "Legacy", "x-section": "Old section" };
const schema: JsonSchema = { type: "object", properties: props };

describe("schema grouping", () => {
  it("reads x-group, falling back to x-section", () => {
    expect(groupName({ "x-group": "A" })).toBe("A");
    expect(groupName({ "x-section": "B" })).toBe("B");
    expect(groupName({})).toBeNull();
  });

  it("puts ungrouped fields first, named groups in order, plumbing under Advanced last, required fields never grouped", () => {
    const l = layoutParams([
      p("a"), p("g1", { "x-group": "G" }), p("req", { "x-group": "G" }, true), p("out_dir"), p("x", { "x-advanced": true }), p("g2", { "x-group": "G" }),
    ]);
    expect(l.essential.map((x) => x.name)).toEqual(["req", "a"]);
    expect(l.groups.map((g) => [g.name, g.items.map((x) => x.name)])).toEqual([["G", ["g1", "g2"]], ["Advanced", ["out_dir", "x"]]]);
  });

  it("filters by name, title, description and group", () => {
    const items = [p("steps", { title: "Annealing steps" }), p("seed", { description: "Base random seed" }), p("c1", { "x-group": "Constraints" })];
    expect(filterParams(items, "").length).toBe(3);
    expect(filterParams(items, "anneal").map((x) => x.name)).toEqual(["steps"]);
    expect(filterParams(items, "RANDOM seed").map((x) => x.name)).toEqual(["seed"]);
    expect(filterParams(items, "constraints").map((x) => x.name)).toEqual(["c1"]);
    expect(filterParams(items, "nothing")).toEqual([]);
  });

  it("marks a value as changed only when it differs from the default", () => {
    expect(isChanged(undefined, { default: 1 })).toBe(false);
    expect(isChanged(1, { default: 1 })).toBe(false);
    expect(isChanged(2, { default: 1 })).toBe(true);
    expect(isChanged("x", {})).toBe(true);
    expect(isChanged([], {})).toBe(false);
    expect(countChanged({ a: 2, b: 1 }, [p("a", { default: 1 }), p("b", { default: 1 }), p("c")])).toBe(1);
  });
});

function Harness({ onValue }: { onValue?: (v: Record<string, unknown>) => void }) {
  const [v, setV] = useState<Record<string, unknown>>({});
  return (
    <>
      <SchemaForm schema={schema} value={v} onChange={(n) => { setV(n); onValue?.(n); }} advanced />
      <pre data-testid="value">{JSON.stringify(v)}</pre>
    </>
  );
}

describe("the compact form of a long schema", () => {
  it("shows the essentials open and the groups collapsed, with a filter box", () => {
    render(<Harness />);
    expect(screen.getByTestId("compact-form")).toBeInTheDocument();
    expect(screen.getByLabelText("filter options")).toBeInTheDocument(); // 15 fields > 12
    expect(screen.getByTestId("field-flatten")).toBeInTheDocument();
    for (const g of ["Trunks", "Constraints", "Old section", "Advanced"]) {
      const d = screen.getByTestId(`group-${g}`) as HTMLDetailsElement;
      expect(d.open).toBe(false);
    }
    // the description is a tooltip, not an inline paragraph
    expect(screen.queryByText("Route flat.")).not.toBeInTheDocument();
    expect(screen.getByRole("img", { name: "help: Flatten terminals" })).toHaveAttribute("title", expect.stringContaining("Route flat."));
  });

  it("filter opens the groups that match and hides the rest", async () => {
    render(<Harness />);
    await userEvent.type(screen.getByLabelText("filter options"), "constraint");
    const g = screen.getByTestId("group-Constraints") as HTMLDetailsElement;
    expect(g.open).toBe(true);
    expect(within(g).getAllByTestId(/^field-/)).toHaveLength(4);
    expect(screen.queryByTestId("group-Trunks")).not.toBeInTheDocument();
    expect(screen.queryByTestId("field-flatten")).not.toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("filter options"));
    await userEvent.type(screen.getByLabelText("filter options"), "zzz");
    expect(screen.getByText(/No option matches/)).toBeInTheDocument();
  });

  it("marks changed values, resets one, and keeps the value shape flat", async () => {
    render(<Harness />);
    const seed = screen.getByLabelText("Seed");
    await userEvent.clear(seed);
    await userEvent.type(seed, "9");
    expect(JSON.parse(screen.getByTestId("value").textContent!)).toEqual({ seed: 9 });
    expect(screen.getByTestId("field-seed")).toHaveAttribute("data-changed", "true");
    // a changed value inside a group is flat too, and its group is counted
    await userEvent.click(screen.getByText("Trunks"));
    const t = screen.getByLabelText("Trunk 2");
    await userEvent.clear(t);
    await userEvent.type(t, "5");
    expect(JSON.parse(screen.getByTestId("value").textContent!)).toEqual({ seed: 9, trunk_2: 5 });
    expect(screen.getByTestId("group-Trunks")).toHaveTextContent("1 changed");
    await userEvent.click(screen.getByRole("button", { name: "reset Seed" }));
    expect(JSON.parse(screen.getByTestId("value").textContent!)).toEqual({ trunk_2: 5 });
    await userEvent.click(screen.getByTestId("reset-all"));
    expect(JSON.parse(screen.getByTestId("value").textContent!)).toEqual({});
  });

  it("a short schema keeps the plain layout", () => {
    const short: JsonSchema = { type: "object", properties: { a: { type: "integer" }, b: { type: "string" } } };
    render(<SchemaForm schema={short} value={{}} onChange={() => undefined} advanced />);
    expect(screen.queryByTestId("compact-form")).not.toBeInTheDocument();
  });
});
