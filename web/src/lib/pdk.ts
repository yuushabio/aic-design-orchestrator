/** Label of the "default" entry of the PDK picker: where the default process comes from. */
export function pdkDefaultLabel(detected: string | null | undefined, designPdk: string | null | undefined): string {
  if (detected) return `default (${detected}, from netlist)`;
  if (designPdk) return `default (${designPdk}, design PDK)`;
  return "default";
}

/** True for a backend-compat reason about the process ("does not support sky130A"), not about an op ("does not support layout.place"). */
export function isPdkReason(reason: string): boolean {
  return /^does not support [^.\s]+( for [\w.]+)?$/.test(reason);
}
