import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SchematicViewer } from "../components/SchematicViewer";

const OTA = `.subckt ota inp inn out vb vdd vss
XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM2 out inn tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1
XM3 n1 n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM4 out n1 vdd vdd sg13_lv_pmos w=6u l=0.5u ng=2 m=1
XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1
.ends ota
.subckt other a b
R1 a b 1k
.ends other
`;

const content = () => document.querySelector("[data-content]") as SVGGElement;

describe("SchematicViewer", () => {
  afterEach(() => window.localStorage.clear());

  it("draws the devices of the default subckt with their card as tooltip", () => {
    render(<SchematicViewer text={OTA} debounceMs={0} top="ota" />);
    expect(screen.getByRole("img", { name: "schematic" })).toBeInTheDocument();
    expect(document.querySelectorAll("[data-dev]")).toHaveLength(5);
    const m1 = document.querySelector('[data-dev="XM1"]')!;
    expect(m1.querySelector("title")!.textContent).toBe("XM1 n1 inp tail vss sg13_lv_nmos w=4u l=0.5u ng=2 m=1");
    expect(m1).toHaveTextContent("4u/0.5u");
    expect(m1).toHaveTextContent("ng=2 m=1");
    expect(document.querySelector('[data-port="inp"]')).not.toBeNull();
  });

  it("offers a subckt picker and defaults to the design top", async () => {
    const user = userEvent.setup();
    render(<SchematicViewer text={OTA} debounceMs={0} top="other" />);
    const pick = screen.getByLabelText("subcircuit") as HTMLSelectElement;
    expect(pick.value).toBe("other");
    expect(document.querySelectorAll("[data-dev]")).toHaveLength(1);
    await user.selectOptions(pick, "ota");
    expect(document.querySelectorAll("[data-dev]")).toHaveLength(5);
  });

  it("shows the net name and highlights its wires on hover", () => {
    render(<SchematicViewer text={OTA} debounceMs={0} top="ota" />);
    const wire = document.querySelector('g[data-net="n1"]')!;
    const stroke = () => wire.querySelector("line")!.getAttribute("stroke");
    const before = stroke();
    fireEvent.mouseEnter(wire);
    expect(screen.getByText(/net n1/)).toBeInTheDocument();
    expect(stroke()).not.toBe(before);
    fireEvent.mouseLeave(wire);
    expect(stroke()).toBe(before);
  });

  it("shows the full card on device hover and reports clicks", () => {
    const onSelect = vi.fn();
    render(<SchematicViewer text={OTA} debounceMs={0} top="ota" onSelectDevice={onSelect} />);
    const m5 = document.querySelector('[data-dev="XM5"]')!;
    fireEvent.mouseEnter(m5);
    expect(document.querySelector("[aria-live]")).toHaveTextContent("XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1");
    fireEvent.click(m5);
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ name: "XM5", scope: "ota" }));
  });

  it("zooms at the cursor with the wheel and fits on demand", async () => {
    const user = userEvent.setup();
    render(<SchematicViewer text={OTA} debounceMs={0} top="ota" />);
    const svg = screen.getByRole("img", { name: "schematic" });
    const scale = () => Number(/scale\(([\d.]+)\)/.exec(content().getAttribute("transform")!)![1]);
    const k0 = scale();
    fireEvent.wheel(svg, { deltaY: -200, clientX: 100, clientY: 100 });
    expect(scale()).toBeGreaterThan(k0);
    await user.click(screen.getByLabelText("zoom out"));
    await user.click(screen.getByLabelText("fit"));
    expect(scale()).toBeCloseTo(k0, 5);
  });

  it("debounces updates while the text is edited", async () => {
    const { rerender } = render(<SchematicViewer text={OTA} debounceMs={150} top="ota" />);
    expect(document.querySelectorAll("[data-dev]")).toHaveLength(5);
    rerender(<SchematicViewer text={OTA.replace("XM5 tail vb vss vss sg13_lv_nmos w=8u l=1u ng=4 m=1\n", "")} debounceMs={150} top="ota" />);
    expect(document.querySelectorAll("[data-dev]")).toHaveLength(5);
    await waitFor(() => expect(document.querySelectorAll("[data-dev]")).toHaveLength(4), { timeout: 1500 });
  });

  it("exports the drawing as an SVG file", async () => {
    const user = userEvent.setup();
    const create = vi.fn(() => "blob:x");
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    render(<SchematicViewer text={OTA} debounceMs={0} top="ota" />);
    await user.click(screen.getByLabelText("export svg"));
    expect(create).toHaveBeenCalledTimes(1);
    const blob = (create.mock.calls[0] as unknown as [Blob])[0];
    const text = await blob.text();
    expect(text).toContain("<svg");
    expect(text).toContain('xmlns="http://www.w3.org/2000/svg"');
    expect(text).toContain("viewBox=");
    expect(text).not.toContain('data-content="" transform');
    expect(text.match(/xmlns=/g)).toHaveLength(1);
    expect(click).toHaveBeenCalled();
    click.mockRestore();
  });

  it("draws net labels by default, highlights them with their net, and includes them in the export", async () => {
    const user = userEvent.setup();
    const create = vi.fn(() => "blob:x");
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    render(<SchematicViewer text={OTA} debounceMs={0} top="ota" />);
    const labels = () => [...document.querySelectorAll("[data-net-label]")].map((e) => e.getAttribute("data-net-label")).sort();
    expect(labels()).toEqual(["n1", "tail"]);
    expect(document.querySelector('[data-net-label="inp"]')).toBeNull(); // named by its port
    const tail = document.querySelector('[data-net-label="tail"]')!;
    const fill = () => tail.querySelector("text")!.getAttribute("fill");
    const before = fill();
    fireEvent.mouseEnter(tail);
    expect(screen.getByText(/net tail/)).toBeInTheDocument();
    expect(fill()).not.toBe(before);
    expect(document.querySelector('g[data-net="n1"]')!.getAttribute("opacity")).toBe("0.3");
    fireEvent.mouseLeave(tail);
    expect(fill()).toBe(before);
    await user.click(screen.getByLabelText("export svg"));
    const text = await ((create.mock.calls[0] as unknown as [Blob])[0]).text();
    expect(text).toContain('data-net-label="tail"');
    click.mockRestore();
  });

  it("has a net labels toggle that is remembered across viewers", async () => {
    const user = userEvent.setup();
    const { unmount } = render(<SchematicViewer text={OTA} debounceMs={0} top="ota" />);
    const box = () => screen.getByLabelText("net labels") as HTMLInputElement;
    expect(box().checked).toBe(true);
    await user.click(box());
    expect(box().checked).toBe(false);
    expect(document.querySelector("[data-net-label]")).toBeNull();
    expect(window.localStorage.getItem("aicdo.view.schematic.netLabels")).toBe("0");
    unmount();
    render(<SchematicViewer text={OTA} debounceMs={0} top="ota" />);
    expect(box().checked).toBe(false);
    expect(document.querySelector("[data-net-label]")).toBeNull();
    await user.click(box());
    expect(document.querySelectorAll("[data-net-label]")).toHaveLength(2);
    expect(window.localStorage.getItem("aicdo.view.schematic.netLabels")).toBe("1");
  });

  it("says so when there is nothing to draw", () => {
    render(<SchematicViewer text="* nothing" debounceMs={0} />);
    expect(screen.getByText("No devices in this scope.")).toBeInTheDocument();
  });
});

