import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { CleanupReport } from "../api/types";

const mocks = vi.hoisted(() => ({ clearJobs: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { ClearJobsDialog, clearBody } from "../components/ClearJobsDialog";

const preview: CleanupReport = {
  dry_run: true, deleted: ["00002-a", "00004-b"], bytes: 2048,
  skipped: [{ id: "00003-c", reason: "in use by design ota: current layout (path)" }],
};

describe("clearBody", () => {
  it("turns the choices into the clear request", () => {
    const now = Date.parse("2026-01-10T00:00:00Z");
    expect(clearBody({ scope: "failed", olderDays: null })).toEqual({ states: ["failed", "cancelled"] });
    expect(clearBody({ scope: "all", olderDays: 3, now })).toEqual({ older_than: "2026-01-07T00:00:00.000Z" });
    expect(clearBody({ scope: "all", olderDays: null, design: "ota" })).toEqual({ design: "ota" });
    expect(clearBody({ scope: "all", olderDays: null, design: "ota", stage: "placing" })).toEqual({ design: "ota", stage: "placing" });
    expect(clearBody({ scope: "all", olderDays: null, stage: "placing" })).toEqual({});  // a stage needs its design
  });
});

describe("ClearJobsDialog", () => {
  beforeEach(() => { mocks.clearJobs.mockReset(); });

  it("previews with a dry run first (failed only by default), lists what is kept and why, then deletes on confirm", async () => {
    mocks.clearJobs.mockImplementation((body: { dry_run?: boolean }) => Promise.resolve(body.dry_run ? preview : { ...preview, dry_run: false }));
    const onDone = vi.fn();
    render(<ClearJobsDialog onClose={() => undefined} onDone={onDone} />);
    const dialog = screen.getByRole("dialog", { name: "Clear jobs" });
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenCalledWith({ states: ["failed", "cancelled"], dry_run: true }));
    const status = await within(dialog).findByRole("status");
    expect(status).toHaveTextContent("2 jobs (2.0 KB) will be deleted");
    expect(status).toHaveTextContent("1 kept because still in use");
    expect(within(dialog).getByRole("list", { name: "kept jobs" })).toHaveTextContent("00003-c: in use by design ota: current layout (path)");
    const confirm = within(dialog).getByTestId("clear-confirm");
    expect(confirm).toHaveTextContent("Delete 2 jobs");
    expect(confirm).toBeEnabled();

    await userEvent.click(within(dialog).getByRole("radio", { name: "All finished (succeeded too)" }));
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenLastCalledWith({ dry_run: true }));
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Older than" }));
    await waitFor(() => expect(mocks.clearJobs.mock.lastCall?.[0]).toMatchObject({ dry_run: true, older_than: expect.stringMatching(/Z$/) }));

    await userEvent.click(within(dialog).getByTestId("clear-confirm"));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    const real = mocks.clearJobs.mock.calls.find((c) => !(c[0] as { dry_run?: boolean }).dry_run);
    expect(real?.[0]).not.toHaveProperty("dry_run");
    expect(within(dialog).getByRole("status")).toHaveTextContent("Deleted 2 jobs, freed 2.0 KB");
    expect(within(dialog).queryByTestId("clear-confirm")).toBeNull();
    expect(within(dialog).getByRole("button", { name: "Done" })).toBeInTheDocument();
  });

  it("disables the confirm when nothing would go", async () => {
    mocks.clearJobs.mockResolvedValue({ dry_run: true, deleted: [], skipped: [], bytes: 0 });
    render(<ClearJobsDialog onClose={() => undefined} />);
    expect(await screen.findByRole("status")).toHaveTextContent("Nothing to delete");
    expect(screen.getByTestId("clear-confirm")).toBeDisabled();
  });

  it("offers 'only this design' when opened from a design, and a fixed design + stage scope for a stage's history", async () => {
    mocks.clearJobs.mockResolvedValue(preview);
    const { unmount } = render(<ClearJobsDialog design="ota" onClose={() => undefined} />);
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenCalledWith({ states: ["failed", "cancelled"], design: "ota", dry_run: true }));
    await userEvent.click(screen.getByRole("checkbox", { name: /Only this design/ }));
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenLastCalledWith({ states: ["failed", "cancelled"], dry_run: true }));
    unmount();

    mocks.clearJobs.mockReset().mockResolvedValue(preview);
    render(<ClearJobsDialog design="ota" stage="placing" onClose={() => undefined} />);
    expect(screen.getByRole("dialog", { name: "Clear Placing history" })).toBeInTheDocument();
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenCalledWith({ design: "ota", stage: "placing", dry_run: true }));
    expect(screen.queryByRole("radio")).toBeNull();
  });
});
