'use strict';
// Exercise the measurement-only hit test using real geometry and a stub GPU.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {execFileSync}=require('node:child_process');
const [geometry,home]=JSON.parse(execFileSync(process.env.PYTHON||'python3',['-B','-c',
  'import json; from dora_arm.model import GEOMETRY, HOME; print(json.dumps([GEOMETRY,HOME]))'],
  {cwd:__dirname+'/..'}));
global.window={addEventListener(){}};
global.devicePixelRatio=2;
require('../www/arm-gl.js');
global.ArmView=window.ArmView;
const gl=new Proxy({getShaderParameter:()=>true,getProgramParameter:()=>true},{get:(o,k)=>o[k]||(()=>({}))});
const rect={left:71,top:129,width:906,height:584};
const view=new ArmView({getContext:()=>gl,addEventListener(){},getBoundingClientRect:()=>rect});
const bytes=fs.readFileSync(__dirname+'/../www/gem.bin');
view.installModel(ArmView.parseModel(bytes.buffer.slice(bytes.byteOffset,bytes.byteOffset+bytes.byteLength)));
const measured=[38,-3,1,104,30,-47,0].map(v=>v*Math.PI/180).concat(.06);
view.setState(measured,geometry,null,{});
const hit=p=>view.manualPick(...view.project(p));
assert.equal(hit(view.points[7]),null,'Simulator input remains separate');
view.manual=true;
for(const q of [measured,home]){
  const angles=[];
  for(const size of [[906,584],[358,310]]){
    [rect.width,rect.height]=size;
    view.setState(q,geometry,null,{});
    view.draw();
    const before=view.q.slice();
    assert.equal(view.manualPick(rect.left+1,rect.top+1),null,'Blank space cannot steer');
    assert.equal(view.manualPick(NaN,50),null);
    for(let i=0;i<7;i++){
      const joint=hit(view.points[i]);
      assert.equal(joint.kind,'joint');
      assert.equal(joint.index,i);
      assert.ok(joint.radiansPerPixel>0&&joint.radiansPerPixel<=.006);
      const {x,y}=joint.axis;
      assert.ok(Math.abs(Math.hypot(x,y)-1)<1e-9);
      if(angles[i])assert.ok(x*angles[i].x+y*angles[i].y>.999,'Resize reversed rotation');
      angles[i]=joint.axis;
      if(i===3){
        const next=before.slice();next[i]+=.01;
        const p=view.project(view.points[i+1]);
        const after=view.project(ArmView.gemPose(next,geometry).points[i+1]);
        assert.ok((after[0]-p[0])*x+(p[1]-after[1])*y>0,'Elbow must follow drag');
      }
    }
    const tip=view.points[7],tool=hit(tip);
    assert.equal(tool.kind,'tool');
    const wrist=ArmView.gemPose(q,geometry).frames[6];
    for(const side of [-1,1]){
      const pad=geometry.tool_offset.slice();pad[1]+=side*(q[7]/2+.005);
      assert.equal(hit(ArmView.point(wrist,pad)).kind,'tool');
    }
    const start=view.project(tip),{x,y}=tool.plane;
    const end=view.project(tip.map((v,i)=>v+(11*x[i]+7*y[i])*tool.metresPerPixel));
    assert.ok(Math.abs(end[0]-start[0]-11)<.01&&Math.abs(start[1]-end[1]-7)<.01);
    assert.deepEqual(view.q,before,'Picking must never change the measured pose');
  }
}
view.q=null;
assert.equal(hit(view.points[7]),null,'Never pick stale points after feedback loss');
console.log('Measured model picks, screen-plane translation and joint drag directions passed.');
