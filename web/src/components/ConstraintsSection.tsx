import { useState, type ReactNode } from "react";
import { Plus, X } from "lucide-react";
import type { JsonSchema } from "../api/types";
import { mergeGroup, pickProperties, setCount } from "../lib/algorithms";
import {
  NAME_RE, cellKey, constraintsSet, perTables, plainConstraints, removeRow, rowNames, setCell, type PerColumn, type PerTable,
} from "../lib/constraints";
import { FILTER_MIN, filterKeys, groupName } from "../lib/schemaGroups";
import { SchemaForm } from "./SchemaForm";
import { Disclosure, TableWrap, ui } from "./ui";
import css from "./PluginPicker.module.css";

/** A collapsible group of fields with its "(total, n set)" count. */
export function OptionSection({ id, title, count, total, open, children }: { id: string; title: string; count: number; total: number; open: boolean; children: ReactNode }) {
  const [isOpen, setOpen] = useState(open);
  return (
    <Disclosure testId={`optgroup-${id}`} open={isOpen} onToggle={setOpen} summary={`${title} `} count={`(${total}${count ? `, ${count} set` : ""})`}>
      {children}
    </Disclosure>
  );
}

type Props = {
  schema: JsonSchema;
  /** The schema keys of the constraint properties. */
  keys: string[];
  /** The whole form value (options and constraints); the keys are the schema's. */
  value: Record<string, unknown>;
  onChange: (value: Record<string, unknown>) => void;
  /** Used in test ids. */
  id: string;
};

/**
 * What the engine is asked to achieve, apart from the options that say how it runs: one collapsed section, its plain
 * fields grouped by the backend's `x-group` in the compact grid (with a filter), and the per-name fields (per net, per
 * block) as tables with one row per name.
 */
export function ConstraintsSection({ schema, keys, value, onChange, id }: Props) {
  const [query, setQuery] = useState("");
  const plain = plainConstraints(schema, keys);
  const perKeys = keys.filter((k) => !plain.includes(k));
  const tables = perTables(schema, perKeys);
  const props = (schema.properties ?? {}) as Record<string, Record<string, unknown>>;
  const filterable = keys.length > FILTER_MIN;
  const q = filterable ? query : "";
  const filtering = q.trim() !== "";
  const groups = new Map<string, string[]>();
  for (const k of plain) {
    const g = groupName(props[k] ?? {}) ?? "General";
    const l = groups.get(g);
    if (l) l.push(k); else groups.set(g, [k]);
  }
  const set = constraintsSet(value, schema, keys);
  const shownTables = filtering ? tables.filter((t) => t.columns.some((c) => filterKeys(schema, [c.key], q).length > 0)) : tables;
  const nothing = filtering && shownTables.length === 0 && [...groups.values()].every((ks) => filterKeys(schema, ks, q).length === 0);

  return (
    <Disclosure testId={`constraints-${id}`} summary="Constraints " count={`(${keys.length}${set ? `, ${set} set` : ""})`}>
      <div className={css["options"]}>
        {filterable && (
          <div className={css["optionsBar"]}>
            <input type="search" placeholder={`Filter ${keys.length} constraints`} aria-label="filter constraints" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
        )}
        {[...groups].map(([g, ks]) => {
          const shown = filtering ? filterKeys(schema, ks, q) : ks;
          if (shown.length === 0) return null;
          return (
            <OptionSection key={`${g}${filtering ? "/f" : ""}`} id={`c:${g}`} title={g} count={setCount(value, ks)} total={ks.length} open={filtering}>
              <SchemaForm
                compact
                schema={pickProperties(schema, shown)}
                value={Object.fromEntries(shown.filter((k) => value[k] !== undefined).map((k) => [k, value[k]]))}
                onChange={(part) => onChange(mergeGroup(value, shown, part))}
              />
            </OptionSection>
          );
        })}
        {shownTables.map((t) => <PerNameTableView key={t.scope} table={t} value={value} onChange={onChange} open={filtering} />)}
        {nothing && <div className={ui["muted"]}>No constraint matches "{query}".</div>}
      </div>
    </Disclosure>
  );
}

