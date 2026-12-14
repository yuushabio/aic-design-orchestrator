import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { JsonSchema } from "../api/types";
import { fieldLabel, humanize } from "../lib/params";
import { CheckField, Field, FormGroup, HELP_CLAMP } from "../components/ui";
import { SchemaForm } from "../components/SchemaForm";

describe("labels", () => {
  it("humanises request keys and keeps acronyms", () => {
    expect(humanize("lvs_drawn_w")).toBe("LVS drawn W");
    expect(humanize("source_path")).toBe("Source path");
    expect(humanize("out_dir")).toBe("Out dir");
    expect(humanize("max_shapes")).toBe("Max shapes");
    expect(humanize("pdk")).toBe("PDK");
    expect(humanize("top_cell")).toBe("Top cell");
    expect(humanize("gds_path")).toBe("GDS path");
    expect(humanize("")).toBe("");
  });

  it("honours a schema title and falls back to the humanised key", () => {
    expect(fieldLabel("lvs_drawn_w", { title: "LVS uses the drawn W" })).toBe("LVS uses the drawn W");
    expect(fieldLabel("lvs_drawn_w", { title: "lvs_drawn_w" })).toBe("LVS drawn W"); // pydantic's default title is the key
    expect(fieldLabel("lvs_drawn_w", undefined)).toBe("LVS drawn W");
  });
});

describe("property rows", () => {
  it("a checkbox sits next to its label, with help and default under it", async () => {
    function H() { const [v, setV] = useState(false); return <CheckField id="c" label="LVS uses the drawn W" checked={v} onChange={setV} help="Substitute the drawn width." def="false" testId="row" />; }
    render(<H />);
    const row = screen.getByTestId("row");
    const box = within(row).getByRole("checkbox", { name: "LVS uses the drawn W" });
    expect(box.closest("label")).toHaveTextContent("LVS uses the drawn W");
    expect(row).toHaveTextContent("Substitute the drawn width.");
    expect(within(row).getByText("default: false")).toBeInTheDocument();
    await userEvent.click(box);
    expect(box).toBeChecked();
  });

  it("collapses a long help text to one line with a toggle, and shows the default as a chip", async () => {
    const long = "x".repeat(HELP_CLAMP + 20);
    render(<Field label="Gap" htmlFor="g" help={long} def="2"><input id="g" /></Field>);
    const more = screen.getByRole("button", { name: "more help" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText(long)).toHaveAttribute("title", long);
    await userEvent.click(more);
    expect(screen.getByRole("button", { name: "less help" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("default: 2")).toBeInTheDocument();
    render(<Field label="Short" htmlFor="s" help="short help"><input id="s" /></Field>);
    expect(screen.queryByRole("button", { name: /help/ })).toHaveAttribute("aria-label", "less help"); // only the long one has a toggle
  });

  it("groups are titled subsections", () => {
    render(<FormGroup title="Backend" aside="2 of 3 usable" testId="g"><div>row</div></FormGroup>);
    const g = screen.getByTestId("g");
    expect(g).toHaveAttribute("aria-label", "Backend");
    expect(within(g).getByRole("heading", { level: 4 })).toHaveTextContent("Backend2 of 3 usable");
  });

  it("SchemaForm uses titles, humanised keys and checkbox rows", () => {
    const schema: JsonSchema = { type: "object", properties: {
      lvs_drawn_w: { type: "boolean", title: "LVS uses the drawn W", default: false, description: "Substitute the drawn width in the LVS netlist." },
      top_cell: { type: "string" },
      gate: { type: "string", enum: ["on", "off"], default: "on" },
    } };
    render(<SchemaForm schema={schema} value={{}} onChange={() => undefined} />);
    expect(screen.getByRole("checkbox", { name: "LVS uses the drawn W" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Gate" })).toBeChecked(); // an on|off option stays a checkbox
    expect(screen.getByLabelText("Top cell")).toBeInTheDocument();
    expect(screen.getByTestId("field-lvs_drawn_w")).toHaveTextContent("default: false");
  });
});
