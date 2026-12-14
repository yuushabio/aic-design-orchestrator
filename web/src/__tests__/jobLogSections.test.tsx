import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { initialStream } from "../lib/jobEvents";
import { groupSections, jobEntries, sectionTitle } from "../lib/consoleLog";
import type { JobData } from "../lib/useJobData";
import { ConsolePanel } from "../components/ConsolePanel";
import { useConsole } from "../store/console";

const LOG = [
  "== Header ==",
  "job: 00001-aa   op: layout.create_from_netlist",
  "backend: native - Native layout engine 1.0",
  "== Inputs ==",
  "abstract blocks: none",
  "== Progress ==",
  "[10:00:01 +0.5s]  10% generating 3 device cell(s)",
  "== Result ==",
  "status: ok",
  "== Warnings (1) ==",
  "  - warning: grid snapped",
];

const data = (): JobData => ({
  jobId: "j1", job: null, error: null, artifacts: [], state: "succeeded", live: false,
  stream: { ...initialStream, logs: LOG, logTimes: LOG.map((_, i) => 1000 + i) },
});

beforeEach(() => { act(() => useConsole.getState().clear()); });

describe("job log sections", () => {
  it("parses section markers", () => {
    expect(sectionTitle("== Header ==")).toBe("Header");
    expect(sectionTitle("job: 1")).toBeNull();
    const groups = groupSections(jobEntries("j", LOG, undefined));
    expect(groups.map((g) => g.title)).toEqual(["Header", "Inputs", "Progress", "Result", "Warnings (1)"]);
    expect(groups[1]!.entries.map((e) => e.text)).toEqual(["abstract blocks: none"]);
  });

  it("shows sections, folds one, and highlights warnings", async () => {
    render(<ConsolePanel data={data()} />);
    const log = screen.getByRole("log", { name: "log" });
    expect(within(log).getByText("abstract blocks: none")).toBeInTheDocument();
    expect(within(log).queryByText("== Inputs ==")).toBeNull(); // markers are headings, not lines
    const head = within(log).getByRole("button", { name: /Inputs/ });
    expect(head).toHaveAttribute("aria-expanded", "true");
    await userEvent.click(head);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(within(log).queryByText("abstract blocks: none")).toBeNull();
    expect(within(log).getByText(/job: 00001-aa/)).toBeInTheDocument(); // other sections stay open
    const warn = log.querySelector('[data-section="Warnings (1)"]');
    expect(warn).toHaveAttribute("data-warning", "true");
    expect(within(warn as HTMLElement).getByText(/grid snapped/)).toBeInTheDocument();
  });

  it("counts lines without the markers", () => {
    render(<ConsolePanel data={data()} />);
    expect(screen.getByText(/6 lines/)).toBeInTheDocument();
  });
});
