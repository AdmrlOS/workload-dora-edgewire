'use strict';
// The camera companion view renders measurements, never pending servo targets.
(() => {
  // Hanging pose and unwrapped extrema measured in the same manual sweep.
  // Model angles at rest are visual estimates from the two aligned yokes.
  const axes=[
    {label:'J1 Shoulder pitch',bus:'CAN 1',id:1,model:'GIM6010-8',rev:131072,base:180,rest:1136,lo:-73731,hi:136506},
    {label:'J2 Shoulder roll',bus:'STS 1',id:1,model:'STS3095',rev:4096,base:180,rest:2190,lo:1976,hi:4200},
    {label:'J3 Arm twist',bus:'STS 3',id:3,model:'STS3250',rev:4096,base:90,rest:3921,lo:1306,hi:4499},
    {label:'J4 Elbow',bus:'STS 2',id:2,model:'STS3095',rev:4096,base:0,rest:3101,lo:2653,hi:3355}
  ];
  const wrap=n=>((n%4096)+4096)%4096;
  const round=n=>Math.round(n*10)/10;
  function defaults(){
    return axes.map(({lo,hi,rest,rev})=>({rest,sign:1,min:round((lo-rest)*360/rev),max:round((hi-rest)*360/rev)}));
  }
  function valid(map){
    return Array.isArray(map)&&map.length===4&&map.every(m=>m&&Number.isSafeInteger(m.rest)&&
      [1,-1].includes(m.sign)&&Number.isFinite(m.min)&&Number.isFinite(m.max)&&m.min<m.max);
  }
  const angle=(m,i,ticks)=>m.sign*(ticks-m.rest)*360/axes[i].rev;
  function encoder(m,i,degrees){
    const ticks=m.rest+Math.round(degrees*axes[i].rev/360*m.sign);
    return i?wrap(ticks):ticks;
  }
  function read(arm){
    return axes.map(({id,model},i)=>{
      const bus=i?arm?.sts:arm?.can;
      if(arm?.demo!==false||!bus?.connected||bus.stale)return null;
      const u=bus.units.find(u=>u.id===id&&u.model===model);
      if(!u||u.issue)return null;
      if(i){
        if(!Number.isInteger(u.position)||u.position<0||u.position>=4096)return null;
        // Bring temporary servo coordinates back into the original sweep.
        // The worker publishes the verified offset and continuous position.
        const range=arm.recorded?.[id];
        if(range&&u.offset!==0){
          if(!Number.isInteger(range.position)||range.offset!==u.offset||
             wrap(range.position-u.offset)!==u.position)return null;
          return wrap(range.position);
        }
        return u.position;
      }
      return bus.reading_counts&&Number.isSafeInteger(u.shadow_count)&&Number.isInteger(u.count_in_cpr)
        &&u.count_in_cpr>=0&&u.count_in_cpr<16384?u.shadow_count:null;
    });
  }
  // A servo's position rolls through 4095 -> 0. Keep counting through it.
  // On opening the viewer, choose the turn closest to the recorded interval.
  function unwrap(m,i,raw,previous){
    if(!i||raw===null)return raw;
    const center=m.rest+(m.min+m.max)/2*axes[i].rev/360*m.sign;
    const last=previous??center;
    const next=raw+Math.round((last-raw)/4096)*4096;
    return previous!=null&&Math.abs(next-last)===2048?null:next;
  }
  function applySweep(map,samples){
    const updated=[];
    map.forEach((m,i)=>{
      let min=Infinity,max=-Infinity;
      for(const s of samples){
        const a=s.deg[i];
        if(a!==null){min=Math.min(min,a);max=Math.max(max,a);}
      }
      if(max-min>=1){
        m.min=Math.floor(min*10)/10;
        m.max=Math.ceil(max*10)/10;
        updated.push('J'+(i+1));
      }
    });
    return updated;
  }
  if(typeof module!=='undefined'&&module.exports){
    module.exports={axes,defaults,valid,read,unwrap,angle,encoder,applySweep};
    return;
  }
  const physicalMap=defaults();
  const physical=()=>!!current?.gem?.arm?.recorded&&$('motors').dataset.drive!=='';
  const panel=$('encoder-panel'),capture=$('encoder-capture'),summary=$('encoder-summary');
  let map=defaults(),key,stamp=null,received=-Infinity,preview=null,renderer,recording=false;
  let scrollPending=false;
  let samples=[],ticks=axes.map(()=>null),raw=ticks.slice(),phase=null,anchored=true,visible=false;
  const degrees=()=>ticks.map((t,i)=>t===null?null:angle(map[i],i,t));
  const show=(el,value)=>{if(el.textContent!==value)el.textContent=value;};
  const label=(parent,caption,input)=>{
    const l=document.createElement('label');l.append(caption,input);parent.append(l);
  };
  function save(message){
    summary.textContent=message;
    try{localStorage.setItem(key,JSON.stringify({map,phase}));}
    catch{summary.textContent+=' Changes last until this tab closes.';}
  }
  function restore(){
    let saved;
    try{saved=JSON.parse(localStorage.getItem(key));}catch{}
    const use=valid(saved?.map)&&Number.isInteger(saved.phase);
    map=use?saved.map:defaults();
    phase=use?saved.phase:11344; // (multi-turn − single-turn) mod 16384 on this power cycle
    summary.textContent=use?'Saved ranges loaded.':'Starting ranges from the recorded sweep.';
    sync();
  }
  function sync(){
    rows.forEach(({min,max,flip,slider},i)=>{
      const m=map[i];
      slider.min=min.value=m.min;slider.max=max.value=m.max;flip.checked=m.sign<0;
    });
  }
  function select(i,value){
    if(recording||physical())return;
    if(!preview)preview=degrees().map(v=>v??0);
    preview[i]=Math.max(map[i].min,Math.min(map[i].max,value));
    render();
  }
  const rows=axes.map((axis,i)=>{
    const root=document.createElement('div');
    root.className='encoder-row';
    const name=document.createElement('strong'),bus=document.createElement('small'),value=document.createElement('output');
    name.textContent=axis.label;bus.textContent=axis.bus;name.append(bus);
    const slider=document.createElement('input');
    Object.assign(slider,{type:'range',step:'any',ariaLabel:axis.label+' preview'});
    slider.oninput=()=>select(i,+slider.value);
    const tuning=document.createElement('div');
    tuning.className='encoder-tune';
    root.append(name,value,slider,tuning);
    const field=caption=>{
      const input=document.createElement('input');
      Object.assign(input,{type:'number',step:'0.1',ariaLabel:axis.label+' '+caption+' degrees'});
      label(tuning,caption,input);
      input.onchange=()=>{
        const a=min.valueAsNumber,b=max.valueAsNumber;
        if(!Number.isFinite(a)||!Number.isFinite(b)||min.validity.stepMismatch||max.validity.stepMismatch||a>=b){
          summary.textContent='Enter a minimum below the maximum in 0.1° steps.';sync();return;
        }
        Object.assign(map[i],{min:a,max:b});
        if(preview)select(i,preview[i]);
        sync();save('Preview range saved.');render();
      };
      return input;
    };
    const min=field('Min °'),max=field('Max °'),flip=document.createElement('input');
    flip.type='checkbox';flip.ariaLabel=axis.label+' reverse';label(tuning,'Reverse',flip);
    flip.onchange=()=>{
      const m=map[i];
      [m.min,m.max,m.sign]=[-m.max,-m.min,-m.sign];
      if(preview)preview[i]*=-1;
      sync();save('Preview direction saved.');render();
    };
    $('encoder-rows').append(root);
    return {root,value,slider,min,max,flip};
  });
  function draw(q){
    if(!visible||typeof armModel==='undefined'||!armModel||!current?.arm?.geometry||renderer===false)return;
    if(!renderer){
      try{
        renderer=new ArmView($('encoder-view'),{physical:true});
        renderer.installModel(armModel);
        renderer.onEdit=e=>{
          if(physical()||recording||e.kind!=='joint')return false;
          if(e.phase==='move')select(e.index,e.positions[e.index]*180/Math.PI-axes[e.index].base);
          return true;
        };
      }catch{
        renderer=false;$('encoder-view').parentElement.textContent='3D view unavailable. Encoder readings are shown below.';
        return;
      }
    }
    const radians=q.map((v,i)=>(axes[i].base+round(v??0))*Math.PI/180);
    renderer.setState([...radians,0,0,0,.04],current.arm.geometry,null,{});
  }
  new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;if(visible)render();}).observe($('encoder-view').parentElement);
  function render(){
    const live=physical(),arm=current?.gem?.arm;
    if(live){
      if(recording)finish();
      preview=null;
    }
    const q=live?raw.map((t,i)=>{
      if(t===null)return null;
      if(!i)return signature(arm)===11344?angle(physicalMap[i],i,t):null;
      const m=physicalMap[i];
      return angle(m,i,unwrap(m,i,t,null));
    }):preview||degrees();
    const missing=q.flatMap((v,i)=>v===null?['J'+(i+1)]:[]);
    show($('encoder-mode'),preview?'Preview':recording?'Recording':!missing.length?'Live encoders':missing.length===4?'Waiting':'Partial pose');
    show($('encoder-status'),preview?'No motor output':live&&missing.length?'Waiting for '+missing.join(', '):!live&&!anchored?'Set rest after power change':
      missing.length?missing.join(', ')+' at rest in view':recording?samples.length+' samples':'4 joints');
    const help=$('encoder-help');
    help.hidden=!!preview||!missing.length;
    if(!help.hidden)show(help,!live&&!anchored?'The J1 count reference changed. Use Set rest here with the arm hanging.':
      !arm?.sts.connected||!arm?.can.connected?'Open the motor controls below and connect the missing bus.':
      !arm.can.reading_counts?'J1 needs direct counts. Open the motor controls below and choose Read J1 counts.':
      live?'Waiting for all four encoders.':'Waiting for fresh encoder data. Missing joints are shown in their resting pose.');
    for(const [i,row] of rows.entries()){
      const v=q[i],count=preview?encoder(map[i],i,v):raw[i];
      show(row.value,(v==null?'—':round(v).toFixed(1)+'°')+'  ·  '+(count==null?'—':count)+' ticks');
      row.root.classList.toggle('outside',v!=null&&(v<map[i].min-.05||v>map[i].max+.05));
      row.slider.value=v??0;
      row.min.disabled=row.max.disabled=row.flip.disabled=row.slider.disabled=recording;
    }
    $('encoder-zero').disabled=!!preview||recording||raw.some(v=>v===null);
    $('encoder-reset').disabled=$('encoder-rest').disabled=recording;
    $('encoder-live').disabled=!preview;
    $('encoder-export').disabled=recording||!samples.length;
    capture.disabled=!recording&&(!!preview||!ticks.some(Number.isFinite));
    show(capture,recording?'Finish capture':'Capture ranges');
    // Never draw missing joints as zeros on the live control surface.
    $('encoder-view').style.visibility=live&&missing.length?'hidden':'';
    if(!live||!missing.length)draw(q);
  }
  function finish(reason=''){
    if(!recording)return;
    recording=false;
    const changed=applySweep(map,samples);
    sync();save(reason+samples.length+' samples. '+(changed.length?'Updated '+changed.join(', ')+'.':'No change over 1°.'));
  }
  capture.onclick=()=>{
    if(recording)finish();
    else{
      samples=[];recording=true;
      addSample(current.gem.arm);
      summary.textContent='Move the joints you want to update, then finish capture.';
    }
    render();
  };
  function addSample(arm){
    samples.push({ms:stamp,raw:raw.slice(),single:raw[0]===null?null:arm.can.units[0].count_in_cpr,deg:degrees()});
  }
  $('encoder-export').onclick=()=>{
    const lines=['feedback_ms,j1_shadow,sts1,sts3,sts2,j1_single,j1_deg,j2_deg,j3_deg,j4_deg'];
    for(const s of samples)lines.push([s.ms,...s.raw,s.single,...s.deg].join(','));
    const url=URL.createObjectURL(new Blob([lines.join('\n')+'\n'],{type:'text/csv'}));
    const a=document.createElement('a');a.href=url;a.download='dora-encoders-'+samples[0].ms+'.csv';a.click();
    setTimeout(()=>URL.revokeObjectURL(url),10000);
  };
  $('encoder-rest').onclick=()=>{preview=[0,0,0,0];render();};
  $('encoder-live').onclick=()=>{preview=null;render();};
  function rebase(){
    ticks=raw.map((v,i)=>!i&&!anchored?null:unwrap(map[i],i,v,null));
    preview=null;sync();render();
  }
  $('encoder-zero').onclick=()=>{
    phase=signature(current.gem.arm);anchored=true;
    map.forEach((m,i)=>{
      const delta=angle(m,i,ticks[i]??raw[i]);
      if(i||ticks[i]!==null){m.min=round(m.min-delta);m.max=round(m.max-delta);}
      m.rest=raw[i];
    });
    rebase();save('Current pose is now 0° on all four joints.');
  };
  $('encoder-reset').onclick=()=>{
    map=defaults();phase=11344;anchored=raw[0]===null||signature(current.gem.arm)===phase;
    rebase();save('Restored the recorded sweep.');
  };
  function signature(arm){
    const u=arm.can.units[0];
    if(!u)return null;
    return ((u.shadow_count-u.count_in_cpr)%16384+16384)%16384;
  }
  function gap(){
    finish('Feedback gap. ');
    ticks.fill(null);raw.fill(null);received=-Infinity;
  }
  function update(){
    const arm=current?.gem?.arm;
    panel.hidden=$('encoder-link').hidden=arm?.demo!==false;
    if(panel.hidden){if(Number.isFinite(received))gap();return;}
    const scope='dora.encoders.v1.'+(datagramConfig?.device_id||'local')+'.'+boot;
    if(key!==scope){
      gap();key=scope;stamp=null;preview=null;anchored=true;samples=[];restore();
      scrollPending=location.hash==='#motors';
    }
    if(scrollPending&&!$('motors').hidden){
      scrollPending=false;
      requestAnimationFrame(()=>$('motors').scrollIntoView({block:'start'}));
    }
    const now=performance.now();
    const live=simulationLive();
    if(Number.isFinite(received)&&(!live||now-received>750))gap();
    if(live&&Number.isFinite(arm.feedback_ms)&&(stamp===null||arm.feedback_ms>stamp)){
      if(stamp!==null&&arm.feedback_ms-stamp>750)gap();
      stamp=arm.feedback_ms;received=now;raw=read(arm);
      if(raw[0]!==null)anchored=signature(arm)===phase;
      const next=raw.map((v,i)=>!i&&!anchored?null:unwrap(map[i],i,v,ticks[i]));
      if(next.some((v,i)=>v===null&&ticks[i]!==null))finish('Encoder interrupted. ');
      ticks=next;
      if(recording)addSample(arm);
    }
    render();
  }
  setInterval(update,50);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)gap();});
})();
