import { ApiError } from "./client";
import { deleteJson, getJson, postJson, putJson } from "./http";

/** Docs of one template option (a dotted path inside the template's `params`, e.g. `params.seg_n`). */
export type ParamDoc = {
  description: string;
  /** The template's default ("<required>" when it has none, null when unset). */
  default: unknown;
  units: string;
  /** Where the option is defined (file names). */
  source: string;
  required?: boolean;
};

/** One generator template of a backend (contract of GET /api/v1/backends/{name}/templates). */
export type TemplateInfo = {
  name: string;
  description: string;
  pdks: string[];
  schematic_only: boolean;
  /** Generator package the template belongs to ("" when the backend has no packages). */
  package: string;
  /** Short display name ("" = use the name). */
  label: string;
  /** The template's own parameters, to start an edit from (null when unknown). */
  params: Record<string, unknown> | null;
  /** Absolute path of the template file, when the template is a file ("" otherwise). */
  path?: string;
  /** The backend's preferred template: the picker offers it first. */
  default?: boolean;
  /** Former names that still resolve to this template. */
  aliases?: string[];
  /** Per-option docs by dotted path (empty when the backend has none). */
  param_docs?: Record<string, ParamDoc>;
  /** `bundled`: shipped with aicdo or the tool, never changed; `user`: a copy the user saved (absent = bundled). */
  source?: "bundled" | "user";
  /** False only for user templates: they can be saved over and deleted (absent = read-only). */
  readonly?: boolean;
};

/**
 * The templates found, or why none: `messages` says what was looked for, where, and how to fix it. `template_driven`:
 * the backend works only from a template (BAG). `template_files`: extensions a template file may have when a template
 * can also be given by path (BAG: .yaml specs); empty when templates are names only. `user_template_dir`: where saved user templates go ("" = the backend keeps none, no save/copy/delete is offered).
 */
export type TemplatesResult = { ok: boolean; messages: string[]; templates: TemplateInfo[]; template_driven?: boolean; template_files?: string[]; user_template_dir?: string };

/** Generator templates of a backend for a PDK. An unknown backend (404) lists none. */
export async function fetchTemplates(backend: string, pdk?: string): Promise<TemplatesResult> {
  try {
    return await getJson<TemplatesResult>(`backends/${encodeURIComponent(backend)}/templates`, pdk ? { pdk } : {});
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return { ok: true, messages: [`unknown backend ${backend}`], templates: [] };
    throw e;
  }
}

const templatesPath = (backend: string) => `backends/${encodeURIComponent(backend)}/templates`;

/** Save a copy of a listed template under a new name; `params` become its defaults (omitted: an unchanged copy). */
export function copyTemplate(backend: string, template: string, name: string, params: Record<string, unknown> | undefined, pdk?: string): Promise<TemplateInfo> {
  return postJson<TemplateInfo>(templatesPath(backend), { template, name, params: params ?? null, pdk: pdk ?? null });
}

/** Overwrite a user template with `params` as its defaults (a bundled one is refused with 403). */
export function saveTemplate(backend: string, template: string, params: Record<string, unknown>, pdk?: string): Promise<TemplateInfo> {
  return putJson<TemplateInfo>(templatesPath(backend), { template, params, pdk: pdk ?? null });
}

/** Delete a user template (a bundled one is refused with 403). */
export function deleteTemplate(backend: string, template: string, pdk?: string): Promise<void> {
  return deleteJson(templatesPath(backend), { template, ...(pdk ? { pdk } : {}) });
}
