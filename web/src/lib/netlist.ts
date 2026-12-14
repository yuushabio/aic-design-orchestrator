import type { Design } from "../api/types";

/** The netlist file name to show: the uploaded file's own name, else the stored name (`netlist.sp`). */
export function netlistLabel(d: Pick<Design, "netlist" | "netlist_name"> | null | undefined): string | null {
  if (!d?.netlist) return null;
  return d.netlist_name || d.netlist;
}

/** Tooltip: how the netlist is stored when that differs from what is shown. */
export function netlistTitle(d: Pick<Design, "netlist" | "netlist_name"> | null | undefined): string | undefined {
  return d?.netlist && d.netlist_name && d.netlist_name !== d.netlist ? `uploaded as ${d.netlist_name}, stored as ${d.netlist}` : undefined;
}

const GENERIC_STEMS = new Set(["gen", "spec", "specs", "template", "default", "main", "params"]);
const NETLIST_EXT = /\.(sp|spice|cir|cdl|net|spi)$/i;

/** The file name a netlist is stored under for user text (as the server does): basename, unsafe characters to `_`, `.sp` added when there is no SPICE extension. "" for empty text. */
export function sanitizeNetlistFile(text: string): string {
  const raw = text.trim();
  if (!raw) return "";
  let base = raw.replace(/\\/g, "/").split("/").pop() ?? "";
  base = base.replace(/[^A-Za-z0-9_.+-]/g, "_").replace(/^[.+-]+/, "") || "netlist";
  return (NETLIST_EXT.test(base) ? base : `${base}.sp`).slice(0, 128);
}

/** The default netlist file name for a template (mirrors the server's `template_netlist_file`): the template's name plus `.sp`; a file's stem (its folder when the stem is generic, `inv/gen.yaml` gives `inv.sp`). */
export function defaultNetlistFile(template: string): string {
  const t = template.trim().replace(/\\/g, "/");
  const parts = t.split("/").filter(Boolean);
  let stem = "";
  if (/\.ya?ml$/i.test(t) && parts.length) {
    stem = (parts[parts.length - 1] ?? "").replace(/\.[^.]*$/, "");
    if (GENERIC_STEMS.has(stem.toLowerCase()) && parts.length > 1) stem = parts[parts.length - 2] ?? stem;
  } else if (parts.length) {
    const last = parts[parts.length - 1] ?? "";
    stem = parts.length === 1 ? (last.split(".").pop() ?? "") : last;
  }
  return sanitizeNetlistFile(stem || "netlist");
}
