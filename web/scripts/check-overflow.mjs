#!/usr/bin/env node
// Layout invariants of the stage workspace, checked in headless Chrome against a running UI (make web-overflow-check):
//   1. the document never scrolls horizontally and the sidebar is visible (two-pane layout, >= 900 px);
//   2. each pane is exactly its share of the width and panes do not overlap each other or the dock;
//   3. overflow scrolls inside its own container: nothing paints outside its pane, every tab is visible (tab rows
//      wrap, they never scroll or clip), clipped content is only ever inside a scrollable box (or an ellipsis),
//      the SPICE text does not wrap, canvases fit their box.
// Below 900 px (single column) only the page-level and paint checks apply.
//
// usage: node scripts/check-overflow.mjs [--url http://127.0.0.1:5173/] [--design NAME] [--shots DIR] [--quick]
// The UI must be served (vite dev or `aicdo serve` with a built UI) and reach an API with at least one design
// that has a netlist. AICDO_API_TOKEN is used when the API needs a token.
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const args = Object.fromEntries(process.argv.slice(2).map((a, i, all) => (a.startsWith("--") ? [a.slice(2), all[i + 1]?.startsWith("--") || all[i + 1] === undefined ? true : all[i + 1]] : [])).filter((x) => x.length));
const url = String(args.url || process.env.AICDO_UI_URL || "http://127.0.0.1:5173/").replace(/\/?$/, "/");
const token = process.env.AICDO_API_TOKEN || "";
const quick = Boolean(args.quick);
const shotsDir = typeof args.shots === "string" ? args.shots : null;
if (shotsDir) mkdirSync(shotsDir, { recursive: true });

const WIDE = quick ? [[1340, 1130], [1024, 768]] : [[1600, 1000], [1340, 1130], [1200, 900], [1024, 768], [900, 720]];
const NARROW = quick ? [[390, 844]] : [[800, 900], [600, 900], [390, 844]];
const SPLITS = quick ? [0.25, 0.42, 0.75] : [0.15, 0.25, 0.42, 0.6, 0.75, 0.85];
const VIEWS = [
  { stage: "netlist/edit", tabs: ["All", "Devices", "Netlist", "Schematic"] },
  { stage: "placing", tabs: ["Layout"] },
  { stage: "cell/from_netlist", tabs: ["Layout"] },
];
const SIDEBAR_BREAK = 900;

async function pickDesign() {
  if (typeof args.design === "string") return args.design;
  const res = await fetch(`${url}api/v1/designs`, { headers: token ? { authorization: `Bearer ${token}` } : {} });
  if (!res.ok) throw new Error(`GET ${url}api/v1/designs failed: ${res.status} ${await res.text()}`);
  const designs = await res.json();
  const d = designs.find((x) => x.netlist) ?? designs[0];
  if (!d) throw new Error("no design on the server; create one with a netlist first");
  return d.name;
}

