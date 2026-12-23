'use strict';
const assert=require('node:assert/strict');
const {axes,defaults,valid,read,unwrap,angle,encoder,applySweep}=require('../www/arm-encoders.js');
const map=defaults(),rest=[1136,2190,3921,3101];
assert(valid(map));assert(!valid([{},...map.slice(1)]));
assert.deepEqual(map.map(m=>m.rest),rest);
const can={connected:true,reading_counts:true,units:[{model:'GIM6010-8',id:1,shadow_count:1136,count_in_cpr:6176,turns:0}]};
const sts={connected:true,units:[
  {id:1,model:'STS3095',position:2190},{id:2,model:'STS3095',position:3101},{id:3,model:'STS3250',position:3921}
]};
const arm={demo:false,sts,can};
assert.deepEqual(read(arm),rest);
assert.deepEqual(read({...arm,demo:true}),[null,null,null,null]);
assert.deepEqual(read({...arm,sts:{...sts,stale:true}}),[1136,null,null,null]);
assert.equal(read({...arm,can:{...can,reading_counts:false}})[0],null);
assert.equal(read({...arm,can:{...can,units:[{...can.units[0],shadow_count:0}]}})[0],0);
assert.equal(read({...arm,sts:{...sts,units:sts.units.slice(0,2)}})[2],null);
assert.equal(angle(map[0],0,1136+131072),360);
assert.equal(angle(map[0],0,1136-16384),-45);
assert.equal(unwrap(map[1],1,104,null),4200);
assert.equal(unwrap(map[2],2,4004,4169),4004);
assert.equal(unwrap(map[2],2,73,4004),4169);
assert.equal(unwrap(map[2],2,0,2048),null);
assert.equal(unwrap(map[2],2,1306,null),1306);
for(const [i,a] of axes.entries()){
  for(const sign of [1,-1]){
    const m={...map[i],sign};
    for(const tick of [a.lo,a.hi,a.rest,-12,0,4095,4096]){
      assert.equal(encoder(m,i,angle(m,i,tick)),i?(tick+8192)%4096:tick);
    }
  }
}
const shifted={...arm,recorded:{1:{position:4200,offset:1040},3:{position:3921,offset:854}},
  sts:{...sts,units:[{...sts.units[0],position:3160,offset:1040},sts.units[1],{...sts.units[2],position:3067,offset:854}]}};
assert.deepEqual(read(shifted),[1136,104,3921,3101]);
assert.equal(unwrap(map[1],1,read(shifted)[1],null),4200);
shifted.recorded[1].position++;
assert.equal(read(shifted)[1],null);
const before=defaults();
assert.deepEqual(applySweep(map,[{deg:[0,0,null,0]},{deg:[-44.96,.8,null,5.55]}]),['J1','J4']);
assert.deepEqual(map.slice(1,3),before.slice(1,3));
assert.equal(map[0].min,-45);assert.equal(map[3].max,5.6);
console.log('Arm encoder map passed');
