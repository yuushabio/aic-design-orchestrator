import { render, renderHook, screen, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Design, NetlistTemplateInfo, OpInfo } from "../api/types";

/** Tabs and pages that unmount keep what was set in them (the netlist template pick, the Run page's operation and values). */

const mocks = vi.hoisted(() => ({
  netlistTemplates: vi.fn(), netlistTemplate: vi.fn(), netlistFromTemplate: vi.fn(), splitSubckt: vi.fn(),
  ops: vi.fn(), backends: vi.fn().mockResolvedValue([]), submit: vi.fn(), explain: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { NetlistTemplatePicker } from "../components/NetlistTemplates";
import { RunPage } from "../pages/Run";
import { clearDesignDrafts, useDraftState } from "../store/drafts";

const design: Design = { name: "top", pdk: "ihp-sg13g2", top: "inv", netlist: null, layout: null, stages: {}, created_at: "", updated_at: "" };
const tpl = (id: string): NetlistTemplateInfo => ({
  id, name: id.toUpperCase(), description: `about ${id}`, category: "amplifier", top: id, ports: [], pdks: ["ihp-sg13g2"],
  testbench: "", testbench_roles: {}, testbench_bias: {}, testbench_params: {}, uses: [], supported: true,
} as unknown as NetlistTemplateInfo);

describe("useDraftState", () => {
  it("keeps a value across a remount and drops it with its design", () => {
    const a = renderHook(() => useDraftState("top/x", 1));
    act(() => a.result.current[1](5));
    a.unmount();
    expect(renderHook(() => useDraftState("top/x", 1)).result.current[0]).toBe(5);
    clearDesignDrafts("top");
    expect(renderHook(() => useDraftState("top/x", 1)).result.current[0]).toBe(1);
  });
});

describe("Netlist tab", () => {
  it("keeps the picked template and the file name when the stage is left and entered again", async () => {
    mocks.netlistTemplates.mockReset().mockResolvedValue([tpl("ota_5t"), tpl("inverter")]);
    mocks.netlistTemplate.mockReset().mockImplementation(async (id: string) => ({ ...tpl(id), pdk: "ihp-sg13g2", text: ".subckt x\n.ends\n", subckts: [id], vdd: 1.2, message: null }));
    const first = render(<NetlistTemplatePicker design={design} onApplied={() => undefined} />);
    await userEvent.click(await screen.findByRole("button", { name: /5T OTA|OTA_5T/i }));
    await userEvent.type(await screen.findByLabelText("netlist file name"), "mine.sp");
    first.unmount();
    render(<NetlistTemplatePicker design={design} onApplied={() => undefined} />);
    expect(await screen.findByTestId("template-detail")).toBeInTheDocument();
    expect((screen.getByLabelText("netlist file name") as HTMLInputElement).value).toBe("mine.sp");
  });
});

describe("Run page", () => {
  const op = (name: string): OpInfo => ({ name, domain: "netlist", summary: name, result: {}, request: { type: "object", properties: { note: { type: "string" } } } });
  it("keeps the operation and the typed values when the page is left and entered again", async () => {
    mocks.ops.mockReset().mockResolvedValue([op("netlist.check"), op("netlist.import")]);
    const first = render(<RunPage />);
    await userEvent.selectOptions(await screen.findByLabelText("Operation"), "netlist.import");
    await userEvent.type(await screen.findByRole("textbox", { name: /note/i }), "hello");
    first.unmount();
    render(<RunPage />);
    expect(((await screen.findByLabelText("Operation")) as HTMLSelectElement).value).toBe("netlist.import");
    expect((screen.getByRole("textbox", { name: /note/i }) as HTMLInputElement).value).toBe("hello");
  });
});
