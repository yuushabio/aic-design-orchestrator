import { fireEvent, render, screen } from "@testing-library/react";
import { SimResults } from "../components/SimResults";

it("previews common plots and restores the saved layout and signal assignment", () => {
  const result = { vectors: [
    { name: "vdb(out)", analysis: "ac", x_label: "frequency", x: [1, 10], y: [20, 18] },
    { name: "v(out)", analysis: "tran", x_label: "time", x: [0, 1], y: [0, 1.2] },
  ] };
  const view = () => <SimResults design="sim-plot-test" result={result} jobId="sim" artifacts={[]} />;
  const { unmount } = render(view());
  fireEvent.change(screen.getByLabelText("Plot template"), { target: { value: "ac" } });
  expect(screen.getByRole("img", { name: /ac magnitude/ })).toBeInTheDocument();
  expect(screen.queryByRole("img", { name: /tran/ })).toBeNull();
  fireEvent.change(screen.getByLabelText("Plot template"), { target: { value: "all" } });
  fireEvent.change(screen.getByLabelText("Layout"), { target: { value: "custom" } });
  fireEvent.change(screen.getByLabelText("plot of v(out) (tran)"), { target: { value: "0" } });
  expect(screen.queryByRole("img", { name: /tran/ })).toBeNull();
  unmount();
  render(view());
  expect(screen.getByLabelText("Layout")).toHaveValue("custom");
  expect(screen.getByLabelText("plot of v(out) (tran)")).toHaveValue("0");
  expect(screen.getByRole("img", { name: /ac magnitude/ })).toBeInTheDocument();
  expect(screen.queryByRole("img", { name: /tran/ })).toBeNull();
  localStorage.removeItem("aicdo.sim-plot.sim-plot-test.-");
});
