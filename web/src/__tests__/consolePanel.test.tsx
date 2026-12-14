import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { initialStream } from "../lib/jobEvents";
import { ratioFromKey } from "../lib/splitter";
import type { JobData } from "../lib/useJobData";
import { ConsolePanel } from "../components/ConsolePanel";
import { DataPanel } from "../components/DataPanel";
import { useConsole } from "../store/console";

const data = (over: Partial<JobData> = {}): JobData => ({
  jobId: "j1", job: null, error: null, artifacts: [], state: "running", live: true,
  stream: { ...initialStream, logs: ["placing 3 devices", "warning: grid snapped", "ERROR: boom"], logTimes: [1000, 2000, 3000] },
  ...over,
});

beforeEach(() => { act(() => useConsole.getState().clear()); });

describe("ConsolePanel", () => {
  it("shows job log lines and UI messages, filters by level and clears", async () => {
    render(<ConsolePanel data={data()} />);
    act(() => useConsole.getState().push("info", "Placing: Place submitted (job j1)"));
    const log = screen.getByRole("log", { name: "log" });
    expect(within(log).getAllByText(/placing 3 devices|grid snapped|boom|submitted/)).toHaveLength(4);
    await userEvent.click(screen.getByRole("button", { name: "info" }));
    expect(within(log).queryByText("placing 3 devices")).toBeNull();
    expect(within(log).getByText("ERROR: boom")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "info" }));
    await userEvent.click(screen.getByRole("button", { name: /Clear/ }));
    expect(within(log).getByText("(no log output)")).toBeInTheDocument();
  });

  it("has an autoscroll toggle", async () => {
    render(<ConsolePanel data={data()} />);
    const btn = screen.getByRole("button", { name: /Autoscroll/ });
    expect(btn).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(btn);
    expect(btn).toHaveAttribute("aria-pressed", "false");
  });
});

describe("DataPanel", () => {
  it("lists metrics and outputs and the request / raw result as trees", async () => {
    const job = {
      id: "j1", op: "layout.place", backend: "native", state: "succeeded", run_dir: "/r", events: [], error: null,
      created_at: "", started_at: null, finished_at: null,
      request: { cell: "inv", options: { seed: 3 } }, result: { ok: true, metrics: { hpwl: 12.5, area: 4 } },
    } as const;
    render(<DataPanel data={data({ job: job as never, artifacts: [{ name: "placed.gds", size: 2048 }], state: "succeeded", live: false })} netlist={null} />);
    expect(screen.getByRole("table", { name: "metrics" })).toHaveTextContent("12.5");
    expect(screen.getByRole("table", { name: "output files" })).toHaveTextContent("placed.gds");
    await userEvent.click(screen.getByText("Request"));
    expect(screen.getAllByRole("tree", { name: "json" })[0]).toHaveTextContent("inv");
  });
});

describe("horizontal splitter keys", () => {
  it("moves with Up / Down and ignores Left / Right", () => {
    expect(ratioFromKey("ArrowUp", 0.5, 1000, 120, true)).toBeLessThan(0.5);
    expect(ratioFromKey("ArrowDown", 0.5, 1000, 120, true)).toBeGreaterThan(0.5);
    expect(ratioFromKey("ArrowLeft", 0.5, 1000, 120, true)).toBeNull();
  });
});
