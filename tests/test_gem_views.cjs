/* Validate rendering against controller poses, including non-zero twist
 * angles and a grasp. No GPU, network or camera required. */
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const vm = require('node:vm');
const {geometry, scene, poses, slots, survey} = JSON.parse(execFileSync('python3', ['-B','-c',`
import json, sys
sys.path.insert(0,sys.argv[1])
from dora_arm.model import HOME, GEOMETRY, inverse_kinematics, kinematics, tool_tip
from dora_arm.telemetry import Store
from dora_arm.blocks import SLOTS, SURVEY
arm = Store().snapshot()['arm']
samples = [HOME, inverse_kinematics([.15,.025,.026], HOME), inverse_kinematics([.125,.215,.095], HOME)]
samples.append([.90, .20, .56, 1.3, -.72, .41, -.32, .035])
print(json.dumps(dict(geometry=GEOMETRY,slots=SLOTS,survey=SURVEY,scene=arm['scene'],poses=[dict(q=q,points=kinematics(q)+[tool_tip(q)]) for q in samples])))
`, __dirname + '/..']));
const context = vm.createContext({TextDecoder,window:{addEventListener(){}},devicePixelRatio:2});
vm.runInContext(fs.readFileSync(__dirname+'/../www/arm-gl.js','utf8'),context);
const {ArmView}=context.window;
function camera(options){
  const gl=new Proxy({getShaderParameter:()=>true,getProgramParameter:()=>true}, {get:(o,k)=>o[k]||(()=>({}))});
  return new ArmView({getContext:()=>gl,addEventListener(){},getBoundingClientRect:()=>({width:320,height:180,left:0,top:0})},options);
}
const main=camera({}),wrist=camera({pov:true}),head=camera({head:true});
const pack=fs.readFileSync(__dirname+'/../www/gem.bin');
const bytes=pack.buffer.slice(pack.byteOffset,pack.byteOffset+pack.byteLength);
const model=ArmView.parseModel(bytes);
assert.throws(()=>ArmView.parseModel(bytes.slice(0,-2)));
assert.deepEqual([...new Set(model.groups.map(g=>g.link))],[0,1,2,3,4,5,6,7]);
for(const g of model.groups)assert(g.triangles.every(i=>i<g.vertices));
for(const part of ['rod','jaw'])for(const side of [-1,1]){
  assert(model.groups.some(g=>g.part===part&&g.side===side&&g.link===7));
}
const tube=model.groups.find(g=>g.part==='stand'&&g.color[0]===.65);
const z=ArmView.standVertices(tube.data,geometry.tube_length).filter((_,i)=>i%6===2);
assert.equal(Math.min(...z),-22200);
assert.equal(Math.max(...z)-Math.min(...z),31500);
assert.equal(tube.data[2],-22200);
for(const view of [main,wrist,head])view.installModel(model);
const distance=(a,b)=>Math.hypot(...a.map((n,i)=>n-b[i]));
let initialHead,initialWrist;
for(const {q,points} of poses){
  const ball={p:scene.ball_home,r:.024};
  for(const view of [main,wrist,head]){
    view.setState(q,geometry,ball,scene);
    assert.equal(view.points.length,8);
    points.forEach((expected,i)=>assert(distance(expected,view.points[i])<1e-9));
    assert.equal(view.ball,ball);
  }
  assert.deepEqual([wrist.canvas.width,wrist.canvas.height],[1280,720]);
  assert.deepEqual([head.canvas.width,head.canvas.height],[1920,1080]);
  assert(distance(head.camera.eye,geometry.cameras.head.eye)<1e-12);
  if(!initialWrist){initialHead=JSON.stringify(head.camera);initialWrist=wrist.camera.eye;}
  else assert(distance(wrist.camera.eye,initialWrist)>.01,'Wrist follows J7');
  assert.equal(JSON.stringify(head.camera),initialHead,'Bench camera is fixed');
  for(const point of [scene.ball_home,scene.drop_zone]){
    const [x,y]=head.project(point);
    assert(x>0&&x<320&&y>0&&y<180,'The bench camera covers the entire task');
  }
  const [x,y]=wrist.project(points[7]);
  assert(Math.abs(x-160)<1&&y>50&&y<155,'Grasp point is visible between the jaws');
}
const lastPose=JSON.stringify(wrist.camera);
wrist.setState([...wrist.q.slice(0,7),.059],geometry,wrist.ball,scene);
assert.equal(JSON.stringify(wrist.camera),lastPose,'Opening the jaws does not move the wrist camera');
const before=JSON.stringify(head.camera);
main.yaw+=1;main.draw();
assert.equal(JSON.stringify(head.camera),before,'Orbiting is independent of both feeds');
const blocks={slots,size:.03,items:slots.map((p,i)=>({slot:i,p:[...p,.015],color:'blue'}))};
main.setState(survey,geometry,null,{blocks});
{
  // Shards leave the point of impact, land on the bench and stay there.
  const drawn=[],block=main.block;
  main.block=(frame,p,size)=>drawn.push(frame.slice(12,15).concat(size[0]));
  for(const broken of [0,2])main.debris(main.I(),{id:broken,p:[.2,.1,.015],broken},.03,[1,0,0]);
  main.block=block;
  assert.equal(drawn.length,16);
  assert(drawn.every(([x,y,z,side])=>z>=side/2-1e-9&&distance([x,y],[.2,.1])<.2));
  assert(drawn.slice(8).every(([,,z,side])=>Math.abs(z-side/2)<1e-9));
}
{
  // A held cube turns with the jaws. A resting one keeps the heading it landed with.
  main.setState(poses.at(-1).q,geometry,null,{blocks});
  const {frames,points}=ArmView.gemPose(main.q,geometry),wrist=frames[6];
  const held=main.cubeFrame({held:true,grip:[0,0,0],p:[9,9,9]},wrist);
  assert(distance(held.slice(12,15),points[7])<1e-9);
  assert(distance(held.slice(0,12),wrist.slice(0,12))<1e-9);
  const a=.3,free=main.cubeFrame({held:false,grip:null,p:[.1,.2,.015],q:[0,0,Math.sin(a/2),Math.cos(a/2)]},wrist);
  assert(distance(free.slice(0,2),[Math.cos(a),Math.sin(a)])<1e-9);
  assert(distance(main.cubeFrame({held:true,p:[.1,.2,.015]},wrist).slice(12,15),[.1,.2,.015])<1e-9,'Older takes');
  main.setState(survey,geometry,null,{blocks});
}
for(const close of [false,true]){
  main.framePackingTray(close);main.draw();
  const projected=slots.map(p=>main.project([...p,.015]));
  for(const [i,[x,y]] of projected.entries()){
    assert(x>0&&x<320&&y>0&&y<180,'Tray slot is in frame');
    assert(!i||projected[i-1][0]<x,'Displayed tray order matches order entry');
    assert(distance([x,y],main.project(main.points[7]))>16,'Survey gripper clears tray');
  }
}
console.log('GEM joints, optical frames, wrist tracking, tray coverage and resolution passed.');