// Runs in the page: measures the workspace and returns the invariant violations of this view.
const MEASURE = `(() => {
  const out = [];
  const de = document.documentElement;
  const W = de.clientWidth;
  const r = (x) => Math.round(x);
  const rect = (el) => el.getBoundingClientRect();
  const visible = (el) => { const b = rect(el); return b.width > 0 && b.height > 0; };
  const style = (el) => getComputedStyle(el);
  const describe = (el) => el.tagName.toLowerCase() + (el.id ? "#" + el.id : "") + (el.className && typeof el.className === "string" ? "." + el.className.split(/\\s+/).slice(0, 2).join(".") : "") + (el.getAttribute("aria-label") ? "[" + el.getAttribute("aria-label") + "]" : "");
  if (de.scrollWidth > W + 1 || document.body.scrollWidth > W + 1) out.push("document scrolls horizontally: scrollWidth " + de.scrollWidth + " > " + W);
  if (window.scrollX !== 0) out.push("document is scrolled sideways: scrollX " + window.scrollX);
  const main = document.querySelector("main");
  if (main && main.scrollLeft !== 0) out.push("main is scrolled sideways: " + main.scrollLeft);
  const two = W >= ${SIDEBAR_BREAK};
  const side = document.querySelector("aside, [class*=sidebar]");
  if (two) {
    if (!side) out.push("no sidebar element");
    else { const b = rect(side); if (b.left < 0 || b.right <= 0 || b.width < 100) out.push("sidebar not visible: left " + r(b.left) + " width " + r(b.width)); }
  }
  const ws = document.querySelector("[data-testid=workspace]");
  if (!ws) { out.push("no workspace on this page"); return out; }
  const panes = [...ws.querySelectorAll("section[data-area]")];
  const byArea = Object.fromEntries(panes.map((p) => [p.dataset.area, p]));
  const top = ws.firstElementChild;
  if (two && byArea.left && byArea.right && top) {
    const T = rect(top), L = rect(byArea.left), R = rect(byArea.right);
    const split = Number(style(ws).getPropertyValue("--split"));
    const paneMin = parseFloat(style(ws).getPropertyValue("--pane-min")) || 0;
    const wantL = Math.min(Math.max(split * T.width - 4, paneMin), T.width - paneMin - 8); // the CSS clamp()
    if (Math.abs(L.width - wantL) > 2) out.push("left pane width " + r(L.width) + " != its share " + r(wantL) + " (split " + split + ")");
    if (Math.abs(R.width - (T.width - L.width - 8)) > 2) out.push("right pane width " + r(R.width) + " != remainder " + r(T.width - L.width - 8));
    if (L.right > R.left + 0.5) out.push("left pane overlaps right pane: " + r(L.right) + " > " + r(R.left));
    if (R.right > T.right + 0.5) out.push("right pane runs past the workspace: " + r(R.right) + " > " + r(T.right));
    if (byArea.bottom) { const B = rect(byArea.bottom); if (L.bottom > B.top + 0.5 || R.bottom > B.top + 0.5) out.push("panes overlap the bottom dock"); }
  }
  const clipsX = (el) => { const o = style(el).overflowX; return o !== "visible"; };
  const clipsY = (el) => { const o = style(el).overflowY; return o !== "visible"; };
  for (const pane of panes) {
    const P = rect(pane);
    const name = pane.dataset.area + " pane";
    let leaks = 0;
    for (const el of pane.querySelectorAll("*")) {
      if (!visible(el)) continue;
      const cs = style(el);
      if (cs.position === "fixed") continue;
      const b = rect(el);
      const outX = b.right > P.right + 1 || b.left < P.left - 1;
      const outY = b.bottom > P.bottom + 1 || b.top < P.top - 1;
      if (!outX && !outY) continue;
      let a = el.parentElement, clipped = false;
      while (a && a !== pane) { if ((outX && clipsX(a)) || (outY && clipsY(a))) { clipped = true; break; } a = a.parentElement; }
      if (clipped) continue;
      if (leaks++ < 3) out.push(name + ": " + describe(el) + " paints outside its pane (" + r(b.left) + ".." + r(b.right) + " x " + r(b.top) + ".." + r(b.bottom) + " vs " + r(P.left) + ".." + r(P.right) + " x " + r(P.top) + ".." + r(P.bottom) + ")");
    }
    // every tab of every tab row is fully visible (rows wrap; they never scroll or clip)
    for (const list of pane.querySelectorAll("[role=tablist]")) {
      if (!visible(list)) continue;
      if (list.scrollWidth > list.clientWidth + 1) out.push(name + ": tab row " + describe(list) + " overflows (" + list.scrollWidth + " > " + list.clientWidth + ") instead of wrapping");
      for (const tab of list.querySelectorAll("[role=tab]")) { const b = rect(tab); if (b.right > P.right + 1 || b.left < P.left - 1) out.push(name + ": tab '" + tab.textContent.trim() + "' is outside the pane"); }
    }
    // clipped content only inside a scrollable box or an ellipsis
    let hid = 0;
    for (const el of pane.querySelectorAll("*")) {
      if (!visible(el) || el.scrollWidth <= el.clientWidth + 1) continue;
      const cs = style(el);
      if (cs.overflowX === "auto" || cs.overflowX === "scroll") continue;
      if (cs.overflowX === "visible") continue; // paints through; caught by the paint check if it leaves the pane
      if (cs.textOverflow === "ellipsis") continue;
      if (el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.tagName === "INPUT") continue;
      if (el.matches("[aria-hidden=true]")) continue; // the editor's line gutter follows the textarea's scroll
      if (hid++ < 3) out.push(name + ": " + describe(el) + " clips " + (el.scrollWidth - el.clientWidth) + "px of content without scrolling (overflow-x " + cs.overflowX + ")");
    }
    // the SPICE text never wraps; canvases/svgs fit their box
    for (const ta of pane.querySelectorAll("textarea[aria-label='SPICE netlist']")) { const cs = style(ta); if (cs.whiteSpace !== "pre" && cs.whiteSpace !== "nowrap") out.push(name + ": SPICE textarea wraps (white-space " + cs.whiteSpace + ")"); }
    for (const c of pane.querySelectorAll("canvas, svg[class*=svg]")) { if (!visible(c)) continue; const b = rect(c), pb = rect(c.parentElement); if (b.width > pb.width + 1 || b.height > pb.height + 1) out.push(name + ": " + describe(c) + " (" + r(b.width) + "x" + r(b.height) + ") is bigger than its box (" + r(pb.width) + "x" + r(pb.height) + ")"); }
    // the device table scrolls inside a box that is inside the pane
    for (const t of pane.querySelectorAll("table[aria-label=devices]")) {
      let a = t.parentElement, scroller = null;
      while (a && a !== pane) { const o = style(a).overflowX; if (o === "auto" || o === "scroll") { scroller = a; break; } a = a.parentElement; }
      if (!scroller) out.push(name + ": device table has no scroll box inside the pane");
      else if (rect(scroller).right > P.right + 1) out.push(name + ": device table scroll box leaves the pane");
    }
  }
  return out;
})()`;

