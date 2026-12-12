import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { Agent } from 'node:http'
import { createConnection } from 'node:net'
import { homedir } from 'node:os'
import { join } from 'node:path'

import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vitest/config'

import type { ProxyOptions } from 'vite'

// Two shapes from one source tree.
//
// `vite build` emits the island bundle as one classic IIFE script. Final
// assembly stays with ui-web/build.py: it inlines this output at the
// /*__MODERN__*/ marker, keeping the one-file dist contract the wheel and
// `raven serve` depend on.
//
// `vite dev` serves src/page.html directly, with the same two markers turned
// into a stylesheet link and a module entry (see devPage below) and with the
// backend routes proxied to a local `raven serve`. Nothing it does reaches the
// artifact: dev is a developer path over the same source, not a second build.
//
// vitest reuses this file with mode 'test' and gets neither.

type Gateway = { target: string; bootId: string; key: Buffer }

const instance = randomBytes(16).toString('hex')

const sign = (key: Buffer, message: string): string => createHmac('sha256', key).update(message).digest('hex')

const gatewayTarget = (): Gateway | undefined => {
  let port: unknown
  let bootId: unknown
  let key: unknown
  if (process.env.RAVEN_WEB_DEV_GATEWAY_PORT) {
    port = Number(process.env.RAVEN_WEB_DEV_GATEWAY_PORT)
    bootId = process.env.RAVEN_WEB_DEV_BOOT_ID
    key = process.env.RAVEN_WEB_DEV_PROOF_KEY
  } else {
    try {
      const state = JSON.parse(readFileSync(join(homedir(), '.raven', 'serve.json'), 'utf8'))
      port = state.port
      bootId = state.boot_id
      if (typeof state.token === 'string' && state.token) key = sign(Buffer.from(state.token), 'raven-web-dev-proof')
    } catch {
      return
    }
  }
  if (typeof port === 'number' && Number.isInteger(port) && port > 0 && port <= 65535
      && typeof bootId === 'string' && bootId && typeof key === 'string' && /^[0-9a-f]{64}$/.test(key)) {
    return { target: `http://127.0.0.1:${port}`, bootId, key: Buffer.from(key, 'hex') }
  }
}

function gatewayAgent({ target, bootId, key }: Gateway): Agent {
  const agent = new Agent({ keepAlive: true })
  const { hostname, port, host } = new URL(target)
  // Give the proxy the socket that answered a credential-free challenge.
  // A new connection must prove its identity even if the address is unchanged.
  agent.createConnection = (_options, callback) => {
    const socket = createConnection({ host: hostname, port: Number(port) })
    const challenge = randomBytes(16).toString('hex')
    const expected = Buffer.from(sign(key, `g:${bootId}:${challenge}`), 'hex')
    let headers = ''
    const fail = (): void => {
      detach()
      socket.destroy()
      callback?.(new Error('Raven developer proxy could not verify its gateway'))
    }
    const onData = (chunk: Buffer): void => {
      headers += chunk.toString('latin1')
      if (headers.length > 8192) {
        fail()
        return
      }
      if (!headers.includes('\r\n\r\n')) return
      const [status] = headers.split('\r\n', 1)
      const proof = /\r\nx-raven-dev-gateway-proof: ([0-9a-f]{64})\r\n/i.exec(headers)?.[1]
      if (!status?.startsWith('HTTP/1.1 200 ') || !proof
          || !timingSafeEqual(Buffer.from(proof, 'hex'), expected) || /\r\nconnection:\s*close/i.test(headers)) {
        fail()
        return
      }
      detach()
      callback?.(null, socket)
    }
    const deadline = setTimeout(fail, 1500)
    const detach = (): void => {
      clearTimeout(deadline)
      socket.off('data', onData).off('error', fail).off('end', fail)
    }
    socket.once('error', fail).once('end', fail).on('data', onData)
    socket.once('connect', () => {
      socket.write(`HEAD /health HTTP/1.1\r\nHost: ${host}\r\nX-Raven-Dev-Challenge: ${challenge}\r\n\r\n`)
    })
    return undefined
  }
  return agent
}

/* Keep the browser's Host and Origin so the gateway can validate the request
   and use the session cookie named for the dev port.
   `/files` precedes `/file` only for reading; the two carry the same options.
   See raven/rpc/transports/ws.py for the route table. */
const gatewayProxy = (gateway: Gateway | undefined) => {
  if (!gateway) return {}
  const options = { target: gateway.target, agent: gatewayAgent(gateway) }
  const auth: ProxyOptions = {
    ...options,
    configure(proxy) {
      proxy.on('proxyReq', (proxyReq, req) => {
        if (req.url?.split('?')[0] === '/auth/exchange') {
          proxyReq.setHeader('X-Raven-Dev-Exchange', sign(gateway.key, `x:${instance}`))
        }
      })
    },
  }
  return {
    '/rpc': { ...options, ws: true },
    '/files': options,
    '/file': options,
    '/knowledge/file': options,
    '/health': options,
    '/auth': auth,
    '/oauth/callback': options,
  }
}

const STYLE_BLOCK = '<style>\n/*__STYLE__*/\n</style>'
const SCRIPT_BLOCK = '<script>\n/*__MODERN__*/\n</script>'

