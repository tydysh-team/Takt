import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  envDir: "..",
  plugins: [react()],
  server: {
    host: "0.0.0.0",
    port: 5173,
    strictPort: true,
    headers: { "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" },
  },
  preview: {
    host: "0.0.0.0",
    port: 4173,
    strictPort: true,
    headers: { "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" },
  },
});

