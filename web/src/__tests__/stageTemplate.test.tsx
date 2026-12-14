import { render, screen, within } from "@testing-library/react";
import { StageInputs, StageTemplate, STAGE_SLOTS } from "../components/StageTemplate";
import type { Design } from "../api/types";

const design: Design = {
  name: "d1", pdk: "ihp-sg13g2", top: "ota", netlist: "netlist.sp",
  layout: { kind: "gds", path: "/x/routed.gds", cell: "ota" }, stages: {}, created_at: "", updated_at: "",
};

describe("StageTemplate", () => {
  it("renders the slots in the fixed order whatever order they are passed in", () => {
    render(<StageTemplate history={<p>h</p>} results={<p>r</p>} run={<p>run</p>} configuration={<p>c</p>} data={<p>d</p>} inputs={<p>i</p>} verdict={<p>v</p>} header={<p>head</p>} />);
    const slots = [...screen.getByTestId("stage-template").querySelectorAll("[data-slot]")].map((e) => e.getAttribute("data-slot"));
    expect(slots).toEqual([...STAGE_SLOTS]);
    expect(STAGE_SLOTS).toEqual(["header", "verdict", "inputs", "data", "configuration", "run", "results", "history"]);
  });

  it("leaves out empty slots", () => {
    render(<StageTemplate header={<p>head</p>} inputs={<p>i</p>} data={null} results={<p>r</p>} />);
    const slots = [...screen.getByTestId("stage-template").querySelectorAll("[data-slot]")].map((e) => e.getAttribute("data-slot"));
    expect(slots).toEqual(["header", "inputs", "results"]);
  });
});

describe("StageInputs", () => {
  it("shows the same rows for every stage and a fix link per missing input", () => {
    render(<StageInputs design={design} name="d1" missing={["netlist", "layout"]} />);
    const list = screen.getByLabelText("stage inputs");
    const terms = [...list.querySelectorAll("dt")].map((d) => d.textContent);
    expect(terms).toEqual(["Netlist", "Layout", "Process", "Top cell"]);
    expect(within(list).getByText("gds file routed.gds (cell ota)")).toBeInTheDocument();
    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(2);
    expect(within(alerts[0]!).getByRole("link", { name: "Add a netlist" })).toHaveAttribute("href", "#/d/d1/netlist/edit");
    expect(within(alerts[1]!).getByRole("link", { name: "Create the cell first" })).toHaveAttribute("href", "#/d/d1/cell");
  });

  it("adds the device library row when there is one", () => {
    render(<StageInputs design={design} name="d1" missing={[]}
      library={{ producer: "native", pdk: "ihp-sg13g2", cell: "ota", device_cells: 1, instances: 2, labelled: true, devices: [{ cell: "n1", model: "m", pins: [], count: 2 }] }} />);
    expect(screen.getByTestId("device-library")).toHaveTextContent("1 device cell, 2 instances, made by native");
  });
});
