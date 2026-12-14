import { useMemo, useState } from "react";
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp } from "lucide-react";
import type { MarkerSet } from "../lib/layoutView";
import { filterRules, flatViolations, ruleTitle, stepViolation, totals, violationPosition, violationSize, type DrcRef } from "../lib/drcRules";
import { Section, ui } from "./ui";
import css from "./DrcResults.module.css";

const LIST_MAX = 200;

/**
 * The DRC violations of the shown run, by rule: name, what the rule says (the deck's description), its limit, the count.
 * A rule opens into its violations; picking one (or next / previous) selects it for the layout viewer, which zooms to it.
 */
export function DrcResults({ markers, note, selected, onSelect }: {
  markers: MarkerSet | null;
  /** Why there are no markers (shown instead of the list). */
  note?: string | null;
  selected: DrcRef | null;
  onSelect: (ref: DrcRef) => void;
}) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const rules = useMemo(() => (markers ? filterRules(markers, query) : []), [markers, query]);
  const flat = useMemo(() => flatViolations(rules), [rules]);
  if (!markers) {
    return note ? <Section title="DRC violations" testId="drc-results"><div className={ui["muted"]}>No violation list: {note}</div></Section> : null;
  }
  const t = totals(markers);
  const toggle = (name: string) => setOpen((o) => { const n = new Set(o); if (n.has(name)) n.delete(name); else n.add(name); return n; });
  const go = (step: 1 | -1) => {
    const next = stepViolation(flat, selected, step);
    if (!next) return;
    setOpen((o) => new Set(o).add(next.category));
    onSelect(next);
  };
  const pos = violationPosition(flat, selected);
  return (
    <Section title="DRC violations" testId="drc-results"
      aside={<span>{t.violations} violation{t.violations === 1 ? "" : "s"} in {t.rules} rule{t.rules === 1 ? "" : "s"}{markers.truncated ? " (list truncated)" : ""}</span>}>
      {markers.categories.length === 0 ? <div className={ui["muted"]}>No violations.</div> : (
        <>
          <div className={css["bar"]}>
            <input type="search" className={css["filter"]} placeholder="Filter rules" aria-label="filter rules" value={query} onChange={(e) => setQuery(e.target.value)} />
            <button type="button" className="small" aria-label="previous violation" title="Previous violation" disabled={flat.length === 0} onClick={() => go(-1)}><ChevronLeft size={14} /></button>
            <span className={css["pos"]} data-testid="drc-pos">{pos || "-"} / {flat.length}</span>
            <button type="button" className="small" aria-label="next violation" title="Next violation" disabled={flat.length === 0} onClick={() => go(1)}><ChevronRight size={14} /></button>
          </div>
          {rules.length === 0 && <div className={ui["muted"]}>No rule matches "{query}".</div>}
          <ul className={css["rules"]} aria-label="DRC rules">
            {rules.map((c) => {
              const isOpen = open.has(c.name) || query.trim() !== "" && rules.length <= 3;
              const text = ruleTitle(c);
              return (
                <li key={c.name} className={css["rule"]} data-testid={`rule-${c.name}`}>
                  <button type="button" className={css["ruleHead"]} aria-expanded={isOpen} onClick={() => toggle(c.name)}>
                    {isOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                    <span className={css["ruleName"]}>{c.name}</span>
                    <span className={css["count"]} title={`${c.count} violation${c.count === 1 ? "" : "s"}`}>{c.count}</span>
                    {c.limit && <span className={css["limit"]} title="The rule's limit">{c.limit}</span>}
                  </button>
                  {text && <div className={css["ruleText"]} title={c.description}>{text}</div>}
                  {isOpen && (
                    <div className={css["items"]}>
                      {c.items.slice(0, LIST_MAX).map((it, i) => {
                        const on = selected?.category === c.name && selected.index === i;
                        return (
                          <button key={i} type="button" className={`${css["item"]} ${on ? css["on"] : ""}`} aria-pressed={on} onClick={() => onSelect({ category: c.name, index: i })}>
                            <span>#{i + 1}</span>
                            <span className={ui["mono"]}>({Math.round(it.bbox[0] * 1000) / 1000}, {Math.round(it.bbox[1] * 1000) / 1000})</span>
                            <span className={css["size"]}>{violationSize(it.bbox)}</span>
                          </button>
                        );
                      })}
                      {c.items.length > LIST_MAX && <span className={ui["muted"]}>+{c.items.length - LIST_MAX} more not listed</span>}
                      {c.items.length < c.count && c.items.length <= LIST_MAX && <span className={ui["muted"]}>{c.count - c.items.length} more in the report, not drawn</span>}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </Section>
  );
}
