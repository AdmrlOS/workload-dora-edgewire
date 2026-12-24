'use strict';
// Manual control of the physical motors. Feedback arrives on the live channel.
// One command is in flight at a time and only the newest drag target waits.
(() => {
  const panel=$('motors'),notice=$('motors-notice'),busBox=$('motor-buses');
  const client=[...crypto.getRandomValues(new Uint8Array(16))].map(n=>n.toString(16).padStart(2,'0')).join('');
  const kinds={
    can:{title:'Shoulder pitch · CAN',connect:'Connect CAN',speed:[1,720,15],acceleration:[10,6000,60],unit:.1,
      rates:[[500000,'500 kbit/s'],[1000000,'1 Mbit/s'],[250000,'250 kbit/s'],[125000,'125 kbit/s']]},
    sts:{title:'Feetech servos',connect:'Scan servos',speed:[1,210,30],acceleration:[1,254,20],unit:360/4096,
      rates:[[1000000,'1,000,000 baud'],[500000,'500,000 baud'],[115200,'115,200 baud'],[57600,'57,600 baud'],[38400,'38,400 baud']]}};
  const el=(tag,props={},...children)=>{const node=Object.assign(document.createElement(tag),props);node.append(...children);return node;};
  let motorToken='',access=null,sending=false,pending=null,drag=null;

  function report(message){notice.hidden=!message;notice.textContent=message||'';}
  function cancel(){pending=null;drag=null;}
  let cancelled=0;
  function invalidate(){
    cancelled++;
    cancel();
    const dialog=$('motor-confirm');
    if(dialog.open)dialog.close('');
  }
  window.invalidateMotorStart=invalidate;
  // window.confirm() would freeze the page: the camera times out behind it and
  // the feedback waiting afterwards is too old for the device to accept.
  function ask(question,action,{label='Continue',support=false}={}){
    const dialog=$('motor-confirm'),viewer=accessFor(current?.gem?.arm),generation=cancelled;
    $('motor-question').textContent=question;
    const check=$('motor-supported'),accept=$('motor-accept');
    $('motor-support').hidden=!support;
    check.checked=false;
    accept.textContent=label;
    accept.disabled=support;
    check.onchange=()=>{accept.disabled=support&&!check.checked;};
    dialog.returnValue='';
    dialog.onclose=()=>{
      if(generation!==cancelled||dialog.returnValue!=='yes'||support&&!check.checked)return;
      if(accessFor(current?.gem?.arm)!==viewer)return report(reconnect);
      action();
    };
    dialog.showModal();
  }
  window.askMotor=ask;
  const reconnect='Reconnect the Admiral viewer.';
  // A challenge rotates on every report. Access belongs to the viewer session,
  // and a delayed command must not transfer it to another viewer.
  function accessFor(arm){
    const managed=arm?.admiral===true&&!arm.demo;
    // Without a gateway the page comes straight from the device, for example
    // through the Admiral HTTP proxy. The device checks where it came from.
    const direct=!datagramConfig,id=managed&&!direct?socket?.client:client;
    const available=arm&&(!managed||((direct||datagramConfig.auth_mode==='local'&&!datagramConfig.development_udp&&
      /^[a-f0-9]{32}$/.test(id))&&session&&token&&simulationLive()));
    if(access&&(!available||access.boot!==boot||access.managed!==managed||access.demo!==arm.demo||
      managed&&(access.session!==session||access.client!==id))){
      cancel();access=null;motorToken='';$('motors-token').value='';
    }
    if(available&&!access)access={boot,managed,demo:arm.demo,client:id,
      session:managed?session:null,open:arm.demo||managed};
    return access;
  }
  window.motorAccess=accessFor;
  const wait=ms=>new Promise(done=>setTimeout(done,ms));
  const moving=action=>['move','hold','mirror','park'].includes(action);
  const marking=action=>action==='teach'||action==='clear_limits';
  const sceneReady=()=>typeof feeds!=='undefined'&&feeds.head?.sceneLive?.()===true;
  const sceneWarning='Live scene camera required for motor control. Check the camera connection.';
  const axis=(name,u)=>name==='can'?'J1 shoulder pitch':
    ({'1:STS3095':'J2 shoulder roll','2:STS3095':'J4 elbow','3:STS3250':'J3 upper arm twist',
      '4:STS3215':'J5 forearm twist','5:STS3215':'J6 wrist pitch','6:STS3215':'J7 wrist roll'})[u.id+':'+u.model];
  const reading=(name,u)=>name==='can'?u.turns:u.position;
  const raw=(name,n)=>!Number.isFinite(n)?'—':name==='can'?n.toFixed(4)+' rotor turns':n+' ticks';
  const taught=u=>!u.estimate_unavailable&&u.limits?.ready===true&&Number.isFinite(u.limits.negative)&&
    Number.isFinite(u.limits.positive)&&u.limits.negative!==u.limits.positive;
  const stationary=u=>u.torque===false&&!u.moving&&Math.abs(u.speed)<1;
  const canMark=(name,u)=>!!u?.limits&&!!axis(name,u)&&!u.issue&&!u.estimate_unavailable&&stationary(u)&&
    Number.isFinite(reading(name,u))&&(name!=='can'||current.gem.arm.can.can_hold);
  function canReadCounts(arm){
    const can=arm?.can,u=can?.units[0];
    return arm?.demo===false&&can?.connected&&can.node===1&&can.units.length===1&&!can.reading_counts&&
      u.id===1&&u.estimate_unavailable===true&&u.torque===false&&!u.issue;
  }
  // Why the arm cannot start copying the simulator, or an empty string.
  function mirrorBlock(arm){
    if(!arm.demo&&!sceneReady())return sceneWarning;
    if(!owned&&!current.gem.active)return 'Take simulator control first.';
    if(!arm.demo&&!(arm.can.present&&arm.sts.present))return 'Plug in both motor adapters.';
    return '';
  }
  const phases={manual:'Manual control',joining:'Moving to the simulated pose',mirroring:'Mirroring the simulator',
    holding:'Holding still',parking:'Parking',parked:'Parked'};
  // The panel is drawn ten times a second. Leave unchanged labels alone.
  const text=(node,value)=>{if(node.textContent!==value)node.textContent=value;};

  // Never retry a movement. A busy gateway refused delivery, so a confirmed
  // release can be attempted briefly. An unknown outcome always ends the gesture.
  async function send(bus,action,fields={}){
    const release=action==='release'||action==='idle';
    if(sending){
      if(release)report('Release not sent. The previous command is still in progress. Support the joint and try again when it finishes.');
      return false;
    }
    sending=action;
    $('motors-submit').disabled=true;
    report('');
    try{
      const initialBoot=boot,generation=cancelled,arm=current?.gem?.arm,initialFeedback=arm?.feedback_ms;
      const viewer=accessFor(arm);
      if(!viewer||!viewer.open&&action!=='unlock')throw Error(reconnect);
      if(!arm?.demo&&(marking(action)||action==='mirror'||action==='hold')){
        // Start from the next report, so the request has its full lifetime.
        const until=performance.now()+500,initialSession=session;
        while(current?.gem?.arm?.feedback_ms===initialFeedback&&performance.now()<until)await wait(20);
        if(session!==initialSession||!(current?.gem?.arm?.feedback_ms>initialFeedback))
          throw Error('Wait for fresh motor feedback and try again.');
      }
      if(!arm?.demo&&(moving(action)||marking(action))){
        const now=current?.gem?.arm,u=now?.[bus]?.units.find(unit=>unit.id===fields.id);
        if(!now||now.demo)throw Error('Check the hardware connection.');
        if(moving(action)&&action!=='park'&&!sceneReady())throw Error(sceneWarning);
        if(action==='mirror'){
          const reason=mirrorBlock(now);
          if(reason)throw Error(reason);
        }else if(action==='park'){
          if(!now.mirror?.running)throw Error('The arm is not mirroring.');
        }else if(marking(action)){
          if(!canMark(bus,u))throw Error('Check the encoder. Support the joint and keep it still with torque off.');
        }else if(!u||!taught(u)||u.issue||action==='hold'&&!now.can.can_hold){
          throw Error('Check the joint and teach both limits before moving.');
        }
      }
      const request={op:'arm',boot:initialBoot,client:viewer.client,bus,action,feedback_ms:current?.gem?.arm?.feedback_ms,...fields};
      for(const until=performance.now()+(release?180:3000);;){
        if(accessFor(current?.gem?.arm)!==viewer)throw Error(reconnect);
        if(generation!==cancelled)throw Error('Command cancelled.');
        if(viewer.managed){
          request.session=viewer.session;
          request.freshness_token=token;
        }else request.token=motorToken;
        if(boot!==initialBoot||(moving(action)||marking(action))&&(!simulationLive()||document.hidden))throw Error('Command cancelled. Check the live connection.');
        try{
          await window.gemPost(request);
          if(accessFor(current?.gem?.arm)!==viewer)throw Error(reconnect);
          if(action==='unlock')viewer.open=true;
          return true;
        }catch(error){
          if(moving(action)||marking(action)||!/request is in progress/.test(error.message)||performance.now()+60>=until)throw error;
          await wait(60);
          if(performance.now()>=until)throw error;
        }
      }
    }catch(error){
      cancel();
      if(/access token/.test(error.message)||error.message===reconnect){access=null;motorToken='';}
      report((release?'Release unconfirmed. Check torque. ':'')+error.message);
      return false;
    }finally{sending=false;render();setTimeout(flush);}
  }
  function flush(){
    if(!pending||sending)return;
    const next=pending;
    pending=null;
    if(performance.now()-next.at>=180){report('Move expired. Check the joint and move again.');return;}
    if(simulationLive()&&!document.hidden)send(next.bus,'move',next.fields);
  }

  function limit(label,[min,max,value]){
    const input=el('input',{type:'range',min,max,value,ariaLabel:label}),output=el('output');
    const show=()=>{output.textContent=input.value;};
    input.oninput=show;show();
    return {input,node:el('label',{className:'motor-limit'},label,input,output)};
  }

  function stopMirror(){
    invalidate();
    // The live channel is not held up by another request, such as a plan.
    const abort=()=>window.send({type:'gem_stop',run_id:'arm'});
    abort();setTimeout(abort,60);setTimeout(abort,150);
  }
  const copying=arm=>['joining','mirroring'].includes(arm?.mirror?.state?.phase);
  $('mirror-start').onclick=()=>{
    cancel();
    const arm=current.gem.arm;
    if(copying(arm))return stopMirror();
    if($('mirror-start').disabled||mirrorBlock(arm))return;
    const start=()=>send(null,'mirror',{session});
    if(arm.demo)return start();
    ask('The arm will move to the current simulator pose and follow subsequent tasks. Check the whole path and keep the power cutoff in reach. Start mirroring?',start);
  };
  $('mirror-park').onclick=()=>{
    if($('mirror-park').disabled)return;
    const park=()=>send(null,'park',{confirmed:true,session,freshness_token:token});
    if(current.gem.arm.demo)return park();
    ask('Park closes the jaws, folds the arm and releases torque except at the elbow. Check the path and keep the cutoff in reach. Park now?',park);
  };

  const guideTitle=el('b');
  const guide=el('p',{className:'note',hidden:true},guideTitle,
    'Support the arm with torque off. Move one joint by hand, stop well before any obstruction and mark each endpoint while still. '+
    'Mark negative toward the lower simulated joint angle and positive toward the higher angle. Encoder counts may run backwards. '+
    'Check clearance from the support bar at every combination of joint angles. Neither the limits nor the camera detect collisions.');
  let manual=false;
  const toggle=$('motor-manual');
  toggle.onclick=()=>{
    if(sending)return;
    cancel();manual=!manual;render();
  };
  busBox.append(guide);
  const views={};
  for(const [name,kind] of Object.entries(kinds)){
    const v=views[name]={joints:new Map()};
    v.status=el('span',{className:'motor-status'});
    v.rate=el('select',{ariaLabel:kind.title+' rate'},...kind.rates.map(([value,text])=>el('option',{value,textContent:text})));
    v.connect=el('button',{type:'button',textContent:kind.connect,onclick:()=>{
      const on=current.gem.arm[name].connected;cancel();send(name,on?'disconnect':'connect',on?{}:{rate:+v.rate.value});}});
    v.speed=limit('Speed °/s',kind.speed);
    v.acceleration=limit(name==='can'?'Accel °/s²':'Accel',kind.acceleration);
    v.settings=el('div',{className:'motor-settings'},v.speed.node,v.acceleration.node);
    v.list=el('div');
    if(name==='can'){
      v.node=el('select',{ariaLabel:'Motor node',onchange:()=>send('can','select',{id:+v.node.value})});
      v.travel=el('select',{ariaLabel:'Shoulder travel'},...[[150,'±15°'],[450,'±45°'],[900,'±90°'],[1800,'±180°']]
        .map(([value,textContent])=>el('option',{value,textContent})));
      v.travel.value=150;
      v.counts=el('button',{type:'button',textContent:'Read J1 counts',hidden:true,onclick:()=>{
        if(!sending&&simulationLive()&&canReadCounts(current?.gem?.arm))send('can','read_counts',{id:1});
      }});
      v.settings.append(v.node,el('label',{className:'motor-limit'},'Travel',v.travel),v.counts);
    }
    busBox.append(el('section',{className:'motor-bus',ariaLabel:kind.title},
      el('div',{className:'packing-head'},el('b',{textContent:kind.title}),v.status,v.rate,v.connect),v.settings,v.list));
  }

  function joint(name,id){
    const v=views[name],kind=kinds[name];
    let j=v.joints.get(id);
    if(j)return j;
    j={title:el('b'),actual:el('span',{className:'motor-actual'}),info:el('small'),
      slider:el('input',{type:'range',step:1}),hold:el('button',{type:'button',textContent:'Hold here'}),
      release:el('button',{type:'button',textContent:'Release torque'})};
    j.hold.onclick=()=>{
      if(j.hold.disabled)return;
      cancel();
      const hold=()=>send(name,'hold',{id,speed:+v.speed.input.value,acceleration:+v.acceleration.input.value});
      if(current.gem.arm.demo)return hold();
      ask('Hold this shoulder position and engage torque? Support the arm and check clearance from the bar first.',hold);
    };
    j.release.onclick=()=>{
      cancel();
      ask('Support the joint first. The arm can drop as soon as torque is released.',()=>send(name,name==='can'?'idle':'release',{id}));
    };
    j.endpoints=el('span');
    j.status=el('span',{className:'motor-status'});
    const mark=(point,label)=>{
      const button=el('button',{type:'button',textContent:label});
      button.onclick=()=>{
        cancel();
        const arm=current.gem.arm,u=arm[name].units.find(unit=>unit.id===id);
        if(button.disabled||arm.demo||!canMark(name,u))return;
        const joint=axis(name,u);
        const question=point?
          `Mark the current position as the ${point} endpoint for ${joint}? Keep the supported joint still with torque off. Confirm it stays well clear of the support bar and other obstructions.`:
          `Clear both limits for ${joint}? Motor control will stay locked until you teach them again.`;
        ask(question,()=>send(name,point?'teach':'clear_limits',point?{id,point}:{id}));
      };
      return button;
    };
    j.negative=mark('negative','Mark negative');
    j.positive=mark('positive','Mark positive');
    j.clear=mark(null,'Clear limits');
    j.teach=el('div',{className:'motor-settings motor-teach',hidden:true},j.endpoints,j.negative,j.positive,j.clear,j.status);
    const s=j.slider;
    // A click on the track would throw the joint across its range. Only the handle
    // and the arrow keys set a target.
    function begin(key=false){
      if(!s.disabled)drag={name,id,key};
    }
    s.onpointerdown=e=>{
      const box=s.getBoundingClientRect(),part=(s.value-s.min)/(s.max-s.min);
      const handle=box.left+10+part*(box.width-20);
      if(drag||Math.abs(e.clientX-handle)>16||e.isPrimary===false||e.button>0){
        e.preventDefault();return;
      }
      begin();
      if(!drag)e.preventDefault();
    };
    s.onkeydown=e=>{
      if(/^Arrow/.test(e.key))begin(true);
      else if(/^(Home|End|Page)/.test(e.key))e.preventDefault();
    };
    s.onkeyup=s.onpointerup=s.onpointercancel=s.onlostpointercapture=s.onblur=()=>{
      if(drag?.id===id&&drag.name===name)drag=null;
    };
    s.oninput=()=>{
      if(s.disabled||drag?.name!==name||drag.id!==id||!simulationLive()||sending&&sending!=='move'){render(true);return;}
      j.touched=performance.now();
      pending={bus:name,at:j.touched,fields:{id,target:+s.value,speed:+v.speed.input.value,
        acceleration:+v.acceleration.input.value,feedback_ms:current.gem.arm.feedback_ms}};
      flush();
    };
    j.root=el('div',{className:'motor-joint'},el('div',{className:'packing-head'},j.title,j.actual,name==='can'?j.hold:'',j.release),s,j.info,j.teach);
    v.list.append(j.root);
    v.joints.set(id,j);
    s.setAttribute('aria-label',kind.title+' '+id+' position');
    return j;
  }

  function render(force=false){
    const arm=current?.gem?.arm,live=simulationLive();
    const viewer=accessFor(arm);
    panel.hidden=!arm||!!window.teleop?.live;
    if(panel.hidden){cancel();panel.dataset.drive='';return;}
    if(!live)cancel();
    const open=!!viewer?.open,managed=arm.admiral===true&&!arm.demo;
    text($('motors-mode'),arm.demo?'Simulated motors':live?'Hardware':'Hardware · check feedback');
    $('motors-access').hidden=!managed||open;
    if(managed)text($('motors-access'),viewer?'Motor controls use your signed-in Admiral session.':'Use the signed-in Admiral viewer.');
    $('motors-prompt').hidden=$('motors-unlock').hidden=open||!viewer;
    $('motors-token').disabled=$('motors-token').hidden=managed;
    text($('motors-submit'),'Unlock');
    $('motors-submit').disabled=!!sending||!viewer;
    $('motor-mirror').hidden=!open||!arm.mirror;
    busBox.hidden=!open;
    if(!open)manual=false;
    panel.dataset.drive=arm.mirror&&!manual?(open?'open':'locked'):'';
    if(!open)return;
    const mirror=arm.mirror,phase=mirror?.state?.phase,camera=arm.demo||sceneReady();
    if(!camera)cancel();
    if(mirror){
      const start=$('mirror-start'),copy=copying(arm),block=copy?'':mirrorBlock(arm);
      text(start,copy?'Stop':mirror.running?'Resume':'Mirror the simulator');
      start.disabled=!copy&&(!live||!!sending||!!mirror.release_locked||!!mirror.power_action||!!block||phase==='parking'||phase==='manual'||!!mirror.gesture);
      $('mirror-park').hidden=!mirror.running||phase==='parking'||!!mirror.power_controls&&window.teleop?.live;
      $('mirror-park').disabled=!live||!!sending||phase==='manual'||!!mirror.gesture||
        !!mirror.power_controls&&(!camera||!owned||phase!=='holding'||!!current.gem.active||!!mirror.power_action);
      text($('mirror-status'),mirror.note||mirror.state?.note||(phase?phases[phase]+(mirror.state.blocked?' · keeping clear of the post':''):
        sending==='mirror'?'Starting…':block));
      if(mirror.running)manual=false;
      toggle.hidden=mirror.running;
      toggle.disabled=!!sending;
      text(toggle,manual?'Hide motor setup':'Motor setup');
      busBox.hidden=!manual;
    }
    if(busBox.hidden)return;
    guide.hidden=arm.demo;
    text(guideTitle,'Teach the limits after each connection to move one joint by hand. ');
    for(const [name,kind] of Object.entries(kinds)){
      const state=arm[name],v=views[name],ready=live&&!sending;
      if(v.demo!==arm.demo){
        v.demo=arm.demo;
        v.speed.input.max=arm.demo?kind.speed[1]:5;
        v.speed.input.value=arm.demo?kind.speed[2]:5;
        v.speed.input.oninput();
      }
      text(v.status,!state.connected&&!state.present?'Adapter not plugged in. '+state.message:state.message);
      text(v.connect,state.connected?'Disconnect':kind.connect);
      v.connect.disabled=!ready||!state.connected&&!state.present;
      v.rate.hidden=state.connected;
      v.settings.hidden=!state.connected;
      if(v.node){
        const nodes=state.nodes||[];
        if(v.node.dataset.nodes!==String(nodes)){
          v.node.dataset.nodes=String(nodes);
          v.node.replaceChildren(...(state.node==null?[el('option',{value:'',textContent:'Choose node'})]:[]),...nodes.map(n=>el('option',{value:n,textContent:'Node '+n})));
        }
        v.node.value=state.node??'';
        v.node.hidden=nodes.length<2;
        v.node.disabled=!ready||state.active;
        v.counts.hidden=!canReadCounts(arm);
        v.counts.disabled=!ready;
      }
      const ids=new Set(state.units.map(u=>u.id));
      for(const [id,j] of v.joints)if(!ids.has(id)){j.root.remove();v.joints.delete(id);}
      for(const u of state.units){
        const j=joint(name,u.id),degrees=n=>(n*kind.unit).toFixed(1)+'°';
        const held=drag?.name===name&&drag.id===u.id;
        const range=name==='can'?+v.travel.value:0;
        const mapped=axis(name,u),calibrated=arm.demo||!!mapped&&taught(u);
        text(j.title,(arm.demo?u.name:mapped||'Unmapped motor')+(name==='sts'?' · ID '+u.id:''));
        j.slider.setAttribute('aria-label',kind.title+' '+u.id+' position');
        const angle=degrees(u.position)+(u.target==null?'':' → '+degrees(u.target));
        const unavailable=name==='can'&&u.estimate_unavailable;
        const count=name==='can'&&live&&Number.isInteger(u.shadow_count);
        text(j.actual,unavailable?'Position unavailable':
          arm.demo?angle:raw(name,reading(name,u))+(name==='can'&&!state.active?'':' · '+angle));
        j.teach.hidden=arm.demo;
        if(!arm.demo){
          const limits=u.limits;
          const enabled=ready&&canMark(name,u);
          j.negative.disabled=j.positive.disabled=!enabled;
          j.clear.disabled=!enabled||limits?.negative==null&&limits?.positive==null;
          text(j.endpoints,'Negative '+raw(name,limits?.negative)+' · Positive '+raw(name,limits?.positive));
          text(j.status,!mapped?'No simulated joint mapping. Read only.':
            !limits?'Update the device workload to teach limits.':
            limits.message||(!stationary(u)&&!calibrated?'Support the joint and let it settle with torque off.':
              calibrated?'Limits set.':'Teach both endpoints.'));
        }
        text(j.info,[u.model,u.torque?'Torque on':'Torque off',unavailable?'Speed unavailable':u.speed.toFixed(0)+'°/s',
          count?'Direct count '+u.shadow_count+' ticks':unavailable?'Direct count unavailable':'',
          name==='can'&&live&&Number.isInteger(u.count_in_cpr)?'Count in CPR '+u.count_in_cpr:'',
          u.voltage==null?'':u.voltage.toFixed(1)+' V',u.temperature==null?'':u.temperature+' °C',u.issue,
          !arm.demo&&calibrated&&u.limits.negative>u.limits.positive?'Higher encoder values correspond to lower simulated angles':''].filter(Boolean).join(' · '));
        j.info.classList.toggle('motor-issue',!!u.issue);
        // Keep a target outside a newly chosen travel reachable. Never clamp it silently.
        const at=u.target??u.position,reach=Math.max(range,Math.abs(at));
        const low=name==='can'?Math.max(-reach,u.low):u.low,high=name==='can'?Math.min(reach,u.high):u.high;
        if(!held||!arm.demo){j.slider.min=low;j.slider.max=high;}
        if((!held&&performance.now()-(j.touched||0)>400)||force)j.slider.value=at;
        j.slider.disabled=!live||!camera||!calibrated||!(low<high)||!!sending&&sending!=='move'||(name==='can'?!state.active:!!u.issue);
        j.hold.disabled=!ready||!camera||!calibrated||!state.can_hold;
        if(held&&j.slider.disabled)cancel();
        j.release.disabled=arm.demo&&!live||(name==='can'?!state.can_idle:!u.torque);
      }
    }
  }

  $('motors-unlock').onsubmit=async e=>{
    e.preventDefault();
    const viewer=accessFor(current?.gem?.arm);
    if(sending||!viewer||viewer.managed||viewer.open)return;
    motorToken=viewer.managed?'':$('motors-token').value.trim();
    $('motors-token').value='';
    if(!await send(null,'unlock'))motorToken='';
  };
  addEventListener('keydown',e=>{if(e.key==='Escape')invalidate();});
  addEventListener('blur',invalidate);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)invalidate();});
  setInterval(render,100);
})();
