import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ActionStatus, Design } from "../api/types";
import type { DesignRenders, RenderInfo } from "../api/renders";
import { CURRENT, choiceSource, stageDefault, sourceBackends } from "../lib/renderSource";

const mocks = vi.hoisted(() => ({ fetchRenders: vi.fn(), job: vi.fn() }));
vi.mock("../api/renders", () => ({ fetchRenders: mocks.fetchRenders, fetchRenderView: vi.fn(), createCellRenders: vi.fn() }));
vi.mock("../store/settings", () => ({ api: { job: mocks.job }, useSettings: () => ({ token: "" }) }));

// Stand-in viewers exposing the source and the state key they are given.
vi.mock("../components/LayoutViewer", () => ({
  LayoutPanel: ({ design, stateKey }: { design: { name: string }; stateKey?: string }) => <div data-testid="panel-current" data-statekey={stateKey ?? ""}>current layout of {design.name}</div>,
  LayoutViewer: ({ source, stateKey }: { source: Record<string, unknown>; stateKey?: string }) => (
    <div data-testid="viewer-solo" data-source={String(source["kind"] === "render" ? source["job"] : source["kind"])} data-preview={String(source["preview"] === true)} data-statekey={stateKey ?? ""} />
  ),
}));

import { RenderPanel } from "../components/RenderPanel";

const base = (over: Partial<RenderInfo>): RenderInfo => ({
  job: "00001-n", backend: "native", op: "layout.create_from_netlist", action: "from_netlist", stage: "cell", created_at: "2026-11-08T10:00:00Z", finished_at: null,
  layout: null, gds: "gallery.gds", cell: "AICDO_GALLERY", viewable: true, reason: null, snapshot: true, current: false, gallery: true, preview: true,
  metrics: {}, drc: null, badges: [], render_only: false, placement: false, ...over,
});
const nativeCell = base({});
const aiclCell = base({ job: "00002-q", backend: "aicl-copilot-studio", created_at: "2026-11-08T10:01:00Z", gallery: false, preview: false, gds: "canvas.gds", cell: null });
const cellRenders = (cur: string | null): DesignRenders => ({
  design: "d1", stage: "cell",
  backends: [
    { backend: "native", renders: [{ ...nativeCell, current: cur === nativeCell.job }] },
    { backend: "aicl-copilot-studio", renders: [{ ...aiclCell, current: cur === aiclCell.job }] },
  ],
});
const act: ActionStatus = {
  id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "native",
  backends: [{ backend: "native", ok: true, reason: "", needs_export: false }, { backend: "aicl-copilot-studio", ok: true, reason: "", needs_export: false }],
};
const design: Design = {
  name: "d1", pdk: "ihp", top: "ota5", netlist: "n.sp", layout: { kind: "native", run_dir: "/r", cell: "ota5", backend: "native" },
  stages: { cell: { status: "done", last_job: "00001-n" } }, created_at: "", updated_at: "u2",
};

beforeEach(() => { mocks.fetchRenders.mockReset().mockResolvedValue(cellRenders(null)); });

describe("stageDefault for Cell creation", () => {
  const src = (cur: string | null) => sourceBackends(act, cellRenders(cur));

  it("is a concrete job (its preview when it has one), never the design's layout, even when a cell job is current", () => {
    expect(stageDefault(src("00001-n"), "cell")).toEqual({ job: "00001-n", preview: true });
    expect(stageDefault(src(null), "cell")).toEqual({ job: "00002-q" }); // newest viewable; aicl has no separate preview
    expect(stageDefault(src("00002-q"), "cell")).toEqual({ job: "00002-q" });
    expect(stageDefault([], "cell")).toEqual(CURRENT); // nothing created yet
  });

  it("other stages are unchanged: the design's layout when it is the stage's own", () => {
    expect(stageDefault(src("00001-n"))).toEqual(CURRENT);
    expect(stageDefault(src("00001-n"), "placing")).toEqual(CURRENT);
  });

  it("the preview choice reaches the viewer source", () => {
    expect(choiceSource("d1", { job: "00001-n", preview: true })).toEqual({ kind: "render", design: "d1", job: "00001-n", preview: true });
    expect(choiceSource("d1", { job: "00001-n" })).toEqual({ kind: "render", design: "d1", job: "00001-n" });
  });
});

