'use strict';

// Operator-side setup for one read-only GEM observation. Calibration belongs
// to the observation adapter. Never write to a motor, simulator or CLI here.
(() => {
  const root = document.getElementById('gemHandoff');
  if (!root) return;
  const axes = ['Shoulder pitch', 'Shoulder roll', 'Upper arm twist', 'Elbow',
    'Forearm twist', 'Wrist pitch', 'Wrist roll'];
  const order = [...axes.map((_, i) => 'joint_' + (i+1) + '.pos'), 'gripper.pos'];
  const cameras = ['head', 'wrist'];
  const dashboard = typeof feeds !== 'undefined';
  const equipment = {head: 'EMEET C950', wrist: 'OV5693'};
  const models = {act: 'ACT', xvla: 'X-VLA'};
  // Both models share the original observation profile and native units.
  const version = 'gem-act-shadow-v1';
  const id = name => root.querySelector('#gh-' + name);
  const usb = () => dashboard && id('source').value !== 'forwarded';
  const livePose = () => dashboard && id('source').value === 'usb';
  const button = (key, text, primary = false) =>
    '<button type="button" id="gh-' + key + '" class="' + (primary ? 'primary' : 'quiet') + '">' + text + '</button>';

  root.innerHTML = `
    <details class="joint-details" id="gh-setup">
      <summary><span>PREVIEW ONLY</span>Test ACT or X-VLA with real cameras</summary>
      <p class="note">Take one pair of images with the arm stationary. The Jetson can predict a pose without moving the arm.</p>
      <div id="gh-columns">
        <div>
          <p class="eyebrow">01 / Observation</p>
          <label id="gh-source-label">Cameras and pose
            <select id="gh-source">
              <option value="usb">USB cameras and live encoders</option>
              <option value="manual">USB cameras and typed pose</option>
              <option value="forwarded">Forwarded MJPEG URLs and typed pose</option>
            </select>
          </label>
          <p class="note" id="gh-usb">Use the live scene and PincOpen wrist views. Preview takes a 640 × 480 centre crop from each view. The cameras are not synchronised.</p>
          <div id="gh-forwarded">
            ${cameras.map(name => `<label>${name === 'head' ? 'Scene' : 'Wrist'} · ${equipment[name]}
              <input id="gh-${name}" type="text" autocomplete="off" spellcheck="false" placeholder="Camera URL"></label>`).join('')}
            <p class="note">Use two .mjpg or .mjpeg feeds at 640 × 480 and 30 fps. Changing dashboard feeds reloads the page.</p>
            <div class="view-modes">${button('apply', 'Use MJPEG feeds')}${button('virtual', 'Restore virtual')}${button('auto', 'Auto cameras')}</div>
          </div>
          <details id="gh-map">
            <summary>Joint directions and offsets</summary>
            <p class="note">Model angle = direction × measured degrees + offset. Start with your calibrated follower readings. The defaults assume matching axes.</p>
            <div class="table-wrap"><table>
              <thead><tr><th>GEM axis</th><th>Direction</th><th>Offset °</th></tr></thead>
              <tbody>${axes.map((label, i) => `<tr>
                <td>J${i+1} · ${label}</td>
                <td><select id="gh-sign${i}" aria-label="${label} direction"><option value="1">+1</option><option value="-1">−1</option></select></td>
                <td><input type="number" id="gh-offset${i}" aria-label="${label} offset in degrees" min="-360" max="360" step="any" value="0"></td>
              </tr>`).join('')}</tbody>
            </table></div>
            <p class="note">PincOpen readings at model endpoints. Reverse the values for a reversed gripper.</p>
            <div class="xyz"><label>At 0%<input type="number" id="gh-zero" min="0" max="100" step="any" value="0"></label>
              <label>At 100%<input type="number" id="gh-full" min="0" max="100" step="any" value="100"></label></div>
          </details>
          <div class="view-modes">${button('save', 'Export profile')}${button('load', 'Import profile')}
            <input type="file" id="gh-file" accept=".json,application/json" hidden></div>
          <p class="note">The profile saves camera URLs and observation mapping. It excludes images, readings and motor settings.</p>
        </div>
        <div>
          <p class="eyebrow">02 / Measured pose</p>
          <label>Shadow model on Jetson
            <select id="gh-model">
              <option value="act">ACT · 100 steps</option>
              <option value="xvla">X-VLA · 30 steps</option>
            </select>
          </label>
          <p class="note">Both models predict at 30 Hz. X-VLA uses the fixed instruction “stack blocks three”. Only the first prediction is shown.</p>
          <label for="gh-sample">J1–J7 in degrees · gripper 0–100</label>
          <textarea id="gh-sample" spellcheck="false" autocomplete="off" rows="3" maxlength="4096" placeholder="Paste eight numbers or a named LeRobot observation"></textarea>
          <p class="note" id="gh-pose-help"></p>
          <div class="view-modes">${button('preview', 'Preview real pair', true)}${button('clear', 'Clear sample')}</div>
          <div id="gh-review" hidden>
            <div id="gh-pair">${cameras.map(name => `<div><canvas id="gh-${name}-image" width="640" height="480" aria-label="${name} snapshot"></canvas><span class="eyebrow">${name === 'head' ? 'Scene' : 'Wrist'}</span></div>`).join('')}</div>
            <p class="note" id="gh-mapped"></p>
            <label><input type="checkbox" id="gh-confirm" autocomplete="off"> I verified the pose, calibration and both views. Send this sample only to the connected Jetson.</label>
            <div class="view-modes">${button('predict', 'Predict once on Jetson', true)}</div>
          </div>
          <div id="gh-result" hidden></div>
        </div>
      </div>
      <p role="status" aria-live="polite" id="gh-status" class="note"></p>
    </details>`;

  // Keep the dashboard's fonts and control styles. Fit either a sidebar or
  // the full policy strip, without inserting an inline stylesheet under CSP.
  const style = (selector, props) => root.querySelectorAll(selector).forEach(el => Object.assign(el.style, props));
  style('#gh-columns', {display:'grid', gridTemplateColumns:'repeat(auto-fit, minmax(min(100%, 320px), 1fr))', gap:'16px 28px'});
  style('#gh-columns > div', {minWidth:'0', fontSize:'12px'});
  style('label', {display:'block', marginBottom:'7px'});
  style('.view-modes', {flexWrap:'wrap', marginTop:'10px'});
  style('.view-modes button', {fontSize:'12px', padding:'7px 11px', minHeight:'35px'});
  style('input:not([type=checkbox]), textarea, select', {width:'100%', minWidth:'0', font:'12px var(--mono)',
    background:'var(--paper)', color:'var(--ink)', padding:'7px', border:'1px solid var(--rule)', marginTop:'4px'});
  style('td select', {width:'auto'});
  style('input[type=checkbox]', {accentColor:'var(--blue)', verticalAlign:'middle'});
  style('textarea', {resize:'vertical'});
  style('th, td', {padding:'4px'});
  style('td input', {maxWidth:'84px'});
  style('#gh-map', {borderTop:'1px solid var(--rule)', paddingTop:'10px'});
  style('#gh-pair', {display:'grid', gridTemplateColumns:'1fr 1fr', gap:'8px', marginTop:'12px'});
  style('#gh-pair canvas', {display:'block', width:'100%', height:'auto', background:'var(--navy)'});
  style('#gh-mapped, #gh-result', {font:'11px/1.6 var(--mono)', overflowWrap:'anywhere'});
  style('#gh-result', {marginTop:'12px', padding:'10px', borderLeft:'3px solid var(--blue)', background:'var(--paper)'});
  style('#gh-status', {fontSize:'12px', marginBottom:'0'});

  let staged = null, generation = 0, busy = false;
  const status = (message, problem = false) => {
    id('status').textContent = message;
    id('status').style.color = problem ? '#a13b30' : 'var(--blue)';
  };
  function invalidate() {
    generation++;
    staged = null;
    id('review').hidden = id('result').hidden = true;
    id('result').textContent = id('mapped').textContent = '';
    id('confirm').checked = false;
    id('predict').disabled = true;
    for (const name of cameras) id(name+'-image').getContext('2d').clearRect(0,0,640,480);
    status('');
  }
  root.addEventListener('input', event => {
    if (event.target !== id('confirm') && event.target !== id('file')) invalidate();
  });
  // Typing a pose must never jog the arm. Escape still reaches Stop & hold.
  root.addEventListener('keydown', event => { if (event.key !== 'Escape') event.stopPropagation(); });
  id('clear').onclick = () => { id('sample').value = ''; invalidate(); };
  id('confirm').onchange = () => { id('predict').disabled = !staged || busy || !id('confirm').checked; };
  id('predict').disabled = true;

  function requireValue(ok, message) {
    if (!ok) throw Error(message);
  }
  const inRange = (v, min, max) => Number.isFinite(v) && v >= min && v <= max;
  function checkProfile(p) {
    requireValue(p?.version === version && JSON.stringify(p.order) === JSON.stringify(order),
      'Choose a GEM observation profile with all eight axes in order.');
    requireValue(Array.isArray(p.signs) && p.signs.length === 7 && p.signs.every(x => x === 1 || x === -1) &&
      Array.isArray(p.offsets_deg) && p.offsets_deg.length === 7 && p.offsets_deg.every(x=>inRange(x,-360,360)),
      'Check the seven directions and degree offsets.');
    const g = p.gripper;
    requireValue(inRange(g?.at_zero,0,100) && inRange(g?.at_hundred,0,100) && g.at_zero !== g.at_hundred,
      'Gripper endpoints must be distinct readings from 0 to 100.');
    for (const name of cameras) {
      const camera = p.cameras?.[name];
      requireValue(camera?.width === 640 && camera.height === 480 && camera.fps === 30 &&
        camera.model === equipment[name], 'This profile requires the GEM camera mapping at 640 × 480 and 30 fps.');
      requireValue(typeof camera.url === 'string' && (!camera.url || CameraFeed.prototype.streamURL(camera.url)),
        'Use a loopback or same-origin MJPEG path without credentials for the '+name+' camera.');
    }
    if (p.cameras.head.url && p.cameras.wrist.url) {
      requireValue(CameraFeed.prototype.streamURL(p.cameras.head.url) !== CameraFeed.prototype.streamURL(p.cameras.wrist.url),
        'Assign a different feed to each camera.');
    }
    return p;
  }
  function profile() {
    const mapping = {};
    for (const name of cameras) mapping[name] = {model:equipment[name], width:640, height:480, fps:30,
      url:usb() ? '' : id(name).value.trim()};
    return checkProfile({version, order, cameras:mapping, signs:axes.map((_,i)=>Number(id('sign'+i).value)),
      offsets_deg:axes.map((_,i)=>id('offset'+i).valueAsNumber),
      gripper:{at_zero:id('zero').valueAsNumber, at_hundred:id('full').valueAsNumber}});
  }
  function restore(p) {
    checkProfile(p);
    invalidate();
    for (const name of cameras) id(name).value = p.cameras[name].url;
    id('source').value = dashboard && cameras.every(name => !p.cameras[name].url) ? 'usb' : 'forwarded';
    showSource();
    axes.forEach((_,i) => { id('sign'+i).value = p.signs[i]; id('offset'+i).value = p.offsets_deg[i]; });
    id('zero').value = p.gripper.at_zero;
    id('full').value = p.gripper.at_hundred;
  }

  const query = new URLSearchParams(location.search);
  function showSource() {
    const managed = window.teleop?.live;
    if (managed) id('source').value = 'usb';
    id('source-label').hidden = !dashboard || !!managed;
    id('usb').hidden = !usb();
    id('forwarded').hidden = usb();
    const sample = id('sample');
    if (sample.readOnly && !livePose()) sample.value = '';
    sample.readOnly = livePose();
    sample.placeholder = livePose() ? 'Preview to read the arm' : 'Paste eight numbers or a named LeRobot observation';
    id('pose-help').textContent = livePose()
      ? 'Preview reads all seven encoders and the jaw gap. A 60 mm opening maps to 100%. Review directions and offsets before sending.'
      : 'Use joint_1.pos through joint_7.pos, then gripper.pos. Supply all eight measured values.';
  }
  id('source').value = dashboard && !cameras.some(name => query.has(name)) ? 'usb' : 'forwarded';
  window.useLiveObservation = () => {
    invalidate();
    showSource();
  };
  id('source').onchange = showSource;
  showSource();
  id('head').value = query.get('head') ?? 'http://127.0.0.1:18083/stream.mjpg';
  id('wrist').value = query.get('wrist') ?? 'http://127.0.0.1:18082/stream.mjpg';
  try {
    const saved = sessionStorage.getItem(version);
    sessionStorage.removeItem(version);
    if (saved) {
      const p = checkProfile(JSON.parse(saved));
      if (cameras.every(name => (query.get(name)||'') === p.cameras[name].url)) {
        restore(p);
        id('setup').open = true;
      }
    }
  } catch { /* Session storage is optional. */ }

  function swap(mode) {
    if (window.teleop?.live) return;
    const url = new URL(location.href);
    const p = mode === 'apply' ? profile() : null;
    if (mode === 'auto' || p?.cameras.head.url) url.searchParams.delete('scene');
    else url.searchParams.set('scene', 'virtual');
    for (const name of cameras) {
      if (p?.cameras[name].url) url.searchParams.set(name, p.cameras[name].url);
      else url.searchParams.delete(name);
    }
    invalidate();
    try {
      if (p) sessionStorage.setItem(version, JSON.stringify(p));
    } catch { /* No readings are persisted, even when storage is available. */ }
    url.hash = 'gemHandoff';
    location.assign(url.href);
  }

  const action = (key, handler) => {
    id(key).onclick = async () => {
      try { await handler(); } catch (error) { status(error.message, true); }
    };
  };
  for (const mode of ['apply','virtual','auto']) action(mode, () => swap(mode));
  action('save', () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(profile(), null, 2)+'\n'], {type:'application/json'}));
    const link = document.createElement('a');
    link.download = 'gem-act-profile.json';
    link.href = url;
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url), 1000);
    status('Profile exported. The measured pose and camera images stay out of the file.');
  });
  action('load', () => id('file').click());
  id('file').onchange = async () => {
    const file = id('file').files[0];
    if (!file) return;
    invalidate();
    try {
      requireValue(file.size <= 32768, 'Choose a profile under 32 KB.');
      restore(JSON.parse(await file.text()));
      status('Profile loaded. Review the calibration and camera URLs before using them.');
    } catch (error) {
      status(error instanceof SyntaxError ? 'The profile must be valid JSON.' : error.message, true);
    } finally { id('file').value = ''; }
  };

  function measured(p) {
    const text = id('sample').value.trim();
    let value;
    try {
      value = /^[\[{]/.test(text) ? JSON.parse(text) : text.split(/[\s,]+/).map(x=>x ? Number(x) : NaN);
    } catch { throw Error('Check the format of your joint readings.'); }
    const values = Array.isArray(value) ? value : order.map(key=>value?.[key]);
    requireValue(values.length===8 && values.every(Number.isFinite),
      'Enter all eight measured readings, in joint order or as named LeRobot JSON.');
    const angles = p.signs.map((sign,i) => sign*values[i] + p.offsets_deg[i]);
    requireValue(angles.every(v=>inRange(v,-180,180)), 'Check the units, signs and offsets. Enter calibrated degrees from −180 to 180.');
    const g = p.gripper;
    const opening = 100*(values[7]-g.at_zero)/(g.at_hundred-g.at_zero);
    requireValue(inRange(opening,0,100), 'The gripper reading falls outside the calibrated range.');
    return [...angles, opening];
  }
  function display(q) {
    return q.slice(0,7).map(v=>v.toFixed(1)+'°').join('  ')+'  ·  '+q[7].toFixed(1)+'%';
  }

  function liveSession() {
    if (datagramConfig?.auth_mode !== 'local' || datagramConfig.development_udp ||
        routeFrame?.mode !== 'webtransport-edgewire' || !routeFrame.authenticated ||
        !routeFrame.forward_running || !(performance.now()-routeAt < 1500) ||
        !session || !boot || !simulationLive()) return null;
    return JSON.stringify([datagramConfig.device_id, boot, session]);
  }

  // Both policies use degrees and a 0–100 opening. The mirror has already
  // converted the PincOpen crank encoder into pad separation (0–60 mm).
  function readArm() {
    const arm = current?.gem?.arm, mirror = arm?.mirror, state = mirror?.state;
    requireValue(arm?.admiral && arm.demo === false && mirror?.running && state &&
      ['mirroring','holding'].includes(state.phase) && !state.note && !state.gesture &&
      Number.isSafeInteger(state.sampled_ms) && inRange(arm.feedback_ms-state.sampled_ms,0,249) &&
      Array.isArray(state.actual) && state.actual.length === 7 && state.actual.every(Number.isFinite) &&
      inRange(state.gap_mm,0,60), window.teleop?.live ? 'Preview needs live encoders. Wait for the arm to hold still after manual control.' :
        'Wait for fresh physical encoder readings or choose a typed pose.');
    return state;
  }

  async function capturePose(scope, pending) {
    const first = readArm(), deadline = performance.now()+600;
    // A fresh simulator tick alone does not establish that hardware feedback
    // is advancing. Check a second encoder report from the same viewer.
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, 25));
      if (pending !== generation) return;
      requireValue(scope === liveSession(), 'The Admiral session changed. Preview again.');
      requireValue(performance.now() < deadline, 'Wait for fresh physical encoder readings.');
      const next = readArm();
      if (next.sampled_ms <= first.sampled_ms) continue;
      requireValue(next.actual.every((value,i) => Math.abs(value-first.actual[i]) <= .5) &&
        Math.abs(next.gap_mm-first.gap_mm) <= .5, 'Wait for the arm to stop before capturing the camera pair.');
      const percent = Number((100*next.gap_mm/60).toFixed(2));
      id('sample').value = [...next.actual, percent].join(' ');
      return;
    }
  }

  // Copy the two current USB frames in the same browser turn. Never open a
  // second stream or substitute a simulator renderer for either missing view.
  function usbFrames() {
    const arm = current?.gem?.arm;
    requireValue(!current?.gem?.active && !held && !window.teleop?.engaged && !arm?.mirror?.state?.gesture &&
      !['joining','parking','manual'].includes(arm?.mirror?.state?.phase) &&
      ![arm?.sts, arm?.can].some(bus=>bus?.units?.some(unit=>unit.moving)),
      'Wait for the arm to stop before capturing the camera pair.');
    const frames = cameras.map(name => {
      const feed = feeds[name];
      requireValue(feed?.sceneLive() && feed.scene?.width && feed.scene?.height &&
        inRange(performance.now()-feed.sceneReceived,0,500),
        'Wait for a live USB '+(name === 'head' ? 'scene' : 'wrist')+' camera.');
      return feed.scene;
    });
    requireValue(frames[0] !== frames[1], 'Two distinct USB cameras are required.');
    return frames;
  }

  function drawSnapshot(canvas, source) {
    // Keep the model's 4:3 aspect ratio when the UVC stream is widescreen.
    const w = source.naturalWidth || source.width, h = source.naturalHeight || source.height;
    const width = Math.min(w,h*4/3), height = Math.min(h,w*3/4);
    canvas.getContext('2d').drawImage(source,(w-width)/2,(h-height)/2,width,height,0,0,640,480);
  }

  // A fresh, anonymous image is needed to copy pixels from a forwarded origin.
  // Display-only <img> elements, stale canvases and virtual feeds are never read.
  function loadCamera(name, image, source) {
    return new Promise((resolve, reject) => {
      const clear = () => {
        clearInterval(timer);
        image.onload = image.onerror = null;
      };
      const fail = () => {
        clear();
        reject(Error('Cannot capture '+name+'. Check the forward and allow CORS for '+location.origin+'.'));
      };
      const until = performance.now()+6000;
      const check = () => {
        if (image.naturalWidth && image.naturalHeight) {
          clear();
          if (image.naturalWidth !== 640 || image.naturalHeight !== 480) {
            reject(Error('Set the '+name+' feed to 640 × 480 before capturing.'));
          } else resolve();
        } else if (performance.now() > until) fail();
      };
      const timer = setInterval(check, 50);
      image.crossOrigin = 'anonymous';
      image.referrerPolicy = 'no-referrer';
      image.onload = check;
      image.onerror = fail;
      image.src = source;
    });
  }
  action('preview', async () => {
    if (busy) return;
    invalidate();
    const p = profile(), model = id('model').value;
    requireValue(Object.hasOwn(models, model), 'Select ACT or X-VLA.');
    const native = usb(), scope = native ? liveSession() : null;
    if (native) requireValue(scope, 'Use the signed-in EdgeWire gateway (make run) for a verified Admiral session.');
    else requireValue(cameras.every(name=>p.cameras[name].url), 'Both real camera feeds are required.');
    const pending = generation;
    let images;
    busy = id('preview').disabled = true;
    status('Reading both cameras locally…');
    try {
      if (livePose()) {
        id('sample').value = '';
        await capturePose(scope, pending);
        if (pending !== generation) return;
      }
      const positions = measured(p);
      images = native ? usbFrames() : cameras.map(()=>new Image());
      if (!native) await Promise.all(cameras.map((name,i)=>loadCamera(name,images[i],p.cameras[name].url)));
      if (pending !== generation) return;
      const pair = {model, positions};
      for (const [i,name] of cameras.entries()) {
        const canvas = id(name+'-image');
        drawSnapshot(canvas, images[i]);
        pair[name] = canvas.toDataURL('image/jpeg', .9).split(',')[1];
        requireValue(pair[name], 'No frame available from '+name+'.');
      }
      staged = {pair, scope};
      id('mapped').textContent = models[model]+' input · '+display(positions);
      id('review').hidden = false;
      status('Local preview only. Review the two images before sending.');
    } finally {
      if (!native) images?.forEach(image=>image.removeAttribute('src'));
      busy = id('preview').disabled = false;
    }
  });
  action('predict', async () => {
    if (busy || !staged || !id('confirm').checked) return;
    requireValue(typeof window.gemShadowPredict === 'function', 'Connect to the Jetson for this prediction.');
    if (staged.scope && staged.scope !== liveSession()) {
      invalidate();
      throw Error('The Admiral session changed. Preview the camera pair again.');
    }
    const request = staged.pair, pending = generation;
    staged = null;
    id('confirm').checked = false;
    busy = id('preview').disabled = id('predict').disabled = true;
    status('Waiting for '+models[request.model]+' on the Jetson…');
    try {
      const result = await window.gemShadowPredict(request);
      if (pending !== generation) return;
      requireValue(Array.isArray(result?.target) && result.target.length===8 && result.target.every(Number.isFinite),
        'The Jetson did not return an eight-value prediction.');
      id('result').textContent = models[request.model]+' prediction · '+display(result.target);
      id('result').hidden = false;
      status('One prediction received. No motion command was sent.');
    } finally {
      busy = id('preview').disabled = false;
      if (pending===generation) id('review').hidden = true;
    }
  });
})();
