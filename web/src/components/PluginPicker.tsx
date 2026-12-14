import { RefreshCw } from "lucide-react";
import type { PluginInfo } from "../api/types";
import { groupAlgorithms } from "../lib/algorithms";
import { pruneValue } from "../lib/schemaForm";
import { SchemaForm } from "./SchemaForm";
import { ErrorBox, Field } from "./ui";
import css from "./PluginPicker.module.css";

type Props = {
  /** `placer` or `router`: the request field the choice feeds. */
  field: "placer" | "router";
  plugins: PluginInfo[];
  loading?: boolean;
  error?: unknown;
  params: Record<string, unknown>;
  onChange: (params: Record<string, unknown>) => void;
  onReload: () => void;
  /** Only the select (`select`) or only the chosen plugin's options (`options`). */
  part?: "select" | "options";
};

/** Select a placer/router plugin and edit its options (rendered from the plugin's options schema). */
export function PluginPicker({ field, plugins, loading, error, params, onChange, onReload, part }: Props) {
  const selected = typeof params[field] === "string" ? (params[field] as string) : "";
  const plugin = plugins.find((p) => p.name === selected && !p.error);
  const options = (params["options"] && typeof params["options"] === "object" ? params["options"] : {}) as Record<string, unknown>;
  const hasOptions = plugin ? Object.keys(plugin.options_schema.properties ?? {}).length > 0 : false;

  const choose = (name: string) => {
    const next = { ...params };
    if (name) next[field] = name; else delete next[field];
    delete next["options"]; // options belong to one plugin
    onChange(next);
  };
  const setOptions = (o: Record<string, unknown>) => {
    const pruned = pruneValue(o) as Record<string, unknown> | undefined;
    const next = { ...params };
    if (pruned && Object.keys(pruned).length) next["options"] = o; else delete next["options"];
    onChange(next);
  };

  return (
    <div className={css["picker"]} data-testid={part === "options" ? `plugin-options-${field}` : `plugin-${field}`}>
      {part !== "options" && <Field label={field === "placer" ? "Placer" : "Router"} htmlFor={`plugin-${field}`} inline
        help={plugin?.description ?? `${plugins.length} ${field} plugin(s); default = the backend's own ${field}`}>
        <select id={`plugin-${field}`} value={selected} aria-label={field} onChange={(e) => choose(e.target.value)}>
          <option value="">default</option>
          {groupAlgorithms(plugins).map((g) => (
            <optgroup key={g.group} label={g.group}>
              {g.items.map((p) => (
                <option key={p.name} value={p.name} disabled={Boolean(p.error)} title={p.error ?? p.description}>
                  {p.title && p.title !== p.name ? `${p.name}: ${p.title}` : p.name}{p.error ? ` - failed to load: ${p.error}` : ""}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
        <button type="button" onClick={onReload} disabled={loading}>
          <RefreshCw size={14} /> Reload plugins
        </button>
      </Field>}
      {part !== "options" && <ErrorBox error={error} />}
      {part !== "select" && plugin && hasOptions && (
        <div className={css["options"]} aria-label={`${plugin.name} options`}>
          <SchemaForm key={plugin.name} schema={plugin.options_schema} value={options} onChange={setOptions} advanced />
        </div>
      )}
    </div>
  );
}
