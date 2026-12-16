import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// During development the API runs separately (fusion serve); Vite proxies /api to it.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:8765" } },
});
