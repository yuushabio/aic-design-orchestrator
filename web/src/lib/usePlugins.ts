import { useCallback, useEffect, useState } from "react";
import { api } from "../store/settings";
import type { PluginInfo } from "../api/types";

/** Plugins of one kind (placer, router, ...) with a reload that re-scans the plugin directories. */
export function usePlugins(kind: string | null) {
  const [plugins, setPlugins] = useState<PluginInfo[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    setPlugins([]); setError(null);
    if (!kind) return;
    let alive = true;
    setLoading(true);
    Promise.resolve(api.plugins(kind)).then(
      (p) => alive && setPlugins(p),
      (e) => alive && setError(e),
    ).finally(() => alive && setLoading(false));
    return () => { alive = false; };
  }, [kind]);

  const reload = useCallback(async () => {
    if (!kind) return;
    setLoading(true); setError(null);
    try {
      await api.reloadPlugins();
      setPlugins(await api.plugins(kind));
    } catch (e) { setError(e); } finally { setLoading(false); }
  }, [kind]);

  return { plugins, error, loading, reload };
}

/** The request field that names the plugin of a stage (`placer` for placing, `router` for routing). */
export function pluginField(stage: string): "placer" | "router" | null {
  return stage === "placing" ? "placer" : stage === "routing" ? "router" : null;
}
