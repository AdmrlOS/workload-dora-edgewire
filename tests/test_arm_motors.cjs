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

function panel(arm) {
  const elements = {}, calls = [], timers = [];
  const page = {
    $: id => elements[id] ??= new Element(), calls, replies: [], confirmed: true, live: true,
    gemPost: data => { calls.push(data); const next = page.replies.shift(); return next ? Promise.reject(new Error(next)) : Promise.resolve({}); },
  };
  script.runInNewContext({
    $: page.$, window: {gemPost: page.gemPost}, crypto, performance, setTimeout, boot: 'boot',
    current: {gem: {arm}}, setInterval: fn => timers.push(fn), addEventListener() {},
    confirm: () => page.confirmed, simulationLive: () => page.live,
    document: {hidden: false, createElement: tag => new Element(tag), addEventListener() {}},
  });
  page.render = () => timers.forEach(fn => fn());
  page.button = text => page.$('motor-buses').find(e => e.tag === 'button' && e.textContent === text && !e.hidden);
  page.slider = () => page.$('motor-buses').find(e => e.className === 'motor-joint').find(e => e.tag === 'input');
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
