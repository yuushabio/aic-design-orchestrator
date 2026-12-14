import { useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, XCircle } from "lucide-react";
import css from "./ui.module.css";

/*
 * Shared building blocks. Every page is made of: PageHeader, Section (the one card), PropList (key/value),
 * Field (label | control + help), Disclosure (Advanced / groups / raw data), TableWrap, RunBar, Badge/StateChip,
 * Notice/ErrorBox. Styles come only from tokens (styles/tokens.css) via ui.module.css.
 */

export type Tone = "neutral" | "info" | "ok" | "warn" | "err";

/** Job / stage state as a colored badge (queued, running, succeeded, failed, cancelled, idle, done, stale). */
export function StateChip({ state, label }: { state: string; label?: string }) {
  return <span className={`${css["chip"]} ${css[state] ?? ""}`} data-state={state}>{label ?? state}</span>;
}

export function Badge({ tone = "neutral", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return <span className={`${css["badge"]} ${css[tone] ?? ""}`} title={title}>{children}</span>;
}

export function Bar({ fraction }: { fraction: number }) {
  const pct = Math.round(Math.min(1, Math.max(0, fraction)) * 100);
  return (
    <div className={css["bar"]} role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
      <div className={css["barFill"]} style={{ width: `${pct}%` }} />
    </div>
  );
}

/** A plain bordered box (no header). Prefer Section for page blocks. */
export function Card({ children }: { children: ReactNode }) {
  return <div className={css["card"]}>{children}</div>;
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  return <div className={css["error"]} role="alert">{error instanceof Error ? error.message : String(error)}</div>;
}

const NOTICE_ICON = { info: Info, ok: CheckCircle2, warn: AlertTriangle, err: XCircle } as const;

/** One-line message box with a tone (missing inputs, warnings, verdicts). */
export function Notice({ tone = "info", children, role, testId }: { tone?: Exclude<Tone, "neutral">; children: ReactNode; role?: string; testId?: string }) {
  const Icon = NOTICE_ICON[tone];
  return <div className={`${css["notice"]} ${css[tone]}`} role={role} data-testid={testId}><Icon size={15} /><div>{children}</div></div>;
}

/** Page title row: optional stage number, title, status badge, meta line, right-side actions, and tabs under it. */
export function PageHeader({ num, title, status, meta, actions, tabs }: {
  num?: number; title: ReactNode; status?: ReactNode; meta?: ReactNode; actions?: ReactNode; tabs?: ReactNode;
}) {
  return (
    <header className={css["pageHead"]}>
      <div className={css["pageTitleRow"]}>
        <h2 className={css["pageTitle"]}>{num ? <span className={css["pageNum"]}>{num}</span> : null}{title}</h2>
        {status}
        {actions && <div className={css["pageActions"]}>{actions}</div>}
      </div>
      {meta && <div className={css["pageMeta"]}>{meta}</div>}
      {tabs}
    </header>
  );
}

/** The one card used for every block: uppercase title, optional right-side aside, padded body. */
export function Section({ title, aside, children, id, label, testId }: {
  title: ReactNode; aside?: ReactNode; children: ReactNode; id?: string; label?: string; testId?: string;
}) {
  return (
    <section className={css["section"]} id={id} aria-label={label ?? (typeof title === "string" ? title : undefined)} data-testid={testId}>
      <div className={css["sectionHead"]}>
        <h3 className={css["sectionTitle"]}>{title}</h3>
        {aside && <div className={css["sectionAside"]}>{aside}</div>}
      </div>
      <div className={css["sectionBody"]}>{children}</div>
    </section>
  );
}

/** Sub-heading inside a section body. */
export function SubHead({ children }: { children: ReactNode }) {
  return <h4 className={css["subhead"]}>{children}</h4>;
}

export type PropRow = { label: ReactNode; value: ReactNode; testId?: string; key?: string };

/** Key / value list: same label column as Field, so inputs and parameters line up. */
export function PropList({ rows, label }: { rows: (PropRow | null | false | undefined)[]; label?: string }) {
  const shown = rows.filter((r): r is PropRow => Boolean(r));
  return (
    <dl className={css["props"]} aria-label={label}>
      {shown.map((r, i) => (
        <div key={r.key ?? (typeof r.label === "string" ? r.label : i)} className={css["propRow"]}>
          <dt>{r.label}</dt>
          <dd data-testid={r.testId}>{r.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Help texts longer than this are shown as one line with a "more" toggle for the rest. */
export const HELP_CLAMP = 90;

/**
 * The help line under a control: the text (a long one collapsed to one line, with a toggle for the rest), the
 * default as a muted chip. Nothing is rendered when there is neither.
 */
export function HelpLine({ help, def }: { help?: ReactNode; def?: ReactNode }) {
  if (!help && def === undefined) return null;
  return (
    <div className={css["help"]}>
      {typeof help === "string" ? <ClampedText text={help} /> : help}
      {def !== undefined && <span className={css["def"]} title="the value used when the field is left empty">default: {def}</span>}
    </div>
  );
}

/** A help text: one line with an ellipsis and a "more" toggle when it is long, the whole text otherwise. */
export function ClampedText({ text, testId }: { text: string; testId?: string }) {
  const [open, setOpen] = useState(false);
  const long = text.length > HELP_CLAMP;
  return (
    <>
      <span className={`${css["helpText"]} ${long && !open ? css["helpClamp"] : ""}`} title={long && !open ? text : undefined} data-testid={testId}>{text}</span>
      {long && (
        <button type="button" className={css["helpMore"]} aria-expanded={open} aria-label={open ? "less help" : "more help"} onClick={() => setOpen(!open)}>
          {open ? "less" : "more"}
        </button>
      )}
    </>
  );
}

/**
 * One parameter row: label column, then the control, then help / default / error lines.
 * Required fields get a red asterisk; optional ones show nothing extra (the "(optional)" placeholder says it).
 */
export function Field({ label, htmlFor, required, help, def, error, title, inline, testId, children }: {
  label: ReactNode; htmlFor?: string; required?: boolean; help?: ReactNode; def?: ReactNode; error?: ReactNode;
  title?: string; inline?: boolean; testId?: string; children: ReactNode;
}) {
  return (
    <div className={css["field"]} data-testid={testId}>
      <label className={css["fieldLabel"]} htmlFor={htmlFor} title={title}>
        {label}{required && <span className={css["req"]} aria-hidden>*</span>}
      </label>
      <div className={css["fieldControl"]}>
        {inline ? <div className={css["fieldInline"]}>{children}</div> : children}
        <HelpLine help={help} def={def} />
        {error && <div className={css["fieldErr"]}>{error}</div>}
      </div>
    </div>
  );
}

/** A boolean parameter: the checkbox sits right next to its label on one row; help, default and error under it. */
export function CheckField({ id, label, checked, onChange, help, def, error, title, testId, disabled }: {
  id: string; label: ReactNode; checked: boolean; onChange: (checked: boolean) => void; help?: ReactNode; def?: ReactNode;
  error?: ReactNode; title?: string; testId?: string; disabled?: boolean;
}) {
  return (
    <div className={`${css["field"]} ${css["fieldCheck"]}`} data-testid={testId}>
      <label className={css["check"]} htmlFor={id} title={title}>
        <input id={id} type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
        <span>{label}</span>
      </label>
      <div className={css["fieldControl"]}>
        <HelpLine help={help} def={def} />
        {error && <div className={css["fieldErr"]}>{error}</div>}
      </div>
    </div>
  );
}

/** A titled subsection of a form (Backend, Generator, Parameters, ...): small caption, then its rows, same spacing everywhere. */
export function FormGroup({ title, aside, children, testId }: { title: ReactNode; aside?: ReactNode; children: ReactNode; testId?: string }) {
  return (
    <section className={css["group"]} data-testid={testId} aria-label={typeof title === "string" ? title : undefined}>
      <h4 className={css["groupTitle"]}>{title}{aside && <span className={css["groupAside"]}>{aside}</span>}</h4>
      <div className={css["groupBody"]}>{children}</div>
    </section>
  );
}

/** Stack of Fields with the standard spacing. */
export function Fields({ children, label }: { children: ReactNode; label?: string }) {
  return <div className={css["fields"]} aria-label={label}>{children}</div>;
}

/** Collapsible block: "Advanced", option groups, raw JSON. Content stays in the DOM when closed. */
export function Disclosure({ summary, count, open, onToggle, children, testId }: {
  summary: ReactNode; count?: ReactNode; open?: boolean; onToggle?: (open: boolean) => void; children: ReactNode; testId?: string;
}) {
  return (
    <details className={css["disclosure"]} open={open} data-testid={testId}
      onToggle={onToggle ? (e) => onToggle((e.currentTarget as HTMLDetailsElement).open) : undefined}>
      <summary>{summary}{count !== undefined && <span className={css["muted"]}>{count}</span>}</summary>
      <div className={css["disclosureBody"]}>{children}</div>
    </details>
  );
}

/** A table that scrolls sideways inside its box instead of widening the page. */
export function TableWrap({ children }: { children: ReactNode }) {
  return <div className={css["tableWrap"]}>{children}</div>;
}

/** The run buttons of a page, always in one bar, with an optional hint on the right. */
export function RunBar({ children, hint }: { children: ReactNode; hint?: ReactNode }) {
  return (
    <div className={css["runBar"]} role="group" aria-label="run">
      {children}
      {hint && <span className={css["runHint"]}>{hint}</span>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className={css["empty"]}>{children}</div>;
}

export const ui = css;
