'use strict';
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
global.window = {};
require('../www/arm-gl.js');
global.ArmView = window.ArmView;
const {translate, cameraPlane, measured, target, travelDegrees, atLimit} = require('../www/teleop.js');
const [geometry, home, joints, limits] = JSON.parse(execFileSync(process.env.PYTHON || 'python3', ['-B','-c',
  'import json; from dora_arm.model import GEOMETRY, HOME, JOINTS; from dora_arm.body import LIMITS; print(json.dumps([GEOMETRY,HOME,JOINTS,LIMITS]))'],
  {cwd:__dirname+'/..'}));
assert.deepEqual(travelDegrees,limits);
const sample = {actual:[38,-3,1,104,30,-47,0],gap_mm:59.3};
const q = measured(sample);
assert.ok(Math.abs(q[3]-104*Math.PI/180)<1e-10);
assert.equal(q[7],.0593);
for (const invalid of [null,{}, {...sample,actual:[0,0,0,0]},
    {...sample,actual:[0,0,0,0,0,0,NaN]}, {...sample,gap_mm:61}]) {
  assert.equal(measured(invalid),null);
}
const tip = p => ArmView.gemPose(p,geometry).points[7];
const dot = (a,b) => a.reduce((s,v,i)=>s+v*b[i],0);
assert.throws(()=>cameraPlane('model',q,geometry),/physical camera/);
for (const pose of [home,q,Array(8).fill(0)]) {
  for (const source of ['head','wrist']) {
    const {x,y} = cameraPlane(source,pose,geometry);
    assert.ok(Math.abs(dot(x,y))<1e-5);
    for (const axis of [x,y]) {
      for (const scale of [.008,-.008,1000,-1000]) {
        const next = translate(pose,geometry,axis.map(v=>v*scale));
        assert.equal(next[7],pose[7]);
        assert.ok(next.every((angle,i)=>Math.abs(angle-pose[i])<.075001));
        const before = tip(pose), delta = tip(next).map((v,i)=>v-before[i]);
        assert.ok(dot(delta,axis)*scale>0,source+' steering reversed');
      }
    }
  }
}
const rolled = q.slice();
rolled[6] += Math.PI/3;
assert.deepEqual(cameraPlane('head',q,geometry),cameraPlane('head',rolled,geometry));
assert.notDeepEqual(cameraPlane('wrist',q,geometry),cameraPlane('wrist',rolled,geometry));
console.log('Measured pose, camera steering, wrist roll and bounded near-singular motion passed.');

const arm={geometry,joints},rad=Math.PI/180;
const wrist=()=>({q,dx:0,dy:0,joint:6,sensitivity:1,hit:{axis:{x:1,y:0},radiansPerPixel:.004}});
const close=(a,b)=>assert.ok(Math.abs(a-b)<1e-9,a+' != '+b);
assert.equal(atLimit(q),'');
for(const [i,[low,high]] of limits.entries()){
  for(const [stop,sign] of [[low,-1],[high,1]]){
    const edge=q.slice();edge[i]=stop*rad;
    assert.equal(atLimit(edge),'J'+(i+1)+' at '+(sign>0?'upper':'lower')+' limit');
    const g={...wrist(),q:edge,joint:i,dx:sign*100};
    close(target(g,edge,arm)[i],edge[i]);
    g.dx-=sign*2;
    close(target(g,edge,arm)[i],edge[i]-sign*.008);
  }
}
const drag=wrist();
drag.dx=10;
close(target(drag,q,arm)[6],.04);
for(let i=0;i<10;i++)close(target(drag,q,arm)[6],.04);
drag.dx=1000;
const far=target(drag,q,arm);
close(far[6],5*rad);
assert.deepEqual(far.slice(0,6),q.slice(0,6));
assert.equal(far[7],q[7]);
const moving=far.slice();moving[6]=2*rad;
close(target(drag,moving,arm)[6],far[6]); // No queued travel when the pointer stops.
drag.dx-=6;
close(target(drag,moving,arm)[6],moving[6]-.024);
const noisy={...wrist(),dx:100};
target(noisy,q,arm);
noisy.dx-=.1;
close(target(noisy,q,arm)[6],5*rad-.0004);
noisy.dx=100;
close(target(noisy,q,arm)[6],5*rad);
for(const x of [99,98]){
  noisy.dx=x;
  assert.ok(target(noisy,q,arm)[6]>0);
  assert.ok(target(noisy,q,arm)[6]>0); // Heartbeats retain accumulated pullback.
}
noisy.dx=97;
close(target(noisy,q,arm)[6],-.012);
for(const sign of [-1,1]){
  const fine={...wrist(),dx:100*sign,sensitivity:.5};
  close(target(fine,q,arm)[6],sign*rad);
  const jog={...wrist(),hit:null,sign};
  close(target(jog,q,arm)[6],sign*5*rad);
  close(target({...jog,sensitivity:.5},q,arm)[6],sign*rad);
  close(target({...jog,joint:7},q,arm)[7],Math.min(.06,q[7]+sign*.005));
  const limit=q.slice();limit[6]=sign*(limits[6][1]*rad-.01);
  close(target(jog,limit,arm)[6],sign*limits[6][1]*rad);
  const atEdge={...wrist(),q:limit,dx:20*sign};
  const edge=target(atEdge,limit,arm);
  atEdge.dx-=2*sign;
  close(target(atEdge,edge,arm)[6],sign*(limits[6][1]*rad-.008));
}
for(const source of ['head','wrist','projection']){
  const plane=cameraPlane(source==='projection'?'head':source,q,geometry);
  const fresh=()=>({q,tip:tip(q),plane,sensitivity:1,dx:0,dy:0,
    hit:source==='projection'?{metresPerPixel:.001}:null});
  const g=fresh(),gain=g.hit?.metresPerPixel??.00055;
  for(let i=1;i<=8;i++){
    g.dx=i;g.dy=2*i;
    const step=target(g,q,arm);
    const single=target({...fresh(),dx:i,dy:2*i},q,arm);
    step.forEach((v,j)=>close(v,single[j]));
    g.goal.forEach((v,j)=>close(v,g.tip[j]+gain*i*(plane.x[j]+2*plane.y[j])));
  }
  const sweep=fresh();sweep.dx=1000;
  const goal=target(sweep,q,arm);
  assert.ok(goal.every((v,i)=>Math.abs(v-q[i])<=.075001));
  assert.equal(goal[7],q[7]);
  close(Math.hypot(...sweep.goal.map((v,i)=>v-g.tip[i])),.035);
  const paused=target(sweep,goal,arm);
  assert.ok(paused.every((v,i)=>Math.abs(v-goal[i])<=.075001));
  close(Math.hypot(...sweep.goal.map((v,i)=>v-g.tip[i])),.035);
  const reverse=fresh();reverse.dx=1000;target(reverse,q,arm);
  reverse.dx-=.1;reverse.dy=10;
  target(reverse,q,arm);
  assert.ok(dot(reverse.goal.map((v,i)=>v-g.tip[i]),plane.x)>.03,'Turn erased forward travel');
  reverse.dx-=10;
  const back=target(reverse,q,arm);
  assert.ok(dot(tip(back).map((v,i)=>v-g.tip[i]),plane.x)<0);
}
console.log('Normal and Fine jogs, slow drags, saturation, stationary pointers and immediate reversals passed.');
