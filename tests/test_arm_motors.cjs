/* The motor panel must never repeat a command whose outcome is unknown. */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const script = new vm.Script(fs.readFileSync(__dirname + '/../www/arm-motors.js', 'utf8'));
const later = ms => new Promise(resolve => setTimeout(resolve, ms));

class Element {
  constructor(tag = '') {
    Object.assign(this, {tag, children: [], dataset: {}, value: '', hidden: false, disabled: false});
    this.classList = {toggle() {}};
  }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute() {}
  remove() {}
  getBoundingClientRect() { return {left: 0, width: 1020}; }
  find(test) {
    for (const child of this.children) {
      if (!(child instanceof Element)) continue;
      const hit = test(child) ? child : child.find(test);
      if (hit) return hit;
    }
  }
}

function panel(arm, owned = true, viewer = {}) {
  const elements = {}, calls = [], timers = [];
  const page = {
    $: id => elements[id] ??= new Element(), calls, replies: [], confirmed: true, live: true,
    gem: {arm}, scene: true, stops: [],
    gemPost: data => {
      calls.push(data);
      const next = page.replies.shift();
      if (next instanceof Promise) return next;
      return next ? Promise.reject(new Error(next)) : Promise.resolve({});
    },
  };
  page.context = {
    $: page.$, window: {gemPost: page.gemPost, send: data => page.stops.push(data)}, crypto, performance, setTimeout, boot: 'boot',
    current: {gem: page.gem}, feeds: {head: {sceneLive: () => page.scene}}, demo: null, held: false,
    owned, session: 'viewer', token: null, socket: null, datagramConfig: null, ...viewer,
    setInterval: fn => timers.push(fn), addEventListener() {},
    confirm: prompt => {page.prompt=prompt;return page.confirmed;}, simulationLive: () => page.live,
    document: {hidden: false, createElement: tag => new Element(tag), addEventListener() {}},
  };
  script.runInNewContext(page.context);
  page.render = () => timers.forEach(fn => fn());
  page.unlock = async () => {
    page.$('motors-token').value='token';
    await page.$('motors-unlock').onsubmit({preventDefault() {}});
  };
  page.button = text => page.$('motor-buses').find(e => e.tag === 'button' && e.textContent === text && !e.hidden);
  page.slider = () => page.$('motor-buses').find(e => e.className === 'motor-joint').find(e => e.tag === 'input');
  page.drag = target => {
    const s = page.slider();
    s.onkeydown({key: 'ArrowRight'});
    s.value = target;
    s.oninput();
  };
  page.render();
  return page;
}
const unit = {id: 1, name: 'Shoulder', model: 'STS3095', position: 2000, low: 0, high: 4000, speed: 0, torque: true,
              voltage: 7.4, temperature: 25, issue: null, target: null};
const idle = {connected: false, present: true, message: '', units: []};
const connected = () => ({demo: true, can: idle, sts: {connected: true, present: true, message: '', units: [unit]}});

