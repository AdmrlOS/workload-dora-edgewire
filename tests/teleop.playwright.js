#!/usr/bin/env node
'use strict';
// PYTHON=.venv/bin/python NODE_PATH=build/gem-camera/node_modules node tests/teleop.playwright.js
// Set TELEOP_SCREENSHOT=manual.png to save manual.png and manual-measured.png.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');
const {chromium} = require('playwright');

async function testFrames(page) {
  return page.evaluate(() => {
    const frames = {};
    for (const [role, colour] of [['scene','#163755'], ['wrist','#134b43']]) {
      const canvas = document.createElement('canvas');
      canvas.width = 640;
      canvas.height = 360;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = colour;
      ctx.fillRect(0,0,640,360);
      ctx.fillStyle = '#fff';
      ctx.font = '24px monospace';
      ctx.textAlign = 'center';
      ctx.fillText(role.toUpperCase()+' · TEST FEED',320,188);
      frames[role] = canvas.toDataURL('image/jpeg').split(',')[1];
    }
    return frames;
  });
}

const distance = (a,b) => Math.max(...a.map((n,i)=>Math.abs(n-b[i])));

async function exercise(page, url) {
  const errors = [], sent = [], actions = [];
  page.on('pageerror', e=>errors.push(e.message));
  page.on('websocket', ws=>ws.on('framesent', ({payload})=>sent.push(JSON.parse(payload))));
  page.on('request', req=>{
    if (req.url().endsWith('/api/gem')) actions.push(req.postDataJSON().action);
  });
  await page.route('**/*', route=>new URL(route.request().url()).origin===url.origin ?
    route.continue() : route.abort());
  const mirror = async () => {
    const state = await (await page.request.get(url.origin+'/api/state')).json();
    assert.ok(state.healthy && state.gem.arm.demo);
    return state.gem.arm.mirror;
  };
  const screenshot = async (suffix='') => {
    if (!process.env.TELEOP_SCREENSHOT) return;
    const {dir,name,ext} = path.parse(process.env.TELEOP_SCREENSHOT);
    await page.screenshot({path:path.join(dir,name+suffix+ext)});
  };
  try {
    await page.goto(url.href);
    await page.locator('#connection.live').waitFor({state:'attached'});
    await page.locator('#scene-overlay').waitFor({state:'hidden'});
    await page.locator('#mode-manual').waitFor();
    for (const panel of ['wrist','head']) {
      const screen = page.locator('#'+panel+'-frame canvas[width="640"]:visible');
      await screen.waitFor();
      const green = await screen.evaluate(canvas=>{
        const rgb = canvas.getContext('2d').getImageData(20,20,1,1).data;
        return rgb[1] > rgb[2];
      });
      assert.equal(green, panel==='wrist', 'Camera roles swapped or duplicated');
    }
    await delay(450);
    assert.equal((await mirror()).running, false, 'Opening the page started motors');
    assert.equal(sent.some(f=>f.enabled), false, 'Opening the page sent a movement');
    assert.ok(!actions.includes('manual') && !actions.includes('mirror'));
    assert.match(await page.locator('#pose-source').textContent(), /preview/i);
    await screenshot();
    await page.locator('#arm').click();
    assert.ok(!actions.includes('manual'), 'A click without a drag requested motion');

    async function drag(selector, dx, dy, stop=false) {
      const surface = page.locator(selector);
      await surface.scrollIntoViewIfNeeded();
      const box = await surface.boundingBox();
      const x = box.x+box.width/2, y = box.y+box.height/2;
      await page.mouse.move(x,y);
      const started = page.waitForResponse(r=>r.url().endsWith('/api/gem') &&
        r.request().postDataJSON().action==='manual');
      await page.mouse.down();
      await page.mouse.move(x+dx/4,y+dy/4);
      const accepted = await started;
      const response = await accepted.json();
      assert.ok(response.ok, selector+' refused: '+response.error);
      assert.equal(!!accepted.request().postDataJSON().wrist, selector==='#wrist-frame');
      const before = response.state.actual;
      await page.mouse.move(x+dx,y+dy,{steps:5});
      await page.waitForFunction(initial=>{
        const m = current.gem.arm.mirror;
        return m.gesture && m.state.phase==='manual' &&
          m.state.actual.some((a,i)=>Math.abs(a-initial[i])>.35);
      }, before);
      const moved = await mirror();
      assert.ok(distance(moved.state.actual,before)>.35, selector+' failed to move the demo motors');
      assert.ok(sent.some(f=>f.enabled && f.manual===moved.gesture), selector+' sent no tagged targets');

      // Stop through the keyboard while the drag still owns pointer capture.
      const release = sent.length;
      if (stop) await page.locator('#manual-stop').press('Enter');
      else await page.mouse.up();
      await page.waitForFunction(()=>{
        const m = current.gem.arm.mirror;
        return !m.gesture && m.state?.phase==='holding';
      });
      if (stop) {
        assert.ok(sent.slice(release).some(f=>f.type==='gem_stop' && f.run_id==='arm'));
        await page.mouse.move(x-dx,y-dy);
        await page.mouse.up();
      } else {
        assert.ok(sent.slice(release).some(f=>f.type==='target' && !f.enabled));
      }
      await delay(400); // let the bounded deceleration complete
      const held = await mirror();
      await delay(250);
      const after = await mirror();
      assert.equal(after.state.phase,'holding');
      assert.ok(distance(held.state.actual, after.state.actual)<.1, selector+' kept moving after release');
      const model = await page.evaluate(()=>view.q.slice(0,7).map(q=>q*180/Math.PI));
      assert.ok(distance(after.state.actual, model)<.5, selector+' model does not match motor feedback');
      console.log(selector, stop?'stop':'release', after.state.actual);
    }

    await drag('#arm',48,-14);
    assert.match(await page.locator('#pose-source').textContent(), /measured/i);
    await page.evaluate(()=>window.scrollTo(0,0));
    await screenshot('-measured');
    await drag('#wrist-frame',-38,-16);
    await drag('#head-frame',36,15);
    await page.keyboard.down('r');
    await page.waitForFunction(()=>current.gem.arm.mirror.state.gap_mm>1);
    await page.keyboard.up('r');
    await page.waitForFunction(()=>current.gem.arm.mirror.state.phase==='holding');
    const held = await mirror();
    assert.ok(held.state.gap_mm>1);
    await page.waitForFunction(mm=>Math.abs(view.q[7]*1000-mm)<.2,held.state.gap_mm);
    await page.locator('#mode-tasks').click();
    await page.locator('#order-text').waitFor();
    assert.equal(await page.locator('#mode-tasks').getAttribute('aria-pressed'),'true');
    await page.locator('#mode-manual').click();
    await page.locator('#manual-stop').waitFor();
    assert.equal(await page.locator('#mode-manual').getAttribute('aria-pressed'),'true');
    assert.equal((await mirror()).state.phase, 'holding');
    assert.ok(distance(held.state.actual,(await mirror()).state.actual)<.1, 'Mode change moved motors');
    await drag('#arm',-54,12,true);
    // Reload during a jog. No key-up can reach the original control session.
    await page.keyboard.down('d');
    await page.waitForFunction(()=>current.gem.arm.mirror.state.phase==='manual');
    const sentBeforeReload = actions.length;
    await page.reload();
    await page.keyboard.up('d');
    await page.waitForFunction(()=>current?.gem?.arm?.mirror?.state?.phase==='holding');
    await delay(500);
    const reconnected = await mirror();
    assert.equal(reconnected.state.phase,'holding');
    assert.ok(!reconnected.gesture && !actions.slice(sentBeforeReload).includes('manual'));
    assert.deepEqual(errors,[]);
    console.log('Teleoperation, camera handoff, gripper, mode switch, stop and reconnect passed.');
  } catch (e) {
    console.error({errors,actions,mirror:await mirror(),status:await page.locator('#manual-status').textContent()});
    await screenshot('-error');
    throw e;
  }
}

async function main() {
  const browser = await chromium.launch({executablePath:process.env.GEM_CHROMIUM_PATH || undefined,
    args:['--use-angle=swiftshader','--enable-unsafe-swiftshader']});
  try {
    const page = await browser.newPage({viewport:{
      width:Number(process.env.TELEOP_WIDTH || 1440), height:Number(process.env.TELEOP_HEIGHT || 960)
    }});
    page.setDefaultTimeout(6500);
    const images = await testFrames(page);
    const server = spawn(process.env.PYTHON || 'python3',['-B',path.join(__dirname,'teleop_server.py')],
      {stdio:['pipe','pipe','inherit']});
    const closed = once(server,'close');
    try {
      server.stdin.write(JSON.stringify(images)+'\n');
      const [output] = await Promise.race([once(server.stdout,'data'),
        closed.then(()=>{throw Error('Local fixture failed to start')})]);
      const url = new URL(output.toString().trim());
      assert.equal(url.hostname,'127.0.0.1');
      await exercise(page,url);
    } finally {
      await page.close();
      server.stdin.end();
      await closed;
    }
  } finally {
    await browser.close();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
