/**
 * What the generic schema form needs from the page it is shown on, for the widgets a schema may ask for:
 *  - the names a `names` widget picks from (`x-names`: `devices`, `nets`, ...), each with the subcircuit it is in;
 *  - the store of a field that is not a request option (`x-bind`): `constraints.<kind>` is the design's shared
 *    constraint of that kind, saved on the design at once.
 * A form outside a design (the ops console) has no context: a name is then typed, and a bound field says where it is set.
 */
import { createContext, useContext } from "react";

/** A name a widget can pick, with the subcircuit it lives in (`scope`; the top cell's are offered first). */
export type NameRow = { name: string; scope: string };

/** The value of a bound field and how to save it; `error` is why the last save failed. */
export type BoundValue = { value: unknown; set: (v: unknown) => void; busy: boolean; error: unknown };

export type FormCtx = {
  /** The names of one source (`devices`, `nets`); null when the page has no such list. */
  names: (source: string) => NameRow[] | null;
  /** The scope of the top-level names (the top subcircuit, or the file root). */
  topScope: string;
  /** The store behind an `x-bind` path; null when this page has none for it. */
  bound: (path: string) => BoundValue | null;
};

export const FormContext = createContext<FormCtx | null>(null);

export function useFormContext(): FormCtx | null {
  return useContext(FormContext);
}

/** The scope of the top-level names: the top subcircuit when it has any, else the file root. */
export function topScopeOf(rows: readonly NameRow[], top: string | null | undefined): string {
  return top && rows.some((r) => r.scope === top) ? top : rows.some((r) => r.scope === "") ? "" : (top ?? "");
}

/** `x-bind` path -> the key below `constraints.` (null: another store). */
export function constraintKind(path: string): string | null {
  return path.startsWith("constraints.") && path.length > "constraints.".length ? path.slice("constraints.".length) : null;
}
