'use strict';
// Only encoders can change the drawing. Dragging a measured link requests a
// bounded motor gesture using the same interlocks as camera and jog inputs.
(() => {
  const rad=Math.PI/180, clamp=(v,a,b)=>Math.max(a,Math.min(b,v));
  // The model's travel is wider than the calibrated manual profile.
  // Keep this in sync with body.LIMITS (checked in test_teleop.cjs).
  // The Orin independently enforces the physical limits.
  const travelDegrees=[[-5,150],[-90,27],[-90,90],[-85,115],[-90,90],[-50,75],[-60,60]];
  function atLimit(q){
    for(const [i,[low,high]] of travelDegrees.entries()){
      if(q[i]<=(low+.1)*rad)return 'J'+(i+1)+' at lower limit';
      if(q[i]>=(high-.1)*rad)return 'J'+(i+1)+' at upper limit';
    }
    return '';
  }
  const sub=(a,b)=>a.map((x,i)=>x-b[i]);
  const dot=(a,b)=>a.reduce((s,x,i)=>s+x*b[i],0);
  const cross=([x,y,z],[u,v,w])=>[y*w-z*v,z*u-x*w,x*v-y*u];
  const unit=v=>v.map(x=>x/(Math.hypot(...v)||1));
  const basis=(forward,up)=>{
    const x=unit(cross(forward,up));
    return {x,y:unit(cross(x,forward))};
  };
  function cameraPlane(source,q,geometry){
    if(source!=='head'&&source!=='wrist')throw Error('A physical camera is required');
    const mount=geometry.cameras[source];
    if(source==='head')return basis(mount.forward,mount.up);
    const frame=ArmView.gemPose(q,geometry).frames[6];
    return basis(ArmView.point(frame,mount.forward,0),ArmView.point(frame,mount.up,0));
  }

  // Damped least-squares translation of the measured tip. Stay on the
  // current elbow/twist branch, including when nearly straight. The worker
  // independently enforces bench travel, braking clearance and pace.
  function translate(q,geometry,delta,reach=.013){
    const {frames,points}=ArmView.gemPose(q,geometry),tip=points[7];
    const columns=frames.map((m,i)=>cross(ArmView.point(m,geometry.axes[i],0),sub(tip,points[i])));
    const rows=[0,1,2].map(i=>[0,1,2].map(j=>columns.reduce((v,c)=>v+c[i]*c[j],i===j?.0036:0)));
    const [a,b,c]=rows,bc=cross(b,c),det=dot(a,bc);
    const gain=Math.max(1,Math.hypot(...delta)/reach);
    const weight=[bc,cross(c,a),cross(a,b)].map(v=>dot(v,delta)/(gain*det));
    const dq=columns.map(v=>dot(v,weight)),scale=Math.max(1,...dq.map(v=>Math.abs(v)/(.075)));
    return [...dq.map((v,i)=>q[i]+v/scale),q[7]];
  }
  function measured(state){
    if(!Array.isArray(state?.actual)||state.actual.length!==7||!state.actual.every(Number.isFinite)||
       !Number.isFinite(state.gap_mm)||state.gap_mm<0||state.gap_mm>60)return null;
    return [...state.actual.map(v=>v*rad),state.gap_mm/1000];
  }
  // Only the part of a drag within reach of the latest measurement is
  // retained. A fast swipe cannot queue a long trip. After saturation,
  // pulling back starts from the measured pose instead of unwinding it.
  function drag(g,origin,actual,step,reach,perPixel){
    const prior=g.goal??origin;
    const ahead=sub(prior,actual),travel=Math.hypot(...step);
    // A turn or a subpixel wobble must not cancel the whole lead.
    // Count deliberate pullback across packets, even on high-rate mice.
    if(g.limited&&travel){
      g.pullback=dot(ahead,step)<-.5*Math.hypot(...ahead)*travel?
        step.map((v,i)=>v+(g.pullback?.[i]??0)):null;
    }
    const reverse=g.pullback&&Math.hypot(...g.pullback)>=3*perPixel;
    const wanted=reverse?actual.map((v,i)=>v+g.pullback[i]):prior.map((v,i)=>v+step[i]);
    if(reverse){g.limited=false;g.pullback=null;}
    const error=sub(wanted,actual),distance=Math.hypot(...error);
    if(distance>reach){
      g.limited=true;
      g.goal=actual.map((v,i)=>v+error[i]*reach/distance);
    }else{
      if(distance<reach*.5){g.limited=false;g.pullback=null;}
      g.goal=wanted;
    }
    return g.goal;
  }
  function target(g,q,arm){
    const geom=arm.geometry,s=g.sensitivity;
    // Normal uses the worker's existing five-degree lead. Fine retains
    // the original one-degree lead and half-scale pixel mapping.
    const jointStep=(s===1?5:1)*rad,reach=s===1 ? .035 : .013;
    const dx=g.dx-(g.usedX??0),dy=g.dy-(g.usedY??0);
    g.usedX=g.dx;g.usedY=g.dy;
    let next=g.q.slice();
    if(g.joint!=null){
      const i=g.joint;
      if(g.hit){
        const {axis,radiansPerPixel}=g.hit;
        const gain=radiansPerPixel*s,step=(dx*axis.x+dy*axis.y)*gain;
        next[i]=drag(g,[g.q[i]],[q[i]],[step],jointStep,gain)[0];
      }else next[i]=q[i]+g.sign*(i===7?.005*s:jointStep);
    }else if(g.action==='close'||g.action==='open'){
      next[7]=q[7]+(g.action==='open'?1:-1)*.005*s;
    }else{
      let delta;
      if(g.action){
        const directions={up:[0,0,1],down:[0,0,-1],left:[0,-1,0],right:[0,1,0],forward:[1,0,0],back:[-1,0,0]};
        delta=directions[g.action].map(x=>x*(s===1 ? .030 : .0045));
      }else{
        const {x,y}=g.plane;
        const gain=(g.hit?.metresPerPixel??.00055)*s;
        const step=x.map((v,i)=>gain*(v*dx+y[i]*dy));
        const tip=ArmView.gemPose(q,geom).points[7];
        delta=sub(drag(g,g.tip,tip,step,reach,gain),tip);
      }
      next=translate(q,geom,delta,reach);
      next[7]=g.q[7];
    }
    const bounded=next.map((v,i)=>{
      const joint=arm.joints[i],limits=travelDegrees[i];
      if(limits)v=clamp(v,limits[0]*rad,limits[1]*rad);
      return clamp(v,joint.lower,joint.upper);
    });
    // Discard excess at a travel limit too.
    if(g.joint!=null&&g.hit)g.goal[0]=bounded[g.joint];
    return bounded;
  }
  if(typeof module!=='undefined'&&module.exports){
    module.exports={cameraPlane,translate,measured,target,travelDegrees,atLimit};return;
  }
  const id=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
  const arm=()=>current?.gem?.arm;
  const mirror=()=>arm()?.mirror;
  const time=()=>performance.now();
  const set=(name,s)=>{if($(name).textContent!==s)$(name).textContent=s;};
  const query=new URLSearchParams(location.search);
  const demoView=query.get('teleop')==='demo';
  const copyActive=()=>['joining','mirroring'].includes(mirror()?.state?.phase);
  let live=false,gesture=null,scope=null,warming=false,probeAt=-Infinity,probeSession=null;
  let stamp=-1,received=-Infinity,sample=-1,sampledAt=-Infinity,pose=null,problem='',lastStop=-Infinity;
  const validPose=()=>pose&&time()-sampledAt<400?pose:null;
  const armFresh=()=>session&&token&&time()-lastChallengeAt<450&&time()-received<450;
  function disconnect(){
    stamp=sample=-1;pose=null;received=sampledAt=-Infinity;
    powerGeneration++;parkViewer=null;
    window.invalidateMotorStart();
  }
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
       !window.motorAccess(a)?.open||document.hidden||!armFresh())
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
    if(!live||!a?.mirror?.manual||!simulationLive()||!token||!session||
        !window.motorAccess(a)?.open||!armFresh())return 'Waiting for live feedback';
    if(powerAction())return 'Waiting for the device';
    if(a.mirror.release_locked)return 'Select Return to controls before moving';
    if(current.gem.active||current.gem.busy||demo||held||latestFeedback?.stop_latched)return 'Finish the current task first';
    if(!owned)return operatorBusy?'Another viewer has control':'Connecting control channel';
    if(warming)return 'Connecting the motor channel';
    if(!a.demo&&(!a.can.present||!a.sts.present))return 'Check both motor adapters';
    if(!a.demo&&!feeds.head.sceneLive())return 'Waiting for scene camera';
    if(source==='wrist'&&!feeds.wrist.sceneLive())return 'Waiting for wrist camera';
    if(source==='projection'&&(!a.mirror.running||!validPose()))return 'Waiting for encoders';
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
        send({type:'target',sequence:++seq,manual:g.id,enabled:false,positions:g.q,freshness_token:token});
      }
    }
    if(g.element?.hasPointerCapture?.(g.pointer))g.element.releasePointerCapture(g.pointer);
    g.element?.classList.remove('pressed');
    if(g.hit)hover=null;
    render();
  }
  function begin(source,extra={}){
    if(gesture||!live)return false;
    const why=blocked(source);
    if(why){problem=why;render();return false;}
    problem='';
    gesture={id:id(),source,session,boot,viewer:window.motorAccess(arm()),sensitivity:speed(),dx:0,dy:0,...extra};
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
      const axis=g.joint??(['open','close'].includes(g.action)?7:undefined);
      const result=await request(g.viewer,'manual',{gesture:g.id,source:g.source,wrist:g.source==='wrist',axis});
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
      if(!g.action&&g.joint==null)g.plane=g.hit?.plane??cameraPlane(g.source,q,current.arm.geometry);
      probeAt=time();
      tick();
    }catch(error){
      if(gesture===g)end(error.message||'Control request failed');
    }
  }
  function checkParking(){
    if(!parkViewer)return;
    if(session!==parkViewer.session||boot!==parkViewer.boot){parkViewer=null;return;}
    if(!owned||!simulationLive()||!armFresh()||document.hidden||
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
    const positions=target(g,q,current.arm);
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
  let hover=null;
  function pick(e){
    return live&&projection()&&view?.manualPick?.(e.clientX,e.clientY)||null;
  }
  function describe(hit){
    if(!hit)return '';
    if(hit.kind==='tool')return 'Gripper · drag to steer';
    const a=hit.axis,angle=Math.round(Math.atan2(a.y,a.x)*4/Math.PI);
    return 'J'+(hit.index+1)+' · '+names[hit.index]+' '+['↔','⤢','↕','⤡'][(angle+4)%4];
  }
  function bind(element,source,options={}){
    element.addEventListener('pointerdown',e=>{
      if(!live||e.button!==0||e.isPrimary===false||e.altKey)return;
      let input=options;
      if(source==='projection'){
        const hit=pick(e);
        if(!hit||e.ctrlKey||e.metaKey||e.shiftKey)return;
        input={hit,joint:hit.index};
      }else if(source!=='button'&&(!feeds[source].sceneLive()||e.target!==feeds[source].scene))return;
      if(!begin(source,{...input,element,pointer:e.pointerId,x:e.clientX,y:e.clientY}))return;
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
  const surface=$('arm');
  bind(surface,'projection');
  surface.addEventListener('pointermove',e=>{
    if(!live||gesture||e.buttons)return;
    hover=pick(e);
    surface.classList.toggle('over-link',!!hover);
    if(projection())set('pose-hint',describe(hover));
  });
  surface.addEventListener('pointerleave',()=>{
    hover=null;surface.classList.remove('over-link');
  });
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
    if(!live||e.repeat||document.querySelector('dialog[open]'))return;
    if(e.key==='Escape'){stop();return;}
    const action=keymap[e.code];
    if(!action||e.altKey||e.ctrlKey||e.metaKey||e.target?.isContentEditable||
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
  $('manual-policies').onclick=()=>{
    const section=$('gh-setup');
    section.open=true;
    section.scrollIntoView({block:'start'});
  };
  // Choose the console from device identity, never a camera URL or the
  // state of a simulator task. USB and motor availability may come later.
  function configure(state){
    const a=state.gem?.arm;
    const on=a?.admiral===true||!!(a?.demo&&demoView);
    if(scope!==boot||live!==on){
      disconnect();scope=boot;problem='';probeAt=-Infinity;
      stopGesture();
      live=on;
      $('console-bar').hidden=!live;
      document.body.classList.toggle('manual',live);
      document.body.classList.remove('connecting','packing');
      const canvas=$('arm');
      if(live){
        canvas.removeAttribute('tabindex');
        canvas.setAttribute('aria-label','Live arm. Drag a joint or gripper to move the physical arm. Joint buttons also control each axis.');
      }else{
        canvas.tabIndex=0;
        canvas.setAttribute('aria-label','Simulated arm. Select a joint or tool and drag to command it.');
      }
      canvas.style.visibility=live?'hidden':'';
      if(view){
        view.manual=live;
        view.target=view.lastScene=view.gem=view.selected=view.q=null;
      }
      for(const feed of Object.values(feeds)){
        if(live)feed.useUSB();
      }
      window.useLiveObservation?.(live);
    }
  }
  function observe(state){
    if(!live)return;
    const a=state.gem.arm;
    if(!a.mirror){pose=null;end('Missing arm profile');render();return;}
    if(Number.isSafeInteger(a.feedback_ms)&&a.feedback_ms>stamp){
      if(time()-received>450)end('Feedback interrupted');
      stamp=a.feedback_ms;received=time();
      const m=a.mirror.state;
      if(!a.mirror.running){pose=null;}
      else if(Number.isSafeInteger(m?.sampled_ms)&&m.sampled_ms>sample&&
          a.feedback_ms>=m.sampled_ms&&a.feedback_ms-m.sampled_ms<250){
        sample=m.sampled_ms;sampledAt=time()-(stamp-sample);pose=measured(m);
      }
    }
    if(gesture&&blocked(gesture.source))end(blocked(gesture.source));
    render();
  }
  // Keep the WebGL drawing rate independent of the motor watchdog.
  // A delayed frame always rechecks the latest measurement before drawing.
  const projection=()=>session&&!document.hidden&&mirror()?.running&&time()-received<450?validPose():null;
  let painting=false;
  function hidePose(){
    hover=null;
    view.q=view.lastScene=null;
    $('arm').style.visibility='hidden';
  }
  function paint(){
    painting=false;
    if(!live||!view)return;
    const q=projection();
    if(!q){hidePose();return;}
    view.setState(q,current.arm.geometry,null,{});
    $('arm').style.visibility='visible';
  }
  function render(){
    if(!live)return;
    $('manual-claim').hidden=!operatorBusy||owned||!!current?.gem?.active||!simulationLive();
    const a=arm(),m=mirror(),s=m?.state;
    const why=blocked(gesture?.source);
    const power=powerAction(),locked=!!m?.release_locked,off=locked&&released(m.release_all);
    const alarm=locked&&!off&&power!=='release_all';
    const outage=!session||!token?'Reconnecting to EdgeWire':document.hidden?'Viewer paused':
      !m?.manual?'Arm profile unavailable':!simulationLive()?'Dora feedback paused':
      time()-lastChallengeAt>=450?'Waiting for control session':time()-received>=450?'Waiting for arm feedback':'';
    const stale=!!outage;
    // Fresh, measured positions are useful even if the control channel
    // pauses. Neither a heartbeat nor a fresh challenge renews the pose.
    const q=projection();
    $('manual-readme').hidden=locked||parking()||power==='release_all';
    $('jog').inert=locked||!!power||parking()||stale||!m?.manual;
    $('manual-power').hidden=!m?.power_controls;
    $('manual-resume').hidden=!locked;
    $('manual-park').hidden=locked;
    $('manual-release').hidden=off;
    for(const [id,action] of [['manual-park','park'],['manual-release','release_all'],['manual-resume','resume_control']]){
      const reason=powerBlock(action);
      $(id).disabled=!!reason;
      $(id).title=reason||(action==='park'?'Fold the arm and leave the elbow powered':
        action==='release_all'?'Remove torque after supporting the arm':'Next drag engages motors. This button sends no motor command.');
    }
    $('manual-policies').disabled=!!gesture||!!power||parking();
    const state=stale?outage:power==='release_all'?'Releasing torque':parking()?'Parking':
      alarm?'Check torque':off?'Torque off':m?.parked?'Parked':'';
    const details=stale?'Motion paused · torque unknown':power==='release_all'?'Keep supporting the arm while the device checks every motor':
      parking()?'Keep the path clear · Stop & hold interrupts parking':
      alarm?'Keep supporting the arm. '+(m.release_all?.errors?.join(' ')||'Release incomplete. Check the motors.'):
      off?'Shoulder idle · 7 servos off · Keep the arm supported':
      m?.parked?'Elbow powered · Support the arm before releasing torque':'';
    $('console-bar').classList.toggle('power-warning',alarm);
    set('manual-state',state|| (a?.demo?'Simulated motors':gesture?.starting?'Reading motors':
      gesture?.requested||s?.phase==='manual'?'Driving':why?'Waiting':m?.running?'Holding':'Ready'));
    const limit=q&&atLimit(q);
    set('manual-status',(stale||locked||parking())&&details||why||problem||details||
      (s?.blocked?'Clearance limit':!m?.running?m?.note||'First drag or jog engages the motors':
        limit|| (gesture?.limited?'Tracking limit · slow your drag':'Release to brake · Esc to stop')));
    $('arm-hud').classList.toggle('waiting',!q);
    set('pose-source',q?'MEASURED POSE':stale?outage:off?'Torque off':locked?'Check torque':
      m?.running?'Waiting for encoders':m?.parked?'Parked':'Motor controller idle');
    set('pose-hint',q?describe(gesture?.hit||hover):!m?.manual?'Check the recorded joint profile on the device.':
      stale?'Waiting for fresh measurements. Any interrupted movement needs a new gesture.':
      locked||m?.parked?'No live pose available':m?.running?'Movement is paused until fresh readings arrive.':
      'The first camera drag or jog engages the motors and starts the live view.');
    set('clearance',q&&Number.isFinite(s?.clearance_mm)?s.clearance_mm+' mm model clearance':'');
    const rtt=$('transport-rtt').textContent;
    set('jog-latency',rtt&&rtt!=='—'?'EdgeWire · '+rtt+' ms':'');
    axes.forEach((out,i)=>{out.value=!q?'—':i===7?(q[i]*1000).toFixed(0)+' mm':(q[i]/rad).toFixed(1)+'°';});
    if(view&&!q)hidePose();
    else if(view&&!painting){
      painting=true;
      requestAnimationFrame(paint);
    }
  }
  // Warm only the reliable channel. The probe neither opens serial ports
  // nor claims a motor lease. All bus commands require a fresh challenge.
  async function probe(){
    if(!live||warming||gesture||powerAction()||parking()||!simulationLive()||!owned||
        probeSession===session&&time()-probeAt<45000)return;
    const viewer=window.motorAccess(arm());
    if(!viewer?.managed||!viewer.open)return;
    warming=true;probeAt=time();probeSession=session;
    try{await request(viewer,'probe');}
    catch(e){if(viewer===window.motorAccess(arm())){problem=e.message;probeAt=time()-40000;}}
    finally{warming=false;}
  }
  window.teleop={configure,observe,disconnect,end,cameraLost:feed=>{
    if(parkViewer&&feed===feeds.head)stop();
    if(gesture&&(feed===feeds.head||feed===feeds[gesture.source]))end('Camera lost');
  },get live(){return live;},get engaged(){return !!gesture;}};
  // Sample only the latest pointer location. Never queue pointer events
  // behind a slow render or send a burst when the browser recovers.
  setInterval(tick,20);
  setInterval(()=>{render();probe();},100);
})();
