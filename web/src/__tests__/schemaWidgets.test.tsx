import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { JsonSchema, PluginInfo } from "../api/types";
import { SchemaForm } from "../components/SchemaForm";
import { PluginPicker } from "../components/PluginPicker";
import { FormContext, constraintKind, topScopeOf, type FormCtx, type NameRow } from "../lib/formContext";
import { candidates, cleanRows, columnsOf, emptyRow, rowErrors, rowNotes, widgetOf } from "../lib/widgets";
import { isAdvanced } from "../lib/params";

/**
 * The widgets a schema can ask for (`x-widget`): nothing here names a backend. The schemas below are what
 * `aicdo.ir.constraint_schema.constraint_fields` emits, and what any plugin may write by hand.
 */
const dev = (title: string): JsonSchema => ({ type: "string", title, "x-widget": "names", "x-names": "devices" });
const devs = (title: string, min: number): JsonSchema => ({ type: "array", items: { type: "string" }, minItems: min, title, "x-widget": "names", "x-names": "devices" });
const pairs: JsonSchema = {
  type: "array", title: "Symmetry pairs", "x-widget": "rows",
  items: { type: "object", required: ["a", "b"], properties: { a: dev("Device A"), b: dev("Device B"), axis: { type: "string", title: "Axis", enum: ["vertical", "horizontal"], default: "vertical" } } },
};
const groups = (styles: string[], path: boolean): JsonSchema => ({
  type: "array", title: "Device groups", "x-widget": "rows",
  items: { type: "object", required: ["devices"], properties: {
    name: { type: "string", title: "Name", pattern: "^[\\w.\\-\\[\\]]*$", "x-unique": true },
    style: { type: "string", title: "Composer", enum: styles, default: styles[0], "x-enum-titles": { linear: "linear: side by side" } },
    devices: { ...devs("Devices", 2), "x-exclusive": true },
    ...(path ? { path: { type: "string", title: "Instance path", "x-widget": "instance-path" } } : {}),
  } },
});

const NAMES: NameRow[] = [
  { name: "M1", scope: "ota" }, { name: "M2", scope: "ota" }, { name: "M3", scope: "ota" }, { name: "M4", scope: "ota" },
  { name: "MA", scope: "bias" }, { name: "MB", scope: "bias" },
];
const NETS: NameRow[] = [{ name: "inp", scope: "ota" }, { name: "inn", scope: "ota" }];

function ctxOf(store: Record<string, unknown> | null, saved: unknown[] = []): FormCtx {
  return {
    names: (s) => (s === "devices" ? NAMES : s === "nets" ? NETS : null),
    topScope: topScopeOf(NAMES, "ota"),
    bound: (path) => {
      const kind = constraintKind(path);
      if (!store || !kind) return null;
      return { value: store[kind], set: (v) => { saved.push({ [kind]: v }); }, busy: false, error: null };
    },
  };
}

/** A form that keeps its own value, as a stage page does for the options of a backend. */
function Form({ schema, initial = {}, onValue, ctx }: { schema: JsonSchema; initial?: Record<string, unknown>; onValue?: (v: Record<string, unknown>) => void; ctx?: FormCtx | null }) {
  const [v, setV] = useState<Record<string, unknown>>(initial);
  const form = <SchemaForm schema={schema} value={v} onChange={(n) => { setV(n); onValue?.(n); }} advanced />;
  return ctx === null ? form : <FormContext.Provider value={ctx ?? ctxOf(null)}>{form}</FormContext.Provider>;
}

