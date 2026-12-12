import { defineConfig } from 'vite'
import tailwindcss from '@tailwindcss/vite'

// Separate entry/output: the original local app and its dist remain untouched.
export default defineConfig({
  plugins: [tailwindcss()],
  server: {
    host: '127.0.0.1', port: 5174, strictPort: true,
    open: '/cloud.html',
    proxy: { '/api/v1': { target: 'http://127.0.0.1:8800', changeOrigin: true } },
  },
  build: { outDir: 'dist-cloud', rollupOptions: { input: 'cloud.html' } },
})
