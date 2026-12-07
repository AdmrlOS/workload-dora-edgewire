const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const elements=new Map(),requests=[];
const el=id=>{if(!elements.has(id))elements.set(id,{textContent:'',disabled:false,hidden:false,removeAttribute(name){delete this[name]}});return elements.get(id);};
let state={available:true,url:'ws://127.0.0.1:53123',message:'Ready',authenticated:false,desktop_url:'foxglove://open?ds=foxglove-websocket&ds.url=ws%3A%2F%2F127.0.0.1%3A53123&layoutId=lay_arm',web_url:'https://app.foxglove.dev/~/view?layoutId=lay_arm',layout_id:'lay_arm'},copied='';
const context=vm.createContext({document:{getElementById:el},navigator:{clipboard:{writeText:async text=>{copied=text}}},setInterval(){},
 fetch:async(path,options)=>{requests.push({path,options});return {ok:true,json:async()=>({...state})}}});
vm.runInContext(fs.readFileSync(__dirname+'/../www/foxglove-client.js','utf8'),context);
(async()=>{
 await context.refreshFoxglove();assert.equal(el('foxglove-url').textContent,state.url,'Use the actual selected port');
 assert.equal(el('foxglove-open').href,state.desktop_url);assert.equal(el('foxglove-web').href,state.web_url);assert(!el('foxglove-open').hidden);assert.match(el('foxglove-layout-status').textContent,/lay_arm/);
 assert(!el('foxglove-copy').disabled);assert.match(el('foxglove-route').textContent,/same Admiral sign-in/);
 await el('foxglove-copy').onclick();assert.equal(copied,state.url);
 state={...state,authenticated:true,path:'direct',device_id:'orin-device'};
 await context.refreshFoxglove();assert.match(el('foxglove-route').textContent,/EdgeWire authenticated · direct · device orin-device/);
 state={available:false,message:'Not available'};await context.refreshFoxglove();assert(el('foxglove-copy').disabled);assert(el('foxglove-open').hidden);assert(!el('foxglove-open').href);assert.match(el('foxglove-route').textContent,/separate foxglove/);
 assert(requests.every(r=>r.path==='/viewer/foxglove'&&!r.options.body&&!r.options.headers),'Status polling never exchanges credentials');
 console.log('Foxglove UI passed: selected address, shared sign-in, independent verified route and manual-mode fallback.');
})().catch(e=>{console.error(e);process.exitCode=1});
