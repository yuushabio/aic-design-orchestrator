import { useEffect, useState } from "react";
import { backendTitle } from "../lib/backendTitle";
import { fetchAlgorithms, type AlgorithmInfo, type AlgorithmKind } from "../api/algorithms";
import {
  chooseAlgorithm, chooseCell, groupAlgorithms, originNoun, currentOptions, fixedOptions, groupOptions, mergeGroup, optionKeys, optionLabel, pickProperties, prefixedOptions, selectedAlgorithm, selectedCell, setAlgorithmOptions, setCount,
} from "../lib/algorithms";
import { splitKinds } from "../lib/constraints";
import { FILTER_MIN, filterKeys, isChanged } from "../lib/schemaGroups";
import { ConstraintsSection, OptionSection } from "./ConstraintsSection";
import { SchemaForm } from "./SchemaForm";
import { ClampedText, Disclosure, Field, ui } from "./ui";
import css from "./PluginPicker.module.css";

export type AlgorithmsState = { algorithms: AlgorithmInfo[]; loading: boolean; error: unknown; backend: string };

/** Algorithms of a backend. An empty list (or a 404) means "no algorithm picker": the caller falls back to plugins. */
export function useAlgorithms(backend: string | null, kind: AlgorithmKind | null, pdk?: string): AlgorithmsState {
  const [state, setState] = useState<AlgorithmsState>({ algorithms: [], loading: false, error: null, backend: "" });
  useEffect(() => {
    if (!backend || !kind) { setState({ algorithms: [], loading: false, error: null, backend: "" }); return; }
    let alive = true;
    setState((s) => ({ algorithms: s.backend === backend ? s.algorithms : [], loading: true, error: null, backend }));
    Promise.resolve()
      .then(() => (pdk ? fetchAlgorithms(backend, kind, pdk) : fetchAlgorithms(backend, kind)))
      .then(
        (a) => alive && setState({ algorithms: a, loading: false, error: null, backend }),
        (e) => alive && setState({ algorithms: [], loading: false, error: e, backend }),
      );
    return () => { alive = false; };
  }, [backend, kind, pdk]);
  return state;
}

type Props = {
  field: AlgorithmKind;
  backend: string;
  algorithms: AlgorithmInfo[];
  params: Record<string, unknown>;
  onChange: (params: Record<string, unknown>) => void;
  /** Leave out the select (the choice is made elsewhere, e.g. a mode select); the options stay. */
  hideSelect?: boolean;
  /** Only the select (`select`) or only the chosen algorithm's options (`options`): a page that shows them in two places. */
  part?: "select" | "options";
};

/**
 * Select one of a backend's placers/routers/cell generators and edit what it declares (its options schema: options,
 * grouped when there are many, and any widget field it asks for). Nothing here knows a backend.
 */
