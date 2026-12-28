import { defineConfig } from 'vite'

const env = (globalThis as { process?: { env?: Record<string, string | undefined> } }).process?.env
const backendUrl = env?.BRANCHVOICE_API_URL || 'http://127.0.0.1:8001'
const parsed = new URL(backendUrl)
if (!['127.0.0.1', 'localhost', '[::1]'].includes(parsed.hostname)) {
  throw new Error(`BRANCHVOICE_API_URL must point to loopback, got ${backendUrl}`)
}

const proxyRoutes = ['/tasks', '/today', '/approvals', '/history', '/settings', '/eval', '/agent', '/pr', '/api']
const proxy = Object.fromEntries(proxyRoutes.map(route => [route, backendUrl]))

export default defineConfig({
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy,
  },
  build: {
    rollupOptions: {
      input: {
        index: 'index.html',
        workspace: 'workspace.html',
      },
    },
  },
})
