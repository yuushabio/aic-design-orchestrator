import { render, screen, within } from "@testing-library/react";
import { isAdvanced, splitParams, formatDefault, countSet } from "../lib/params";
import { SchemaForm } from "../components/SchemaForm";
import { Field } from "../components/ui";
import type { JsonSchema } from "../api/types";

const p = (name: string, kind: "string" | "json" | "object" | "integer", required = false, schema: Record<string, unknown> = {}) => ({ name, kind, required, schema });

describe("parameter layout rule", () => {
  it("puts required fields first and plumbing / JSON / object fields under Advanced", () => {
    const { basic, advanced } = splitParams([
      p("gap", "integer"), p("out_dir", "string"), p("deck", "string", true), p("options", "json"),
      p("constraints", "object"), p("mode", "string", false, { "x-advanced": true }), p("load_solution", "string", false, { "x-advanced": false }),
    ]);
    expect(basic.map((x) => x.name)).toEqual(["deck", "gap", "load_solution"]);
    expect(advanced.map((x) => x.name)).toEqual(["out_dir", "options", "constraints", "mode"]);
  });

  it("never hides a required field", () => {
    expect(isAdvanced(p("out_dir", "string", true))).toBe(false);
    expect(isAdvanced(p("options", "json", true))).toBe(false);
  });

  it("formats defaults the same way everywhere", () => {
    expect(formatDefault(undefined)).toBeUndefined();
    expect(formatDefault(null)).toBeUndefined();
    expect(formatDefault("")).toBe('""');
    expect(formatDefault(0)).toBe("0");
    expect(formatDefault(false)).toBe("false");
    expect(formatDefault([1, 2])).toBe("[1,2]");
    expect(countSet({ a: 1, b: "", c: null }, ["a", "b", "c", "d"])).toBe(1);
  });
});

describe("SchemaForm with the Advanced rule", () => {
  const schema: JsonSchema = {
    type: "object", required: ["deck"],
    properties: {
      gap: { type: "number", default: 0, description: "Extra gap" },
      out_dir: { type: "string" },
      deck: { type: "string" },
      options: { type: "object" },
    },
  };

  it("lays out label | control | help + default, required first, the rest in one Advanced block", () => {
    render(<SchemaForm schema={schema} value={{}} onChange={() => undefined} advanced />);
    const rows = [...document.querySelectorAll("[data-testid^='field-']")].map((e) => e.getAttribute("data-testid"));
    expect(rows).toEqual(["field-deck", "field-gap", "field-out_dir", "field-options"]);
    const adv = screen.getByTestId("advanced");
    expect(adv).not.toHaveAttribute("open");
    expect(adv).toHaveTextContent("2 options");
    expect(within(adv).getByTestId("field-out_dir")).toBeInTheDocument();
    const gap = screen.getByTestId("field-gap");
    expect(gap).toHaveTextContent("Extra gap");
    expect(gap).toHaveTextContent("default: 0");
    expect(screen.getByLabelText("Gap")).toHaveAttribute("placeholder", "(optional)");
  });

  it("opens Advanced when one of its fields is set", () => {
    render(<SchemaForm schema={schema} value={{ out_dir: "/tmp/x" }} onChange={() => undefined} advanced />);
    expect(screen.getByTestId("advanced")).toHaveAttribute("open");
    expect(screen.getByTestId("advanced")).toHaveTextContent("1 set");
  });

  it("keeps the old flat layout without the flag", () => {
    render(<SchemaForm schema={schema} value={{}} onChange={() => undefined} />);
    expect(screen.queryByTestId("advanced")).toBeNull();
  });
});

describe("Field", () => {
  it("marks required fields and shows help, default and error under the control", () => {
    render(<Field label="deck" htmlFor="x" required help="Rule deck" def="default" error="needed"><input id="x" /></Field>);
    expect(screen.getByLabelText(/deck/)).toHaveAttribute("id", "x");
    expect(screen.getByText("*")).toBeInTheDocument();
    expect(screen.getByText("Rule deck")).toBeInTheDocument();
    expect(screen.getByText("default: default")).toBeInTheDocument();
    expect(screen.getByText("needed")).toBeInTheDocument();
  });
});
