'use strict';
const $=id=>document.getElementById(id);
let socket=null,current=null,session=null,token=null,owned=false,held=false,seq=0,lastAt=0,boot=null,view=null,pov=null,configured=false;
let pending=new Map(),samples=[],jointInputs=[],targets=[],lastPositions=[],latestFeedback=null;
let renderPending=false,lastSentAt=-Infinity,echoSeq=0,echoPending=new Map(),echoSamples=[],lastEchoAt=0;
let datagramConfig=null,routeFrame=null,routeAt=0,lastTick=-1;
let claimInFlight=false,operatorBusy=false,lastClaimAt=-Infinity;
let demo=null,canvasDrag=null,ballReset=null,blockScene=null;
function visualScene(){
  return blockScene?{blocks:blockScene}:current.arm.scene;
}
let cartTarget=null,toolPitch=3.0,steeringLimited=false;
let lastSessionSequence=-1,lastArmSequence=-1,lastChallengeAt=-Infinity;
const driveKeys=new Set();let lastDriveAt=0;
let movementSensitivity=1.5;
let admiralSignIn=null;
let feedbackArrivals=[],feedbackGapAt=0;
const feedbackTimeout=500,deviceSilenceTimeout=6000;
let retryTimer=null,retryDelay=500,retryEnabled=false,lastDeviceAt=null;
let interruption=null,lastRecovery=null,lastVerifiedRoute=null;
const format=(x,n=1)=>Number.isFinite(x)?x.toFixed(n):'—';
$('endpoint').textContent=location.host;
let benchView=null,expanded=null,armModel=null;
const feeds={};
for(const [id,canvasId] of [['wrist','gripper-view'],['head','head-view']]){
  const panel=$(id+'-panel'),button=$(id+'-expand');
  const feed=feeds[id]=new CameraFeed({id,canvas:$(canvasId),frame:$(id+'-frame'),tag:$(id+'-source'),status:$(id+'-status')});
  button.onclick=()=>{
    window.teleop?.end();
    stopGesture();
    if(expanded&&expanded!==button)expanded.onclick();
    const enlarge=expanded!==button;
    expanded=enlarge?button:null;
    panel.classList.toggle('expanded',enlarge);
    button.setAttribute('aria-pressed',String(enlarge));
    button.title=enlarge?'Restore camera size':'Enlarge camera';
    button.setAttribute('aria-label',button.title+' · '+(feed.scene?feed.role+' camera':id));
    button.focus?.();
  };
}
try{
  view=new ArmView($('arm'));
}catch(error){$('scene-overlay').textContent=error.message;}
let modelReady=!ArmView.loadModel,modelError=false;
if(view&&!modelReady){
  ArmView.loadModel().then(model=>{
    armModel=model;
    for(const renderer of [view,pov,benchView])renderer?.installModel(model);
    modelReady=true;
    cameraHealth();
  }).catch(error=>{modelError=true;console.error(error);});
}
function selectBench(state){
  const {head,wrist}=feeds;
  if(state.runtime==='dora'&&state.gem?.wrist_camera===true&&wrist.autoScene){
    wrist.showScene();
  }else if(wrist.scene)wrist.pauseScene();
  if(wrist.virtual&&view&&!pov){
    try{
      pov=new ArmView($('gripper-view'),{pov:true});
      if(armModel)pov.installModel(armModel);
    }catch(error){$('wrist-status').textContent=error.message;}
  }
  if(state.runtime==='dora'&&state.gem?.scene_camera===true&&head.autoScene){
    if(!head.scene){
      benchView=null;
      $('head-title').textContent='Scene camera';
      $('head-expand').setAttribute('aria-label','Enlarge scene camera');
      $('scene-note').hidden=false;
      head.attachPreview($('motor-preview'),$('motor-camera-status'));
      new ResizeObserver(([entry])=>{
        $('motors').style.setProperty('--camera-top',(entry.target.offsetHeight+8)+'px');
      }).observe(document.querySelector('header'));
    }
    $('motor-camera').hidden=!state.gem.arm||state.gem.arm.demo;
    head.showScene();
    return;
  }
  if(head.scene)head.pauseScene();
  // Wait for the device capabilities before creating a third WebGL renderer.
  if(head.virtual&&view&&!benchView){
    try{
      benchView=new ArmView($('head-view'),{head:true});
      if(armModel)benchView.installModel(armModel);
    }catch(error){$('head-status').textContent=error.message;}
  }
}
function cameraHealth(){
  const fresh=freshSimulationFeedback()&&!!latestFeedback&&(!isGem()||modelReady);
  feeds.wrist.setOnline(fresh&&!!pov?.q);
  feeds.head.setOnline(fresh&&!!benchView?.q);
}
function isGem(){return current?.arm?.joints?.length===8;}
function steeringPitch(){
  return isGem()?3.0:lastPositions.slice(1,4).reduce((a,b)=>a+b,0);
}

