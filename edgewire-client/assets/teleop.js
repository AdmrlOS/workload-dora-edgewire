'use strict';
// The live view always uses encoders. A press authorises one short-lived
// gesture, never a move to a pose left in the other workspace.
(() => {
  const rad=Math.PI/180, clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
  const sub=(a,b)=>a.map((x,i)=>x-b[i]);
  const dot=(a,b)=>a.reduce((s,x,i)=>s+x*b[i],0);
  const cross=([x,y,z],[u,v,w])=>[y*w-z*v,z*u-x*w,x*v-y*u];
  const unit=v=>v.map(x=>x/(Math.hypot(...v)||1));
  const basis=(forward,up)=>{
    const x=unit(cross(forward,up));
    return {x,y:unit(cross(x,forward))};
  };
  function cameraPlane(source,q,geometry,orbit){
    if(source==='model')return orbit;
    const mount=geometry.cameras[source];
    if(source==='head')return basis(mount.forward,mount.up);
    const frame=ArmView.gemPose(q,geometry).frames[6];
    return basis(ArmView.point(frame,mount.forward,0),ArmView.point(frame,mount.up,0));
  }

  // Damped least-squares translation of the measured tip. Stay on the
  // current elbow/twist branch, including when nearly straight. The worker
  // independently enforces bench travel, braking clearance and pace.
  function translate(q,geometry,delta){
    const {frames,points}=ArmView.gemPose(q,geometry),tip=points[7];
    const columns=frames.map((m,i)=>cross(ArmView.point(m,geometry.axes[i],0),sub(tip,points[i])));
    const rows=[0,1,2].map(i=>[0,1,2].map(j=>columns.reduce((v,c)=>v+c[i]*c[j],i===j?.0036:0)));
    const [a,b,c]=rows,bc=cross(b,c),det=dot(a,bc);
    const gain=Math.max(1,Math.hypot(...delta)/.013);
    const weight=[bc,cross(c,a),cross(a,b)].map(v=>dot(v,delta)/(gain*det));
    const dq=columns.map(v=>dot(v,weight)),scale=Math.max(1,...dq.map(v=>Math.abs(v)/(.075)));
    return [...dq.map((v,i)=>q[i]+v/scale),q[7]];
  }
  function measured(state){
    if(!Array.isArray(state?.actual)||state.actual.length!==7||!state.actual.every(Number.isFinite)||
       !Number.isFinite(state.gap_mm)||state.gap_mm<0||state.gap_mm>60)return null;
    return [...state.actual.map(v=>v*rad),state.gap_mm/1000];
  }
  if(typeof module!=='undefined'&&module.exports){
    module.exports={cameraPlane,translate,measured};return;
  }
  const id=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
  const arm=()=>current?.gem?.arm;
  const mirror=()=>arm()?.mirror;
  const time=()=>performance.now();
  const set=(name,s)=>{if($(name).textContent!==s)$(name).textContent=s;};
  const query=new URLSearchParams(location.search);
  const demoView=query.get('teleop')==='demo';
  const copyActive=()=>['joining','mirroring'].includes(mirror()?.state?.phase);
  let available=false,live=false,gesture=null,scope=null,warming=false,probeAt=-Infinity,probeSession=null;
  let stamp=-1,received=-Infinity,sample=-1,sampledAt=-Infinity,pose=null,problem='',lastStop=-Infinity;
  const validPose=()=>pose&&time()-sampledAt<400?pose:null;
  const speed=()=>$('jog-speed').value==='0.5' ? .5 : 1;
  const names=['Pitch','Roll','Arm twist','Elbow','Forearm','Wrist','Wrist roll','Grip'];
  const keymap={KeyA:'left',KeyD:'right',KeyW:'forward',KeyS:'back',KeyQ:'down',KeyE:'up',KeyF:'close',KeyR:'open'};
  const axes=[];
  let powerPending=null, powerGeneration=0,parkViewer=null;
  const powerAction=()=>powerPending||mirror()?.power_action;
  const parking=()=>mirror()?.state?.phase==='parking'||powerAction()==='park';
  const released=report=>report?.ok===true&&report.can_idle===true&&
    Array.isArray(report.sts_off)&&report.sts_off.length===7&&report.errors?.length===0&&
    [1,2,3,4,5,6,7].every(id=>report.sts_off?.includes(id));
  function powerBlock(action){
    const m=mirror(),a=arm();
    if(!live||!m?.power_controls||!simulationLive()||!token||!session||!owned||
       !window.motorAccess(a)?.open||document.hidden||time()-received>450)
      return 'Wait for a live control session';
    if(gesture||m.gesture||warming||powerAction()||time()-lastStop<250||current.gem.active||current.gem.busy||
       held||demo||m.running&&m.state?.phase!=='holding')return 'Stop motion first';
    if(action==='resume_control')return m.release_locked?'':'Controls are already available';
    if(!a.demo&&(!a.can.present||!a.sts.present))return 'Check both motor adapters';
    if(action==='release_all')return released(m.release_all)&&m.release_locked?'Torque release already verified':'';
    return m.parked?'Already parked':blocked();
  }
  async function powerCommand(action){
    const viewer=window.motorAccess(arm()),generation=powerGeneration;
    const why=powerBlock(action);
    if(why){problem=why;render();return;}
    problem='';
    powerPending=action;
    if(action==='park')parkViewer={session,boot};
    render();
    try{
      const fields=action==='release_all'?{confirmed:true,supported:true}:{confirmed:true};
      const result=await request(viewer,action,fields);
      if(generation!==powerGeneration||viewer!==window.motorAccess(arm()))return;
      if(action==='release_all'&&!released(result.release_all)){
        throw Error(result.release_all?.errors?.join(' ')||'The device did not verify every motor.');
      }
      if(!result.ok)throw Error('The device did not confirm the request.');
      // Keep movement disabled through the round trip to a new state snapshot.
      const until=time()+1200,prior=stamp;
      while(stamp===prior&&generation===powerGeneration&&time()<until)
        await new Promise(resolve=>setTimeout(resolve,25));
    }catch(error){
      if(generation===powerGeneration)problem=(action==='release_all'?'Torque unconfirmed. Keep supporting the arm. ':'')+error.message;
    }finally{
      powerPending=null;render();
    }
  }
  function confirmPower(action){
    if(powerBlock(action))return;
    const release=action==='release_all',viewer=window.motorAccess(arm()),lease=session;
    const question=release?
      'Release torque on all seven joints and the gripper? The arm can drop or unfold immediately, even when parked. Keep it supported until the device confirms every motor. Electrical power stays connected.':
      'Park will move the arm, close the gripper and fold the elbow. Once parked, only the elbow stays powered. Check the full path, clear the jaws and keep the cutoff in reach.';
    const wasRunning=mirror().running,wasParked=mirror().parked;
    window.askMotor(question,()=>{
      if(session!==lease||viewer!==window.motorAccess(arm())||wasRunning!==mirror().running||wasParked!==mirror().parked){
        problem='Arm state changed. Check it before trying again.';render();return;
      }
      powerCommand(action);
    },{label:release?'Release all torque':'Park arm',support:release});
  }
  function blocked(source){
    const a=arm();
    if(!available||!live||!a?.mirror?.manual||!simulationLive()||!token||!session||
        !window.motorAccess(a)?.open||time()-received>450)return 'Waiting for live feedback';
    if(powerAction())return 'Waiting for the device';
    if(a.mirror.release_locked)return 'Select Return to controls before moving';
    if(current.gem.active||current.gem.busy||demo||held||latestFeedback?.stop_latched)return 'Finish the current task first';
    if(!owned)return operatorBusy?'Another viewer has control':'Connecting control channel';
    if(warming)return 'Connecting the motor channel';
    if(!a.demo&&(!a.can.present||!a.sts.present))return 'Check both motor adapters';
    if(!a.demo&&!feeds.head.sceneLive())return 'Waiting for scene camera';
    if(source==='wrist'&&!feeds.wrist.sceneLive())return 'Waiting for wrist camera';
    if(copyActive()||a.mirror.state?.phase==='parking')return 'Press Stop & hold before manual control';
    if(a.mirror.running&&!validPose()&&!gesture?.starting)return 'Waiting for encoders';
    if(time()-lastStop<250)return 'Stopping';
    return '';
  }
  function stop(){
    parkViewer=null;
    powerGeneration++;window.invalidateMotorStart();
    end();
    stopGesture();
    lastStop=time();
    const viewer=session,sendStop=()=>{if(viewer===session)send({type:'gem_stop',run_id:'arm'});};
    sendStop();setTimeout(sendStop,60);setTimeout(sendStop,150);
    problem=mirror()?.release_locked?'':'Stop requested · check feedback';
    render();
  }
  function end(reason=''){
    const g=gesture;
    if(!g)return;
    gesture=null;
    if(reason)problem=reason;
    if(g.requested&&session===g.session&&boot===g.boot){
      // A stop is valid even when the last feedback challenge has expired.
      if(g.starting||!owned||!simulationLive()||!token||reason){
        send({type:'gem_stop',run_id:'arm'});
      }else{
        send({type:'target',sequence:++seq,enabled:false,positions:g.q,freshness_token:token});
      }
    }
    if(g.element?.hasPointerCapture?.(g.pointer))g.element.releasePointerCapture(g.pointer);
    if(g.source==='model')view?.cancelInteraction?.();
    g.element?.classList.remove('pressed');
    render();
  }
  function begin(source,extra={}){
    if(gesture||!live)return false;
    const why=blocked(source);
    if(why){problem=why;render();return false;}
    problem='';
    gesture={id:id(),source,session,boot,viewer:window.motorAccess(arm()),dx:0,dy:0,...extra};
    return true;
  }
  function request(viewer,action,fields={}){
    return window.gemPost({op:'arm',action,boot,client:viewer.client,session,
      freshness_token:token,feedback_ms:arm().feedback_ms,...fields});
  }
  async function start(g){
    if(!g||g.requested||g!==gesture)return;
    const why=blocked(g.source);
    if(why||g.viewer!==window.motorAccess(arm())||warming){end(why||'Connecting · drag again');return;}
    g.requested=g.starting=true;
    try{
      const result=await request(g.viewer,'manual',{gesture:g.id,wrist:g.source==='wrist'});
      if(gesture!==g)return;
      const q=measured(result.state);
      if(!q||g.viewer!==window.motorAccess(arm())||!Number.isSafeInteger(result.state.sampled_ms))
        throw Error('No fresh encoder pose');
      if(result.state.sampled_ms>=sample){
        sample=result.state.sampled_ms;sampledAt=time();pose=q;
      }
      g.q=q;
      g.started=time();g.starting=false;
      g.tip=ArmView.gemPose(q,current.arm.geometry).points[7];
      if(!g.action&&g.joint==null)g.plane=cameraPlane(g.source,q,current.arm.geometry,view?.camera);
      probeAt=time();
      tick();
    }catch(error){
      if(gesture===g)end(error.message||'Control request failed');
    }
  }
  function target(g,q){
    const geom=current.arm.geometry,s=speed();
    let next=g.q.slice();
    if(g.joint!=null){
      const i=g.joint;
      const desired=g.action?q[i]+g.sign*(i===7?.005:2*rad)*s:
        g.q[i]+(i===0?g.dx:g.dy)*.004*s;
      next[i]=q[i]+clamp(desired-q[i],-4*rad,4*rad);
    }else if(g.action==='close'||g.action==='open'){
      next[7]=q[7]+(g.action==='open'?1:-1)*.005*s;
    }else{
      let delta;
      if(g.action){
        const directions={up:[0,0,1],down:[0,0,-1],left:[0,-1,0],right:[0,1,0],forward:[1,0,0],back:[-1,0,0]};
        delta=directions[g.action].map(x=>x*.009*s);
      }else{
        const {x,y}=g.plane;
        const wanted=g.tip.map((v,i)=>v+s*.00055*(x[i]*g.dx+y[i]*g.dy));
        delta=sub(wanted,ArmView.gemPose(q,geom).points[7]);
      }
      next=translate(q,geom,delta);
      next[7]=g.q[7];
    }
    return next.map((v,i)=>clamp(v,current.arm.joints[i].lower,current.arm.joints[i].upper));
  }
  function checkParking(){
    if(!parkViewer)return;
    if(session!==parkViewer.session||boot!==parkViewer.boot){parkViewer=null;return;}
    if(!owned||!simulationLive()||time()-received>450||document.hidden||
        !arm()?.demo&&!feeds.head.sceneLive())stop();
    else if(!parking())parkViewer=null;
  }
  function tick(){
    checkParking();
    const g=gesture;
    if(!g)return;
    const why=blocked(g.source);
    if(why||g.viewer!==window.motorAccess(arm())||g.boot!==boot||g.session!==session||
       time()-g.sent>220){end(why||'Control interrupted · drag again');return;}
    if(!g.sent&&time()-(g.claimedAt??-Infinity)>400){
      g.claimedAt=time();send({type:'claim'});
    }
    if(!g.requested||g.starting)return;
    const q=validPose();
    if(!q||socket?.bufferedAmount>4096||mirror()?.gesture!==g.id&&(g.confirmed||time()-g.started>450)){
      end('Control interrupted · drag again');return;
    }
    if(mirror().gesture===g.id)g.confirmed=true;
    const positions=target(g,q);
    if(!positions.every(Number.isFinite)||!send({type:'target',sequence:++seq,enabled:true,
        manual:g.id,cartesian:false,positions,freshness_token:token})){
      end('Connection interrupted');return;
    }
    g.sent=time();
  }
  function move(dx,dy){
    const g=gesture;
    if(!g)return;
    g.dx=dx;g.dy=dy;
    if(Math.hypot(dx,dy)>=5)start(g);
  }
  function model(edit){
    if(edit.phase==='start')return begin('model',{joint:edit.kind==='joint'?edit.index:null});
    if(gesture?.source!=='model')return;
    if(edit.phase==='end')end();
    else move(edit.dx,edit.dy);
  }
  function bind(element,source,options={}){
    element.addEventListener('pointerdown',e=>{
      if(!live||e.button!==0||e.isPrimary===false||e.altKey)return;
      if(source!=='button'&&(!feeds[source].sceneLive()||e.target!==feeds[source].scene))return;
      if(!begin(source,{...options,element,pointer:e.pointerId,x:e.clientX,y:e.clientY}))return;
      e.preventDefault();
      element.setPointerCapture(e.pointerId);
      if(options.action){element.classList.add('pressed');start(gesture);}
    });
    const matches=e=>gesture?.element===element&&e.pointerId===gesture.pointer;
    element.addEventListener('pointermove',e=>{
      if(!matches(e))return;
      if(!(e.buttons&1)){end();return;}
      if(!options.action)move(e.clientX-gesture.x,gesture.y-e.clientY);
    });
    for(const event of ['pointerup','pointercancel','lostpointercapture'])
      element.addEventListener(event,e=>{if(matches(e))end();});
    if(!options.action)return;
    element.addEventListener('keydown',e=>{
      if(e.repeat||![' ','Enter'].includes(e.key))return;
      e.preventDefault();
      if(begin(source,{...options,element,key:e.code}))start(gesture);
    });
    element.addEventListener('blur',()=>{if(gesture?.element===element)end();});
  }
  for(const source of ['head','wrist'])bind($(source+'-frame'),source);
  for(const action of ['up','down','close','open'])bind($('jog-'+action),'button',{action});
  for(const [joint,label] of names.entries()){
    const group=document.createElement('div'),title=document.createElement('span'),out=document.createElement('output');
    title.textContent=(joint<7?'J'+(joint+1)+' · ':'')+label;
    group.append(title);axes.push(out);
    for(const sign of [-1,1]){
      const button=document.createElement('button');
      button.textContent=sign===1?'+':'−';
      button.setAttribute('aria-label',(sign===1?'Increase ':'Decrease ')+label);
      bind(button,'button',{joint,sign,action:'joint'});
      group.append(button);
      if(sign===-1)group.append(out);
    }
    $('jog-axes').append(group);
  }
  window.addEventListener('keydown',e=>{
    if(!available||e.repeat||document.querySelector('dialog[open]'))return;
    if(e.key==='Escape'){stop();return;}
    const action=keymap[e.code];
    if(!live||!action||e.altKey||e.ctrlKey||e.metaKey||e.target?.isContentEditable||
        /^(INPUT|SELECT|TEXTAREA)$/.test(e.target?.tagName))return;
    e.preventDefault();
    if(begin('keyboard',{action,key:e.code}))start(gesture);
  });
  window.addEventListener('keyup',e=>{if(gesture?.key===e.code)end();});
  window.addEventListener('pagehide',()=>{if(parkViewer)stop();else end('Viewer closed');});
  window.addEventListener('blur',()=>{if(parkViewer)stop();});
  $('manual-stop').onclick=stop;
  $('manual-park').onclick=()=>confirmPower('park');
  $('manual-release').onclick=()=>confirmPower('release_all');
  $('manual-resume').onclick=()=>{
    if(released(mirror()?.release_all))return powerCommand('resume_control');
    window.askMotor('Torque status is uncertain. Have the operator check all motors and supports before returning to controls. The next drag can engage every joint.',
      ()=>powerCommand('resume_control'),{label:'Return to controls',support:true});
  };
  $('manual-claim').onclick=()=>{
    if(live&&operatorBusy&&!gesture&&simulationLive()){
      problem='';send({type:'claim',take_idle:true});
    }
  };
  $('motor-options').onclick=()=>{
    const open=document.body.classList.toggle('motor-options-open');
    $('motor-options').setAttribute('aria-expanded',String(open));
  };
  $('mode-tasks').onclick=()=>mode(false);
  $('mode-manual').onclick=()=>{if(!copyActive())mode(true);};
  $('task-mirror').onclick=()=>$('mirror-start').click();
  function mode(on){
    powerGeneration++;window.invalidateMotorStart();
    end();stopGesture();
    live=on;problem='';
    document.body.classList.toggle('manual',live);
    for(const [name,active] of [['manual',on],['tasks',!on]])
      $('mode-'+name).setAttribute('aria-pressed',String(active));
    if(view){
      view.manual=on;
      view.target=null;view.lastScene=null;view.gem=null;
      view.selected=null;
    }
    driveMode(true);
    $('drive-mode').textContent=on?'Move tool':'Drive tool';
    $('orbit-mode').textContent=on?'Rotate joints':'Orbit / select joints';
    render();
  }
  function observe(state){
    const a=state.gem?.arm;
    const capable=!!a?.mirror?.manual&&!!(a.demo?demoView:a.admiral)&&feeds.head.autoScene&&feeds.wrist.autoScene;
    if(available!==capable||scope!==boot){
      scope=boot;stamp=sample=-1;pose=null;problem='';probeAt=received=sampledAt=-Infinity;
      const was=available;
      available=capable;
      $('console-bar').hidden=$('motor-options').hidden=!capable;
      document.body.classList.toggle('has-console',capable);
      if(capable||was)mode(capable&&!state.gem.active&&!copyActive());
    }
    if(!available)return;
    for(const [role,feed] of Object.entries(feeds)){
      if(!feed.virtual)continue;
      const missing=live&&!feed.scene;
      feed.frame.dataset.source=missing?'missing':'virtual';
      feed.tag.textContent=missing?'USB':'Virtual';
    }
    if(a.feedback_ms>stamp){
      if(time()-received>450)end('Feedback interrupted');
      stamp=a.feedback_ms;received=time();
      const m=a.mirror.state;
      if(!a.mirror.running){pose=null;}
      else if(Number.isSafeInteger(m?.sampled_ms)&&m.sampled_ms>sample&&
          a.feedback_ms>=m.sampled_ms&&a.feedback_ms-m.sampled_ms<250){
        sample=m.sampled_ms;sampledAt=time();pose=measured(m);
      }
    }
    if((state.gem.active||copyActive())&&live)mode(false);
    if(gesture&&blocked(gesture.source))end(blocked(gesture.source));
    render();
  }
  function render(){
    if(!available)return;
    $('manual-claim').hidden=!live||!operatorBusy||owned||!!current?.gem?.active||!simulationLive();
    const a=arm(),m=mirror(),s=m?.state,q=validPose(),busy=!!current?.gem?.active;
    const copying=copyActive(),why=live?blocked(gesture?.source):'';
    const power=powerAction(),locked=!!m?.release_locked,off=locked&&released(m.release_all);
    const alarm=locked&&!off&&power!=='release_all';
    const stale=!simulationLive()||time()-received>450;
    if(live){
      $('manual-readme').hidden=locked||parking()||power==='release_all';
      $('jog').inert=locked||!!power||parking();
      $('arm').setAttribute('aria-disabled',String(locked||!!power||parking()));
    }
    $('manual-power').hidden=!live||!m?.power_controls;
    $('manual-resume').hidden=!locked;
    $('manual-park').hidden=locked;
    $('manual-release').hidden=off;
    for(const [id,action] of [['manual-park','park'],['manual-release','release_all'],['manual-resume','resume_control']]){
      const reason=powerBlock(action);
      $(id).disabled=!!reason;
      $(id).title=reason||(action==='park'?'Fold the arm and leave the elbow powered':
        action==='release_all'?'Remove torque after supporting the arm':'Next drag engages motors. This button sends no motor command.');
    }
    $('mode-manual').disabled=busy||copying||!!demo||!!power||parking();
    $('mode-tasks').disabled=!!gesture||!!power||parking();
    $('task-mirror').hidden=live||copying;
    $('task-mirror').disabled=$('mirror-start').disabled||busy||!!m?.gesture;
    const state=stale?'Feedback lost':power==='release_all'?'Releasing torque':parking()?'Parking':
      alarm?'Check torque':off?'Torque off':m?.parked?'Parked':'';
    const details=stale?'Check the arm locally · torque unknown':power==='release_all'?'Keep supporting the arm while the device checks every motor':
      parking()?'Keep the path clear · Stop & hold interrupts parking':
      alarm?'Keep supporting the arm. '+(m.release_all?.errors?.join(' ')||'Release incomplete. Check the motors.'):
      off?'Shoulder idle · 7 servos off · Keep the arm supported':
      m?.parked?'Elbow powered · Support the arm before releasing torque':'';
    $('console-bar').classList.toggle('power-warning',alarm);
    set('manual-state',live&&state?state:a?.demo?'Simulated motors':copying?'Physical mirror':!live?'Simulation':
      gesture?.starting?'Reading motors':gesture?.requested?'Driving':s?.phase==='parking'?'Parking':
      s?.phase==='manual'?'Driving':why?'Waiting':m?.running?'Holding':'Ready');
    set('manual-status',live&&(stale||locked||parking())&&details||why||problem||live&&details||(!live&&!$('motors-notice').hidden&&$('motors-notice').textContent)||(live?(s?.blocked?'Clearance limit':!m?.running?m?.note||'First drag engages the motors':'Release to brake · Esc to stop'):
      copying?'The physical arm follows the simulator':'Physical arm independent'));
    if(!live)return;
    set('selection-label',locked?'Return to controls before driving':parking()?'Moving to the folded position':view?.driveMode?'Drag to move the gripper':view?.selected?.label||'Drag a link to rotate the joint');
    set('pose-source',q?'MEASURED POSE':m?.running?'WAITING FOR ENCODERS':'PREVIEW · NO ENCODER DATA');
    set('clearance',q&&Number.isFinite(s?.clearance_mm)?s.clearance_mm+' mm model clearance':'');
    const rtt=$('transport-rtt').textContent;
    set('jog-latency',rtt&&rtt!=='—'?'EdgeWire · '+rtt+' ms':'');
    axes.forEach((out,i)=>{out.value=!q?'—':i===7?(q[i]*1000).toFixed(0)+' mm':(q[i]/rad).toFixed(1)+'°';});
    if(view&&current?.arm?.geometry){
      const display=q||(!m?.running&&current.arm.home);
      if(display)view.setState(display,current.arm.geometry,null,{});
      $('arm').style.visibility=display?'':'hidden';
    }
  }
  // Warm only the reliable channel. The probe neither opens serial ports
  // nor claims a motor lease. All bus commands require a fresh challenge.
  async function probe(){
    if(!available||warming||gesture||powerAction()||parking()||!live||!simulationLive()||!owned||
        probeSession===session&&time()-probeAt<45000)return;
    const viewer=window.motorAccess(arm());
    if(!viewer?.managed||!viewer.open)return;
    warming=true;probeAt=time();probeSession=session;
    try{await request(viewer,'probe');}
    catch(e){if(viewer===window.motorAccess(arm())){problem=e.message;probeAt=time()-40000;}}
    finally{warming=false;}
  }
  window.teleop={observe,model,end,cameraLost:feed=>{
    if(parkViewer&&feed===feeds.head)stop();
    if(gesture&&(feed===feeds.head||feed===feeds[gesture.source]))end('Camera lost');
  },get live(){return live;},get available(){return available;},get engaged(){return !!gesture;}};
  setInterval(tick,40);
  setInterval(()=>{render();probe();},100);
})();
