import { fireEvent, render, screen } from "@testing-library/react";
import { GridControls, useGridSettings } from "../components/GridControls";
import { DEFAULT_GRID } from "../lib/grid";
import { SchematicViewer } from "../components/SchematicViewer";

describe("GridControls", () => {
  afterEach(() => window.localStorage.clear());

  it("reports background, grid type and major changes", () => {
    const onChange = vi.fn();
    render(<GridControls value={DEFAULT_GRID} onChange={onChange} />);
    fireEvent.change(screen.getByLabelText("background"), { target: { value: "white" } });
    expect(onChange).toHaveBeenLastCalledWith({ ...DEFAULT_GRID, background: "white" });
    fireEvent.change(screen.getByLabelText("grid"), { target: { value: "crosses" } });
    expect(onChange).toHaveBeenLastCalledWith({ ...DEFAULT_GRID, type: "crosses" });
    fireEvent.click(screen.getByLabelText("major lines"));
    expect(onChange).toHaveBeenLastCalledWith({ ...DEFAULT_GRID, major: false });
  });

  it("disables the major toggle without a grid", () => {
    render(<GridControls value={{ ...DEFAULT_GRID, type: "none" }} onChange={() => undefined} />);
    expect(screen.getByLabelText("major lines")).toBeDisabled();
  });

  it("persists settings per viewer key", () => {
    function Probe({ k }: { k: string }) {
      const [s, set] = useGridSettings(k);
      return <button onClick={() => set({ ...s, type: "dots" })}>{s.type}</button>;
    }
    const { unmount } = render(<Probe k="one" />);
    fireEvent.click(screen.getByRole("button"));
    unmount();
    render(<Probe k="one" />);
    expect(screen.getByRole("button")).toHaveTextContent("dots");
    cleanupAndRender();
    function cleanupAndRender() {
      document.body.innerHTML = "";
      render(<Probe k="two" />);
    }
    expect(screen.getByRole("button")).toHaveTextContent(DEFAULT_GRID.type);
  });
});

describe("schematic grid", () => {
  afterEach(() => window.localStorage.clear());
  const text = ".subckt t a b\nR1 a b 1k\n.ends\n";

  it("draws the chosen grid and switches the background theme", () => {
    render(<SchematicViewer text={text} debounceMs={0} />);
    expect(document.querySelector('[data-grid="dots"]')).not.toBeNull();
    const bg = () => (screen.getByRole("img", { name: "schematic" }) as unknown as SVGElement).style.background;
    const white = bg();
    fireEvent.change(screen.getByLabelText("grid"), { target: { value: "lines" } });
    expect(document.querySelector('[data-grid="lines"] line')).not.toBeNull();
    fireEvent.change(screen.getByLabelText("background"), { target: { value: "dark" } });
    expect(bg()).not.toBe(white);
    fireEvent.change(screen.getByLabelText("grid"), { target: { value: "none" } });
    expect(document.querySelector("[data-grid]")).toBeNull();
  });

  it("keeps every device and pin on the schematic grid", async () => {
    const { buildSchematic, GRID } = await import("../lib/schematic");
    const { parseSpice } = await import("../lib/spice");
    const { snap } = await import("../lib/grid");
    const s = buildSchematic(parseSpice(".subckt t a b vdd vss\nM1 b a vss vss nch\nM2 b a vdd vdd pch\nR1 a b 1k\n.ends\n"), "t");
    for (const d of s.devices) for (const p of d.pins) { expect(snap(p.x, GRID)).toBe(p.x); expect(snap(p.y, GRID)).toBe(p.y); }
  });
});
