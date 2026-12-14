import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight, Info, Plus, RotateCcw, X } from "lucide-react";
import type { JsonSchema } from "../api/types";
import { buildForm, parseJson, type Field as FormField } from "../lib/schemaForm";
import { countSet, fieldLabel, formatDefault, splitParams } from "../lib/params";
import { pathSpec } from "../lib/pathField";
import { COMPACT_MIN, FILTER_MIN, countChanged, filterLayout, groupName, isChanged, layoutParams } from "../lib/schemaGroups";
import { widgetOf } from "../lib/widgets";
import { PathField } from "./PathField";
import { WidgetField } from "./SchemaWidgets";
import { CheckField, Disclosure, Field } from "./ui";
import css from "./SchemaForm.module.css";

type Errors = Record<string, string>;
type Prop = { name: string; required: boolean; field: FormField };

/**
 * Form for a JSON schema. Every field uses the shared Field row (label | control + help/default).
 * With `advanced`, the top level follows the parameter-layout rule of lib/params.ts: required fields
 * first, and plumbing / free-form JSON fields collapsed under one "Advanced" disclosure.
 */
export function SchemaForm({ schema, value, onChange, errors = {}, advanced = false, compact: flat = false }: {
  schema: JsonSchema;
  value: Record<string, unknown>;
  onChange: (v: Record<string, unknown>) => void;
  errors?: Errors;
  advanced?: boolean;
  /** The fields only, in the compact grid (tooltips, changed marks); the caller supplies grouping and filter. */
  compact?: boolean;
}) {
  const root = buildForm(schema);
  if (root.kind !== "object" || !root.properties) {
    return <JsonField id="root" field={root} value={value} onChange={(v) => onChange((v ?? {}) as Record<string, unknown>)} />;
  }
  if (flat) {
    const items = root.properties.map((p) => ({ ...p, kind: p.field.kind, schema: p.field.schema as Record<string, unknown> }));
    return <CompactFields items={items} value={value} onChange={onChange} errors={errors} />;
  }
  if (!advanced) return <ObjectFields props={root.properties} value={value} onChange={onChange} errors={errors} path="" />;
  const params = root.properties.map((p) => ({ ...p, kind: p.field.kind, schema: p.field.schema as Record<string, unknown> }));
  const compact = params.length > COMPACT_MIN || params.some((p) => groupName(p.schema) !== null);
  if (compact) return <CompactForm params={params} value={value} onChange={onChange} errors={errors} />;
  const { basic, advanced: adv } = splitParams(params);
  const names = adv.map((p) => p.name);
  const hasErr = names.some((n) => Object.keys(errors).some((k) => k === n || k.startsWith(`${n}.`)));
  return (
    <div className={css["form"]}>
      {basic.length > 0 && <ObjectFields props={basic} value={value} onChange={onChange} errors={errors} path="" />}
      {adv.length > 0 && (
        <AdvancedBlock key={hasErr ? "err" : "ok"} open={hasErr || countSet(value, names) > 0} count={`${adv.length} option${adv.length === 1 ? "" : "s"}${countSet(value, names) ? `, ${countSet(value, names)} set` : ""}`}>
          <ObjectFields props={adv} value={value} onChange={onChange} errors={errors} path="" />
        </AdvancedBlock>
      )}
    </div>
  );
}

type FormProp = Prop & { kind: FormField["kind"]; schema: Record<string, unknown> };

/**
 * Long schema: the essentials in a 2-3 column grid, the rest in collapsible groups (`x-group`, "Advanced"), descriptions as
 * tooltips, a filter box past FILTER_MIN fields, changed values marked with a reset. Presentation only: the value keeps its shape.
 */
