import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { TbKind, Testbenches } from "../api/sim";
import type { Job } from "../api/types";
import fixture from "./fixtures/tbAmp.json";

const kinds = fixture["_kinds"] as unknown as TbKind[];
const testbenches: Testbenches = { kinds, roles: fixture["_roles"] as string[] };

const mocks = vi.hoisted(() => ({ deleteJob: vi.fn(), clearJobs: vi.fn(), artifacts: vi.fn(), job: vi.fn() }));
vi.mock("../api/sim", () => ({ fetchTestbenches: () => Promise.resolve(testbenches) }));
vi.mock("../store/settings", () => ({
  api: { deleteJob: mocks.deleteJob, clearJobs: mocks.clearJobs, artifacts: mocks.artifacts, job: mocks.job },
  useSettings: () => ({ token: "" }),
}));

import { SimRunCards, runTestbench } from "../components/SimRunCards";
import { resetTestbenchKinds } from "../lib/tbKinds";
import { useBackendTitles } from "../lib/backendTitle";
import { when } from "../lib/simSource";

const job = (id: string, over: Partial<Job> = {}, measures: Record<string, number | string> = { gain_db: 42.123, ugbw_hz: 2.5e8, pm_deg: 61 }): Job => ({
  id, op: "sim.run", backend: "ngspice", state: "succeeded", run_dir: "/r", events: [], error: null, created_at: "2026-11-20T10:15:00", started_at: null, finished_at: null,
  request: { netlist_path: "/d/netlist.sp", testbench: { kind: "amp_open", targets: { gain_db: ">=40", pm_deg: ">=70" } } },
  result: { measures, vectors: [{ name: "vdb(out)", analysis: "ac", x_label: "frequency", x: [1, 10], y: [40, 30] }] }, ...over,
} as Job);

beforeEach(() => {
  resetTestbenchKinds();
  localStorage.clear();
  mocks.deleteJob.mockReset().mockResolvedValue({ deleted: "x" });
  mocks.clearJobs.mockReset().mockResolvedValue({ dry_run: false, deleted: [], skipped: [], bytes: 0 });
  mocks.artifacts.mockReset().mockResolvedValue([]);
});

