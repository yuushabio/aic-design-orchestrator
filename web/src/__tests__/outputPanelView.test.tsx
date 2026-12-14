import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const mocks = vi.hoisted(() => ({
  artifacts: vi.fn(), artifactUrl: vi.fn((j: string, n: string) => `/dl/${j}/${n}`), artifactView: vi.fn(),
  artifactBlob: vi.fn(), artifactText: vi.fn(), cancel: vi.fn(),
}));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../lib/useJobStream", () => ({ useJobStream: () => ({ stream: { state: "succeeded", logs: [], fraction: 1, message: "", done: true } }) }));
vi.mock("../lib/useJob", () => ({
  useJob: () => ({ job: { id: "j1", op: "layout.place", backend: "native", state: "succeeded", result: { ok: true } }, error: null }),
  flowChildren: () => [],
}));
vi.mock("../components/LayoutViewer", () => ({ LayoutViewer: ({ source }: { source: { job: string; name: string } }) => <div data-testid="viewer">{source.job}:{source.name}</div> }));

import { OutputPanel } from "../components/OutputPanel";

describe("OutputPanel layout artifacts", () => {
  it("offers a View toggle on GDS/OAS files only and keeps the download", async () => {
    mocks.artifacts.mockResolvedValue([{ name: "placed.gds", size: 10 }, { name: "x.oas", size: 4 }, { name: "problem.json", size: 2 }]);
    mocks.artifactText.mockResolvedValue({ text: "{}", truncated: false, size: 2 });
    render(<OutputPanel jobId="j1" />);
    const buttons = await screen.findAllByRole("button", { name: /View layout/ });
    expect(buttons).toHaveLength(2);
    expect(screen.getAllByRole("link", { name: /download/ }).length).toBeGreaterThanOrEqual(3);
    expect(screen.queryByTestId("viewer")).toBeNull();
    await userEvent.click(buttons[0]!);
    expect(screen.getByTestId("viewer")).toHaveTextContent("j1:placed.gds");
    await userEvent.click(screen.getByRole("button", { name: /Hide layout/ }));
    expect(screen.queryByTestId("viewer")).toBeNull();
  });
});
