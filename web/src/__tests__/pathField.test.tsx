import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { JsonSchema } from "../api/types";
import type { FileRoot, FsListing } from "../api/files";
import { acceptsName, crumbs, formatSize, loadRecent, mainUpload, pathSpec, pushRecent } from "../lib/pathField";

const mocks = vi.hoisted(() => ({ fetchRoots: vi.fn(), fetchListing: vi.fn(), uploadBatch: vi.fn() }));
vi.mock("../api/files", async (orig) => ({ ...(await orig<typeof import("../api/files")>()), fetchRoots: mocks.fetchRoots, fetchListing: mocks.fetchListing, uploadBatch: mocks.uploadBatch }));

import { PathField } from "../components/PathField";
import { SchemaForm } from "../components/SchemaForm";
import { DesignContext, type DesignCtx } from "../lib/designContext";

const ROOTS: FileRoot[] = [
  { id: "project", label: "Project", path: "/proj", kind: "project" },
  { id: "design", label: "Design ota", path: "/proj/.aicdo/designs/ota", kind: "design" },
  { id: "pdk:ihp-sg13g2", label: "PDK ihp-sg13g2", path: "/pdk/ihp", kind: "pdk" },
];
const LISTINGS: Record<string, FsListing> = {
  "project:": { root: "project", path: "", abs: "/proj", parent: null, entries: [
    { name: "schem", type: "dir", size: null, mtime: 1 }, { name: "notes.txt", type: "file", size: 12, mtime: 1 }, { name: "top.sch", type: "file", size: 2048, mtime: 1 },
  ] },
  "project:schem": { root: "project", path: "schem", abs: "/proj/schem", parent: "", entries: [
    { name: "ota.sch", type: "file", size: 300, mtime: 1 }, { name: "ota.sym", type: "file", size: 100, mtime: 1 },
  ] },
  "pdk:ihp-sg13g2:": { root: "pdk:ihp-sg13g2", path: "", abs: "/pdk/ihp", parent: null, entries: [{ name: "libs.tech", type: "dir", size: null, mtime: 1 }] },
};
const spec = { kind: "file" as const, accept: [".sch"] };

function wrap(children: React.ReactNode, name: string | null = "ota") {
  const ctx: DesignCtx = { name, design: null, stages: null, error: null, refresh: vi.fn(), flowJob: null, setFlowJob: vi.fn(), designsVersion: 0, bumpDesigns: vi.fn() };
  return <DesignContext.Provider value={ctx}>{children}</DesignContext.Provider>;
}

function Harness({ initial = "" }: { initial?: string }) {
  const [v, setV] = useState<string | undefined>(initial || undefined);
  return <><PathField id="f" field="source_path" spec={spec} value={v ?? ""} onChange={setV} /><output data-testid="out">{v ?? "(unset)"}</output></>;
}

beforeEach(() => {
  localStorage.clear();
  mocks.fetchRoots.mockReset().mockResolvedValue(ROOTS);
  mocks.fetchListing.mockReset().mockImplementation((root: string, path: string) => {
    const l = LISTINGS[`${root}:${path}`];
    return l ? Promise.resolve(l) : Promise.reject(new Error(`no listing ${root}:${path}`));
  });
  mocks.uploadBatch.mockReset();
});

describe("path helpers", () => {
  it("reads x-path, filters by accept, picks the main upload", () => {
    const s: JsonSchema = { type: "string", "x-path": { kind: "file", accept: [".SCH", ".mag"] } };
    expect(pathSpec(s)).toEqual({ kind: "file", accept: [".sch", ".mag"] });
    expect(pathSpec({ type: "string" })).toBeNull();
    expect(pathSpec({ type: "string", "x-path": { kind: "dir" } })).toEqual({ kind: "dir", accept: [] });
    expect(acceptsName("OTA.sch", [".sch"])).toBe(true);
    expect(acceptsName("ota.sym", [".sch"])).toBe(false);
    expect(acceptsName("anything", [])).toBe(true);
    expect(mainUpload([{ name: "a.sym" }, { name: "b.sch" }], [".sch"])?.name).toBe("b.sch");
    expect(mainUpload([{ name: "a.sym" }], [".sch"])?.name).toBe("a.sym");
    expect(crumbs("Project", "a/b")).toEqual([{ label: "Project", path: "" }, { label: "a", path: "a" }, { label: "b", path: "a/b" }]);
    expect(formatSize(null)).toBe("");
    expect(formatSize(2048)).toBe("2.0 kB");
  });

  it("keeps recent paths per field, newest first, capped", () => {
    for (let i = 0; i < 10; i++) pushRecent("f", `/p/${i}`);
    expect(loadRecent("f")).toHaveLength(8);
    expect(loadRecent("f")[0]).toBe("/p/9");
    pushRecent("f", "/p/5");
    expect(loadRecent("f").slice(0, 2)).toEqual(["/p/5", "/p/9"]);
    expect(loadRecent("other")).toEqual([]);
  });
});