describe("simulation result cards", () => {
  it("reads the class and targets a run recorded", () => {
    expect(runTestbench(job("1"))).toEqual({ kind: "amp_open", targets: { gain_db: ">=40", pm_deg: ">=70" } });
    expect(runTestbench({ request: {} })).toBeNull();
    expect(runTestbench({ request: { testbench: { kind: "inv_vtc" } } })).toEqual({ kind: "inv_vtc", targets: {} });
  });

  it("shows one card per run: class, source, badge, metrics with units and pass / fail against the targets", async () => {
    render(<SimRunCards design="d" jobs={[job("7"), job("6", { request: { netlist_path: "/r/x_extracted.cir" }, result: { measures: { vsw: 0.6 } } })]} />);
    const card = await screen.findByRole("article", { name: "run 7" });
    await waitFor(() => expect(card).toHaveTextContent("Amplifier, open loop"));
    expect(within(card).getByText("ok")).toBeInTheDocument();
    expect(card).toHaveTextContent("netlist · ngspice");
    expect(card).toHaveTextContent("1/2 targets met");
    const table = within(card).getByRole("table", { name: "measures" });
    const row = (name: string) => within(table).getByText(name).closest("tr") as HTMLElement;
    expect(row("DC gain")).toHaveTextContent("42.123 dB");
    expect(row("DC gain")).toHaveTextContent(">=40");
    expect(row("DC gain")).toHaveTextContent("✓ pass");
    expect(row("Phase margin")).toHaveTextContent("✗ fail");
    expect(row("Unity-gain frequency")).toHaveTextContent("250MHz");
    // a run without a recorded class is a custom setup, and without targets it has no target column
    const other = screen.getByRole("article", { name: "run 6" });
    expect(other).toHaveTextContent("Custom setup");
    expect(other).toHaveTextContent("extracted layout");
    expect(within(other).queryByText("Target")).toBeNull();
  });

  it("badges a failed run and shows why", async () => {
    render(<SimRunCards design="d" jobs={[job("3", { state: "failed", error: "ngspice exited with 1", result: null })]} />);
    const card = await screen.findByRole("article", { name: "run 3" });
    expect(within(card).getByText("failed")).toBeInTheDocument();
    expect(within(card).getByRole("alert")).toHaveTextContent("ngspice exited with 1");
    expect(within(card).queryByRole("table")).toBeNull();
    expect(within(card).getByLabelText("compare run 3")).toBeDisabled();
  });

  it("opens the plots of a card on demand", async () => {
    render(<SimRunCards design="plots" jobs={[job("7"), job("6")]} />);
    const card = await screen.findByRole("article", { name: "run 7" });
    expect(within(card).queryByRole("img")).toBeNull();
    await userEvent.click(within(card).getByRole("button", { name: "Plots" }));
    expect(await within(card).findByRole("img", { name: /ac.*1 trace/ })).toBeInTheDocument();
    expect(mocks.artifacts).toHaveBeenCalledWith("7");
    // the metrics are not repeated under the plots, but the run can be laid over another
    expect(within(card).getAllByRole("table", { name: "measures" })).toHaveLength(1);
    expect(within(card).getByLabelText("overlay run")).toBeInTheDocument();
    localStorage.removeItem("aicdo.sim-plot.plots");
  });

  it("starts the plots of the shown run open", async () => {
    render(<SimRunCards design="shown" jobs={[job("7"), job("6")]} selectedId="6" />);
    const card = await screen.findByRole("article", { name: "run 6" });
    expect(await within(card).findByRole("img", { name: /ac.*1 trace/ })).toBeInTheDocument();
    expect(within(screen.getByRole("article", { name: "run 7" })).queryByRole("img")).toBeNull();
    localStorage.removeItem("aicdo.sim-plot.shown");
  });

  it("compares two ticked runs side by side with the change", async () => {
    render(<SimRunCards design="d" jobs={[job("7", {}, { gain_db: 40, ugbw_hz: 1e8 }), job("6", {}, { gain_db: 36, ugbw_hz: 1e8 }), job("5")]} />);
    await screen.findByRole("article", { name: "run 7" });
    expect(screen.queryByRole("article", { name: "comparison" })).toBeNull();
    await userEvent.click(screen.getByLabelText("compare run 7"));
    await userEvent.click(screen.getByLabelText("compare run 6"));
    const cmp = await screen.findByRole("article", { name: "comparison" });
    const gain = within(within(cmp).getByRole("table", { name: "comparison table" })).getByText("DC gain").closest("tr") as HTMLElement;
    expect(gain).toHaveTextContent("40 dB");
    expect(gain).toHaveTextContent("36 dB");
    expect(gain).toHaveTextContent("-10%");
    // a third tick drops the oldest pick
    await userEvent.click(screen.getByLabelText("compare run 5"));
    expect(screen.getByLabelText("compare run 7")).not.toBeChecked();
  });

  describe("comparison names", () => {
    const src = (p: string) => ({ netlist_path: p, testbench: { kind: "amp_open", targets: {} } });
    const compare = async (a: Job, b: Job) => {
      render(<SimRunCards design="d" jobs={[a, b]} />);
      await screen.findByRole("article", { name: `run ${a.id}` });
      await userEvent.click(screen.getByLabelText(`compare run ${a.id}`));
      await userEvent.click(screen.getByLabelText(`compare run ${b.id}`));
      const cmp = await screen.findByRole("article", { name: "comparison" });
      return { cmp, heads: within(within(cmp).getByRole("table", { name: "comparison table" })).getAllByRole("columnheader") };
    };
    beforeEach(() => { useBackendTitles.setState({ titles: { ngspice: "ngspice", vacask: "VACASK" } }); });
    afterEach(() => { useBackendTitles.setState({ titles: {} }); });

    it("names different backends by title and source, ids only in tooltips", async () => {
      const { cmp, heads } = await compare(job("00012-c981a8", { request: src("/d/ota_5t.sp") }), job("00013-e70c2b", { backend: "vacask", request: src("/d/ota_5t.sp") }));
      expect(cmp).toHaveTextContent("Comparisonngspice against VACASK");
      expect(heads[1]).toHaveTextContent(/^ngspice \(ota_5t\.sp\)$/);
      expect(heads[2]).toHaveTextContent(/^VACASK \(ota_5t\.sp\)$/);
      expect(cmp).not.toHaveTextContent("00012");
      expect(cmp.querySelector("[title*='00012-c981a8']")).not.toBeNull();
      expect(within(cmp).getByText("VACASK", { selector: "span" })).toHaveAttribute("title", expect.stringContaining("00013-e70c2b"));
      expect(heads[1]).toHaveAttribute("title", expect.stringContaining("00012-c981a8"));
      expect(heads[2]).toHaveAttribute("title", expect.stringContaining("00013-e70c2b"));
    });

    it("same backend, different sources: the source tells them apart", async () => {
      const { cmp, heads } = await compare(job("1", { request: src("/d/a.sp") }), job("2", { request: src("/d/b.sp") }));
      expect(cmp).toHaveTextContent("Comparisonngspice (a.sp) against ngspice (b.sp)");
      expect(heads[1]).toHaveTextContent(/^ngspice \(a\.sp\)$/);
      expect(heads[2]).toHaveTextContent(/^ngspice \(b\.sp\)$/);
    });

    it("same backend and source: the run time tells them apart", async () => {
      const { cmp, heads } = await compare(job("1", { created_at: "2026-11-20T10:15:00" }), job("2", { created_at: "2026-11-20T11:30:00" }));
      const t1 = when("2026-11-20T10:15:00"), t2 = when("2026-11-20T11:30:00");
      expect(cmp).toHaveTextContent(`Comparisonngspice (${t1}) against ngspice (${t2})`);
      expect(heads[1]).toHaveTextContent(`ngspice (netlist, ${t1})`);
      expect(heads[2]).toHaveTextContent(`ngspice (netlist, ${t2})`);
    });

    it("identical times fall back to the run ids", async () => {
      const { cmp, heads } = await compare(job("run-a"), job("run-b"));
      expect(cmp).toHaveTextContent("Comparisonngspice (run-a) against ngspice (run-b)");
      expect(heads[1]).toHaveTextContent("ngspice (netlist, run-a)");
      expect(heads[2]).toHaveTextContent("ngspice (netlist, run-b)");
    });
  });

  it("removes one run, and all of them after a confirmation", async () => {
    const onChanged = vi.fn();
    render(<SimRunCards design="d" jobs={[job("7"), job("6"), job("5", { state: "running" })]} onChanged={onChanged} />);
    await screen.findByRole("article", { name: "run 7" });
    expect(screen.getByLabelText("remove run 5")).toBeDisabled(); // still running
    await userEvent.click(screen.getByLabelText("remove run 6"));
    await waitFor(() => expect(mocks.deleteJob).toHaveBeenCalledWith("6"));
    expect(onChanged).toHaveBeenCalledTimes(1);

    await userEvent.click(screen.getByRole("button", { name: /Delete all/ }));
    expect(mocks.clearJobs).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenCalledWith({ ids: ["7", "6"] }));
    expect(onChanged).toHaveBeenCalledTimes(2);
  });

  it("says what a delete refused", async () => {
    mocks.deleteJob.mockRejectedValue(new Error("job 7 is the design's current layout"));
    render(<SimRunCards design="d" jobs={[job("7")]} />);
    await userEvent.click(await screen.findByLabelText("remove run 7"));
    expect(await screen.findByRole("alert")).toHaveTextContent("current layout");
  });

  it("invites a first run when there is none", () => {
    render(<SimRunCards design="d" jobs={[]} />);
    expect(screen.getByText(/No simulation yet/)).toBeInTheDocument();
  });
});
