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
  constructor() { this.textContent = ''; this.value = ''; this.checked = this.disabled = this.hidden = false; }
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
    navigator: {mediaDevices: {}}, btoa, performance,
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
  Object.assign(stats.state.current.gem, {voice: {stt_model: 'Whisper base.en', tts_voice: 'Kokoro Heart',
    stt_runtime: 'local GPU', tts_available: false}, models: ['act'],
    perf: {whisper: {calls: 3, ms: 212.4, p50: 190, rate: 14.2}},
    pipeline: {listen: {by: 'Whisper base.en', status: 'done', ms: 212.4, n: 1},
               see: {by: 'CPU', status: 'done', ms: 90, n: 3}, move: {by: 'IK', status: 'active', ms: 0, n: 1}}});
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
  const text = id => stats.$(id).textContent;
  assert.deepEqual(['on', 'calls', 'ms', 'p50', 'rate'].map(k => text('perf-whisper-' + k)),
    ['local GPU', '3', '212 ms', '190 ms', '14.2× real time']);
  assert.deepEqual([text('perf-act-on'), text('perf-xvla-on'), text('perf-kokoro-ms')], ['Standby', 'Not installed', '—']);
  assert.deepEqual([text('pipe-see-ms'), text('pipe-move-ms'), text('pipe-reply-ms')], ['3 in 90.0 ms', 'Running', '']);
  assert.match(stats.$('pipe-move').className, /active/);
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

  const chaos = dashboard();
  chaos.$('voice-speak').checked = true;
  chaos.state.current.gem.voice = {tts_available: true};
  chaos.submit();
  await chaos.answer({...proposal, action: 'chaos', turn: 'abc', goal: [null, null, null, null], title: 'Unleash chaos'});
  await settle();
  assert.deepEqual(chaos.calls.slice(1), [execute, {...context, op: 'speak', turn: 'abc', text: 'Unleash chaos'}]);
  // The result is announced once, only after this viewer's own run ends.
  const gem = chaos.state.current.gem;
  Object.assign(gem, {active: true, kind: 'pack', run_id: 'run-one', order: {status: 'running', stunt: 'chaos'}});
  chaos.update();
  Object.assign(gem, {active: false, order: {status: 'complete', stunt: 'chaos'}});
  chaos.update(); chaos.update();
  await settle();
  assert.deepEqual(chaos.calls.slice(3), [{...context, op: 'speak', turn: 'abc', text: 'Unleash chaos', done: true}]);
  chaos.state.blockScene.items[0].broken = 2;
  chaos.$('order-text').value = 'clean up';
  chaos.update();
  assert(!chaos.$('plan-order').disabled && !chaos.$('shuffle-blocks').disabled && chaos.$('observe-tray').disabled,
    'Smashed blocks allow a typed clean up or a shuffle');

  for (const review of [false, true]) {
    const tidy = dashboard();
    tidy.$('preview-first').checked = review;
    tidy.submit();
    await tidy.answer({action: 'shuffle', id: null, turn: 'abc', title: 'Restock the bench'});
    assert.deepEqual(tidy.calls.slice(1), review ? [] : [{...context, op: 'scene', action: 'shuffle'}]);
  }

  // The mic stops itself: a pause ends the clip, a pause between words does not.
  const listen = async levels => {
    const ui = dashboard(), v = ui.state.current.gem.voice = {stt_available: true};
    let node, closed = 0;
    ui.state.navigator.mediaDevices.getUserMedia = async () => ({getTracks: () => []});
    ui.state.window.AudioContext = class {
      sampleRate = 40960;
      createMediaStreamSource() { return {connect() {}, disconnect() {}}; }
      createScriptProcessor() { return node = {connect() {}, disconnect() {}}; }
      async close() { closed++; }
    };
    ui.update();
    await ui.$('voice-btn').onclick();
    let heard = 0;
    for (const level of levels) {
      if (closed) break;
      heard++;
      node.onaudioprocess({inputBuffer: {getChannelData: () => new Float32Array(4096).fill(level)}});
      await settle();
    }
    return {seconds: heard / 10, closed, sent: ui.calls.filter(c => c.op === 'transcribe').length};
  };
  const blocks = (n, level) => Array(n).fill(level);
  assert.deepEqual(await listen([...blocks(5, .003), ...blocks(8, .1), ...blocks(6, .003), ...blocks(8, .1), ...blocks(40, .003)]),
    {seconds: 3.9, closed: 1, sent: 1});
  assert.deepEqual(await listen(blocks(120, .003)), {seconds: 8.1, closed: 1, sent: 0});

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
