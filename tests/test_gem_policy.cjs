/* Only the offline simulator can use rendered cameras for policy inference.
 * No hardware, gateway, network or WebGL context is needed for this test. */
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/../www/gem-policy.js','utf8');

function dashboard(){
  const elements={},requests=[],renders=[];
  const element=()=>({dataset:{},replaceChildren(){},append(node){elements[node.id]=node;}});
  const $=id=>elements[id]??=element();
  const geometry={cameras:{head:{width:1920,height:1080},wrist:{width:1280,height:720}}};
  const gem={available:true,models:['act','xvla'],active:false,stage:'Ready'};
  const feedback={tick:42,positions:[.1,.2,.3,.4,.5,.6,.7,.02],ball:{}};
  const teleop={live:true};
  const camera=()=>({virtual:false,scene:{toDataURL(){throw Error('Must never read a USB canvas');}}});
  class ArmView {
    constructor(canvas,{head}){
      this.key=head?'head':'wrist';
      this.canvas=canvas;
      this.canvas.toDataURL=()=> 'data:image/jpeg;base64,sim-'+this.key;
      this.gl={isContextLost:()=>!!this.lost,getError:()=>0};
      this.calls=[];
      renders.push(this);
    }
    installModel(model){this.groups=model.groups;}
    setState(q,g,ball){
      const {width,height}=g.cameras[this.key];
      Object.assign(this.canvas,{width,height});
      this.calls.push({q,width,height,ball});
    }
  }
  let update;
  const page=vm.createContext({
    $,window:{teleop},document:{createElement:element},ArmView,armModel:{groups:[]},
    current:{gem,arm:{geometry}},modelReady:true,feeds:{head:camera(),wrist:camera()},pov:null,benchView:null,
    visualScene:()=>({}),simulationLive:()=>true,latestFeedback:feedback,blockScene:null,owned:true,
    held:false,demo:null,ballReset:null,boot:'boot',session:'viewer',performance:{now:()=>100},
    routeFrame:{mode:'webtransport-edgewire',authenticated:true,forward_running:true},
    routeAt:99,datagramConfig:{auth_mode:'local'},setInterval:fn=>{update=fn;},AbortSignal,
    fetch:async(url,options)=>{
      assert.equal(url,'/api/gem');
      const body=JSON.parse(options.body);
      requests.push(body);
      const data=body.op==='start'?{tick:42,id:'ball'}:{chunk:30,target:feedback.positions,ms:1};
      return {ok:true,headers:{get:()=>'application/json'},json:async()=>data};
    }
  });
  vm.runInContext(source,page);
  return {page,teleop,feedback,requests,renders,$,update,ArmView};
}

(async()=>{
  const {page,teleop,feedback,requests,renders,$,update,ArmView}=dashboard();
  assert.equal(renders.length,0);
  assert.equal($('gem-run').disabled,true);
  for(const command of [{op:'start'},{op:'arm',action:'mirror'},{op:'scene'},{op:'shadow'}]){
    await assert.rejects(page.window.gemPost(command),/physical arm/);
  }
  assert.equal(requests.length,0);
  teleop.live=false;
  page.feeds.head.virtual=page.feeds.wrist.virtual=true;
  page.benchView=new ArmView({},{head:true});
  page.pov=new ArmView({},{pov:true});
  page.benchView.installModel(page.armModel);
  page.pov.installModel(page.armModel);
  update();
  assert.equal($('gem-run').disabled,false);
  await $('gem-run').onclick();
  assert.deepEqual(requests.map(r=>r.op),['start','pair']);
  assert.deepEqual(requests[1],{op:'pair',boot:'boot',id:'ball',tick:42,positions:feedback.positions,
    head:'sim-head',wrist:'sim-wrist'});
  for(const renderer of renders)assert.deepEqual(renderer.calls.slice(0,1),[
    {q:feedback.positions,width:640,height:480,ball:feedback.ball}
  ]);
  await $('gem-act').onclick();
  await $('gem-xvla').onclick();
  assert.deepEqual(requests.slice(2).map(r=>[r.op,r.model,r.head,r.wrist]),[
    ['shadow','act','sim-head','sim-wrist'],['shadow','xvla','sim-head','sim-wrist']
  ]);
  assert.equal(renders.length,2,'Reuse existing virtual views across requests');
  assert.match($('gem-result-xvla').textContent,/Virtual/);

  teleop.live=true;
  update();
  for(const key of ['gem-act','gem-xvla','gem-run']){
    assert.equal($(key).disabled,true);
    await $(key).onclick();
  }
  assert.equal(requests.length,4,'Teleoperate cannot initiate simulator predictions or surveys');
  const physical={model:'act',head:'real-head',wrist:'real-wrist',positions:[1,2,3,4,5,6,7,80]};
  await page.window.gemShadowPredict(physical);
  assert.deepEqual(requests.at(-1),{...physical,op:'real-shadow',boot:'boot'});
  assert.match($('gem-notice').textContent,/Physical cameras/);
  page.routeFrame.authenticated=false;
  await assert.rejects(page.window.gemShadowPredict(physical),/verified/);

  teleop.live=false;
  renders[0].lost=true;
  await $('gem-run').onclick();
  assert.equal(requests.length,5,'A lost GL context prevents the survey from starting');
  renders[0].lost=false;
  page.feeds.head={virtual:false,image:{}};
  update();
  assert.equal($('gem-act').disabled,true,'External MJPEG keeps the legacy restriction');
  page.feeds.head={virtual:false,scene:{}};
  delete page.window.teleop;
  update();
  assert.equal($('gem-act').disabled,true,'Older viewers still need two virtual cameras');

  page.feeds.head.virtual=page.feeds.wrist.virtual=true;
  page.benchView=new ArmView({},{head:true});
  page.pov=new ArmView({},{pov:true});
  page.benchView.installModel(page.armModel);
  page.pov.installModel(page.armModel);
  update();
  assert.equal($('gem-act').disabled,false);
  await $('gem-act').onclick();
  assert.deepEqual(page.benchView.calls.map(c=>c.width),[640,1920]);
  assert.deepEqual(page.pov.calls.map(c=>c.width),[640,1280]);
  assert.equal(requests.at(-1).op,'shadow');
  console.log('Virtual task cameras, ACT survey and physical prediction separation passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
