const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const timers=new Set();
const location={origin:'http://127.0.0.1:18150',search:''};
const context=vm.createContext({
  window:{location},URL,URLSearchParams,
  document:{createElement(name){
    assert.equal(name,'img');
    return {removeAttribute(key){delete this[key];},remove(){this.removed=true;}};
  }},
  setTimeout(fn){timers.add(fn);return fn;},
  clearTimeout(fn){timers.delete(fn);}
});
vm.runInContext(fs.readFileSync(__dirname+'/../www/cameras.js','utf8'),context);
function camera(id,search){
  location.search=search;
  const canvas={width:1920,height:1080};
  const frame={dataset:{},prepend(img){this.img=img;}};
  const status={},tag={};
  const feed=new context.window.CameraFeed({id,canvas,frame,status,tag});
  return {feed,canvas,frame,status,tag,img:frame.img};
}

const query='?wrist=http://127.0.0.1:18082/stream.mjpg';
const head=camera('head',query),wrist=camera('wrist',query);
assert(head.feed.virtual);
assert.equal(head.tag.textContent,'Virtual');
assert.equal(head.img,undefined,'No camera requests by default');
assert(head.canvas.hidden);
head.feed.setOnline(true);
assert(!head.canvas.hidden);
assert.equal(head.status.textContent,'1920 × 1080');
head.feed.setOnline(false);
assert(head.canvas.hidden,'Do not keep showing the last virtual frame on telemetry loss');
assert.equal(head.status.textContent,'Waiting');

assert(!wrist.feed.virtual);
assert.equal(wrist.tag.textContent,'MJPEG');
assert.equal(wrist.frame.dataset.source,'mjpeg');
assert.equal(wrist.img.src,'http://127.0.0.1:18082/stream.mjpg');
assert.equal(wrist.img.referrerPolicy,'no-referrer');
assert(wrist.img.hidden);
Object.assign(wrist.img,{naturalWidth:1280,naturalHeight:720});
wrist.img.onload();
assert(!wrist.img.hidden);
assert.equal(timers.size,0);
wrist.feed.setOnline(false);
assert.equal(wrist.status.textContent,'1280 × 720','External feeds are independent of simulated feedback');
wrist.img.onerror();
assert(wrist.img.removed&&!wrist.img.src,'Drop the image on failure');
wrist.feed.setOnline(true);
assert(wrist.canvas.hidden,'Never silently swap a real feed for simulation');
assert.equal(wrist.status.textContent,'Unavailable');

const local=camera('head','?head=/camera/head.mjpeg');
assert.equal(local.img.src,location.origin+'/camera/head.mjpeg');
for(const timeout of timers)timeout();
assert.equal(local.status.textContent,'Unavailable');
assert(local.img.removed);
const forwarded=camera('head','?head=http://localhost:18888/head.mjpg');
assert(forwarded.img);
forwarded.feed.destroy();
assert.equal(timers.size,0);
assert(forwarded.img.removed);

for(const src of ['', 'javascript:alert(1)', 'file:///tmp/camera.mjpg', '//localhost/stream.mjpg',
  'https://example.com/camera.mjpg','http://localhost.example.com/camera.mjpg',
  'http://name:pass@127.0.0.1:8000/stream.mjpg','/feed.mjpg?token=x','/camera/../api/state','/auth/start',
  '/a.mjpg&head=/b.mjpg']){
  const invalid=camera('head','?head='+src);
  assert.equal(invalid.status.textContent,'Invalid source',src);
  assert(invalid.canvas.hidden&&!invalid.img&&!invalid.feed.virtual);
}
console.log('Camera selection, telemetry loss, MJPEG display and failure handling passed.');
