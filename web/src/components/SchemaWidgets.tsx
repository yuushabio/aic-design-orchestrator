import { useEffect, useRef, useState } from "react";
import { Plus, X } from "lucide-react";
import type { JsonSchema } from "../api/types";
import { useFormContext, type FormCtx } from "../lib/formContext";
import { describeError } from "../lib/consoleLog";
import {
  asRows, bindOf, candidates, cleanRows, columnsOf, emptyRow, enumTitle, namesSource, rowErrors, rowNotes, rowPath, sameValue, widgetOf,
  type Column, type Row,
} from "../lib/widgets";
import css from "./SchemaWidgets.module.css";

type Props = { id: string; label: string; schema: JsonSchema; value: unknown; onChange: (v: unknown) => void };

/**
 * A schema field with a widget (`x-widget`), wherever a schema asks for one. A field with `x-bind` is not a request
 * option: its value is read from, and saved to, the store the page gives for that path (the design's shared constraints).
 */
export function WidgetField({ id, label, schema, value, onChange }: Props) {
  const ctx = useFormContext();
  const bind = bindOf(schema);
  const store = bind ? ctx?.bound(bind) ?? null : null;
  if (bind && !store) {
    return <div className={css["hint"]} data-testid={`unbound-${id}`}>Set on the design ({bind}): open a stage of a design to edit it.</div>;
  }
  const v = store ? store.value : value;
  const set = store ? store.set : onChange;
  return (
    <div className={css["widget"]} data-testid={`widget-${id}`} data-bound={bind ?? undefined}>
      {widgetOf(schema) === "rows"
        ? <RowsField id={id} label={label} schema={schema} value={v} onChange={set} ctx={ctx} />
        : <NamesField id={id} label={label} schema={schema} value={v} onChange={set} ctx={ctx} />}
      {store && (
        <small className={css["hint"]}>
          Saved on the design{store.busy ? " (saving...)" : ""}: every backend that takes it uses the same; later stages go stale.
        </small>
      )}
      {store?.error != null && <div role="alert" className={css["err"]} data-testid={`widget-error-${id}`}>Not saved: {describeError(store.error)}</div>}
    </div>
  );
}

type Inner = Props & { ctx: FormCtx | null };

/** One name (a string) or several (an array) of the netlist; a text box when the page has no such list. */
function NamesField({ id, label, schema, value, onChange, ctx }: Inner) {
  const many = schema.type === "array";
  const all = ctx?.names(namesSource(schema)) ?? null;
  if (many) {
    const held = Array.isArray(value) ? value.map(String) : [];
    return <NamesPicker id={id} label={label} options={all ? candidates(all, ctx?.topScope ?? "", "", held) : null} value={held}
      onChange={(n) => onChange(n.length ? n : undefined)} />;
  }
  const held = typeof value === "string" ? value : "";
  return <NamePicker id={id} label={label} options={all ? candidates(all, ctx?.topScope ?? "", "", held ? [held] : []) : null} value={held}
    onChange={(n) => onChange(n || undefined)} />;
}

function NamePicker({ id, label, options, value, onChange }: { id: string; label: string; options: string[] | null; value: string; onChange: (v: string) => void }) {
  if (!options) return <input id={id} aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} />;
  return (
    <select id={id} aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">(select)</option>
      {options.map((n) => <option key={n} value={n}>{n}</option>)}
    </select>
  );
}

function NamesPicker({ id, label, options, value, onChange }: { id: string; label: string; options: string[] | null; value: string[]; onChange: (v: string[]) => void }) {
  if (!options) return <TypedNames id={id} label={label} value={value} onChange={onChange} />;
  if (options.length === 0) return <span className={css["hint"]}>Nothing to pick from here.</span>;
  const toggle = (n: string) => onChange(value.includes(n) ? value.filter((x) => x !== n) : [...value, n]);
  return (
    <div id={id} role="group" aria-label={label} className={css["names"]}>
      {options.map((n) => (
        <label key={n} className={css["name"]}>
          <input type="checkbox" aria-label={`${label} ${n}`} checked={value.includes(n)} onChange={() => toggle(n)} /> {n}
        </label>
      ))}
    </div>
  );
}

/** Names typed as a list (no netlist to pick from): the text is kept as typed, the names are what it splits into. */
function TypedNames({ id, label, value, onChange }: { id: string; label: string; value: string[]; onChange: (v: string[]) => void }) {
  const split = (t: string) => t.split(/[\s,]+/).filter(Boolean);
  const [text, setText] = useState(value.join(", "));
  const shown = sameValue(split(text), value) ? text : value.join(", ");
  return <input id={id} aria-label={label} value={shown} placeholder="a, b" onChange={(e) => { setText(e.target.value); onChange(split(e.target.value)); }} />;
}

/**
 * A list of records, one row each, columns from the item schema: a pair table (two name pickers and a choice), a group
 * editor (several names, a choice, a name, an instance path). A change is passed on only when every row is valid; until
 * then the rows are kept here with the reasons.
 */
