import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

// API the dev server proxies /api to: AICDO_API_URL, else http://127.0.0.1:$AICDO_PORT (8790).
const env = (globalThis as { process?: { env: Record<string, string | undefined> } }).process?.env ?? {};
const apiTarget = env.AICDO_API_URL || `http://127.0.0.1:${env.AICDO_PORT || "8790"}`;

interface ProxyLike {
  on(event: "error", cb: (err: Error, req: unknown, res: unknown) => void): void;
}

export default defineConfig({
  base: "./",
  plugins: [react()],
  server: {
    port: 5173,
    fs: { allow: [".."] },
    proxy: {
      "/api": {
        target: apiTarget,
        ws: true,
        changeOrigin: true,
        configure: (proxy: unknown) => {
          (proxy as ProxyLike).on("error", (_err, _req, res) => {
            const out = res as { writeHead?: (c: number, h: Record<string, string>) => void; end?: (b: string) => void };
            if (out && typeof out.writeHead === "function" && typeof out.end === "function") {
              out.writeHead(502, { "Content-Type": "text/plain" });
              out.end(`aicdo API not reachable at ${apiTarget}; is \`aicdo serve\` running?`);
            }
          });
        },
      },
    },
  },
  build: { outDir: "../src/aicdo/api/static", emptyOutDir: true },
  test: { environment: "jsdom", globals: true, setupFiles: ["./src/test-setup.ts"], css: false },
});
