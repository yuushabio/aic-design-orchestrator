// Minimal Chrome DevTools Protocol client over headless Chrome (no puppeteer needed; Node >= 22 for the global WebSocket).
// Used by check-overflow.mjs; also handy for ad-hoc screenshots.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME_CANDIDATES = [
  process.env.CHROME_BIN,
  "google-chrome",
  "google-chrome-stable",
  "chromium",
  "chromium-browser",
].filter(Boolean);

/** Launch headless Chrome with a temporary profile; resolves to a browser handle with `page()` and `close()`. */
export async function launch({ width = 1280, height = 800 } = {}) {
  const profile = mkdtempSync(join(process.env.TMPDIR || tmpdir(), "aicdo-cdp-"));
  let proc = null;
  let lastErr = null;
  for (const bin of CHROME_CANDIDATES) {
    try {
      proc = spawn(bin, [
        "--headless=new", "--remote-debugging-port=0", "--no-first-run", "--no-default-browser-check",
        "--disable-gpu", "--hide-scrollbars=false", `--user-data-dir=${profile}`, `--window-size=${width},${height}`,
        "--disable-extensions", "--disable-background-networking", "about:blank",
      ], { stdio: ["ignore", "ignore", "pipe"] });
      await new Promise((res, rej) => { proc.once("spawn", res); proc.once("error", rej); });
      break;
    } catch (e) { lastErr = e; proc = null; }
  }
  if (!proc) throw new Error(`no Chrome binary found (${CHROME_CANDIDATES.join(", ")}): ${lastErr?.message ?? ""}`);
  const wsUrl = await new Promise((resolve, reject) => {
    let buf = "";
    const t = setTimeout(() => reject(new Error("Chrome did not print its DevTools URL in time")), 20000);
    proc.stderr.on("data", (d) => {
      buf += d.toString();
      const m = buf.match(/DevTools listening on (ws:\/\/\S+)/);
      if (m) { clearTimeout(t); resolve(m[1]); }
    });
    proc.once("exit", (c) => { clearTimeout(t); reject(new Error(`Chrome exited early (code ${c}): ${buf}`)); });
  });
  const browser = await connect(wsUrl);
  const close = async () => {
    try { await browser.send("Browser.close"); } catch { /* already gone */ }
    browser.close();
    proc.kill("SIGKILL");
    rmSync(profile, { recursive: true, force: true });
  };
  return {
    async page() {
      const { targetId } = await browser.send("Target.createTarget", { url: "about:blank" });
      const { sessionId } = await browser.send("Target.attachToTarget", { targetId, flatten: true });
      return new Page(browser, sessionId, width, height);
    },
    close,
  };
}

async function connect(url) {
  const ws = new WebSocket(url);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error(`cannot connect to ${url}`)); });
  let id = 0;
  const pending = new Map();
  const listeners = new Map();
  ws.onmessage = (ev) => {
    const msg = JSON.parse(typeof ev.data === "string" ? ev.data : ev.data.toString());
    if (msg.id !== undefined) {
      const p = pending.get(msg.id);
      pending.delete(msg.id);
      if (!p) return;
      if (msg.error) p.reject(new Error(`${p.method}: ${msg.error.message}`));
      else p.resolve(msg.result);
    } else {
      for (const cb of listeners.get(`${msg.sessionId ?? ""}:${msg.method}`) ?? []) cb(msg.params);
    }
  };
  return {
    send(method, params = {}, sessionId) {
      const myId = ++id;
      return new Promise((resolve, reject) => {
        pending.set(myId, { resolve, reject, method });
        ws.send(JSON.stringify({ id: myId, method, params, ...(sessionId ? { sessionId } : {}) }));
      });
    },
    on(sessionId, method, cb) {
      const k = `${sessionId ?? ""}:${method}`;
      listeners.set(k, [...(listeners.get(k) ?? []), cb]);
    },
    close() { try { ws.close(); } catch { /* ignore */ } },
  };
}

class Page {
  constructor(browser, sessionId, width, height) {
    this.b = browser;
    this.s = sessionId;
    this.width = width;
    this.height = height;
    this.console = [];
    this.ready = (async () => {
      await this.send("Page.enable");
      await this.send("Runtime.enable");
      this.b.on(sessionId, "Runtime.consoleAPICalled", (p) => this.console.push(`${p.type}: ${p.args.map((a) => a.value ?? a.description ?? "").join(" ")}`));
      this.b.on(sessionId, "Runtime.exceptionThrown", (p) => this.console.push(`exception: ${p.exceptionDetails.text} ${p.exceptionDetails.exception?.description ?? ""}`));
      await this.setViewport(width, height);
    })();
  }
  send(method, params) { return this.b.send(method, params, this.s); }
  async setViewport(width, height) {
    this.width = width; this.height = height;
    await this.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: false });
  }
  async goto(url, { settle = 400 } = {}) {
    await this.ready;
    const here = await this.eval("location.href");
    const strip = (u) => u.replace(/#.*$/, "");
    if (here && strip(here) === strip(url) && url.includes("#")) {
      // Same document, only the fragment changes: no load event, so just set the hash and let the app route.
      await this.eval(`location.href = ${JSON.stringify(url)}`);
      await sleep(settle);
      return;
    }
    const loaded = new Promise((res) => this.b.on(this.s, "Page.loadEventFired", res));
    await this.send("Page.navigate", { url });
    await loaded;
    await sleep(settle);
  }
  /** Evaluate an expression (may be a promise) and return its JSON value. */
  async eval(expression) {
    await this.ready;
    const r = await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(`eval failed: ${r.exceptionDetails.text} ${r.exceptionDetails.exception?.description ?? ""}`);
    return r.result.value;
  }
  async click(selector) {
    const ok = await this.eval(`(() => { const el = document.querySelector(${JSON.stringify(selector)}); if (!el) return false; el.click(); return true; })()`);
    if (!ok) throw new Error(`click: no element matches ${selector}`);
    await sleep(250);
  }
  async screenshot(path, { fullPage = false } = {}) {
    await this.ready;
    const params = { format: "png", captureBeyondViewport: fullPage };
    if (fullPage) {
      const m = await this.eval("({w: document.documentElement.scrollWidth, h: document.documentElement.scrollHeight})");
      params.clip = { x: 0, y: 0, width: m.w, height: m.h, scale: 1 };
    }
    const { data } = await this.send("Page.captureScreenshot", params);
    writeFileSync(path, Buffer.from(data, "base64"));
  }
}

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
