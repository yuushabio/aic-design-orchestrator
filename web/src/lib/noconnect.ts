/**
 * The no-connect convention. SPICE needs a node name on every terminal, so a terminal that is connected to nothing
 * carries a reserved placeholder node `__nc_<device>_<terminal>` (one per terminal, so two open terminals never short).
 * A placeholder is not a net: it is never listed, never a port or a rail, never labelled, and drawn as an open pin with
 * a no-connect mark. Connecting the terminal replaces the placeholder. The Python twin is `aicdo.ir.netlist`
 * (`NC_PREFIX`, `nc_node`, `is_nc_node`, `nc_terminal`); keep the two in step.
 */
export const NC_PREFIX = "__nc_";

/** The placeholder node of one terminal of a device. */
export const ncNode = (dev: string, term: string): string => `${NC_PREFIX}${dev}_${term}`;

/** True for a placeholder node (SPICE names are case-insensitive). */
export const isNcNode = (node: string): boolean => node.toLowerCase().startsWith(NC_PREFIX);

/** The terminal name encoded in `node` when it is a placeholder of device `dev`, else null. */
export function ncTerminal(dev: string, node: string): string | null {
  const head = `${NC_PREFIX}${dev}_`.toLowerCase();
  return node.toLowerCase().startsWith(head) && node.length > head.length ? node.slice(head.length) : null;
}

/** Throws when a user-typed net name collides with the reserved placeholder naming. */
export function assertNotNc(name: string): string {
  if (isNcNode(name)) throw new Error(`"${name}" is reserved for unconnected terminals (names starting with ${NC_PREFIX})`);
  return name;
}