/* page.html is written for build.py: it carries markers where the stylesheet
   and the bundle get spliced in. The dev server splices different things into
   the same two places -- a link to the stylesheet Vite watches, and the real
   module entry -- so one page skeleton serves both paths and neither owns a
   copy of the other's markup. */
const devPage = (gateway: Gateway | undefined): Plugin => ({
  name: 'raven-dev-page',
  apply: 'serve',
  transformIndexHtml: {
    order: 'pre',
    handler(html) {
      for (const block of [STYLE_BLOCK, SCRIPT_BLOCK]) {
        if (!html.includes(block)) throw new Error(`vite dev: src/page.html no longer carries ${block}`)
      }
      return html
        .replace(STYLE_BLOCK, '<link rel="stylesheet" href="/src/styles/page.css">')
        .replace('"__ASSETV__"', '"dev"')
        .replace(SCRIPT_BLOCK, '<script type="module" src="/src/main.tsx"></script>')
    },
  },
  configureServer(server) {
    // Prove possession of the launch key without passing the gateway credential to Vite.
    server.middlewares.use((req, res, next) => {
      const challenge = /^\/__raven_dev_proof\?([0-9a-f]{32})$/.exec(req.url ?? '')?.[1]
      if (req.method !== 'GET' || !challenge || !gateway) return next()
      const proof = sign(gateway.key, `v:${instance}:${challenge}`)
      res.writeHead(204, {
        'X-Raven-Dev-Proof': proof,
        'X-Raven-Dev-Instance': instance,
        'Cache-Control': 'no-store',
      }).end()
    })
    /* Asset URLs are relative (`assets/providers/x.svg`), so from /src/page.html
       they land on /src/assets -- where they really are, except for the one the
       build copies in from ui-web/icon. */
    server.middlewares.use((req, _res, next) => {
      const mark = '/src/assets/raven.svg'
      if (req.url?.startsWith(mark)) req.url = `/icon/raven.svg${req.url.slice(mark.length)}`
      next()
    })
    server.middlewares.use((req, res, next) => {
      const url = req.url ?? ''
      if (req.method !== 'GET' || (url !== '/' && !url.startsWith('/?'))) return next()
      res.writeHead(302, { Location: `/src/page.html${url.slice(1)}` })
      res.end()
    })
  },
})

/* The bundle is inlined into a <script> block, where `<!--` flips the HTML
   parser into escaped script data and the real closer stops closing
   (scripts/check-page.mjs refuses it). The bundle writes it only inside
   literals -- the highlighter's HTML and XML grammars, the markup serialiser --
   and in a string, a template or a regex `\x3C` is the same `<` to the script
   while being no comment opener to the page. */
const inlineSafe = (): Plugin => ({
  name: 'raven-inline-safe',
  apply: 'build',
  /* After minification, which would fold the escape straight back into `<`. */
  generateBundle(_options, bundle) {
    for (const out of Object.values(bundle)) {
      if (out.type === 'chunk') out.code = out.code.replaceAll('<!--', '\\x3C!--')
    }
  },
})

export default defineConfig(({ command, mode }) => {
  const dev = command === 'serve' && mode !== 'test'
  const gateway = dev ? gatewayTarget() : undefined
  return {
    plugins: dev ? [react(), devPage(gateway)] : [react(), inlineSafe()],
    // Lib mode does not substitute NODE_ENV on its own; without this the
    // bundle carries React's development build, three times the size. Scoped
    // to build: vitest shares this config, and tests need the development
    // React (act() only exists there).
    define: command === 'build' ? { 'process.env.NODE_ENV': JSON.stringify('production') } : undefined,
    // `..` is the repo root: the message catalogue the demo layer imports is
    // i18n/messages.json, outside this directory on purpose.
    server: dev
      ? {
          host: '127.0.0.1', port: 5173, strictPort: true, proxy: gatewayProxy(gateway),
          fs: {
            allow: ['..'],
            deny: ['.env', '.env.*', '*.{crt,pem,key,p12,pfx,cer,der}', '.npmrc', '.yarnrc.yml', '**/.git/**',
              '**/serve.json', '**/.raven/**'],
          },
        }
      : undefined,
    build: {
      lib: {
        entry: 'src/main.tsx',
        name: 'RavenModern',
        formats: ['iife'],
        fileName: () => 'modern.iife.js',
        /* The domains' own stylesheets, collected into one asset. A
           features/<domain>/styles.css is imported by that domain's App, so
           Vite gathers them here and ui-web/build.py inlines this file into the
           page's single <style> block after src/styles/page.css. Named rather
           than left to default, which takes the package name. */
        cssFileName: 'domains',
      },
      outDir: '.modern',
      emptyOutDir: true,
      sourcemap: false,
      target: 'es2020',
    },
    /* The icon set ships as one module per icon behind a barrel -- twelve
       thousand files -- and a test that loads the composer or the rail would
       otherwise transform every one of them, which is enough to push the
       slowest session tests past their timeout. Pre-bundled, it is one file. */
    test: {
      // Let happy-dom provide storage instead of Node's native Web Storage.
      execArgv: ['--no-experimental-webstorage'],
      deps: { optimizer: { client: { enabled: true, include: ['@hugeicons/core-free-icons'] } } },
    },
  }
})
