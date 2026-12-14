import { useEffect, useMemo, useState } from "react";
import { api } from "../store/settings";
import { useDraftState } from "../store/drafts";
import type { Design, NetlistTemplateDetail, NetlistTemplateInfo } from "../api/types";
import { designHref } from "../lib/route";
import { sanitizeNetlistFile } from "../lib/netlist";
import { describePortRoles, designAbstracts, groupNetlistTemplates, splitDesignName, splittableSubckts, unsupportedPdkNote } from "../lib/netlistTemplates";
import { ErrorBox, Notice, Section, ui } from "./ui";
import css from "./NetlistTemplates.module.css";

type PickerProps = {
  design: Design;
  /** Called after the design's netlist was replaced (the design and the netlist editor reload). */
  onApplied: () => void;
};

/**
 * "Start from template": the backend-independent netlist library (GET /netlist-templates). Grouped by category, with the
 * description, ports and a preview of the netlist for the design's PDK. "Use" sets the design's netlist from it.
 */
export function NetlistTemplatePicker({ design, onApplied }: PickerProps) {
  const pdk = design.pdk ?? undefined;
  const [list, setList] = useState<NetlistTemplateInfo[] | null>(null);
  // the pick and the file name survive a stage switch and a reload (until the template is used)
  const [picked, setPicked] = useDraftState<string | null>(`${design.name}/netlist-template/picked`, null);
  const [detail, setDetail] = useState<NetlistTemplateDetail | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [applied, setApplied] = useState<string | null>(null);
  const [fileName, setFileName] = useDraftState(`${design.name}/netlist-template/file`, "");

  useEffect(() => {
    let alive = true;
    setList(null);
    Promise.resolve().then(() => api.netlistTemplates(pdk)).then((l) => alive && setList(l), (e) => { if (alive) { setErr(e); setList([]); } });
    return () => { alive = false; };
  }, [pdk]);

  useEffect(() => {
    if (!picked) { setDetail(null); return; }
    let alive = true;
    setDetail(null);
    Promise.resolve().then(() => api.netlistTemplate(picked, pdk)).then((d) => alive && setDetail(d), (e) => alive && setErr(e));
    return () => { alive = false; };
  }, [picked, pdk]);

  const groups = useMemo(() => groupNetlistTemplates(list ?? []), [list]);
  const info = list?.find((t) => t.id === picked) ?? null;
  const warn = info ? unsupportedPdkNote(info, design.pdk) : null;
  const replacing = Boolean(design.netlist);

  const apply = async () => {
    if (!info) return;
    setBusy(true); setErr(null); setApplied(null);
    try {
      await api.netlistFromTemplate(design.name, info.id, pdk, sanitizeNetlistFile(fileName) || undefined);
      setApplied(info.name);
      onApplied();
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  return (
    <Section title="Start from template" testId="netlist-templates"
      aside={<span>{list ? `${list.length} templates` : "loading"}{pdk ? ` · ${pdk}` : ""}</span>}>
      <div className={css["panel"]}>
        <small className={`${ui["muted"]} ${css["note"]}`}>
          Ready-made circuits that belong to no backend. The one you pick is written into this design's netlist in the device
          models of the design's PDK; any backend can then lay it out.
        </small>
        <div className={css["groups"]}>
          {groups.map((g) => (
            <div key={g.category} role="group" aria-label={g.label}>
              <h4 className={css["groupHead"]}>{g.label}</h4>
              <ul className={css["list"]}>
                {g.templates.map((t) => (
                  <li key={t.id}>
                    <button type="button" className={css["item"]} aria-pressed={t.id === picked} onClick={() => { setPicked(t.id); setApplied(null); setErr(null); setFileName(""); }}>
                      <span className={css["itemName"]}>{t.name}
                        {t.uses.length > 0 && <span className={css["tag"]}>hierarchical</span>}
                        {t.supported === false && <span className={css["tag"]}>not for {pdk}</span>}
                      </span>
                      <span className={css["itemDesc"]}>{t.description}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>

        {info && (
          <div className={css["detail"]} data-testid="template-detail">
            {warn && <Notice tone="warn" role="alert">{warn}</Notice>}
            <dl className={css["meta"]}>
              <dt>Top cell</dt><dd className={css["mono"]}>{info.top}</dd>
              <dt>Ports</dt><dd>{describePortRoles(info.ports)}</dd>
              <dt>PDKs</dt><dd>{info.pdks.join(", ")}</dd>
              {info.testbench && <><dt>Testbench</dt><dd className={css["mono"]}>{info.testbench}</dd></>}
              {detail?.vdd != null && <><dt>Supply</dt><dd>{detail.vdd} V</dd></>}
            </dl>
            {info.uses.length > 0 && (
              <Notice tone="info">
                Hierarchical: the netlist holds a subcircuit for each of {info.uses.join(", ")}. After starting from it, "Make the
                subcircuit a separate design" (Hierarchy section) lets another design, laid out by any backend, stand in for it as an abstract block.
              </Notice>
            )}
            {detail?.text != null
              ? <pre className={css["preview"]} aria-label="netlist preview">{detail.text}</pre>
              : detail?.message ? <div className={ui["muted"]}>{detail.message}</div> : <div className={ui["muted"]}>Loading the preview.</div>}
            {replacing && !applied && <Notice tone="warn">This replaces the design's current netlist. The stages after the netlist go stale.</Notice>}
            <label className={css["fileRow"]}>
              <span>Netlist file name</span>
              <input aria-label="netlist file name" value={fileName} spellCheck={false} placeholder={`${info.id}.sp`}
                onChange={(e) => setFileName(e.target.value)} onBlur={() => setFileName(sanitizeNetlistFile(fileName))} />
              <small className={ui["muted"]}>Empty means {info.id}.sp. A file the design already has is never overwritten.</small>
            </label>
            <div className={css["row"]}>
              <button type="button" className="primary" disabled={busy || Boolean(warn) || detail?.text == null} onClick={() => void apply()}>
                {replacing ? "Replace the netlist with this template" : "Use this template"}
              </button>
              {applied && <span className={ui["muted"]} role="status">The netlist now comes from {applied}.</span>}
            </div>
          </div>
        )}
        <ErrorBox error={err} />
      </div>
    </Section>
  );
}

type HierarchyProps = {
  design: Design;
  /** The netlist's subcircuits (cells that can be a top). */
  subckts: string[];
  /** Called after a design was created and the abstract block added. */
  onChanged: () => void;
};

/**
 * Hierarchy demo support: make a subcircuit of the netlist a design of its own (`POST /designs/{name}/subckts/split`), which
 * the top uses as an abstract block (`AbstractBlock.from_design`, the "Abstract blocks" panel of the Cell stage).
 */
export function SubcircuitSplit({ design, subckts, onChanged }: HierarchyProps) {
  const subs = splittableSubckts(subckts, design.top);
  const [names, setNames] = useDraftState<Record<string, string>>(`${design.name}/subckt-split/names`, {});
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [made, setMade] = useState<string | null>(null);
  const existing = designAbstracts(design);
  if (subs.length === 0 && existing.length === 0) return null;

  const split = async (sub: string) => {
    setBusy(sub); setErr(null); setMade(null);
    try {
      const name = (names[sub] ?? "").trim() || splitDesignName(design.name, sub);
      const r = await api.splitSubckt(design.name, sub, name);
      setMade(r.sub.name);
      onChanged();
    } catch (e) { setErr(e); } finally { setBusy(null); }
  };

  return (
    <Section title="Hierarchy" testId="subckt-split">
      <div className={css["panel"]}>
        <small className={`${ui["muted"]} ${css["note"]}`}>
          A subcircuit can be supplied by another design as an abstract block: it gets a design of its own (same PDK), which you lay out
          with any backend (a generator template such as BAG's inv_analog works through From template). This design then places and
          routes that layout as one fixed cell. Backends without abstract support ignore the blocks and say so in their result.
        </small>
        {subs.map((s) => (
          <div key={s} className={css["splitRow"]}>
            <input aria-label={`design name for ${s}`} value={names[s] ?? ""} placeholder={splitDesignName(design.name, s)}
              onChange={(e) => setNames({ ...names, [s]: e.target.value })} />
            <button type="button" disabled={busy !== null} onClick={() => void split(s)}>Make the {s} subcircuit a separate design</button>
          </div>
        ))}
        {made && (
          <Notice tone="ok" role="status">
            Created design <a href={designHref(made)}>{made}</a> and added it to this design's abstract blocks (Cell creation stage).
          </Notice>
        )}
        {existing.length > 0 && (
          <div className={css["note"]}>
            Abstract blocks from designs: {existing.map((b, i) => (
              <span key={b.cell}>{i > 0 && ", "}<span className={css["mono"]}>{b.cell}</span> from <a href={designHref(b.from)}>{b.from}</a></span>
            ))}
          </div>
        )}
        <ErrorBox error={err} />
      </div>
    </Section>
  );
}
