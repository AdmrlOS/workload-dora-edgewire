#!/usr/bin/env node
'use strict';
// PYTHON=.venv/bin/python NODE_PATH=build/gem-camera/node_modules node tests/teleop.playwright.js
// TELEOP_SCREENSHOT=manual.png also saves the dialogs, released state and measured pose.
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
  const errors = [], sent = [], actions = [], gestures = new Set();
  page.on('pageerror', e=>errors.push(e.message));
  page.on('websocket', ws=>ws.on('framesent', ({payload})=>sent.push(JSON.parse(payload))));
  page.on('request', req=>{
    if (!req.url().endsWith('/api/gem') || req.method()!=='POST') return;
    const data = req.postDataJSON();
    actions.push(data.action);
    if (data.op==='arm' && data.action==='manual') gestures.add(data.gesture);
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
  const armResponse = action => page.waitForResponse(response=>{
    if (!response.url().endsWith('/api/gem') || response.request().method()!=='POST') return false;
    const data = response.request().postDataJSON();
    return data.op==='arm' && data.action===action;
  });
  async function motorControlsOnly() {
    const simulator = ['mode-tasks','task-mirror','mirror-start','tray-view','drive-mode',
      'orbit-mode','scene-switch','scene-reset','scene-random','shuffle-blocks','demo-toggle',
      'gem-run','gem-act','gem-xvla','order-text','gh-virtual','move','set-tool','joint-0',
      'home','record-motion','replay-motion'];
    const visible = await page.locator(simulator.map(id=>'#'+id+':visible').join(','))
      .evaluateAll(items=>items.map(item=>item.id));
    assert.deepEqual(visible,[], 'Unexpected simulator controls');
    assert.equal(await page.locator('#jog-axes button:visible').count(),16);
    assert.ok(await page.locator('#manual-stop').isVisible());
  }
  async function pickProjection(index) {
    const point = await page.locator('#arm').evaluate((canvas,index)=>{
      const [x,y] = view.project(view.points[index]);
      return {x,y,visible:document.elementFromPoint(x,y)===canvas,hit:view.manualPick(x,y)};
    },index);
    assert.ok(point.visible, 'Measured pivot '+index+' is not reachable');
    assert.equal(point.hit?.kind,index===7?'tool':'joint');
    if (index!==7) assert.equal(point.hit.index,index);
    return point;
  }
  async function ignoreAccidentalDrags() {
    const surface = page.locator('#arm');
    await surface.waitFor();
    await surface.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
    const tip = await pickProjection(7), elbow = await pickProjection(3);
    const blank = await surface.evaluate(canvas=>{
      const box = canvas.getBoundingClientRect();
      for (const x of [box.left+25,box.right-25]) {
        for (const y of [box.top+box.height/2,box.bottom-30,box.top+40]) {
          if (document.elementFromPoint(x,y)===canvas && !view.manualPick(x,y)) return {x,y};
        }
      }
    });
    assert.ok(blank, 'An empty region on the canvas is required');
    const before = await mirror(), requests = actions.length, packets = sent.length;
    // Crossing a link after pressing in empty space must not capture it.
    await page.mouse.move(blank.x,blank.y);
    await page.mouse.down();
    await page.mouse.move(tip.x,tip.y,{steps:8});
    await page.mouse.up();
    await page.mouse.click(tip.x,tip.y);
    await page.mouse.move(elbow.x,elbow.y);
    await page.mouse.down();
    await page.mouse.move(elbow.x+2,elbow.y-1);
    await page.mouse.up();
    await delay(250);
    assert.ok(!actions.slice(requests).includes('manual'), 'An accidental drag engaged the motors');
    assert.ok(!sent.slice(packets).some(f=>f.type==='target'), 'An accidental drag sent a target');
    const angles = await page.evaluate(()=>view.q.slice(0,7).map(q=>q*180/Math.PI));
    assert.ok(distance(before.state.actual,angles)<.1,'A click edited the displayed pose');
    assert.ok(distance(before.state.actual,(await mirror()).state.actual)<.1);
  }
  async function confirmPowerAction(button, action) {
    const dialog = page.locator('#motor-confirm');
    const yes = dialog.locator('#motor-accept');
    const supported = dialog.locator('#motor-supported');
    for (const cancel of [true,false]) {
      await page.locator(button).click();
      await dialog.waitFor();
      if (action==='release_all') {
        await supported.waitFor();
        assert.equal(await supported.isChecked(),false,'Support confirmation was reused');
        assert.ok(await yes.isDisabled(), 'Release allowed before support confirmation');
        if (cancel) await screenshot('-release');
        await supported.check();
        assert.ok(await yes.isEnabled());
      } else if (cancel) {
        await screenshot('-park');
      }
      assert.ok(!actions.includes(action), action+' sent before approval');
      if (cancel) {
        await dialog.locator('button[value=""]').click();
        await dialog.waitFor({state:'hidden'});
        await delay(200);
        assert.ok(!actions.includes(action), action+' sent after cancellation');
        const state = await mirror();
        assert.equal(state.running,false);
        assert.equal(state.parked,action==='release_all');
      } else {
        const [reply] = await Promise.all([armResponse(action),yes.click()]);
        const data = reply.request().postDataJSON();
        assert.equal(data.confirmed,true);
        if (action==='release_all') assert.equal(data.supported,true);
        const body = await reply.json();
        assert.ok(body.ok, action+' failed: '+body.error);
        assert.equal(actions.filter(a=>a===action).length,1);
      }
    }
  }
  try {
    // Stale bookmarks must not replace the motor console's two USB views.
    url.searchParams.set('scene','virtual');
    await page.goto(url.href);
    await page.locator('#connection.live').waitFor({state:'attached'});
    await page.locator('#manual-policies').waitFor();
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
    assert.equal(sent.some(f=>f.type==='target'), false, 'Opening the page sent a target');
    assert.ok(!actions.includes('manual') && !actions.includes('mirror'));
    await motorControlsOnly();
    assert.ok(!await page.locator('#arm').isVisible() || await page.evaluate(()=>!view?.q),
      'Displayed an arm pose without encoder feedback');
    await screenshot();
    await page.locator('#wrist-frame').click();
    assert.ok(!actions.includes('manual'), 'A click without a drag requested motion');

    // Cold park must operate without first starting a manual drag or a mirror.
    assert.equal((await mirror()).power_controls,true);
    await confirmPowerAction('#manual-park','park');
    await page.waitForFunction(()=>current.gem.arm.mirror.state?.phase==='parking');
    const starting = (await mirror()).state.actual;
    await page.waitForFunction(pose=>current.gem.arm.mirror.state?.actual.some(
      (q,i)=>Math.abs(q-pose[i])>1), starting);
    await page.waitForFunction(()=>current.gem.arm.mirror.parked, null, {timeout:30000});
    assert.equal((await mirror()).running,false);
    assert.equal(await page.locator('#manual-state').textContent(),'Parked');
    await screenshot('-parked');
    await confirmPowerAction('#manual-release','release_all');
    await page.waitForFunction(()=>{
      const m = current.gem.arm.mirror;
      return m.release_locked && m.release_all?.ok;
    });
    const released = await mirror();
    assert.equal(released.running,false);
    assert.equal(released.parked,false);
    assert.equal(released.release_all.can_idle,true);
    assert.deepEqual(released.release_all.sts_off,[1,2,3,4,5,6,7]);
    assert.deepEqual(released.release_all.errors,[]);
    await page.locator('#manual-resume:enabled').waitFor();
    assert.equal(await page.locator('#manual-state').textContent(),'Torque off');
    await screenshot('-released');

    // Input while released must not be replayed when the operator acknowledges.
    await page.keyboard.press('d');
    await delay(300);
    assert.equal((await mirror()).release_locked,true);
    const [resume] = await Promise.all([armResponse('resume_control'),page.locator('#manual-resume').click()]);
    assert.equal(resume.request().postDataJSON().confirmed,true);
    assert.equal((await resume.json()).ok,true);
    await page.waitForFunction(()=>!current.gem.arm.mirror.release_locked);
    await page.locator('#head-frame').click();
    await delay(400);
    assert.equal((await mirror()).running,false,'Acknowledgement powered the motors');
    assert.ok(!sent.some(f=>f.enabled) && !actions.includes('manual') && !actions.includes('mirror'));
    console.log('Cold park, verified release and motion-free acknowledgement passed.');

    async function move(selector, dx=0, dy=0, stop=false, pivot=null) {
      const surface = page.locator(selector);
      await surface.evaluate(el=>el.scrollIntoView({block:'center',behavior:'instant'}));
      const box = await surface.boundingBox();
      const projection = pivot!==null;
      const {x,y,hit} = projection ? await pickProjection(pivot) :
        {x:box.x+box.width/2,y:box.y+box.height/2};
      if (hit?.kind==='joint') {
        // manualPick's positive y points up. Pointer coordinates increase down.
        dx=36*hit.axis.x;
        dy=-36*hit.axis.y;
      }
      await page.mouse.move(x,y);
      const started = armResponse('manual');
      await page.mouse.down();
      if (dx||dy) await page.mouse.move(x+dx/4,y+dy/4);
      const accepted = await started;
      const response = await accepted.json();
      assert.ok(response.ok, selector+' refused: '+response.error);
      const request = accepted.request().postDataJSON();
      assert.equal(!!request.wrist, selector==='#wrist-frame');
      if (projection) {
        assert.equal(request.source,'projection');
        assert.equal(request.axis,pivot===7?undefined:pivot);
      }
      const before = response.state.actual;
      if (dx||dy) await page.mouse.move(x+dx,y+dy,{steps:5});
      await page.waitForFunction(({initial,gesture,projection})=>{
        const m = current.gem.arm.mirror;
        return m.gesture===gesture && m.state.phase==='manual' &&
          m.state.sampled_ms>initial.sampled_ms &&
          m.state.actual.some((a,i)=>Math.abs(a-initial.actual[i])>.35) &&
          (!projection || (view.q && m.state.actual.every((a,i)=>Math.abs(a-view.q[i]*180/Math.PI)<.1)
            && Math.abs(m.state.gap_mm-view.q[7]*1000)<.2));
      }, {initial:response.state,gesture:request.gesture,projection});
      const moved = await mirror();
      assert.ok(distance(moved.state.actual,before)>.35, selector+' failed to move the demo motors');
      assert.equal(moved.gesture,request.gesture);
      assert.ok(sent.some(f=>f.enabled && f.manual===moved.gesture), selector+' sent no tagged targets');
      if(request.axis===0 && selector.startsWith('#jog-axes')){
        const first=sent.find(f=>f.enabled && f.manual===moved.gesture);
        const degrees=first.positions[0]*180/Math.PI-before[0];
        const fine=await page.locator('#jog-speed').inputValue()==='0.5';
        assert.ok(Math.abs(degrees-(fine?1:5))<.1,'Unexpected joint lead '+degrees);
      }
      if (hit?.kind==='joint') {
        assert.ok(moved.state.actual[pivot]>before[pivot]+.35,'Elbow moved in the wrong direction');
        assert.ok(before.every((a,i)=>i===pivot || Math.abs(a-moved.state.actual[i])<.1),
          'An elbow drag moved another joint');
      } else if (hit?.kind==='tool') {
        const [u,v] = await page.evaluate(()=>view.project(view.points[7]));
        assert.ok((u-x)*dx+(v-y)*dy>0,'Measured gripper moved against the drag');
      }
      if (projection) assert.ok(Math.abs(moved.state.gap_mm-response.state.gap_mm)<.2,
        'Dragging the projection changed the grip');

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
        assert.ok(sent.slice(release).some(f=>f.type==='target' && !f.enabled && f.manual===moved.gesture));
      }
      await delay(400); // let the bounded deceleration complete
      const held = await mirror();
      await delay(250);
      const after = await mirror();
      assert.equal(after.state.phase,'holding');
      assert.ok(distance(held.state.actual, after.state.actual)<.1, selector+' kept moving after release');
      const model = await page.evaluate(()=>view.q.slice(0,7).map(q=>q*180/Math.PI));
      assert.ok(distance(after.state.actual, model)<.5, selector+' model does not match motor feedback');
      console.log(hit?.kind||selector, stop?'stop':'release', after.state.actual);
    }

    await move('#wrist-frame',-38,-16);
    assert.match(await page.locator('#pose-source').textContent(), /measured|encoder/i);
    await ignoreAccidentalDrags();
    await move('#arm',0,0,false,3);
    await move('#arm',30,-18,false,7);
    await page.evaluate(()=>window.scrollTo(0,0));
    await screenshot('-measured');
    await move('#head-frame',36,15);
    await move('#jog-up');
    await move('#jog-axes > div:first-child button:last-child');
    await page.locator('#jog-speed').selectOption('0.5');
    await move('#jog-axes > div:first-child button:last-child');
    await page.locator('#jog-speed').selectOption('1');
    await page.keyboard.down('r');
    await page.waitForFunction(()=>current.gem.arm.mirror.state.gap_mm>1);
    await page.keyboard.up('r');
    await page.waitForFunction(()=>current.gem.arm.mirror.state.phase==='holding');
    const held = await mirror();
    assert.ok(held.state.gap_mm>1);
    await page.waitForFunction(mm=>Math.abs(view.q[7]*1000-mm)<.2,held.state.gap_mm);
    const viewer = await page.evaluate(()=>session);
    await page.locator('#manual-policies').click();
    await page.locator('#gh-setup[open] #gh-model').waitFor();
    await motorControlsOnly();
    assert.equal(await page.evaluate(()=>session),viewer,'Policy panel replaced the control session');
    assert.equal((await mirror()).state.phase, 'holding');
    assert.ok(distance(held.state.actual,(await mirror()).state.actual)<.1, 'Opening policies moved motors');
    await screenshot('-policies');
    await move('#head-frame',-54,12,true);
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
    assert.ok(sent.filter(f=>f.type==='target'||f.enabled).every(f=>f.type==='target' &&
      /^[0-9a-f]{32}$/.test(f.manual) && gestures.has(f.manual) && !f.cartesian),
      'Every target including release must belong to a manual gesture');
    assert.ok(!actions.includes('mirror') && !sent.some(f=>f.reset_scene || f.block_action));
    assert.deepEqual(errors,[]);
    console.log('Projection drags, camera steering, jogs, gripper, policies, stop and reconnect passed.');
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
