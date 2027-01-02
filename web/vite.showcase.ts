import { defineConfig } from 'vite'

// Use a separate entry point. No signed-in Hub routes or local archive plugin.
export default defineConfig({
  root: 'showcase',
  publicDir: '../public',
  build: { outDir: '../showcase-dist', emptyOutDir: true },
})
