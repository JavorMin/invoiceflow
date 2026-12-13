import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Dev: Vite on 5173 proxies the API to the backend on 8103. Prod: FastAPI serves dist/ on 8103.
const api = "http://127.0.0.1:8103";
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: { port: 5173, strictPort: true, proxy: { "/api": api, "/health": api } },
});
