import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { PdkInfo } from "../api/types";

const pdk = (name: string, extra: Partial<PdkInfo> = {}): PdkInfo => ({
  name, description: `${name} desc`, root: `/pdks/${name}`, installed: true, default: false, drc_variants: ["default"],
  ...extra,
});

const mocks = vi.hoisted(() => ({ pdks: vi.fn(), createDesign: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { NewDesignDialog } from "../components/NewDesignDialog";

beforeEach(() => {
  mocks.pdks.mockReset().mockResolvedValue([
    pdk("ihp-sg13g2", { default: true }),
    pdk("sky130A", { installed: false }),
  ]);
  mocks.createDesign.mockReset().mockResolvedValue({ name: "d1" });
});

test("the PDK picker lists both PDKs, defaults to the project PDK and sends the choice", async () => {
  const onCreated = vi.fn();
  render(<NewDesignDialog onClose={() => undefined} onCreated={onCreated} />);
  const select = (await screen.findByLabelText("PDK")) as HTMLSelectElement;
  await waitFor(() => expect(select.value).toBe("ihp-sg13g2"));
  const labels = Array.from(select.options).map((o) => o.textContent ?? "");
  expect(labels).toHaveLength(2);
  expect(labels[0]).toContain("ihp-sg13g2");
  expect(labels[1]).toContain("sky130A");
  expect(labels[1]).toContain("not installed");

  await userEvent.selectOptions(select, "sky130A");
  await userEvent.type(screen.getByLabelText("Design name"), "d1");
  await userEvent.click(screen.getByRole("button", { name: "Create" }));
  await waitFor(() => expect(mocks.createDesign).toHaveBeenCalledWith({ name: "d1", pdk: "sky130A" }));
  expect(onCreated).toHaveBeenCalledWith("d1");
});

test("a picked netlist file travels with its own name", async () => {
  render(<NewDesignDialog onClose={() => undefined} onCreated={() => undefined} />);
  await userEvent.type(await screen.findByLabelText("Design name"), "d2");
  const file = new File(["R1 a b 1k\n"], "amp.cir", { type: "text/plain" });
  await userEvent.upload(screen.getByLabelText("Netlist file"), file);
  await userEvent.click(screen.getByRole("button", { name: "Create" }));
  await waitFor(() => expect(mocks.createDesign).toHaveBeenCalled());
  const body = mocks.createDesign.mock.calls[0]![0] as Record<string, unknown>;
  expect(body["netlist"]).toBe("R1 a b 1k\n");
  expect(body["netlist_name"]).toBe("amp.cir");
});