const design = await pickDesign();
const browser = await launch({ width: 1340, height: 1130 });
let cases = 0;
const failures = [];
const seen = new Map();
try {
  const page = await browser.page();
  await page.goto(url);
  if (token) await page.eval(`localStorage.setItem("aicdo.token", ${JSON.stringify(token)})`);
  const setSplit = async (split) => {
    await page.eval(`(() => { const k = "aicdo.dock.v1"; const d = JSON.parse(localStorage.getItem(k) || "null") || {}; localStorage.setItem(k, JSON.stringify({ ...d, split: ${split} })); return 1; })()`);
    await page.goto("about:blank");
  };
  const stageUrl = (stage) => `${url}#/d/${encodeURIComponent(design)}/${stage}`;
  const check = async (label) => {
    cases++;
    const problems = await page.eval(MEASURE);
    if (problems.length) {
      failures.push({ label, problems });
      console.log(`FAIL ${label}`);
      for (const p of problems) console.log(`     ${p}`);
      if (shotsDir) await page.screenshot(join(shotsDir, `${label.replace(/[^a-z0-9]+/gi, "_")}.png`));
    } else if (!seen.has(label)) {
      console.log(`ok   ${label}`);
    }
    seen.set(label, true);
  };
  const waitFor = async (expr, ms = 8000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) { if (await page.eval(expr)) return true; await sleep(100); }
    return false;
  };
  const openTab = async (name) => {
    const ok = await page.eval(`(() => { const b = [...document.querySelectorAll("section[data-area=right] [role=tab], section[data-area=bottom] [role=tab], section[data-area=left] [role=tab]")].find((x) => x.textContent.trim() === ${JSON.stringify(name)}); if (!b) return false; b.click(); return true; })()`);
    if (ok) await sleep(350);
    return ok;
  };
  const run = async (viewports, splits) => {
    for (const split of splits) {
      await setSplit(split);
      await page.goto(stageUrl(VIEWS[0].stage), { settle: 300 });
      for (const [w, h] of viewports) {
        await page.setViewport(w, h);
        for (const v of VIEWS) {
          await page.goto(stageUrl(v.stage), { settle: 150 });
          if (!await waitFor(`!!document.querySelector("[data-testid=workspace]")`)) { failures.push({ label: `${w}x${h} split ${split} ${v.stage}`, problems: ["workspace did not render"] }); continue; }
          await waitFor(`!document.body.textContent.includes("Loading netlist")`, 5000);
          await sleep(250);
          for (const tab of v.tabs) {
            const there = await openTab(tab);
            if (!there) { if (tab === v.tabs[0]) await check(`${w}x${h} split ${split} ${v.stage} (no ${tab} tab)`); continue; }
            await check(`${w}x${h} split ${split} ${v.stage} ${tab}`);
          }
        }
      }
    }
  };
  await run(WIDE, SPLITS);
  await run(NARROW, [0.42]);
} finally {
  await browser.close();
}
console.log(`\n${cases} views checked, ${failures.length} failing`);
process.exit(failures.length ? 1 : 0);
