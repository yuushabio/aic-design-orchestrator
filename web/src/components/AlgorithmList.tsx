import { useEffect, useState } from "react";
import { api } from "../store/settings";
import type { AlgorithmEntry, AlgorithmProvider } from "../api/algorithms";
import { entryOfProvider, groupEntries, pickable, providerEntries, providerLabel, providerPickable, routerLabel, runsIn } from "../lib/algorithmList";
import { ClampedText, Disclosure, Field, Notice, ui } from "./ui";
import css from "./PluginPicker.module.css";

export type EntriesState = { providers: AlgorithmProvider[]; entries: AlgorithmEntry[]; loading: boolean; error: unknown; key: string };

/**
 * The providers and routers / placers of a stage (GET .../stages/{stage}/algorithms). `key` says what the list is for,
 * so a list of another placement source or process is never shown for this one. Off (`stage` null): empty, not loading.
 */
export function useStageAlgorithms(design: string, stage: string | null, action: string, q: { placement_from?: string; pdk?: string }, version: string | undefined): EntriesState {
  const key = stage ? JSON.stringify([design, stage, action, q.placement_from ?? "", q.pdk ?? "", version ?? ""]) : "";
  const [state, setState] = useState<EntriesState>({ providers: [], entries: [], loading: Boolean(stage), error: null, key: "" });
  useEffect(() => {
    if (!stage) { setState({ providers: [], entries: [], loading: false, error: null, key: "" }); return; }
    let alive = true;
    setState((s) => ({ providers: s.key === key ? s.providers : [], entries: s.key === key ? s.entries : [], loading: true, error: null, key }));
    Promise.resolve()
      .then(() => api.stageAlgorithms(design, stage, { action, ...(q.placement_from ? { placement_from: q.placement_from } : {}), ...(q.pdk ? { pdk: q.pdk } : {}) }))
      .then(
        (r) => alive && setState({ providers: r.providers, entries: r.entries, loading: false, error: null, key }),
        (error) => alive && setState({ providers: [], entries: [], loading: false, error, key }),
      );
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state;
}

type Props = {
  field: "placer" | "router";
  providers: AlgorithmProvider[];
  entries: AlgorithmEntry[];
  /** The entry the request means (the picked one, the old params' one, or the default); undefined: none matches. */
  selected: AlgorithmEntry | undefined;
  /** The router / placer name the stored params ask for, when no entry matches it. */
  requested?: string;
  onPick: (e: AlgorithmEntry) => void;
};

/**
 * Two selects: Backend (who offers routers: aicdo, ANALACE Kernel, MAGICAL, user plugins...) and Router (the
 * routers of that backend). A plugin router says where it runs ("runs in: ..."); the options form of the picked
 * router comes from its own schema (AlgorithmPicker, no select).
 */
export function AlgorithmList({ field, providers, entries, selected, requested, onPick }: Props) {
  const title = field === "placer" ? "Placer" : "Router";
  const provider = selected?.provider ?? "";
  const mine = providerEntries(entries, provider);
  const blocked = entries.filter((e) => !pickable(e));
  const runs = selected ? runsIn(selected) : null;
  const pickProvider = (id: string) => { const e = entryOfProvider(entries, id); if (e) onPick(e); };
  const current = providers.find((p) => p.id === provider);
  return (
    <div className={css["picker"]} data-testid={`algorithm-list-${field}`}>
      <Field label="Backend" htmlFor={`provider-${field}`} title={`${providers.length} backend(s) with ${field}s`}
        help={current && (!current.available || !current.compatible) ? (current.available ? current.compat_reason : current.reason) : <span className={ui["faint"]}>{providers.length} with {field}s</span>}>
        <select id={`provider-${field}`} value={provider} aria-label="backend" onChange={(ev) => pickProvider(ev.target.value)}>
          {!selected && <option value="" disabled>{requested ? `${requested} (not offered)` : "Pick a backend"}</option>}
          {providers.map((p) => (
            <option key={p.id} value={p.id} disabled={!providerPickable(p) && p.id !== provider}
              title={!p.available ? p.reason || "unavailable" : !p.compatible ? p.compat_reason || "cannot take this layout" : `${p.count} ${field}(s)`}>
              {providerLabel(p)}
            </option>
          ))}
        </select>
      </Field>
      <Field label={title} htmlFor={`entry-${field}`} title={`${mine.length} ${field}(s)`}
        help={selected?.description ? <ClampedText text={selected.description} testId="algorithm-description" /> : <span className={ui["faint"]}>{mine.length} {field}(s)</span>}>
        <select id={`entry-${field}`} value={selected?.id ?? ""} aria-label={field} disabled={!selected}
          onChange={(ev) => { const e = entries.find((x) => x.id === ev.target.value); if (e) onPick(e); }}>
          {!selected && <option value="">{requested ? `${requested} (not offered)` : "Pick a backend first"}</option>}
          {groupEntries(mine).map((g) => (
            <optgroup key={g.group} label={g.group}>
              {g.items.map((e) => (
                <option key={e.id} value={e.id} disabled={!pickable(e) && e.id !== selected?.id}
                  title={!e.available ? e.reason || "unavailable" : !e.compatible ? e.compat_reason || "cannot take this layout" : e.description}>
                  {routerLabel(e)}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
      </Field>
      {!selected && requested && (
        <Notice tone="warn" testId="algorithm-unknown">
          The {field} "{requested}" of the stored parameters is not in the list (plugin removed, or a different backend): pick a backend and a {field}.
        </Notice>
      )}
      {runs && <div className={`${ui["faint"]} ${css["indent"]}`} data-testid="runs-in">{runs}</div>}
      {selected?.compat_reason && selected.compatible && selected.compat_reason !== "available" && (
        <div className={`${ui["faint"]} ${css["indent"]}`} data-testid="entry-compat">{selected.compat_reason}</div>
      )}
      {selected && !selected.compatible && selected.available && (
        <Notice tone="warn" testId="entry-incompatible">{selected.title} cannot take this layout: {selected.compat_reason}</Notice>
      )}
      {blocked.length > 0 && (
        <div className={css["indent"]}>
          <Disclosure summary={`Unavailable ${field}s `} count={`(${blocked.length})`}>
            <ul className={css["reasons"]} aria-label={`unavailable ${field}s`}>
              {blocked.map((e) => <li key={e.id} title={e.id}><b>{e.title}</b>: {e.available ? `cannot take this layout: ${e.compat_reason}` : e.reason || "unavailable"}</li>)}
            </ul>
          </Disclosure>
        </div>
      )}
    </div>
  );
}
