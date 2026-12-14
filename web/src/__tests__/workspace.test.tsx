import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { DOCK_KEY, defaultDock } from "../lib/dock";
import { useDock } from "../store/dock";
import { useReveal, Workspace, type PanelDef } from "../components/Workspace";

const panels = (): PanelDef[] => [
  { id: "layout", available: true, node: <div>layout view</div> },
  { id: "netlist", available: true, node: <div>netlist view</div> },
  { id: "devices", available: false, node: <div>devices view</div> },
  { id: "all", available: false, node: <div>all view</div> },
  { id: "console", available: true, node: <div>console view</div> },
  { id: "data", available: true, node: <div>data view</div> },
];

function Reveal() {
  const reveal = useReveal();
  return <button onClick={() => reveal?.("data")}>show data</button>;
}

const region = (name: string) => screen.getByRole("region", { name });

beforeEach(() => { act(() => useDock.getState().reset()); window.localStorage.clear(); });

describe("Workspace", () => {
  it("shows controls on the left, the stage's default tab on the right and the console in the bottom dock", () => {
    render(<Workspace stage="placing" controls={<div>controls here</div>} panels={panels()} />);
    expect(screen.getByText("controls here")).toBeVisible();
    const right = region("Right pane");
    expect(within(right).getAllByRole("tab").map((t) => t.textContent)).toEqual(["Layout"]); // a layout stage: the netlist views are off
    expect(within(right).getByRole("tab", { name: "Layout" })).toHaveAttribute("aria-selected", "true");
    const bottom = region("Bottom dock");
    expect(within(bottom).getByRole("tab", { name: "Console" })).toHaveAttribute("aria-selected", "true");
    expect(within(bottom).getByText("console view")).toBeVisible();
  });

  it("opens the netlist stage on the All tab and remembers a pick per stage", async () => {
    const withAll = () => panels().map((p) => (p.id === "all" ? { ...p, available: true } : p));
    const { unmount } = render(<Workspace stage="netlist" controls={null} panels={withAll()} />);
    expect(within(region("Right pane")).getByRole("tab", { name: "All" })).toHaveAttribute("aria-selected", "true");
    expect(within(region("Right pane")).queryByRole("tab", { name: "Layout" })).toBeNull();
    await userEvent.click(within(region("Right pane")).getByRole("tab", { name: "Netlist" }));
    unmount();
    render(<Workspace stage="netlist" controls={null} panels={withAll()} />);
    expect(within(region("Right pane")).getByRole("tab", { name: "Netlist" })).toHaveAttribute("aria-selected", "true");
  });

  it("moves the console to the right pane with the panel menu and persists the layout", async () => {
    render(<Workspace stage="placing" controls={null} panels={panels()} />);
    await userEvent.click(within(region("Bottom dock")).getByRole("button", { name: "Panel menu" }));
    await userEvent.click(screen.getByRole("menuitem", { name: /Move to right pane/ }));
    expect(within(region("Right pane")).getByRole("tab", { name: "Console" })).toHaveAttribute("aria-selected", "true");
    expect(within(region("Bottom dock")).queryByRole("tab", { name: "Console" })).toBeNull();
    expect(JSON.parse(window.localStorage.getItem(DOCK_KEY)!).order.right).toContain("console");
  });

  it("collapses the dock to its tab strip, restores it, and resets the layout", async () => {
    render(<Workspace stage="placing" controls={null} panels={panels()} />);
    await userEvent.click(within(region("Bottom dock")).getByRole("button", { name: "Minimise dock" }));
    expect(screen.queryByText("console view")).toBeNull();
    expect(within(region("Bottom dock")).getByRole("tab", { name: "Console" })).toBeInTheDocument();
    await userEvent.click(within(region("Bottom dock")).getByRole("button", { name: "Restore dock" }));
    expect(screen.getByText("console view")).toBeVisible();
    await userEvent.click(within(region("Bottom dock")).getByRole("button", { name: "Panel menu" }));
    await userEvent.click(screen.getByRole("menuitem", { name: /Move to left pane/ }));
    expect(within(region("Left pane")).getByRole("tab", { name: "Console" })).toBeInTheDocument();
    await userEvent.click(within(region("Left pane")).getByRole("button", { name: "Panel menu" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Reset layout" }));
    expect(useDock.getState().dock).toEqual(defaultDock());
  });

  it("reveals a panel from inside (the Open in Data link)", async () => {
    render(<Workspace stage="placing" controls={<Reveal />} panels={panels()} />);
    await userEvent.click(screen.getByRole("button", { name: "show data" }));
    expect(within(region("Bottom dock")).getByRole("tab", { name: "Data" })).toHaveAttribute("aria-selected", "true");
  });

  it("has no right pane when nothing is available for it", () => {
    render(<Workspace stage="job" controls={null} panels={panels().filter((p) => p.id === "console" || p.id === "data")} />);
    expect(screen.queryByRole("region", { name: "Right pane" })).toBeNull();
  });

  it("sizes both panes and the dock from the stored ratios at any extreme, and lets fill panels size themselves", () => {
    for (const [split, bottom] of [[0.15, 0.1], [0.85, 0.8]] as const) {
      act(() => useDock.getState().update((d) => ({ ...d, split, bottom })));
      const { unmount } = render(<Workspace stage="placing" controls={null} panels={panels()} />);
      const ws = screen.getByTestId("workspace");
      expect(ws.style.getPropertyValue("--split")).toBe(String(split));
      expect(ws.style.getPropertyValue("--bottom")).toBe(String(bottom));
      expect(screen.getAllByRole("separator")).toHaveLength(2); // columns and dock
      unmount();
    }
    render(<Workspace stage="placing" controls={null} panels={panels()} />);
    expect(screen.getByTestId("panel-layout")).toHaveAttribute("data-fill", "true");
    expect(screen.getByTestId("panel-console")).toHaveAttribute("data-fill", "true");
  });
});

describe("Workspace: which views a stage shows", () => {
  const withNetlist = () => panels().map((p) => (p.id === "devices" || p.id === "all" ? { ...p, available: true } : p));
  const tabNames = (name: string) => within(region(name)).getAllByRole("tab").map((t) => t.textContent);

  it("layout stages show only the Layout view, with console and data in the dock; the netlist stage shows the netlist views", () => {
    const { unmount } = render(<Workspace stage="cell" controls={null} panels={withNetlist()} />);
    expect(tabNames("Right pane")).toEqual(["Layout"]);
    expect(tabNames("Bottom dock")).toEqual(["Console", "Data"]);
    unmount();
    render(<Workspace stage="netlist" controls={null} panels={withNetlist()} />);
    expect(tabNames("Right pane")).toEqual(["Netlist", "Devices", "All"]);
  });

  it("the panel menu turns the netlist views on per stage, persisted; the netlist stage has no such switch", async () => {
    const { unmount } = render(<Workspace stage="cell" controls={null} panels={withNetlist()} />);
    await userEvent.click(within(region("Right pane")).getByRole("button", { name: "Panel menu" }));
    const toggle = screen.getByTestId("toggle-netlist-views");
    expect(toggle).toHaveTextContent("Show netlist views");
    expect(toggle).toHaveAttribute("aria-checked", "false");
    await userEvent.click(toggle);
    expect(tabNames("Right pane")).toEqual(["Layout", "Netlist", "Devices", "All"]);
    expect(JSON.parse(window.localStorage.getItem(DOCK_KEY)!).showNetlist).toEqual({ cell: true });
    unmount();
    // another layout stage keeps them off; coming back to the cell stage keeps them on
    const second = render(<Workspace stage="placing" controls={null} panels={withNetlist()} />);
    expect(tabNames("Right pane")).toEqual(["Layout"]);
    second.unmount();
    const back = render(<Workspace stage="cell" controls={null} panels={withNetlist()} />);
    expect(tabNames("Right pane")).toEqual(["Layout", "Netlist", "Devices", "All"]);
    await userEvent.click(within(region("Right pane")).getByRole("button", { name: "Panel menu" }));
    expect(screen.getByTestId("toggle-netlist-views")).toHaveTextContent("Hide netlist views");
    await userEvent.click(screen.getByTestId("toggle-netlist-views"));
    expect(tabNames("Right pane")).toEqual(["Layout"]);
    back.unmount();
    render(<Workspace stage="netlist" controls={null} panels={withNetlist()} />);
    await userEvent.click(within(region("Right pane")).getByRole("button", { name: "Panel menu" }));
    expect(screen.queryByTestId("toggle-netlist-views")).toBeNull();
  });

  it("a netlist view docked elsewhere still follows the stage, and revealing one turns the views on", async () => {
    act(() => useDock.getState().update((s) => ({ ...s, order: { left: [], right: ["layout", "devices", "all"], bottom: ["console", "data", "netlist"] } })));
    function RevealNetlist() { const reveal = useReveal(); return <button onClick={() => reveal?.("netlist")}>show netlist</button>; }
    render(<Workspace stage="routing" controls={<RevealNetlist />} panels={withNetlist()} />);
    expect(tabNames("Bottom dock")).toEqual(["Console", "Data"]); // the netlist panel in the dock is hidden on a layout stage too
    await userEvent.click(screen.getByRole("button", { name: "show netlist" }));
    expect(tabNames("Bottom dock")).toEqual(["Console", "Data", "Netlist"]);
    expect(within(region("Bottom dock")).getByRole("tab", { name: "Netlist" })).toHaveAttribute("aria-selected", "true");
    expect(tabNames("Right pane")).toEqual(["Layout", "Devices", "All"]);
  });
});
