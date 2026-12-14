import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { PdkInfo } from "../api/types";
import { PdkPicker } from "../components/PdkPicker";
import { isPdkReason, pdkDefaultLabel } from "../lib/pdk";
import { netlistLabel, netlistTitle } from "../lib/netlist";

const pdks: PdkInfo[] = [
  { name: "ihp-sg13g2", description: "", root: "/p", installed: true, default: true, drc_variants: [] },
  { name: "sky130A", description: "", root: null, installed: false, default: false, drc_variants: [] },
];

describe("PDK default label", () => {
  it("names the netlist's PDK, else the design's", () => {
    expect(pdkDefaultLabel("sky130A", "ihp-sg13g2")).toBe("default (sky130A, from netlist)");
    expect(pdkDefaultLabel(null, "ihp-sg13g2")).toBe("default (ihp-sg13g2, design PDK)");
    expect(pdkDefaultLabel(undefined, null)).toBe("default");
  });

  it("recognises process reasons but not op reasons", () => {
    expect(isPdkReason("does not support sky130A")).toBe(true);
    expect(isPdkReason("does not support sky130A for layout.route")).toBe(true);
    expect(isPdkReason("does not support layout.route")).toBe(false);
    expect(isPdkReason("unavailable (tool not found)")).toBe(false);
  });
});

describe("PdkPicker", () => {
  it("shows the default first and lists the PDKs", async () => {
    const onChange = vi.fn();
    render(<PdkPicker value="" onChange={onChange} pdks={pdks} detected="sky130A" designPdk="ihp-sg13g2" />);
    const sel = screen.getByLabelText("process") as HTMLSelectElement;
    expect(sel.value).toBe("");
    expect(screen.getByRole("option", { name: "default (sky130A, from netlist)" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "sky130A (not installed)" })).toBeInTheDocument();
    await userEvent.selectOptions(sel, "ihp-sg13g2");
    expect(onChange).toHaveBeenCalledWith("ihp-sg13g2");
  });

  it("uses the design PDK label without a detected one", () => {
    render(<PdkPicker value="" onChange={vi.fn()} pdks={pdks} designPdk="ihp-sg13g2" />);
    expect(screen.getByRole("option", { name: "default (ihp-sg13g2, design PDK)" })).toBeInTheDocument();
  });
});

describe("netlist file name", () => {
  it("shows the uploaded name, else the stored one", () => {
    expect(netlistLabel({ netlist: "netlist.sp", netlist_name: "amp.cir" })).toBe("amp.cir");
    expect(netlistTitle({ netlist: "netlist.sp", netlist_name: "amp.cir" })).toMatch(/stored as netlist\.sp/);
    expect(netlistLabel({ netlist: "netlist.sp", netlist_name: null })).toBe("netlist.sp");
    expect(netlistLabel({ netlist: "netlist.sp" })).toBe("netlist.sp");
    expect(netlistLabel({ netlist: null, netlist_name: "x.sp" })).toBeNull();
    expect(netlistTitle({ netlist: "netlist.sp" })).toBeUndefined();
  });
});
