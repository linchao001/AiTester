import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    // scripts/dev.ps1、scripts/dev.sh 通过 VITE_HOST 控制监听地址（默认 0.0.0.0 对外）；
    // 直接 npm run dev 时未设置该变量，退回 localhost 仅本机访问
    host: process.env.VITE_HOST || "localhost",
    port: 5173,
    strictPort: true,
    proxy: {
      // 走查/评审可用 VITE_PROXY_TARGET 覆盖后端端口，缺省仍走本机 8000
      "/api": { target: process.env.VITE_PROXY_TARGET || "http://127.0.0.1:8000" },
    },
  },
});