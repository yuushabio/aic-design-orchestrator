import { act, render, renderHook, screen } from "@testing-library/react";

const mocks = vi.hoisted(() => ({ artifacts: vi.fn(), job: { state: "running" } as { state: string } }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../lib/useJobStream", () => ({ useJobStream: () => ({ stream: { state: "running", logs: [], fraction: 0, message: "", done: false } }) }));
vi.mock("../lib/useJob", () => ({
  useJob: () => ({ job: { id: "j1", op: "layout.drc", backend: "klayout", state: mocks.job.state }, error: null }),
  flowChildren: () => [],
}));
vi.mock("../store/console", () => ({ logUi: vi.fn() }));

import { useFinalRefresh } from "../lib/useFinalRefresh";
import { useJobData } from "../lib/useJobData";

beforeEach(() => { vi.useFakeTimers(); mocks.artifacts.mockReset(); mocks.job.state = "running"; });
afterEach(() => { vi.useRealTimers(); });

describe("useFinalRefresh", () => {
  it("refreshes when the job ends and again after the delays, never while it runs", () => {
    const refresh = vi.fn();
    const { rerender, unmount } = renderHook(({ final }) => useFinalRefresh("j1", final, refresh, [100, 300]), { initialProps: { final: false } });
    expect(refresh).not.toHaveBeenCalled();
    rerender({ final: true });
    expect(refresh).toHaveBeenCalledTimes(1);
    act(() => { vi.advanceTimersByTime(100); });
    expect(refresh).toHaveBeenCalledTimes(2);
    act(() => { vi.advanceTimersByTime(200); });
    expect(refresh).toHaveBeenCalledTimes(3);
    unmount();
    act(() => { vi.advanceTimersByTime(1000); });
    expect(refresh).toHaveBeenCalledTimes(3);
  });

  it("does nothing without a job", () => {
    const refresh = vi.fn();
    renderHook(() => useFinalRefresh(null, true, refresh));
    expect(refresh).not.toHaveBeenCalled();
  });
});

function Files({ jobId }: { jobId: string }) {
  const d = useJobData(jobId);
  return <ul>{d.artifacts.map((a) => <li key={a.name}>{a.name}</li>)}</ul>;
}

describe("useJobData artifacts", () => {
  it("lists the files written after the state flipped (design log, lyrdb), not only the job log", async () => {
    mocks.artifacts.mockResolvedValue([]);
    const { rerender } = render(<Files jobId="j1" />);
    expect(mocks.artifacts).not.toHaveBeenCalled(); // running
    // the state is final, but only the job log is on disk yet
    mocks.artifacts.mockResolvedValue([{ name: "job.log", size: 1 }]);
    mocks.job.state = "succeeded";
    rerender(<Files jobId="j1" />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByText("job.log")).toBeInTheDocument();
    expect(screen.queryByText("drc.lyrdb")).toBeNull();
    // the rest lands at the end of the job
    mocks.artifacts.mockResolvedValue([{ name: "job.log", size: 1 }, { name: "design.log", size: 2 }, { name: "drc.lyrdb", size: 3 }]);
    await act(async () => { await vi.advanceTimersByTimeAsync(800); });
    expect(screen.getByText("design.log")).toBeInTheDocument();
    expect(screen.getByText("drc.lyrdb")).toBeInTheDocument();
  });
});
