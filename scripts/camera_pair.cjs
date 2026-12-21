#!/usr/bin/env node
'use strict';
// Optional local virtual camera source. No dashboard login, WebSocket or control lease.
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const {once} = require('node:events');
const {parseArgs} = require('node:util');

const www = path.join(__dirname, '..', 'www');

async function initialise(browser) {
  const page = await browser.newPage({offline: true});
  await page.setContent('<canvas id="wrist"></canvas><canvas id="head"></canvas>');
  await page.addScriptTag({path: path.join(www, 'arm-gl.js')});
  const mesh = fs.readFileSync(path.join(www, 'gem.bin'), 'base64');
  await page.evaluate(encoded => {
    const buffer = Uint8Array.from(atob(encoded), c => c.charCodeAt(0)).buffer;
    const model = ArmView.parseModel(buffer);
    window.cameras = {
      wrist: new ArmView(document.getElementById('wrist'), {pov: true}),
      head: new ArmView(document.getElementById('head'), {head: true}),
    };
    for (const view of Object.values(cameras)) view.installModel(model);
  }, mesh);
  return page;
}

async function capture(page, base) {
  // Start the age budget before the HTTP request so a slow forward cannot make
  // an old pose look newer than it is. Neither view takes a second state sample.
  const start = Date.now();
  const response = await fetch(new URL('/api/state', base), {
    signal: AbortSignal.timeout(350), redirect: 'error', cache: 'no-store',
  });
  if (!response.ok) throw Error('State unavailable');
  const state = await response.json();
  const frame = state.observations?.['arm/feedback'];
  const age = state.topics?.['arm/feedback']?.age_ms;
  if (state.runtime !== 'dora' || state.arm?.model !== 'gem' || state.arm.simulated !== true ||
      state.healthy !== true || state.recording?.mode === 'replaying' || frame?.replayed !== false ||
      !state.boot_id || !Number.isSafeInteger(frame.tick) || frame.positions?.length !== 8 ||
      !frame.positions.every(Number.isFinite) || !Number.isFinite(age) || age < 0 || age > 250) {
    throw Error('Expected healthy, live GEM simulator telemetry');
  }
  const captured_at_ms = start - Math.ceil(age);
  const {positions, tick, blocks} = frame;
  const {geometry} = state.arm;
  const ball = blocks ? null : frame.ball;
  const scene = blocks ? {blocks} : state.arm.scene;
  const images = await page.evaluate(({geometry, scene, positions, ball}) => {
    const out = {};
    for (const [name, view] of Object.entries(cameras)) {
      Object.assign(geometry.cameras[name], {width: 320, height: 180});
      view.lastScene = null;
      view.setState(positions, geometry, ball, scene);
      if (view.gl.isContextLost()) throw Error('WebGL unavailable');
      // Read before the browser discards the WebGL drawing buffer.
      out[name] = view.canvas.toDataURL('image/jpeg', .85).split(',')[1];
    }
    return out;
  }, {geometry, scene, positions, ball});
  if (Date.now() - captured_at_ms >= 400) throw Error('Stale frame');
  return {boot_id: state.boot_id, tick, captured_at_ms, positions, ...images};
}

async function main() {
  const {values} = parseArgs({options: {
    base: {type: 'string', default: 'http://127.0.0.1:18088'},
    port: {type: 'string', default: '18154'},
  }});
  const base = new URL(values.base), port = Number(values.port);
  if (!['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname) ||
      base.protocol !== 'http:' || base.username || base.password || base.pathname !== '/' ||
      base.search || base.hash || !Number.isInteger(port) || port < 0 || port > 65535) {
    throw Error('Specify --base as a loopback HTTP origin and --port as a valid port');
  }
  const {chromium} = require('playwright');
  const browser = await chromium.launch({
    executablePath: process.env.GEM_CHROMIUM_PATH || undefined,
    args: process.env.GEM_SWIFTSHADER === '1' ? ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] : [],
  });
  try {
    const page = await initialise(browser);
    // Compile shaders and transfer the mesh before timing the first prediction.
    // Discard this frame. Only requests for a fresh state produce output.
    try {
      await capture(page, base);
    } catch (error) {
      console.warn('Camera warmup skipped:', error.message);
    }
    let pending;
    const server = http.createServer(async (req, res) => {
      res.setHeader('Cache-Control', 'no-store');
      res.setHeader('Cross-Origin-Resource-Policy', 'same-origin');
      if (req.method !== 'GET' || req.url !== '/pair' || req.headers.origin ||
          !['127.0.0.1:'+server.address().port, 'localhost:'+server.address().port].includes(req.headers.host)) {
        res.writeHead(404).end();
        return;
      }
      try {
        // Concurrent callers share one render. A completed frame is never queued.
        pending ??= capture(page, base).finally(() => { pending = null; });
        const pair = await pending;
        res.writeHead(200, {'Content-Type': 'application/json'}).end(JSON.stringify(pair));
      } catch (error) {
        console.warn('Camera pair unavailable:', error.message);
        res.writeHead(503).end('No fresh GEM frame');
      }
    });
    server.listen(port, '127.0.0.1');
    await once(server, 'listening');
    console.log('Virtual camera pair http://127.0.0.1:' + server.address().port + '/pair');
    const close = () => server.close();
    process.once('SIGINT', close);
    process.once('SIGTERM', close);
    browser.once('disconnected', close);
    await once(server, 'close');
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });
