import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// Local: the dashboard talks to /api, proxied to the orchestrator (HTTP, SSE and WebSocket).
// Cloud: build with VITE_API_BASE=https://orchestrator-xyz.a.run.app and serve the static bundle anywhere.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const target = env.ORCHESTRATOR_URL || 'http://127.0.0.1:8000'
  return {
    plugins: [react(), tailwindcss()],
    server: {
      host: env.DASHBOARD_HOST || '127.0.0.1',
      port: 5173,
      proxy: { '/api': { target, changeOrigin: true, ws: true, rewrite: (p) => p.replace(/^\/api/, '') } },
    },
  }
})
