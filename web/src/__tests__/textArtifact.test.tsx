import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const mocks = vi.hoisted(() => ({ artifactText: vi.fn(), artifactUrl: vi.fn((j: string, n: string) => `/dl/${j}/${n}`) }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));

import { TextArtifact } from "../components/TextArtifact";
import { isTextArtifact, TEXT_LIMIT } from "../lib/textArtifact";

beforeEach(() => { mocks.artifactText.mockReset(); });

describe("text artifact detection", () => {
  it("shows logs, reports and netlists inline, not binary files", () => {
    for (const n of ["run.log", "out/drc.rpt", "lvs.LVS", "x.drc", "a.spice", "b.sp", "c.cir", "res.json", "notes.txt", "m.lyrdb"]) expect(isTextArtifact(n)).toBe(true);
    for (const n of ["layout.gds", "top.oas", "plot.png", "x.svg", "waves.raw", "noext"]) expect(isTextArtifact(n)).toBe(false);
  });
});

describe("TextArtifact", () => {
  it("fetches and shows a small file open by default, with the download link", async () => {
    mocks.artifactText.mockResolvedValue({ text: "LVS: circuits match\n", truncated: false, size: 20 });
    render(<TextArtifact jobId="j1" file={{ name: "lvs.rpt", size: 20 }} />);
    const pre = await screen.findByLabelText("text of lvs.rpt");
    expect(pre).toHaveTextContent("circuits match");
    expect(mocks.artifactText).toHaveBeenCalledWith("j1", "lvs.rpt", TEXT_LIMIT);
    expect(screen.getByRole("link", { name: /download/ })).toHaveAttribute("href", "/dl/j1/lvs.rpt");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("says when the text was cut and still offers the full download", async () => {
    mocks.artifactText.mockResolvedValue({ text: "x".repeat(100), truncated: true, size: 3 * 1024 * 1024 });
    render(<TextArtifact jobId="j1" file={{ name: "big.log", size: 3 * 1024 * 1024 }} />);
    // large files start collapsed and are fetched only when opened
    expect(mocks.artifactText).not.toHaveBeenCalled();
    await userEvent.click(screen.getByText("big.log"));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/first 256\.0 KB of 3\.0 MB/));
    expect(screen.getByRole("link", { name: /download the full file/ })).toBeInTheDocument();
  });

  it("shows a fetch error", async () => {
    mocks.artifactText.mockRejectedValue(new Error("boom"));
    render(<TextArtifact jobId="j1" file={{ name: "a.txt", size: 5 }} />);
    expect(await screen.findByText(/boom/)).toBeInTheDocument();
  });
});