describe("PathField", () => {
  it("browses the roots with breadcrumbs, enters a directory on double click and selects a file", async () => {
    render(wrap(<Harness />));
    await userEvent.click(screen.getByRole("button", { name: "Browse for source_path" }));
    const dialog = await screen.findByRole("dialog");
    const rootsNav = within(dialog).getByRole("navigation", { name: "roots" });
    expect(await within(rootsNav).findByRole("button", { name: "Project" })).toHaveAttribute("aria-pressed", "true");
    expect(within(rootsNav).getByRole("button", { name: "PDK ihp-sg13g2" })).toBeInTheDocument();
    const list = within(dialog).getByRole("listbox", { name: "entries" });
    await within(list).findByText("top.sch");
    const names = within(list).getAllByRole("option").map((o) => o.querySelector("span")?.textContent);
    expect(names).toEqual(["schem", "top.sch"]); // dirs first; notes.txt hidden by the .sch filter
    await userEvent.click(within(dialog).getByLabelText(/only .sch/));
    expect(within(list).getAllByRole("option").map((o) => o.querySelector("span")?.textContent)).toEqual(["schem", "notes.txt", "top.sch"]);
    await userEvent.dblClick(within(list).getByText("schem"));
    await waitFor(() => expect(mocks.fetchListing).toHaveBeenCalledWith("project", "schem", "ota"));
    expect(await within(dialog).findByText("ota.sch")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("breadcrumbs")).toHaveTextContent("Projectschem");
    await userEvent.click(within(dialog).getByText("ota.sch"));
    expect(within(dialog).getByRole("button", { name: "Select" })).toBeEnabled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Select" }));
    expect(screen.getByTestId("out")).toHaveTextContent("/proj/schem/ota.sch");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(loadRecent("source_path")).toEqual(["/proj/schem/ota.sch"]);
    const input = document.getElementById("f") as HTMLInputElement; // with recent paths it is a combobox (datalist), not a textbox
    expect(input.title).toBe("/proj/schem/ota.sch");
  });

  it("never asks the server for a path outside a root: paths are root id + relative path", async () => {
    render(wrap(<Harness />));
    await userEvent.click(screen.getByRole("button", { name: "Browse for source_path" }));
    await screen.findByRole("dialog");
    await waitFor(() => expect(mocks.fetchListing).toHaveBeenCalledWith("project", "", "ota"));
    await userEvent.click(screen.getByRole("button", { name: "PDK ihp-sg13g2" }));
    await waitFor(() => expect(mocks.fetchListing).toHaveBeenCalledWith("pdk:ihp-sg13g2", "", "ota"));
    for (const call of mocks.fetchListing.mock.calls) expect(String(call[1])).not.toMatch(/^\/|\.\./);
  });

  it("uploads several files and fills in the main one", async () => {
    mocks.uploadBatch.mockResolvedValue({ batch: "b1", dir: "/proj/.aicdo/designs/ota/uploads/b1", files: [
      { name: "ota.sym", path: "/proj/.aicdo/designs/ota/uploads/b1/ota.sym", size: 1 },
      { name: "ota.sch", path: "/proj/.aicdo/designs/ota/uploads/b1/ota.sch", size: 2 },
    ] });
    render(wrap(<Harness />));
    const input = screen.getByLabelText("source_path upload") as HTMLInputElement;
    expect(input.multiple).toBe(true);
    expect(input.accept).toBe(""); // companion files (.sym) must be selectable with the .sch
    await userEvent.upload(input, [new File(["s"], "ota.sym"), new File(["c"], "ota.sch")]);
    await waitFor(() => expect(mocks.uploadBatch).toHaveBeenCalledWith("ota", expect.any(Array)));
    expect(mocks.uploadBatch.mock.calls[0]![1]).toHaveLength(2);
    expect(await screen.findByTestId("out")).toHaveTextContent("/proj/.aicdo/designs/ota/uploads/b1/ota.sch");
    expect(screen.getByText(/Uploaded 2 files to/)).toBeInTheDocument();
  });

  it("disables Upload without a design and keeps typing by hand", async () => {
    render(wrap(<Harness />, null));
    expect(screen.getByRole("button", { name: "Upload for source_path" })).toBeDisabled();
    await userEvent.type(document.getElementById("f") as HTMLInputElement, "/x/y.sch");
    expect(screen.getByTestId("out")).toHaveTextContent("/x/y.sch");
  });
});

describe("SchemaForm renders a path field for x-path", () => {
  it("shows Browse for the marked field and a plain input for the others", () => {
    const schema: JsonSchema = { type: "object", required: ["source_path"], properties: {
      source_path: { type: "string", "x-path": { kind: "file", accept: [".sch"] } },
      top: { type: "string" },
    } };
    render(wrap(<SchemaForm schema={schema} value={{ source_path: "/a/very/long/path/to/the/schematic/file.sch" }} onChange={() => undefined} />));
    const field = screen.getByTestId("field-source_path");
    expect(within(field).getByRole("button", { name: "Browse for source_path" })).toBeInTheDocument();
    expect(within(field).getByRole("textbox")).toHaveAttribute("title", "/a/very/long/path/to/the/schematic/file.sch");
    expect(within(screen.getByTestId("field-top")).queryByRole("button")).toBeNull();
  });
});
