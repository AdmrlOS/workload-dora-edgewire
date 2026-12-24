'use strict';
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
global.window = {};
require('../www/arm-gl.js');
global.ArmView = window.ArmView;
const {translate, cameraPlane, measured} = require('../www/teleop.js');
const [geometry, home] = JSON.parse(execFileSync(process.env.PYTHON || 'python3', ['-B','-c',
  'import json; from dora_arm.model import GEOMETRY, HOME; print(json.dumps([GEOMETRY,HOME]))'],
  {cwd:__dirname+'/..'}));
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
