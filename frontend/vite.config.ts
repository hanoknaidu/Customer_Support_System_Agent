import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

declare const process: { env: Record<string, string | undefined> }; // no @types/node in this project

/** Where `npm run dev` forwards /api. Override with BACKEND_URL=http://host:port npm run dev. */
const backend = process.env.BACKEND_URL ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  // Same-origin /api in development: no CORS, and SSE streams through the proxy unbuffered.
  server: { port: 5173, proxy: { "/api": { target: backend, changeOrigin: true } } },
  preview: { proxy: { "/api": { target: backend, changeOrigin: true } } },
  test: { environment: "node" },
});
