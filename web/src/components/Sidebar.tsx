import { useEffect, useState } from "react";
import { Boxes, Cpu, Factory, FileCode2, GitBranch, ListChecks, Plus, Route as RouteIcon, ScanSearch, Settings, Trash2, Waves } from "lucide-react";
import type { ComponentType } from "react";
import { api } from "../store/settings";
import type { Design } from "../api/types";
import { useDesignCtx } from "../lib/designContext";
import { forgetDesign } from "../lib/lastDesign";
import { designHref, navigate } from "../lib/route";
import { sidebarStatuses, stageNumber } from "../lib/stages";
import { NewDesignDialog } from "./NewDesignDialog";
import { DeleteDesignDialog } from "./DeleteDesignDialog";
import css from "./Sidebar.module.css";

const ICONS: Record<string, ComponentType<{ size?: number }>> = {
  netlist: FileCode2, cell: Boxes, placing: GitBranch, routing: RouteIcon,
  verification: ScanSearch, simulation: Waves, generation: Factory,
};

export function Sidebar({ open, onNavigate, activeStage, activePage }: {
  open: boolean; onNavigate: () => void; activeStage: string | null; activePage: string;
}) {
  const ctx = useDesignCtx();
  const [designs, setDesigns] = useState<Design[]>([]);
  const [showNew, setShowNew] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    api.designs().then((d) => {
      if (!alive) return;
      setDesigns(d);
      // a remembered design that no longer exists (deleted here or elsewhere) is not shown
      if (ctx.name && !d.some((x) => x.name === ctx.name)) forgetDesign(ctx.name);
    }, () => undefined);
    return () => { alive = false; };
  }, [ctx.designsVersion, ctx.name]);

  const rows = sidebarStatuses(ctx.stages);
  const deleted = (name: string) => { forgetDesign(name); ctx.bumpDesigns(); navigate("#/"); };

  return (
    <aside className={`${css["sidebar"]} ${open ? css["open"] : ""}`} aria-label="Design flow">
      <div className={css["brand"]}>
        <img src="./favicon.svg" alt="" width={22} height={22} />
        <span>Analog IC Design Orchestrator</span>
      </div>
      <div className={css["picker"]}>
        <label className={css["pickLabel"]} htmlFor="design-pick">Design</label>
        <div className={css["pickRow"]}>
          <select id="design-pick" value={ctx.name ?? ""} disabled={designs.length === 0}
            onChange={(e) => { navigate(designHref(e.target.value, activeStage ?? "netlist", activeStage === "netlist" || !activeStage ? "edit" : undefined)); onNavigate(); }}>
            {designs.length === 0 && <option value="">(no designs)</option>}
            {ctx.name && !designs.some((d) => d.name === ctx.name) && <option value={ctx.name}>{ctx.name}</option>}
            {designs.map((d) => <option key={d.name} value={d.name}>{d.name}</option>)}
          </select>
          <button className="icon" aria-label="New design" title="New design" onClick={() => setShowNew(true)}><Plus size={14} /></button>
          <button aria-label="Delete design" title="Delete design" className="danger icon" disabled={!ctx.name} onClick={() => setDeleting(ctx.name)}><Trash2 size={14} /></button>
        </div>
      </div>

      <div className={css["railHead"]}>Flow</div>
      <nav className={css["stages"]} aria-label="Stages">
        {rows.map(({ id, label, dot }) => {
          const Icon = ICONS[id] ?? Cpu;
          const active = activePage === "design" && activeStage === id;
          const href = ctx.name ? designHref(ctx.name, id, id === "netlist" ? "edit" : undefined) : "#/";
          return (
            <a key={id} href={href} onClick={onNavigate}
              className={`${css["stage"]} ${active ? css["active"] : ""} ${ctx.name ? "" : css["disabled"]}`}
              aria-current={active ? "page" : undefined} title={`${label}: ${dot.label}`} data-status={dot.state}>
              <span className={`${css["node"]} ${css[`node_${dot.css}`] ?? ""}`}>{stageNumber(id)}</span>
              <Icon size={15} />
              <span className={css["label"]}>{label}</span>
              <span className={`${css["dot"]} ${css[`dot_${dot.css}`] ?? ""}`} role="img" aria-label={dot.label} data-status={dot.state} />
            </a>
          );
        })}
      </nav>

      <nav className={css["bottom"]} aria-label="Tools">
        {[
          { page: "jobs", label: "Jobs", icon: ListChecks },
          { page: "backends", label: "Backends", icon: Cpu },
          { page: "settings", label: "Settings", icon: Settings },
        ].map(({ page, label, icon: Icon }) => (
          <a key={page} href={`#/${page}`} onClick={onNavigate}
            className={`${css["tool"]} ${activePage === page || (page === "settings" && activePage === "console") ? css["active"] : ""}`}>
            <Icon size={15} /> {label}
          </a>
        ))}
      </nav>
      {showNew && <NewDesignDialog onClose={() => setShowNew(false)} onCreated={() => ctx.bumpDesigns()} />}
      {deleting && <DeleteDesignDialog name={deleting} onClose={() => setDeleting(null)} onDeleted={() => deleted(deleting)} />}
    </aside>
  );
}
