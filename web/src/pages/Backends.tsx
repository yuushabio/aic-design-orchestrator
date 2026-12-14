import { Fragment, useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, RefreshCw } from "lucide-react";
import { api } from "../store/settings";
import type { BackendInfo } from "../api/types";
import { Badge, Disclosure, ErrorBox, PageHeader, PropList, Section, TableWrap, ui } from "../components/ui";

function status(b: BackendInfo) {
  if (b.error) return <Badge tone="err" title={b.error}>error</Badge>;
  if (!b.probe) return <Badge>not probed</Badge>;
  if (b.probe.available) return <Badge tone="ok">available</Badge>;
  const why = b.probe.reason ?? "";
  const first = why.split("\n")[0];
  return (
    <>
      <Badge tone="err" title={why || undefined}>unavailable</Badge>
      {first && <span className={ui["muted"]} title={why}> {first}</span>}
    </>
  );
}

export function BackendsPage() {
  const [rows, setRows] = useState<BackendInfo[]>([]);
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState<Record<string, boolean>>({});

  const load = useCallback(async (probe: boolean) => {
    setBusy(true);
    try { setRows(await api.backends(probe)); setErr(null); } catch (e) { setErr(e); } finally { setBusy(false); }
  }, []);
  useEffect(() => { void load(false); }, [load]);
  const probed = rows.filter((b) => b.probe).length;
  const up = rows.filter((b) => b.probe?.available).length;

  return (
    <div>
      <PageHeader title="Backends"
        meta={<span>{rows.length} backends{probed ? `, ${up} of ${probed} probed available` : ""}</span>}
        actions={<button onClick={() => void load(true)} disabled={busy}><RefreshCw size={14} /> Probe all</button>} />
      <ErrorBox error={err} />
      <Section title="Registered backends">
        <TableWrap>
          <table aria-label="backends">
            <thead><tr><th /><th>Name</th><th>Status</th><th className={ui["hideSm"]}>Domains</th><th className={`${ui["hideSm"]} ${ui["num"]}`}>Ops</th><th className={ui["hideSm"]}>Version</th></tr></thead>
            <tbody>
              {rows.map((b) => (
                <Fragment key={b.name}>
                  <tr className={ui["clickRow"]} onClick={() => setOpen({ ...open, [b.name]: !open[b.name] })}>
                    <td><button className="ghost small icon" aria-label={`details ${b.name}`} aria-expanded={Boolean(open[b.name])}
                      onClick={(e) => { e.stopPropagation(); setOpen({ ...open, [b.name]: !open[b.name] }); }}>
                      {open[b.name] ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</button></td>
                    <td><b>{b.title || b.name}</b>{b.title && b.title !== b.name && <span className={ui["muted"]}> ({b.name})</span>}{b.worker && <span className={ui["muted"]}> · worker</span>}</td>
                    <td>{status(b)}</td>
                    <td className={ui["hideSm"]}>{b.domains.join(", ")}</td>
                    <td className={`${ui["hideSm"]} ${ui["num"]}`}>{b.ops.length}</td>
                    <td className={`${ui["hideSm"]} ${ui["mono"]}`}>{b.probe?.version ?? ""}</td>
                  </tr>
                  {open[b.name] && (
                    <tr><td /><td colSpan={5}>
                      <div className={ui["fields"]}>
                        <PropList rows={[
                          { label: "Id", value: <span className={ui["mono"]}>{b.name}</span> },
                          { label: "Domains", value: b.domains.join(", ") || "-" },
                          { label: "Operations", value: <span className={ui["mono"]}>{b.ops.join(", ") || "-"}</span> },
                          { label: "Worker process", value: b.worker ? "yes" : "no" },
                          { label: "Version", value: b.probe?.version ?? "-" },
                          b.probe && !b.probe.available && b.probe.reason
                            ? { label: "Why unavailable", key: "why", value: <span className={ui["fieldErr"]} style={{ whiteSpace: "pre-wrap" }}>{b.probe.reason}</span> }
                            : null,
                          b.error ? { label: "Error", value: <span className={ui["fieldErr"]}>{b.error}</span> } : null,
                          ...Object.entries(b.probe?.details ?? {}).map(([k, v]) => ({ label: k, key: `d-${k}`, value: <span className={ui["mono"]}>{typeof v === "string" ? v : JSON.stringify(v)}</span> })),
                        ]} />
                        <Disclosure summary="Raw JSON"><pre>{JSON.stringify(b, null, 2)}</pre></Disclosure>
                      </div>
                    </td></tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </TableWrap>
      </Section>
    </div>
  );
}
