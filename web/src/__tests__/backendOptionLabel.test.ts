import { describe, expect, it } from "vitest";
import { backendOptionLabel, defaultOptionLabel } from "../components/BackendField";

describe("backendOptionLabel", () => {
  it("says where a backend's devices come from", () => {
    expect(backendOptionLabel({ backend: "magical", ok: true, reason: "", needs_export: false, devices_from: "native" }))
      .toBe("magical (devices from native)");
    expect(backendOptionLabel({ backend: "align", ok: true, reason: "", needs_export: false })).toBe("align");
  });
});

describe("defaultOptionLabel", () => {
  it("names the default backend with its notes, once", () => {
    const backends = [{ backend: "klayout", ok: true, reason: "", needs_export: true }];
    expect(defaultOptionLabel({ default_backend: "klayout", backends })).toBe("default: klayout (exports first)");
    expect(defaultOptionLabel({ default_backend: null, backends })).toBe("default (auto)");
  });
});
