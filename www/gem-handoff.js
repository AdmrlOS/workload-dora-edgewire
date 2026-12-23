'use strict';

// Operator-side setup for one read-only GEM observation. Calibration belongs
// to the observation adapter. Never write to a motor, simulator or CLI here.
(() => {
  const root = document.getElementById('gemHandoff');
  if (!root) return;
  const axes = ['Shoulder pitch', 'Shoulder roll', 'Upper arm twist', 'Elbow',
    'Forearm twist', 'Wrist pitch', 'Wrist roll'];
  const order = [...axes.map((_, i) => 'joint_' + (i+1) + '.pos'), 'gripper.pos'];
  const feeds = ['head', 'wrist'];
  const equipment = {head: 'EMEET C950', wrist: 'OV5693'};
  const models = {act: 'ACT', xvla: 'X-VLA'};
  // Both models share the original observation profile and native units.
  const version = 'gem-act-shadow-v1';
  const id = name => root.querySelector('#gh-' + name);
  const button = (key, text, primary = false) =>
    '<button type="button" id="gh-' + key + '" class="' + (primary ? 'primary' : 'quiet') + '">' + text + '</button>';

  root.innerHTML = `
    <details class="joint-details" id="gh-setup">
      <summary><span>SHADOW ONLY</span>Physical GEM setup</summary>
      <p class="note">Test ACT or X-VLA with one stationary pose from your arm. A prediction here sends no motor commands.</p>
      <div id="gh-columns">
        <div>
          <p class="eyebrow">01 / Camera mapping</p>
          ${feeds.map(name => `<label>${name === 'head' ? 'Bench' : 'Wrist'} · ${equipment[name]}
            <input id="gh-${name}" type="text" autocomplete="off" spellcheck="false" placeholder="Virtual"></label>`).join('')}
          <div class="view-modes">${button('apply', 'Use MJPEG feeds')}${button('virtual', 'Restore virtual')}${button('auto', 'Auto camera')}</div>
          <p class="note">Use forwarded .mjpg or .mjpeg URLs. Blank feeds stay virtual. Auto camera uses the device’s scene camera when available and a virtual wrist. Changing feeds reloads the dashboard.</p>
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
          <p class="note">Use joint_1.pos through joint_7.pos, then gripper.pos. Keep the arm stationary while capturing both 640 × 480 feeds at 30 fps. Browser captures have no hardware time sync.</p>
          <div class="view-modes">${button('preview', 'Preview real pair', true)}${button('clear', 'Clear sample')}</div>
          <div id="gh-review" hidden>
            <div id="gh-pair">${feeds.map(name => `<div><canvas id="gh-${name}-image" width="640" height="480" aria-label="${name} snapshot"></canvas><span class="eyebrow">${name}</span></div>`).join('')}</div>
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
    for (const name of feeds) id(name+'-image').getContext('2d').clearRect(0,0,640,480);
    status('');
  }
  root.addEventListener('input', event => {
    if (event.target !== id('confirm') && event.target !== id('file')) invalidate();
  });
  // Operator shortcuts elsewhere on the page must not react to setup keys.
  root.addEventListener('keydown', event => event.stopPropagation());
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
    for (const name of feeds) {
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
    const cameras = {};
    for (const name of feeds) cameras[name] = {model:equipment[name], width:640, height:480, fps:30, url:id(name).value.trim()};
    return checkProfile({version, order, cameras, signs:axes.map((_,i)=>Number(id('sign'+i).value)),
      offsets_deg:axes.map((_,i)=>id('offset'+i).valueAsNumber),
      gripper:{at_zero:id('zero').valueAsNumber, at_hundred:id('full').valueAsNumber}});
  }
  function restore(p) {
    checkProfile(p);
    invalidate();
    for (const name of feeds) id(name).value = p.cameras[name].url;
    axes.forEach((_,i) => { id('sign'+i).value = p.signs[i]; id('offset'+i).value = p.offsets_deg[i]; });
    id('zero').value = p.gripper.at_zero;
    id('full').value = p.gripper.at_hundred;
  }

  const query = new URLSearchParams(location.search);
  id('head').value = query.get('head') ?? 'http://127.0.0.1:18083/stream.mjpg';
  id('wrist').value = query.get('wrist') ?? 'http://127.0.0.1:18082/stream.mjpg';
  try {
    const saved = sessionStorage.getItem(version);
    sessionStorage.removeItem(version);
    if (saved) {
      const p = checkProfile(JSON.parse(saved));
      if (feeds.every(name => (query.get(name)||'') === p.cameras[name].url)) {
        restore(p);
        id('setup').open = true;
      }
    }
  } catch { /* Session storage is optional. */ }

  function swap(mode) {
    const url = new URL(location.href);
    const p = mode === 'apply' ? profile() : null;
    if (mode === 'auto' || p?.cameras.head.url) url.searchParams.delete('scene');
    else url.searchParams.set('scene', 'virtual');
    for (const name of feeds) {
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
    const p = profile(), positions = measured(p), model = id('model').value;
    requireValue(Object.hasOwn(models, model), 'Select ACT or X-VLA.');
    requireValue(feeds.every(name=>p.cameras[name].url), 'Both real camera feeds are required.');
    const pending = generation;
    const images = feeds.map(()=>new Image());
    busy = id('preview').disabled = true;
    status('Reading both cameras locally…');
    try {
      await Promise.all(feeds.map((name,i)=>loadCamera(name,images[i],p.cameras[name].url)));
      if (pending !== generation) return;
      const pair = {model, positions};
      for (const [i,name] of feeds.entries()) {
        const canvas = id(name+'-image');
        canvas.getContext('2d').drawImage(images[i],0,0);
        pair[name] = canvas.toDataURL('image/jpeg', .9).split(',')[1];
        requireValue(pair[name], 'No frame available from '+name+'.');
      }
      staged = pair;
      id('mapped').textContent = models[model]+' input · '+display(positions);
      id('review').hidden = false;
      status('Local preview only. Review the two images before sending.');
    } finally {
      images.forEach(image=>image.removeAttribute('src'));
      busy = id('preview').disabled = false;
    }
  });
  action('predict', async () => {
    if (busy || !staged || !id('confirm').checked) return;
    requireValue(typeof window.gemShadowPredict === 'function', 'Connect to the Jetson for this prediction.');
    const request = staged, pending = generation;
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
