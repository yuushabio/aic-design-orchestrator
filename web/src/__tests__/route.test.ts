import { designHref, parseHash } from "../lib/route";

describe("parseHash", () => {
  it("parses design routes with and without action", () => {
    expect(parseHash("#/d/ota5/routing")).toMatchObject({ page: "design", design: "ota5", stage: "routing", action: null });
    expect(parseHash("#/d/ota5/verification/lvs")).toMatchObject({ page: "design", design: "ota5", stage: "verification", action: "lvs" });
    expect(parseHash("#/d/ota5")).toMatchObject({ page: "design", design: "ota5", stage: null });
  });
  it("decodes design names", () => {
    expect(parseHash("#/d/my%20des/netlist").design).toBe("my des");
    expect(designHref("my des", "netlist", "edit")).toBe("#/d/my%20des/netlist/edit");
  });
  it("keeps the other pages", () => {
    expect(parseHash("#/jobs")).toMatchObject({ page: "jobs", arg: null });
    expect(parseHash("#/jobs/00001-ab")).toMatchObject({ page: "jobs", arg: "00001-ab" });
    expect(parseHash("#/backends").page).toBe("backends");
    expect(parseHash("#/settings").page).toBe("settings");
    expect(parseHash("#/console?op=sim.run")).toMatchObject({ page: "console" });
    expect(parseHash("#/console?op=sim.run").query.get("op")).toBe("sim.run");
  });
  it("empty hash is home", () => {
    expect(parseHash("").page).toBe("home");
    expect(parseHash("#/").page).toBe("home");
  });
});
