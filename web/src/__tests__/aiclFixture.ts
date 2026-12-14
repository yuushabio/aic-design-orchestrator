/**
 * A small hand-written algorithm catalogue shaped like the AICL backend's
 * `GET /api/v1/backends/aicl-copilot-studio/algorithms?kind=placer|router` answer (generated from
 * tests/fixtures/aicl/options_schema.json): RCA_PLACER 9 options, ARC_PLACER none, ATLAS_ROUTER 12,
 * DIRECT_ROUTER 9 (without the `x-group` the backend adds, so the standard grouping is tested).
 */
import type { AlgorithmInfo } from "../api/algorithms";
import recorded from "./aiclRealAlgorithms.json";

// the backend marks its catalogue (`x-prefixed`: options travel as `<field>.<key>`)
const mark = (list: AlgorithmInfo[]): AlgorithmInfo[] => list.map((a) => ({ ...a, options_schema: { ...a.options_schema, "x-prefixed": true } }));
const raw = recorded as unknown as { placer: AlgorithmInfo[]; router: AlgorithmInfo[] };
const rec = { placer: mark(raw.placer), router: mark(raw.router) };
const pick = (list: AlgorithmInfo[], name: string): AlgorithmInfo => {
  const a = list.find((x) => x.name === name);
  if (!a) throw new Error(`recorded fixture has no ${name}`);
  return a;
};

export const RCA_PLACER: AlgorithmInfo = pick(rec.placer, "RCA_PLACER");
export const ARC_PLACER: AlgorithmInfo = pick(rec.placer, "ARC_PLACER");
export const ATLAS_ROUTER: AlgorithmInfo = pick(rec.router, "ATLAS_ROUTER");
export const DIRECT_ROUTER: AlgorithmInfo = pick(rec.router, "DIRECT_ROUTER");

export const AICL_PLACERS: AlgorithmInfo[] = rec.placer;
export const AICL_ROUTERS: AlgorithmInfo[] = rec.router;
