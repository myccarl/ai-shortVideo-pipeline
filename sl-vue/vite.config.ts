import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import path from "node:path";

// Serve the same files as Pages in demo dev mode without bundling copies of the films.
const demoMedia = process.env.VITE_DEMO === "1" ? path.resolve(__dirname, "../site/media") : null;

export default defineConfig({
  // the online demo is served from a sub-path on GitHub Pages
  base: process.env.VITE_BASE || "/",
  plugins: [vue()],
  define: demoMedia ? { "import.meta.env.VITE_LOCAL_MEDIA": JSON.stringify("/@fs/" + demoMedia + "/") } : {},
  build: { rollupOptions: { input: process.env.VITE_DEMO === "1" ? "index.html" : ["index.html", "review.html"] } },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    ...(demoMedia ? { fs: { allow: [__dirname, demoMedia] } } : {}),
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
