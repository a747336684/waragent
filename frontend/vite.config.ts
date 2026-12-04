import { defineConfig } from "vite"
import react from "@vitejs/plugin-react"

// WarAgent 前端 Vite 配置。后端默认监听 127.0.0.1:8010（参见 .env.example）。
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5180,
    strictPort: true,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8010",
        changeOrigin: true,
      },
    },
  },
})
