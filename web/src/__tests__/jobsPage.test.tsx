import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Job } from "../api/types";

const mocks = vi.hoisted(() => ({ jobs: vi.fn(), jobsInUse: vi.fn(), deleteJob: vi.fn(), clearJobs: vi.fn() }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { deleteBlock, JobsPage } from "../pages/Jobs";

const job = (id: string, state: Job["state"], t: string): Job => ({
  id, op: "layout.place", backend: "fake", request: { _stage: { design: "ota", stage: "placing", action: "place" } }, state, run_dir: "",
  events: [], result: null, error: null, created_at: t, started_at: t, finished_at: state === "running" ? null : t,
});
const jobs = [job("j-old", "succeeded", "2026-01-01T00:00:01Z"), job("j-cur", "succeeded", "2026-01-01T00:00:02Z"), job("j-run", "running", "2026-01-01T00:00:03Z")];
// Five more finished jobs, for ranges and select-all; newest first in the table: j-5 .. j-1, j-run, j-cur, j-old.
const many = [...jobs, ...[1, 2, 3, 4, 5].map((i) => job(`j-${i}`, i === 3 ? "failed" : "succeeded", `2026-01-01T00:01:0${i}Z`))];
const box = (id: string) => screen.getByRole("checkbox", { name: `Select job ${id}` });
const bar = () => screen.queryByRole("group", { name: "selection" });

describe("Jobs page", () => {
  beforeEach(() => {
    mocks.jobs.mockReset().mockResolvedValue(jobs);
    mocks.jobsInUse.mockReset().mockResolvedValue({ "j-cur": "in use by design ota: current layout (path)" });
    mocks.deleteJob.mockReset().mockResolvedValue({ deleted: "j-old" });
    mocks.clearJobs.mockReset().mockResolvedValue({ dry_run: true, deleted: ["j-old"], skipped: [], bytes: 10 });
  });

  it("explains why a row cannot be deleted", () => {
    expect(deleteBlock(jobs[2]!, {})).toBe("still running");
    expect(deleteBlock(jobs[1]!, { "j-cur": "in use by design ota: current layout (path)" })).toBe("in use by design ota: current layout (path)");
    expect(deleteBlock(jobs[0]!, {})).toBeNull();
  });

  it("has a delete button per row, disabled with the reason for in-use and running jobs", async () => {
    render(<JobsPage />);
    const table = await screen.findByRole("table", { name: "jobs" });
    await waitFor(() => expect(within(table).getByRole("button", { name: "Delete job j-cur" })).toBeDisabled());
    expect(within(table).getByRole("button", { name: "Delete job j-cur" })).toHaveAttribute("title", "Cannot delete: in use by design ota: current layout (path)");
    expect(within(table).getByRole("button", { name: "Delete job j-run" })).toBeDisabled();
    expect(within(table).getByRole("button", { name: "Delete job j-run" })).toHaveAttribute("title", "Cannot delete: still running");
    const old = within(table).getByRole("button", { name: "Delete job j-old" });
    expect(old).toBeEnabled();

    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await userEvent.click(old);
    expect(mocks.deleteJob).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    await userEvent.click(old);
    await waitFor(() => expect(mocks.deleteJob).toHaveBeenCalledWith("j-old"));
    confirm.mockRestore();
  });

  it("the Clear... button opens the dialog with a dry-run preview", async () => {
    render(<JobsPage />);
    const btn = await screen.findByRole("button", { name: "Clear..." });
    await waitFor(() => expect(btn).toBeEnabled());
    await userEvent.click(btn);
    const dialog = screen.getByRole("dialog", { name: "Clear jobs" });
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenCalledWith({ states: ["failed", "cancelled"], dry_run: true }));
    expect(await within(dialog).findByRole("status")).toHaveTextContent("1 job (10 B) will be deleted");
  });

  it("hides the selection bar with no selection and shows it with the count", async () => {
    render(<JobsPage />);
    await screen.findByRole("table", { name: "jobs" });
    await waitFor(() => expect(box("j-old")).toBeEnabled());
    expect(bar()).toBeNull();
    await userEvent.click(box("j-old"));
    expect(bar()).toHaveTextContent("1 selected");
    await userEvent.click(within(bar()!).getByRole("button", { name: "Clear selection" }));
    expect(bar()).toBeNull();
  });

  it("select all skips in-use and running jobs; the header is indeterminate for a partial selection", async () => {
    mocks.jobs.mockResolvedValue(many);
    render(<JobsPage />);
    await screen.findByRole("table", { name: "jobs" });
    await waitFor(() => expect(box("j-cur")).toBeDisabled());
    expect(box("j-cur")).toHaveAttribute("title", "Cannot delete: in use by design ota: current layout (path)");
    expect(box("j-run")).toBeDisabled();
    expect(box("j-run")).toHaveAttribute("title", "Cannot delete: still running");
    const all = screen.getByRole("checkbox", { name: "Select all jobs" }) as HTMLInputElement;
    expect(all.checked).toBe(false);
    expect(all.indeterminate).toBe(false);

    await userEvent.click(box("j-2"));
    expect(all.checked).toBe(false);
    expect(all.indeterminate).toBe(true);
    expect(bar()).toHaveTextContent("1 selected");

    await userEvent.click(all);
    expect(all.checked).toBe(true);
    expect(all.indeterminate).toBe(false);
    for (const id of ["j-old", "j-1", "j-2", "j-3", "j-4", "j-5"]) expect(box(id)).toBeChecked();
    expect(box("j-cur")).not.toBeChecked();
    expect(box("j-run")).not.toBeChecked();
    expect(bar()).toHaveTextContent("6 selected");

    await userEvent.click(all);
    expect(all.checked).toBe(false);
    expect(bar()).toBeNull();
  });

  it("shift-click selects the range since the last click, skipping blocked rows", async () => {
    mocks.jobs.mockResolvedValue(many);
    render(<JobsPage />);
    await screen.findByRole("table", { name: "jobs" });
    await waitFor(() => expect(box("j-old")).toBeEnabled());
    await userEvent.click(box("j-4"));
    fireEvent.click(box("j-old"), { shiftKey: true });
    for (const id of ["j-4", "j-3", "j-2", "j-1", "j-old"]) expect(box(id)).toBeChecked();
    expect(box("j-5")).not.toBeChecked();
    expect(box("j-run")).not.toBeChecked();
    expect(box("j-cur")).not.toBeChecked();
    expect(bar()).toHaveTextContent("5 selected");
    // Shift-click on a ticked row clears the range back to the anchor.
    fireEvent.click(box("j-2"), { shiftKey: true });
    for (const id of ["j-2", "j-1", "j-old"]) expect(box(id)).not.toBeChecked();
    for (const id of ["j-4", "j-3"]) expect(box(id)).toBeChecked();
  });

  it("Delete selected dry-runs the ids, previews what goes and what is kept, then clears for real and resets the selection", async () => {
    mocks.jobs.mockResolvedValue(many);
    mocks.clearJobs.mockImplementation((body: { dry_run?: boolean; ids?: string[] }) => Promise.resolve({
      dry_run: Boolean(body.dry_run), deleted: (body.ids ?? []).filter((id) => id !== "j-1"), bytes: 4096,
      skipped: body.ids?.includes("j-1") ? [{ id: "j-1", reason: "in use by design ota: placing: last job" }] : [],
    }));
    render(<JobsPage />);
    await screen.findByRole("table", { name: "jobs" });
    await waitFor(() => expect(box("j-old")).toBeEnabled());
    await userEvent.click(box("j-1"));
    await userEvent.click(box("j-3"));
    await userEvent.click(box("j-old"));
    await waitFor(() => expect(bar()).toHaveTextContent("3 selected (4.0 KB)"));
    mocks.clearJobs.mockClear();

    await userEvent.click(within(bar()!).getByRole("button", { name: "Delete selected" }));
    const dialog = screen.getByRole("dialog", { name: "Delete 3 selected jobs" });
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenCalledWith({ ids: ["j-3", "j-1", "j-old"], dry_run: true }));
    const status = await within(dialog).findByRole("status");
    expect(status).toHaveTextContent("2 jobs (4.0 KB) will be deleted");
    expect(status).toHaveTextContent("1 kept");
    expect(within(dialog).getByRole("list", { name: "kept jobs" })).toHaveTextContent("j-1: in use by design ota: placing: last job");
    const confirm = within(dialog).getByTestId("clear-confirm");
    expect(confirm).toHaveTextContent("Delete 2 jobs");

    const before = mocks.jobs.mock.calls.length;
    await userEvent.click(confirm);
    await waitFor(() => expect(mocks.clearJobs).toHaveBeenLastCalledWith({ ids: ["j-3", "j-1", "j-old"] }));
    expect(within(dialog).getByRole("status")).toHaveTextContent("Deleted 2 jobs, freed 4.0 KB");
    await waitFor(() => expect(mocks.jobs.mock.calls.length).toBeGreaterThan(before));  // the list refreshed
    await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(bar()).toBeNull();
    expect(box("j-3")).not.toBeChecked();
  });

  it("keeps the selection across a polling refresh and drops ids that left the list", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      mocks.jobs.mockResolvedValue(many);
      render(<JobsPage />);
      await screen.findByRole("table", { name: "jobs" });
      await waitFor(() => expect(box("j-old")).toBeEnabled());
      await userEvent.click(box("j-2"));
      await userEvent.click(box("j-old"));
      expect(bar()).toHaveTextContent("2 selected");

      const calls = mocks.jobs.mock.calls.length;
      await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
      expect(mocks.jobs.mock.calls.length).toBeGreaterThan(calls);
      expect(box("j-2")).toBeChecked();
      expect(box("j-old")).toBeChecked();
      expect(bar()).toHaveTextContent("2 selected");

      mocks.jobs.mockResolvedValue(many.filter((j) => j.id !== "j-old"));
      await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
      await waitFor(() => expect(screen.queryByRole("checkbox", { name: "Select job j-old" })).toBeNull());
      expect(box("j-2")).toBeChecked();
      expect(bar()).toHaveTextContent("1 selected");
    } finally {
      vi.useRealTimers();
    }
  });
});
