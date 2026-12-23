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
  let motorToken='',access=null,sending=false,pending=null,drag=null,stopping=false;

  function report(message){notice.hidden=!message;notice.textContent=message||'';}
  function cancel(){pending=null;drag=null;}
  const reconnect='Reconnect the Admiral viewer.';
  // A challenge rotates on every report. Access belongs to the viewer session,
  // and even a delayed unlock reply must not transfer it to another viewer.
  function accessFor(arm){
    const managed=arm?.admiral===true&&!arm.demo;
    const available=arm&&(!managed||(datagramConfig?.auth_mode==='local'&&!datagramConfig.development_udp&&
      /^[a-f0-9]{32}$/.test(socket?.client)&&session&&token&&simulationLive()));
    if(access&&(!available||access.boot!==boot||access.managed!==managed||access.demo!==arm.demo||
      managed&&(access.session!==session||access.client!==socket.client))){
      cancel();access=null;motorToken='';$('motors-token').value='';
    }
    if(available&&!access)access={boot,managed,demo:arm.demo,client:managed?socket.client:client,
      session:managed?session:null,open:arm.demo};
    return access;
  }
  const wait=ms=>new Promise(done=>setTimeout(done,ms));
  const moving=action=>['move','hold','follow','align','drive'].includes(action);
  const marking=action=>action==='teach'||action==='clear_limits';
  const sceneReady=()=>typeof feeds!=='undefined'&&feeds.head?.sceneLive?.()===true;
  const sceneWarning='Live scene camera required for motor control. Check the camera connection.';
  const axis=(name,u)=>name==='can'?'J1 shoulder pitch':
    ({'1:STS3095':'J2 shoulder roll','2:STS3095':'J4 elbow','3:STS3250':'J3 upper arm twist'})[u.id+':'+u.model];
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
  function followBlock(arm){
    if(arm.demo)return '';
    if(!sceneReady())return sceneWarning;
    if(!owned)return 'Take simulator control before following.';
    if(current.gem.active||demo||held)
      return 'Finish the running task or gesture before following. Only manual controls can drive the hardware.';
    if(!arm.sts.units.every(u=>axis('sts',u)&&taught(u))||
       arm.can.active&&(!arm.can.units.length||!arm.can.units.every(taught)))
      return 'Teach both limits on every connected servo and the active shoulder before following.';
    return '';
  }
  // The panel is drawn ten times a second. Leave unchanged labels alone.
  const text=(node,value)=>{if(node.textContent!==value)node.textContent=value;};

  // Physical goals are unwrapped encoder ticks, independent of the editable
  // preview. Keep only a live gesture. The worker bounds every write using
  // fresh feedback and never receives a long-running trajectory.
  const deg=(tick,rest)=>Number(((tick-rest)*360/4096).toFixed(1))+'°';
  function driveBlock(arm,r,u){
    if(!simulationLive()||document.hidden||arm.sts.stale||!arm.sts.connected||!arm.can.connected||arm.can.stale||
        !Number.isSafeInteger(arm.feedback_ms))return 'Wait for fresh motor feedback.';
    if(!sceneReady())return sceneWarning;
    if(arm.following||current.gem.active||demo||held)return 'Finish the current motion first.';
    if(!r||!u||!axis('sts',u)||typeof r.block!=='string')return 'Waiting for joint limits.';
    if(r.block||u.issue)return r.block||u.issue;
    if(![r.start,r.end,r.rest,r.position,r.offset,u.position].every(Number.isInteger)||
       typeof u.torque!=='boolean'||u.offset!==r.offset||r.end<=r.start||r.end-r.start>=4096||
       r.position<r.start||r.position>r.end)return 'Check servo range and position.';
    return '';
  }
  function driveTick(){
    const g=drag,arm=current?.gem?.arm;
    if(!g?.drive||!arm)return;
    const u=arm.sts.units.find(x=>x.id===g.id),r=arm.recorded?.[g.id];
    if(g.viewer!==accessFor(arm)||!access?.open||driveBlock(arm,r,u)||r.offset!==g.offset||
        g.start!==r.start||g.end!==r.end||g.powered&&!u.torque){
      cancel();return;
    }
    if(sending||g.target==null||arm.feedback_ms<=g.after)return;
    if(g.powered!==u.torque&&!g.started){cancel();return;}
    if(g.started&&!u.torque){
      if(arm.feedback_ms-g.after>600)cancel();
      return;
    }
    g.powered=u.torque;
    if(g.target===r.position||u.torque&&g.target===r.position+u.target-u.position)return;
    g.after=arm.feedback_ms;
    g.started=true;
    send('sts','drive',{id:g.id,target:g.target,expected:u.position,expected_torque:u.torque,offset:r.offset});
  }
  function liveRow(j,arm,u,active){
    const r=arm.recorded[u.id],s=j.slider,block=driveBlock(arm,r,u);
    const valid=Number.isInteger(r?.position)&&Number.isInteger(r.start)&&Number.isInteger(r.end);
    j.live=true;
    s.disabled=!!block||!!drag&&!active||!!sending&&sending!=='drive';
    s.id='drive-'+u.id;
    s.setAttribute('aria-label',axis('sts',u)+' real motor');
    if(valid){
      s.min=r.start;s.max=r.end;
      if(!active)s.value=r.position;
      s.setAttribute('aria-valuetext',deg(+s.value,r.rest));
    }
    const aim=active&&valid&&drag.target!=null?' → '+deg(drag.target,r.rest):'';
    text(j.actual,valid?deg(r.position,r.rest)+aim:'—');
    text(j.info,block||[deg(r.start,r.rest)+' to '+deg(r.end,r.rest),
      u.torque?'Holding torque':'Torque off',u.position+' ticks',
      r.start!==r.low||r.end!==r.high?'Limited at encoder zero':''].filter(Boolean).join(' · '));
    j.info.classList.toggle('motor-issue',!!block);
    j.release.disabled=!u.torque||!!sending||!!drag;
    if(active&&block)cancel();
  }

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
      const initialBoot=boot,arm=current?.gem?.arm,initialFeedback=arm?.feedback_ms;
      const viewer=accessFor(arm);
      if(!viewer||!viewer.open&&action!=='unlock')throw Error(reconnect);
      if(!arm?.demo&&(marking(action)||action==='follow'||action==='hold'||action==='align')){
        // confirm() blocks the browser's message loop. Require a fresh report
        // from the same session after the operator dismisses it.
        const until=performance.now()+500,initialSession=session;
        while(current?.gem?.arm?.feedback_ms===initialFeedback&&performance.now()<until)await wait(20);
        if(session!==initialSession||!(current?.gem?.arm?.feedback_ms>initialFeedback))
          throw Error('Wait for fresh motor feedback and try again.');
      }
      if(!arm?.demo&&(moving(action)||marking(action))){
        const now=current?.gem?.arm,u=now?.[bus]?.units.find(unit=>unit.id===fields.id);
        if(!now||now.demo||now.following)throw Error('Check the hardware connection and stop following first.');
        if(moving(action)&&!sceneReady())throw Error(sceneWarning);
        if(action==='align'){
          if(!canAlign(now)||String(fields.expected)!==String(readPositions(now)))throw Error('Servo readings changed. Check the arm.');
        }else if(action==='drive'){
          if(!drag?.drive||drag.id!==fields.id||driveBlock(now,now.recorded?.[fields.id],u))
            throw Error('Check live feedback before dragging.');
        }else if(action==='follow'){
          const reason=followBlock(now);
          if(reason)throw Error(reason);
        }else if(marking(action)){
          if(!canMark(bus,u))throw Error('Check the encoder. Support the joint and keep it still with torque off.');
        }else if(!u||!taught(u)||u.issue||action==='hold'&&!now.can.can_hold){
          throw Error('Check the joint and teach both limits before moving.');
        }
      }
      const request={op:'arm',boot:initialBoot,client:viewer.client,bus,action,feedback_ms:current?.gem?.arm?.feedback_ms,...fields};
      for(const until=performance.now()+(release?180:3000);;){
        if(accessFor(current?.gem?.arm)!==viewer)throw Error(reconnect);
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

  const reverse=[['can','Shoulder pitch'],['sts:1','Shoulder'],['sts:2','Forearm'],['sts:3','Forearm rotation']].map(([key,name])=>{
    const box=el('input',{type:'checkbox'});
    $('follow-reverse').append(el('label',{className:'motor-limit'},box,name));
    return {key,box};
  });
  function stopFollowing(){
    // The live channel is not held up by another request, such as a plan.
    const abort=()=>window.send({type:'gem_stop',run_id:'arm'});
    abort();setTimeout(abort,60);setTimeout(abort,150);
    send(null,'unfollow');
  }
  $('follow-start').onclick=()=>{
    cancel();
    const arm=current.gem.arm;
    if(arm.following)return stopFollowing();
    if($('follow-start').disabled||followBlock(arm))return;
    const travel=+$('follow-travel').value,on=unit=>'can:'+unit.id;
    if(!confirm(arm.demo?`The motors will copy the simulated arm, up to ${travel}° either way from where they are now. Servos switch torque on when they first move. Is the arm supported and clear?`:
      `The motors will follow manual input within the taught limits and ±${travel}° of this pose. Servos engage torque on the first move. Have you verified clearance from the support bar throughout the full combined range and kept the power cutoff in reach?`))return;
    const picked=arm.demo?reverse.filter(r=>r.box.checked).flatMap(r=>r.key==='can'?arm.can.units.map(on):[r.key]):[];
    send(null,'follow',{travel,session,reverse:picked});
  };

  const guideTitle=el('b');
  const guide=el('p',{className:'note',hidden:true},guideTitle,
    'Support the arm with torque off. Move one joint by hand, stop well before any obstruction and mark each endpoint while still. '+
    'Mark negative toward the lower simulated joint angle and positive toward the higher angle. Encoder counts may run backwards. '+
    'Check clearance from the support bar at every combination of joint angles. Neither the limits nor the camera detect collisions.');
  let manual=false;
  const toggle=el('button',{type:'button',id:'motor-manual',hidden:true,onclick:()=>{
    if(sending||current.gem.arm.following)return;
    cancel();manual=!manual;render();
  }});
  const driveGuide=el('p',{className:'note',hidden:true},
    'Drag and hold a handle to move one real joint. Let go to stop sending targets. The motor holds its last goal. Watch the post and cables.');
  const readPositions=arm=>[1,2,3].map(id=>arm.sts.units.find(u=>u.id===id)?.position);
  function canAlign(arm){
    return !!arm?.recorded&&arm.sts.units.length===3&&arm.sts.units.every(u=>
      !u.torque&&!u.moving&&!driveBlock(arm,arm.recorded[u.id],u));
  }
  const align=el('button',{id:'motor-align',type:'button',textContent:'Enable full travel',hidden:true,onclick:()=>{
    const arm=current?.gem?.arm;
    if(align.disabled||align.hidden||sending||drag||!canAlign(arm))return;
    const expected=readPositions(arm);
    if(confirm('Apply temporary J2 and J3 encoder offsets for this power session? Support the stationary arm with all servos off. Other tools will see shifted counts. The EEPROM stays locked and no movement is requested.'))
      send('sts','align',{expected});
  }});
  busBox.append(driveGuide,align,guide);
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

  busBox.append(toggle);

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
      if(!current.gem.arm.demo&&!confirm('Hold this shoulder position and engage torque? Support the arm and check clearance from the bar first.'))return;
      send(name,'hold',{id,speed:+v.speed.input.value,acceleration:+v.acceleration.input.value});
    };
    j.release.onclick=()=>{
      cancel();
      if(confirm('Support the joint first. The arm can drop as soon as torque is released.'))send(name,name==='can'?'idle':'release',{id});
    };
    j.endpoints=el('span');
    j.status=el('span',{className:'motor-status'});
    const mark=(point,label)=>{
      const button=el('button',{type:'button',textContent:label});
      button.onclick=()=>{
        cancel();
        const arm=current.gem.arm,u=arm[name].units.find(unit=>unit.id===id);
        if(button.disabled||arm.demo||arm.following||!canMark(name,u))return;
        const joint=axis(name,u);
        const question=point?
          `Mark the current position as the ${point} endpoint for ${joint}? Keep the supported joint still with torque off. Confirm it stays well clear of the support bar and other obstructions.`:
          `Clear both limits for ${joint}? Motor control will stay locked until you teach them again.`;
        if(confirm(question))send(name,point?'teach':'clear_limits',point?{id,point}:{id});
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
      if(s.disabled||j.live&&(drag||sending))return;
      if(!j.live){drag={name,id,key};return;}
      const arm=current.gem.arm,r=arm.recorded?.[id],u=arm.sts.units.find(x=>x.id===id);
      if(!accessFor(arm)?.open||driveBlock(arm,r,u))return;
      drag={name,id,key,drive:true,viewer:access,after:-1,offset:r.offset,start:r.start,end:r.end,powered:u.torque};
    }
    s.onpointerdown=e=>{
      const box=s.getBoundingClientRect(),part=(s.value-s.min)/(s.max-s.min);
      const handle=box.left+10+part*(box.width-20);
      if(drag||Math.abs(e.clientX-handle)>16||e.isPrimary===false||e.button>0){
        e.preventDefault();return;
      }
      begin();
      if(!drag)e.preventDefault();
      else if(j.live)s.setPointerCapture?.(e.pointerId);
    };
    s.onkeydown=e=>{
      if(/^Arrow/.test(e.key))begin(true);
      else if(/^(Home|End|Page)/.test(e.key))e.preventDefault();
    };
    s.onkeyup=s.onpointerup=s.onpointercancel=s.onlostpointercapture=s.onblur=()=>{
      if(drag?.id===id&&drag.name===name){drag=null;if(j.live)render(true);}
    };
    s.oninput=()=>{
      if(j.live){
        if(!s.disabled&&drag?.drive&&drag.id===id){
          drag.target=+s.value;
          driveTick();
        }
        return;
      }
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
    panel.hidden=!arm;
    if(!arm){cancel();panel.dataset.drive='';return;}
    if(!live)cancel();
    const open=!!viewer?.open,managed=arm.admiral===true&&!arm.demo;
    text($('motors-mode'),arm.demo?'Simulated motors':live?'Hardware':'Hardware · check feedback');
    $('motors-access').hidden=!managed||open;
    if(managed)text($('motors-access'),viewer?(arm.recorded?'J2–J4 sliders drive real servos and can engage torque. Check clearance as you drag.':'Motor controls use your signed-in Admiral session.'):'Use the signed-in Admiral viewer.');
    $('motors-prompt').hidden=$('motors-unlock').hidden=open||!viewer;
    $('motors-token').disabled=$('motors-token').hidden=managed;
    text($('motors-submit'),managed?(sending==='unlock'?'Opening…':'Open motor controls'):'Unlock');
    $('motors-submit').disabled=!!sending||!viewer;
    busBox.hidden=$('motor-follow').hidden=!open;
    if(!open)manual=false;
    panel.dataset.drive=arm.recorded&&!manual&&!arm.following?(open?'open':'locked'):'';
    if(!open)return;
    const simple=!!arm.recorded&&!manual&&!arm.following;
    toggle.hidden=!arm.recorded;
    toggle.disabled=!!(sending||arm.following);
    text(toggle,simple?'Calibration and advanced controls':'Back to live sliders');
    driveGuide.hidden=!simple;
    align.hidden=!simple||![1,3].some(id=>arm.recorded[id]?.offset===0);
    align.disabled=!!(sending||drag)||!canAlign(arm);
    $('motor-follow').hidden=simple;
    guide.hidden=arm.demo||simple;
    text(guideTitle,'Teach the limits after each connection for sliders or following. ');
    const following=!!arm.following,start=$('follow-start'),blocked=followBlock(arm),camera=arm.demo||sceneReady();
    if(following||!camera)cancel();
    if(!following)stopping=false;
    if(following&&!camera&&owned&&!stopping){
      stopping=true;
      stopFollowing();
      report('Scene lost. Requested a stop. Check the hardware and torque.');
    }
    text(start,following?'Stop following':'Follow the simulator');
    text($('follow-status'),following?'Following with '+arm.following.length+(arm.following.length===1?' motor':' motors'):
      blocked||arm.note||'');
    start.disabled=!following&&(!live||!!sending||!!blocked||!(arm.can.active||arm.sts.units.length));
    $('follow-travel').disabled=following;
    const reverseMenu=$('follow-reverse').parentElement;
    if(reverseMenu)reverseMenu.hidden=!arm.demo;
    for(const r of reverse)r.box.disabled=!arm.demo||following;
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
      v.settings.hidden=!state.connected||simple&&(name==='sts'||!canReadCounts(arm));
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
      const order=[1,3,2];
      const units=name==='sts'&&arm.recorded?[...state.units].sort((a,b)=>order.indexOf(a.id)-order.indexOf(b.id)):state.units;
      for(const u of units){
        const j=joint(name,u.id),degrees=n=>(n*kind.unit).toFixed(1)+'°';
        j.live=false;
        j.slider.hidden=j.hold.hidden=simple&&name==='can';
        j.teach.hidden=arm.demo||simple;
        const held=drag?.name===name&&drag.id===u.id;
        const range=name==='can'?+v.travel.value:0;
        const mapped=axis(name,u),calibrated=arm.demo||!!mapped&&taught(u);
        text(j.title,(arm.demo?u.name:mapped||'Unmapped motor')+(name==='sts'?' · ID '+u.id:''));
        if(simple&&name==='sts'){
          liveRow(j,arm,u,held);
          continue;
        }
        j.slider.id='';
        j.slider.setAttribute('aria-label',kind.title+' '+u.id+' position');
        const angle=degrees(u.position)+(u.target==null?'':' → '+degrees(u.target));
        const unavailable=name==='can'&&u.estimate_unavailable;
        const count=name==='can'&&live&&Number.isInteger(u.shadow_count);
        const direct=count&&Number.isFinite(u.direct_deg)&&!u.issue;
        text(j.actual,unavailable?(direct?Number(u.direct_deg.toFixed(2))+'° from original rest':'Position unavailable'):
          arm.demo?angle:raw(name,reading(name,u))+(name==='can'&&!state.active?'':' · '+angle));
        j.teach.hidden=arm.demo||simple;
        if(!arm.demo){
          const limits=u.limits;
          const enabled=!simple&&ready&&!following&&canMark(name,u);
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
        j.slider.disabled=simple||!live||!camera||!calibrated||!(low<high)||following||!!sending&&sending!=='move'||(name==='can'?!state.active:!!u.issue);
        j.hold.disabled=simple||!ready||!camera||!calibrated||following||!state.can_hold;
        if(held&&j.slider.disabled)cancel();
        j.release.disabled=arm.demo&&!live||(name==='can'?!state.can_idle:!u.torque);
      }
    }
    driveTick();
  }

  $('motors-unlock').onsubmit=async e=>{
    e.preventDefault();
    const viewer=accessFor(current?.gem?.arm);
    if(sending||!viewer||viewer.open)return;
    motorToken=viewer.managed?'':$('motors-token').value.trim();
    $('motors-token').value='';
    if(!await send(null,'unlock'))motorToken='';
  };
  addEventListener('keydown',e=>{if(e.key==='Escape')cancel();});
  addEventListener('blur',cancel);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)cancel();});
  setInterval(render,100);
})();
