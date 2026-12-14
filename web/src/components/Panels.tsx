import { useRef, useState, type ReactNode } from "react";
import { Upload } from "lucide-react";
import { api } from "../store/settings";
import type { OpInfo } from "../api/types";
import { parseJson } from "../lib/schemaForm";
import { ErrorBox, Field, Fields, Section, ui } from "./ui";

/** Upload a file into the design: role=netlist replaces the SPICE text, role=gds sets the layout. */
export function UploadCard({ design, role, title, accept, onDone }: {
  design: string; role: "netlist" | "gds"; title: string; accept: string; onDone: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [cell, setCell] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<unknown>(null);
  const input = useRef<HTMLInputElement>(null);

  const go = async () => {
    if (!file) return;
    setBusy(true); setErr(null); setMsg("");
    try {
      const r = await api.upload(design, file, role, role === "gds" && cell.trim() ? cell.trim() : undefined);
      const errors = r.netlist?.diagnostics.filter((d) => d.severity === "error").length ?? 0;
      setMsg(`Uploaded ${r.name} (${r.size} bytes)${role === "netlist" ? `, ${r.netlist?.devices.length ?? 0} devices, ${errors} errors` : ""}.`);
      setFile(null);
      if (input.current) input.current.value = "";
      onDone();
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  return (
    <Section title={title}>
      <Fields>
        <Field label="File" htmlFor={`upload-${role}`} help={`Accepted: ${accept.split(",").join(" ")}`}>
          <input id={`upload-${role}`} ref={input} type="file" accept={accept} aria-label={`${role} file`} onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </Field>
        {role === "gds" && (
          <Field label="Cell" htmlFor="upload-cell" help="Top cell to use; empty = the file's top cell.">
            <input id="upload-cell" value={cell} onChange={(e) => setCell(e.target.value)} placeholder="top cell (optional)" aria-label="cell" />
          </Field>
        )}
      </Fields>
      <div className={ui["toolbar"]}>
        <button className="primary" disabled={!file || busy} onClick={() => void go()}><Upload size={14} /> Upload</button>
        {msg && <span className={ui["muted"]} role="status">{msg}</span>}
      </div>
      <ErrorBox error={err} />
    </Section>
  );
}

export type GenForm = { template: string; params: string; outputs: string[] };
export const emptyGen: GenForm = { template: "", params: "", outputs: ["gds"] };

const OUTPUTS = ["gds", "oasis", "lef", "spice", "def"];

export function outputChoices(op: OpInfo | null): string[] {
  const props = (op?.request.properties ?? {}) as Record<string, { items?: { enum?: unknown[] } }>;
  const e = props["outputs"]?.items?.enum;
  return Array.isArray(e) && e.length ? e.map(String) : OUTPUTS;
}

/** Build the generator params; returns an error message when the params JSON is invalid. */
export function buildGenParams(g: GenForm): { value?: Record<string, unknown>; error?: string } {
  const out: Record<string, unknown> = { outputs: g.outputs };
  if (g.template.trim()) out["template"] = g.template.trim();
  if (g.params.trim()) {
    const r = parseJson(g.params);
    if (!r.ok) return { error: `Generator params: ${r.error}` };
    if (typeof r.value !== "object" || r.value === null || Array.isArray(r.value)) return { error: "Generator params must be a JSON object" };
    out["params"] = r.value;
  }
  return { value: out };
}

/** `templateSlot`: the template picker of a template-driven backend (BAG), in place of the free-text template and parameters. */
export function GenerationForm({ value, onChange, op, templateSlot }: { value: GenForm; onChange: (v: GenForm) => void; op: OpInfo | null; templateSlot?: ReactNode }) {
  const choices = outputChoices(op);
  const bad = value.params.trim() ? !parseJson(value.params).ok : false;
  return (
    <Fields label="generator">
      {templateSlot ?? (
        <>
          <Field label="Template" htmlFor="gen-template" help="Generator template; leave empty for netlist-driven generators.">
            <input id="gen-template" value={value.template} onChange={(e) => onChange({ ...value, template: e.target.value })}
              placeholder="(optional)" aria-label="template" />
          </Field>
          <Field label="Generator parameters" htmlFor="gen-params" help="JSON object passed to the generator." error={bad ? "Invalid JSON" : undefined}>
            <textarea id="gen-params" value={value.params} aria-invalid={bad} onChange={(e) => onChange({ ...value, params: e.target.value })} spellCheck={false} aria-label="generator params" placeholder="{}" />
          </Field>
        </>
      )}
      <Field label="Outputs" help="Files the generator writes.">
        <div className={ui["toolbar"]} role="group" aria-label="outputs">
          {choices.map((o) => (
            <label key={o} className={ui["toolbar"]}>
              <input type="checkbox" checked={value.outputs.includes(o)}
                onChange={(e) => onChange({ ...value, outputs: e.target.checked ? [...value.outputs, o] : value.outputs.filter((x) => x !== o) })} />{o}
            </label>
          ))}
        </div>
      </Field>
    </Fields>
  );
}