describe("Cell creation across the flow rail", () => {
  it("shows the newest cell render's own layout once the design layout moved on to Placing (not the design's current layout)", async () => {
    render(<RenderPanel design={design} stage="cell" act={act} />);
    const viewer = await screen.findByTestId("viewer-solo");
    expect(viewer).toHaveAttribute("data-source", "00002-q");
    expect(screen.queryByTestId("panel-current")).toBeNull();
  });

  it("is the cell's preview (the devices row) both while it is the design's layout and after Placing replaced it", async () => {
    mocks.fetchRenders.mockResolvedValue(cellRenders("00001-n"));
    const first = render(<RenderPanel design={design} stage="cell" act={act} />);
    const before = await screen.findByTestId("viewer-solo");
    expect(before).toHaveAttribute("data-source", "00001-n");
    expect(before).toHaveAttribute("data-preview", "true");
    first.unmount();
    // the rail: Placing ran, the design's layout is the placement; the cell stage is mounted again
    mocks.fetchRenders.mockResolvedValue(cellRenders(null));
    render(<RenderPanel design={{ ...design, updated_at: "u3" }} stage="cell" act={act} />);
    await waitFor(() => expect(screen.getByTestId("viewer-solo")).toHaveAttribute("data-statekey", "d1|cell"));
    expect(screen.queryByTestId("panel-current")).toBeNull(); // never the design's layout (the placement)
  });

  it("keeps the user's pick and the viewer's state key after a remount, and falls back when the pick is gone", async () => {
    mocks.fetchRenders.mockResolvedValue(cellRenders("00002-q"));
    const first = render(<RenderPanel design={design} stage="cell" act={act} />);
    await userEvent.click(await screen.findByRole("button", { name: "render source" }));
    await userEvent.click(within(screen.getByTestId("source-native")).getByRole("option"));
    const picked = screen.getByTestId("viewer-solo");
    expect(picked).toHaveAttribute("data-source", "00001-n");
    expect(picked).toHaveAttribute("data-preview", "true");
    expect(picked).toHaveAttribute("data-statekey", "d1|cell");
    first.unmount();

    const second = render(<RenderPanel design={design} stage="cell" act={act} />);
    expect(screen.getByTestId("viewer-solo")).toHaveAttribute("data-source", "00001-n"); // at once, before the list reloads
    await waitFor(() => expect(mocks.fetchRenders).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId("viewer-solo")).toHaveAttribute("data-source", "00001-n");
    second.unmount();

    // the picked render was deleted: back to the stage default
    mocks.fetchRenders.mockResolvedValue({ ...cellRenders("00002-q"), backends: [cellRenders("00002-q").backends[1]!] });
    render(<RenderPanel design={design} stage="cell" act={act} />);
    await waitFor(() => expect(screen.getByTestId("viewer-solo")).toHaveAttribute("data-source", "00002-q"));
  });

  it("another design has its own pick and state key", async () => {
    mocks.fetchRenders.mockResolvedValue(cellRenders("00002-q"));
    const first = render(<RenderPanel design={design} stage="cell" act={act} />);
    await userEvent.click(await screen.findByRole("button", { name: "render source" }));
    await userEvent.click(within(screen.getByTestId("source-native")).getByRole("option"));
    first.unmount();
    render(<RenderPanel design={{ ...design, name: "d2" }} stage="cell" act={act} />);
    const v = await screen.findByTestId("viewer-solo");
    expect(v).toHaveAttribute("data-source", "00002-q");
    expect(v).toHaveAttribute("data-statekey", "d2|cell");
  });
});

describe("a run that finishes after the design was already updated", () => {
  // The server records a run on the design (updated_at, last_job) inside the job, before the job is SUCCEEDED; the render
  // list only holds succeeded jobs. The list fetched when the design changed therefore lacks the new job, and nothing
  // changed afterwards to fetch it again: the canvas stayed on the old cell until a remount (cycling the flow rail).
  it("refetches the list until the stage's last job shows up, and shows it without a remount", async () => {
    const newest = { ...aiclCell, job: "00003-q", created_at: "2026-11-08T10:05:00Z" };
    const withNew: DesignRenders = { design: "d1", stage: "cell", backends: [{ backend: "native", renders: [nativeCell] }, { backend: "aicl-copilot-studio", renders: [newest, aiclCell] }] };
    mocks.fetchRenders.mockReset().mockResolvedValueOnce(cellRenders(null)).mockResolvedValue(withNew);
    mocks.job.mockReset().mockResolvedValueOnce({ id: "00003-q", state: "running" }).mockResolvedValue({ id: "00003-q", state: "succeeded" });
    const d = { ...design, updated_at: "u9", stages: { cell: { status: "done", last_job: "00003-q" } } } as Design;
    render(<RenderPanel design={d} stage="cell" act={act} />);
    expect(await screen.findByTestId("viewer-solo")).toHaveAttribute("data-source", "00002-q");
    await waitFor(() => expect(screen.getByTestId("viewer-solo")).toHaveAttribute("data-source", "00003-q"), { timeout: 6000 });
  }, 10000);
});

describe("an imported GDS on the Cell rail", () => {
  // Uploading a GDS records a layout.import_gds job on the design (backend "upload"); its render is the design's current layout.
  const importAct: ActionStatus = {
    id: "import_gds", label: "Import GDS", op: "layout.import_gds", reads: [], writes: ["layout"], missing_inputs: [], default_backend: "aicl-copilot-studio",
    backends: [{ backend: "aicl-copilot-studio", ok: true, reason: "", needs_export: false }],
  };
  const imported = base({ job: "00003-u", backend: "upload", op: "layout.import_gds", action: "import_gds", created_at: "2026-11-08T10:09:00Z", gds: "lay.gds", cell: "ota5", gallery: false, current: true });
  const withImport: DesignRenders = { design: "d1", stage: "cell", backends: [...cellRenders(null).backends, { backend: "upload", renders: [imported] }] };
  const importedDesign: Design = { ...design, layout: { kind: "gds", path: "/d/lay.gds", cell: "ota5" }, updated_at: "u5", stages: { cell: { status: "done", action: "import_gds", last_job: "00003-u" } } } as Design;

  it("is the stage default over the older cell renders, as the job's preview", () => {
    expect(stageDefault(sourceBackends(importAct, withImport), "cell")).toEqual({ job: "00003-u", preview: true });
  });

  it("shows on the canvas after the import, as the current layout", async () => {
    mocks.fetchRenders.mockResolvedValue(withImport);
    render(<RenderPanel design={importedDesign} stage="cell" act={importAct} />);
    const viewer = await screen.findByTestId("viewer-solo");
    expect(viewer).toHaveAttribute("data-source", "00003-u");
    expect(viewer).toHaveAttribute("data-preview", "true");
    expect(screen.queryByTestId("panel-current")).toBeNull();
  });
});
