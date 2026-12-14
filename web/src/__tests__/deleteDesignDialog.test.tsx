import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const mocks = vi.hoisted(() => ({ designs: vi.fn(), deleteDesign: vi.fn() }));
const ctx = vi.hoisted(() => ({ value: { name: "a" as string | null, stages: null, designsVersion: 0, bumpDesigns: vi.fn() } }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../lib/designContext", () => ({ useDesignCtx: () => ctx.value }));

import { Sidebar } from "../components/Sidebar";

describe("Sidebar: delete design", () => {
  beforeEach(() => {
    mocks.designs.mockReset().mockResolvedValue([{ name: "a" }]);
    mocks.deleteDesign.mockReset();
    ctx.value.bumpDesigns.mockReset();
  });

  it("asks in a dialog and deletes the design's jobs too by default", async () => {
    mocks.deleteDesign.mockResolvedValue({ deleted: "a", jobs: { dry_run: false, deleted: ["j1", "j2"], skipped: [], bytes: 5 } });
    render(<Sidebar open={false} onNavigate={() => undefined} activeStage={null} activePage="home" />);
    await userEvent.click(screen.getByRole("button", { name: "Delete design" }));
    const dialog = screen.getByRole("dialog", { name: "Delete design a" });
    const box = within(dialog).getByRole("checkbox", { name: "Also delete its jobs and their run directories" });
    expect(box).toBeChecked();
    await userEvent.click(within(dialog).getByTestId("delete-design-confirm"));
    await waitFor(() => expect(mocks.deleteDesign).toHaveBeenCalledWith("a", { jobs: true }));
    await waitFor(() => expect(ctx.value.bumpDesigns).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());  // nothing kept: closes
  });

  it("keeps the jobs when the box is cleared, and reports jobs kept for another design", async () => {
    mocks.deleteDesign.mockResolvedValue({ deleted: "a" });
    render(<Sidebar open={false} onNavigate={() => undefined} activeStage={null} activePage="home" />);
    await userEvent.click(screen.getByRole("button", { name: "Delete design" }));
    let dialog = screen.getByRole("dialog", { name: "Delete design a" });
    await userEvent.click(within(dialog).getByRole("checkbox"));
    await userEvent.click(within(dialog).getByTestId("delete-design-confirm"));
    await waitFor(() => expect(mocks.deleteDesign).toHaveBeenCalledWith("a", { jobs: false }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    mocks.deleteDesign.mockResolvedValue({ deleted: "a", jobs: { dry_run: false, deleted: ["j1"], skipped: [{ id: "j2", reason: "in use by design b: current layout (path)" }], bytes: 5 } });
    await userEvent.click(screen.getByRole("button", { name: "Delete design" }));
    dialog = screen.getByRole("dialog", { name: "Delete design a" });
    await userEvent.click(within(dialog).getByTestId("delete-design-confirm"));
    expect(await within(dialog).findByRole("status")).toHaveTextContent("1 job kept because another design uses them");
    expect(within(dialog).getByRole("status")).toHaveTextContent("j2: in use by design b: current layout (path)");
    await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
