'use strict';
// The reliable channel carries paired images. Servo feedback and stop use the live channel.
(() => {
  const run=$('gem-run'), notice=$('gem-notice'), results=$('gem-results');
  const name={act:'ACT',xvla:'X-VLA'}, revision={act:'286b039',xvla:'6129cf5'};
  let pending=false, stopping=false, previousBoot=null;
  const cameras=['head','wrist'], offscreen={};
  const manual=()=>window.teleop?.live===true;
  const existing=key=>key==='head'?benchView:pov;
  function canSample(){
    const tasks=window.teleop?.available&&window.teleop.live===false;
    // Only the built-in USB feeds have a scene canvas. A forwarded MJPEG
    // URL still opts out of simulated inference on that camera.
    return !manual()&&modelReady&&cameras.every(key=>feeds[key].virtual?
      existing(key)?.groups:tasks&&armModel&&feeds[key].scene);
  }
  function simulatedView(key){
    // A hidden wrist renderer may already exist beneath the USB feed.
    if(existing(key)?.groups)return existing(key);
    if(!offscreen[key]){
      const renderer=new ArmView(document.createElement('canvas'),key==='head'?{head:true}:{pov:true});
      renderer.installModel(armModel);
      offscreen[key]=renderer;
    }
    return offscreen[key];
  }
  const verified=()=>routeFrame?.mode==='webtransport-edgewire' && routeFrame.authenticated &&
    routeFrame.forward_running && performance.now()-routeAt<1500 && datagramConfig?.auth_mode==='local';
  function report(message){
    notice.hidden=!message;
    notice.textContent=message;
  }
  async function post(data,url='/api/gem'){
    const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(data),cache:'no-store',redirect:'error',signal:AbortSignal.timeout(65000)});
    if(!response.headers.get('Content-Type')?.includes('application/json'))throw Error('Start the updated dashboard with make run.');
    const value=await response.json();
    if(!response.ok||value.error)throw Error(value.error||'Device request failed.');
    return value;
  }
  window.gemPost=post;
  function sample(){
    if(!simulationLive()||!canSample())throw Error('Two live virtual cameras are required.');
    const f=latestFeedback,pair={tick:f.tick,positions:f.positions.slice()};
    for(const key of cameras){
      const renderer=simulatedView(key);
      // Render both exposures from one tick, with the same horizontal FOV
      // as the live dashboard. Restore each display canvas before painting.
      const g=current.arm.geometry;
      const geometry={...g,cameras:{...g.cameras,[key]:{...g.cameras[key],width:640,height:480}}};
      try{
        renderer.lastScene=null;
        renderer.setState(f.positions,geometry,blockScene?null:f.ball,visualScene());
        if(renderer.gl.isContextLost()||renderer.gl.getError()||
           renderer.canvas.width!==640||renderer.canvas.height!==480)throw Error('Virtual camera renderer unavailable.');
        pair[key]=renderer.canvas.toDataURL('image/jpeg',.92).split(',')[1];
        if(!pair[key])throw Error('Virtual camera capture failed.');
      }finally{
        if(feeds[key].virtual){
          renderer.lastScene=null;
          renderer.setState(f.positions,g,blockScene?null:f.ball,visualScene());
        }
      }
    }
    return pair;
  }
  const nextFrame=()=>new Promise(resolve=>setTimeout(resolve,30));
  async function pickup(){
    if(blockScene||pending||!simulationLive()||!owned||held||demo||!canSample())return;
    const startBoot=boot;
    pending=true;
    report('');
    try{
      // Fail before the survey move if a GPU context cannot be created.
      for(const key of cameras)if(simulatedView(key).gl.isContextLost())throw Error('Virtual camera unavailable.');
      const ready=await post({op:'start',boot:startBoot,session});
      const until=performance.now()+4000;
      while(canSample()&&latestFeedback?.tick<ready.tick && performance.now()<until)await nextFrame();
      if(!canSample()||boot!==startBoot||latestFeedback?.tick<ready.tick||stopping)throw Error('Survey interrupted.');
      await post({op:'pair',boot:startBoot,id:ready.id,...sample()});
    }catch(error){
      if(current?.gem?.active)stop();
      report(error.message);
    }finally{pending=false;update();}
  }
  function stop(){
    const state=current?.gem;
    if(!state?.active)return;
    stopping=true;
    const abort=()=>send({type:'gem_stop',run_id:state.run_id});
    abort();setTimeout(abort,60);setTimeout(abort,150);
  }
  run.onclick=()=>current?.gem?.active?stop():pickup();
  $('gem-link').onclick=()=>{$('gh-setup').open=true;};
  async function shadow(model,realPair){
    if(!realPair&&manual())return;
    if(pending||current?.gem?.active||!simulationLive())throw Error('Wait for a live idle simulator.');
    if(realPair&&!verified())throw Error('A verified local Admiral session is required for real camera samples.');
    pending=true;
    const source=realPair?'Physical cameras':'Virtual cameras';
    report(source+' · Running '+name[model]+'. The first request loads the checkpoint…');
    update();
    try{
      const result=await post({...(realPair||sample()),op:realPair?'real-shadow':'shadow',boot,model});
      if(!realPair){
        let row=$('gem-result-'+model);
        if(!row){
          row=document.createElement('div');row.id='gem-result-'+model;results.append(row);
        }
        row.textContent='Virtual · '+name[model]+' · '+revision[model]+' · '+result.chunk+' steps · '+result.ms+
          ' ms · '+(result.peak_mb?result.peak_mb+' MiB':'CPU')+' · first pose ['+
          result.target.slice(0,7).map(v=>v.toFixed(1)+'°').join(', ')+'] · grip '+result.target[7].toFixed(1)+'%';
        results.hidden=false;
      }
      report(source+' · '+name[model]+' returned '+result.chunk+' steps for “stack blocks three”. No motion commands sent.');
      return result;
    }catch(error){report(error.message);throw error;}
    finally{pending=false;update();}
  }
  for(const model of Object.keys(name)){
    $('gem-'+model).onclick=()=>shadow(model).catch(e=>report(e.message));
  }
  window.gemShadowPredict=pair=>shadow(pair.model||'act',pair);
  $('gem-plan-form').onsubmit=async e=>{
    e.preventDefault();
    if(manual())return;
    const out=$('gem-answer');
    out.textContent='Requesting a plan…';
    try{
      const plan=await post({instruction:$('gem-instruction').value},'/api/plan');
      out.textContent=plan.model+(plan.skill==='ball_to_pad'?' selected ball to blue pad. Choose Run ACT pickup to approve.':' declined. Only the simulated ball task is available.');
    }catch(error){out.textContent=error.message;}
  };
  function update(){
    const s=current?.gem,m=s?.metrics,active=!!s?.active,live=simulationLive(),available=live&&s?.available;
    if(boot!==previousBoot){
      previousBoot=boot;results.hidden=true;results.replaceChildren();report('');
    }
    if(!active&&!pending)stopping=false;
    const idle=available&&!active&&!pending&&!s?.busy&&canSample()&&!demo&&!held&&!ballReset;
    run.disabled=!!blockScene||(active?stopping:!(idle&&owned&&s.models.includes('act')&&!latestFeedback?.ball?.held&&
      !latestFeedback?.ball?.placed&&!latestFeedback?.stop_latched));
    run.dataset.running=String(active);
    run.textContent=active?(stopping?'Stopping…':'Stop pickup'):pending?'Working…':'Run ACT pickup →';
    for(const model of Object.keys(name))$('gem-'+model).disabled=!(idle&&s.models.includes(model));
    $('gem-stage').textContent=!live?'Waiting for live simulation':!available?'GPU worker unavailable':
      manual()?'Switch to VLA & tasks for ACT pickup':!canSample()?'Virtual cameras required':!active&&s.trials?'Last run · '+s.stage:s.stage;
    $('gem-hud').textContent=blockScene?(s?.kind==='pack'?s.stage.toUpperCase():'GEM · FULFILMENT'):active?'ACT / '+s.stage.toUpperCase():(s?.metrics?'SIM · '+name[s.metrics.model]+' / '+s.metrics.ms+' MS · '+s.successes+' OF '+s.trials+' PLACED':'DEVICE-SIDE SIMULATION');
    $('gem-score').textContent=s?.available?s.successes+' / '+s.trials:'—';
    $('gem-ms').textContent=m?m.ms+' ms':'—';
    $('gem-model').textContent=m?name[m.model]+' infer':'Inference';
    $('gem-memory').textContent=m?.peak_mb?m.peak_mb+' MiB':'—';
    $('gem-time').textContent=s?.seconds?s.seconds+' s':'—';
    $('gem-detail').textContent=!available?'Connect to a provisioned Orin for inference. The scripted demo runs independently.':
      'Virtual cameras · '+(s.pickup_mm?'Estimated pickup ['+s.pickup_mm.join(', ')+'] mm · ':'ACT vision · local motion control')+
      (s.pickup_mm?s.events.join(' → '):'')+(m?' · '+m.device:'')+(Number.isFinite(s.load)?' · GPU '+s.load+'%':'');
  }
  setInterval(update,150);
  update();
})();
