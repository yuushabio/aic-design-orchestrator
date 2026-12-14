import { useEffect, useState } from "react";
import type { PdkInfo } from "../api/types";
import { api } from "../store/settings";
import { designHref, navigate } from "../lib/route";
import { Modal } from "./Modal";
import mcss from "./Modal.module.css";
import { ErrorBox, Field } from "./ui";

export function NewDesignDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (name: string) => void }) {
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [pdks, setPdks] = useState<PdkInfo[]>([]);
  const [pdk, setPdk] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const valid = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(name);

  useEffect(() => {
    let live = true;
    api.pdks().then((l) => {
      if (!live) return;
      setPdks(l);
      setPdk((cur) => cur || (l.find((p) => p.default) ?? l[0])?.name || "");
    }).catch(() => undefined);
    return () => { live = false; };
  }, []);

  const create = async () => {
    setBusy(true); setErr(null);
    try {
      const netlist = file ? await file.text() : undefined;
      const d = await api.createDesign({ name, ...(pdk ? { pdk } : {}), ...(netlist !== undefined && file ? { netlist, netlist_name: file.name } : {}) });
      onCreated(d.name);
      onClose();
      navigate(designHref(d.name, "netlist", "edit"));
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  return (
    <Modal title="New design" onClose={onClose} footer={
      <>
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={!valid || busy} onClick={() => void create()}>Create</button>
      </>
    }>
      <form className={mcss["form"]} onSubmit={(e) => { e.preventDefault(); if (valid && !busy) void create(); }}>
        <Field label="Name" htmlFor="nd-name" required error={name !== "" && !valid ? "Letters, digits, _ . - ; must start with a letter or digit." : undefined}>
          <input id="nd-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. ota5" aria-label="Design name" />
        </Field>
        {pdks.length > 0 && (
          <Field label="Process (PDK)" htmlFor="nd-pdk">
            <select id="nd-pdk" value={pdk} onChange={(e) => setPdk(e.target.value)} aria-label="PDK">
              {pdks.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.name}{p.description ? ` - ${p.description}` : ""}{p.installed ? "" : " (not installed)"}
                </option>
              ))}
            </select>
          </Field>
        )}
        <Field label="Netlist file" htmlFor="nd-file" help="Optional SPICE netlist; you can also paste or upload one later.">
          <input id="nd-file" type="file" accept=".sp,.spice,.cir,.cdl,.net,.txt" aria-label="Netlist file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </Field>
        <ErrorBox error={err} />
      </form>
    </Modal>
  );
}
