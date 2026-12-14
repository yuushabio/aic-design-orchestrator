import { useState } from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SchemaForm } from "../components/SchemaForm";
import { buildForm, deref, pruneValue, validate } from "../lib/schemaForm";
import type { JsonSchema } from "../api/types";

const schema: JsonSchema = {
  $defs: {
    Mode: { enum: ["r", "c", "rc"], type: "string", title: "Mode" },
    Inner: {
      type: "object", title: "Inner",
      properties: { depth: { type: "integer", default: 3 }, flag: { type: "boolean", default: false } },
      required: ["depth"],
    },
    Netlist: { type: "object", properties: { name: { type: "string" } }, required: ["name"], additionalProperties: true },
  },
  type: "object",
  required: ["path"],
  properties: {
    path: { type: "string", title: "Path" },
    cell: { anyOf: [{ type: "string" }, { type: "null" }], default: null },
    ratio: { type: "number", default: 0.5 },
    mode: { $ref: "#/$defs/Mode", default: "rc" },
    fmt: { const: "spice", type: "string" },
    tags: { type: "array", items: { type: "string" } },
    inner: { $ref: "#/$defs/Inner" },
    net: { anyOf: [{ $ref: "#/$defs/Netlist" }, { type: "null" }], default: null },
  },
};

function Harness({ onValue }: { onValue: (v: Record<string, unknown>) => void }) {
  const [v, setV] = useState<Record<string, unknown>>({});
  return <SchemaForm schema={schema} value={v} onChange={(n) => { setV(n); onValue(n); }} />;
}

describe("buildForm", () => {
  it("resolves refs", () => {
    expect(deref({ $ref: "#/$defs/Mode" }, schema).enum).toEqual(["r", "c", "rc"]);
    const f = buildForm(schema);
    const by = Object.fromEntries((f.properties ?? []).map((p) => [p.name, p]));
    expect(by["mode"]?.field.kind).toBe("enum");
    expect(by["inner"]?.field.kind).toBe("object");
    expect(by["inner"]?.field.properties?.map((p) => p.name)).toEqual(["depth", "flag"]);
  });
  it("detects nullable and falls back to json for complex refs", () => {
    const by = Object.fromEntries((buildForm(schema).properties ?? []).map((p) => [p.name, p.field]));
    expect(by["cell"]).toMatchObject({ kind: "string", nullable: true });
    expect(by["net"]?.nullable).toBe(true);
    expect(by["net"]?.kind).toBe("object");
    expect(by["tags"]).toMatchObject({ kind: "array", itemKind: "string" });
    expect(by["fmt"]?.kind).toBe("enum");
  });
  it("arrays of objects become json", () => {
    const f = buildForm({ type: "array", items: { type: "object", properties: { a: { type: "string" } } } });
    expect(f.kind).toBe("json");
  });
  it("validates required fields and prunes undefined", () => {
    expect(validate(buildForm(schema), {})).toEqual({ path: "required" });
    expect(validate(buildForm(schema), { path: "x" })).toEqual({});
    expect(pruneValue({ a: undefined, b: { c: undefined, d: 1 } })).toEqual({ b: { d: 1 } });
  });
});

describe("SchemaForm", () => {
  it("emits typed values for string/number/enum/boolean", async () => {
    const last: { v: Record<string, unknown> } = { v: {} };
    render(<Harness onValue={(v) => { last.v = v; }} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText(/^Path/), "a.gds");
    fireEvent.change(screen.getByLabelText("Ratio"), { target: { value: "2.5" } });
    await user.selectOptions(screen.getByLabelText("Mode"), "r");
    expect(last.v).toMatchObject({ path: "a.gds", ratio: 2.5, mode: "r" });
    await user.clear(screen.getByLabelText("Ratio"));
    expect("ratio" in last.v).toBe(false);
  });

  it("nullable string stays unset when blank", async () => {
    const last: { v: Record<string, unknown> } = { v: {} };
    render(<Harness onValue={(v) => { last.v = v; }} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Cell"), "top");
    expect(last.v["cell"]).toBe("top");
    await user.clear(screen.getByLabelText("Cell"));
    expect("cell" in last.v).toBe(false);
  });

  it("array of primitives add/remove", async () => {
    const last: { v: Record<string, unknown> } = { v: {} };
    render(<Harness onValue={(v) => { last.v = v; }} />);
    const user = userEvent.setup();
    const field = screen.getByTestId("field-tags");
    await user.click(field.querySelector("button")!);
    await user.type(screen.getByLabelText("item 0"), "ab");
    expect(last.v["tags"]).toEqual(["ab"]);
    await user.click(screen.getByLabelText("remove item 0"));
    expect("tags" in last.v).toBe(false);
  });

  it("nested object is collapsible", async () => {
    const last: { v: Record<string, unknown> } = { v: {} };
    render(<Harness onValue={(v) => { last.v = v; }} />);
    const user = userEvent.setup();
    expect(screen.queryByLabelText("Depth")).toBeNull();
    await user.click(screen.getByRole("button", { name: /inner/i }));
    fireEvent.change(screen.getByLabelText(/Depth/), { target: { value: "7" } });
    expect(last.v["inner"]).toEqual({ depth: 7 });
  });

  it("json fallback validates", async () => {
    const last: { v: Record<string, unknown> } = { v: {} };
    render(<Harness onValue={(v) => { last.v = v; }} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /^net/i }));
    fireEvent.change(screen.getByLabelText(/Name/), { target: { value: "inv" } });
    expect(last.v["net"]).toEqual({ name: "inv" });
  });

  it("json textarea reports invalid JSON", () => {
    const s: JsonSchema = { type: "object", properties: { blob: { type: "array", items: { type: "object" } } } };
    const onChange = vi.fn();
    render(<SchemaForm schema={s} value={{}} onChange={onChange} />);
    const ta = screen.getByLabelText("Blob");
    fireEvent.change(ta, { target: { value: "{oops" } });
    expect(screen.getByRole("alert")).toHaveTextContent(/Invalid JSON/);
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.change(ta, { target: { value: '[{"a":1}]' } });
    expect(onChange).toHaveBeenCalledWith({ blob: [{ a: 1 }] });
  });
});

describe("on|off options", () => {
  it("an on/off enum is a checkbox that keeps the words on the wire", async () => {
    const s: JsonSchema = { type: "object", properties: { gate: { type: "string", enum: ["on", "off"], default: "on" }, three: { type: "string", enum: ["on", "off", "observe"] } } };
    const onChange = vi.fn();
    render(<SchemaForm schema={s} value={{}} onChange={onChange} />);
    const box = screen.getByLabelText("Gate");
    expect(box).toHaveAttribute("type", "checkbox");
    expect(box).toBeChecked(); // the default is on
    await userEvent.click(box);
    expect(onChange).toHaveBeenLastCalledWith({ gate: "off" });
    // three words stay a select
    expect(screen.getByLabelText("Three").tagName).toBe("SELECT");
  });
});
