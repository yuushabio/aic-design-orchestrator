import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import type { TemplateInfo } from "../api/templates";
import { isUserTemplate, suggestCopyName, templateNameProblem, type TemplateForm } from "../lib/templates";

const mocks = vi.hoisted(() => ({ copyTemplate: vi.fn(), saveTemplate: vi.fn(), deleteTemplate: vi.fn(), fetchTemplates: vi.fn() }));
vi.mock("../api/templates", async (orig) => ({ ...(await orig<typeof import("../api/templates")>()), ...mocks }));

import { TemplatePicker, type TemplateManage } from "../components/TemplatePicker";

const info = (label: string, extra: Partial<TemplateInfo> = {}): TemplateInfo => ({
  name: `/b/${label}/gen.yaml`, description: "", pdks: ["ihp-sg13g2"], schematic_only: false, package: "pkg", label, params: { tap_side: "both" },
  source: "bundled", readonly: true, ...extra,
});
const BUNDLED = info("inv_analog", { package: "aicdo_bag_analog" });
const USER = info("inv_left", { package: "user", source: "user", readonly: false, params: { tap_side: "left" } });

function Harness({ list, start, reload }: { list: TemplateInfo[]; start: TemplateInfo; reload?: () => Promise<TemplateInfo[]> }) {
  const [v, setV] = useState<TemplateForm>({ template: start.name, params: JSON.stringify(start.params, null, 2) });
  const manage: TemplateManage = { backend: "bag", pdk: "ihp-sg13g2", userDir: "/proj/.aicdo/templates/bag", reload: reload ?? (async () => list) };
  return <><TemplatePicker backend="bag" purpose="layout" templates={list} value={v} onChange={setV} manage={manage} /><pre data-testid="value">{JSON.stringify(v)}</pre></>;
}

beforeEach(() => { Object.values(mocks).forEach((m) => m.mockReset()); });

describe("template helpers for user templates", () => {
  it("tells user templates from bundled ones", () => {
    expect(isUserTemplate(USER)).toBe(true);
    expect(isUserTemplate(BUNDLED)).toBe(false);
    expect(isUserTemplate(undefined)).toBe(false);
    expect(isUserTemplate({ ...USER, readonly: true })).toBe(false);
  });
  it("checks new names like the server and refuses a taken one", () => {
    const list = [BUNDLED, USER];
    expect(templateNameProblem("ok_name-1", list)).toBeNull();
    for (const bad of ["", "../x", "a/b", "x.yaml", "1a", "a b"]) expect(templateNameProblem(bad, list)).toMatch(/Start with a letter/);
    expect(templateNameProblem("inv_analog", list)).toMatch(/already exists \(bundled\)/);
    expect(templateNameProblem("inv_left", list)).toMatch(/already exists \(user\)/);
  });
  it("suggests a free copy name", () => {
    expect(suggestCopyName(BUNDLED, [BUNDLED])).toBe("inv_analog_copy");
    expect(suggestCopyName(BUNDLED, [BUNDLED, info("inv_analog_copy")])).toBe("inv_analog_copy2");
  });
});

