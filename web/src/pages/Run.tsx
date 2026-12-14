import { useEffect, useMemo, useState } from "react";
import { Play, Route as RouteIcon } from "lucide-react";
import { api } from "../store/settings";
import { useDraftState } from "../store/drafts";
import type { BackendInfo, OpInfo, RoutingDecision } from "../api/types";
import { SchemaForm } from "../components/SchemaForm";
import { buildForm, pruneValue, validate } from "../lib/schemaForm";
import { navigate } from "../lib/route";
import { Badge, ErrorBox, Field, Fields, PageHeader, RunBar, Section, SubHead, TableWrap } from "../components/ui";

export function RunPage({ initialOp }: { initialOp?: string | null }) {
  const [ops, setOps] = useState<OpInfo[]>([]);
  const [backends, setBackends] = useState<BackendInfo[]>([]);
  // what was picked and typed survives leaving the page (per operation for the values), until Submit
  const [domain, setDomain] = useDraftState("run/domain", "");
  const [opName, setOpName] = useDraftState("run/op", initialOp ?? "");
  const [backend, setBackend] = useDraftState("run/backend", "");
  const [values, setValues] = useDraftState<Record<string, Record<string, unknown>>>("run/values", {});
  const value = values[opName] ?? {};
  const setValue = (v: Record<string, unknown>) => setValues((all) => ({ ...all, [opName]: v }));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [decision, setDecision] = useState<RoutingDecision | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.ops().then((o) => {
      setOps(o);
      const pre = o.find((x) => x.name === initialOp);
      if (pre) { setDomain(pre.domain); setOpName(pre.name); }
      else if (o[0]) { setDomain((cur) => cur || o[0]!.domain); setOpName((cur) => cur || o[0]!.name); }
    }).catch(setErr);
    api.backends().then(setBackends).catch(() => undefined);
  }, [initialOp]);

  const domains = useMemo(() => [...new Set(ops.map((o) => o.domain))].sort(), [ops]);
  const domainOps = ops.filter((o) => o.domain === domain);
  const op = ops.find((o) => o.name === opName);
  const candidates = backends.filter((b) => op && b.ops.includes(op.name));

  const chooseOp = (name: string) => { setOpName(name); setErrors({}); setDecision(null); setBackend(""); };

  const submit = async () => {
    if (!op) return;
    const errs = validate(buildForm(op.request), value);
    setErrors(errs);
    if (Object.keys(errs).length) return;
    setBusy(true); setErr(null);
    try {
      const job = await api.submit(op.name, pruneValue(value) as Record<string, unknown>, backend || undefined);
      setValues((all) => { const n = { ...all }; delete n[op.name]; return n; });
      navigate(`jobs/${job.id}`);
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const explain = async () => {
    if (!op) return;
    setErr(null);
    try { setDecision(await api.explain(op.name, backend || undefined)); } catch (e) { setDecision(null); setErr(e); }
  };

  return (
    <div>
      <PageHeader title="Ops console" meta={<span>Run one operation directly, outside the design flow.</span>} />
      <ErrorBox error={err} />
      <Section title="Configuration" aside={op && <span>{op.summary}</span>}>
        <Fields>
          <Field label="Domain" htmlFor="run-domain">
            <select id="run-domain" value={domain} onChange={(e) => { setDomain(e.target.value); const first = ops.find((o) => o.domain === e.target.value); if (first) chooseOp(first.name); }}>
              {domains.map((d) => <option key={d}>{d}</option>)}
            </select>
          </Field>
          <Field label="Operation" htmlFor="run-op">
            <select id="run-op" value={opName} onChange={(e) => chooseOp(e.target.value)}>
              {domainOps.map((o) => <option key={o.name} value={o.name}>{o.name}</option>)}
            </select>
          </Field>
          <Field label="Backend" htmlFor="run-backend" help={`${candidates.length} backend(s) provide this operation; auto picks by the routing rules (Explain shows why).`}>
            <select id="run-backend" value={backend} onChange={(e) => { setBackend(e.target.value); setDecision(null); }}>
              <option value="">auto</option>
              {candidates.map((b) => <option key={b.name}>{b.name}</option>)}
            </select>
          </Field>
        </Fields>
        {op && <SubHead>Parameters</SubHead>}
        {op && <SchemaForm key={op.name} schema={op.request} value={value} onChange={setValue} errors={errors} advanced />}
      </Section>
      {op && (
        <RunBar hint="Submit opens the job page.">
          <button className="primary" onClick={() => void submit()} disabled={busy}><Play size={14} /> Submit</button>
          <button onClick={() => void explain()}><RouteIcon size={14} /> Explain</button>
        </RunBar>
      )}
      {decision && (
        <Section title="Backend choice" aside={<span>{decision.source}</span>}>
          <div><b>{decision.backend}</b>: {decision.explanation}</div>
          <TableWrap>
            <table aria-label="candidates">
              <thead><tr><th>Backend</th><th>Accepted</th><th>Reason</th></tr></thead>
              <tbody>
                {decision.candidates.map((c) => (
                  <tr key={c.backend}><td><b>{c.backend}</b></td><td><Badge tone={c.accepted ? "ok" : "err"}>{c.accepted ? "yes" : "no"}</Badge></td><td>{c.reason}</td></tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        </Section>
      )}
    </div>
  );
}