// Bench view. Check a separately observed pose against the recording, after
// removing the difference in framing with a single scale and translation.
{
  const {axes,defaults,angle}=require('../www/arm-encoders.js'),map=defaults();
  const physical=camera({physical:true});
  physical.installModel(model);
  assert.equal(Math.max(...physical.groups.map(g=>g.link)),4);
  assert(physical.groups.every(g=>['stand','body'].includes(g.part)));
  const pose=ticks=>{
    const q=ticks.map((t,i)=>(axes[i].base+angle(map[i],i,t))*Math.PI/180);
    physical.setState([...q,0,0,0,.04],geometry,null,{});
    const {frames}=ArmView.gemPose(physical.q,geometry);
    const pixel=(i,p)=>physical.project(ArmView.point(frames[i],p));
    // Outer faces of the two yokes and the end of the printed fourth link.
    return [pixel(1,[.011,0,0]),pixel(3,[0,-.0085,0]),pixel(3,[0,.03355,-.1428])];
  };
  const [shoulder,,tip]=pose([1136,2190,3921,3101]),initial=physical.camera.eye;
  const scale=(663-234)/(tip[1]-shoulder[1]);
  const toScene=p=>p.map((v,i)=>[671,234][i]+scale*(v-shoulder[i]));
  // Recorded frame nearest sample 2088. All four axes moved away from rest.
  const [,elbow,end]=pose([4470,2573,3273,2964]);
  assert.deepEqual(physical.camera.eye,initial,'The stand stays fixed when the arm fits in view');
  assert(distance(toScene(elbow),[511,454])<16,'Elbow bolt center follows the observed twist');
  assert(distance(toScene(end),[466,655])<16,'Free end follows the observed bend');
  pose([1136,4200,3921,3101]);
  for(const p of [...physical.points,[0,0,0]]){
    const [x,y]=physical.project(p);
    assert(x>0&&x<320&&y>0&&y<180,'Keep the raised arm and foot of the stand in view');
  }
}
