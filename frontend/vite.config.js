import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The UI is served by the Python app in production, so the build lands
// inside the package. In development Vite serves it and proxies the API to
// the Python process, which keeps both on one origin and avoids CORS.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: '../vinakit/app/static',
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8731',
        changeOrigin: true,
        // Server-sent events must not be buffered by the proxy.
        configure: (proxy) => {
          proxy.on('proxyRes', (proxyRes) => {
            proxyRes.headers['cache-control'] = 'no-cache'
          })
        },
      },
    },
  },
})