function RowsField({ id, label, schema, value, onChange, ctx }: Inner) {
  const cols = columnsOf(schema);
  const stored = cleanRows(cols, asRows(value));
  const [draft, setDraft] = useState<Row[] | null>(null);
  const sent = useRef(false);
  const storedKey = JSON.stringify(stored);
  // the store took the rows (or changed elsewhere): what it holds is shown again
  useEffect(() => { if (sent.current) { sent.current = false; setDraft(null); } }, [storedKey]);
  const rows = draft ?? asRows(value);
  const errors = rowErrors(cols, rows);
  const commit = (next: Row[]) => {
    setDraft(next);
    if (Object.keys(rowErrors(cols, next)).length > 0) { sent.current = false; return; }
    const clean = cleanRows(cols, next);
    if (sameValue(clean, stored)) { sent.current = false; setDraft(null); return; }
    sent.current = true;
    onChange(clean.length ? clean : undefined);
  };
  const setCell = (i: number, key: string, v: unknown) => commit(rows.map((r, j) => (j === i ? { ...r, [key]: v } : r)));
  const noun = label.toLowerCase();

  return (
    <div className={css["rows"]} role="group" aria-label={label}>
      {rows.length === 0 && <span className={css["hint"]}>No {noun}.</span>}
      {rows.map((row, i) => (
        <div key={i} className={css["row"]} data-testid={`${id}-row-${i}`}>
          <div className={css["cells"]}>
            {cols.map((c) => <Cell key={c.key} id={`${id}-${i}-${c.key}`} label={`${label} ${i + 1} ${c.title}`} col={c} row={row} cols={cols} ctx={ctx} onChange={(v) => setCell(i, c.key, v)} />)}
            <button type="button" className="small" aria-label={`remove ${noun} ${i + 1}`} onClick={() => commit(rows.filter((_, j) => j !== i))}><X size={13} /></button>
          </div>
          {(errors[i] ?? []).map((m) => <div key={m} role="alert" className={css["err"]}>{m}</div>)}
          {rowNotes(cols, row).map((m) => <div key={m} className={css["note"]} data-testid={`${id}-note-${i}`}>{m}</div>)}
        </div>
      ))}
      <div className={css["bar"]}>
        <button type="button" className="small" onClick={() => commit([...rows, emptyRow(cols)])}><Plus size={13} /> Add</button>
        {draft && Object.keys(errors).length > 0 && <span className={css["hint"]}>Not saved yet: complete the rows above.</span>}
      </div>
    </div>
  );
}

function Cell({ id, label, col, row, cols, ctx, onChange }: { id: string; label: string; col: Column; row: Row; cols: Column[]; ctx: FormCtx | null; onChange: (v: unknown) => void }) {
  const v = row[col.key];
  const s = col.schema;
  const tip = s.description;
  const wrap = (node: React.ReactNode, wide = false) => (
    <label className={`${css["cell"]} ${wide ? css["wide"] : ""}`} title={tip}><span>{col.title}{col.required ? " *" : ""}</span>{node}</label>
  );
  if (col.kind === "name" || col.kind === "names") {
    const all = ctx?.names(col.source) ?? null;
    const path = rowPath(cols, row);
    if (col.kind === "name") {
      const held = typeof v === "string" ? v : "";
      return wrap(<NamePicker id={id} label={label} value={held} onChange={onChange} options={all ? candidates(all, ctx?.topScope ?? "", path, held ? [held] : []) : null} />);
    }
    const held = Array.isArray(v) ? v.map(String) : [];
    // not a <label>: it holds one checkbox per name
    return (
      <div className={`${css["cell"]} ${css["wide"]}`} title={tip}>
        <span>{col.title}{col.required ? " *" : ""} ({held.length} selected)</span>
        <NamesPicker id={id} label={label} value={held} onChange={onChange} options={all ? candidates(all, ctx?.topScope ?? "", path, held) : null} />
      </div>
    );
  }
  if (col.kind === "enum") {
    const foreign = v !== undefined && v !== "" && !col.values.includes(v);
    return wrap(
      <select id={id} aria-label={label} value={v === undefined ? "" : String(v)} onChange={(e) => onChange(col.values.find((x) => String(x) === e.target.value))}>
        {(!col.required && s.default === undefined) && <option value="">(default)</option>}
        {foreign && <option value={String(v)}>{String(v)} (not taken here)</option>}
        {col.values.map((x) => <option key={String(x)} value={String(x)}>{enumTitle(s, x)}</option>)}
      </select>,
    );
  }
  if (col.kind === "number") {
    return wrap(<input id={id} type="number" step="any" aria-label={label} value={v === undefined || v === null ? "" : String(v)} onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))} />);
  }
  return wrap(<input id={id} aria-label={label} value={typeof v === "string" ? v : ""} placeholder={col.kind === "path" ? "top level" : "(optional)"} onChange={(e) => onChange(e.target.value)} />);
}
