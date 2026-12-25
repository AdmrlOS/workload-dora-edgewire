/* Browser logic regression checks using a synthetic DOM, without a browser or device. */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const windowEvents={};
let now=1000;const elements=new Map(),raf=[],timers=[],draws=[],preferences=new Map();
const timeouts=new Map();let timerID=0;
class Element {
 constructor(){this.children=[];this.dataset={};this.classList={add(){},remove(){},toggle(){}};}
 append(...v){this.children.push(...v);}replaceChildren(...v){this.children=v;}
 get lastChild(){return this.children.at(-1);}addEventListener(){}setAttribute(){}
 getBoundingClientRect(){return {width:500,height:65};}
 getContext(){return {scale(){},beginPath(){},moveTo(){},lineTo(){},stroke(){}};}
}
const element=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
class WebSocket {static OPEN=1;constructor(){this.readyState=1;this.bufferedAmount=0;this.sent=[];WebSocket.last=this;}send(s){this.sent.push(JSON.parse(s));}close(){this.readyState=3;}}
class DatagramTransport {
 static instances=[];
 static nextError=null;
 constructor(_config,_credential,onmessage,onclose){
  this.readyState=0;this.bufferedAmount=0;this.sent=[];this.onmessage=onmessage;this.onclose=onclose;
  DatagramTransport.instances.push(this);
 }
 async open(){
  const error=DatagramTransport.nextError;DatagramTransport.nextError=null;
  if(error)throw error;
  this.readyState=1;
 }
 send(raw){this.sent.push(JSON.parse(raw));}
 emit(frame){this.onmessage({data:JSON.stringify(frame)});}
 close(){this.readyState=3;this.onclose();}
}
const context=vm.createContext({console,Map,Math,Number,JSON,WebSocket,performance:{now:()=>now},
 DatagramTransport,CameraFeed:class{
  constructor({id}){this.autoScene=id==='head';}
  virtual=true;setOnline(){}
  attachPreview(){}
  showScene(){this.virtual=false;this.scene=true;this.paused=false;}
  pauseScene(){this.paused=true;}
 },
 location:{host:'127.0.0.1:18080',protocol:'http:'},devicePixelRatio:1,
 localStorage:{getItem:key=>preferences.get(key),setItem:(key,value)=>preferences.set(key,value)},
 document:{getElementById:element,createElement:()=>new Element(),addEventListener(){},querySelector:element},
 ResizeObserver:class{observe(){}},
 window:{addEventListener:(name,fn)=>(windowEvents[name]??=[]).push(fn)},ArmView:class {setState(q){draws.push(q.slice());}cancelInteraction(){this.cancelled=(this.cancelled||0)+1;}},
 requestAnimationFrame:f=>raf.push(f),setTimeout:(fn,ms)=>{timeouts.set(++timerID,{fn,ms});return timerID;},
 clearTimeout:id=>timeouts.delete(id),setInterval:(fn,ms)=>timers.push({fn,ms}),
 fetch:async()=>({json:async()=>({mode:'edgewire',authenticated:true,forward_running:true,transport_rtt_ms:4,transport_rtt_age_ms:100,path:'direct',device_fingerprint:'public'})})});
