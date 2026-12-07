/* Protocol regression checks; these do not claim to be a real browser test. */
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
let now=0;
const ctx=vm.createContext({crypto:require('node:crypto').webcrypto,performance:{now:()=>now},TextEncoder,TextDecoder,Uint8Array,atob,
  AbortController,clearInterval(){},console});
vm.runInContext(fs.readFileSync(__dirname+'/../www/datagram-transport.js','utf8')+'\nglobalThis.Adapter=DatagramTransport;',ctx);
const t=new ctx.Adapter({},'',()=>{},()=>{});
const payload=Buffer.from(JSON.stringify({type:'state',state:{boot_id:'boot',sequence:8},text:'Robot ✓'}));
const split=Math.floor(payload.length/2),parts=[payload.subarray(0,split),payload.subarray(split)];
const frame=(part,id=1)=>({type:'fragment',id,part,total:2,data:parts[part].toString('base64')});
assert.equal(t.reassemble(frame(1)),null,'Reordered fragments must wait for a complete snapshot');
assert.equal(t.reassemble(frame(0)).text,'Robot ✓');
assert.equal(t.fragments.size,0);
assert.equal(t.reassemble({...frame(0),total:100000}),null,'Reject attacker-sized allocations');
assert.equal(t.reassemble({...frame(0),data:'a'.repeat(801)}),null);
t.reassemble(frame(0,2));now=351;t.reassemble(frame(1,2));assert.equal(t.fragments.get(2).parts.size,1,'Expired fragments cannot complete a stale snapshot');
for(let i=3;i<12;i++)t.reassemble(frame(0,i));assert.equal(t.fragments.size,4,'Partial snapshot count is bounded');
t.acceptSession('old-peer');
t.pending.set('target',{});
t.acceptSession('new-peer');
assert.equal(t.session,'new-peer');
assert(t.retiredSessions.has('old-peer'),'Late control checkpoints from replaced peers are discarded');
assert.equal(t.pending.size,0,'A replacement peer cannot inherit queued commands');
assert.equal(t.fragments.size,0,'A replacement peer cannot inherit partial snapshots');
t.close();
assert(t.request.signal.aborted,'Closing the page cancels any in-flight session request');
console.log('Datagram browser codec: reordered UTF-8 snapshots, expiry and bounded memory passed.');
