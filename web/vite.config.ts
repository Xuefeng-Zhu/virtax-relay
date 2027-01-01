import { lstatSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig, type Plugin } from 'vite'

// Only these reviewed snapshots and verifier sources may be distributed. Do
// not expose the project root (or a live run directory) through Vite's fs API.
const results = (folder: string, ...files: string[]) =>
  files.map((file) => `results/${folder}/${file}`)
const records = {
  agent_point: results('agent-point', 'trial.json', 'host.jsonl', 'fee.diff', 'fee.py', 'ec2.json'),
  native: results('aws', 'trial.json', 'run.json', 'run-after.json', 'duration.py'),
  egress: results('egress', 'network.json', 'witness.json', 'observer.json'),
  pair: results(
    'pair',
    'hard.json',
    'service.json',
    'controller.json',
    'ledger.json',
    'network.json',
    'observer.json',
    'network-setup.json',
    'inventory.json',
    'inventory-service.json',
    'ec2.json',
  ),
  invoice: results('invoice', 'trial.json'),
  ci: results('ci', 'trial.json'),
  races: results('ci', 'races.json'),
  fleet: results('fleet', 'trial.json'),
}

function archive(): Plugin {
  const assets = new Map<string, Buffer>()
  for (const [key, files] of Object.entries(records)) {
    for (const file of [...files, `scripts/verify_${key}.py`]) {
      const path = fileURLToPath(new URL('../' + file, import.meta.url))
      if (!lstatSync(path).isFile()) throw new Error('Expected regular file: ' + file)
      assets.set('archive/' + file, readFileSync(path))
    }
  }
  for (const file of [
    ...results(
      'byoc-pair',
      'armed.json',
      'complete.json',
      'report.json',
      'interruption.json',
      'recheck.json',
    ),
    ...results('byoc-web', 'web.json', 'tunnel.json'),
    ...[1, 2, 3].map((n) => 'results/intermission-window/batch' + n + '/summary.json'),
  ]) {
    const path = fileURLToPath(new URL('../' + file, import.meta.url))
    if (!lstatSync(path).isFile()) throw Error('Missing Fleet evidence')
    assets.set('observations/' + file.slice('results/'.length), readFileSync(path))
  }
  return {
    name: 'relay-offline-evidence',
    generateBundle() {
      for (const [fileName, source] of assets) this.emitFile({ type: 'asset', fileName, source })
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const file = assets.get(req.url?.slice(1).split('?')[0] ?? '')
        if (!file || (req.method !== 'GET' && req.method !== 'HEAD')) return next()
        res.setHeader('Content-Type', 'text/plain; charset=utf-8')
        res.setHeader('X-Content-Type-Options', 'nosniff')
        res.end(req.method === 'GET' ? file : undefined)
      })
    },
  }
}

export default defineConfig({
  define: { __RELAY_RECORDS__: JSON.stringify(records) },
  plugins: [archive()],
  server: { proxy: { '/api': 'http://127.0.0.1:8741' } },
})