vm.runInContext(fs.readFileSync(__dirname+'/../www/arm-gl.js','utf8'),context);
context.ArmView.gemPose=context.window.ArmView.gemPose;
vm.runInContext(fs.readFileSync(__dirname+'/../www/recording.js','utf8'),context);
vm.runInContext(fs.readFileSync(__dirname+'/../www/app.js','utf8'),context);
(async()=>{
await new Promise(resolve=>setImmediate(resolve));
const ws=WebSocket.last,emit=f=>ws.onmessage({data:JSON.stringify(f)});
const feedback={positions:[0,.45,.75,-.4,0,.04],velocities:[0,0,0,0,0,0],tool:[0,0,1],mode:'holding',session_id:'operator',applied_sequence:0};
const state={runtime:'dora',boot_id:'boot',healthy:true,image_revision:'test',arm:{simulated:true,home:feedback.positions,geometry:{},joints:feedback.positions.map((_,i)=>({label:'joint',lower:-3,upper:3}))},observations:{'arm/feedback':feedback},topics:{joint_states:{hz:200,target_hz:200,type:'JointState',received:20,age_ms:0,fresh:true}}};
emit({type:'state',state,session_id:'operator',freshness_token:'token',operator:{owned:false}});
state.topics['arm/feedback']={type:'Dora ArmFeedback',target_hz:200,received:20,age_ms:0,fresh:true};
emit({type:'state',state,session_id:'operator',freshness_token:'token',operator:{owned:false}});
assert.deepEqual(element('topics').children.map(row=>row.dataset.topic),['joint_states','arm/feedback'],'Display real Dora outputs');
while(raf.length)raf.shift()();draws.length=0;
emit({type:'claimed',session_id:'operator'});
vm.runInContext('held=true; targets[0]=.5; targetCommand();',context);
const command=ws.sent.find(v=>v.type==='target');assert(command.enabled);
assert.equal(draws.length,0,'Commands cannot predict arm motion in the renderer');
now+=9;
emit({type:'feedback',boot_id:'boot',feedback:{...feedback,applied_sequence:command.sequence,positions:[.1,...feedback.positions.slice(1)],pipeline:{device_processing_ms:3,bridge_to_controller_ms:1,controller_to_driver_ms:2}}});
now+=1;
emit({type:'feedback',boot_id:'boot',feedback:{...feedback,applied_sequence:command.sequence,positions:[.12,...feedback.positions.slice(1)]}});
assert.equal(draws.length,0,'Rendering waits for the browser animation frame');
assert.equal(raf.length,1,'High-rate feedback coalesces into one render');
raf.shift()();assert.equal(draws.at(-1)[0],.12,'Render the latest returned joint position');
assert.equal(element('latency').textContent,'9');
assert.match(element('device-time').textContent,/3.0 ms on device/);
now+=250;timers.forEach(v=>{if(v.ms===250)v.fn();});const ping=ws.sent.find(v=>v.type==='ping');
now+=5;emit({type:'pong',nonce:ping.nonce});assert.match(element('echo').textContent,/5.0 ms/);
assert.equal(element('latency').textContent,'9','Echo cannot overwrite the driver round trip');
emit({type:'feedback',boot_id:'boot',feedback:{...feedback,tick:100,positions:[.2,...feedback.positions.slice(1)]}});
emit({type:'feedback',boot_id:'boot',feedback:{...feedback,tick:99,positions:[.1,...feedback.positions.slice(1)]}});
while(raf.length)raf.shift()();assert.equal(draws.at(-1)[0],.2,'Older datagrams cannot rewind the arm pose');
state.arm.capabilities={cartesian:true,physics:true};state.arm.scene={drop_zone:[.5,.38,0]};
emit({type:'state',state,session_id:'operator',freshness_token:'token',operator:{owned:true}});
element('tool-x').value='.58';element('tool-y').value='-.16';element('tool-z').value='.18';
element('set-tool').onclick();
element('lift-ball').onclick();assert.equal(element('tool-z').value,'0.240','Lift uses the reachable default height');
element('tool-x').value='.58';element('tool-y').value='-.16';element('tool-z').value='.18';element('set-tool').onclick();
now+=25;vm.runInContext('held=true;targetCommand();',context);
const cartesian=ws.sent.filter(v=>v.type==='target').at(-1);
assert(cartesian.cartesian);assert.deepEqual(cartesian.tool_target,[.58,-.16,.18]);assert.equal(cartesian.tool_pitch,3);
assert(cartesian.enabled,'Cartesian targets use the existing held-motion command stream');
vm.runInContext('stopGesture()',context);
assert.equal(ws.sent.filter(v=>v.type==='target').at(-1).enabled,false,'Release sends a disabled hold');
now+=25;
windowEvents.keydown[0]({code:'KeyQ',target:{tagName:'CANVAS'},preventDefault(){}});
timers.filter(v=>v.ms===20).forEach(v=>v.fn());
const driven=ws.sent.filter(v=>v.type==='target').at(-1);
assert(driven.enabled&&driven.cartesian);assert(driven.tool_target[2]<feedback.tool[2],'Q lowers the device target');
windowEvents.keyup[0]({code:'KeyQ',preventDefault(){}});
assert.equal(ws.sent.filter(v=>v.type==='target').at(-1).enabled,false,'Key release stops steering');
assert.equal(element('movement-sensitivity-value').textContent,'1.5×','Steering starts 50% faster than the original speed');
const keyEvent=code=>({code,target:{tagName:'CANVAS'},preventDefault(){}});
function steer(value,codes=['KeyE']){
 vm.runInContext('setMovementSensitivity('+value+');lastDriveAt=performance.now();',context);
 codes.forEach(code=>windowEvents.keydown[0](keyEvent(code)));
 now+=20;timers.filter(v=>v.ms===20).forEach(v=>v.fn());
 const result=ws.sent.filter(v=>v.type==='target').at(-1);
 codes.forEach(code=>windowEvents.keyup[0](keyEvent(code)));
 return result;
}
const precision=steer(.5),fast=steer(3);
assert(Math.abs((fast.tool_target[2]-feedback.tool[2])/(precision.tool_target[2]-feedback.tool[2])-6)<1e-9,'Sensitivity changes requested key speed');
const diagonal=steer(3,['KeyD','KeyW','KeyE']);
assert(Math.abs(Math.hypot(...diagonal.tool_target.map((v,i)=>v-feedback.tool[i]))-.48*.02)<1e-9,'Diagonal steering stays within the selected speed');
assert.equal(preferences.get('admiral.arm.sensitivity'),'3','Only the sensitivity preference is persisted');
vm.runInContext('held=true;setMovementSensitivity(99)',context);
assert.equal(ws.sent.filter(v=>v.type==='target').at(-1).enabled,false,'Changing speed releases held motion');
assert.equal(element('movement-sensitivity').value,3,'Sensitivity is bounded');
vm.runInContext('setMovementSensitivity(NaN)',context);
assert.equal(element('movement-sensitivity').value,1.5,'Invalid settings use the default');
element('sensitivity-precision').onclick();assert.equal(element('movement-sensitivity').value,.5);
emit({type:'session',boot_id:'boot',session_id:'operator',session_sequence:20,freshness_token:'compact-fresh',healthy:true,operator:{owned:true}});
emit({type:'state',state,session_id:'operator',session_sequence:19,freshness_token:'old-graph-token',operator:{owned:false}});
now+=25;vm.runInContext('held=true;targetCommand()',context);
assert.equal(ws.sent.filter(v=>v.type==='target').at(-1).freshness_token,'compact-fresh','Late graph snapshots cannot replace fresh control challenges');
emit({type:'claimed',session_id:'operator',session_sequence:30});
emit({type:'session',boot_id:'boot',session_id:'operator',session_sequence:29,freshness_token:'pre-claim',healthy:true,operator:{owned:false}});
now+=25;vm.runInContext('held=true;targetCommand()',context);
assert.equal(ws.sent.filter(v=>v.type==='target').at(-1).freshness_token,'compact-fresh','Pre-claim packets cannot revoke newer ownership');
emit({type:'session',boot_id:'boot',session_id:'operator',session_sequence:31,freshness_token:'fresh-replay',healthy:true,operator:{owned:true},
 recording:{mode:'replaying',samples:420,duration_ms:2100,loop:2}});
emit({type:'state',state:{...state,recording:{mode:'idle',samples:0}},session_id:'operator',session_sequence:30,freshness_token:'out-of-order',operator:{owned:true}});
assert.match(element('recording-detail').textContent,/Loop 2/,'A late graph snapshot cannot undo the compact replay checkpoint');
const targetCount=ws.sent.filter(v=>v.type==='target').length;
vm.runInContext('held=true;targetCommand();stopGesture()',context);
assert.equal(ws.sent.filter(v=>v.type==='target').length,targetCount,'Replayed samples cannot drive the Dora graph');
emit({type:'session',boot_id:'boot',session_id:'operator',session_sequence:32,freshness_token:'after-replay',healthy:true,operator:{owned:true},
 recording:{mode:'idle',samples:420,duration_ms:2100,loop:0}});
// Compare the input constraint with the authoritative Dora solver, including
// the unreachable pose shown in the operator's recording.
const vectors=JSON.parse(require('node:child_process').execFileSync('python3',['-c',`
import sys,json
sys.path.insert(0,sys.argv[1])
from dora_arm.model import HOME,GEOMETRY,JOINTS,inverse_kinematics
points=[[.655,.399,.186]]+[[r,y,z] for r in [.1,.125,.15,.2,.24,.25,.3] for y in [-.1,.025,.10,.215] for z in [.023,.024,.026,.11,.145,.25]]
def allowed(p):
 try: inverse_kinematics(p,HOME,3.0); return True
 except ValueError: return False
print(json.dumps(dict(home=HOME,geometry=GEOMETRY,joints=JOINTS,points=[dict(point=p,valid=allowed(p)) for p in points])))
`,__dirname+'/..'],{encoding:'utf8'}));
context.vectors=vectors;
vm.runInContext('current.arm.geometry=vectors.geometry;current.arm.joints=vectors.joints;current.arm.home=vectors.home;current.observations["arm/feedback"].positions=vectors.home;jointInputs=[];configure(current);lastPositions=vectors.home.slice();toolPitch=3.0;cartTarget=[.15,.025,.11];latestFeedback={...latestFeedback,tool:cartTarget.slice()};',context);
for(const item of vectors.points){context.checkPoint=item.point;assert.equal(vm.runInContext('reachableTool(checkPoint)',context),item.valid,'Input matches Dora IK for '+item.point);}
context.boundaryTarget=[.655,.399,.186];
assert(!vm.runInContext('reachableTool(boundaryTarget)',context),'The recording reaches a wrist limit');
vm.runInContext('cartTarget=constrainSteering(boundaryTarget)',context);
assert(vm.runInContext('reachableTool(cartTarget)',context),'Drag ends at an accepted tool target');
assert.match(element('command-message').textContent,/Reach limit/);
context.boundaryPoint=JSON.parse(vm.runInContext('JSON.stringify(cartTarget)',context));
vm.runInContext('cartTarget=constrainSteering([.15,.025,.11])',context);
assert.deepEqual(JSON.parse(vm.runInContext('JSON.stringify(cartTarget)',context)),[.15,.025,.11],'Steering can move back inward without restarting the gesture');
// Holding a key at a workspace edge must not repeatedly cancel the gesture.
vm.runInContext("owned=true;held=false;driveKeys.clear();lastAt=performance.now();",context);
windowEvents.keydown[0](keyEvent('KeyD'));
for(let i=0;i<220;i++){
 now+=20;vm.runInContext('lastAt=performance.now()',context);timers.filter(v=>v.ms===20).forEach(v=>v.fn());
 assert(vm.runInContext('held&&reachableTool(cartTarget)',context),'Continuous steering stays held at a valid boundary');
 vm.runInContext('latestFeedback.tool=cartTarget.slice()',context);
}
const outerX=vm.runInContext('cartTarget[0]',context);
windowEvents.keyup[0](keyEvent('KeyD'));windowEvents.keydown[0](keyEvent('KeyA'));
now+=20;vm.runInContext('lastAt=performance.now()',context);timers.filter(v=>v.ms===20).forEach(v=>v.fn());
assert(vm.runInContext('cartTarget[0]',context)<outerX,'Reversing the key immediately moves inward');
windowEvents.keyup[0](keyEvent('KeyA'));
vm.runInContext("lastAt=performance.now();latestFeedback.tool=[.15,.025,.11];lastPositions=vectors.home.slice();targets=vectors.home.slice()",context);
assert(vm.runInContext("view.onEdit({phase:'start',kind:'drive',point:[.15,.025,.11]})",context));
const cancelledBefore=vm.runInContext('view.cancelled||0',context);
emit({type:'error',message:'Tool target exceeds joint or floor limits'});
assert(!vm.runInContext('held',context),'A device rejection still stops motion');
assert(vm.runInContext('view.cancelled',context)>cancelledBefore,'Rejection clears renderer drag state');
assert(vm.runInContext("view.onEdit({phase:'start',kind:'drive',point:[.15,.025,.11]})",context),'A new grab works after rejection without reconnecting');
vm.runInContext('stopGesture()',context);
// A quick swipe can finish before the next 50 Hz command slot. Its final
// target survives pointer-up, including while waiting for an idle ownership handoff.
vm.runInContext("setOwnership(false);operatorBusy=true;claimInFlight=false;lastAt=performance.now();lastSentAt=performance.now();",context);
assert(vm.runInContext("view.onEdit({phase:'start',kind:'drive',point:[.15,.025,.11]})",context));
assert.deepEqual(ws.sent.at(-1),{type:'claim',take_idle:true});
vm.runInContext("view.onEdit({phase:'move',kind:'drive',point:[.14,.045,.11]});view.onEdit({phase:'end',cancelled:false})",context);
windowEvents.pointerup[0]({});
emit({type:'claimed',session_id:'operator',session_sequence:33});
now+=20;timers.filter(v=>v.ms===20).forEach(v=>v.fn());
assert.deepEqual(ws.sent.at(-1).tool_target,[.14,.045,.11]);
assert(ws.sent.at(-1).enabled,'A released drag gets a chance to reach the device');
vm.runInContext("latestFeedback.tool=cartTarget.slice()",context);
now+=20;timers.filter(v=>v.ms===20).forEach(v=>v.fn());
assert.equal(ws.sent.at(-1).enabled,false,'A settled drag holds as soon as feedback arrives');
assert(vm.runInContext("view.onEdit({phase:'start',kind:'drive',point:latestFeedback.tool})",context));
vm.runInContext("view.onEdit({phase:'move',kind:'drive',point:[.15,.025,.11]});view.onEdit({phase:'end',cancelled:true})",context);
assert(vm.runInContext('!canvasDrag&&!held',context),'Cancelled drags never settle their old target');
// Feedback interruptions are reported, without changing the returned pose.
vm.runInContext('feedbackArrivals=[{at:performance.now(),gap:92},{at:performance.now(),gap:95},{at:performance.now(),gap:90}];health()',context);
assert(!element('delivery-health').hidden);assert.match(element('delivery-health').textContent,/95 ms/);
now+=10001;vm.runInContext('health()',context);assert(element('delivery-health').hidden,'Old gaps expire');
// Gateway-owned route evidence controls the header's authenticated label.
vm.runInContext("datagramConfig={device_id:'configured-device',service:'arm-realtime'};admiralSignIn={state:{device_id:'configured-device',device_name:'Demo Orin'}};routeFrame=null",context);
await vm.runInContext('transport()',context);
assert.equal(element('connected-device-name').textContent,'Demo Orin');assert.match(element('connected-device-path').textContent,/awaiting EdgeWire authentication/);
vm.runInContext("routeFrame={mode:'webtransport-edgewire',device_id:'configured-device',path:'direct',authenticated:true,forward_running:true,transport_rtt_ms:4,transport_rtt_age_ms:100};routeAt=performance.now()",context);
await vm.runInContext('transport()',context);
assert.equal(element('connected-device-path').textContent,'Admiral · EdgeWire · direct');
assert.equal(element('connected-device-id').textContent,'configured-device');
assert.equal(element('connected-device-name').href,'https://app.admrl.co/devices/configured-device');
vm.runInContext("admiralSignIn.state.device_id='other-device'",context);await vm.runInContext('transport()',context);
assert.notEqual(element('connected-device-name').textContent,'Demo Orin','A name for another device cannot label this connection');
await vm.runInContext('transport()',context);
assert.equal(element('transport-rtt').textContent,'4','SDK estimate stays separate from both application measurements');

const run=source=>vm.runInContext(source,context);
const snapshot=(id,sequence,tick,owned=false)=>({type:'state',
 state:{...state,boot_id:'recovery-boot',observations:{'arm/feedback':{...feedback,tick}}},
 session_id:id,session_sequence:sequence,freshness_token:id+'-token',operator:{owned}});
const route=(path,sessionGeneration,pathGeneration)=>({type:'route',mode:'webtransport-edgewire',authenticated:true,
 forward_running:true,path,edgewire_session:sessionGeneration,edgewire_path:pathGeneration});
run("stopConnection();admiralSignIn=null;datagramConfig={auth_mode:'configured'}");
await run("connectDatagrams('')");
const first=DatagramTransport.instances.at(-1);
const otherRuntime=snapshot('other-workload',1,20,true);
otherRuntime.state.runtime='other';
first.emit(otherRuntime);
first.emit(route('direct',1,1));
assert.equal(element('connection').textContent,'Waiting for Dora workload');
assert(!element('scene-overlay').hidden,'A different workload cannot supply the Dora scene');
assert(!element('transport-title').textContent.includes('Dora'),'A verified device route alone cannot identify its runtime');
first.emit(snapshot('before-switch',123,700,true));
first.emit(route('relay_udp',1,1));
run('held=true;claimInFlight=true');
now+=600;
first.emit(snapshot('before-switch',124,700,true));
assert.match(element('connection-recovery').textContent,/Restoring live feedback/,'Repeated feedback cannot hide an outage');
assert.equal(element('connection').textContent,'Recovering connection');
assert(element('scene-overlay').hidden,'The last pose remains visible while controls pause');
assert.equal(element('feedback-hz').textContent,'—','Old topic rates are not presented as live');
assert(run('!held&&owned&&!claimInFlight'),'An interruption forgets the gesture and leaves lease ownership to the device');
const commandCount=first.sent.length;
run('targetCommand()');
assert.equal(first.sent.length,commandCount,'Stale feedback prevents renewing the motion lease');
now+=40;
first.emit(snapshot('before-switch',125,701,true));
first.emit(route('relay_udp',1,1));
assert.match(element('connection-recovery').textContent,/0.64 s.*EdgeWire session retained/);
assert(run('owned&&!held'),'Same-session feedback can resume without a new claim or movement');
windowEvents.keydown[0]({...keyEvent('KeyD'),repeat:true});
assert(run('driveKeys.size===0'),'A key held across the interruption cannot resume motion');
now+=600;
first.emit(snapshot('before-switch',126,701,true));
now+=650;
first.emit(snapshot('after-switch',1,702));
first.emit(route('relay_udp',2,2));
assert(run("session==='after-switch'&&lastSessionSequence===1&&!owned&&!held"),'A new control peer on the same boot can start its sequence at 1');
assert.match(element('connection-recovery').textContent,/1.25 s.*EdgeWire session replaced by the SDK.*relay_udp route changed/);
assert.equal(DatagramTransport.instances.length,1,'The app gives the SDK time to recover on the existing transport');
run('maintainControlLease()');
assert.equal(first.sent.at(-1).type,'claim','The simulator is claimed automatically after recovery');
first.emit({type:'claimed',session_id:'after-switch',session_sequence:2});
assert(run('owned&&!held'),'The new session is ready without replaying motion');

const retry=async expectedDelay=>{
 const id=run('retryTimer'),timer=timeouts.get(id);
 assert.equal(timer?.ms,expectedDelay);
 timeouts.delete(id);timer.fn();await new Promise(resolve=>setImmediate(resolve));
};
now+=5999;run('health()');
assert.equal(first.readyState,1,'The SDK can recover the original link before app fallback');
now+=1;run('health()');first.close();
assert.match(element('connection-summary').textContent,/Reconnecting/);
DatagramTransport.nextError=new Error('VPN still switching');
await retry(500);await retry(1000);
assert.equal(DatagramTransport.instances.length,3,'Failed handshakes back off and retry without opening competing sessions');
now+=1200;
DatagramTransport.instances.at(-1).emit(snapshot('browser-reconnected',1,703));
assert.match(element('connection-recovery').textContent,/7.20 s.*Local client reconnected/);
assert(run('!owned&&!held&&!claimInFlight'),'Reconnect never replays an old claim or move');
const restored=DatagramTransport.instances.at(-1);
const recoveredState=snapshot('browser-reconnected',2,704);
recoveredState.state.observations['arm/feedback'].ball={p:[.6,-.12,.026],reset:0,held:false,placed:false};
restored.emit(recoveredState);
run('maintainControlLease()');
restored.emit({type:'claimed',session_id:'browser-reconnected',session_sequence:3});
assert(!element('demo-toggle').disabled,'The pick-and-place demo becomes available automatically');
element('demo-toggle').onclick();run('runDemoStep(performance.now())');
const reset=restored.sent.at(-1);
assert(reset.reset_scene&&!reset.enabled,'The demo starts with a simulator scene reset');
run('latestFeedback.session_id=session;latestFeedback.ball.reset='+reset.sequence+';latestFeedback.positions[5]=.06;runDemoStep(performance.now());runDemoStep(performance.now())');
assert.equal(restored.sent.at(-1).type,'target');
assert(restored.sent.at(-1).enabled,'Confirmed feedback advances to a physical simulation step');
const beforeGap=restored.sent.length;
now+=620;run('health();runDemoStep(performance.now())');
assert.equal(restored.sent.length,beforeGap,'The demo waits for feedback during the switch');
assert.equal(element('demo-toggle').textContent,'End demo');
const resumed=snapshot('browser-reconnected',4,705,true);
resumed.state.observations['arm/feedback'].ball=recoveredState.state.observations['arm/feedback'].ball;
restored.emit(resumed);run('runDemoStep(performance.now())');
assert(restored.sent.at(-1).enabled,'The active demo continues once live feedback returns');
element('demo-toggle').onclick();
assert(!restored.sent.at(-1).enabled,'Ending the demo returns to manual controls');
assert(element('scene-random').hidden,'Legacy workloads do not offer random placement');
run('current.arm.capabilities.random_ball=true; health();');
assert(!element('scene-random').hidden&&!element('scene-random').disabled);
element('scene-random').onclick();
const randomReset=restored.sent.at(-1);
assert(randomReset.reset_scene&&randomReset.random_ball&&!randomReset.enabled);
assert(element('demo-toggle').disabled,'Wait for a confirmed ball position before running the demo');
run('receiveFeedback({...latestFeedback,session_id:session,ball:{p:[.13,.09,.024],reset:'+randomReset.sequence+',randomized:true,held:false,placed:false}},performance.now());health();');
assert(!element('demo-toggle').disabled);
element('demo-toggle').onclick();
run('latestFeedback.positions[5]=.06;runDemoStep(performance.now());runDemoStep(performance.now());');
assert.deepEqual(restored.sent.at(-1).tool_target.slice(0,2),[.13,.09],'Demo uses the random pickup position');
run('demo.step=demo.moves.length-1;runDemoStep(performance.now());');
assert(run('!!demo'),'Opening the gripper alone cannot score a placement');
run('latestFeedback.ball.placed=true;runDemoStep(performance.now());');
assert.match(element('demo-progress').textContent,/delivered/);
run('receiveFeedback({...latestFeedback,ball:{...latestFeedback.ball,placed:false}},performance.now());');
assert.match(element('demo-progress').textContent,/delivered/,'Brief contact bounce preserves completed task status');
element('scene-reset').onclick();
const homeReset=restored.sent.at(-1);
assert(homeReset.reset_scene&&!homeReset.random_ball&&!homeReset.enabled);
assert(element('demo-progress').hidden,'Clear old success when starting a new trial');
run('receiveFeedback({...latestFeedback,session_id:session,ball:{p:[.15,.025,.024],reset:'+homeReset.sequence+',randomized:false,held:false,placed:false}},performance.now());health();');
assert(!element('scene-random').disabled,'Randomization is ready for the next trial');

run('current.gem={arm:{mirror:{running:true},demo:false}};health()');
element('demo-toggle').onclick();
assert(run('!!demo'),'The demo can drive the mirrored arm');
element('demo-toggle').onclick();
assert(run('!demo'),'The demo stops on request');

assert(run('!!benchView&&feeds.head.virtual&&feeds.wrist.virtual'),'Legacy devices keep the virtual pair');
const withCamera=snapshot('browser-reconnected',5,706,true);
withCamera.state.gem={scene_camera:true,arm:{demo:false}};
restored.emit(withCamera);
assert.equal(element('head-title').textContent,'Scene camera');
assert(!element('motor-camera').hidden);
assert(run('!benchView&&!feeds.head.virtual&&feeds.wrist.virtual'),'A scene feed replaces only the bench renderer');
while(raf.length)raf.shift()();
assert(run('!feeds.head.paused'));
// Real managed dashboard logic with a synthetic motor worker. Drop every
// fragmented snapshot after bootstrap while compact reports keep arriving.
context.URLSearchParams=URLSearchParams;
context.document.body=element('body');
element('arm').style={};
element('arm').removeAttribute=()=>{};
context.window.invalidateMotorStart=()=>{};
context.window.motorAccess=()=>({open:true});
run('for(const f of Object.values(feeds)){f.useUSB=()=>{};f.sceneLive=()=>true;}');
vm.runInContext(fs.readFileSync(__dirname+'/../www/teleop.js','utf8'),context);
const motor=(stamp,sample=stamp)=>({admiral:true,demo:false,can:{present:true},sts:{present:true},feedback_ms:stamp,
 mirror:{running:true,manual:true,power_controls:true,release_locked:false,
 state:{actual:[sample/100,0,0,0,0,0,0],gap_mm:12,sampled_ms:sample,phase:'holding'}}});
const managed=snapshot('browser-reconnected',6,707,true);
managed.state.gem={scene_camera:true,wrist_camera:false,active:false,busy:false,arm:motor(1000)};
const priorDraws=draws.length;
restored.emit(managed);
const motorFrame=(sequence,arm)=>({type:'arm',boot_id:'recovery-boot',session_id:'browser-reconnected',
 session_sequence:sequence,healthy:true,active:false,busy:false,arm});
const refresh=seq=>{
 now+=100;
 restored.emit({type:'feedback',boot_id:'recovery-boot',feedback:{...feedback,tick:701+seq}});
 restored.emit({...motorFrame(seq),type:'session',operator:{owned:true},freshness_token:'challenge-'+seq});
};
for(let i=7;i<=25;i++){
 refresh(i);
 restored.emit(motorFrame(i,motor(400+100*i)));
 assert.equal(element('pose-source').textContent,'MEASURED POSE');
 assert.equal(element('jog').inert,false);
}
assert.equal(draws.length,priorDraws,'Motor packets do not block on WebGL draws');
while(raf.length)raf.shift()();
assert.equal(draws.length,priorDraws+1,'Render only the newest measured pose on the next frame');
assert(Math.abs(draws.at(-1)[0]-29*Math.PI/180)<1e-8);
const challenged=run('lastChallengeAt');
now+=40;
const locked=motor(2940);
locked.mirror.release_locked=true;
restored.emit({...motorFrame(27,locked),healthy:false,freshness_token:'ignored',operator:{owned:false}});
restored.emit({...motorFrame(26),type:'session',operator:{owned:false},freshness_token:'late'});
assert(run('!current.healthy'),'A late checkpoint cannot overwrite a newer device fault');
assert(run("owned&&token==='challenge-25'"));
assert.equal(run('lastChallengeAt'),challenged,'Motor telemetry never renews the command window');
restored.emit({...motorFrame(28,motor(2950)),boot_id:'old-boot'});
restored.emit({...motorFrame(28,motor(2950)),session_id:'old-session'});
restored.emit(motorFrame(26,motor(2950)));
restored.emit(motorFrame(28,motor(2930)));
restored.emit(managed);
assert(run('current.gem.arm.feedback_ms===2940&&current.gem.arm.mirror.release_locked'));
assert(element('jog').inert,'Late telemetry cannot clear a torque interlock');
for(let i=28;i<=32;i++){
 refresh(i);
 restored.emit(motorFrame(i,motor(2940+100*(i-27),2940)));
}
assert.equal(element('pose-source').textContent,'Waiting for encoders','Repeated encoder samples expire');
while(raf.length)raf.shift()();
assert.equal(draws.length,priorDraws+1,'A delayed WebGL frame cannot restore an expired sample');
assert.equal(element('arm').style.visibility,'hidden');
for(let i=33;i<=37;i++)refresh(i);
timers.at(-1).fn(); // dashboard's 100 ms watchdog
assert.equal(element('pose-source').textContent,'Waiting for arm feedback');
assert(element('jog').inert,'A live session cannot substitute for motor reports');
for(let i=38;i<=42;i++){
 now+=100;
 restored.emit(motorFrame(i,motor(i*100)));
}
assert.equal(element('pose-source').textContent,'MEASURED POSE');
assert(element('jog').inert,'Fresh motor data cannot substitute for a live control channel');
refresh(43);
restored.emit(motorFrame(43,motor(4300)));
assert.equal(element('jog').inert,false);
restored.close();
assert(run('feeds.head.paused'),'Viewer disconnect cancels scene streaming');
assert(run('retryTimer!==null'));
run('stopConnection()');
assert(run('retryTimer===null&&!retryEnabled'),'Explicit disconnect cancels automatic retries');
DatagramTransport.nextError=Object.assign(new Error('Sign in again'),{retryable:false});
await run("connectDatagrams('')");
assert(run('retryTimer===null&&!retryEnabled'),'Authentication failure stops retries');
console.log('Browser checks passed: feedback-only rendering, latency, safe recovery and retry.');

})().catch(error=>{console.error(error);process.exitCode=1;});