function CompactForm({ params, value, onChange, errors }: {
  params: FormProp[]; value: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void; errors: Errors;
}) {
  const [query, setQuery] = useState("");
  const full = useMemo(() => layoutParams(params), [params]);
  const layout = filterLayout(full, query);
  const filtering = query.trim() !== "";
  const changed = countChanged(value, params);
  const shown = layout.essential.length + layout.groups.reduce((n, g) => n + g.items.length, 0);
  const resetAll = () => {
    const next = { ...value };
    for (const p of params) if (!p.required && isChanged(value[p.name], p.schema)) delete next[p.name];
    onChange(next);
  };
  return (
    <div className={css["form"]} data-testid="compact-form">
      {(params.length > FILTER_MIN || changed > 0) && (
        <div className={css["formBar"]}>
          {params.length > FILTER_MIN && (
            <input type="search" className={css["filter"]} placeholder={`Filter ${params.length} options`} aria-label="filter options" value={query}
              onChange={(e) => setQuery(e.target.value)} />
          )}
          {changed > 0 && <button type="button" className="small" onClick={resetAll} title="Back to the defaults" data-testid="reset-all">Reset {changed} changed</button>}
        </div>
      )}
      {layout.essential.length > 0 && <CompactFields items={layout.essential} value={value} onChange={onChange} errors={errors} />}
      {layout.groups.map((g) => {
        const hasErr = g.items.some((p) => Object.keys(errors).some((k) => k === p.name || k.startsWith(`${p.name}.`)));
        const n = countChanged(value, g.items);
        return (
          <GroupBlock key={`${g.name}|${filtering ? "f" : ""}${hasErr ? "e" : ""}`} name={g.name} open={filtering || hasErr || n > 0}
            count={`${g.items.length} option${g.items.length === 1 ? "" : "s"}${n ? `, ${n} changed` : ""}`}>
            <CompactFields items={g.items} value={value} onChange={onChange} errors={errors} />
          </GroupBlock>
        );
      })}
      {filtering && shown === 0 && <div className={css["noMatch"]}>No option matches "{query}".</div>}
    </div>
  );
}

function GroupBlock({ name, open, count, children }: { name: string; open: boolean; count: string; children: React.ReactNode }) {
  const [isOpen, setOpen] = useState(open);
  return <Disclosure summary={name} count={count} open={isOpen} onToggle={setOpen} testId={`group-${name}`}>{children}</Disclosure>;
}

function CompactFields({ items, value, onChange, errors }: {
  items: FormProp[]; value: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void; errors: Errors;
}) {
  const set = (name: string) => (v: unknown) => {
    const next = { ...value };
    if (v === undefined) delete next[name]; else next[name] = v;
    onChange(next);
  };
  return (
    <div className={css["grid"]}>
      {items.map((p) =>
        p.field.kind === "object" && p.field.properties ? (
          <div key={p.name} className={css["wide"]}>
            <FieldRow name={p.name} path={p.name} required={p.required} field={p.field} value={value[p.name]} error={errors[p.name]} errors={errors} onChange={set(p.name)} />
          </div>
        ) : (
          <CompactCell key={p.name} name={p.name} required={p.required} field={p.field} value={value[p.name]} error={errors[p.name]} onChange={set(p.name)} />
        ))}
    </div>
  );
}

/** Short fields (numbers, enums, booleans) take one grid cell; text, lists and JSON take the whole row. */
function isShort(f: FormField): boolean {
  if (widgetOf(f.schema)) return false;
  if (f.kind === "number" || f.kind === "integer" || f.kind === "boolean" || f.kind === "enum") return true;
  return f.kind === "string" && !pathSpec(f.schema);
}

function CompactCell({ name, required, field, value, onChange, error }: {
  name: string; required: boolean; field: FormField; value: unknown; onChange: (v: unknown) => void; error?: string;
}) {
  const title = fieldLabel(name, field.schema);
  const changed = isChanged(value, field.schema);
  const def = field.kind === "json" ? undefined : formatDefault(field.schema.default);
  const tip = [field.schema.description, def !== undefined ? `Default: ${def}` : ""].filter(Boolean).join("\n");
  const onOff = field.kind === "enum" && isOnOff(field.enumValues);
  const id = `f-${name}`;
  const check = field.kind === "boolean" || onOff;
  const checked = onOff ? (value ?? field.schema.default) === "on" : Boolean(value ?? field.schema.default ?? false);
  return (
    <div className={`${css["cell"]} ${isShort(field) ? "" : css["wide"]} ${changed ? css["changed"] : ""}`} data-testid={`field-${name}`} data-changed={changed || undefined}>
      <div className={css["cellHead"]}>
        {check ? (
          <label className={css["cellCheck"]} htmlFor={id} title={tip || undefined}>
            <input id={id} type="checkbox" checked={checked} onChange={(e) => onChange(onOff ? (e.target.checked ? "on" : "off") : e.target.checked)} />
            <span>{title}</span>
          </label>
        ) : (
          <label htmlFor={id} className={css["cellLabel"]} title={tip || undefined}>{title}{required && <span className={css["req"]} aria-hidden>*</span>}</label>
        )}
        {tip && <span className={css["tip"]} title={tip} role="img" aria-label={`help: ${title}`}><Info size={12} /></span>}
        {changed && !required && (
          <button type="button" className={css["reset"]} onClick={() => onChange(undefined)} title={`Reset to default${def !== undefined ? ` (${def})` : ""}`} aria-label={`reset ${title}`}>
            <RotateCcw size={12} />
          </button>
        )}
      </div>
      {!check && <Input id={id} fieldName={name} field={field} required={required} value={value} onChange={onChange} />}
      {error && <div className={css["err"]}>{error}</div>}
    </div>
  );
}

