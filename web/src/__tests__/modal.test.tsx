import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Modal } from "../components/Modal";

describe("Modal", () => {
  it("renders into document.body, outside the pane that opened it", () => {
    const { container } = render(<div data-testid="pane" style={{ position: "relative", zIndex: 1 }}><Modal title="New design" onClose={() => undefined}>x</Modal></div>);
    const dialog = screen.getByRole("dialog", { name: "New design" });
    expect(container.contains(dialog)).toBe(false);
    expect(dialog.closest("body")).toBe(document.body);
  });
});
