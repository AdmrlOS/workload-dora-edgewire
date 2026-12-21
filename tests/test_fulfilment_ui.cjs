/* Exercise the dashboard's planning and execution boundary without a server. */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const script = new vm.Script(fs.readFileSync(__dirname + '/../www/fulfilment.js', 'utf8'));
const html = fs.readFileSync(__dirname + '/../www/index.html', 'utf8');
const previewInput = html.match(/<input\b[^>]*\bid="preview-first"[^>]*>/)?.[0];
assert(previewInput && !/\bchecked\b/.test(previewInput), 'Preview must be opt-in');
assert.match(html, /<button(?=[^>]*id="plan-order")(?=[^>]*type="submit")/);
const settle = () => new Promise(resolve => setImmediate(resolve));
const context = {boot: 'boot', session: 'operator', revision: 1};
const proposal = {id: '0123456789abcdef01234567', action: 'goal', goal: ['red', null, null, null],
                  title: 'Pack red', source: 'Local rules', ms: 1};

class Element {
  constructor() { this.value = ''; this.checked = this.disabled = this.hidden = false; }
  addEventListener(name, fn) { this['on' + name] = fn; }
  append() {}
  replaceChildren() {}
  setAttribute() {}
  focus() {}
  click() { if (!this.disabled && !this.hidden) this.onclick(); }
}

function dashboard() {
  const elements = new Map(), calls = [];
  const $ = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  $('order-text').value = 'Pack one red';
  $('challenge').value = 'miss';
  let reply, update;
  const gemPost = data => {
    calls.push({...data});
    if (data.op === 'plan') return new Promise(resolve => { reply = resolve; });
    return Promise.resolve({id: 'run-one'});
  };
  const assistant = {available: true, model: 'Qwen3', can_undo: true, history: []};
  const state = {
    $, window: {gemPost}, setInterval: fn => { update = fn; },
    document: {createElement: () => new Element(), body: {classList: {toggle() {}}}},
    current: {runtime: 'dora', healthy: true, arm: {model: 'gem', simulated: true},
              gem: {active: false, fulfilment: true, assistant}},
    boot: context.boot, session: context.session, owned: true, operatorBusy: false,
    blockScene: {revision: context.revision, slots: [0, 1, 2, 3], items: [{color: 'red', slot: null}]},
    latestFeedback: {}, demo: false, held: false, ballReset: false, datagramConfig: null,
    simulationLive: () => state.current.arm.simulated && state.current.healthy,
  };
  script.runInNewContext(state);
  const submit = () => $('packing-form').onsubmit({preventDefault() {}});
  const answer = async result => {
    assert.equal(calls[0]?.op, 'plan');
    reply(result);
    await settle();
  };
  return {$, state, calls, assistant, update, submit, answer};
}

