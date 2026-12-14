import type { DeviceRow } from "../api/types";

const KINDS: Record<string, string> = {
  R: "resistor", C: "capacitor", L: "inductor", V: "vsource", I: "isource",
  M: "mosfet", Q: "bjt", D: "diode", J: "jfet", K: "coupling", E: "vcvs", G: "vccs", F: "cccs", H: "ccvs", B: "behavioral",
};

/** Friendly device kind: "subckt (model)" for X instances, otherwise the element name. */
export function deviceKind(d: Pick<DeviceRow, "kind" | "model">): string {
  const k = d.kind.trim();
  const letter = k.charAt(0).toUpperCase();
  if (letter === "X" && k.length <= 1) return d.model ? `subckt (${d.model})` : "subckt";
  if (k.length === 1) return KINDS[letter] ?? k;
  return k;
}

/** Number of distinct scopes in a device list. */
export function scopeCount(devices: readonly Pick<DeviceRow, "scope">[]): number {
  return new Set(devices.map((d) => d.scope)).size;
}
