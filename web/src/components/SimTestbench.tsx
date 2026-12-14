import { useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { fetchSimPorts, generateTestbench, guessRoles, type TbKind, type TbWiring, type Testbenches } from "../api/sim";
import { applyGenerated, type SimForm } from "../lib/sim";
import type { SimSource } from "../lib/simSource";
import { targetError } from "../lib/simTargets";
import { loadTestbenchKinds, peekTestbenchKinds } from "../lib/tbKinds";
import { genKey, getGenerated, getPorts, portsKey, putGenerated, putPorts } from "../lib/tbCache";
import {
  activeParams, activeSlots, applySuggestion, biasMode, biasRole, changeKind, extraError, isActive, isSwitch, neededParams, needsBias, paramValues, roleChoice, roleChoices,
  roleLabel, roleOfChoice, setParam, suggestedTestbench, tbBody, tbError, usableRoles, withPorts, type ExtraRow,
} from "../lib/testbench";
import { describeError } from "../lib/consoleLog";
import { TbClassPicker } from "./TbClassPicker";
import { ExtraPorts, NET_LAYOUT_WHY } from "./ExtraPorts";
import css from "./SimSetup.module.css";

export { resetTestbenchKinds } from "../lib/tbKinds";

export const SimBlock = ({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) => (
  <section className={css["block"]} aria-label={title.toLowerCase()}>
    <div className={css["blockTitle"]}>{title}{note && <small>{note}</small>}</div>
    {children}
  </section>
);

/**
 * Testbench setup, laid out like the AICL Studio's Simulate page: pick a class of circuit (grouped, each with what it reports),
 * give every port of the circuit a role (bias ports a V / I mode and a value), fill the short list of the class's own
 * parameters (defaults as placeholders), optionally set targets for the metrics. The server generates the sources, analyses
 * and measures from it; they stay editable under "Show generated testbench" (SimEditor).
 */
export function SimTestbench({ design, source, form, onChange, suggested, onProblem, onWiring, version }: {
  design: string;
  /** Changes when the design (its netlist) changes: the ports are read again. */
  version?: string | undefined;
  source: SimSource;
  form: SimForm;
  onChange: Dispatch<SetStateAction<SimForm>>;
  /** Metadata of the template or design that suggests a testbench (`testbench`, `port_roles`, `testbench_params`). */
  suggested?: unknown;
  /** Why the testbench cannot be used yet (a required role, a bias value), or null; the run is blocked meanwhile. */
  onProblem?: (why: string | null) => void;
  /** The wiring of the generated bench (and the top subcircuit), for the expert view. */
  onWiring?: (wiring: TbWiring | null, top: string | null) => void;
}) {
  const tb = form.tb;
  const file = source.kind === "file" ? source : null;
  const path = file?.path ?? "";
  const fileTop = file?.top ?? "";
  const pKey = portsKey(design, version, path.trim(), fileTop.trim());
  const seenPorts = getPorts(pKey);
  const [meta, setMeta] = useState<Testbenches | null>(() => peekTestbenchKinds());
  const [ports, setPorts] = useState<string[]>(seenPorts?.ports ?? []);
  const [nets, setNets] = useState<string[]>(seenPorts?.nets ?? []);
  const [top, setTop] = useState<string | null>(seenPorts?.top ?? null);
  // a setup that mounts again (the flow rail, a tab) starts from what was generated for the same design and form state
  const layoutSource = source.kind === "layout";
  const usableNets = layoutSource ? [] : nets;
  const body = useMemo(() => tbBody(tb, usableNets), [tb, usableNets]);
  const bodyKey = useMemo(() => genKey(design, body), [design, body]);
  const [warnings, setWarnings] = useState<string[]>(() => getGenerated(bodyKey)?.warnings ?? []);
  const [loadErr, setLoadErr] = useState("");
  const [genErr, setGenErr] = useState("");
  const kind: TbKind | null = meta?.kinds.find((k) => k.id === tb.kind) ?? null;
  const metaRef = useRef(meta);
  metaRef.current = meta;

  useEffect(() => {
    let alive = true;
    loadTestbenchKinds().then((m) => alive && setMeta(m), (e: unknown) => alive && setLoadErr(describeError(e)));
    return () => { alive = false; };
  }, []);

  // the ports of the netlist that is simulated (a layout is simulated through the design's netlist ports)
  useEffect(() => {
    let alive = true;
    const adopt = (p: { ports: string[]; nets: string[]; top: string | null; guessed: Record<string, string> }) => {
      setPorts(p.ports); setNets(p.nets); setTop(p.top); setLoadErr("");
      onChange((f) => ({ ...f, tb: withPorts(f.tb, p.ports, p.guessed, metaRef.current?.kinds.find((k) => k.id === f.tb.kind) ?? null) }));
    };
    const known = getPorts(pKey);
    if (known) { adopt(known); return () => { alive = false; }; }
    const timer = setTimeout(() => {
      if (source.kind === "file" && !path.trim()) { setPorts([]); setNets([]); setTop(null); return; }
      fetchSimPorts(design, source.kind === "file" ? path.trim() : undefined, source.kind === "file" ? fileTop.trim() : undefined).then(async (p) => {
        if (!alive) return;
        const guessed = p.ports.length ? await guessRoles(p.ports) : {};
        if (!alive) return;
        const entry = { ports: p.ports, nets: p.nets ?? [], top: p.top, guessed };
        putPorts(pKey, entry);
        adopt(entry);
      }, (e: unknown) => { if (alive) { setPorts([]); setNets([]); setTop(null); setLoadErr(describeError(e)); } });
    }, source.kind === "file" ? 400 : 0);
    return () => { alive = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pKey]);

  // a testbench the template or design suggests is preselected once, while nothing was chosen
  const hint = useMemo(() => suggestedTestbench(suggested), [suggested]);
  useEffect(() => {
    if (!hint || !meta || tb.kind !== "" || ports.length === 0 || Object.keys(tb.roles).length === 0) return;
    onChange((f) => (f.tb.kind === "" ? { ...f, tb: applySuggestion(f.tb, hint, meta.kinds) } : f));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hint, meta, ports.length, Object.keys(tb.roles).length]);

  const needed = useMemo(() => neededParams(kind, tb), [kind, tb]);
  const badTargets = Object.entries(tb.targets ?? {}).filter(([, spec]) => targetError(spec));
  const extra = tb.extra ?? [];
  const extraProblem = useMemo(() => {
    if (!kind) return null;
    const own = extraError(extra);
    if (own) return own;
    if (layoutSource && ports.length > 0) {
      const used = extra.flatMap((x) => [x.node, x.ref]).find((n) => n && nets.includes(n));
      if (used) return `Extra port on internal net ${used}: ${NET_LAYOUT_WHY.toLowerCase()}; pick a port or simulate the netlist.`;
    }
    return null;
  }, [kind, extra, layoutSource, ports.length, nets]);
  const problem = useMemo(
    () => tbError(kind, tb) ?? (needed.length ? `Fill in ${needed.map((p) => p.label.toLowerCase()).join(", ")}.` : null)
      ?? extraProblem
      ?? (badTargets.length ? `Target of ${badTargets[0]![0]}: use >=40, <1n, 20..30 or a number.` : null),
    [kind, tb, needed, badTargets, extraProblem],
  );
  useEffect(() => { onProblem?.(problem ?? (genErr || null)); }, [problem, genErr, onProblem]);

  // generate the rows when the setup changes; a request generated before is not asked again (a remount reuses the result)
  useEffect(() => {
    if (!kind || problem) { setWarnings([]); setGenErr(""); onWiring?.(null, top); return; }
    let alive = true;
    // the rows the form holds are those of this request already unless the form changed meanwhile or never had them
    const stillThis = (f: SimForm) => genKey(design, tbBody(f.tb, usableNets)) === bodyKey;
    const cached = getGenerated(bodyKey);
    if (cached) {
      setWarnings(cached.warnings); setGenErr(""); onWiring?.(cached.wiring ?? null, top);
      onChange((f) => (f.tbKey === bodyKey || !stillThis(f) ? f : applyGenerated(f, cached.request, bodyKey)));
      return () => { alive = false; };
    }
    const timer = setTimeout(() => {
      generateTestbench(body).then((r) => {
        if (!alive) return;
        putGenerated(bodyKey, r);
        setWarnings(r.warnings); setGenErr(""); onWiring?.(r.wiring ?? null, top);
        onChange((f) => (stillThis(f) ? applyGenerated(f, r.request, bodyKey) : f));
      }, (e: unknown) => { if (alive) { setGenErr(describeError(e)); setWarnings([]); onWiring?.(null, top); } });
    }, 200);
    return () => { alive = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bodyKey, kind?.id, problem, top]);

  const setExtra = (next: ExtraRow[]) => onChange((f) => ({ ...f, tb: { ...f.tb, extra: next } }));
  const setTb = (patch: Partial<typeof tb>) => onChange((f) => ({ ...f, tb: { ...f.tb, ...patch } }));
  const set = (name: string, value: string) => onChange((f) => ({ ...f, tb: setParam(f.tb, name, value) }));
  const values = paramValues(kind, tb);
  const allowed = meta ? roleChoices(usableRoles(kind, meta.roles, values)) : [];
  const shown = kind ? activeParams(kind, values).filter((p) => !(kind.preset && p.name in kind.preset)) : [];
  const choices = shown.filter((p) => p.choices.length > 0 && !isSwitch(p));
  const extras = shown.filter(isSwitch);
  const numbers = shown.filter((p) => p.choices.length === 0);
  const primary = numbers.filter((p) => !p.advanced);
  const advanced = numbers.filter((p) => p.advanced);
  const metrics = kind ? kind.metrics.filter((m) => isActive(m.when, values)) : [];
  const note = hint && hint.kind === tb.kind ? hint.note : undefined;
  const requiredSlots = kind ? activeSlots(kind, values).filter((s) => s.required) : [];

  const numberInput = (p: TbKind["params"][number]) => {
    const empty = (tb.params[p.name] ?? "") === "";
    const isNeeded = p.default.trim() === "" && empty;
    return (
      <label key={p.name} title={p.help || undefined}>
        <span>{p.label}{p.unit ? ` (${p.unit})` : ""}{isNeeded && <span className={`${css["tag"]} ${css["needed"]}`}>needed</span>}</span>
        <input aria-label={p.label} value={tb.params[p.name] ?? ""} placeholder={p.default || "required"} onChange={(e) => set(p.name, e.target.value)} />
      </label>
    );
  };

  return (
    <div data-testid="sim-testbench">
      <SimBlock title="Testbench" note={kind ? kind.summary : "What kind of circuit is it? The class decides how it is driven, loaded and measured."}>
        <TbClassPicker kinds={meta?.kinds ?? []} value={tb.kind} disabled={!meta} collapsible
          onChange={(id) => onChange((f) => ({ ...f, tb: changeKind(f.tb, meta?.kinds.find((k) => k.id === id) ?? null) }))} />
        {loadErr && <div className={css["problem"]} role="alert">{loadErr}</div>}
        {kind && (choices.length > 0 || extras.length > 0) && (
          <div className={css["variants"]} role="group" aria-label="variant">
            {choices.map((p) => (
              <label key={p.name} title={p.help || undefined}>
                <span>{p.label}</span>
                <select aria-label={p.label} value={values[p.name] ?? p.default} onChange={(e) => set(p.name, e.target.value)}>
                  {p.choices.map((c) => <option key={c} value={c}>{p.choice_labels?.[c] ?? c}</option>)}
                </select>
              </label>
            ))}
            {extras.map((p) => (
              <label key={p.name} className={css["check"]} title={p.help || undefined}>
                <input type="checkbox" aria-label={p.label} checked={values[p.name] === "yes"} onChange={(e) => set(p.name, e.target.checked ? "yes" : "no")} />
                <span>{p.label}</span>
              </label>
            ))}
          </div>
        )}
        {note && <div className={css["hint"]}>{note}</div>}
      </SimBlock>

      {kind && <>
        <SimBlock title="Ports" note={`${top ?? "the top subcircuit"}: every port gets a role, guessed from its name`}>
          <div className={css["need"]} aria-label="required roles">
            {requiredSlots.map((s) => {
              const filled = s.roles.some((r) => Object.values(tb.roles).includes(r));
              return <span key={s.id} className={filled ? css["ok"] : css["missing"]} title={s.help} data-filled={String(filled)}>{filled ? "✓" : "✗"} {s.label} ({s.roles.map((r) => roleLabel(r, values)).join(" or ")})</span>;
            })}
          </div>
          {ports.length === 0 && <div className={css["hint"]}>No ports found: choose the top subcircuit of the netlist.</div>}
          {ports.length > 0 && (
            <table aria-label="port roles" className={css["roles"]}>
              <thead><tr><th>Port</th><th>Role</th><th>Bias value</th></tr></thead>
              <tbody>
                {ports.map((p) => {
                  const role = tb.roles[p] ?? "none";
                  const choice = roleChoice(role);
                  const bias = needsBias(role);
                  const value = tb.bias[p] ?? "";
                  return (
                    <tr key={p}>
                      <td className={css["port"]}>{p}{role === "none" && <span className={css["tag"]}>unassigned</span>}</td>
                      <td>
                        <select aria-label={`role of ${p}`} value={choice} onChange={(e) => setTb({ roles: { ...tb.roles, [p]: roleOfChoice(e.target.value, role) } })}>
                          {allowed.map((r) => <option key={r} value={r}>{roleLabel(r, values)}</option>)}
                          {!allowed.includes(choice) && <option value={choice}>{roleLabel(choice, values)} (not used)</option>}
                        </select>
                      </td>
                      <td>
                        {bias && (
                          <div className={css["biasRow"]}>
                            <select aria-label={`bias mode of ${p}`} value={biasMode(role)} title="Drive the port with a voltage or a current"
                              onChange={(e) => setTb({ roles: { ...tb.roles, [p]: biasRole(e.target.value === "i" ? "i" : "v") } })}>
                              <option value="v">V</option><option value="i">I</option>
                            </select>
                            <input aria-label={`bias value of ${p}`} value={value} placeholder={biasMode(role) === "v" ? "0.5 (V)" : "10u (A)"}
                              onChange={(e) => setTb({ bias: { ...tb.bias, [p]: e.target.value } })} />
                            {value.trim() === "" && <span className={`${css["tag"]} ${css["needed"]}`}>needed</span>}
                          </div>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {problem && problem !== extraProblem && <div className={css["problem"]} role="alert">{problem}</div>}
          {genErr && <div className={css["problem"]} role="alert">{genErr}</div>}
          {warnings.map((w) => <div className={css["hint"]} role="note" key={w}>{w}</div>)}
        </SimBlock>

        <ExtraPorts rows={extra} ports={ports} nets={nets} layout={layoutSource} onChange={setExtra} problem={extraProblem} />

        {primary.length > 0 && (
          <SimBlock title="Bench parameters" note="Empty = the default shown. Values take SPICE suffixes (100f, 10meg).">
            <div className={css["params"]}>{primary.map(numberInput)}</div>
          </SimBlock>
        )}
        {advanced.length > 0 && (
          <details data-testid="tb-advanced">
            <summary>Advanced parameters ({advanced.length})</summary>
            <div className={css["params"]} style={{ marginTop: "var(--sp-2)" }}>{advanced.map(numberInput)}</div>
          </details>
        )}

        {metrics.length > 0 && (
          <SimBlock title="Metrics" note="What the run reports. A target (>=40, <1n, 20..30) marks each result pass or fail.">
            <div className={css["targets"]}>
              {metrics.map((m) => {
                const spec = tb.targets?.[m.name] ?? "";
                return (
                  <label key={m.name} className={css["target"]}>
                    <span>{m.label}{m.unit ? ` (${m.unit})` : ""}</span>
                    <input aria-label={`target of ${m.label}`} value={spec} placeholder="target" aria-invalid={targetError(spec) ? "true" : undefined}
                      onChange={(e) => setTb({ targets: { ...(tb.targets ?? {}), [m.name]: e.target.value } })} />
                  </label>
                );
              })}
            </div>
          </SimBlock>
        )}
      </>}
    </div>
  );
}
