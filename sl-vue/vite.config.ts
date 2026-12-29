import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import path from "node:path";

export default defineConfig({
  // the online demo is served from a sub-path on GitHub Pages
  base: process.env.VITE_BASE || "/",
  plugins: [vue()],
  build: { rollupOptions: { input: process.env.VITE_DEMO === "1" ? "index.html" : ["index.html", "review.html"] } },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: {
      "/api/v1/review": { target: process.env.VITE_BACKEND_BASE || "http://localhost:8000" },
      "/api": {
        target: process.env.VITE_BACKEND_BASE || "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
});
