const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const timers=new Set(),draws=[],requests=[];
let decode,intersect,now=500;
const location={origin:'http://127.0.0.1:18150',search:''};
const context=vm.createContext({
  window:{location},URL,URLSearchParams,
  AbortController,Blob,performance:{now:()=>now},
  fetch(url,options){
    const request={url,options};
    requests.push(request);
    return Promise.resolve({ok:true,headers:{get:()=> 'multipart/x-mixed-replace; boundary=frame'},
      body:new ReadableStream({start(controller){request.stream=controller;}})});
  },
  createImageBitmap:async blob=>decode(new Uint8Array(await blob.arrayBuffer())),
  IntersectionObserver:class{constructor(callback){intersect=callback;}observe(){}},
  document:{createElement(name){
    if(name==='canvas')return {setAttribute(){},getContext(){return {drawImage:image=>draws.push(image.id)};}};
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

async function scene(){
  const tick=()=>new Promise(resolve=>setImmediate(resolve));
  const fire=()=>{
    assert.equal(timers.size,1);
    const timeout=[...timers][0];
    timers.delete(timeout);
    timeout();
  };
  const part=id=>Buffer.concat([Buffer.from('--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 5\r\n\r\n'),
    Buffer.from([255,216,id,255,217,13,10])]);
  const image=id=>({id,width:1280,height:720,close(){this.closed=true;}});
  decode=bytes=>image(bytes[2]);
  // The header and the image must both survive arbitrary HTTP chunk boundaries.
  const parsed=[],parse=context.sceneFrames(bytes=>parsed.push(bytes[2]));
  for(const byte of Buffer.concat([part(1),part(2)]))parse(Uint8Array.of(byte));
  assert.deepEqual(parsed,[1,2]);
  for(const input of ['x'.repeat(129),'oops\r\n\r\n',
    '--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 2097153\r\n\r\n']){
    assert.throws(()=>context.sceneFrames(()=>{})(Buffer.from(input)));
  }
  const forced=camera('head','?scene=virtual');
  for(const c of [forced,wrist,local,camera('wrist','?scene=virtual'),camera('head','?head=')])c.feed.showScene();
  assert(!forced.feed.sceneLive()&&!wrist.feed.sceneLive());
  assert.equal(requests.length,0,'Explicit sources and forced virtual stay untouched');
  assert(forced.feed.virtual);
  const mirror=[],preview={getContext(){return {drawImage:image=>mirror.push(image.id)};}},previewStatus={};
  head.feed.attachPreview(preview,previewStatus);
  intersect([{isIntersecting:true}]);
  head.feed.setOnline(true);
  head.feed.showScene();
  head.feed.showScene();
  assert.equal(requests.length,1);
  const request=requests[0],screen=head.frame.img;
  assert.equal(request.url,'/camera/scene.mjpg');
  assert.equal(request.options.mode,'same-origin');
  assert.equal(head.tag.textContent,'Physical');
  assert(head.canvas.hidden&&screen.hidden&&!head.feed.virtual);
  assert(!head.feed.sceneLive());
  request.stream.enqueue(part(3));
  await tick();
  assert.deepEqual(draws,[3]);
  assert.deepEqual(mirror,[3]);
  assert.equal(previewStatus.textContent,'1280 × 720');
  assert.equal(head.status.textContent,'1280 × 720');
  assert(!screen.hidden);
  assert(head.feed.sceneLive());
  context.document.hidden=true;
  assert(!head.feed.sceneLive());
  context.document.hidden=false;
  // While one frame decodes, drop all but the newest complete pending frame.
  let resume;
  decode=bytes=>bytes[2]===4?new Promise(resolve=>{resume=resolve;}):image(bytes[2]);
  request.stream.enqueue(Buffer.concat([part(4),part(5),part(6)]));
  await tick();
  resume(image(4));
  await tick();
  assert.deepEqual(draws,[3,4,6]);
  request.stream.enqueue(part(4));
  await tick();
  now+=1501;
  assert(!head.feed.sceneLive(),'Stale frames fail the freshness check even before the timeout callback runs');
  fire();
  assert(request.options.signal.aborted&&screen.hidden);
  assert(preview.hidden);
  intersect([{isIntersecting:false}]);
  assert.equal(head.status.textContent,'Retrying');
  head.feed.showScene();
  assert.equal(requests.length,1,'Telemetry cannot bypass the retry delay');
  fire();
  assert.equal(requests.length,2);
  resume(image(4));
  await tick();
  assert(screen.hidden,'Late decoder must not restore a stale frame');
  requests[1].stream.enqueue(part(7));
  await tick();
  assert(!screen.hidden&&head.feed.sceneLive());
  assert.deepEqual(draws,[3,4,6,7]);
  assert.deepEqual(mirror,[3,4,6],'Off-screen controls use no duplicate decoder or draw');
  requests[1].stream.close();
  await tick();
  head.feed.setOnline(true);
  assert(screen.hidden&&head.canvas.hidden,'Stream failure never reverts to simulation');
  head.feed.destroy();
  assert(!head.feed.sceneLive());
  assert.equal(timers.size,0);
  const live=camera('wrist','');
  live.feed.showScene();
  assert.equal(requests.at(-1).url,'/camera/wrist.mjpg');
  assert.equal(live.tag.textContent,'Physical');
  requests.at(-1).stream.enqueue(part(9));
  await tick();
  assert(live.feed.sceneLive()&&!head.feed.sceneLive(),'A wrist frame cannot satisfy the scene interlock');
  assert.equal(draws.at(-1),9);
  live.feed.destroy();
  assert(!live.feed.sceneLive()&&live.canvas.hidden);
  assert.equal(timers.size,0);
  console.log('Virtual, forwarded and dual USB selection, framing and reconnection passed.');
}
scene().catch(error=>{console.error(error);process.exitCode=1;});