describe("widget logic (lib/widgets)", () => {
  it("reads the columns of a rows field from the item schema", () => {
    expect(widgetOf(pairs)).toBe("rows");
    expect(widgetOf(dev("x"))).toBe("names");
    expect(widgetOf({ type: "string" })).toBeNull();
    expect(columnsOf(pairs).map((c) => [c.key, c.kind, c.required])).toEqual([["a", "name", true], ["b", "name", true], ["axis", "enum", false]]);
    expect(columnsOf(groups(["linear"], true)).map((c) => c.kind)).toEqual(["text", "enum", "names", "path"]);
    expect(emptyRow(columnsOf(groups(["linear", "x"], false)))).toEqual({ style: "linear", devices: [] });
  });

  it("offers the top level's names, or the subcircuits' when the row names an instance path; held names stay", () => {
    expect(candidates(NAMES, "ota", "")).toEqual(["M1", "M2", "M3", "M4"]);
    expect(candidates(NAMES, "ota", "x1/x2")).toEqual(["MA", "MB"]);
    expect(candidates(NAMES, "ota", "", ["GONE"])).toEqual(["M1", "M2", "M3", "M4", "GONE"]);
  });

  it("validates rows by the schema's rules: required, minItems, exclusive names per path, unique, pattern", () => {
    const cols = columnsOf(groups(["linear"], true));
    expect(rowErrors(cols, [{ devices: ["M1", "M2"], style: "linear" }])).toEqual({});
    expect(rowErrors(cols, [{ devices: ["M1"] }])[0]).toEqual(["Devices: select at least 2."]);
    const clash = rowErrors(cols, [{ devices: ["M1", "M2"] }, { devices: ["M2", "M3"] }]);
    expect(clash[1]?.[0]).toMatch(/M2 is already in row 1/);
    // the same device names in another subcircuit are another device
    expect(rowErrors(cols, [{ devices: ["M1", "M2"] }, { devices: ["M1", "M2"], path: "x1" }])).toEqual({});
    expect(rowErrors(cols, [{ name: "dp", devices: ["M1", "M2"] }, { name: "dp", devices: ["M3", "M4"] }])[1]?.[0]).toMatch(/Name dp is already used by row 1/);
    expect(rowErrors(cols, [{ name: "a b", devices: ["M1", "M2"] }])[0]?.[0]).toMatch(/not a valid value/);
    expect(rowErrors(columnsOf(pairs), [{ a: "M1" }])[0]).toEqual(["Device B is required."]);
  });

  it("a choice set for another backend is a note, not an error; a key without a column (another backend's) is kept", () => {
    const cols = columnsOf(groups(["linear", "interdigitated"], false));
    const row = { name: "", devices: ["M1", "M2", "M1"], style: "none", path: "x1" };
    expect(rowErrors(cols, [row])).toEqual({});
    expect(rowNotes(cols, row)[0]).toMatch(/Composer none is not taken here \(allowed: linear, interdigitated\)/);
    // this schema has no path column: the path another backend uses stays on the shared record
    expect(cleanRows(cols, [row])).toEqual([{ path: "x1", devices: ["M1", "M2"], style: "none" }]);
    expect(cleanRows(columnsOf(groups(["linear"], true)), [{ devices: ["M1", "M2"], path: " /x1/ ", name: "" }])).toEqual([{ devices: ["M1", "M2"], path: "x1" }]);
  });

  it("a field with a widget is never pushed under Advanced", () => {
    expect(isAdvanced({ name: "pairs", required: false, kind: "json", schema: pairs })).toBe(false);
    expect(isAdvanced({ name: "blob", required: false, kind: "json", schema: {} })).toBe(true);
  });
});

describe("name pickers driven by the schema", () => {
  const schema: JsonSchema = { type: "object", properties: { tail: dev("Tail device"), keep: devs("Keep together", 0), net: { type: "string", title: "Clock net", "x-widget": "names", "x-names": "nets" } } };

  it("a string picks one device of the netlist, an array several, and x-names chooses the list", async () => {
    const seen: Record<string, unknown>[] = [];
    render(<Form schema={schema} onValue={(v) => seen.push(v)} />);
    const tail = screen.getByLabelText("Tail device") as HTMLSelectElement;
    expect([...tail.options].map((o) => o.value)).toEqual(["", "M1", "M2", "M3", "M4"]); // the top level's devices
    await userEvent.selectOptions(tail, "M3");
    await userEvent.click(screen.getByLabelText("Keep together M1"));
    await userEvent.click(screen.getByLabelText("Keep together M4"));
    expect([...(screen.getByLabelText("Clock net") as HTMLSelectElement).options].map((o) => o.value)).toEqual(["", "inp", "inn"]);
    expect(seen.at(-1)).toEqual({ tail: "M3", keep: ["M1", "M4"] });
    await userEvent.click(screen.getByLabelText("Keep together M1"));
    await userEvent.click(screen.getByLabelText("Keep together M4"));
    expect(seen.at(-1)).toEqual({ tail: "M3" }); // nothing picked: the option is unset
  });

  it("without a netlist to pick from (no page context) the names are typed", async () => {
    const seen: Record<string, unknown>[] = [];
    render(<Form schema={schema} ctx={null} onValue={(v) => seen.push(v)} />);
    await userEvent.type(screen.getByLabelText("Keep together"), "A, B");
    expect(seen.at(-1)).toEqual({ keep: ["A", "B"] });
  });
});

