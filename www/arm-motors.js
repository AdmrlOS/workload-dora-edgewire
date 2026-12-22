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
  let token='',unlocked=false,sending=false,pending=null,drag=null,seenBoot=null;

  function report(message){notice.hidden=!message;notice.textContent=message||'';}
  function cancel(){pending=null;drag=null;}
  const wait=ms=>new Promise(done=>setTimeout(done,ms));
  // The panel is drawn ten times a second. Leave unchanged labels alone.
  const text=(node,value)=>{if(node.textContent!==value)node.textContent=value;};

  // The gateway refuses a request while another is in progress. That request never
  // reached the arm, so it may be sent again. Anything else has an unknown outcome.
  async function send(bus,action,fields={}){
    if(sending)return false;
    sending=true;
    try{
      for(const until=performance.now()+3000;;){
        try{
          await window.gemPost({op:'arm',boot,client,token,bus,action,...fields});
          report('');
          return true;
        }catch(error){
          if(action==='move'||!/request is in progress/.test(error.message)||performance.now()>until)throw error;
          await wait(60);
        }
      }
    }catch(error){
      const busy=/request is in progress/.test(error.message);
      if(action==='move'&&busy){pending??={bus,fields};await wait(60);return false;}
      cancel();
      if(/access token/.test(error.message))unlocked=false;
      report(error.message);
      return false;
    }finally{sending=false;render();setTimeout(flush);}
  }
  function flush(){
    if(!pending||sending)return;
    const next=pending;
    pending=null;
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
  $('follow-start').onclick=()=>{
    cancel();
    if(current.gem.arm.following){
      // The live channel is not held up by another request, such as a plan.
      const abort=()=>window.send({type:'gem_stop',run_id:'arm'});
      abort();setTimeout(abort,60);setTimeout(abort,150);
      send(null,'unfollow');
      return;
    }
    const travel=+$('follow-travel').value,on=unit=>'can:'+unit.id;
    if(!confirm(`The motors will copy the simulated arm, up to ${travel}° either way from where they are now. Servos switch torque on when they first move. Is the arm supported and clear?`))return;
    const picked=reverse.filter(r=>r.box.checked).flatMap(r=>r.key==='can'?current.gem.arm.can.units.map(on):[r.key]);
    send(null,'follow',{travel,session,reverse:picked});
  };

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
      v.settings.append(v.node,el('label',{className:'motor-limit'},'Travel',v.travel));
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
    j.hold.onclick=()=>send(name,'hold',{id,speed:+v.speed.input.value,acceleration:+v.acceleration.input.value});
    j.release.onclick=()=>{
      cancel();
      if(confirm('Support the joint first. The arm can drop as soon as torque is released.'))send(name,name==='can'?'idle':'release',{id});
    };
    const s=j.slider;
    // A click on the track would throw the joint across its range. Only the handle
    // and the arrow keys set a target.
    s.onpointerdown=e=>{
      const box=s.getBoundingClientRect(),part=(s.value-s.min)/(s.max-s.min);
      const handle=box.left+10+part*(box.width-20);
      drag=Math.abs(e.clientX-handle)<=16?{name,id}:null;
      if(!drag)e.preventDefault();
    };
    s.onkeydown=e=>{
      if(/^Arrow/.test(e.key))drag={name,id,key:true};
      else if(/^(Home|End|Page)/.test(e.key))e.preventDefault();
    };
    s.onkeyup=s.onpointerup=s.onpointercancel=()=>{if(drag?.id===id&&drag.name===name)drag=null;};
    s.oninput=()=>{
      if(drag?.name!==name||drag.id!==id||!simulationLive()){render(true);return;}
      j.touched=performance.now();
      pending={bus:name,fields:{id,target:+s.value,speed:+v.speed.input.value,acceleration:+v.acceleration.input.value}};
      flush();
    };
    j.root=el('div',{className:'motor-joint'},el('div',{className:'packing-head'},j.title,j.actual,name==='can'?j.hold:'',j.release),s,j.info);
    v.list.append(j.root);
    v.joints.set(id,j);
    s.setAttribute('aria-label',kind.title+' '+id+' position');
    return j;
  }

  function render(force=false){
    const arm=current?.gem?.arm,live=simulationLive();
    panel.hidden=!arm;
    if(!arm)return;
    if(boot!==seenBoot){seenBoot=boot;cancel();}
    if(!live)cancel();
    const open=arm.demo||unlocked;
    text($('motors-mode'),arm.demo?'Simulated motors':'Hardware');
    $('motors-unlock').hidden=open;
    busBox.hidden=$('motor-follow').hidden=!open;
    if(!open)return;
    const following=!!arm.following,start=$('follow-start');
    text(start,following?'Stop following':'Follow the simulator');
    text($('follow-status'),following?'Following with '+arm.following.length+(arm.following.length===1?' motor':' motors'):arm.note||'');
    start.disabled=!following&&(!live||sending||!(arm.can.active||arm.sts.units.length));
    $('follow-travel').disabled=following;
    for(const r of reverse)r.box.disabled=following;
    for(const [name,kind] of Object.entries(kinds)){
      const state=arm[name],v=views[name],ready=live&&!sending;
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
      }
      const ids=new Set(state.units.map(u=>u.id));
      for(const [id,j] of v.joints)if(!ids.has(id)){j.root.remove();v.joints.delete(id);}
      for(const u of state.units){
        const j=joint(name,u.id),degrees=n=>(n*kind.unit).toFixed(1)+'°';
        const held=drag?.name===name&&drag.id===u.id;
        const range=name==='can'?+v.travel.value:0;
        text(j.title,u.name+(name==='sts'?' · ID '+u.id:''));
        text(j.actual,degrees(u.position)+(u.target==null?'':' → '+degrees(u.target)));
        text(j.info,[u.model,u.torque?'Torque on':'Torque off',u.speed.toFixed(0)+'°/s',
          u.voltage==null?'':u.voltage.toFixed(1)+' V',u.temperature==null?'':u.temperature+' °C',u.issue].filter(Boolean).join(' · '));
        j.info.classList.toggle('motor-issue',!!u.issue);
        // Keep a target outside a newly chosen travel reachable. Never clamp it silently.
        const at=u.target??u.position,reach=Math.max(range,Math.abs(at));
        if(!held){j.slider.min=name==='can'?-reach:u.low;j.slider.max=name==='can'?reach:u.high;}
        if((!held&&performance.now()-(j.touched||0)>400)||force)j.slider.value=at;
        j.slider.disabled=!live||following||(name==='can'?!state.active:!!u.issue);
        j.hold.disabled=!ready||following||!state.can_hold;
        j.release.disabled=!live||(name==='can'?!state.can_idle:!u.torque);
      }
    }
  }

  $('motors-unlock').onsubmit=async e=>{
    e.preventDefault();
    token=$('motors-token').value.trim();
    $('motors-token').value='';
    unlocked=await send(null,'unlock');
    if(!unlocked)token='';
    render();
  };
  addEventListener('keydown',e=>{if(e.key==='Escape')cancel();});
  addEventListener('blur',cancel);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)cancel();});
  setInterval(render,100);
})();