describe("SchematicViewer symbols", () => {
  const RC = `.subckt rc in out vdd vss
XR1 in n1 vss rsil w=0.5u l=10u
XC1 n1 out cap_cmim w=10u l=10u
.ends rc
`;
  it("draws resistors and capacitors with their symbols (zig-zag, two plates), ending on the pins", () => {
    render(<SchematicViewer text={RC} debounceMs={0} top="rc" />);
    const r = document.querySelector('[data-dev="XR1"]')!;
    const c = document.querySelector('[data-dev="XC1"]')!;
    expect(r.querySelector('rect[rx="3"]')).toBeNull(); // no block
    expect(c.querySelector('rect[rx="3"]')).toBeNull();
    const rd = r.querySelector("g[transform] path")!.getAttribute("d")!;
    expect(rd.startsWith("M10 0")).toBe(true); // top terminal
    expect(rd.endsWith("V60")).toBe(true); // bottom terminal
    expect((rd.match(/L/g) ?? []).length).toBeGreaterThanOrEqual(6); // zig-zag
    const cd = c.querySelector("g[transform] path")!.getAttribute("d")!;
    expect(cd).toContain("M0 26H20");
    expect(cd).toContain("M0 34H20"); // two plates
    expect(r).toHaveTextContent("rsil");
    expect(c).toHaveTextContent("10u/10u");
  });
});