describe("pair table driven by the schema", () => {
  const schema: JsonSchema = { type: "object", properties: { symmetry_pairs: pairs } };

  it("adds a pair, passes it on once both devices are picked, and removes it", async () => {
    const seen: Record<string, unknown>[] = [];
    render(<Form schema={schema} onValue={(v) => seen.push(v)} />);
    expect(screen.getByText("No symmetry pairs.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Add/ }));
    expect(screen.getByText("Device A is required.")).toBeInTheDocument();
    expect(seen).toEqual([]); // an incomplete row is not a value yet
    await userEvent.selectOptions(screen.getByLabelText("Symmetry pairs 1 Device A"), "M1");
    expect(seen).toEqual([]);
    await userEvent.selectOptions(screen.getByLabelText("Symmetry pairs 1 Device B"), "M2");
    expect(seen.at(-1)).toEqual({ symmetry_pairs: [{ a: "M1", b: "M2", axis: "vertical" }] });
    await userEvent.selectOptions(screen.getByLabelText("Symmetry pairs 1 Axis"), "horizontal");
    expect(seen.at(-1)).toEqual({ symmetry_pairs: [{ a: "M1", b: "M2", axis: "horizontal" }] });
    await userEvent.click(screen.getByRole("button", { name: "remove symmetry pairs 1" }));
    expect(seen.at(-1)).toEqual({});
  });

  it("shows the rows it is given", () => {
    render(<Form schema={schema} initial={{ symmetry_pairs: [{ a: "M3", b: "M4", axis: "vertical" }] }} />);
    expect((screen.getByLabelText("Symmetry pairs 1 Device A") as HTMLSelectElement).value).toBe("M3");
    expect((screen.getByLabelText("Symmetry pairs 1 Device B") as HTMLSelectElement).value).toBe("M4");
  });
});

describe("group editor driven by the schema", () => {
  const schema = (styles: string[], path = true): JsonSchema => ({ type: "object", properties: { groups: groups(styles, path) } });

  it("lists the styles the schema gives, validates, and passes on only valid groups", async () => {
    const seen: Record<string, unknown>[] = [];
    render(<Form schema={schema(["linear", "interdigitated", "common_centroid"])} onValue={(v) => seen.push(v)} />);
    await userEvent.click(screen.getByRole("button", { name: /Add/ }));
    const style = screen.getByLabelText("Device groups 1 Composer") as HTMLSelectElement;
    expect([...style.options].map((o) => o.textContent)).toEqual(["linear: side by side", "interdigitated", "common_centroid"]);
    expect(style.value).toBe("linear"); // the schema's default
    await userEvent.click(screen.getByLabelText("Device groups 1 Devices M1"));
    expect(screen.getByText("Devices: select at least 2.")).toBeInTheDocument();
    expect(seen).toEqual([]);
    await userEvent.click(screen.getByLabelText("Device groups 1 Devices M2"));
    await userEvent.type(screen.getByLabelText("Device groups 1 Name"), "dp");
    await userEvent.selectOptions(style, "common_centroid");
    expect(seen.at(-1)).toEqual({ groups: [{ name: "dp", style: "common_centroid", devices: ["M1", "M2"] }] });
    // a second group cannot take a device of the first
    await userEvent.click(screen.getByRole("button", { name: /Add/ }));
    await userEvent.click(screen.getByLabelText("Device groups 2 Devices M2"));
    await userEvent.click(screen.getByLabelText("Device groups 2 Devices M3"));
    expect(within(screen.getByTestId("f-groups-row-1")).getByRole("alert")).toHaveTextContent("M2 is already in row 1");
    expect((seen.at(-1)?.["groups"] as unknown[]).length).toBe(1);
    await userEvent.click(screen.getByLabelText("Device groups 2 Devices M2"));
    await userEvent.click(screen.getByLabelText("Device groups 2 Devices M4"));
    expect(seen.at(-1)?.["groups"]).toEqual([{ name: "dp", style: "common_centroid", devices: ["M1", "M2"] }, { style: "linear", devices: ["M3", "M4"] }]);
  });

  it("an instance path switches the pickers to the subcircuits' devices; a schema without one has no path column", async () => {
    const seen: Record<string, unknown>[] = [];
    const first = render(<Form schema={schema(["linear"])} onValue={(v) => seen.push(v)} />);
    await userEvent.click(screen.getByRole("button", { name: /Add/ }));
    await userEvent.type(screen.getByLabelText("Device groups 1 Instance path"), "x1");
    expect(screen.queryByLabelText("Device groups 1 Devices M1")).toBeNull();
    await userEvent.click(screen.getByLabelText("Device groups 1 Devices MA"));
    await userEvent.click(screen.getByLabelText("Device groups 1 Devices MB"));
    expect(seen.at(-1)).toEqual({ groups: [{ style: "linear", devices: ["MA", "MB"], path: "x1" }] });
    first.unmount();
    render(<Form schema={schema(["linear"], false)} />);
    await userEvent.click(screen.getByRole("button", { name: /Add/ }));
    expect(screen.queryByLabelText("Device groups 1 Instance path")).toBeNull();
  });

  it("a group made for another backend keeps its style, marked as not taken here", () => {
    render(<Form schema={schema(["linear"], false)} initial={{ groups: [{ name: "g", style: "none", devices: ["M1", "M2"] }] }} />);
    expect((screen.getByLabelText("Device groups 1 Composer") as HTMLSelectElement).value).toBe("none");
    expect(screen.getByTestId("f-groups-note-0")).toHaveTextContent("Composer none is not taken here");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("fields bound to the design (x-bind)", () => {
  const schema: JsonSchema = { type: "object", properties: { gap: { type: "number", title: "Gap" }, symmetry_pairs: { ...pairs, "x-bind": "constraints.symmetry_pairs" } } };

  it("reads and saves the bound store, never the form's options", async () => {
    const saved: unknown[] = [];
    const seen: Record<string, unknown>[] = [];
    render(<Form schema={schema} ctx={ctxOf({ symmetry_pairs: [{ a: "M1", b: "M2", axis: "vertical" }] }, saved)} onValue={(v) => seen.push(v)} />);
    expect(screen.getByTestId("widget-f-symmetry_pairs")).toHaveAttribute("data-bound", "constraints.symmetry_pairs");
    expect((screen.getByLabelText("Symmetry pairs 1 Device A") as HTMLSelectElement).value).toBe("M1");
    await userEvent.selectOptions(screen.getByLabelText("Symmetry pairs 1 Device B"), "M4");
    expect(saved).toEqual([{ symmetry_pairs: [{ a: "M1", b: "M4", axis: "vertical" }] }]);
    expect(seen).toEqual([]); // the options of the request did not change
    expect(screen.getByText(/Saved on the design/)).toBeInTheDocument();
  });

  it("says where the value is set when the page has no store for it", () => {
    render(<Form schema={schema} ctx={ctxOf(null)} />);
    expect(screen.getByTestId("unbound-f-symmetry_pairs")).toHaveTextContent("Set on the design (constraints.symmetry_pairs)");
    expect(screen.queryByRole("button", { name: /Add/ })).toBeNull();
  });
});

describe("a plugin that declares a widget gets it rendered", () => {
  // a project-file placer nobody in the web code knows: its Options schema asks for a device picker and a pair table,
  // and (class attribute `constraints`) for the design's symmetry pairs
  const plugin: PluginInfo = {
    name: "myplacer", kind: "placer", origin: "project_file", version: "0.1.0", description: "mine", error: null, source: "plugins/myplacer.py",
    options_schema: { type: "object", properties: {
      gap_um: { type: "number", title: "Gap" },
      anchor: { type: "string", title: "Anchor device", "x-widget": "names", "x-names": "devices" },
      abut: { ...pairs, title: "Abutting pairs" },
      symmetry_pairs: { ...pairs, "x-bind": "constraints.symmetry_pairs" },
    } },
  };

  it("renders the declared widgets; plain ones are request options, bound ones go to the design", async () => {
    const saved: unknown[] = [];
    let params: Record<string, unknown> = { placer: "myplacer" };
    function Host() {
      const [p, setP] = useState(params);
      return (
        <FormContext.Provider value={ctxOf({ symmetry_pairs: [] }, saved)}>
          <PluginPicker field="placer" plugins={[plugin]} params={p} onChange={(n) => { params = n; setP(n); }} onReload={() => undefined} />
        </FormContext.Provider>
      );
    }
    render(<Host />);
    await userEvent.selectOptions(screen.getByLabelText("Anchor device"), "M2");
    const abut = screen.getByRole("group", { name: "Abutting pairs" });
    await userEvent.click(within(abut).getByRole("button", { name: /Add/ }));
    await userEvent.selectOptions(screen.getByLabelText("Abutting pairs 1 Device A"), "M3");
    await userEvent.selectOptions(screen.getByLabelText("Abutting pairs 1 Device B"), "M4");
    expect(params).toEqual({ placer: "myplacer", options: { anchor: "M2", abut: [{ a: "M3", b: "M4", axis: "vertical" }] } });
    const sym = screen.getByRole("group", { name: "Symmetry pairs" });
    await userEvent.click(within(sym).getByRole("button", { name: /Add/ }));
    await userEvent.selectOptions(screen.getByLabelText("Symmetry pairs 1 Device A"), "M1");
    await userEvent.selectOptions(screen.getByLabelText("Symmetry pairs 1 Device B"), "M2");
    expect(saved).toEqual([{ symmetry_pairs: [{ a: "M1", b: "M2", axis: "vertical" }] }]);
    expect(JSON.stringify(params)).not.toContain("symmetry_pairs");
  });
});
