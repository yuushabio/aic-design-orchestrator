import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { forgetDesign, rememberDesign, useLastDesign } from "../lib/lastDesign";

const mocks = vi.hoisted(() => ({ designs: vi.fn(), deleteDesign: vi.fn() }));
const ctx = vi.hoisted(() => ({ value: { name: "a" as string | null, stages: null, designsVersion: 0, bumpDesigns: () => undefined } }));
vi.mock("../store/settings", () => ({ api: mocks, useSettings: () => ({ token: "" }) }));
vi.mock("../lib/designContext", () => ({ useDesignCtx: () => ctx.value }));

import { Sidebar } from "../components/Sidebar";

function Last() { return <span data-testid="last">{useLastDesign() ?? "-"}</span>; }

describe("last design", () => {
  beforeEach(() => { localStorage.clear(); forgetDesign("a"); forgetDesign("b"); });

  it("remembers and forgets only the remembered name", () => {
    render(<Last />);
    act(() => rememberDesign("a"));
    expect(screen.getByTestId("last").textContent).toBe("a");
    expect(localStorage.getItem("aicdo.design")).toBe("a");
    act(() => forgetDesign("b"));
    expect(screen.getByTestId("last").textContent).toBe("a");
    act(() => forgetDesign("a"));
    expect(screen.getByTestId("last").textContent).toBe("-");
    expect(localStorage.getItem("aicdo.design")).toBeNull();
  });

  it("the sidebar forgets a remembered design the server no longer has", async () => {
    rememberDesign("a");
    mocks.designs.mockResolvedValue([]);
    render(<><Sidebar open={false} onNavigate={() => undefined} activeStage={null} activePage="home" /><Last /></>);
    await waitFor(() => expect(screen.getByTestId("last").textContent).toBe("-"));
  });

  it("keeps a remembered design the server lists", async () => {
    rememberDesign("a");
    mocks.designs.mockResolvedValue([{ name: "a" }]);
    render(<><Sidebar open={false} onNavigate={() => undefined} activeStage={null} activePage="home" /><Last /></>);
    await waitFor(() => expect(mocks.designs).toHaveBeenCalled());
    expect(screen.getByTestId("last").textContent).toBe("a");
  });
});