describe("TemplatePicker user template actions", () => {
  it("marks a bundled template read-only and offers copy actions but no Save or Delete", () => {
    render(<Harness list={[BUNDLED, USER]} start={BUNDLED} />);
    expect(screen.getByTestId("template-source")).toHaveTextContent("bundled (read-only)");
    expect(screen.getByRole("button", { name: "Copy template" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save as copy" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
  });

  it("marks a user template and offers Save and Delete too", () => {
    render(<Harness list={[BUNDLED, USER]} start={USER} />);
    expect(screen.getByTestId("template-source")).toHaveTextContent("user");
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Delete" })).toBeEnabled();
  });

  it("shows no actions when the backend keeps no user templates", () => {
    render(<TemplatePicker backend="bag" purpose="layout" templates={[BUNDLED]} value={{ template: BUNDLED.name, params: "" }} onChange={() => undefined} />);
    expect(screen.queryByTestId("template-manage")).toBeNull();
  });

  it("Save as copy asks a name, sends the edited parameters and picks the new template", async () => {
    const made = info("my_left", { package: "user", source: "user", readonly: false, params: { tap_side: "left" } });
    mocks.copyTemplate.mockResolvedValue(made);
    const reload = vi.fn().mockResolvedValue([BUNDLED, made]);
    render(<Harness list={[BUNDLED]} start={BUNDLED} reload={reload} />);
    const area = screen.getByLabelText("template params");
    await userEvent.clear(area);
    await userEvent.click(area);
    await userEvent.paste('{"tap_side": "left"}');
    await userEvent.click(screen.getByRole("button", { name: "Save as copy" }));
    const name = screen.getByLabelText("new template name");
    expect(name).toHaveValue("inv_analog_copy");
    await userEvent.clear(name);
    await userEvent.type(name, "my_left");
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(mocks.copyTemplate).toHaveBeenCalledWith("bag", BUNDLED.name, "my_left", { tap_side: "left" }, "ihp-sg13g2"));
    await waitFor(() => expect(screen.getByTestId("value")).toHaveTextContent(JSON.stringify(made.name)));
    expect(reload).toHaveBeenCalled();
    expect(screen.getByTestId("value")).toHaveTextContent("left");
  });

  it("Copy template sends no parameters (an unchanged copy)", async () => {
    mocks.copyTemplate.mockResolvedValue(info("c1", { source: "user", readonly: false }));
    render(<Harness list={[BUNDLED]} start={BUNDLED} />);
    await userEvent.click(screen.getByRole("button", { name: "Copy template" }));
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(mocks.copyTemplate).toHaveBeenCalledWith("bag", BUNDLED.name, "inv_analog_copy", undefined, "ihp-sg13g2"));
  });

  it("refuses an invalid or taken name before asking the server", async () => {
    render(<Harness list={[BUNDLED, USER]} start={BUNDLED} />);
    await userEvent.click(screen.getByRole("button", { name: "Copy template" }));
    const name = screen.getByLabelText("new template name");
    await userEvent.clear(name);
    await userEvent.type(name, "../evil");
    expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
    expect(screen.getByTestId("template-name-problem")).toHaveTextContent(/Start with a letter/);
    await userEvent.clear(name);
    await userEvent.type(name, "inv_left");
    expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
    expect(screen.getByTestId("template-name-problem")).toHaveTextContent(/already exists/);
    expect(mocks.copyTemplate).not.toHaveBeenCalled();
  });

  it("Save overwrites the picked user template with the edited parameters", async () => {
    mocks.saveTemplate.mockResolvedValue({ ...USER, params: { tap_side: "right" } });
    render(<Harness list={[BUNDLED, USER]} start={USER} />);
    const area = screen.getByLabelText("template params");
    await userEvent.clear(area);
    await userEvent.click(area);
    await userEvent.paste('{"tap_side": "right"}');
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mocks.saveTemplate).toHaveBeenCalledWith("bag", USER.name, { tap_side: "right" }, "ihp-sg13g2"));
    expect(screen.getByTestId("value")).toHaveTextContent(JSON.stringify(USER.name));
  });

  it("disables the saving buttons while the parameters are not valid JSON", async () => {
    render(<Harness list={[BUNDLED, USER]} start={USER} />);
    const area = screen.getByLabelText("template params");
    await userEvent.clear(area);
    await userEvent.click(area);
    await userEvent.paste("{oops");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save as copy" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Copy template" })).toBeEnabled();
  });

  it("Delete asks to confirm, deletes and clears the pick", async () => {
    mocks.deleteTemplate.mockResolvedValue(undefined);
    render(<Harness list={[BUNDLED, USER]} start={USER} />);
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(mocks.deleteTemplate).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
    await waitFor(() => expect(mocks.deleteTemplate).toHaveBeenCalledWith("bag", USER.name, "ihp-sg13g2"));
    await waitFor(() => expect(screen.getByTestId("value")).toHaveTextContent('"template":""'));
  });

  it("shows the server's refusal and keeps the pick", async () => {
    mocks.copyTemplate.mockRejectedValue(new Error("a template named x already exists"));
    render(<Harness list={[BUNDLED]} start={BUNDLED} />);
    await userEvent.click(screen.getByRole("button", { name: "Copy template" }));
    await userEvent.click(screen.getByRole("button", { name: "Create" }));
    expect(await screen.findByTestId("template-manage-error")).toHaveTextContent("already exists");
    expect(screen.getByTestId("value")).toHaveTextContent(JSON.stringify(BUNDLED.name));
  });
});