function PerNameTableView({ table, value, onChange, open }: { table: PerTable; value: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void; open: boolean }) {
  const given = rowNames(table, value);
  const [extra, setExtra] = useState<string[]>([]);
  const [draft, setDraft] = useState("");
  const names = [...given, ...extra.filter((n) => !given.includes(n))];
  const bad = draft !== "" && !NAME_RE.test(draft);
  const dup = names.includes(draft);
  const add = () => { if (draft && !bad && !dup) { setExtra([...extra, draft]); setDraft(""); } };
  const cells = table.columns.length * names.length;
  const set = names.reduce((c, n) => c + table.columns.filter((col) => value[cellKey(col, n)] !== undefined).length, 0);
  return (
    <Disclosure testId={`per-${table.scope}`} open={open || undefined} summary={`${table.title} `} count={`(${table.columns.length} field${table.columns.length === 1 ? "" : "s"}${set ? `, ${set} set of ${cells}` : ""})`}>
      {names.length > 0 && (
        <TableWrap>
          <table aria-label={table.title}>
            <thead>
              <tr>
                <th>{table.scope.replace(/_/g, " ")}</th>
                {table.columns.map((c) => <th key={c.key} title={String(c.schema["description"] ?? "")}>{c.title}</th>)}
                <th />
              </tr>
            </thead>
            <tbody>
              {names.map((n) => (
                <tr key={n} data-testid={`per-row-${n}`}>
                  <td><b>{n}</b></td>
                  {table.columns.map((c) => (
                    <td key={c.key}>
                      <CellInput column={c} name={n} value={value[cellKey(c, n)]} onChange={(v) => onChange(setCell(value, c, n, v))} />
                    </td>
                  ))}
                  <td>
                    <button type="button" className="small" aria-label={`remove ${n}`} onClick={() => { setExtra(extra.filter((x) => x !== n)); onChange(removeRow(table, value, n)); }}><X size={13} /></button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
      <div className={css["row"]}>
        <input aria-label={`new ${table.scope} name`} placeholder={`${table.scope.replace(/_/g, " ")} name`} value={draft} onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }} />
        <button type="button" className="small" disabled={!draft || bad || dup} onClick={add}><Plus size={13} /> Add row</button>
      </div>
      {bad && <div className={ui["error"]} role="alert">A name has no dots, spaces or *.</div>}
      {names.length === 0 && <small className={ui["muted"]}>No row yet: add a name to set its {table.columns.map((c) => c.title.toLowerCase()).join(", ")}.</small>}
    </Disclosure>
  );
}

/** One table cell: a select for a choice or a boolean, a number box, else text (JSON for a free-form field). */
function CellInput({ column, name, value, onChange }: { column: PerColumn; name: string; value: unknown; onChange: (v: unknown) => void }) {
  const s = column.schema;
  const label = `${name} ${column.title}`;
  const def = s["default"] === undefined ? "" : String(s["default"]);
  const en = Array.isArray(s["enum"]) ? (s["enum"] as unknown[]) : null;
  if (en || s["type"] === "boolean") {
    const opts = en ?? [true, false];
    return (
      <select aria-label={label} value={value === undefined ? "" : String(value)} onChange={(e) => {
        const raw = e.target.value;
        onChange(raw === "" ? undefined : en ? raw : raw === "true");
      }}>
        <option value="">{def ? `default (${def})` : "default"}</option>
        {opts.map((o) => <option key={String(o)} value={String(o)}>{String(o)}</option>)}
      </select>
    );
  }
  if (s["type"] === "number" || s["type"] === "integer") {
    return (
      <input type="number" aria-label={label} value={value === undefined ? "" : String(value)} placeholder={def}
        onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))} />
    );
  }
  return <input aria-label={label} value={value === undefined ? "" : String(value)} placeholder={def} onChange={(e) => onChange(e.target.value)} />;
}
