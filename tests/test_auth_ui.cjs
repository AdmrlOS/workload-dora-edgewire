const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const elements=new Map(),requests=[],timers=[],opened=[];
const el=id=>{if(!elements.has(id))elements.set(id,{hidden:false,textContent:'',disabled:false,dataset:{},open:false});return elements.get(id);};
let serverState={state:'signed_out',message:'Sign in'},connections=0,disconnects=0;
const context=vm.createContext({document:{getElementById:el},window:{open:(...args)=>opened.push(args)},setTimeout:fn=>timers.push(fn),clearTimeout(){},
 fetch:async(path,options)=>{requests.push({path,options});if(path==='/auth/start')serverState={state:'pending',message:'Approve',user_code:'TEST-CODE',verification_url:'https://app.admrl.co/cli/activate?code=TEST-CODE'};if(path==='/auth/logout')serverState={state:'signed_out',message:'Signed out'};return {ok:true,json:async()=>({...serverState})};}});
vm.runInContext(fs.readFileSync(__dirname+'/../www/auth-ui.js','utf8')+'\nglobalThis.SignIn=AdmiralSignIn;',context);
(async()=>{
 const auth=new context.SignIn(async()=>{connections++;return true},()=>{disconnects++});
 await auth.refresh();assert(el('token-login').hidden);assert(!el('admiral-signin').hidden);
 await auth.signIn();assert.equal(el('auth-code').textContent,'TEST-CODE');assert.equal(opened.length,1);assert(!el('auth-approval').hidden);
 assert(el('gateway-login').open,'Approval details are available in the compact menu');
 serverState={state:'signed_in',message:'Signed in'};await auth.refresh();await new Promise(r=>setImmediate(r));
 assert.equal(connections,1,'Approval automatically connects without passing an account or EdgeWire token to JS');assert(el('admiral-connect').disabled);
 assert.equal(el('connection-summary').textContent,'Admiral account');assert(!el('gateway-login').open,'Successful connection collapses the account menu');
 auth.ended();assert(!el('admiral-connect').disabled);await auth.openConnection();assert.equal(connections,2,'Reconnect obtains a new connection through the local app');
 await auth.signOut();assert.equal(disconnects,1);assert(!el('admiral-signin').hidden);assert(el('auth-approval').hidden);
 assert(requests.filter(r=>r.path!=='/auth/status').every(r=>r.options.method==='POST'),'Mutating auth requests use POST');
 assert(requests.every(r=>!r.options.body&&!r.options.headers),'Page never sends credentials or authorization headers');
 console.log('Built-in sign-in UI passed: approval, automatic connection, reconnect and sign-out without page credentials.');
})().catch(e=>{console.error(e);process.exitCode=1});
