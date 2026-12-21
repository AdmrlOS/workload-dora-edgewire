'use strict';
// Only a freshly submitted simulator instruction may start a task automatically.
// Shared telemetry supplies history and progress, never a command to execute.
(() => {
  const text=$('order-text'), plan=$('plan-order'), run=$('run-order'), challenge=$('challenge');
  const pause=$('pause-order'),resume=$('resume-order'),stop=$('stop-order');
  const modes=$('scene-switch'),notice=$('packing-message'),link=$('disconnect-viewer');
  const force=$('force-llm'),chat=$('order-chat'),shuffle=$('shuffle-blocks');
  const preview=$('preview-first'),voiceBtn=$('voice-btn'),voiceSpeak=$('voice-speak');
  const colors=['red','blue','yellow','green'];
  const examples=[text.value,'Put one yellow and two green blocks in the tray.',
    'Pack one of each colour.', 'Pack a blue block, then a red block, then a yellow block.'];
  let pending='',detached=false,stopping=false,pausing=false,previousScene='',lastRun='';
  let proposal=null,lastSlots='',lastStock='',lastChat='',recording=null,voiceBusy=false;
  const set=(id,value)=>{if($(id).textContent!==value)$(id).textContent=value;};
  function report(message=''){
    set('packing-message',message);
    notice.hidden=!message;
    if(!blockScene&&message){$('gem-notice').hidden=false;$('gem-notice').textContent=message;}
  }
  function swatch(color,copy,mode){
    const span=document.createElement('span'),dot=document.createElement('i');
    span.className='cube-label '+mode;
    if(colors.includes(color))dot.className=color;
    span.append(dot,copy);
    return span;
  }
  function display(blocks,goal){
    const slots=blocks.slots.map((_,i)=>blocks.items.find(b=>b.slot===i)?.color||null);
    const stock=colors.map(c=>blocks.items.filter(b=>b.color===c&&b.slot===null&&!b.held).length);
    const key=JSON.stringify([slots,goal]);
    if(key!==lastSlots){
      lastSlots=key;
      $('packing-slots').replaceChildren(...slots.map((actual,i)=>{
        const target=goal?goal[i]:actual,change=target!==actual;
        const label=target||(change?'Clear':'Empty');
        const chip=swatch(target,(i+1)+' '+label,change?'requested':target?'filled':'empty');
        chip.title='Slot '+(i+1)+' · '+(actual||'empty')+(change?' → '+(target||'empty'):'');
        return chip;
      }));
    }
    if(String(stock)!==lastStock){
      lastStock=String(stock);
      $('order-stock').replaceChildren('Stock',...colors.map((c,i)=>{
        const item=swatch(c,String(stock[i]),''),name=document.createElement('span');
        name.textContent=c;
        item.title=stock[i]+' '+c;
        item.setAttribute('aria-label',item.title);
        item.append(name);
        return item;
      }));
    }
    return slots.filter(Boolean).length;
  }
  function source(value){
    return [value?.source,Number.isFinite(value?.ms)?Math.round(value.ms)+' ms':''].filter(Boolean).join(' · ');
  }
  function history(list){
    const key=JSON.stringify(list);
    if(key===lastChat)return;
    lastChat=key;
    $('chat-open').disabled=!list.length;
    set('chat-count',list.length?String(list.length):'');
    const log=$('chat-log');
    log.replaceChildren();
    for(const entry of list){
      const user=document.createElement('p'),reply=document.createElement('p'),meta=document.createElement('small');
      user.className='chat-user';reply.className='chat-reply';
      user.textContent=entry.user;reply.textContent=entry.reply;
      meta.textContent=[source(entry),entry.status].filter(Boolean).join(' · ');
      log.append(user,reply,meta);
    }
    if(chat.open)log.scrollTop=log.scrollHeight;
  }
  const measured=n=>Number.isFinite(n)&&n>=0;
  const displayValue=(n,unit='',digits=0)=>measured(n)?n.toFixed(digits)+unit:'—';
  const milliseconds=n=>measured(n)&&n>=1000?displayValue(n/1000,' s',2):
    displayValue(n,' ms',n>0&&n<100?1:0);
  const speed=n=>measured(n)&&n>0?displayValue(n,' tok/s',1):'—';
  const scaled=(n,divisor,unit)=>measured(n)?displayValue(n/divisor,unit,2):'—';
  function performanceStats(s,live){
    // A rule can answer without a model call. Keep the latest model sample
    // separate from the latest plan, including across viewer reconnects.
    const a=s?.assistant,last=a?.last_llm,plan=a?.history?.at(-1);
    const vision=s?.order?.vision,resources=live?s?.resources:null;
    const feedback=live&&current?.topics?.['arm/feedback'];
    set('stat-decode',speed(last?.decode_tps));
    set('stat-prefill',speed(last?.prompt_tps));
    set('stat-llm-time',milliseconds(last?.ms));
    set('stat-vision',milliseconds(vision?.ms));
    set('stat-gpu',displayValue(live?s?.load:null,'%',1));
    set('stat-feedback',displayValue(feedback?.fresh?feedback.hz:null,' Hz',1));
    set('stat-in',displayValue(last?.prompt_tokens));
    set('stat-cache',displayValue(last?.cached_tokens));
    set('stat-out',displayValue(last?.generated_tokens));
    set('stat-prompt-ms',milliseconds(last?.prompt_ms));
    set('stat-decode-ms',milliseconds(last?.decode_ms));
    set('stat-source',plan?.source||'—');
    set('stat-plan-ms',milliseconds(plan?.ms));
    set('stat-calls',displayValue(a?.llm_calls));
    set('stat-processor',vision?.device||'—');
    set('stat-moves',displayValue(s?.order?.completed));
    const v=s?.voice;
    set('stat-stt',v?.last_stt_ms!=null?milliseconds(v.last_stt_ms)+(v.stt_runtime?' · '+v.stt_runtime:''):v?.stt_available?v.stt_runtime:'—');
    set('stat-tts',v?.last_tts_ms!=null?milliseconds(v.last_tts_ms):v?.tts_available?'Ready':'—');
    set('stat-runtime',live?a?.runtime||'—':'Disconnected');
    set('stat-cpu',scaled(resources?.cpu_pct,100,' cores'));
    set('stat-memory',scaled(resources?.memory_mib,1024,' GiB'));
    set('stat-limit',scaled(resources?.limit_mib,1024,' GiB'));
    const t=live?current?.uptime_s:null;
    set('stat-uptime',!measured(t)?'—':t<60?Math.floor(t)+' s':t<3600?
      Math.floor(t/60)+' min '+Math.floor(t%60)+' s':Math.floor(t/3600)+' h '+Math.floor(t/60%60)+' min');
    set('stat-hint',!live?'Waiting for live feedback. Previous measurements are shown for reference.':
      !measured(a?.llm_calls)?'This simulator version does not report token timings.':
      !last?(a.available?'Select Always use LLM and submit an instruction to measure Qwen.':'Waiting for the local model.'):
      !measured(last.decode_tps)?'The last Qwen call had too few timed tokens to measure output speed.':
      'Rates reflect the last Qwen call. Prompt speed excludes cached tokens. Local rules skip the model.');
  }
  function invalidate(){
    proposal=null;report();
  }
  function update(){
    const s=current?.gem,live=simulationLive()&&!detached,blocks=blockScene,active=!!s?.active;
    const a=s?.assistant,order=s?.order,packing=active&&s.kind==='pack';
    const planning=pending==='plan'||!!a?.planning;
    const idle=live&&!active&&!pending&&!planning&&!demo&&!held&&!s?.busy&&!ballReset&&!latestFeedback?.stop_latched;
    const scene=JSON.stringify([boot,blocks?.revision]);
    if(scene!==previousScene){
      previousScene=scene;
      proposal=null;lastRun='';report();
      if(chat.open)chat.close();
    }
    modes.hidden=!s?.fulfilment;
    set('scene-switch',blocks?'Ball demo':'Fulfilment');
    modes.disabled=!idle||!owned;
    $('claim-control').hidden=!s?.fulfilment||!idle||owned||!operatorBusy;
    $('packing').hidden=$('tray-view').hidden=shuffle.hidden=link.hidden=!blocks;
    $('order-trace').hidden=!blocks||!order?.log?.length;
    document.body.classList.toggle('packing',!!blocks);
    if(!blocks){
      set('tray-view','Tray view');$('tray-view').setAttribute('aria-pressed','false');
      if(s?.fulfilment){set('model-name','GEM arm simulator');set('model-info','7 joints · PincOpen gripper');}
      return;
    }
    set('model-name','GEM fulfilment');set('model-info','Simulated arm · 315 mm post');
    history(a?.history||[]);
    performanceStats(s,live);
    if(proposal?.id&&proposal.operator!==session)proposal=null;
    if(packing&&s.run_id!==lastRun){
      lastRun=s.run_id;proposal=null;report();text.value='';
    }
    if(!packing)stopping=pausing=false;
    const proposed=!active&&!!proposal?.id&&Array.isArray(proposal.goal);
    const paused=!active&&!!a?.can_resume;
    const ready=idle&&owned&&!blocks.items.some(b=>b.held);
    const goal=proposed?proposal.goal:packing||paused?order?.goal:null;
    const filled=display(blocks,goal);
    const progress=order?.completed??order?.packed??0,total=order?.total??order?.items?.length;
    const hasText=!!text.value.trim();
    const canPlan=ready&&!!a;
    text.disabled=detached||!!pending||planning;
    text.placeholder=packing?'Pause to give a different instruction':'Describe a task or ask about the tray';
    plan.hidden=!a;plan.disabled=!canPlan||!hasText;
    $('preview-option').hidden=!a;
    preview.disabled=!!pending||planning||packing;
    set('plan-order',pending==='execute'?'Starting…':planning?'Planning…':preview.checked?'Plan →':'Run →');
    $('llm-option').hidden=!a;
    force.disabled=!a?.available||!canPlan;
    if(!a?.available)force.checked=false;
    const v=s?.voice,hasMic=typeof navigator!=='undefined'&&!!navigator.mediaDevices?.getUserMedia;
    voiceBtn.hidden=!a||!v?.stt_available||!hasMic;
    voiceBtn.disabled=voiceBusy||(!recording&&!canPlan);
    voiceBtn.setAttribute('aria-pressed',String(!!recording));
    set('voice-btn',voiceBusy?'…':recording?'Stop':'Mic');
    $('voice-speak-option').hidden=!a||!v?.tts_available;
    voiceSpeak.disabled=!live||!v?.tts_available;
    if(!v?.tts_available)voiceSpeak.checked=false;
    $('sample-order').disabled=!ready;
    $('ask-plan').hidden=!datagramConfig;
    $('ask-plan').disabled=!ready||!hasText;
    for(const id of ['empty-tray','undo-order','observe-tray']){
      $(id).hidden=!a;
      $(id).disabled=!canPlan||(id==='undo-order'&&!a?.can_undo)||(id==='empty-tray'&&!filled);
    }
    $('recovery-option').hidden=packing;
    challenge.disabled=!ready;
    run.hidden=packing||!!a&&!proposed;
    run.disabled=!ready||(a?!proposed:!hasText);
    set('run-order',pending==='execute'?'Starting…':a?'Execute plan →':'Run order →');
    resume.hidden=!paused||proposed;
    resume.disabled=!ready;
    pause.hidden=!packing||!a;
    pause.disabled=!live||pausing||stopping||!!pending;
    set('pause-order',pausing?'Pausing…':'Pause');
    stop.hidden=!packing;
    stop.disabled=detached||stopping;
    set('stop-order',stopping?'Stopping…':'Stop');
    $('live-challenges').hidden=!packing;
    const queued=order?.queued&&order.queued!=='none';
    $('inject-miss').disabled=$('inject-nudge').disabled=!live||!!pending||pausing||stopping||!!queued;
    shuffle.disabled=!idle||!owned;
    set('disconnect-viewer',detached?'Reconnect':'Disconnect viewer');
    link.disabled=!detached&&(!live||!!pending);
    const vision=order?.vision;
    set('order-stage',detached?'Viewer disconnected':!live?'Waiting for simulation':
      !owned&&operatorBusy&&!active?'Another viewer has control':proposed?'Proposed tray':
      packing?s.stage:paused?'Paused':order?s.stage:'Live tray');
    set('order-count',proposed?goal.filter(Boolean).length+' / 4 planned':
      order&&total!=null?progress+' / '+total+' moves':filled+' / 4 filled');
    set('order-metrics',detached?'Tasks continue on the device':
      proposed?'Review the tray before executing.':order?[vision?vision.device+' · '+vision.ms+' ms':'Local',
        order.scans+' scans',order.retries+(order.retries===1?' retry':' retries'),s.seconds?s.seconds+' s':''].filter(Boolean).join(' · '):
      'On device · Two virtual cameras');
    set('order-history',order?.log?.join('   →   ')||'');
    const model=a?.available?'Local · '+a.model:
      a?.runtime&&a.runtime!=='rules only'?'Local rules · Qwen '+a.runtime:'Local rules';
    set('assistant-source',planning?'Planning locally…':proposal?source(proposal):
      packing?'Vision + inverse kinematics':model);
    set('plan-title',detached?'Reconnect to see the latest progress.':planning?'':packing?
      (pausing?'Pausing after the current move.':queued?'Recovery test queued.':order.title||'Running on the device.'):
      proposal?proposal.title:paused?'Continue or enter a different task.':
      blocks.items.some(b=>b.held)?'Release the block or shuffle to restart.':
      !a?'This device supports direct packing orders.':
      preview.checked?'Review the tray before executing.':'Press Enter to run in the simulator.');
    $('plan-title').hidden=!notice.hidden;
    if(detached)set('connection','Viewer disconnected');
  }
  const request=data=>window.gemPost({...data,boot,session,revision:blockScene?.revision??null});
  async function submit(data){
    if(pending||detached||!simulationLive())return;
    const scene=previousScene,operator=session,startedAtBoot=boot,revision=blockScene?.revision;
    const recovery=challenge.value,review=preview.checked;
    pending=data.op;report();update();
    try{
      const result=await request(data);
      if(previousScene!==scene)return;
      if(data.op==='plan'){
        const shouldSpeak=voiceSpeak.checked&&result.title&&current?.gem?.voice?.tts_available;
        if(!result.id){
          proposal=result;
          if(shouldSpeak)speakReply(result.title);
          return;
        }
        // The device checks the one-use ID, operator, scene, stock and reach.
        // Fail closed on a changed connection or an unexpected model response.
        if(!['goal','undo','restore','resume'].includes(result.action)||
           !Array.isArray(result.goal)||result.goal.length!==4||
           !result.goal.every(c=>c===null||colors.includes(c))||
           typeof result.id!=='string')throw Error('Unexpected plan. Try again with Preview first.');
        if(detached||!simulationLive()||!owned||!session||session!==operator||boot!==startedAtBoot||
           blockScene?.revision!==revision||current.arm.simulated!==true||current.gem.active||
           current.gem.busy||latestFeedback?.stop_latched||demo||held||ballReset||
           preview.checked!==review||text.value.trim()!==data.instruction)
          throw Error('The simulator or request changed. Submit again to run.');
        if(review){
          proposal={...result,operator};
          if(shouldSpeak)speakReply(result.title);
          return;
        }
        pending='execute';update();
        await request({op:'execute',id:result.id,challenge:recovery});
        if(previousScene!==scene)return;
        if(shouldSpeak)speakReply(result.title);
      }
      if(data.op==='pause'){
        pausing=true;
      }else if(['pack','execute','resume'].includes(pending)){
        proposal=null;challenge.value='none';
      }
    }catch(e){
      if(previousScene===scene){if(data.op==='plan'||data.op==='execute')invalidate();report(e.message);}
    }finally{pending='';update();}
  }
  function sendInstruction(instruction){
    if(plan.disabled&&!instruction)return;
    if(instruction){text.value=instruction;invalidate();}
    submit({op:'plan',instruction:text.value.trim(),...(force.checked?{force_llm:true}:{})});
  }
  text.addEventListener('input',()=>{invalidate();update();});
  force.onchange=preview.onchange=()=>{invalidate();update();};
  $('packing-form').onsubmit=e=>{
    e.preventDefault();
    if(plan.hidden){if(!run.disabled&&!run.hidden)run.click();}
    else sendInstruction();
  };
  run.onclick=()=>{
    if(run.disabled||run.hidden)return;
    if(!current.gem.assistant)return submit({op:'pack',instruction:text.value,challenge:challenge.value});
    if(proposal?.id)submit({op:'execute',id:proposal.id,challenge:challenge.value});
  };
  pause.onclick=()=>submit({op:'pause',id:current.gem.run_id});
  resume.onclick=()=>submit({op:'resume',challenge:challenge.value});
  $('inject-miss').onclick=()=>submit({op:'fault',id:current.gem.run_id,challenge:'miss'});
  $('inject-nudge').onclick=()=>submit({op:'fault',id:current.gem.run_id,challenge:'nudge'});
  shuffle.onclick=()=>submit({op:'scene',action:'shuffle'});
  modes.onclick=()=>submit({op:'scene',action:blockScene?'ball':'shuffle'});
  $('claim-control').onclick=()=>{
    claimInFlight=send({type:'claim',take_idle:true});lastClaimAt=performance.now();
  };
  stop.onclick=()=>{
    const id=current.gem.run_id;
    stopping=true;update();
    const abort=()=>send({type:'gem_stop',run_id:id});
    abort();setTimeout(abort,60);setTimeout(abort,150);
    request({op:'stop',id}).catch(()=>{}).finally(()=>{stopping=false;update();});
  };
  $('empty-tray').onclick=()=>sendInstruction('Empty the tray.');
  $('undo-order').onclick=()=>sendInstruction('Undo the last change.');
  $('observe-tray').onclick=()=>sendInstruction('What do you see on the bench?');
  $('sample-order').onclick=()=>{
    const stock=blockScene.items.filter(b=>b.slot===null&&!b.held);
    if(stock.length===8)text.value=examples[(examples.indexOf(text.value)+1)%examples.length];
    else if(stock.length>4)text.value='Pack one '+stock[0].color+' block.';
    else if(current.gem.assistant)text.value='Empty the tray.';
    else return report('Tray full. Shuffle blocks for a new order.');
    invalidate();update();text.focus();
  };
  $('ask-plan').onclick=async()=>{
    if(pending)return;
    invalidate();pending='gemini';report('Asking Gemini for a text-only suggestion…');update();
    try{
      const result=await window.gemPost({instruction:text.value,mode:'fulfilment'},'/api/plan');
      if(result.skill!=='pack'||!result.items?.length||result.items.some(c=>!colors.includes(c)))
        throw Error('Gemini declined. Try a more specific request.');
      text.value='Pack '+result.items.map(c=>'one '+c).join(' and ')+'.';
      report(result.model+' suggested this request. '+(preview.checked?'Select Plan to review.':'Press Run to start.'));
    }catch(e){report(e.message);}
    finally{pending='';update();}
  };
  function encodeWav16k(chunks,inRate){
    const total=chunks.reduce((n,c)=>n+c.length,0),ratio=inRate/16000;
    const outLen=Math.min(Math.floor(total/ratio),16000*14);
    const merged=new Float32Array(total);
    let pos=0;for(const c of chunks){merged.set(c,pos);pos+=c.length;}
    const buf=new ArrayBuffer(44+outLen*2),dv=new DataView(buf);
    const str=(o,s)=>{for(let i=0;i<s.length;i++)dv.setUint8(o+i,s.charCodeAt(i));};
    str(0,'RIFF');dv.setUint32(4,36+outLen*2,true);str(8,'WAVE');str(12,'fmt ');
    dv.setUint32(16,16,true);dv.setUint16(20,1,true);dv.setUint16(22,1,true);
    dv.setUint32(24,16000,true);dv.setUint32(28,32000,true);dv.setUint16(32,2,true);dv.setUint16(34,16,true);
    str(36,'data');dv.setUint32(40,outLen*2,true);
    for(let i=0;i<outLen;i++){
      const s=Math.max(-1,Math.min(1,merged[Math.min(Math.floor(i*ratio),total-1)]));
      dv.setInt16(44+i*2,s<0?s*0x8000:s*0x7fff,true);
    }
    const bytes=new Uint8Array(buf);let bin='';
    for(let i=0;i<bytes.length;i+=8192)bin+=String.fromCharCode(...bytes.subarray(i,i+8192));
    return btoa(bin);
  }
  async function speakReply(replyText){
    try{
      const res=await request({op:'speak',text:replyText});
      if(!res?.wav||typeof Audio==='undefined')return;
      const bin=atob(res.wav),bytes=new Uint8Array(bin.length);
      for(let i=0;i<bin.length;i++)bytes[i]=bin.charCodeAt(i);
      const url=URL.createObjectURL(new Blob([bytes],{type:'audio/wav'}));
      const audio=new Audio(url);
      audio.onended=audio.onerror=()=>URL.revokeObjectURL(url);
      audio.play().catch(()=>URL.revokeObjectURL(url));
    }catch{}
  }
  async function stopVoice(){
    if(!recording)return;
    const r=recording;recording=null;voiceBusy=true;report('Transcribing locally…');update();
    try{
      r.proc.disconnect();r.src.disconnect();r.stream.getTracks().forEach(t=>t.stop());
      await r.ctx.close();
      if(!r.chunks.length)throw Error('No audio recorded.');
      const wav=encodeWav16k(r.chunks,r.rate);
      const res=await request({op:'transcribe',wav});
      if(res?.text){
        text.value=res.text;invalidate();
        report('Heard ('+Math.round(res.ms)+' ms · '+res.runtime+'): '+res.text);
        sendInstruction(res.text);
      }
    }catch(e){report(e.message);}
    finally{voiceBusy=false;update();}
  }
  voiceBtn.onclick=async()=>{
    if(voiceBusy)return;
    if(recording)return stopVoice();
    try{
      const stream=await navigator.mediaDevices.getUserMedia({audio:true});
      const Ctx=window.AudioContext||window.webkitAudioContext,ctx=new Ctx();
      const src=ctx.createMediaStreamSource(stream),proc=ctx.createScriptProcessor(4096,1,1);
      const chunks=[];
      proc.onaudioprocess=e=>{
        if(chunks.length*4096/ctx.sampleRate<14)chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
        else stopVoice();
      };
      src.connect(proc);proc.connect(ctx.destination);
      recording={stream,ctx,src,proc,chunks,rate:ctx.sampleRate};
      report('Listening… press Stop when done.');update();
    }catch(e){report('Microphone unavailable: '+(e.message||'permission denied'));}
  };
  $('chat-open').onclick=()=>{chat.showModal();$('chat-log').scrollTop=$('chat-log').scrollHeight;};
  $('chat-close').onclick=()=>chat.close();
  link.onclick=()=>{
    if(detached)return location.reload();
    detached=true;stopConnection();update();
  };
  $('tray-view').onclick=()=>{
    if(!view)return;
    const close=!view.trayView;
    view.framePackingTray(close);
    set('tray-view',close?'Full arm':'Tray view');
    $('tray-view').setAttribute('aria-pressed',String(close));
    view.draw();
  };
  setInterval(update,150);
  update();
})();