function AdvancedBlock({ open, count, children }: { open: boolean; count: string; children: React.ReactNode }) {
  const [isOpen, setOpen] = useState(open);
  return <Disclosure summary="Advanced" count={count} open={isOpen} onToggle={setOpen} testId="advanced">{children}</Disclosure>;
}

function ObjectFields({ props, value, onChange, errors, path }: {
  props: Prop[]; value: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void; errors: Errors; path: string;
}) {
  return (
    <div className={css["fields"]}>
      {props.map((p) => {
        const full = path ? `${path}.${p.name}` : p.name;
        return (
          <FieldRow
            key={p.name}
            name={p.name}
            path={full}
            required={p.required}
            field={p.field}
            value={value[p.name]}
            error={errors[full]}
            errors={errors}
            onChange={(v) => {
              const next = { ...value };
              if (v === undefined) delete next[p.name]; else next[p.name] = v;
              onChange(next);
            }}
          />
        );
      })}
    </div>
  );
}

function FieldRow({ name, path, required, field, value, onChange, error, errors }: {
  name: string; path: string; required: boolean; field: FormField; value: unknown;
  onChange: (v: unknown) => void; error?: string; errors: Errors;
}) {
  const title = fieldLabel(name, field.schema);
  if (field.kind === "object" && field.properties) {
    return (
      <Group title={title} path={path} count={field.properties.length}>
        <ObjectFields
          props={field.properties} path={path} errors={errors}
          value={(value ?? {}) as Record<string, unknown>}
          onChange={(v) => onChange(Object.keys(v).length ? v : undefined)}
        />
      </Group>
    );
  }
  const def = field.kind === "json" ? undefined : formatDefault(field.schema.default);
  const onOff = field.kind === "enum" && isOnOff(field.enumValues);
  if (field.kind === "boolean" || onOff) {
    // a boolean (or an "on|off" option, which keeps the words on the wire): the box next to its label
    const checked = onOff ? (value ?? field.schema.default) === "on" : Boolean(value ?? field.schema.default ?? false);
    return (
      <CheckField id={`f-${path}`} label={title} checked={checked} title={`${name}${field.schema.description ? `: ${field.schema.description}` : ""}`}
        onChange={(c) => onChange(onOff ? (c ? "on" : "off") : c)} help={field.schema.description} def={def} error={error} testId={`field-${path}`} />
    );
  }
  return (
    <Field label={title} htmlFor={`f-${path}`} required={required} title={name === title ? field.schema.description : `${name}${field.schema.description ? `: ${field.schema.description}` : ""}`}
      help={field.schema.description} def={def} error={error} testId={`field-${path}`}>
      <Input id={`f-${path}`} fieldName={name} field={field} required={required} value={value} onChange={onChange} />
    </Field>
  );
}

/** A nested object: a collapsible group of its own fields (closed by default). */
function Group({ title, path, count, children }: { title: string; path: string; count: number; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={css["group"]} data-testid={`group-${path}`}>
      <button type="button" className={css["groupHead"]} aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />} {title}
        <span className={css["groupCount"]}>{count} field{count === 1 ? "" : "s"}</span>
      </button>
      {open && <div className={css["groupBody"]}>{children}</div>}
    </div>
  );
}

function Input({ id, fieldName, field, required, value, onChange }: {
  id: string; fieldName: string; field: FormField; required: boolean; value: unknown; onChange: (v: unknown) => void;
}) {
  // a widget the schema asks for (name pickers, a rows editor), whatever the backend or plugin it comes from
  if (widgetOf(field.schema)) return <WidgetField id={id} label={fieldLabel(fieldName, field.schema)} schema={field.schema} value={value} onChange={onChange} />;
  const path = field.kind === "string" ? pathSpec(field.schema) : null;
  if (path) {
    return <PathField id={id} field={fieldName} spec={path} value={(value as string | undefined) ?? ""} onChange={onChange} placeholder={required ? undefined : "(optional)"} />;
  }
  switch (field.kind) {
    case "string":
      return (
        <input id={id} type="text" value={(value as string | undefined) ?? ""}
          placeholder={typeof field.schema["x-placeholder"] === "string" ? field.schema["x-placeholder"] : field.nullable || !required ? "(optional)" : ""}
          onChange={(e) => onChange(e.target.value === "" ? undefined : e.target.value)} />
      );
    case "number":
    case "integer":
      return (
        <input id={id} type="number" step={field.kind === "integer" ? 1 : "any"}
          value={value === undefined || value === null ? "" : String(value)}
          placeholder={required ? "" : "(optional)"}
          min={field.schema.minimum} max={field.schema.maximum}
          onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))} />
      );
    case "boolean":
      return (
        <span className={css["check"]}>
          <input id={id} type="checkbox" checked={Boolean(value ?? field.schema.default ?? false)}
            onChange={(e) => onChange(e.target.checked)} />
        </span>
      );
    case "enum":
      if (isOnOff(field.enumValues)) {
        // an "on|off" option is a checkbox; it keeps the words on the wire
        const on = (value ?? field.schema.default) === "on";
        return <span className={css["check"]}><input id={id} type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked ? "on" : "off")} /></span>;
      }
      return <EnumSelect id={id} values={field.enumValues ?? []} value={value} optional={!required || field.nullable} onChange={onChange} />;
    case "array":
      return <ArrayInput id={id} field={field} value={value} onChange={onChange} />;
    default:
      return <JsonField id={id} field={field} value={value} onChange={onChange} />;
  }
}

