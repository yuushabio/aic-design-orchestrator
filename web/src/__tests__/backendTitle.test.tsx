import { afterEach, describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { backendOptionLabel, defaultOptionLabel } from "../components/BackendField";
import { backendTitle, useBackendTitles } from "../lib/backendTitle";

afterEach(() => useBackendTitles.getState().set([]));

describe("backendTitle", () => {
  it("shows the title and falls back to the id", () => {
    useBackendTitles.getState().set([{ name: "aicl-copilot-studio", title: "AICL Co-Pilot Studio" }, { name: "x", title: "" }]);
    expect(backendTitle("aicl-copilot-studio")).toBe("AICL Co-Pilot Studio");
    expect(backendTitle("x")).toBe("x");
    expect(backendTitle("unknown")).toBe("unknown");
    expect(backendTitle(null)).toBe("");
  });

  it("bumps the version only when titles change", () => {
    const s = useBackendTitles.getState();
    s.set([{ name: "aicl-copilot-studio", title: "AICL Co-Pilot Studio" }]);
    const v = useBackendTitles.getState().version;
    s.set([{ name: "aicl-copilot-studio", title: "AICL Co-Pilot Studio" }]);
    expect(useBackendTitles.getState().version).toBe(v);
  });

  it("names backends by title in the stage pickers, the id staying the value", () => {
    useBackendTitles.getState().set([{ name: "aicl-copilot-studio", title: "AICL Co-Pilot Studio" }]);
    const b = { backend: "aicl-copilot-studio", ok: true, reason: "", needs_export: false };
    expect(backendOptionLabel(b)).toBe("AICL Co-Pilot Studio");
    expect(defaultOptionLabel({ default_backend: "aicl-copilot-studio", backends: [b] })).toBe("default: AICL Co-Pilot Studio");
    render(<span>{backendTitle("aicl-copilot-studio")}</span>);
    expect(screen.getByText("AICL Co-Pilot Studio")).toBeTruthy();
  });
});
