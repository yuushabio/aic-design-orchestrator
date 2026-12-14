import type { JsonSchema } from "../api/types";

/** Resolved, UI-oriented description of a schema node. */
export type FieldKind =
  | "string" | "number" | "integer" | "boolean" | "enum" | "object" | "array" | "json";

export type Field = {
  kind: FieldKind;
  schema: JsonSchema;
  nullable: boolean;
  enumValues?: unknown[];
  /** for arrays of primitives */
  itemKind?: "string" | "number" | "integer" | "boolean" | "enum";
  itemEnum?: unknown[];
  /** for objects: ordered property fields */
  properties?: { name: string; required: boolean; field: Field }[];
};

type Root = JsonSchema;

const MAX_DEPTH = 8;

export function resolveRef(ref: string, root: Root): JsonSchema {
  if (!ref.startsWith("#/")) throw new Error(`unsupported $ref ${ref}`);
  let cur: unknown = root;
  for (const part of ref.slice(2).split("/")) {
    const key = part.replace(/~1/g, "/").replace(/~0/g, "~");
    if (cur && typeof cur === "object" && key in (cur as object)) cur = (cur as Record<string, unknown>)[key];
    else throw new Error(`unresolvable $ref ${ref}`);
  }
  return cur as JsonSchema;
}

/** Inline $ref (merging sibling keywords such as default/description) until none remains at the top. */
export function deref(schema: JsonSchema, root: Root, seen = new Set<string>()): JsonSchema {
  let cur = schema;
  while (cur.$ref) {
    if (seen.has(cur.$ref)) return {}; // cyclic
    seen.add(cur.$ref);
    const { $ref, ...rest } = cur;
    cur = { ...resolveRef($ref, root), ...rest };
  }
  return cur;
}

function typeOf(s: JsonSchema): string | undefined {
  if (Array.isArray(s.type)) return s.type.find((t) => t !== "null");
  return s.type;
}

export function buildField(schema: JsonSchema, root: Root = schema, depth = 0): Field {
  let s = deref(schema, root);
  let nullable = false;

  // Optional[X] => anyOf [X, {type: null}]
  const alts = s.anyOf ?? s.oneOf;
  if (alts) {
    const nonNull = alts.filter((a) => deref(a, root).type !== "null");
    nullable = nonNull.length !== alts.length;
    if (nonNull.length === 1 && nonNull[0]) {
      const { anyOf: _a, oneOf: _o, ...outer } = s;
      s = { ...deref(nonNull[0], root), ...outer };
      if (s.$ref) s = deref(s, root);
    } else {
      return { kind: "json", schema: s, nullable };
    }
  }
  if (Array.isArray(s.type) && s.type.includes("null")) nullable = true;
  if (s.allOf && s.allOf.length === 1 && s.allOf[0]) {
    const { allOf: _l, ...outer } = s;
    s = { ...deref(s.allOf[0], root), ...outer };
  }

  if (s.const !== undefined) return { kind: "enum", schema: s, nullable, enumValues: [s.const] };
  if (s.enum) return { kind: "enum", schema: s, nullable, enumValues: s.enum };

  switch (typeOf(s)) {
    case "string": return { kind: "string", schema: s, nullable };
    case "number": return { kind: "number", schema: s, nullable };
    case "integer": return { kind: "integer", schema: s, nullable };
    case "boolean": return { kind: "boolean", schema: s, nullable };
    case "array": {
      const it = s.items ? deref(s.items, root) : undefined;
      if (it) {
        const inner = buildField(it, root, depth + 1);
        if (!inner.nullable && (inner.kind === "string" || inner.kind === "number" || inner.kind === "integer" || inner.kind === "boolean" || inner.kind === "enum")) {
          return { kind: "array", schema: s, nullable, itemKind: inner.kind, itemEnum: inner.enumValues };
        }
      }
      return { kind: "json", schema: s, nullable };
    }
    case "object": {
      if (s.properties && depth < MAX_DEPTH) {
        const req = new Set(s.required ?? []);
        return {
          kind: "object", schema: s, nullable,
          properties: Object.entries(s.properties).map(([name, sub]) => ({
            name, required: req.has(name), field: buildField(sub, root, depth + 1),
          })),
        };
      }
      return { kind: "json", schema: s, nullable };
    }
    default:
      return { kind: "json", schema: s, nullable };
  }
}

/** Build the field tree for an op request schema (root has $defs). */
export function buildForm(requestSchema: JsonSchema): Field {
  return buildField(requestSchema, requestSchema);
}

/** Form values: plain JSON-compatible; `undefined` means "unset" (omitted from the request). */
export type Value = unknown;

export function defaultValue(f: Field): Value {
  const d = f.schema.default;
  if (d !== undefined) return structuredClone(d);
  return undefined;
}

export function parseJson(text: string): { ok: true; value: unknown } | { ok: false; error: string } {
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch (e) {
    return { ok: false, error: e instanceof Error ? e.message : String(e) };
  }
}

/** Remove undefined / empty-string-for-optional entries so the server applies its defaults. */
export function pruneValue(v: Value): Value {
  if (Array.isArray(v)) return v.map(pruneValue);
  if (v && typeof v === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, x] of Object.entries(v)) {
      if (x === undefined) continue;
      const p = pruneValue(x);
      if (p === undefined) continue;
      out[k] = p;
    }
    return out;
  }
  return v;
}

/** Required-field check; returns a map of path -> message. */
export function validate(f: Field, v: Value, path = ""): Record<string, string> {
  const errs: Record<string, string> = {};
  if (f.kind !== "object" || !f.properties) return errs;
  const obj = (v && typeof v === "object" ? v : {}) as Record<string, unknown>;
  for (const p of f.properties) {
    const sub = obj[p.name];
    const sp = path ? `${path}.${p.name}` : p.name;
    const missing = sub === undefined || sub === "";
    if (p.required && missing && !(p.field.nullable && sub === null)) {
      if (p.field.schema.default === undefined) errs[sp] = "required";
    } else if (p.field.kind === "object" && sub !== undefined && sub !== null) {
      Object.assign(errs, validate(p.field, sub, sp));
    }
  }
  return errs;
}