(async () => {
  assert.equal(panel(null).$('motors').hidden, true, 'Hidden unless the device enables it');
  const locked = panel({...connected(), demo: false});
  assert.equal(locked.$('motor-buses').hidden, true, 'Hardware needs the access token first');
  assert(!locked.$('motors-token').hidden);
  await locked.unlock();
  assert.equal(locked.calls[0].token, 'token');
  assert.equal(locked.calls[0].freshness_token, undefined);

  let p = panel(connected());
  const slider = p.slider();
  Object.assign(slider, {value: 2000, min: 0, max: 4000});
  let prevented = false;
  slider.onpointerdown({clientX: 900, preventDefault() { prevented = true; }});
  slider.value = 3500;
  slider.oninput();
  await later(20);
  assert(prevented && p.calls.length === 0, 'A click on the track sends nothing');
  slider.value = 2000;
  slider.onpointerdown({clientX: 510, preventDefault() {}});
  for (const target of [2010, 2020, 2030]) { slider.value = target; slider.oninput(); }
  await later(20);
  assert.deepEqual(p.calls.map(c => c.target), [2010, 2030], 'Only the newest waiting target is sent');

  p.replies = ['No write acknowledgement. The command may have run.'];
  slider.value = 2100;
  slider.oninput();
  slider.value = 2200;
  slider.oninput();
  await later(150);
  assert.equal(p.calls.length, 3, 'A failed move is not repeated and drops the waiting target');
  assert.match(p.$('motors-notice').textContent, /may have run/);

  p = panel(connected());
  p.replies = ['Another GEM request is in progress.'];
  p.drag(2100);
  await later(150);
  assert.equal(p.calls.length, 1, 'Busy gateway never requeues a move');

  let finish;
  p = panel(connected());
  p.replies = [new Promise(resolve => {finish = resolve;})];
  p.drag(2100);
  p.drag(2200);
  await later(200);
  finish();
  await later(20);
  assert.equal(p.calls.length, 1, 'An old pending drag cannot arrive after a long network delay');
  assert.match(p.$('motors-notice').textContent, /expired/);

  p = panel(connected());
  p.replies = [new Promise(resolve => {finish = resolve;})];
  p.drag(2100);
  p.drag(2200);
  p.button('Release torque').onclick();
  finish();
  await later(20);
  assert.equal(p.calls.length, 1, 'Busy release cancels pending moves');
  assert.match(p.$('motors-notice').textContent, /Release not sent/);

  const limits = {negative: 2400, positive: 1800, ready: true};
  const hw = {...connected(), demo: false, feedback_ms: 1000};
  hw.sts.units = [{...unit, low: 1800, high: 2400, limits}];
  const managed = {...hw, admiral:true};
  const viewer = {datagramConfig:{auth_mode:'local'}, socket:{client:'a'.repeat(32)}, token:'challenge'};
  for (const extra of [{datagramConfig:null}, {datagramConfig:{auth_mode:'configured'}},
    {datagramConfig:{auth_mode:'local',development_udp:true}}, {socket:{client:'bad'}},
    {socket:null}, {session:null}, {token:null}]) {
    p = panel(managed, true, {...viewer,...extra});
    assert(p.$('motors-prompt').hidden && p.$('motors-token').disabled);
    assert.match(p.$('motors-access').textContent, /Use the signed-in Admiral viewer/);
    await p.unlock();
    assert.equal(p.calls.length,0);
  }
  p = panel(managed, true, viewer);
  assert(p.$('motors-token').hidden && p.$('motors-token').disabled);
  assert(!p.$('motors-prompt').hidden);
  assert.equal(p.$('motors-submit').textContent,'Open motor controls');
  assert.equal(p.calls.length,0, 'Never unlock on load');
  p.replies = [new Promise(resolve => {finish = resolve;})];
  const opening=p.unlock();
  assert(p.$('motors-submit').disabled);
  await p.unlock();
  assert.equal(p.calls.length,1);
  p.context.session='replacement';
  finish();
  await opening;
  assert(p.$('motor-buses').hidden, 'A delayed response cannot unlock a different session');
  await p.unlock();
  assert(!p.$('motor-buses').hidden);
  p.context.token='next';
  p.drag(2100);
  await later(10);
  assert.deepEqual(p.calls.map(c=>c.action),['unlock','unlock','move']);
  assert.deepEqual(p.calls.map(c=>c.freshness_token),['challenge','challenge','next']);
  assert(p.calls.every(c=>c.client===viewer.socket.client && !('token' in c)));
  assert.equal(p.calls.at(-1).session,'replacement');
  p.context.token=null;
  p.render();
  assert(p.$('motor-buses').hidden && p.$('motors-prompt').hidden);
  p.context.token='current';
  await p.unlock();
  p.slider().oninput();
  assert.equal(p.calls.at(-1).action,'unlock','A stale drag cannot resume after reconnecting');
  p.replies=['Reconnect the Admiral viewer.'];
  p.drag(2110);
  await later(10);
  assert(p.$('motor-buses').hidden && !p.$('motors-prompt').hidden);
  await p.unlock();
  p.live=false;
  p.render();
  assert(p.$('motor-buses').hidden && p.$('motors-prompt').hidden);

  const j2={...unit,position:1181,offset:1040,torque:false};
  const j4={...j2,id:2,position:3111,offset:0};
  const arm={...managed,can:{...idle,connected:true},sts:{...hw.sts,units:[j2,j4]},recorded:{
    1:{low:1976,high:4200,start:1976,end:4200,position:2221,offset:1040,rest:2190,block:''},
    2:{low:2653,high:3355,start:2653,end:3355,position:3111,offset:0,rest:3101,block:''}}};
  p=panel(arm,true,viewer);
  await p.unlock();
  const drive=id=>p.$('motor-buses').find(e=>e.id==='drive-'+id);
  const s=drive(1),r=arm.recorded[1];
  assert(!s.hidden&&!s.disabled);
  assert.deepEqual([s.min,s.value,s.max],[1976,2221,4200]);
  assert.equal(p.calls.length,1,'Opening the dashboard never moves the arm');
  const pointer=()=>s.onpointerdown({clientX:10+1000*(s.value-s.min)/(s.max-s.min),preventDefault(){throw Error('handle rejected');}});
  const aim=value=>{s.value=value;s.oninput();};
  s.onpointerdown({clientX:900,preventDefault(){}});
  aim(4200);p.render();
  assert.equal(p.calls.length,1,'No track clicks');
  pointer();
  p.replies=[new Promise(resolve=>{finish=resolve;})];
  aim(4096);
  aim(4200);
  assert.equal(p.calls.length,2,'Only one request in flight');
  assert.deepEqual({...p.calls[1]},{op:'arm',action:'drive',bus:'sts',boot:'boot',client:viewer.socket.client,
    session:'viewer',freshness_token:'challenge',id:1,target:4096,expected:1181,offset:1040,expected_torque:false,feedback_ms:1000});
  finish();
  await later(10);
  p.render();
  assert.equal(p.calls.length,2,'A stale sample cannot advance the slider');
  arm.feedback_ms+=120;
  j2.torque=true;j2.target=1203;j2.position=1186;r.position=2226;
  p.render();
  assert.equal(p.calls.length,3);
  assert.equal(p.calls[2].target,4200);
  assert.equal(p.calls[2].expected_torque,true);
  assert(drive(2).disabled);
  s.onpointerup();
  await later(10);
  arm.feedback_ms+=130;
  p.render();
  assert.equal(s.value,2226,'The released handle goes back to actual feedback');
  assert.equal(p.calls.length,3,'No trajectory continues after release');
  assert(!drive(2).disabled);
  for(const [obj,key,bad] of [[p,'scene',false],[arm,'following',['sts:2']],[p.gem,'active',true],
    [arm.sts,'stale',true],[arm.can,'connected',false],[r,'offset',0],[j2,'torque',false],[r,'block','Check J1']]){
    pointer();
    const before=obj[key];
    obj[key]=bad;
    p.render();
    obj[key]=before;
    arm.feedback_ms+=100;
    p.render();
    aim(3000);
    p.render();
    assert.equal(p.calls.length,3,key+' cancels drive');
  }
  pointer();
  p.replies=['Another GEM request is in progress.'];
  aim(2400);
  await later(100);
  arm.feedback_ms+=100;p.render();
  assert.equal(p.calls.length,4,'No retry on failure');
  pointer();
  p.context.session='new';p.render();
  aim(2500);
  assert.equal(p.calls.length,4,'No gesture survives a session change');

  for (const owner of [false, true]) {
    p = panel(hw, owner);
    await p.unlock();
    assert.equal(p.$('follow-start').disabled, !owner);
    if (!owner) continue;
    p.$('follow-travel').value = '5';
    p.$('follow-start').onclick();
    hw.feedback_ms = 1100;
    await later(50);
    assert.deepEqual(p.calls.map(c => c.action), ['unlock', 'follow']);
    assert.equal(p.calls[1].feedback_ms, 1100, 'Follow waits for a fresh state after confirmation');
    assert.equal(p.calls[1].reverse.length, 0, 'Physical direction comes only from teaching');
    p.drag(2100);
    await later(10);
    assert.equal(p.calls[2].feedback_ms, 1100);
    assert.equal(p.calls[2].speed, 5, 'Hardware manual speed starts at the cap');
  }

  const servo = {...unit, torque: false, limits: {negative:null, positive:null, ready:false}};
  hw.sts.units = [servo];
  p = panel(hw);
  p.gem.scene_camera = true;
  p.scene = false;
  await p.unlock();
  const negative = p.button('Mark negative'), positive = p.button('Mark positive');
  assert(!negative.disabled && !positive.disabled, 'Teaching requires no camera or motor activation');
  assert(p.slider().disabled && p.$('follow-start').disabled);
  p.confirmed = false;
  negative.onclick();
  assert.equal(p.calls.length, 1, 'A mark must be confirmed');
  p.confirmed = true;
  p.replies = ['Another GEM request is in progress.'];
  negative.onclick();
  hw.feedback_ms = 1200;
  await later(130);
  assert.deepEqual(p.calls.map(c => c.action), ['unlock','teach'], 'Teaching never retries');
  assert.equal(p.calls[1].feedback_ms, 1200);
  assert.equal(p.calls[1].point, 'negative');
  assert.equal(p.calls[1].target, undefined, 'No browser position is supplied when marking');
  positive.onclick();
  servo.torque = true;
  hw.feedback_ms = 1300;
  await later(40);
  assert(negative.disabled && positive.disabled && !p.button('Release torque').disabled);
  assert.equal(p.calls.length, 2, 'Reject a torque change while marking');
  servo.torque = false;
  servo.moving = true;
  p.render();
  assert(negative.disabled, 'A moving encoder cannot be marked');
  servo.moving = false;
  servo.limits = limits;
  p.render();
  assert(p.slider().disabled && p.$('follow-start').disabled, 'Missing scene blocks motion even with limits');
  p.button('Clear limits').onclick();
  hw.feedback_ms = 1400;
  await later(40);
  assert.equal(p.calls.at(-1).action, 'clear_limits');
  p.scene = true;
  p.render();
  assert(!p.slider().disabled && !p.$('follow-start').disabled);
  hw.sts.units.push({...unit,id:2});
  p.render();
  assert(p.$('follow-start').disabled,'All connected servos need limits');
  hw.sts.units.pop();
  p.gem.active = true;
  p.render();
  assert(p.$('follow-start').disabled,'A simulator task blocks following');
  p.gem.active = false;
  hw.following = ['sts:1'];
  p.scene = false;
  p.render();
  await later(25);
  assert.equal(p.calls.at(-1).action, 'unfollow');
  assert.equal(p.stops[0].type, 'gem_stop');
  assert.equal(p.stops[0].run_id, 'arm');

  const motor = {...unit, id: 1, name: 'Shoulder pitch', model: 'GIM6010-8', turns: 1.3,
    position: 0, torque: false, low: -100, high: 300, limits: {ready:false}};
  const shoulder = {demo: false, feedback_ms: 1000, sts: idle,
    can: {connected:true, present:true, message:'', can_hold:true, units:[motor]}};
  p = panel(shoulder);
  await p.unlock();
  assert(p.button('Hold here').disabled, 'Cannot hold before teaching');
  motor.limits = {negative: 1, positive: 2, ready:true};
  p.render();
  assert(!p.button('Hold here').disabled);
  p.button('Hold here').onclick();
  shoulder.feedback_ms = 1100;
  await later(40);
  assert.equal(p.calls.at(-1).action, 'hold');
  assert.equal(p.calls.at(-1).speed, 5);
  assert.equal(p.calls.at(-1).feedback_ms, 1100);
  shoulder.can.active = motor.torque = true;
  shoulder.can.can_hold = false;
  p.render();
  assert(!p.slider().disabled);
  assert.equal(p.slider().min, -100);
  assert.equal(p.slider().max, 150, 'Intersect travel and taught CAN limits');

  const joint = p.$('motor-buses').find(e => e.className === 'motor-joint');
  const actual = joint.find(e => e.className === 'motor-actual');
  const info = joint.find(e => e.tag === 'small');
  assert(!p.button('Read J1 counts'));
  motor.turns = 0;
  motor.estimate_unavailable = true;
  shoulder.can.active = motor.torque = false;
  shoulder.can.node = 1;
  p.render();
  assert.equal(actual.textContent, 'Position unavailable');
  assert.match(info.textContent, /Direct count unavailable/);
  assert.doesNotMatch(info.textContent, /°\/s/);
  assert(p.button('Mark negative').disabled && p.button('Hold here').disabled);
  const read = p.button('Read J1 counts');
  assert(read && !read.disabled);
  const previous = p.calls.length;
  for (const [state,key,value] of [[shoulder.can,'node',2], [shoulder.can,'reading_counts',true],
    [shoulder.can,'connected',false], [motor,'issue','Fault'], [motor,'torque',true],
    [motor,'estimate_unavailable',false], [shoulder,'demo',true]]) {
    const old = state[key];
    state[key] = value;
    read.onclick();
    p.render();
    assert(read.hidden, key);
    state[key] = old;
  }
  p.render();
  assert.equal(p.calls.length, previous);
  assert(p.$('motor-buses').hidden, 'Leaving demo mode requires a new hardware unlock');
  await p.unlock();
  read.onclick();
  await later(20);
  assert.equal(p.calls.length, previous+2);
  assert.deepEqual([p.calls.at(-1).bus, p.calls.at(-1).action, p.calls.at(-1).id], ['can','read_counts',1]);
  shoulder.can.reading_counts = true;
  motor.shadow_count = 0;
  motor.count_in_cpr = 0;
  p.render();
  assert.match(info.textContent, /Direct count 0 ticks · Count in CPR 0/);
  motor.direct_deg = 45.01;
  p.render();
  assert.equal(actual.textContent, '45.01° from original rest');
  assert(p.slider().disabled && p.button('Hold here').disabled);
  delete motor.direct_deg;
  motor.shadow_count = -123;
  motor.count_in_cpr = 42;
  shoulder.can.active = motor.torque = shoulder.can.can_idle = true;
  p.render();
  assert.match(info.textContent, /Direct count -123 ticks · Count in CPR 42/);
  assert(p.slider().disabled && p.$('follow-start').disabled);
  assert(!p.button('Release torque').disabled);
  p.button('Release torque').onclick();
  await later(20);
  assert.equal(p.calls.at(-1).action, 'idle');

  p = panel(connected());
  p.confirmed = false;
  p.button('Release torque').onclick();
  await later(10);
  assert.equal(p.calls.length, 0, 'Releasing torque needs confirmation');
  p.confirmed = true;
  p.replies = ['Another GEM request is in progress.'];
  p.button('Release torque').onclick();
  await later(150);
  assert.deepEqual(p.calls.map(c => c.action), ['release', 'release'], 'A request the gateway refused is sent again');

  p = panel(connected());
  p.live = false;
  p.render();
  assert.equal(p.slider().disabled, true, 'Stale feedback disables motion');
  console.log('motor panel ok');
  process.exit(0);
})().catch(error => { console.error(error); process.exit(1); });
