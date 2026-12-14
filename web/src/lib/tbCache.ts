/**
 * What the testbench builder derived for a design and form state, kept for the page's lifetime: the ports of the netlist
 * (with the roles guessed from their names) and the generated testbench of a request. Cycling the flow rail or the action
 * tabs remounts the setup; it then starts from these and calls the server again only when its inputs changed.
 */
import type { TbBody, TbResult } from "../api/sim";

export type PortsEntry = { ports: string[]; nets: string[]; top: string | null; guessed: Record<string, string> };

const MAX = 60;
const ports = new Map<string, PortsEntry>();
const generated = new Map<string, TbResult>();

const remember = <T>(m: Map<string, T>, key: string, value: T): void => {
  m.delete(key);
  m.set(key, value);
  if (m.size > MAX) m.delete(m.keys().next().value as string);
};

/** Key of the ports of one netlist: the design (and its version), and the file and top when another SPICE file is simulated. */
export const portsKey = (design: string, version: string | undefined, path: string, top: string): string => JSON.stringify([design, version ?? "", path, top]);
/** Key of a generated testbench: the design and the request body. */
export const genKey = (design: string, body: TbBody): string => JSON.stringify([design, body]);

export const getPorts = (key: string): PortsEntry | undefined => ports.get(key);
export const putPorts = (key: string, e: PortsEntry): void => remember(ports, key, e);
export const getGenerated = (key: string): TbResult | undefined => generated.get(key);
export const putGenerated = (key: string, r: TbResult): void => remember(generated, key, r);

/** For tests. */
export function resetTbCache(): void { ports.clear(); generated.clear(); }
