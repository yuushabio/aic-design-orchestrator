import { useEffect, useRef, useState } from "react";
import { Menu } from "lucide-react";
import { api } from "./store/settings";
import { designHref, navigate, useRoute } from "./lib/route";
import { DesignProvider, useDesignCtx } from "./lib/designContext";
import { forgetDesign, rememberDesign, useLastDesign } from "./lib/lastDesign";
import { Sidebar } from "./components/Sidebar";
import { NewDesignDialog } from "./components/NewDesignDialog";
import { BackendsPage } from "./pages/Backends";
import { RunPage } from "./pages/Run";
import { JobsPage } from "./pages/Jobs";
import { JobDetailPage } from "./pages/JobDetail";
import { SettingsPage } from "./pages/SettingsPage";
import { StagePage } from "./pages/StagePage";
import { FlowBanner } from "./components/FlowBanner";
import { Toasts } from "./components/Toasts";
import { useConfig } from "./store/config";
import { useBackendTitles } from "./lib/backendTitle";
import css from "./App.module.css";

export function App() {
  const route = useRoute();
  const last = useLastDesign();
  useEffect(() => {
    if (route.design) rememberDesign(route.design);
  }, [route.design]);
  const name = route.design ?? last;
  return (
    <DesignProvider name={name}>
      <Shell />
    </DesignProvider>
  );
}

function Shell() {
  const route = useRoute();
  const ctx = useDesignCtx();
  const [info, setInfo] = useState("");
  const [open, setOpen] = useState(false);
  const epoch = useConfigWatch(ctx.refresh);
  const titlesVersion = useBackendTitles((s) => s.version);
  useEffect(() => {
    api.health().then((h) => setInfo(`v${h.version}${h.pdk ? ` - ${h.pdk}` : ""}`)).catch(() => setInfo("server unreachable"));
  }, []);
  useEffect(() => setOpen(false), [route.page, route.stage]);

  let page;
  switch (route.page) {
    case "design":
      page = route.design
        ? <StagePage key={`${route.design}/${route.stage ?? ""}`} design={route.design} stage={route.stage ?? "netlist"} action={route.action} />
        : <Home />;
      break;
    case "console": page = <RunPage initialOp={route.arg ?? route.query.get("op")} />; break;
    case "run": page = <RunPage initialOp={route.arg ?? route.query.get("op")} />; break;
    case "jobs": page = route.arg ? <JobDetailPage id={route.arg} /> : <JobsPage />; break;
    case "backends": page = <BackendsPage />; break;
    case "settings": page = <SettingsPage />; break;
    default: page = <Home />;
  }
  // Stage pages and the job page are workspaces: they fill the height and scroll inside their panes.
  const fill = (route.page === "design" && Boolean(route.design)) || (route.page === "jobs" && Boolean(route.arg));
  return (
    <div className={css["shell"]}>
      <Sidebar open={open} onNavigate={() => setOpen(false)} activeStage={route.stage} activePage={route.page} />
      {open && <div className={css["scrim"]} onClick={() => setOpen(false)} />}
      <div className={`${css["col"]} ${fill ? css["fill"] : ""}`}>
        <header className={css["topbar"]}>
          <button className={`${css["menu"]} ghost icon`} aria-label="Toggle navigation" aria-expanded={open} onClick={() => setOpen(!open)}><Menu size={18} /></button>
          <span className={css["crumbs"]}>
            <b>{ctx.name ?? "Analog IC Design Orchestrator"}</b>
            {ctx.design?.pdk && <><span className={css["sep"]}>/</span><span className={css["muted"]}>{ctx.design.pdk}</span></>}
          </span>
          <span className={css["spacer"]} />
          <small className={css["info"]}>{info}</small>
        </header>
        <FlowBanner />
        <main key={`${epoch}-${titlesVersion}`} className={`${css["main"]} ${fill ? css["mainFill"] : ""}`}>{page}</main>
      </div>
      <Toasts />
    </div>
  );
}

export const CONFIG_POLL_MS = 5000;

/**
 * Follow the server's config: poll its status, so a reload it did on its own (a config file changed) is logged,
 * toasted and refreshes the page. Returns the config epoch; the page is keyed on it, so backends, stages and
 * algorithms are fetched again. `refresh` re-reads the design and its stage statuses.
 */
function useConfigWatch(refresh: () => void): number {
  const apply = useConfig((s) => s.apply);
  const epoch = useConfig((s) => s.epoch);
  const setTitles = useBackendTitles((s) => s.set);
  const first = useRef(true);
  useEffect(() => {
    let alive = true;
    api.backends().then((rows) => { if (alive) setTitles(rows); }, () => undefined);
    return () => { alive = false; };
  }, [epoch, setTitles]);
  useEffect(() => {
    let alive = true;
    const tick = () => api.configStatus().then((s) => { if (alive) apply(s); }, () => undefined);
    void tick();
    const t = setInterval(() => void tick(), CONFIG_POLL_MS);
    return () => { alive = false; clearInterval(t); };
  }, [apply]);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    refresh();
  }, [epoch]); // eslint-disable-line react-hooks/exhaustive-deps
  return epoch;
}

/** `#/`: jump to the last design, or invite creating the first one. */
function Home() {
  const ctx = useDesignCtx();
  const [designs, setDesigns] = useState<string[] | null>(null);
  const [showNew, setShowNew] = useState(false);
  const last = useLastDesign();
  useEffect(() => {
    api.designs().then((d) => setDesigns(d.map((x) => x.name)), () => setDesigns([]));
  }, [ctx.designsVersion]);
  useEffect(() => {
    if (!designs) return;
    if (last && !designs.includes(last)) forgetDesign(last);
    if (designs.length === 0) return;
    const pick = last && designs.includes(last) ? last : designs[0]!;
    navigate(designHref(pick, "netlist", "edit"));
  }, [designs]); // eslint-disable-line react-hooks/exhaustive-deps
  if (designs === null) return <p className={css["muted"]}>Loading...</p>;
  if (designs.length > 0) return null;
  return (
    <div className={css["empty"]}>
      <h2>No designs yet</h2>
      <p>A design keeps your netlist, layout and stage results together, so you can run the whole flow or any stage on its own.</p>
      <button className="primary" onClick={() => setShowNew(true)}>Create a design</button>
      {showNew && <NewDesignDialog onClose={() => setShowNew(false)} onCreated={() => ctx.bumpDesigns()} />}
    </div>
  );
}