/** Exactly the words on and off (any order): shown as a checkbox. */
export function isOnOff(values: unknown[] | undefined): boolean {
  return !!values && values.length === 2 && values.includes("on") && values.includes("off");
}

function EnumSelect({ id, values, value, optional, onChange }: {
  id: string; values: unknown[]; value: unknown; optional: boolean; onChange: (v: unknown) => void;
}) {
  const idx = values.findIndex((v) => v === value);
  return (
    <select id={id} value={idx >= 0 ? String(idx) : ""}
      onChange={(e) => onChange(e.target.value === "" ? undefined : values[Number(e.target.value)])}>
      {(optional || idx < 0) && <option value="">{optional ? "(default)" : "(select)"}</option>}
      {values.map((v, i) => <option key={i} value={String(i)}>{String(v)}</option>)}
    </select>
  );
}

function ArrayInput({ id, field, value, onChange }: {
  id: string; field: FormField; value: unknown; onChange: (v: unknown) => void;
}) {
  const items = Array.isArray(value) ? (value as unknown[]) : [];
  const set = (next: unknown[]) => onChange(next.length ? next : undefined);
  const kind = field.itemKind ?? "string";
  const blank = (): unknown => (kind === "boolean" ? false : kind === "enum" ? field.itemEnum?.[0] : kind === "string" ? "" : 0);
  return (
    <div className={css["items"]} id={id}>
      {items.map((it, i) => (
        <div className={css["item"]} key={i}>
          {kind === "enum" ? (
            <EnumSelect id={`${id}-${i}`} values={field.itemEnum ?? []} value={it} optional={false}
              onChange={(v) => set(items.map((x, j) => (j === i ? v : x)))} />
          ) : kind === "boolean" ? (
            <input type="checkbox" aria-label={`item ${i}`} checked={Boolean(it)}
              onChange={(e) => set(items.map((x, j) => (j === i ? e.target.checked : x)))} />
          ) : (
            <input aria-label={`item ${i}`} type={kind === "string" ? "text" : "number"} step={kind === "integer" ? 1 : "any"}
              value={String(it ?? "")}
              onChange={(e) => set(items.map((x, j) => (j === i ? (kind === "string" ? e.target.value : Number(e.target.value)) : x)))} />
          )}
          <button type="button" className="small" aria-label={`remove item ${i}`} onClick={() => onChange(items.length > 1 ? items.filter((_, j) => j !== i) : undefined)}>
            <X size={14} />
          </button>
        </div>
      ))}
      <div><button type="button" className="small" onClick={() => set([...items, blank()])}><Plus size={14} /> add</button></div>
    </div>
  );
}

function JsonField({ id, field, value, onChange }: {
  id: string; field: FormField; value: unknown; onChange: (v: unknown) => void;
}) {
  const [text, setText] = useState(value === undefined ? "" : JSON.stringify(value, null, 2));
  const [error, setError] = useState<string | null>(null);
  return (
    <div className={css["json"]}>
      <textarea id={id} value={text} spellCheck={false}
        placeholder={field.nullable ? "JSON (optional)" : "JSON"}
        aria-invalid={error !== null}
        onChange={(e) => {
          const t = e.target.value;
          setText(t);
          if (t.trim() === "") { setError(null); onChange(undefined); return; }
          const r = parseJson(t);
          if (r.ok) { setError(null); onChange(r.value); } else setError(r.error);
        }} />
      {error && <div className={css["err"]} role="alert">Invalid JSON: {error}</div>}
    </div>
  );
}
