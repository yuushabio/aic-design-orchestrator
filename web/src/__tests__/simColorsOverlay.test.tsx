import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Trace } from "../api/types";

const mocks = vi.hoisted(() => ({ job: vi.fn() }));
vi.mock("../store/settings", () => ({ api: { job: mocks.job, artifacts: vi.fn().mockResolvedValue([]) }, useSettings: (sel?: (s: { token: string }) => unknown) => (sel ? sel({ token: "" }) : { token: "" }) }));

import { SimResults } from "../components/SimResults";

const f = [1, 10, 100, 1e3];
const ac = (name: string, y: number[]): Trace => ({ name, analysis: "ac", x_label: "frequency", x: f, y });
const run = (): Trace[] => [ac("vdb(out)", [25, 24, 12, -5]), ac("vp(out)", [-1, -20, -80, -120])];

describe("colours of overlaid runs", () => {
  it("are shared per signal across runs, and independent between magnitude and phase", async () => {
    localStorage.clear();
    mocks.job.mockResolvedValue({ id: "2", op: "sim.run", backend: "ngspice", request: {}, state: "succeeded", result: { vectors: run() } });
    const { container } = render(<SimResults design="ovc" kind="amp_open" result={{ vectors: run() }} jobId="1" artifacts={[]} label="run 1" runs={[{ id: "2", label: "run 2" }]} />);
    await userEvent.selectOptions(screen.getByLabelText("overlay run"), "2");
    await screen.findAllByRole("img", { name: /2 traces/ });
    // legend swatches carry the run tag; picking the one of run 1 recolours the signal in both runs
    fireEvent.click(screen.getByRole("button", { name: "colour of vp(out) @ run 1" }));
    fireEvent.click(within(screen.getByRole("group", { name: "palette for vp(out) @ run 1" })).getByRole("button", { name: "colour 4" }));
    const strokes = [...container.querySelectorAll("polyline")].map((p) => (p as SVGElement).style.stroke);
    // both runs of vp(out) take the picked colour; vdb(out) does not
    expect(strokes.filter((s) => s === "var(--s4)").length).toBe(2);
    expect(JSON.parse(localStorage.getItem("aicdo.sim-plot.ovc.amp_open") ?? "{}").colors).toEqual({ "ac|vp(out)": 3 });
  });
});
