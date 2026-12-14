import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ActionStatus, Design, Job, StageStatus } from "../api/types";

const mocks = vi.hoisted(() => ({ runFlow: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { StageInputs } from "../components/StageTemplate";
import { FlowDialog, decidedLater } from "../components/FlowDialog";
import { GenerationForm, emptyGen } from "../components/Panels";
import { JobTable } from "../pages/Jobs";

const design: Design = { name: "d1", pdk: "ihp-sg13g2", top: "ota5t", netlist: "netlist.sp", layout: null, stages: {}, created_at: "", updated_at: "" };

describe("StageInputs top cell", () => {
  it("is a select of the netlist's subckts that reports the pick", async () => {
    const onTop = vi.fn();
    render(<StageInputs design={design} name="d1" missing={[]} tops={["leaf", "ota5t"]} onTop={onTop} />);
    const sel = screen.getByRole("combobox", { name: "top cell" });
    expect(sel).toHaveValue("ota5t");
    await userEvent.selectOptions(sel, "leaf");
    expect(onTop).toHaveBeenCalledWith("leaf");
  });

  it("keeps a top the netlist no longer has visible, and is plain text without choices", () => {
    const { rerender } = render(<StageInputs design={design} name="d1" missing={[]} tops={["qa_bag"]} onTop={vi.fn()} />);
    expect(screen.getByRole("option", { name: "ota5t" })).toBeInTheDocument();
    rerender(<StageInputs design={design} name="d1" missing={[]} />);
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.getByTestId("top-cell")).toHaveTextContent("ota5t");
  });
});

const act = (id: string, reads: string[], writes: string[], ok: boolean): ActionStatus => ({
  id, label: id, op: `x.${id}`, reads, writes, missing_inputs: [], default_backend: null,
  backends: [{ backend: "b", ok, reason: ok ? "available" : "no layout", needs_export: false }],
});
const stages: StageStatus[] = [
  { id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" }, actions: [act("from_netlist", ["netlist"], ["layout"], true)] },
  { id: "placing", label: "Placing", default_action: "place", state: { status: "idle" }, actions: [act("place", ["layout"], ["layout"], false)] },
  { id: "routing", label: "Routing", default_action: "route", state: { status: "idle" }, actions: [act("route", ["layout"], ["layout"], false)] },
] as StageStatus[];

describe("Run flow dialog", () => {
  it("later stages are decided when the flow reaches them, not judged on the current layout", () => {
    expect(decidedLater("placing", { cell: true, placing: true }, {}, stages)).toBe(true);
    expect(decidedLater("routing", { placing: true, routing: true }, {}, stages)).toBe(true);
    expect(decidedLater("placing", { placing: true }, {}, stages)).toBe(false); // nothing earlier produces the layout
    expect(decidedLater("cell", { cell: true }, {}, stages)).toBe(false);
  });

  it("shows the neutral label for a later stage and the warning only when nothing earlier makes its input", () => {
    render(<FlowDialog design="d1" stages={stages} initial={["cell", "placing"]} onClose={vi.fn()} onStarted={vi.fn()} />);
    expect(screen.getByText("decided when the flow reaches it")).toBeInTheDocument();
    expect(screen.queryByText("no usable backend")).toBeNull();
  });

  it("still warns when the first stage of the flow has no usable backend", () => {
    render(<FlowDialog design="d1" stages={stages} initial={["placing"]} onClose={vi.fn()} onStarted={vi.fn()} />);
    expect(screen.getByText("no usable backend")).toBeInTheDocument();
  });
});

describe("GenerationForm", () => {
  it("shows the free-text template fields, or the picker the page passes in their place", () => {
    const { rerender } = render(<GenerationForm value={emptyGen} onChange={vi.fn()} op={null} />);
    expect(screen.getByLabelText("template")).toBeInTheDocument();
    rerender(<GenerationForm value={emptyGen} onChange={vi.fn()} op={null} templateSlot={<div data-testid="picker" />} />);
    expect(screen.getByTestId("picker")).toBeInTheDocument();
    expect(screen.queryByLabelText("template")).toBeNull();
    expect(screen.queryByLabelText("generator params")).toBeNull();
  });
});

describe("Job table", () => {
  it("keeps a job id in one piece so a narrow table does not break it into short lines", () => {
    const job = { id: "00126-982bcc", op: "layout.place", backend: "native", state: "succeeded", created_at: "2026-11-01T00:00:00Z", params: {}, result: null } as unknown as Job;
    render(<JobTable jobs={[job]} empty="none" />);
    const cell = screen.getByRole("link", { name: "00126-982bcc" }).closest("td")!;
    expect(cell.className).toMatch(/jobId/);
  });
});