(async () => {
  const stats = dashboard(), read = id => stats.$('stat-' + id).textContent;
  assert.equal(read('decode'), '—');
  assert.equal(read('gpu'), '—');
  stats.assistant.last_llm = {decode_tps: 11.29, prompt_tps: 20.01, prompt_tokens: 37,
    cached_tokens: 510, generated_tokens: 5, prompt_ms: 1849, decode_ms: 354.3, ms: 2220};
  stats.assistant.llm_calls = 1;
  stats.assistant.history = [{source: 'Local rules', ms: 0}];
  stats.state.current.topics = {'arm/feedback': {fresh: true, hz: 199.83}};
  Object.assign(stats.state.current.gem, {load: 0, resources: {memory_mib: 1536, limit_mib: null, cpu_pct: 145},
    order: {completed: 2, vision: {device: 'Orin', ms: 41.2}}});
  stats.update();
  assert.equal(read('decode'), '11.3 tok/s');
  assert.equal(read('prefill'), '20.0 tok/s');
  assert.equal(read('llm-time'), '2.22 s');
  assert.equal(read('source'), 'Local rules');
  assert.equal(read('plan-ms'), '0 ms');
  assert.equal(read('cache'), '510');
  assert.equal(read('out'), '5');
  assert.equal(read('vision'), '41.2 ms');
  assert.equal(read('gpu'), '0.0%');
  assert.equal(read('feedback'), '199.8 Hz');
  assert.equal(read('cpu'), '1.45 cores');
  assert.equal(read('memory'), '1.50 GiB');
  assert.equal(read('limit'), '—');
  stats.state.current.healthy = false;
  stats.update();
  for (const key of ['cpu', 'memory', 'feedback', 'gpu']) assert.equal(read(key), '—');
  stats.state.current.healthy = true;
  stats.state.blockScene.revision++;
  stats.assistant.last_llm = null;
  stats.assistant.llm_calls = 0;
  stats.update();
  assert.equal(read('decode'), '—');
  assert.equal(read('calls'), '0');

  const direct = dashboard();
  assert.match(direct.$('plan-order').textContent, /Run/);
  direct.$('force-llm').checked = true;
  direct.submit();
  direct.submit();
  assert.deepEqual(direct.calls, [{...context, op: 'plan', instruction: 'Pack one red', force_llm: true}]);
  await direct.answer(proposal);
  const execute = {...context, op: 'execute', id: proposal.id, challenge: 'miss'};
  assert.deepEqual(direct.calls.slice(1), [execute]);

  for (const [button, action] of [['empty-tray', 'goal'], ['undo-order', 'undo']]) {
    const ui = dashboard();
    ui.state.blockScene.items[0].slot = 0;
    ui.update();
    ui.$(button).click();
    await ui.answer({...proposal, action, goal: [null, null, null, null]});
    assert.deepEqual(ui.calls.slice(1), [execute], button);
  }

  for (const action of ['observe', 'decline', 'goal']) {
    const ui = dashboard();
    if (action === 'observe') ui.$('observe-tray').click();
    else ui.submit();
    await ui.answer({action, id: null, title: 'No change needed', source: 'Local rules'});
    assert.equal(ui.calls.length, 1, action);
  }

  for (const invalid of [{action: 'observe'}, {id: 123}, {goal: ['red']}, {goal: ['purple', null, null, null]}]) {
    const ui = dashboard();
    ui.submit();
    await ui.answer({...proposal, ...invalid});
    assert.equal(ui.calls.length, 1, 'An unexpected plan must leave the arm still');
  }

  for (const change of [s => s.session = 'new viewer', s => s.boot = 'restarted',
                        s => s.blockScene.revision++, s => s.current.arm.simulated = false,
                        s => s.current.healthy = false, s => s.owned = false,
                        s => s.current.gem.active = true, s => s.latestFeedback.stop_latched = true]) {
    const ui = dashboard();
    ui.submit();
    change(ui.state);
    ui.update();
    await ui.answer(proposal);
    assert.equal(ui.calls.length, 1, 'Prevent a stale execution after ' + change);
  }

  const viewer = dashboard();
  viewer.assistant.proposal = proposal;
  viewer.update();
  await settle();
  assert.deepEqual(viewer.calls, [], 'A proposal from telemetry must never trigger a run');

  const edited = dashboard();
  edited.submit();
  edited.$('order-text').value = 'Actually, pack blue';
  await edited.answer(proposal);
  assert.equal(edited.calls.length, 1);

  const preview = dashboard();
  const checkbox = preview.$('preview-first');
  checkbox.checked = true;
  checkbox.onchange();
  preview.submit();
  await preview.answer(proposal);
  assert.equal(preview.calls.length, 1);
  preview.$('run-order').click();
  await settle();
  assert.deepEqual(preview.calls.slice(1), [execute]);
  console.log('Fulfilment UI passed single-submit, preview, shortcuts and stale request checks.');
})().catch(error => { console.error(error); process.exitCode = 1; });