export function AlgorithmPicker({ field, backend, algorithms, params, onChange, hideSelect: noSelect, part }: Props) {
  const hideSelect = noSelect || part === "options";
  const showOptions = part !== "select";
  const isCell = field === "cell";
  const wanted = !isCell && typeof params[field] === "string" ? (params[field] as string) : "";
  const known = !wanted || algorithms.some((a) => a.name === wanted);
  // a placer chosen for another backend is dropped
  useEffect(() => { if (!known && part !== "options") onChange(chooseAlgorithm(params, field, "")); }, [known]); // eslint-disable-line react-hooks/exhaustive-deps
  const alg = isCell ? selectedCell(algorithms, params) : selectedAlgorithm(algorithms, known ? wanted : "");
  const title = field === "placer" ? "Placer" : field === "router" ? "Router" : "Cell generator";
  const prefixed = prefixedOptions(algorithms);
  const fixed = fixedOptions(alg);
  const all = currentOptions(params, field, prefixed);
  const options = isCell ? Object.fromEntries(Object.entries(all).filter(([k]) => !(k in fixed))) : all;
  const edit = (o: Record<string, unknown>) => onChange(setAlgorithmOptions(params, isCell ? { ...fixed, ...o } : o, field, prefixed));
  // the constraints (x-kind) are their own section; the rest are the options
  const kinds = splitKinds(alg?.options_schema);
  const optSchema = alg ? pickProperties(alg.options_schema, kinds.options) : undefined;
  const keys = optionKeys(optSchema);
  const groups = optSchema ? groupOptions(optSchema) : null;
  const unavailable = algorithms.filter((a) => !a.available);
  const [query, setQuery] = useState("");
  const filterable = keys.length > FILTER_MIN;
  const q = filterable ? query : "";
  const filtering = q.trim() !== "";
  const props = (alg?.options_schema.properties ?? {}) as Record<string, Record<string, unknown>>;
  const changed = keys.filter((k) => isChanged(options[k], props[k] ?? {})).length;
  const allKeys = optionKeys(alg?.options_schema);

  return (
    <div className={css["picker"]} data-testid={part === "options" ? `options-${field}` : `algorithm-${field}`}>
      {!hideSelect && <Field label={title} htmlFor={`alg-${field}`} title={`${algorithms.length} ${field}(s) of ${backend}`}
        help={alg?.description ? <ClampedText text={alg.description} testId="algorithm-description" /> : <span className={ui["faint"]}>{algorithms.length} {field}(s) of {backend}</span>}>
        <select id={`alg-${field}`} value={alg?.name ?? ""} aria-label={field} onChange={(e) => onChange(isCell ? chooseCell(params, algorithms.find((a) => a.name === e.target.value)) : chooseAlgorithm(params, field, e.target.value))}>
          {(isCell ? [{ group: "", items: algorithms }] : groupAlgorithms(algorithms)).map((g) => {
            const opts = g.items.map((a) => (
              <option key={a.name} value={a.name} disabled={!a.available} title={a.available ? a.description : a.reason ?? "unavailable"}>
                {optionLabel(a)}
              </option>
            ));
            return g.group ? <optgroup key={g.group} label={g.group}>{opts}</optgroup> : opts;
          })}
        </select>
      </Field>}
      {!isCell && !hideSelect && alg && (
        <div className={`${ui["faint"]} ${css["indent"]}`} data-testid="engine-line">
          {backendTitle(backend)} + {alg.name} {field}{alg.group ? ` (${originNoun(alg.group)})` : ""}
        </div>
      )}
      {part !== "options" && unavailable.length > 0 && (
        <div className={css["indent"]}>
          <Disclosure summary={`Unavailable ${field}s `} count={`(${unavailable.length})`}>
            <ul className={css["reasons"]} aria-label={`unavailable ${field}s`}>
              {unavailable.map((a) => <li key={a.name} title={a.reason ?? undefined}><b>{a.label || a.name}</b>: {a.reason ?? "unavailable"}</li>)}
            </ul>
          </Disclosure>
        </div>
      )}
      {showOptions && alg && allKeys.length === 0 && <div className={`${ui["empty"]} ${css["indent"]}`} data-testid="algorithm-no-options">{alg.label || alg.name} has no options.</div>}
      {showOptions && alg && keys.length > 0 && (
        <div className={css["options"]} aria-label={`${alg.name} options`}>
          <div className={css["optionsHead"]}>{alg.label || alg.name} options</div>
          {(filterable || changed > 0) && (
            <div className={css["optionsBar"]}>
              {filterable && (
                <input type="search" placeholder={`Filter ${keys.length} options`} aria-label="filter options" value={query} onChange={(e) => setQuery(e.target.value)} />
              )}
              {changed > 0 && <button type="button" className="small" onClick={() => edit({})} title="Back to the defaults" data-testid="reset-all">Reset {changed} changed</button>}
            </div>
          )}
          {groups ? (
            groups.map((g) => {
              const shown = filtering ? filterKeys(optSchema, g.keys, q) : g.keys;
              if (shown.length === 0) return null;
              return (
                <OptionSection key={`${alg.name}/${g.id}/${filtering ? "f" : ""}`} id={g.id} title={g.title} count={setCount(options, g.keys)} total={g.keys.length} open={g.open || filtering}>
                  <SchemaForm
                    compact
                    schema={pickProperties(optSchema!, shown)}
                    value={Object.fromEntries(shown.filter((k) => options[k] !== undefined).map((k) => [k, options[k]]))}
                    onChange={(part) => edit(mergeGroup(options, shown, part))}
                  />
                </OptionSection>
              );
            })
          ) : (
            <SchemaForm key={alg.name} schema={optSchema!} value={options} onChange={(o) => edit(mergeGroup(options, keys, o))} advanced />
          )}
          {filtering && groups && groups.every((g) => filterKeys(optSchema, g.keys, q).length === 0) && <div className={ui["muted"]}>No option matches "{query}".</div>}
        </div>
      )}
      {showOptions && alg && kinds.constraints.length > 0 && (
        <div className={css["options"]} aria-label={`${alg.name} constraints`}>
          <ConstraintsSection key={alg.name} id={field} schema={alg.options_schema} keys={kinds.constraints} value={options} onChange={edit} />
        </div>
      )}
    </div>
  );
}
