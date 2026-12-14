import { fetchTestbenches, type Testbenches } from "../api/sim";
import { resetTbCache } from "./tbCache";

let cache: Promise<Testbenches> | null = null;
let seen: Testbenches | null = null;

/** The testbench classes, fetched once per page load. */
export function loadTestbenchKinds(): Promise<Testbenches> {
  if (!cache) cache = fetchTestbenches().then((m) => { seen = m; return m; });
  cache.catch(() => { cache = null; });
  return cache;
}

/** The classes when they were fetched already (a remounted setup shows them at once), else null. */
export const peekTestbenchKinds = (): Testbenches | null => seen;

/** For tests: forget the cached classes. */
export const resetTestbenchKinds = (): void => { cache = null; seen = null; resetTbCache(); };
