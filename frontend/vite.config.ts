import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],

  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: true } },
  },
  build: {
    // 本地/容器构建都产出到 backend/static，后端直接托管
    outDir: "../backend/static",
    emptyOutDir: true,
  },
});
