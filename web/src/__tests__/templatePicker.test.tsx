import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { Design, OpInfo, StageStatus } from "../api/types";
import type { AlgorithmInfo } from "../api/algorithms";
import type { TemplateInfo } from "../api/templates";
import {
  canInsertDefault, cellOptionsFor, cellOptionsWith, filterParamDocs, setParamPath, defaultTemplate, groupTemplates, isTemplateFile, lastTemplateUsed, nextParams, parseTemplateParams, templateFileLabel, templateForFile,
  templateFromCellOptions, templateFromRequest, type TemplateForm,
} from "../lib/templates";
import { defaultNetlistFile, sanitizeNetlistFile } from "../lib/netlist";
import { cellGeneratorBlocker, cellRequestParams, needsTemplate } from "../lib/algorithms";

const mocks = vi.hoisted(() => ({
  plugins: vi.fn().mockResolvedValue([]), reloadPlugins: vi.fn(), op: vi.fn(), runStage: vi.fn(), layoutView: vi.fn().mockRejectedValue(new Error("no viewer")), layoutMarkers: vi.fn(),
  fetchAlgorithms: vi.fn(), fetchTemplates: vi.fn(), designs: vi.fn().mockResolvedValue([]), stageBackends: vi.fn().mockResolvedValue([]), deviceLibrary: vi.fn().mockResolvedValue(null),
  pdks: vi.fn().mockResolvedValue([]), netlist: vi.fn().mockResolvedValue({ text: "", diagnostics: [], devices: [], detected_pdk: null }), jobs: vi.fn().mockResolvedValue([]),
  fetchRoots: vi.fn(), fetchListing: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../api/algorithms", async (orig) => ({ ...(await orig<typeof import("../api/algorithms")>()), fetchAlgorithms: mocks.fetchAlgorithms }));
vi.mock("../api/templates", async (orig) => ({ ...(await orig<typeof import("../api/templates")>()), fetchTemplates: mocks.fetchTemplates }));
vi.mock("../api/files", async (orig) => ({ ...(await orig<typeof import("../api/files")>()), fetchRoots: mocks.fetchRoots, fetchListing: mocks.fetchListing }));
vi.mock("../lib/useJobData", () => ({ useJobData: (jobId: string | null) => ({ jobId, job: null, error: null, stream: { logs: [], logTimes: [], state: null, fraction: 0, message: "", lastSeq: -1, done: false }, artifacts: [], state: "queued", live: true }) }));
vi.mock("../components/OutputPanel", () => ({ OutputPanel: ({ jobId }: { jobId: string }) => <div data-testid="results-job">{jobId}</div> }));

import { DesignContext, type DesignCtx } from "../lib/designContext";
import { StagePage } from "../pages/StagePage";
import { TemplatePicker } from "../components/TemplatePicker";

const t = (name: string, extra: Partial<TemplateInfo> = {}): TemplateInfo => ({
  name, description: "", pdks: ["ihp-sg13g2"], schematic_only: false, package: "bag3_digital", label: name.split("/").at(-2) ?? name, params: null, ...extra,
});
const INV = t("data/bag3_digital/specs_gen/inv/gen.yaml", { description: "bag3_digital.layout.stdcells.gates.InvCore", params: { seg: 2, pinfo: { lch: 26 } } });
const INV_SCH = t("data/bag3_digital/specs_gen/inv_sch/gen.yaml", { schematic_only: true, description: "[schematic-only] bag3_digital.schematic.inv", params: { lch: 26, w_p: 4 } });
const INV_TAP = t("data/bag3_digital/specs_gen/inv_tap/gen.yaml", { description: "STDCellWrapper (InvCore)", params: { cls_name: "InvCore", draw_taps: "BOTH" } });
const AMP = t("data/analog/specs_gen/ota/gen.yaml", { package: "analog", label: "ota", params: { seg: 4 } });
const LIST = [INV, INV_SCH, INV_TAP, AMP];

describe("netlist file names", () => {
  it("defaults to the template name, with the same rule as the server", () => {
    expect(defaultNetlistFile("inv_analog")).toBe("inv_analog.sp");
    expect(defaultNetlistFile("pkg.mod.MyGen")).toBe("MyGen.sp");
    expect(defaultNetlistFile("data/bag3_digital/specs_gen/inv/gen.yaml")).toBe("inv.sp");
    expect(defaultNetlistFile("specs/inv_analog.yaml")).toBe("inv_analog.sp");
    expect(defaultNetlistFile("")).toBe("netlist.sp");
  });
  it("sanitises typed names and keeps a SPICE extension", () => {
    expect(sanitizeNetlistFile("")).toBe("");
    expect(sanitizeNetlistFile("my amp")).toBe("my_amp.sp");
    expect(sanitizeNetlistFile("../x/amp.cir")).toBe("amp.cir");
    expect(sanitizeNetlistFile("a\\b\\c")).toBe("c.sp");
  });
  it("restores the file name of the last From template run", () => {
    expect(templateFromRequest({ template: "t", netlist_file: "x.sp" })).toEqual({ template: "t", params: "", netlistFile: "x.sp" });
    expect(templateFromRequest({ template: "t" })).toEqual({ template: "t", params: "" });
  });
});

describe("template helpers", () => {
  it("groups by package, keeps order, packages without a name last", () => {
    const groups = groupTemplates([AMP, INV, { ...INV_TAP, package: "" }, INV_SCH]);
    expect(groups.map((g) => [g.package, g.templates.map((x) => x.label)])).toEqual([["analog", ["ota"]], ["bag3_digital", ["inv", "inv_sch"]], ["", ["inv_tap"]]]);
  });

  it("starts from the template From template used when it is usable, else the first usable one", () => {
    expect(defaultTemplate(LIST, "layout", INV_TAP.name)?.label).toBe("inv_tap");
    expect(defaultTemplate(LIST, "layout", INV_SCH.name)?.label).toBe("inv"); // schematic-only draws no layout
    expect(defaultTemplate(LIST, "netlist", INV_SCH.name)?.label).toBe("inv_sch");
    expect(defaultTemplate([INV_SCH], "layout")).toBeUndefined();
    // a template the backend marks `default` comes first when nothing was preferred
    const dflt = t("aicdo_bag_analog/inv_analog", { default: true });
    expect(defaultTemplate([INV_SCH, ...LIST, dflt], "layout")?.name).toBe(dflt.name);
    expect(defaultTemplate([INV_SCH, ...LIST, dflt], "layout", INV_TAP.name)?.label).toBe("inv_tap");
  });

  it("prefills the parameters from the template and keeps a user's edit", () => {
    expect(nextParams("", undefined, INV)).toBe(JSON.stringify(INV.params, null, 2));
    expect(nextParams(JSON.stringify(INV.params, null, 2), INV, AMP)).toBe(JSON.stringify(AMP.params, null, 2));
    expect(nextParams('{"seg": 8}', INV, AMP)).toBe('{"seg": 8}');
    expect(parseTemplateParams("")).toEqual({ ok: true, value: {} });
    expect(parseTemplateParams("[1]")).toMatchObject({ ok: false });
    expect(parseTemplateParams("{nope")).toMatchObject({ ok: false });
  });

  it("maps the form to cell options and back, and reads the last From template run", () => {
    expect(cellOptionsFor({ template: INV.name, params: '{"seg": 3}' })).toEqual({ specs_file: INV.name, params: '{"seg": 3}' });
    expect(cellOptionsFor({ template: "", params: "  " })).toEqual({});
    expect(templateFromCellOptions({ specs_file: INV.name, params: '{"seg": 3}' })).toEqual({ template: INV.name, params: '{"seg": 3}' });
    expect(templateFromCellOptions(undefined)).toEqual({ template: "", params: "" });
    expect(templateFromRequest({ template: "a.B", params: { seg: 1 } })).toEqual({ template: "a.B", params: '{\n  "seg": 1\n}' });
    const stages = [{ id: "netlist", label: "Netlist", default_action: "edit", state: { status: "done", action: "from_template", params: { template: INV.name } }, actions: [] }] as unknown as StageStatus[];
    expect(lastTemplateUsed(stages)).toBe(INV.name);
    expect(lastTemplateUsed([{ ...stages[0]!, state: { status: "done", action: "import" } }])).toBeNull();
    expect(lastTemplateUsed(null)).toBeNull();
  });

  it("a mode that needs a template keeps the other options when the template changes", () => {
    const rows: AlgorithmInfo = { name: "rows", label: "Split by Device Rows", description: "", options_schema: { type: "object", properties: {}, "x-request": { mode: "rows" }, "x-needs-template": true }, default: false, available: true };
    const devices: AlgorithmInfo = { ...rows, name: "devices", options_schema: { type: "object", properties: {}, "x-request": { mode: "devices" } } };
    expect(needsTemplate(rows)).toBe(true);
    expect(needsTemplate(devices)).toBe(false);
    expect(needsTemplate(undefined)).toBe(false);
    const before = { mode: "rows", taps: "both", specs_file: "ota_5t", params: '{"seg": 2}' };
    expect(cellOptionsWith(before, { template: "diff_pair", params: "" }, true)).toEqual({ mode: "rows", taps: "both", specs_file: "diff_pair" });
    expect(cellOptionsWith(before, { template: "diff_pair", params: "" }, false)).toEqual({ specs_file: "diff_pair" }); // plain template mode: as before
    expect(cellOptionsWith(undefined, { template: "ota_5t", params: "" }, true)).toEqual({ specs_file: "ota_5t" });
  });

  it("carries the shown cell generator's fixed options and blocks an unavailable one", () => {
    const a = (name: string, x?: Record<string, unknown>, extra: Partial<AlgorithmInfo> = {}): AlgorithmInfo => ({ name, label: name, description: "", options_schema: { type: "object", properties: {}, ...(x ? { "x-request": x } : {}) }, default: false, available: true, ...extra });
    const list = [a("inv", { specs_file: "/ws/inv.yaml" }, { default: true }), a("nand", { specs_file: "/ws/nand.yaml" })];
    expect(cellRequestParams({}, list)).toEqual({ options: { specs_file: "/ws/inv.yaml" } });
    expect(cellRequestParams({ options: { specs_file: "/ws/nand.yaml", params: "{}" } }, list)).toEqual({ options: { specs_file: "/ws/nand.yaml", params: "{}" } });
    const same = { options: { specs_file: "/ws/inv.yaml" } };
    expect(cellRequestParams(same, list)).toBe(same);
    expect(cellRequestParams({ keep: 1 }, [a("pcell")])).toEqual({ keep: 1 });
    expect(cellGeneratorBlocker([], {})).toBeNull();
    expect(cellGeneratorBlocker(list, {})).toBeNull();
    expect(cellGeneratorBlocker([a("template", undefined, { available: false, reason: "no specs under /ws" })], {})).toMatch(/no usable cell generator.*no specs under \/ws/);
  });
});

describe("TemplatePicker", () => {
  function Harness({ purpose = "netlist", lastUsed = null }: { purpose?: "netlist" | "layout"; lastUsed?: string | null }) {
    const [v, setV] = useState<TemplateForm>({ template: "", params: "" });
    return <><TemplatePicker backend="bag" purpose={purpose} templates={LIST} value={v} onChange={setV} lastUsed={lastUsed} /><pre data-testid="value">{JSON.stringify(v)}</pre></>;
  }

  it("shows the netlist file name for a netlist and defaults it to the template name", async () => {
    render(<Harness purpose="netlist" />);
    const field = screen.getByLabelText("netlist file name");
    expect(field).toHaveAttribute("placeholder", "template name");
    await userEvent.selectOptions(screen.getByLabelText("template"), INV.name);
    expect(field).toHaveAttribute("placeholder", "inv.sp");
    expect(screen.getByTestId("netlist-file-field")).toHaveTextContent("Empty means inv.sp");
    await userEvent.type(field, "my inv");
    expect(screen.getByTestId("value")).toHaveTextContent('"netlistFile":"my inv"');
    await userEvent.tab();
    expect(screen.getByTestId("value")).toHaveTextContent('"netlistFile":"my_inv.sp"');
    // picking another template keeps what the user typed
    await userEvent.selectOptions(screen.getByLabelText("template"), AMP.name);
    expect(screen.getByTestId("value")).toHaveTextContent('"netlistFile":"my_inv.sp"');
  });

  it("has no netlist file field when the picker is for a layout", () => {
    render(<Harness purpose="layout" />);
    expect(screen.queryByLabelText("netlist file name")).toBeNull();
  });

  it("groups by package, tags schematic-only templates, shows the description and prefills the parameters", async () => {
    render(<Harness purpose="layout" lastUsed={INV_TAP.name} />);
    const select = screen.getByLabelText("template") as HTMLSelectElement;
    expect([...select.querySelectorAll("optgroup")].map((g) => g.label)).toEqual(["bag3_digital", "analog"]);
    const sch = within(select).getByRole("option", { name: /inv_sch \[schematic-only\]/ }) as HTMLOptionElement;
    expect(sch.disabled).toBe(true);
    expect(within(select).getByRole("option", { name: /inv_tap \(From template\)/ })).toBeInTheDocument();
    await userEvent.selectOptions(select, INV.name);
    expect(screen.getByTestId("template-description")).toHaveTextContent("gates.InvCore");
    expect((screen.getByLabelText("template params") as HTMLTextAreaElement).value).toBe(JSON.stringify(INV.params, null, 2));
    await userEvent.selectOptions(select, INV_TAP.name);
    expect(screen.getByTestId("template-last-used")).toBeInTheDocument();
    expect((screen.getByLabelText("template params") as HTMLTextAreaElement).value).toContain("draw_taps");
  });

  it("flags bad JSON and takes a free-text class name under Advanced", async () => {
    render(<Harness />);
    await userEvent.selectOptions(screen.getByLabelText("template"), AMP.name);
    const area = screen.getByLabelText("template params");
    await userEvent.clear(area);
    await userEvent.type(area, "{{nope");
    expect(area).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText(/Template parameters:/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("template class"), "pkg.layout.Cls");
    expect((screen.getByLabelText("template") as HTMLSelectElement).value).toBe("__class__");
    expect(screen.getByTestId("value")).toHaveTextContent('"template":"pkg.layout.Cls"');
  });

  it("says why a backend lists no templates, with the backend's own reason, and still offers Browse and Advanced", async () => {
    const onChange = vi.fn();
    render(<TemplatePicker backend="bag" purpose="netlist" templates={[]} fileAccept={[".yaml", ".yml"]} value={{ template: "", params: "" }} onChange={onChange}
      messages={['BAG is not configured: no run_bag.sh under the default /home/me/Workspace/tools/bag; set [backends.bag] bag_home = "/path/to/bag" in aicdo.toml, or install BAG there with scripts/bag/install.sh']} />);
    const empty = screen.getByTestId("template-empty");
    expect(empty).toHaveTextContent("No templates found for bag: BAG is not configured: no run_bag.sh under the default /home/me/Workspace/tools/bag; set [backends.bag] bag_home");
    expect(empty).toHaveTextContent("browse for a template file (Browse...), or enter a class name under Advanced");
    expect(screen.getByRole("button", { name: "Browse for template" })).toBeInTheDocument();
    expect((screen.getByLabelText("template") as HTMLSelectElement).options[0]!.text).toBe("(none listed)");
    expect(screen.queryByTestId("templates-error")).toBeNull();
    // a backend whose templates are names only has no Browse: the empty state points at Advanced only
    render(<TemplatePicker backend="align" purpose="netlist" templates={[]} messages={["no examples under /align/examples"]} value={{ template: "", params: "" }} onChange={onChange} />);
    const second = screen.getAllByTestId("template-empty")[1]!;
    expect(second).toHaveTextContent("No templates found for align: no examples under /align/examples. You can still enter a class name under Advanced.");
    expect(screen.getAllByRole("button", { name: "Browse for template" })).toHaveLength(1);
    // a typed file path (Advanced) is shown as a file, not a class name
    await userEvent.click(screen.getAllByLabelText("template class")[0]!);
    await userEvent.paste("/x/my.yaml");
    expect(onChange).toHaveBeenLastCalledWith({ template: "/x/my.yaml", params: "" });
  });

  it("says when the list could not be fetched, and while it is being fetched", () => {
    const { rerender } = render(<TemplatePicker backend="bag" purpose="netlist" templates={[]} error={new Error("boom 500")} fileAccept={[".yaml"]} value={{ template: "", params: "" }} onChange={() => undefined} />);
    expect(screen.getByTestId("templates-error")).toHaveTextContent("Could not list the templates of bag: boom 500. You can still browse for a template file");
    expect(screen.queryByTestId("template-empty")).toBeNull();
    rerender(<TemplatePicker backend="bag" purpose="netlist" templates={[]} loading value={{ template: "", params: "" }} onChange={() => undefined} />);
    expect(screen.getByText("Looking for the templates of bag...")).toBeInTheDocument();
    expect(screen.queryByTestId("template-empty")).toBeNull();
    expect(screen.queryByTestId("templates-error")).toBeNull();
  });

  it("browses for a template file over the server's roots; a browsed listed template is picked by name", async () => {
    mocks.fetchRoots.mockReset().mockResolvedValue([
      { id: "project", label: "Project", path: "/p", kind: "project" },
      { id: "backend:bag:0", label: "BAG ws_ihp (ihp-sg13g2)", path: "/bag/ws_ihp", kind: "backend" },
    ]);
    mocks.fetchListing.mockReset().mockImplementation((root: string, path: string) => Promise.resolve(
      root === "backend:bag:0" && path === ""
        ? { root, path: "", abs: "/bag/ws_ihp", parent: null, entries: [{ name: "data", type: "dir", size: null, mtime: null }, { name: "notes.txt", type: "file", size: 3, mtime: null }, { name: "own.yaml", type: "file", size: 9, mtime: null }] }
        : { root, path, abs: `/${root === "project" ? "p" : "bag/ws_ihp"}${path ? "/" + path : ""}`, parent: path ? "" : null, entries: [] },
    ));
    const listed = { ...INV, path: "/bag/ws_ihp/" + INV.name };
    function Harness() {
      const [v, setV] = useState<TemplateForm>({ template: "", params: "" });
      return <><TemplatePicker backend="bag" purpose="netlist" templates={[listed, INV_SCH]} fileAccept={[".yaml", ".yml"]} value={v} onChange={setV} /><pre data-testid="value">{JSON.stringify(v)}</pre></>;
    }
    render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Browse for template" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Choose a file for template")).toBeInTheDocument();
    await userEvent.click(await within(dialog).findByRole("button", { name: "BAG ws_ihp (ihp-sg13g2)" }));
    const own = await within(dialog).findByRole("option", { name: /own\.yaml/ });
    expect(within(dialog).queryByRole("option", { name: /notes\.txt/ })).toBeNull(); // the accept filter is on
    await userEvent.click(own);
    await userEvent.click(within(dialog).getByRole("button", { name: "Select" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const select = screen.getByLabelText("template") as HTMLSelectElement;
    expect(select.selectedOptions[0]!.text).toBe("own.yaml (file)");
    expect(screen.getByTestId("template-file")).toHaveTextContent("/bag/ws_ihp/own.yaml");
    expect(screen.getByTestId("value")).toHaveTextContent('"template":"/bag/ws_ihp/own.yaml"');
    // the file is also in the Advanced field, and the select still lists the templates to switch back to
    expect((screen.getByLabelText("template class") as HTMLInputElement).value).toBe("/bag/ws_ihp/own.yaml");
    await userEvent.selectOptions(select, INV.name);
    expect(screen.getByTestId("value")).toHaveTextContent(`"template":"${INV.name}"`);
    expect(screen.queryByTestId("template-file")).toBeNull();
    // a browsed file that is a listed template is that template (by name, with its parameters)
    expect(templateForFile([listed], listed.path)).toEqual({ template: INV.name, info: listed });
    expect(templateForFile([listed], "/elsewhere/x.yaml")).toEqual({ template: "/elsewhere/x.yaml", info: undefined });
    expect(isTemplateFile("/a/b.YML", [".yaml", ".yml"])).toBe(true);
    expect(isTemplateFile("pkg.layout.Cls", [".yaml"])).toBe(false);
    expect(isTemplateFile("/a/b.yaml", [])).toBe(true); // no known extensions: a path is a file, a dotted class is not
    expect(isTemplateFile("pkg.layout.Cls", [])).toBe(false);
    expect(templateFileLabel("/bag/ws_ihp/own.yaml")).toBe("own.yaml");
  });
});

describe("template option docs", () => {
  const DOCS = {
    draw_taps: { description: "True to draw taps.", default: true, units: "", source: "tapped.py" },
    "params.seg_n": { description: "NMOS fingers.", default: 4, units: "fingers", source: "cs_amp.py" },
    "params.pinfo.lch": { description: "Channel length.", default: 26, units: "5 nm (26 = 0.13 um)", source: "data.py" },
    "params.pinfo.row_specs[].width": { description: "Row width.", default: [80, 120], units: "5 nm per finger", source: "data.py" },
    "params.pinfo.tr_widths": { description: "Track widths.", default: "<required>", units: "tracks", source: "data.py", required: true },
  };
  const DOC_T = t("aicdo_bag_analog/cs_amp", { package: "aicdo_bag_analog", label: "cs_amp", params: { draw_taps: true, params: { seg_n: 2 } }, param_docs: DOCS });

  it("filters by every word in the path, description and units", () => {
    expect(filterParamDocs(DOCS, "").length).toBe(5);
    expect(filterParamDocs(DOCS, "fingers nmos").map(([p]) => p)).toEqual(["params.seg_n"]);
    expect(filterParamDocs(DOCS, "TRACK").map(([p]) => p)).toEqual(["params.pinfo.tr_widths"]);
    expect(filterParamDocs(undefined, "x")).toEqual([]);
  });

  it("sets a dotted path in the params JSON, creating parents, and refuses a non-object parent", () => {
    expect(setParamPath("", "params.pinfo.lch", 26)).toBe(JSON.stringify({ params: { pinfo: { lch: 26 } } }, null, 2));
    expect(JSON.parse(setParamPath('{"params": {"seg_n": 2}}', "params.seg_n", 4) as string)).toEqual({ params: { seg_n: 4 } });
    expect(setParamPath('{"params": 3}', "params.seg_n", 4)).toBeNull();
    expect(setParamPath("not json", "a", 1)).toBeNull();
    expect(canInsertDefault("params.seg_n", DOCS["params.seg_n"])).toBe(true);
    expect(canInsertDefault("params.pinfo.row_specs[].width", DOCS["params.pinfo.row_specs[].width"])).toBe(false);
    expect(canInsertDefault("params.pinfo.tr_widths", DOCS["params.pinfo.tr_widths"])).toBe(false);
  });

  function Harness() {
    const [v, setV] = useState({ template: DOC_T.name, params: JSON.stringify(DOC_T.params, null, 2) });
    return <TemplatePicker backend="bag" purpose="netlist" templates={[DOC_T]} value={v} onChange={setV} />;
  }

  it("lists the options of the picked template, searches them and inserts a default", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByText(/Options/));
    expect(screen.getAllByTestId("template-option").length).toBe(5);
    await userEvent.type(screen.getByLabelText("search options"), "channel");
    const rows = screen.getAllByTestId("template-option");
    expect(rows.length).toBe(1);
    expect(rows[0]).toHaveTextContent("params.pinfo.lch");
    expect(within(rows[0] as HTMLElement).getByTestId("option-default")).toHaveTextContent("26");
    await userEvent.click(screen.getByLabelText("set params.pinfo.lch"));
    expect(JSON.parse((screen.getByLabelText("template params") as HTMLTextAreaElement).value)).toEqual({ draw_taps: true, params: { seg_n: 2, pinfo: { lch: 26 } } });
    await userEvent.clear(screen.getByLabelText("search options"));
    expect((screen.getByLabelText("set params.pinfo.tr_widths") as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows no Options panel for a template without docs", () => {
    render(<TemplatePicker backend="bag" purpose="netlist" templates={[INV]} value={{ template: INV.name, params: "" }} onChange={() => undefined} />);
    expect(screen.queryByTestId("template-options")).toBeNull();
  });
});

describe("StagePage with templates", () => {
  const design: Design = { name: "d1", pdk: "ihp-sg13g2", top: "inv", netlist: "netlist.sp", layout: null, stages: {}, created_at: "", updated_at: "" };
  const cellOp: OpInfo = { name: "layout.create_from_netlist", domain: "layout", summary: "Create", result: {}, request: { type: "object", properties: { name: { type: "string" }, options: { type: "object" } } } };
  const tplOp: OpInfo = { name: "netlist.from_template", domain: "netlist", summary: "From template", result: {}, request: { type: "object", required: ["template"], properties: { template: { type: "string" }, params: { type: "object" }, name: { type: "string" }, format: { type: "string", enum: ["spice", "cdl"] }, out_dir: { type: "string" } } } };
  const bagOk = { backend: "bag", ok: true, reason: "available", needs_export: false };
  const cellStages = (netlistState: StageStatus["state"] = { status: "done" }): StageStatus[] => [
    { id: "netlist", label: "Netlist", default_action: "edit", state: netlistState, actions: [{ id: "from_template", label: "From template", op: "netlist.from_template", reads: [], writes: ["netlist"], missing_inputs: [], default_backend: "bag", backends: [bagOk] }] },
    { id: "cell", label: "Cell creation", default_action: "from_netlist", state: { status: "idle" }, actions: [{ id: "from_netlist", label: "From netlist", op: "layout.create_from_netlist", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "bag", backends: [bagOk] }] },
  ];
  const wrap = (stage: string, action: string | null, stages: StageStatus[]) => {
    const ctx: DesignCtx = { name: "d1", design, stages, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
    return <DesignContext.Provider value={ctx}><StagePage design="d1" stage={stage} action={action} /></DesignContext.Provider>;
  };
  const alg = (name: string, specs: string, d = false, available = true): AlgorithmInfo => ({ name, label: name, description: "", options_schema: { type: "object", properties: {}, "x-request": { specs_file: specs } }, default: d, available });

  beforeEach(() => {
    mocks.runStage.mockReset().mockResolvedValue({ id: "j1", state: "queued" });
    // BAG's listing says its cell creation runs from a template (template_driven), which is what makes Cell creation
    // show the template picker rather than the backend's cell generators
    mocks.fetchTemplates.mockReset().mockResolvedValue({ ok: true, messages: ["4 templates"], templates: LIST, template_driven: true });
    mocks.fetchAlgorithms.mockReset().mockImplementation((_b: string, kind: string) => Promise.resolve(kind === "cell" ? [alg(INV.name, "/ws/" + INV.name, true), alg(INV_SCH.name, "/ws/" + INV_SCH.name, false, false)] : []));
    HTMLCanvasElement.prototype.getContext = (() => null) as never;
  });

  it("From template: picks a template for the process, prefills its params and sends template + params", async () => {
    mocks.op.mockReset().mockResolvedValue(tplOp);
    render(wrap("netlist", "from_template", cellStages()));
    const select = (await screen.findByLabelText("template")) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe(INV.name)); // the first usable template, with its params
    expect(mocks.fetchTemplates).toHaveBeenCalledWith("bag", "ihp-sg13g2");
    expect(screen.queryByTestId("field-template")).toBeNull(); // the plain text field is replaced by the picker
    await userEvent.selectOptions(select, INV_SCH.name);
    expect(screen.getByTestId("template-schematic-only")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]![2]).toMatchObject({ action: "from_template", params: { template: INV_SCH.name, params: { lch: 26, w_p: 4 } } });
  });

  it("Cell creation with bag: preselects the template From template used and sends specs_file + params", async () => {
    mocks.op.mockReset().mockResolvedValue(cellOp);
    render(wrap("cell", null, cellStages({ status: "done", action: "from_template", params: { template: INV_TAP.name, params: { cls_name: "InvCore" } } })));
    const select = (await screen.findByLabelText("template")) as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe(INV_TAP.name));
    expect(screen.getByTestId("template-last-used")).toBeInTheDocument();
    expect(within(select).getByRole("option", { name: /inv_sch \[schematic-only\]/ })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    const params = mocks.runStage.mock.calls[0]![2].params as { options: { specs_file: string; params: string } };
    expect(params.options.specs_file).toBe(INV_TAP.name);
    expect(JSON.parse(params.options.params)).toEqual(INV_TAP.params);
  });

  it("Cell creation without a template list: the shown generator's fixed options are in the request, and an unavailable one blocks the run", async () => {
    mocks.op.mockReset().mockResolvedValue(cellOp);
    mocks.fetchTemplates.mockResolvedValue({ ok: true, messages: [], templates: [] });
    render(wrap("cell", null, cellStages()));
    const select = (await screen.findByLabelText("cell")) as HTMLSelectElement;
    expect(select.value).toBe(INV.name);
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ })); // the select was never touched
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]![2]).toMatchObject({ params: { options: { specs_file: "/ws/" + INV.name } } });
  });

  it("Cell creation, one cell per row: the template picker stays next to the mode, with the taps option, and the request carries mode, taps and the template", async () => {
    mocks.op.mockReset().mockResolvedValue(cellOp);
    const mode = (name: string, label: string, x: Record<string, unknown>, extra: Record<string, unknown> = {}): AlgorithmInfo => ({
      name, label, description: "", default: false, available: true,
      options_schema: { type: "object", properties: { taps: { type: "string", enum: ["both", "one", "none"], default: "one", title: "Bulk taps" } }, "x-request": x, ...extra },
    });
    mocks.fetchAlgorithms.mockReset().mockImplementation((_b: string, kind: string) => Promise.resolve(kind === "cell" ? [
      alg(INV.name, "/ws/" + INV.name, true),
      mode("devices", "Split by Cells", { mode: "devices" }),
      mode("rows", "Split by Device Rows", { mode: "rows" }, { "x-needs-template": true }),
    ] : []));
    render(wrap("cell", null, cellStages()));
    const modeSel = (await screen.findByLabelText("cell mode")) as HTMLSelectElement;
    expect(within(modeSel).getByRole("option", { name: "Split by Device Rows" })).toBeInTheDocument();
    await userEvent.selectOptions(modeSel, "rows");
    // the mode's own options show, and so does the template picker (its templates are what the rows come from)
    expect(await screen.findByLabelText("template")).toBeInTheDocument();
    expect(screen.getAllByLabelText(/Bulk taps/i).length).toBeGreaterThan(0);
    expect(screen.queryByLabelText("cell")).toBeNull(); // no second generator select beside the mode select
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    const params = mocks.runStage.mock.calls[0]![2].params as { options: Record<string, unknown> };
    expect(params.options["mode"]).toBe("rows");
    expect(typeof params.options["specs_file"]).toBe("string");
    // the devices mode still hides the template picker
    await userEvent.selectOptions(modeSel, "devices");
    await waitFor(() => expect(screen.queryByLabelText("template")).toBeNull());
  });

  it("Cell creation with an empty BAG workspace: the picker shows the reason and Run explains instead of submitting", async () => {
    mocks.op.mockReset().mockResolvedValue(cellOp);
    mocks.fetchTemplates.mockResolvedValue({ ok: true, messages: [], templates: [] });
    mocks.fetchAlgorithms.mockImplementation(() => Promise.resolve([{ name: "template", label: "BAG template", description: "", options_schema: { type: "object", properties: {} }, default: false, available: false, reason: "no generator specs found under /bag/ws_ihp/data/**/specs_gen/**/*.yaml" }]));
    render(wrap("cell", null, cellStages()));
    await screen.findByLabelText("cell");
    expect(screen.getByRole("list", { name: "unavailable cells" })).toHaveTextContent("/bag/ws_ihp/data");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/bag: no usable cell generator.*\/bag\/ws_ihp\/data/);
    expect(mocks.runStage).not.toHaveBeenCalled();
  });

  const NOT_CONFIGURED = 'BAG is not configured: no run_bag.sh under the default /home/me/Workspace/tools/bag; set [backends.bag] bag_home = "/path/to/bag" in aicdo.toml, or install BAG there with scripts/bag/install.sh';

  it("From template with BAG unconfigured: the picker stays, says why with the fix, offers Browse, and Run asks for a template", async () => {
    mocks.op.mockReset().mockResolvedValue(tplOp);
    mocks.fetchTemplates.mockResolvedValue({ ok: false, messages: [NOT_CONFIGURED], templates: [], template_driven: true, template_files: [".yaml", ".yml"] });
    render(wrap("netlist", "from_template", cellStages()));
    const empty = await screen.findByTestId("template-empty");
    expect(empty).toHaveTextContent("No templates found for bag: BAG is not configured: no run_bag.sh under the default /home/me/Workspace/tools/bag; set [backends.bag] bag_home");
    expect(screen.getByRole("button", { name: "Browse for template" })).toBeInTheDocument();
    expect(screen.queryByTestId("field-template")).toBeNull(); // never the bare text field
    expect(screen.queryByTestId("field-params")).toBeNull();
    expect(screen.getByTestId("backend-note")).toHaveTextContent("No templates for ihp-sg13g2 (see Template below).");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("pick a template: bag generates the netlist from a template");
    expect(mocks.runStage).not.toHaveBeenCalled();
    // a path typed under Advanced is a template file and is sent as `template`
    await userEvent.type(screen.getByLabelText("template class"), "/bag/ws_ihp/own.yaml");
    expect((screen.getByLabelText("template") as HTMLSelectElement).selectedOptions[0]!.text).toBe("own.yaml (file)");
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]![2]).toMatchObject({ action: "from_template", params: { template: "/bag/ws_ihp/own.yaml" } });
  });

  it("Generation on BAG shows the template picker (no free-text path field) and sends the picked template", async () => {
    const genOp: OpInfo = { name: "generator.generate", domain: "generator", summary: "Generate", result: {}, request: { type: "object", properties: { template: { type: "string" }, params: { type: "object" }, outputs: { type: "array", items: { type: "string", enum: ["gds", "spice"] } } } } };
    mocks.op.mockReset().mockResolvedValue(genOp);
    const stages: StageStatus[] = [{ id: "generation", label: "Generation", default_action: "generate", state: { status: "idle" }, actions: [{ id: "generate", label: "Generate", op: "generator.generate", reads: ["netlist"], writes: ["layout"], missing_inputs: [], default_backend: "bag", backends: [{ ...bagOk, template_driven: true }] }] }];
    render(wrap("generation", null, stages));
    const select = (await screen.findByLabelText("template")) as HTMLSelectElement;
    expect(select.tagName).toBe("SELECT");
    expect(screen.queryByLabelText("generator params")).toBeNull(); // the picker owns the parameters
    await waitFor(() => expect(select.value).toBe(INV.name)); // preselected, like Cell creation
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    await waitFor(() => expect(mocks.runStage).toHaveBeenCalled());
    expect(mocks.runStage.mock.calls[0]![2]).toMatchObject({ action: "generate", params: { template: INV.name, outputs: ["gds"] } });
  });

  it("From template: the backend select marks template-driven backends and the help line counts the templates; a fetch error shows in the picker", async () => {
    mocks.op.mockReset().mockResolvedValue(tplOp);
    const stages = cellStages();
    stages[0]!.actions[0]!.backends = [{ ...bagOk, template_driven: true }, { backend: "other", ok: false, reason: "does not list templates", needs_export: false }];
    render(wrap("netlist", "from_template", stages));
    await screen.findByLabelText("template");
    const options = [...(screen.getByLabelText("backend") as HTMLSelectElement).options].map((o) => o.text);
    expect(options).toEqual(["default: bag (template-driven)", "other - unavailable: does not list templates"]);
    await waitFor(() => expect(screen.getByTestId("backend-note")).toHaveTextContent("4 templates for ihp-sg13g2."));
  });

  it("From template with BAG unavailable (no usable backend, no default): the picker still asks bag and shows its reason", async () => {
    mocks.op.mockReset().mockResolvedValue(tplOp);
    mocks.fetchTemplates.mockResolvedValue({ ok: false, messages: [NOT_CONFIGURED], templates: [], template_driven: true, template_files: [".yaml"] });
    const stages = cellStages();
    stages[0]!.actions[0]!.default_backend = null;
    stages[0]!.actions[0]!.backends = [{ backend: "bag", ok: false, reason: `unavailable (${NOT_CONFIGURED})`, needs_export: false, template_driven: true }];
    render(wrap("netlist", "from_template", stages));
    expect(await screen.findByTestId("template-empty")).toHaveTextContent("No templates found for bag: BAG is not configured");
    expect(mocks.fetchTemplates).toHaveBeenCalledWith("bag", "ihp-sg13g2");
    expect(screen.queryByTestId("field-template")).toBeNull();
    expect(screen.getByRole("button", { name: "Browse for template" })).toBeInTheDocument();
    expect([...(screen.getByLabelText("backend") as HTMLSelectElement).options].map((o) => o.text)).toEqual(["default (auto)", `bag (template-driven) - unavailable: unavailable (${NOT_CONFIGURED})`]);
  });

  it("From template: a failed template fetch shows in the picker and the backend help line, with Browse still there", async () => {
    mocks.op.mockReset().mockResolvedValue(tplOp);
    mocks.fetchTemplates.mockRejectedValue(new Error("502 bad gateway"));
    render(wrap("netlist", "from_template", cellStages()));
    expect(await screen.findByTestId("templates-error")).toHaveTextContent("Could not list the templates of bag: 502 bad gateway");
    expect(screen.getByTestId("backend-note")).toHaveTextContent("Its templates could not be listed (see Template below).");
    expect(screen.queryByTestId("field-template")).toBeNull();
    expect(screen.getByRole("button", { name: "Browse for template" })).toBeInTheDocument(); // unfiltered: the list said nothing about file types
    expect(screen.getByLabelText("template class")).toBeInTheDocument();
  });

  it("Cell creation with BAG unconfigured: the template picker (not the generator list) says why, and Run asks for a template", async () => {
    mocks.op.mockReset().mockResolvedValue(cellOp);
    mocks.fetchTemplates.mockResolvedValue({ ok: false, messages: [NOT_CONFIGURED], templates: [], template_driven: true, template_files: [".yaml", ".yml"] });
    render(wrap("cell", null, cellStages()));
    expect(await screen.findByTestId("template-empty")).toHaveTextContent("set [backends.bag] bag_home");
    expect(screen.queryByLabelText("cell")).toBeNull();
    expect(screen.getByRole("button", { name: "Browse for template" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Run stage/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("pick a template: bag draws a parameterized template and ignores the netlist");
    expect(mocks.runStage).not.toHaveBeenCalled();
  });
});