function message(text){$('command-message').textContent=text;}
function send(data){
  if(window.teleop?.live&&(data.type==='recording'||data.type==='target'&&!data.manual))return false;
  if(socket?.readyState!==1)return false;
  socket.send(JSON.stringify(data));return true;
}
const recordingControls=new RecordingControls($,send,leaveLiveMotion);
function recordingIsReplaying(){return recordingControls.replaying;}
function leaveLiveMotion(){
  stopGesture();
  if(demo)endDemo('');
  pending.clear();cartTarget=null;
  if(view)view.target=null;
}
function simulationLive(now=performance.now()){
  return !recordingIsReplaying()&&freshSimulationFeedback(now);
}
function freshSimulationFeedback(now=performance.now()){
  return current?.runtime==='dora'&&current.arm.simulated===true&&current.healthy&&lastAt>0&&now-lastAt<feedbackTimeout&&!document.hidden;
}
function targetCommand(flags={}){
  if(window.teleop?.live||!owned||!simulationLive()||!token)return;
  if(socket.bufferedAmount>4096){held=false;socket.close();return;}
  const now=performance.now();
  if(held&&!Object.keys(flags).length&&now-lastSentAt<19)return;
  lastSentAt=now;
  const command={type:'target',sequence:++seq,positions:targets.slice(),cartesian:!!cartTarget,tool_target:cartTarget||[0,0,0],tool_pitch:toolPitch,enabled:held,stop:false,reset_stop:false,freshness_token:token,...flags};
  if(send(command)){
    if(command.enabled||command.stop||command.reset_stop)pending.set(command.sequence,{at:performance.now(),session});
    if(pending.size>128)pending.delete(pending.keys().next().value);
    return command.sequence;
  }
}
function stopGesture(){
  window.teleop?.end();
  canvasDrag=null;
  driveKeys.clear();
  // Clear pointer state before notifying callbacks, so a rejection, lost focus
  // or ownership change cannot leave an old drag attached to the canvas.
  for(const controller of [view,pov].filter(Boolean))controller.cancelInteraction?.();
  if(!held)return;
  held=false;$('move').classList.remove('active');
  targetCommand({enabled:false});
}
function startGesture(sendNow=true){
  if(window.teleop?.live||demo||!owned||!simulationLive()||latestFeedback?.stop_latched)return false;
  canvasDrag=null;held=true;$('move').classList.add('active');if(sendNow)targetCommand();return true;
}
function configure(state){
  configured=true;const arm=state.arm;
  const gem=isGem();
  $('axis-count').textContent=(arm.joints.length-1)+' JOINTS + GRIPPER';
  $('model-name').textContent=gem?'GEM arm simulator':'Dora arm simulator';
  $('model-info').textContent=gem?'7 joints · PincOpen gripper':'Legacy 5-joint arm · Update the device image for GEM';
  if(arm.scene?.ball_home){
    const home=[...arm.scene.ball_home.slice(0,2),arm.scene.approach_height];
    ['x','y','z'].forEach((axis,i)=>$('tool-'+axis).value=format(home[i],3));
  }
  targets=(state.observations['arm/feedback']?.positions||arm.home).slice();
  $('joints').replaceChildren(...arm.joints.map((joint,i)=>{
    const row=document.createElement('div');row.className='joint';
    const title=document.createElement('label');title.className='joint-title';title.htmlFor='joint-'+i;
    const name=document.createElement('span');name.textContent=joint.label;
    const target=document.createElement('output');target.id='target-'+i;title.append(name,target);
    const input=document.createElement('input');input.type='range';input.id='joint-'+i;input.setAttribute('aria-label',joint.label+' target');
    input.min=joint.lower;input.max=joint.upper;input.step=i===targets.length-1?.001:.005;input.value=targets[i];input.disabled=true;
    input.addEventListener('input',()=>{cartTarget=null;if(view)view.target=null;targets[i]=Number(input.value);updateTargets();if(held)targetCommand();});
    input.addEventListener('pointerdown',()=>startGesture(false));
    input.addEventListener('keydown',e=>{if(!e.repeat&&['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key))startGesture(false);});
    input.addEventListener('keyup',stopGesture);
    const values=document.createElement('div');values.className='joint-values';
    const measured=document.createElement('span');measured.id='measured-'+i;measured.className='measured';
    const limit=document.createElement('span');limit.textContent=i===targets.length-1?'0–60 mm':format(joint.lower*180/Math.PI,0)+'° to '+format(joint.upper*180/Math.PI,0)+'°';
    values.append(measured,limit);row.append(title,input,values);jointInputs.push(input);return row;
  }));
  updateTargets();
}
function updateTargets(){
  targets.forEach((v,i)=>{jointInputs[i].value=v;$('target-'+i).textContent='target '+(i===targets.length-1?format(v*1000,0)+' mm':format(v*180/Math.PI,0)+'°');});
}
function health(){
  const elapsed=lastAt?performance.now()-lastAt:Infinity,live=elapsed<feedbackTimeout&&current?.runtime==='dora'&&current.healthy;
  const previousRecordingMode=recordingControls.state?.mode;
  recordingControls.update(current?.recording,freshSimulationFeedback(),session,token,boot);
  if(previousRecordingMode!=='replaying'&&recordingControls.state?.mode==='replaying')leaveLiveMotion();
  if(previousRecordingMode==='replaying'&&recordingControls.state?.mode==='idle'&&configured&&lastPositions.length===current.arm.joints.length){
    targets=lastPositions.slice();updateTargets();
  }
  if(datagramConfig&&lastAt&&elapsed>=feedbackTimeout)beginRecovery();
  if(retryEnabled&&socket?.readyState===1&&lastDeviceAt!==null&&performance.now()-lastDeviceAt>=deviceSilenceTimeout)socket.close();
  $('connection').className='badge '+(live?'live':'stale');
  $('connection').textContent=current&&current.runtime!=='dora'?'Waiting for Dora workload':live?'● Dora feedback live':interruption?'Recovering connection':lastAt?'Waiting for Dora feedback':'Connecting…';
  const loading=isGem()&&!modelReady;
  $('scene-overlay').hidden=!!view&&current?.runtime==='dora'&&!loading;
  if(view)$('scene-overlay').textContent=loading?
    (modelError?'GEM model unavailable. Reload to retry.':'Loading GEM geometry…'):
    current&&current.runtime!=='dora'?'Waiting for the Dora arm workload':'Connecting to the Dora arm…';
  $('feedback-hz').textContent=live?format(current.topics['joint_states'].hz,1):'—';
  cameraHealth();
  const virtualCount=Number(feeds.wrist.virtual)+Number(feeds.head.virtual);
  $('render-state').textContent=feeds.head.scene&&feeds.wrist.scene?'Dual USB':window.teleop?.live?'Waiting for USB':
    feeds.head.scene&&feeds.wrist.virtual?
    (recordingIsReplaying()?'Wrist replay · Scene independent':'Scene + virtual wrist'):
    !virtualCount?'External video':recordingIsReplaying()?'Virtual views · Replay':live?'Dora feedback':'Awaiting feedback';
  $('feedback-age').textContent=lastAt?format(elapsed,0)+' ms since browser received feedback':'Waiting for feedback';
  if(!live&&held)stopGesture();
  feedbackArrivals=feedbackArrivals.filter(sample=>performance.now()-sample.at<10000);
  const interruptions=feedbackArrivals.filter(sample=>sample.gap>60),peak=Math.max(0,...interruptions.map(sample=>sample.gap));
  $('delivery-health').hidden=interruptions.length<3;
  $('delivery-health').textContent='Feedback interruptions · '+interruptions.length+' gaps over 60 ms in 10 s · max '+format(peak,0)+' ms. Check local Wi-Fi; AirDrop/Handoff activity can interrupt delivery on a Mac.';
  const ready=!window.teleop?.live&&simulationLive()&&!current?.gem?.active&&owned&&!latestFeedback?.stop_latched;
  const manual=ready&&!demo,physics=!!current?.arm?.capabilities?.physics;
  for(const id of ['move','home','reach'])$(id).disabled=!manual;
  jointInputs.forEach(input=>input.disabled=!manual);
  $('operator').textContent=interruption?'Reconnecting':recordingIsReplaying()?'Replaying':demo?'Demo running':ready?'Ready to drive':'Simulation';
  $('drive-status').textContent=current&&current.runtime!=='dora'?'The selected device is serving a different arm workload.':demo?'':ready?'':current?.gem?.active?'Device has control':operatorBusy&&live?'Drag to drive when the other viewer is idle.':'';
  if(ballReset&&(!owned||ballReset.session!==session||ballReset.boot!==boot||recordingIsReplaying()||performance.now()>ballReset.deadline)){
    ballReset=null;
    message('Ball reset not confirmed. Check the simulator before retrying.');
  }
  $('demo-toggle').disabled=!demo&&(!!blockScene||!!ballReset||!(ready&&physics&&latestFeedback?.ball&&current.arm.scene));
  $('demo-toggle').textContent=demo?'End demo':'Scripted demo';
  $('scene-random').hidden=!current?.arm?.capabilities?.random_ball;
  $('scene-reset').disabled=!!blockScene||!manual||!physics||!!ballReset;
  $('scene-random').disabled=$('scene-reset').disabled||$('scene-random').hidden;
  for(const id of ['above-ball','at-ball','lift-ball','drop-zone','grip-close','grip-open','set-tool','tool-x','tool-y','tool-z'])$(id).disabled=!manual||!physics;
  for(const row of $('topics').children){const topic=current?.topics[row.dataset.topic];row.lastChild.textContent=live&&topic?.fresh?'Fresh':'Stale';row.lastChild.className=live&&topic?.fresh?'fresh':'old';}
}
function chart(){
  const c=$('chart'),box=c.getBoundingClientRect(),ratio=devicePixelRatio||1;c.width=box.width*ratio;c.height=box.height*ratio;
  const ctx=c.getContext('2d');ctx.scale(ratio,ratio);const w=box.width,h=box.height;
  ctx.strokeStyle='#e0e7e8';ctx.beginPath();ctx.moveTo(0,h-9);ctx.lineTo(w,h-9);ctx.stroke();
  const now=performance.now();samples=samples.filter(s=>now-s.at<30000);
  const ordered=samples.map(s=>s.ms).sort((a,b)=>a-b);
  $('latency-p95').textContent=ordered.length?'p95 '+format(ordered[Math.ceil(ordered.length*.95)-1],0)+' ms · last 30 s':'p95 — · no samples in the last 30 s';
  if(!ordered.length)$('latency').textContent='—';
  const max=Math.max(150,...samples.map(s=>s.ms));ctx.strokeStyle='#2152ee';ctx.lineWidth=2;ctx.beginPath();
  samples.forEach((s,i)=>{const x=w*(1-(now-s.at)/30000),y=h-9-s.ms/max*(h-18);i?ctx.lineTo(x,y):ctx.moveTo(x,y);});ctx.stroke();
  $('samples').textContent=samples.length+' measured commands';
}
function receiveFeedback(feedback,now){
  if(!feedback||!configured||current?.runtime!=='dora')return;
  if(!Array.isArray(feedback.positions)||feedback.positions.length!==current.arm.joints.length||
     !feedback.positions.every(Number.isFinite))return;
  if(Number.isFinite(feedback.tick)&&feedback.tick<lastTick)return;
  if(!Number.isFinite(feedback.tick)||feedback.tick>lastTick){
    if(feedbackGapAt)feedbackArrivals.push({at:now,gap:now-feedbackGapAt});
    feedbackGapAt=now;
    lastAt=now;
    retryDelay=500;
    if(interruption&&current?.healthy){
      lastRecovery={...interruption,restoredAt:now,reopened:interruption.socket!==socket};
      interruption=null;
      renderRecovery();
    }
  }
  if(Number.isFinite(feedback.tick))lastTick=feedback.tick;
  if(ballReset&&ballReset.session===feedback.session_id&&ballReset.boot===boot&&
     feedback.ball?.reset===ballReset.sequence&&!!feedback.ball.randomized===ballReset.randomize&&!feedback.replayed){
    message(ballReset.randomize?'New ball position confirmed.':'Ball restored to its starting position.');
    ballReset=null;
  }
  // Small bounces can toggle placed for a tick. Clear the last result
  // only for a different scene or a new grasp.
  if(!demo&&latestFeedback?.ball&&feedback.ball&&
     (latestFeedback.ball.reset!==feedback.ball.reset||feedback.ball.held))demoProgress('');
  latestFeedback=feedback;lastPositions=feedback.positions;
  if(current)current.observations['arm/feedback']=feedback;
  const sample=recordingIsReplaying()?null:pending.get(feedback.applied_sequence);
  if(sample&&sample.session===feedback.session_id){
    const ms=now-sample.at;samples=samples.filter(s=>now-s.at<30000);samples.push({at:now,ms});
    $('latency').textContent=format(ms,0);
    for(const key of pending.keys())if(key<=feedback.applied_sequence)pending.delete(key);
    const sorted=samples.map(s=>s.ms).sort((a,b)=>a-b),p95=sorted[Math.ceil(sorted.length*.95)-1];
    if(owned)send({type:'metrics',sequence:feedback.applied_sequence,command_feedback_rtt_ms:ms,p95_rtt_ms:p95,sample_count:samples.length});
    const p=feedback.pipeline;
    $('device-time').textContent=p?format(p.device_processing_ms,1)+' ms on device · '+format(Math.max(0,ms-p.device_processing_ms),1)+' ms rest of path':'Waiting for device timing';
    $('pipeline').textContent=p?'Device bridge → controller '+format(p.bridge_to_controller_ms,2)+' ms · controller → first driver step '+format(p.controller_to_driver_ms,2)+' ms':'Waiting for an applied command';
  }
  if(!renderPending&&!window.teleop?.live){
    renderPending=true;
    requestAnimationFrame(()=>{
      renderPending=false;const f=latestFeedback;if(!f||!configured||window.teleop?.live)return;
      // All virtual views use the same measured pose, including during replay.
      view?.setState(f.positions,current.arm.geometry,blockScene?null:f.ball,visualScene());
      for(const [id,renderer] of [['wrist',pov],['head',benchView]])
        if(feeds[id].virtual)renderer?.setState(f.positions,current.arm.geometry,blockScene?null:f.ball,visualScene());
      cameraHealth();
      $('ball-state').textContent=blockScene?
        (blockScene.items.some(b=>b.broken!=null)?blockScene.items.filter(b=>b.broken!=null).length+' SMASHED':blockScene.items.some(b=>b.held)?'GRASPED':blockScene.items.filter(b=>b.slot!==null).length+' / 4 IN TRAY'):f.ball?(f.ball.held?'BALL GRASPED':f.ball.placed?'BALL PLACED':'BALL FREE'):'Physics requires the updated device workload';
      $('task-status').textContent=ballReset?'Waiting for the simulator to reset the ball.':
        f.ball?.placed?'Placed. The ball is resting on the blue pad.':
        f.ball?.held?'Ball grasped. Lift and move over the blue pad.':
        f.ball?.randomized?'Ball at X '+format(f.ball.p[0]*1000,0)+' mm, Y '+format(f.ball.p[1]*1000,0)+' mm. Move it onto the blue pad.':
        'Move the orange ball onto the blue pad.';
      f.positions.forEach((v,i)=>$('measured-'+i).textContent='reported '+(i===targets.length-1?format(v*1000,0)+' mm':format(v*180/Math.PI,1)+'°'));
      $('mode').textContent=f.mode.replaceAll('_',' ');
      $('applied').textContent=f.applied_sequence?'Driver applied command #'+f.applied_sequence:'';
      $('tool').textContent=f.tool.map(v=>format(v,2)).join(' / ');
    });
  }
}
function receiveEcho(frame,now){
  const start=echoPending.get(frame.nonce);if(start===undefined)return;
  const ms=now-start;echoPending.delete(frame.nonce);lastEchoAt=now;
  echoSamples=echoSamples.filter(s=>now-s.at<30000);echoSamples.push({at:now,ms});
  const values=echoSamples.map(s=>s.ms).sort((a,b)=>a-b);
  $('echo').textContent=format(ms,1)+' ms browser ↔ device echo';
  $('echo-p95').textContent='Echo p95 '+format(values[Math.ceil(values.length*.95)-1],1)+' ms · no Dora scheduling';
}
// Motor updates are independent of the fragmented configuration snapshot.
// They can update measurements, never establish ownership or renew a challenge.
function receiveArm(frame){
  const a=frame.arm,g=current?.gem;
  if(!datagramConfig||!configured||!window.teleop?.live||!g?.arm?.admiral||
      !session||frame.session_id!==session||frame.boot_id!==boot||
      !Number.isSafeInteger(frame.session_sequence)||frame.session_sequence<=lastArmSequence||
      frame.session_sequence<lastSessionSequence||a?.admiral!==true||a.demo!==false||
      !a.can||!a.sts||!Number.isSafeInteger(a.feedback_ms)||a.feedback_ms<g.arm.feedback_ms)return;
  lastArmSequence=frame.session_sequence;
  if(frame.healthy===false)current.healthy=false;
  g.arm=a;
  g.active=frame.active!==false;
  g.busy=frame.busy!==false;
  for(const key of ['scene_camera','wrist_camera']){
    if(typeof frame[key]==='boolean')g[key]=frame[key];
  }
  selectBench(current);
  window.teleop.observe(current);
}
function receive(event){
    const frame=JSON.parse(event.data),receivedAt=performance.now();
    if(recordingControls.response(frame))return;
    if(frame.type==='route'){routeFrame=frame;routeAt=receivedAt;transport();return;}
    if(datagramConfig){
      lastDeviceAt=receivedAt;
      if(lastAt&&receivedAt-lastAt>=feedbackTimeout)beginRecovery();
      if(frame.type==='claimed'&&(frame.session_id!==session||!claimInFlight))return;
      if(frame.type==='released')return;
    }
    if(['claimed','released'].includes(frame.type)&&Number.isSafeInteger(frame.session_sequence)){
      if(frame.session_sequence<Math.max(lastSessionSequence,lastArmSequence))return;
      lastSessionSequence=frame.session_sequence;
    }
    if(frame.type==='pong'){receiveEcho(frame,receivedAt);return;}
    if(frame.type==='feedback'){if(frame.boot_id===boot)receiveFeedback(frame.feedback,receivedAt);return;}
    if(frame.type==='arm'){receiveArm(frame);return;}
    if(frame.type==='session'){
      if(configured&&frame.boot_id===boot&&applySession(frame)){
        current.healthy=frame.healthy;
        if(frame.recording)current.recording=frame.recording;
        health();
      }
      return;
    }
    if(frame.type==='claimed'){claimInFlight=false;operatorBusy=false;setOwnership(true);health();return;}
    if(frame.type==='released'){setOwnership(false);health();return;}
    if(frame.type==='error'){
      if(window.teleop?.engaged)window.teleop.end(frame.message);
      claimInFlight=false;
      if(frame.message==='Another operator owns control'){
        operatorBusy=true;
        if(canvasDrag&&!owned){stopGesture();message('Another viewer is moving the arm. Drag again when it stops.');}
        return;
      }
      if(frame.message==='Take control before sending a command'){setOwnership(false);return;}
      if(demo&&frame.message==='Command is stale; wait for fresh device feedback')return;
      stopGesture();
      if(demo)endDemo(frame.message);
      else message(frame.message);
      return;
    }
    if(frame.type!=='state')return;
    const state=frame.state,now=performance.now();
    if(boot!==state.boot_id){lastSessionSequence=lastArmSequence=-1;lastChallengeAt=-Infinity;cartTarget=null;if(view)view.target=null;stopGesture();owned=false;pending.clear();samples=[];configured=false;jointInputs=[];lastTick=-1;latestFeedback=null;boot=state.boot_id;}
    // Fast datagrams omit the cubes. Keep them from the last complete state.
    blockScene=state.observations['arm/feedback']?.blocks||null;
    if(latestFeedback&&latestFeedback.tick>state.observations['arm/feedback']?.tick)state.observations['arm/feedback']=latestFeedback;
    const previous=current;
    current=state;
    if(state.runtime!=='dora'){
      interruption=null;lastRecovery=null;lastAt=0;
      renderRecovery();
    }
    if(!applySession(frame)&&previous?.boot_id===state.boot_id){
      current.healthy=previous.healthy;
      current.recording=previous.recording;
    }
    if(state.gem?.arm?.admiral){
      // A full snapshot can take longer to arrive than several motor packets.
      // It must not roll back a stop, a torque lock or measured joint positions.
      if(previous?.boot_id===boot&&previous.gem?.arm?.admiral&&
         (frame.session_sequence<lastArmSequence||state.gem.arm.feedback_ms<previous.gem.arm.feedback_ms)){
        for(const key of ['arm','active','busy','scene_camera','wrist_camera'])state.gem[key]=previous.gem[key];
      }else if(Number.isSafeInteger(frame.session_sequence))lastArmSequence=frame.session_sequence;
    }
    window.teleop?.configure(state);
    selectBench(state);
    if(!configured){
      if(window.teleop?.live)configured=true;
      else configure(state);
    }
    receiveFeedback(state.observations['arm/feedback'],now);
    window.teleop?.observe(state);
    $('boot').textContent='Boot '+state.boot_id.slice(0,8);
    $('revision').textContent='Image '+state.image_revision;
    $('topics').replaceChildren(...Object.entries(state.topics).map(([name,t])=>{
      const tr=document.createElement('tr');tr.dataset.topic=name;
      for(const v of ['/'+name,t.type,t.target_hz?format(t.hz,1)+' / '+t.target_hz+' Hz':'On change',t.received,t.age_ms===null?'—':format(t.age_ms,0)+' ms','']){
        const td=document.createElement('td');td.textContent=v;tr.append(td);
      }return tr;
    }));
    health();
}
function applySession(frame){
  if(datagramConfig&&session!==frame.session_id){
    resetControl();lastSessionSequence=-1;
  }
  if(Number.isSafeInteger(frame.session_sequence)){
    if(frame.session_sequence<Math.max(lastSessionSequence,lastArmSequence))return false;
    lastSessionSequence=frame.session_sequence;
  }
  if(token!==frame.freshness_token)lastChallengeAt=performance.now();
  token=frame.freshness_token;session=frame.session_id;
  operatorBusy=!!frame.operator.busy;
  setOwnership(frame.operator.owned);
  return true;
}
function setOwnership(next){
  if(owned===next)return;
  owned=next;
  if(!owned){stopGesture();return;}
  claimInFlight=false;
  if(canvasDrag)return;
  cartTarget=null;
  if(!window.teleop?.live&&configured&&lastPositions.length===current.arm.joints.length){targets=lastPositions.slice();updateTargets();}
}
function maintainControlLease(){
  const now=performance.now();
  if(window.teleop?.engaged||canvasDrag||current?.gem?.active||!simulationLive(now)||!token||!session||now-lastClaimAt<500)return;
  if((!owned&&!operatorBusy)||(owned&&window.teleop?.live)){
    claimInFlight=send({type:'claim'});
    if(claimInFlight)lastClaimAt=now;
  }else if(owned&&latestFeedback?.stop_latched){
    if(targetCommand({enabled:false,reset_stop:true}))lastClaimAt=now;
  }
}
function resetControl(){
  window.teleop?.end();
  owned=false;
  stopGesture();
  lastArmSequence=-1;lastChallengeAt=-Infinity;
  window.teleop?.disconnect();
  session=null;token=null;claimInFlight=false;operatorBusy=false;lastClaimAt=-Infinity;pending.clear();
  cartTarget=null;if(view)view.target=null;
}
function resetConnection(){
  resetControl();
  for(const feed of Object.values(feeds))if(feed.scene)feed.pauseScene();
  lastSessionSequence=-1;lastDeviceAt=null;lastAt=0;lastTick=-1;
  latestFeedback=null;routeFrame=null;lastVerifiedRoute=null;lastEchoAt=0;echoPending.clear();
  feedbackArrivals=[];feedbackGapAt=0;
  health();
}
function beginRecovery(){
  if(interruption||!lastAt)return;
  interruption={startedAt:lastAt,socket,route:lastVerifiedRoute};
  stopGesture();
  claimInFlight=false;pending.clear();
  if(!demo)message('');
  renderRecovery();
}
function renderRecovery(){
  const status=$('connection-recovery');
  status.hidden=!interruption&&!lastRecovery;
  status.classList.toggle('restored',!!lastRecovery&&!interruption);
  if(interruption){status.textContent='Restoring live feedback…';return;}
  if(!lastRecovery)return;
  const {startedAt,restoredAt,reopened,route,after}=lastRecovery;
  let detail=reopened?'Local client reconnected':'';
  if(!reopened&&route?.edgewire_session&&after?.edgewire_session){
    detail=route.edgewire_session===after.edgewire_session?'EdgeWire session retained':'EdgeWire session replaced by the SDK';
  }
  if(route&&after){
    const changed=!reopened&&route.edgewire_path&&after.edgewire_path&&route.edgewire_path!==after.edgewire_path;
    detail+=(detail?' · ':'')+(route.path===after.path?after.path+(changed?' route changed':''):route.path+' → '+after.path);
  }
  status.textContent='Dora feedback restored after '+format((restoredAt-startedAt)/1000,2)+' s'+(detail?' · '+detail:'');
}
function clearRetry(){
  if(retryTimer!==null)clearTimeout(retryTimer);
  retryTimer=null;
}
function scheduleReconnect(){
  if(!retryEnabled||socket||retryTimer!==null)return;
  retryTimer=setTimeout(()=>{
    retryTimer=null;
    if(admiralSignIn)admiralSignIn.openConnection();
    else connectDatagrams('');
  },retryDelay);
  retryDelay=Math.min(retryDelay*2,5000);
}
function stopConnection(){
  retryEnabled=false;clearRetry();
  const previous=socket;
  if(demo)endDemo('');
  stopGesture();
  socket=null;interruption=null;lastRecovery=null;lastVerifiedRoute=null;
  resetConnection();previous?.close();renderRecovery();
}
function datagramClosed(link){
  if(socket!==link)return;
  beginRecovery();
  socket=null;resetConnection();
  admiralSignIn?.ended();
  $('connection-summary').textContent=retryEnabled?'Reconnecting…':'Reconnect';
  $('gateway-status').textContent=retryEnabled?'Reconnecting to the device…':'Session ended. Connect again to resume.';
  scheduleReconnect();
}
function connect(){
  const link=new WebSocket((location.protocol==='https:'?'wss:':'ws:')+location.host+'/ws');
  socket=link;link.onmessage=receive;
  link.onclose=()=>{if(socket===link){socket=null;resetConnection();setTimeout(connect,1000);}};
  link.onerror=()=>message('Connection interrupted; waiting for fresh device feedback.');
}
async function connectDatagrams(credential){
  if(socket)return false;
  clearRetry();
  retryEnabled=!credential&&(!!admiralSignIn||datagramConfig.auth_mode==='configured'||datagramConfig.development_udp);
  let opened=false;
  const link=new DatagramTransport(datagramConfig,credential,event=>{if(socket===link)receive(event);},()=>{if(opened)datagramClosed(link);});
  socket=link;
  $('gateway-connect').disabled=true;$('gateway-status').textContent='Opening the EdgeWire device session…';
  try{
    await link.open();
    if(socket!==link)return false;
    if(link.readyState!==1)throw new Error('Connection closed');
    opened=true;lastDeviceAt=performance.now();
    $('gateway-login').open=false;$('connection-summary').textContent='Connection';
    $('gateway-status').textContent='Device session open.';
    return true;
  }catch(error){
    if(socket!==link)return false;
    socket=null;link.close();
    if(error.retryable===false)retryEnabled=false;
    $('gateway-status').textContent=error.message+(retryEnabled?' Retrying automatically.':'');
    if(!retryEnabled){$('gateway-login').open=true;interruption=null;renderRecovery();}
    scheduleReconnect();
    return false;
  }finally{
    if(!socket||socket===link)$('gateway-connect').disabled=false;
  }
}
$('gateway-form').onsubmit=e=>{e.preventDefault();const credential=$('access-token').value;$('access-token').value='';connectDatagrams(credential);};
document.addEventListener('pointerdown',e=>{if(canvasDrag?.finishUntil)stopGesture();const menu=$('gateway-login');if(menu.open&&!menu.contains(e.target))menu.open=false;});
document.addEventListener('keydown',e=>{if(e.key==='Escape'){$('gateway-login').open=false;expanded?.onclick();}});
$('home').onclick=()=>{if(current){cartTarget=null;if(view)view.target=null;targets=current.arm.home.slice();updateTargets();message('Home target selected. Press and hold Move to target to execute.');}};
$('reach').onclick=()=>{cartTarget=null;if(view)view.target=null;targets=isGem()?[1.17,0,0,1.09,0,.09,0,.06]:[.65,.85,.5,-.35,.4,.02];updateTargets();message('Reach target selected. Press and hold Move to target to execute.');};
// Mirror dora_arm.model.inverse_kinematics so steering stops at the same
// boundary as the controller. The device still solves and checks each move.
function reachableGem(point,pitch,geometry,joints){
  if(point.length!==3||!point.every(Number.isFinite)||point[2]<.024||point.some(v=>Math.abs(v)>1.4)
    ||!Number.isFinite(pitch)||pitch< -3.6||pitch>4.6)return false;
  const [base,shoulder,upper,elbow,lower,wrist,hand]=geometry.offsets;
  const [tx,,tz]=geometry.tool_offset;
  const {sin,cos,atan2,hypot}=Math, unit=x=>Math.max(-1,Math.min(1,x));
  const a=-upper[2]-elbow[2],b=-lower[2]-wrist[2];
  const dx=shoulder[0]+upper[0]+elbow[0],dy=elbow[1]+lower[1]+wrist[1];
  const theta=Math.PI-pitch;
  let reach=0,lean=0,flex=0;
  // Hold the two twists neutral. Refine the wrist offset, solving the elbow
  // angle by the cosine rule and the two shoulder angles in each iteration.
  for(let i=0;i<16;i++){
    const sr=sin(reach),cr=cos(reach),sl=sin(lean),cl=cos(lean);
    const bend=atan2(sin(reach-theta),cl*cos(reach-theta));
    const u=(hand[0]+tx)*cos(bend)+hand[2]*sin(bend),v=hand[1];
    const w=-(hand[0]+tx)*sin(bend)+hand[2]*cos(bend);
    const x=point[0]-base[0]+tz*sin(theta)-(cr*u+sr*(sl*v-cl*w));
    const y=point[1]-base[1]-shoulder[1]-(cl*v+sl*w);
    const z=point[2]-base[2]-tz*cos(theta)-(sr*u-cr*(sl*v-cl*w));
    const cosine=(x*x+y*y+z*z-dy*dy-a*a-dx*dx-b*b)/(2*b*hypot(a,dx));
    flex=Math.acos(unit(cosine))-atan2(dx,a);
    const length=a+b*cos(flex);
    const nextLean=atan2(dy,length)-Math.asin(unit(y/hypot(dy,length)));
    const nextReach=atan2(x,-z)-atan2(dx-b*sin(flex),sin(nextLean)*dy+cos(nextLean)*length);
    if(Math.abs(reach-nextReach)+Math.abs(lean-nextLean)<1e-10)break;
    reach=nextReach;lean=nextLean;
  }
  const bend=atan2(sin(reach-theta),cos(lean)*cos(reach-theta));
  const roll=Math.asin(-sin(lean)*cos(reach-theta));
  const q=[reach,lean,0,flex,0,flex-bend,roll,0];
  if(q.some((v,i)=>v<joints[i].lower||v>joints[i].upper))return false;
  const {points}=ArmView.gemPose(q,geometry);
  return points.slice(0,7).every(p=>p[2]>=.045)&&hypot(...points[7].map((v,i)=>v-point[i]))<=1e-6;
}

function reachableTool(point,pitch=toolPitch){
  const arm=current?.arm,g=arm?.geometry,joints=arm?.joints;
  if(isGem())return reachableGem(point,pitch,g,joints);
  if(!g?.links||joints?.length!==6)return true;
  const [x,y,z]=point,radius=Math.hypot(x,y),yaw=radius>.001?Math.atan2(y,x):lastPositions[0];
  if(!point.every(Number.isFinite)||z<.024||z>1.4||radius>1.2)return false;
  const [a,b,c]=g.links,r=radius-(c+.15)*Math.sin(pitch),h=z-g.base_height-(c+.15)*Math.cos(pitch);
  const cosine=(r*r+h*h-a*a-b*b)/(2*a*b);if(Math.abs(cosine)>1.0000001)return false;
  const angle=Math.acos(Math.max(-1,Math.min(1,cosine)));
  return [angle,-angle].some(elbow=>{
    const shoulder=Math.atan2(r,h)-Math.atan2(b*Math.sin(elbow),a+b*Math.cos(elbow));
    const q=[yaw,shoulder,elbow,pitch-shoulder-elbow,lastPositions[4],targets[targets.length-1]];
    if(q.some((value,i)=>value<joints[i].lower||value>joints[i].upper))return false;
    let height=g.base_height,p=0;
    return g.links.every((length,i)=>{p+=q[i+1];height+=length*Math.cos(p);return height>=.08;});
  });
}
function constrainSteering(point){
  if(reachableTool(point)){if(steeringLimited)message('Driving · release the mouse or keys to hold.');steeringLimited=false;return point.slice();}
  const from=cartTarget&&reachableTool(cartTarget)?cartTarget:latestFeedback?.tool;
  if(!from||!reachableTool(from))return null;
  let lo=0,hi=1;
  for(let i=0;i<16;i++){
    const fraction=(lo+hi)/2,p=from.map((v,j)=>v+(point[j]-v)*fraction);
    if(reachableTool(p))lo=fraction;else hi=fraction;
  }
  steeringLimited=true;message('Reach limit · steer back toward the tray or change height.');
  return from.map((v,j)=>v+(point[j]-v)*lo);
}
function selectToolTarget(point,pitch=3.0){
  if(!current?.arm?.capabilities?.cartesian){message('Update the device workload to use tool targets.');return;}
  if(point.length!==3||!point.every(Number.isFinite)){message('Enter three finite tool coordinates in metres.');return;}
  cartTarget=point.slice();toolPitch=pitch;targets=lastPositions.slice();
  if(view){view.target=cartTarget.slice();view.draw?.();}
  ['x','y','z'].forEach((axis,i)=>$('tool-'+axis).value=format(point[i],3));
  updateTargets();message('Tool target selected. Hold Move to execute through the Dora controller.');
}
$('set-tool').onclick=()=>selectToolTarget(['x','y','z'].map(a=>Number($('tool-'+a).value)));
$('above-ball').onclick=()=>{const b=latestFeedback?.ball;if(b)selectToolTarget([b.p[0],b.p[1],current?.arm.scene?.approach_height||.18]);};
$('at-ball').onclick=()=>{const b=latestFeedback?.ball;if(b)selectToolTarget([b.p[0],b.p[1],Math.max(.026,b.p[2])]);};
$('lift-ball').onclick=()=>{const p=latestFeedback?.tool;if(p)selectToolTarget([p[0],p[1],current?.arm.scene?.lift_height||.24]);};
$('drop-zone').onclick=()=>{const p=current?.arm.scene?.drop_zone;if(p)selectToolTarget([p[0],p[1],current.arm.scene.lift_height||.24]);};
function requestBallReset(randomize=false){
  if(blockScene||ballReset||demo||!owned||!simulationLive()||latestFeedback?.stop_latched||
     !current.arm.capabilities?.physics||(randomize&&!current.arm.capabilities.random_ball))return;
  stopGesture();
  cartTarget=null;if(view)view.target=null;
  targets=lastPositions.slice();updateTargets();
  const sequence=targetCommand({enabled:false,cartesian:false,reset_scene:true,random_ball:randomize});
  if(!sequence)return;
  ballReset={session,boot,sequence,randomize,deadline:performance.now()+1500};
  demoProgress('');
  message('Ball reset requested on the Dora simulator.');
  health();
  return sequence;
}
$('scene-reset').onclick=()=>requestBallReset();
$('scene-random').onclick=()=>requestBallReset(true);
function demoProgress(text){
  const status=$('demo-progress');
  if(status.textContent!==text)status.textContent=text;
  status.hidden=!text;
}
function endDemo(text){
  demo=null;
  targetCommand({enabled:false});
  demoProgress(text);
  health();
}
$('demo-toggle').onclick=()=>{
  if(demo){endDemo('');return;}
  if(ballReset||!owned||!simulationLive()||!latestFeedback?.ball||!current.arm.scene||latestFeedback.stop_latched)return;
  stopGesture();
  const ball=latestFeedback.ball;
  const useCurrent=ball.randomized&&!ball.held&&!ball.placed;
  demo={step:0,moves:null,useCurrent,resetSequences:new Set(),resetAt:-Infinity,deadline:performance.now()+8000};
  demoProgress(useCurrent?'Using the current ball position':'Resetting the ball');
  health();
};
function runDemoStep(now){
  if(!owned||!simulationLive(now)||latestFeedback?.stop_latched||!latestFeedback?.ball){
    demo.deadline=now+8000;
    return;
  }
  if(now>=demo.deadline){endDemo('Demo paused before reaching the next step.');return;}
  const feedback=latestFeedback,ball=feedback.ball;
  if(!demo.moves){
    if(!demo.useCurrent&&(feedback.session_id!==session||!demo.resetSequences.has(ball.reset))){
      if(now-demo.resetAt>=500){
        const reset=targetCommand({enabled:false,cartesian:false,reset_scene:true});
        if(reset){demo.resetAt=now;demo.resetSequences.add(reset);}
      }
      return;
    }
    demo.ballReset=ball.reset;
    const scene=current.arm.scene,[x,y]=ball.p,[dropX,dropY]=scene.drop_zone;
    const lift=scene.lift_height||.24;
    demo.moves=[
      {label:'Opening the gripper',gap:.06},
      {label:'Approaching the ball',point:[x,y,scene.approach_height||.18],gap:.06},
      {label:'Lowering to the ball',point:[x,y,Math.max(.026,ball.p[2])],gap:.06},
      {label:'Gripping the ball',gap:.035,confirmed:state=>state.held},
      {label:'Lifting the ball',point:[x,y,lift],gap:.035,confirmed:state=>state.held&&state.p[2]>=lift-.02},
      {label:'Moving to the blue pad',point:[dropX,dropY,lift],gap:.035,confirmed:state=>state.held},
      {label:'Releasing the ball',gap:.06,confirmed:state=>!state.held&&state.placed}
    ];
    demo.deadline=now+8000;
  }
  if(current.arm.capabilities?.random_ball&&ball.reset!==demo.ballReset){
    endDemo('The ball was reset during the demo.');return;
  }
  const move=demo.moves[demo.step];
  demoProgress(move.label);
  const reached=!move.point||Math.hypot(...move.point.map((target,i)=>target-feedback.tool[i]))<.012;
  const gripperReady=Math.abs(feedback.positions.at(-1)-move.gap)<.0015;
  if(reached&&gripperReady&&(!move.confirmed||move.confirmed(ball))){
    demo.step++;
    demo.deadline=now+8000;
    if(demo.step===demo.moves.length)endDemo('Ball delivered to the blue pad.');
    return;
  }
  const positions=feedback.positions.slice();
  positions[positions.length-1]=move.gap;
  targetCommand({enabled:true,positions,cartesian:!!move.point,tool_target:move.point||[0,0,0],tool_pitch:3.0});
}
for(const [id,gap] of [['grip-open',.06],['grip-close',.035]]){
  const act=()=>{if(demo||!owned||current?.gem?.active)return;cartTarget=null;if(view)view.target=null;targets=lastPositions.slice();targets[targets.length-1]=blockScene&&gap===.035 ? .022 : gap;updateTargets();startGesture();};
  $(id).addEventListener('pointerdown',e=>{e.preventDefault();$(id).setPointerCapture(e.pointerId);act();});
  $(id).addEventListener('keydown',e=>{if([' ','Enter'].includes(e.key)){e.preventDefault();if(!e.repeat)act();}});
  $(id).addEventListener('keyup',stopGesture);
}
for(const controller of [view,pov].filter(Boolean)){
  controller.onSelect=part=>{$('selection-label').textContent=part.label;};
  controller.onEdit=edit=>{
    if(window.teleop?.live)return false;
    if(edit.phase==='end'){
      if(!canvasDrag||edit.cancelled||!canvasDrag.moved){stopGesture();return;}
      // Give a quick drop the same final pose as a drag held until the arm arrives.
      canvasDrag.finishUntil=performance.now()+3500;
      return;
    }
    if(edit.phase==='start'){
      if(demo||current?.gem?.active||!simulationLive()||!token||!session||latestFeedback?.stop_latched||!current.arm.capabilities?.cartesian)return false;
      stopGesture();
      const now=performance.now();
      if(!owned){
        claimInFlight=send({type:'claim',take_idle:true});lastClaimAt=now;
        if(!claimInFlight)return false;
      }
      targets=lastPositions.slice();cartTarget=null;
      if(edit.kind==='tool'||edit.kind==='drive')selectToolTarget(edit.point,edit.kind==='drive'&&reachableTool(edit.point,3.0)?3.0:steeringPitch());
      canvasDrag={moved:false,claimUntil:now+1000,finishUntil:0};
      held=true;message('');return true;
    }
    if(!canvasDrag||!held)return;
    if(edit.kind==='tool'||edit.kind==='drive'){
      const next=constrainSteering(edit.point);if(!next)return;cartTarget=next;view.target=cartTarget.slice();
      ['x','y','z'].forEach((axis,i)=>$('tool-'+axis).value=format(cartTarget[i],3));
    }else{
      cartTarget=null;view.target=null;
      targets=edit.positions.map((v,i)=>Math.max(current.arm.joints[i].lower,Math.min(current.arm.joints[i].upper,v)));updateTargets();
    }
    canvasDrag.moved=true;targetCommand();view.draw?.();
  };
}
function driveMode(active){
  stopGesture();if(view)view.driveMode=active;
  $('drive-mode').classList[active?'add':'remove']('primary');$('orbit-mode').classList[active?'remove':'add']('primary');
  $('drive-mode').setAttribute('aria-pressed',String(active));$('orbit-mode').setAttribute('aria-pressed',String(!active));
  $('selection-label').textContent=active?'Drive mode · drag to steer the gripper':'Orbit mode · select a tool or joint to drag';
}
$('drive-mode').onclick=()=>driveMode(true);$('orbit-mode').onclick=()=>driveMode(false);
function setMovementSensitivity(value,remember=true){
  const requested=Number(value);
  stopGesture();
  movementSensitivity=Number.isFinite(requested)?Math.max(.5,Math.min(3,Math.round(requested*4)/4)):1.5;
  for(const controller of [view,pov].filter(Boolean))controller.sensitivity=movementSensitivity;
  $('movement-sensitivity').value=movementSensitivity;
  $('movement-sensitivity-value').textContent=format(movementSensitivity,2).replace(/0$/,'')+'×';
  $('movement-speed').textContent='Keyboard up to '+format(.16*movementSensitivity,2)+' m/s';
  if(remember){try{localStorage.setItem('admiral.arm.sensitivity',String(movementSensitivity));}catch(_){}}
}
$('movement-sensitivity').addEventListener('input',e=>setMovementSensitivity(e.target.value));
for(const [id,value] of [['sensitivity-precision',.5],['sensitivity-normal',1.5],['sensitivity-fast',3]])$(id).onclick=()=>setMovementSensitivity(value);
try{setMovementSensitivity(localStorage.getItem('admiral.arm.sensitivity')||1.5,false);}catch(_){setMovementSensitivity(1.5,false);}
const steeringCodes=['KeyW','KeyA','KeyS','KeyD','KeyQ','KeyE','KeyF','KeyR'];
window.addEventListener('keydown',e=>{
  if(window.teleop?.live||!steeringCodes.includes(e.code)||e.ctrlKey||e.metaKey||e.altKey||['INPUT','TEXTAREA','SELECT'].includes(e.target?.tagName)||e.target?.isContentEditable)return;
  if(demo||current?.gem?.active||!owned||!simulationLive()||!current.arm.capabilities?.cartesian)return;
  if(e.repeat&&!driveKeys.has(e.code))return;
  if(canvasDrag)stopGesture();
  e.preventDefault();driveKeys.add(e.code);
});
window.addEventListener('keyup',e=>{if(driveKeys.delete(e.code)){e.preventDefault();if(!driveKeys.size)stopGesture();}});
setInterval(()=>{
  const now=performance.now(),dt=Math.min(.04,Math.max(0,(now-lastDriveAt)/1000));lastDriveAt=now;
  if(!driveKeys.size)return;
  if(!owned||!current?.healthy||now-lastAt>=500){stopGesture();return;}
  if(!held){cartTarget=latestFeedback.tool.slice();toolPitch=reachableTool(cartTarget,3.0)?3.0:steeringPitch();targets=lastPositions.slice();if(!startGesture(false)){driveKeys.clear();return;}}
  const normalize=v=>{const n=Math.hypot(v[0],v[1])||1;return [v[0]/n,v[1]/n,0];};
  const right=normalize(pov?.camera?.x||[1,0,0]),up=normalize(pov?.camera?.y||[0,1,0]);
  const horizontal=Number(driveKeys.has('KeyD'))-Number(driveKeys.has('KeyA'));
  const forward=Number(driveKeys.has('KeyW'))-Number(driveKeys.has('KeyS'));
  const vertical=Number(driveKeys.has('KeyE'))-Number(driveKeys.has('KeyQ'));
  const direction=right.map((v,i)=>v*horizontal+up[i]*forward+(i===2?vertical:0)),length=Math.max(1,Math.hypot(...direction));
  const requested=cartTarget.map((v,i)=>v+direction[i]/length*.16*movementSensitivity*dt);
  requested[2]=Math.max(.026,requested[2]);
  const delta=requested.map((v,i)=>v-latestFeedback.tool[i]),distance=Math.hypot(...delta);
  const bounded=distance>.05?latestFeedback.tool.map((v,i)=>v+delta[i]*.05/distance):requested;
  const constrained=constrainSteering(bounded);if(!constrained){stopGesture();message('Select a reachable tool pose before steering.');return;}cartTarget=constrained;
  if(driveKeys.has('KeyF'))targets[targets.length-1]=.035;
  if(driveKeys.has('KeyR'))targets[targets.length-1]=.06;
  if(view)view.target=cartTarget.slice();
  ['x','y','z'].forEach((axis,i)=>$('tool-'+axis).value=format(cartTarget[i],3));
  updateTargets();targetCommand();
},20);
$('move').addEventListener('pointerdown',e=>{e.preventDefault();$('move').setPointerCapture(e.pointerId);startGesture();});
$('move').addEventListener('keydown',e=>{if([' ','Enter'].includes(e.key)){e.preventDefault();if(!e.repeat)startGesture();}});
$('move').addEventListener('keyup',stopGesture);
window.addEventListener('pointerup',()=>{if(!window.teleop?.live&&!canvasDrag?.finishUntil)stopGesture();});window.addEventListener('pointercancel',stopGesture);window.addEventListener('blur',stopGesture);
document.addEventListener('visibilitychange',()=>{
  if(document.hidden){
    stopGesture();
    for(const feed of Object.values(feeds))if(feed.scene)feed.pauseScene();
  }
});
window.addEventListener('pagehide',stopConnection);
window.addEventListener('pageshow',event=>{if(event.persisted)start();});
window.addEventListener('online',()=>{
  if(retryTimer===null)return;
  clearRetry();
  if(admiralSignIn)admiralSignIn.openConnection();
  else connectDatagrams('');
});
setInterval(()=>{
  if(window.teleop?.live)return;
  const now=performance.now();
  if(canvasDrag){
    if(!owned){
      if(now>=canvasDrag.claimUntil){stopGesture();return;}
      if(now-lastClaimAt>=300){claimInFlight=send({type:'claim',take_idle:true});lastClaimAt=now;}
      return;
    }
    if(!canvasDrag.moved)return;
    if(canvasDrag.finishUntil){
      const arrived=cartTarget?Math.hypot(...latestFeedback.tool.map((v,i)=>v-cartTarget[i]))<.0045:
        latestFeedback.positions.every((v,i)=>Math.abs(v-targets[i])<(i===targets.length-1?.0008:.005));
      if(arrived||now>=canvasDrag.finishUntil){stopGesture();return;}
    }
    targetCommand();
  }else if(demo)runDemoStep(now);
  else if(owned&&(held||now-lastSentAt>150))targetCommand();
},20);
setInterval(maintainControlLease,100);
setInterval(health,100);setInterval(chart,250);
setInterval(()=>{
  const now=performance.now();
  if(socket?.readyState===1&&socket.bufferedAmount<4096){
    for(const [nonce,at] of echoPending)if(now-at>2000)echoPending.delete(nonce);
    const nonce=++echoSeq;if(send({type:'ping',nonce}))echoPending.set(nonce,now);
  }
  if(now-lastEchoAt>2000){$('echo').textContent='Browser ↔ device echo unavailable';$('echo-p95').textContent='Waiting for a fresh echo';}
},250);
async function transport(){
  try{
    const value=datagramConfig?(routeFrame&&performance.now()-routeAt<1500?routeFrame:{mode:'webtransport',path:'Awaiting a verified device connection'}):await(await fetch('/viewer/transport',{cache:'no-store'})).json();
    const verified=['edgewire','webtransport-edgewire'].includes(value.mode)&&value.authenticated&&value.forward_running;
    if(datagramConfig&&verified){
      lastVerifiedRoute=value;
      if(lastRecovery&&!lastRecovery.after&&routeAt>=lastRecovery.restoredAt){lastRecovery.after=value;renderRecovery();}
    }
    $('route-badge').className='badge '+(verified?'live':'local');
    const awaitingDevice=datagramConfig&&!datagramConfig.development_udp&&!verified;
    $('route-badge').textContent=verified?'EDGEWIRE AUTHENTICATED':interruption?'RECOVERING':awaitingDevice?'AWAITING DEVICE CONNECTION':'LOCAL / UNVERIFIED ROUTE';
    $('transport-title').textContent=verified?(datagramConfig&&current?.runtime==='dora'?'QUIC browser connection → EdgeWire → Dora':'Live EdgeWire connection to your Admiral device'):interruption?'Admiral device connection interrupted':awaitingDevice?'Connect to your Admiral device':'Local preview — EdgeWire is not connected';
    const lastPath=interruption?.route?.path;
    $('path').textContent=verified?value.path:awaitingDevice?(lastPath?'Last path · '+lastPath:'Selecting a path…'):value.path||'No verified EdgeWire session';
    const freshRtt=verified&&Number.isFinite(value.transport_rtt_ms)&&value.transport_rtt_age_ms<5000;
    $('transport-rtt').textContent=freshRtt?format(value.transport_rtt_ms,0):'—';
    $('transport-rtt-source').textContent=freshRtt?(datagramConfig?'Gateway ↔ device · EdgeWire SDK RTT':'Live EdgeWire SDK estimate'):'SDK RTT unavailable on this viewer';
    $('gateway-time').textContent=Number.isFinite(value.gateway_forward_ms)?format(value.gateway_forward_ms,2)+' ms gateway forwarding · '+value.gateway_dropped+' gateway drops':'';
    const deviceID=value.device_id||datagramConfig?.device_id;
    const account=admiralSignIn?.state;
    const deviceName=value.device_name||(deviceID&&account&&account.device_id===deviceID?account.device_name:'');
    const namedDevice=!!deviceID&&!datagramConfig?.development_udp;
    $('connected-device').hidden=!namedDevice;$('device-details').hidden=!namedDevice;
    $('connected-device-name').textContent=deviceName||deviceID?.slice(0,8)||'';
    $('connected-device-name').href=(datagramConfig?.staging?'https://staging.admrl.co':'https://app.admrl.co')+'/devices/'+encodeURIComponent(deviceID||'');
    $('connected-device-name').title=deviceID||'';
    $('connected-device-path').textContent=verified?'Admiral · EdgeWire · '+(value.path||'connected'):'Admiral · awaiting EdgeWire authentication';
    $('connected-device-id').textContent=deviceID||'';
    $('connected-device-service').textContent='Service: '+(value.service||datagramConfig?.service||'arm-realtime');
    $('connected-device-verification').textContent=verified?'Device identity verified by EdgeWire':'Waiting for authenticated device identity';
    $('device-label').textContent=deviceName||'Admiral device';
    $('device-id').textContent=value.device_id||datagramConfig?.device_id||'Local Dora workload';
    $('transport-note').textContent=value.message||(datagramConfig?(admiralSignIn?'Sign in with Admiral to connect. The local app handles EdgeWire tokens.':'This gateway hosts the interface and connects it to your device through EdgeWire. Enter a scoped token to connect.'):'Start the local client with make run for an authenticated EdgeWire connection.');
    $('fingerprint').textContent=value.device_fingerprint?'Authenticated device SHA256:'+value.device_fingerprint:(awaitingDevice?'Connection evidence: waiting for device authentication':'Connection evidence: local preview only');
  }catch(_){$('transport-title').textContent='Connection route unavailable';$('route-badge').textContent='UNVERIFIED';}
}
async function start(){
  try{const cfg=await(await fetch('/viewer/transport',{cache:'no-store'})).json();
    if(cfg.mode==='webtransport'){
      datagramConfig=cfg;$('gateway-login').hidden=false;
      if(cfg.auth_mode==='local'){
        admiralSignIn=new AdmiralSignIn(()=>connectDatagrams(''),stopConnection);
        await admiralSignIn.refresh();
      }else if(cfg.auth_mode==='configured'||cfg.development_udp){
        $('access-token').hidden=true;
        $('gateway-description').textContent='The local client handles the device connection.';
        await connectDatagrams('');
      }
    }
    else connect();
  }catch(error){message('Cannot load connection settings: '+error.message);}
  transport();
}
start();setInterval(transport,750);
