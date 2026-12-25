/* Native WebGL renderer. Joint positions come exclusively from Dora driver feedback. */
'use strict';
window.ArmView = class ArmView {
  constructor(canvas,options={}) {
    this.physical=!!options.physical;
    this.pov=!this.physical&&!!options.pov;
    this.head=!this.physical&&!!options.head;
    this.optical=this.pov||this.head;
    this.resolution=this.head?[1920,1080]:this.pov?[1280,720]:null;
    this.driveMode=!this.physical;this.sensitivity=1;
    this.canvas=canvas;this.gl=canvas.getContext('webgl',{antialias:!this.optical,alpha:false});
    if(!this.gl) throw Error('WebGL is unavailable in this browser');
    this.q=null;this.geometry={base_height:.22,links:[.44,.36,.16]};this.scene={};this.pickupKey=null;
    this.yaw=.84;this.pitch=.4;this.distance=1.2;this.selected=null;this.ball=null;this.target=null;
    const gl=this.gl;
    const shader=(type,source)=>{const s=gl.createShader(type);gl.shaderSource(s,source);gl.compileShader(s);if(!gl.getShaderParameter(s,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(s));return s;};
    this.program=gl.createProgram();
    gl.attachShader(this.program,shader(gl.VERTEX_SHADER,`attribute vec3 aPosition;attribute vec3 aNormal;uniform mat4 uMVP;uniform mat4 uModel;varying vec3 vNormal;varying vec2 vLocal;void main(){vLocal=aPosition.xy;gl_Position=uMVP*vec4(aPosition,1.0);vNormal=mat3(normalize(uModel[0].xyz),normalize(uModel[1].xyz),normalize(uModel[2].xyz))*aNormal;}`));
    gl.attachShader(this.program,shader(gl.FRAGMENT_SHADER,`precision mediump float;uniform vec3 uColor;varying vec3 vNormal;
      varying vec2 vLocal;
      uniform float uShadow;
      void main(){
      if(uShadow>0.){
        gl_FragColor=vec4(.015,.022,.045,uShadow*(1.-smoothstep(.18,1.,length(vLocal))));
        return;
      }
      vec3 n=normalize(vNormal);
      float key=max(0.,dot(n,normalize(vec3(.4,.55,1.))));
      float rim=max(0.,dot(n,normalize(vec3(-.8,-.5,.3))));
      vec3 light=vec3(.46,.48,.54)+key*vec3(.57,.55,.5)+rim*.28;
      gl_FragColor=vec4(uColor*light+vec3(.08)*pow(key,12.),1.);}`));
    gl.linkProgram(this.program);if(!gl.getProgramParameter(this.program,gl.LINK_STATUS))throw Error('Could not link WebGL program');
    this.shadow=gl.getUniformLocation(this.program,'uShadow');
    this.pos=gl.getAttribLocation(this.program,'aPosition');this.normal=gl.getAttribLocation(this.program,'aNormal');
    this.mvp=gl.getUniformLocation(this.program,'uMVP');this.model=gl.getUniformLocation(this.program,'uModel');this.color=gl.getUniformLocation(this.program,'uColor');
    this.disc=this.mesh(Array.from({length:32},(_,i)=>{
      const v=j=>[Math.cos(j*Math.PI/16),Math.sin(j*Math.PI/16),0,0,0,1];
      return [0,0,0,0,0,1,...v(i),...v(i+1)];
    }).flat());
    this.cylinder=this.mesh(this.cylinderData());this.sphere=this.mesh(this.sphereData());this.box=this.mesh(this.boxData());this.cross=this.mesh([-.025,0,0,0,0,1,.025,0,0,0,0,1,0,-.025,0,0,0,1,0,.025,0,0,0,1,0,0,-.025,0,0,1,0,0,.025,0,0,1]);
    const grid=[];for(let i=-10;i<=10;i++){const n=i*.15;grid.push(-1.5,n,0,0,0,1,1.5,n,0,0,0,1,n,-1.5,0,0,0,1,n,1.5,0,0,0,1);}this.grid=this.mesh(grid);
    window.addEventListener('resize',()=>this.draw());this.draw();
    if(this.head)return;
    let drag=null;
    canvas.addEventListener('pointerdown',e=>{
      if(this.manual||!this.q||this.head||drag||e.isPrimary===false)return;
      canvas.focus?.();
      const hit=!e.altKey&&e.button===0?(!this.physical&&(this.pov||this.driveMode)?{kind:'drive',label:'Drive gripper · drag across the tray'}:this.pick(e.clientX,e.clientY)):null;
      if(hit){this.selected=hit;this.onSelect?.(hit);this.draw();}
      const active=hit&&this.onEdit?.({phase:'start',...hit,positions:this.q.slice(),point:this.points.at(-1).slice()});
      if(this.pov&&!hit)return;
      drag=active?{...hit,x:e.clientX,y:e.clientY,q:this.q.slice(),point:this.points.at(-1).slice(),right:this.camera.x.slice(),up:this.camera.y.slice(),sensitivity:Number.isFinite(this.sensitivity)?Math.max(.5,Math.min(3,this.sensitivity)):1}:hit?null:{kind:'orbit',x:e.clientX,y:e.clientY,yaw:this.yaw,pitch:this.pitch};
      if(drag){drag.pointerId=e.pointerId;canvas.setPointerCapture(e.pointerId);}e.preventDefault();
    });
    const movePointer=e=>{
      if(this.manual||!drag||e.pointerId!==drag.pointerId)return;
      drag.lastX=e.clientX;drag.lastY=e.clientY;
      if(drag.kind==='orbit'){this.yaw=drag.yaw+(e.clientX-drag.x)*.008;this.pitch=Math.max(.15,Math.min(1.3,drag.pitch+(e.clientY-drag.y)*.006));this.draw();return;}
      if(drag.kind==='drive'){
        const normalize=v=>{const n=Math.hypot(v[0],v[1])||1;return [v[0]/n,v[1]/n,0];};
        const right=normalize(drag.right),up=normalize(drag.up),dx=e.clientX-drag.x,dy=drag.y-e.clientY;
        const point=drag.point.map((v,i)=>v+(right[i]*dx+up[i]*dy)*.0008*drag.sensitivity);
        this.onEdit?.({phase:'move',kind:'drive',point});
      }else if(drag.kind==='tool'){
        const point=this.pointOnViewPlane(e.clientX,e.clientY,drag.point);
        if(point){for(let i=0;i<3;i++)point[i]=drag.point[i]+(point[i]-drag.point[i])*drag.sensitivity;point[2]=Math.max(.026,point[2]);this.onEdit?.({phase:'move',kind:'tool',point});}
      }else{
        const positions=drag.q.slice();positions[drag.index]+=(drag.index===0?e.clientX-drag.x:drag.y-e.clientY)*.008*drag.sensitivity;
        this.onEdit?.({phase:'move',kind:'joint',index:drag.index,positions});
      }
    };
    canvas.addEventListener('pointermove',movePointer);
    const finish=(event,cancelled)=>{
      if(!drag||(event&&event.pointerId!==drag.pointerId))return;
      // Some browsers coalesce a short swipe into down/up without a final move.
      if(!this.manual&&!cancelled&&event&&(event.clientX!==(drag.lastX??drag.x)||event.clientY!==(drag.lastY??drag.y))){
        movePointer(event);
      }
      const ended=drag;drag=null;
      if(canvas.hasPointerCapture?.(ended.pointerId))canvas.releasePointerCapture(ended.pointerId);
      if(ended.kind!=='orbit')this.onEdit?.({phase:'end',cancelled});
    };
    this.cancelInteraction=()=>finish(null,true);
    canvas.addEventListener('pointerup',e=>finish(e,false));
    canvas.addEventListener('pointercancel',e=>finish(e,true));
    canvas.addEventListener('lostpointercapture',e=>finish(e,true));
    canvas.addEventListener('contextmenu',e=>e.preventDefault());
    canvas.addEventListener('wheel',e=>{if(this.manual)return;e.preventDefault();if(this.pov)return;this.distance=Math.max(.4,Math.min(4,this.distance+e.deltaY*.001));this.draw();},{passive:false});
  }
  I(){return [1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1];}
  mul(a,b){const c=Array(16).fill(0);for(let j=0;j<4;j++)for(let i=0;i<4;i++)for(let k=0;k<4;k++)c[j*4+i]+=a[k*4+i]*b[j*4+k];return c;}
  T(x,y,z){const m=this.I();m[12]=x;m[13]=y;m[14]=z;return m;}
  S(x,y,z){const m=this.I();m[0]=x;m[5]=y;m[10]=z;return m;}
  Rz(a){const c=Math.cos(a),s=Math.sin(a);return [c,s,0,0,-s,c,0,0,0,0,1,0,0,0,0,1];}
  Rx(a){const c=Math.cos(a),s=Math.sin(a);return [1,0,0,0,0,c,s,0,0,-s,c,0,0,0,0,1];}
  Ry(a){const c=Math.cos(a),s=Math.sin(a);return [c,0,-s,0,0,1,0,0,s,0,c,0,0,0,0,1];}
  mesh(data){const gl=this.gl,b=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,b);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(data),gl.STATIC_DRAW);return {buffer:b,count:data.length/6};}
  cylinderData(){const v=[],n=32;const p=(a,z,nz=0)=>[Math.cos(a),Math.sin(a),z,nz?0:Math.cos(a),nz?0:Math.sin(a),nz];for(let i=0;i<n;i++){const a=i*2*Math.PI/n,b=(i+1)*2*Math.PI/n;v.push(...p(a,0),...p(b,0),...p(b,1),...p(a,0),...p(b,1),...p(a,1));v.push(0,0,0,0,0,-1,...p(b,0,-1),...p(a,0,-1),0,0,1,0,0,1,...p(a,1,1),...p(b,1,1));}return v;}
  sphereData(){const out=[],p=(a,b)=>{const x=Math.sin(a)*Math.cos(b),y=Math.sin(a)*Math.sin(b),z=Math.cos(a);return [x,y,z,x,y,z];};for(let i=0;i<16;i++)for(let j=0;j<24;j++){const a=i*Math.PI/16,b=(i+1)*Math.PI/16,c=j*2*Math.PI/24,d=(j+1)*2*Math.PI/24;out.push(...p(a,c),...p(b,c),...p(b,d),...p(a,c),...p(b,d),...p(a,d));}return out;}
  boxData(){const out=[];for(let axis=0;axis<3;axis++)for(const sign of [-1,1]){const n=[0,0,0];n[axis]=sign;const a=(axis+1)%3,b=(axis+2)%3;const corners=[[-1,-1],[1,-1],[1,1],[-1,1]].map(([x,y])=>{const p=[0,0,0];p[axis]=sign*.5;p[a]=x*.5;p[b]=y*.5;return [...p,...n];});for(const i of [0,1,2,0,2,3])out.push(...corners[i]);}return out;}
  framePackingTray(close=false){
    this.trayView=close;
    Object.assign(this,close?{yaw:Math.PI/2,pitch:.88,distance:.565}:{yaw:1.98,pitch:.64,distance:1.09});
  }
  setState(positions,geometry,ball,scene){if(!Array.isArray(positions)||![6,8].includes(positions.length)||!positions.every(Number.isFinite))return;const gem=positions.length===8;
    if(this.physical){
      if(!gem)return;
      ball=null;scene={};
    }
    if(gem!==this.gem||!!scene?.blocks!==!!this.scene.blocks){
      this.gem=gem;this.trayView=false;
      if(this.physical)Object.assign(this,{distance:1,yaw:2.18,pitch:.19});
      else if(scene?.blocks)this.framePackingTray();
      else Object.assign(this,gem?{distance:1.02,yaw:-1.28,pitch:.68}:{distance:2.25,yaw:-.95,pitch:.60});
    }
    // The cameras are rendered from measurements. An unchanged pose needs
    // no additional GPU work while the operator is idle.
    const key=JSON.stringify([positions,geometry,ball,scene,this.target]);
    if(key===this.lastScene)return;
    this.lastScene=key;
    this.q=positions.slice();this.geometry=geometry;this.ball=ball||null;this.scene=scene||{};
    this.setPickupArea(this.scene.pickup_area,ball?.r||.024);
    this.draw();
  }
  setPickupArea(area,radius){
    const key=JSON.stringify([area,radius]);if(key===this.pickupKey)return;this.pickupKey=key;
    for(const mesh of [this.pickupSurface,this.pickupEdge])if(mesh)this.gl.deleteBuffer(mesh.buffer);
    this.pickupSurface=null;this.pickupEdge=null;
    if(!area||![area.inner_radius,area.outer_radius,area.min_yaw,area.max_yaw].every(Number.isFinite)||area.inner_radius<=radius||area.outer_radius<=area.inner_radius||area.max_yaw<=area.min_yaw)return;
    const inner=area.inner_radius-radius,outer=area.outer_radius+radius,margin=Math.asin(radius/area.inner_radius),start=area.min_yaw-margin,end=area.max_yaw+margin;
    const surface=[],edge=[],point=(r,a,z)=>[(area.center?.[0]||0)+r*Math.cos(a),(area.center?.[1]||0)+r*Math.sin(a),z,0,0,1];
    for(let i=0;i<48;i++){
      const a=start+(end-start)*i/48,b=start+(end-start)*(i+1)/48;
      surface.push(...point(inner,a,.001),...point(outer,a,.001),...point(outer,b,.001),...point(inner,a,.001),...point(outer,b,.001),...point(inner,b,.001));
      for(const r of [inner,outer])edge.push(...point(r,a,.005),...point(r,b,.005));
    }
    for(const a of [start,end])edge.push(...point(inner,a,.005),...point(outer,a,.005));
    this.pickupSurface=this.mesh(surface);this.pickupEdge=this.mesh(edge);
  }
  project(point){
    const v=[...point,1],clip=[0,0,0,0];for(let i=0;i<4;i++)for(let j=0;j<4;j++)clip[i]+=this.vp[j*4+i]*v[j];
    const box=this.canvas.getBoundingClientRect();return [box.left+(clip[0]/clip[3]+1)*box.width/2,box.top+(1-clip[1]/clip[3])*box.height/2];
  }
  // Hit-test the last measured drawing. Capture this mapping once at press;
  // subsequent encoder reports must not move a drag onto another joint.
  manualPick(x,y){
    if(!this.manual||this.physical||this.optical||!this.gem||!this.groups?.length||
       !this.q||this.points?.length!==8||!Number.isFinite(x)||!Number.isFinite(y))return null;
    const b=this.canvas.getBoundingClientRect(),c=this.camera;
    if(!b.width||!b.height||x<b.left||x>b.left+b.width||y<b.top||y>b.top+b.height)return null;
    const pixels=this.points.map(p=>this.project(p));
    const scale=this.points.map(p=>2*c.z.reduce((d,z,i)=>d+z*(c.eye[i]-p[i]),0)/(b.height*c.f));
    if(!scale.every(s=>Number.isFinite(s)&&s>0))return null;
    // Use the visible size of the housings, with a small minimum for touch.
    // First prefer the nearest pivot. In between pivots the rigid link
    // belongs to the joint at its proximal end.
    let best=Infinity,index=-1;
    const test=(i,distance,radius)=>{
      if(distance<best&&distance<=Math.max(10,radius/scale[i])){
        best=distance;index=i;
      }
    };
    pixels.forEach(([u,v],i)=>test(i,Math.hypot(x-u,y-v),i===7?.025:.020));
    if(index<0){
      const segment=(i,[u,v],[s,t],r)=>{
        const dx=s-u,dy=t-v;
        const f=Math.max(0,Math.min(1,((x-u)*dx+(y-v)*dy)/(dx*dx+dy*dy||1)));
        test(i,Math.hypot(x-u-f*dx,y-v-f*dy),r);
      };
      for(let i=0;i<6;i++)segment(i,pixels[i],pixels[i+1],.028);
      // J7 rotates the wrist housing. The palm and both moving pads steer
      // the tool, including when the jaws are wide apart.
      const wrist=ArmView.gemPose(this.q,this.geometry).frames[6];
      const onHand=p=>this.project(ArmView.point(wrist,p));
      const palm=onHand([0,0,-.040]);
      segment(6,pixels[6],palm,.024);
      segment(7,palm,pixels[7],.022);
      for(const side of [-1,1]){
        const offset=side*(this.q[7]/2+.005);
        const pad=this.geometry.tool_offset.slice();pad[1]+=offset;
        segment(7,onHand([0,offset,-.0686]),onHand(pad),.014);
      }
    }
    if(index<0)return null;
    if(index===7)return {kind:'tool',plane:{x:c.x.slice(),y:c.y.slice()},metresPerPixel:scale[7]};

    // Project a small positive rotation to find its on-screen direction.
    // For a twist joint the next pivot can lie on the rotation axis, so
    // follow the first downstream point with a visible arc. Positive screen
    // y is up. A nearly end-on roll with no visible arc uses right = plus.
    const next=this.q.slice(),step=.001;
    next[index]+=step;
    const rotated=ArmView.gemPose(next,this.geometry).points;
    let axis={x:1,y:0},radiansPerPixel=.004;
    for(let i=index+1;i<8;i++){
      const [u,v]=this.project(rotated[i]);
      const dx=(u-pixels[i][0])/step,dy=(pixels[i][1]-v)/step;
      const arc=Math.hypot(dx,dy);
      // Compare the projected lever arm in metres so resizing the browser
      // does not change which point determines the drag direction.
      if(arc*scale[i]<.014)continue;
      axis={x:dx/arc,y:dy/arc};
      radiansPerPixel=Math.min(.006,1/arc);
      break;
    }
    return {kind:'joint',index,axis,radiansPerPixel};
  }
  pick(x,y){
    if(!this.points)return null;
    const projected=this.points.map(p=>this.project(p));
    if(!this.physical&&Math.hypot(x-projected.at(-1)[0],y-projected.at(-1)[1])<28)return {kind:'tool',label:'Tool · drag in the view plane'};
    let closest=null,best=18;
    for(let i=projected.length-2;i>=0;i--){
      const a=projected[i],b=projected[i+1],dx=b[0]-a[0],dy=b[1]-a[1];
      const t=Math.max(0,Math.min(1,((x-a[0])*dx+(y-a[1])*dy)/(dx*dx+dy*dy||1)));
      if(this.physical){
        const distance=Math.hypot(x-a[0]-t*dx,y-a[1]-t*dy);
        if(distance<best){
          best=distance;
          closest={kind:'joint',index:i,label:['J1 Shoulder rotation','J2 Shoulder hinge','J3 Upper arm twist','J4 Elbow hinge'][i]+' · drag to rotate'};
        }
        continue;
      }
      if(Math.hypot(x-a[0]-t*dx,y-a[1]-t*dy)<18){if(this.gem)return {kind:'joint',index:i,label:['Shoulder pitch','Shoulder roll','Upper arm twist','Elbow','Forearm twist','Wrist pitch','Wrist roll'][i]+' · drag to rotate'};
        const index=Math.min(i+1,3);return {kind:'joint',index,label:['Base','Shoulder','Elbow','Wrist pitch'][index]+' · drag to rotate'};}
    }
    if(this.physical)return closest;
    if(this.gem)return null;
    const base=this.project([0,0,.1]);
    return Math.hypot(x-base[0],y-base[1])<30?{kind:'joint',index:0,label:'Base · drag to rotate'}:null;
  }
  pointOnViewPlane(x,y,point){
    const c=this.camera,b=this.canvas.getBoundingClientRect(),nx=(x-b.left)/b.width*2-1,ny=1-(y-b.top)/b.height*2;
    const direction=c.z.map((v,i)=>-v+c.x[i]*nx*c.aspect/c.f+c.y[i]*ny/c.f);
    const dot=(a,b)=>a.reduce((s,v,i)=>s+v*b[i],0),denominator=dot(direction,c.z);
    if(Math.abs(denominator)<1e-6)return null;
    const t=dot(point.map((v,i)=>v-c.eye[i]),c.z)/denominator;
    return t>0?c.eye.map((v,i)=>v+direction[i]*t):null;
  }
  render(mesh,model,color,mode){const gl=this.gl;gl.bindBuffer(gl.ARRAY_BUFFER,mesh.buffer);gl.enableVertexAttribArray(this.pos);gl.enableVertexAttribArray(this.normal);gl.vertexAttribPointer(this.pos,3,gl.FLOAT,false,24,0);gl.vertexAttribPointer(this.normal,3,gl.FLOAT,false,24,12);gl.uniformMatrix4fv(this.model,false,new Float32Array(model));gl.uniformMatrix4fv(this.mvp,false,new Float32Array(this.mul(this.vp,model)));gl.uniform3fv(this.color,color);gl.drawArrays(mode||gl.TRIANGLES,0,mesh.count);}
  static point(m,[x,y,z],w=1){
    return [0,1,2].map(i=>x*m[i]+y*m[i+4]+z*m[i+8]+w*m[i+12]);
  }
  static gemPose(q,geometry){
    // Translate in the preceding frame, then rotate about each local joint
    // axis. Use the same seven origins for picking, camera mounts and drawing.
    const frames=[],points=[];
    let m=[1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1];
    for(let i=0;i<7;i++){
      const origin=ArmView.point(m,geometry.offsets[i]);
      const [x,y,z]=geometry.axes[i],a=q[i],c=Math.cos(a),s=Math.sin(a),t=1-c;
      const rotate=column=>[...ArmView.point(m,column,0),0];
      m=[...rotate([t*x*x+c,t*x*y+s*z,t*x*z-s*y]),
         ...rotate([t*x*y-s*z,t*y*y+c,t*y*z+s*x]),
         ...rotate([t*x*z+s*y,t*y*z-s*x,t*z*z+c]),...origin,1];
      frames.push(m);points.push(origin);
    }
    points.push(ArmView.point(m,geometry.tool_offset));
    return {frames,points};
  }
  // Place a cylinder or a rectangular strut along an arbitrary segment.
  strut(a,b,r,color,square=false){
    const [x,y,z]=b.map((v,i)=>v-a[i]),len=Math.hypot(x,y,z);
    if(len<1e-6)return;
    const frame=this.mul(this.T(...a),this.mul(this.Rz(Math.atan2(y,x)),this.Ry(Math.atan2(Math.hypot(x,y),z))));
    if(square)this.block(frame,[0,0,len/2],[2*r,2*r,len],color);
    else this.render(this.cylinder,this.mul(frame,this.S(r,r,len)),color);
  }
  block(frame,p,size,color){
    this.render(this.box,this.mul(this.mul(frame,this.T(...p)),this.S(...size)),color);
  }
  lens(frame,spec){
    const eye=ArmView.point(frame,spec.eye),dir=ArmView.point(frame,spec.forward,0).map(v=>v/Math.hypot(...spec.forward));
    const start=eye.map((v,i)=>v-.019*dir[i]);
    const m=this.mul(this.T(...start),this.mul(this.Rz(Math.atan2(dir[1],dir[0])),this.Ry(Math.acos(dir[2]))));
    this.block(m,[0,0,0],[.036,.036,.007],[.21,.25,.31]);
    this.block(m,[0,0,.005],[.032,.032,.003],[.1,.26,.26]);
    for(const [z,r,h,c] of [[.006,.011,.011,[.08,.09,.13]],[.017,.008,.002,[.23,.32,.45]],[.019,.005,.001,[.04,.09,.18]]]){
      this.render(this.cylinder,this.mul(this.mul(m,this.T(0,0,z)),this.S(r,r,h)),c);
    }
  }
  contactShadow(x,y,r,alpha){
    const gl=this.gl;
    gl.enable(gl.BLEND);gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
    gl.depthMask(false);gl.uniform1f(this.shadow,alpha);
    this.render(this.disc,this.mul(this.T(x,y,.004),this.S(r,r,1)),[0,0,0]);
    gl.uniform1f(this.shadow,0);gl.depthMask(true);gl.disable(gl.BLEND);
  }
  // A held cube is fixed in the jaws, which move between the device's samples.
  // Older takes have neither a grip nor an orientation.
  cubeFrame(b,wrist){
    if(b.held&&b.grip)return this.mul(wrist,this.T(...this.geometry.tool_offset.map((v,i)=>v+b.grip[i])));
    return this.mul(this.T(...b.p),this.Rz(b.q?2*Math.atan2(b.q[2],b.q[3]):0));
  }
  packingBench(base,blocks,wrist){
    const paint={red:[.99,.23,.27],blue:[.18,.56,1],yellow:[1,.80,.16],green:[.14,.85,.45]};
    // Flush tray with four high-contrast recesses and ticks at the front.
    const slots=blocks.slots;
    const [x0,y0]=slots[0],x1=slots.at(-1)[0];
    this.block(base,[(x0+x1)/2,y0,.00045],[Math.abs(x1-x0)+.064,.065,.001],[.75,.81,.88]);
    for(const [i,[x,y]] of slots.entries()){
      const full=blocks.items.some(b=>b.slot===i);
      this.block(base,[x,y,.001],[.048,.048,.0006],[.08,.13,.22]);
      this.block(base,[x,y,.0014],[.042,.042,.0004],[.20,.29,.41]);
      this.block(base,[x,y+.028,.001],[.022,.003,.0006],full?[.06,.72,.46]:[.26,.36,.5]);
    }
    for(const b of blocks.items){
      if(b.broken!=null){this.debris(base,b,blocks.size,paint[b.color]);continue;}
      const side=blocks.size,frame=this.cubeFrame(b,wrist),[x,y,z]=frame.slice(12,15);
      this.contactShadow(x,y,.031,.82/(1+15*z));
      this.block(frame,[0,0,0],[side,side,side],paint[b.color]);
    }
  }
  debris(base,b,size,color){
    // Eight shards on ballistic paths from the point of impact. Age advances
    // locally between the device's 10 Hz samples.
    const key=b.id+':'+b.p,now=Date.now()/1000;
    if(this.shattered?.[b.id]?.key!==key)this.shattered={...this.shattered,[b.id]:{key,at:now-b.broken}};
    const age=now-this.shattered[b.id].at,half=size/4;
    for(let k=0;k<8;k++){
      const side=[k&1?1:-1,k&2?1:-1,k&4?1:-1],spin=(b.id*8+k)*2.4;
      const up=.45+.16*(k%5),start=Math.max(half,b.p[2]+side[2]*half);
      const land=(up+Math.sqrt(up*up+19.62*(start-half)))/9.81,t=Math.min(age,land);
      const x=b.p[0]+side[0]*half+Math.cos(spin)*.34*t,y=b.p[1]+side[1]*half+Math.sin(spin)*.34*t;
      const z=t<land?start+up*t-4.905*t*t:half;
      const frame=this.mul(this.T(x,y,z),this.mul(this.Rz(spin+9*t),this.Rx(t<land?14*t:0)));
      this.block(frame,[0,0,0],[2*half,2*half,2*half],color);
    }
  }
  gemBench({frames}){
    const base=this.I(),white=[.92,.93,.93],ink=[.14,.18,.25],metal=[.58,.64,.7];
    // Work surface with a 50 mm reference grid and a low, lined pickup tray.
    this.block(base,[.10,.05,-.014],[1.02,1.02,.024],[.15,.2,.28]);
    this.render(this.grid,this.mul(this.T(.10,.05,0),this.S(1/3,1/3,1)),[.22,.28,.37],this.gl.LINES);
    if(this.physical||this.manual){this.contactShadow(0,0,.11,.56);return;}
    if(this.scene.blocks)this.packingBench(base,this.scene.blocks,frames[6]);
    if(this.pickupSurface){
      this.render(this.pickupSurface,base,[.255,.33,.42]);
      this.render(this.pickupEdge,base,[.55,.68,.82],this.gl.LINES);
    }
    const drop=this.scene.drop_zone,r=this.scene.drop_radius||.05;
    if(drop){
      const blue=this.ball?.placed?[.15,.68,.49]:[.11,.34,.98];
      this.block(base,[drop[0],drop[1],.002],[r*2,r*2,.003],blue);
      for(const side of [-1,1]){
        for(const end of [-1,1]){
          this.block(base,[drop[0]+side*r*.85,drop[1]+end*r*.72,.0037],[.0016,.014,.0003],white);
          this.block(base,[drop[0]+side*r*.72,drop[1]+end*r*.85,.0037],[.014,.0016,.0003],white);
        }
      }
    }
    if(this.ball?.p){
      const ball=this.ball,rad=ball.r;
      const [x,y,z]=ball.p;
      this.contactShadow(x,y,rad*1.3+z*.1,.7/(1+6*z));
      this.contactShadow(x,y,rad*2.2,.24/(1+10*z));
      this.render(this.sphere,this.mul(this.T(...ball.p),this.S(rad,rad,rad)),[1,.43,.075]);
    }
    if(this.target&&!this.optical)this.render(this.cross,this.T(...this.target),[.36,.88,1],this.gl.LINES);
    // 30 mm square extrusion, clamped base and shoulder adapter.
    this.contactShadow(0,0,.11,.56);
    this.contactShadow(this.points[7][0],this.points[7][1],.082,.22);
    if(!this.head){
      const spec=this.geometry.cameras.head;
      const [x,y,z]=spec.eye.map((v,i)=>v-.019*spec.forward[i]/Math.hypot(...spec.forward));
      this.strut([x,y,0],[x,y,.012],.042,ink);
      this.strut([x,y,.012],[x,y,z],.0065,metal);
      this.strut([x,y,z-.058],[x,y,z-.02],.010,ink);
      this.lens(base,spec);
    }
  }
  // A single pack is shared by the orbit and optical views. Upload once per
  // context, then animate only each rigid part's transform as feedback arrives.
  static parseModel(bytes){
    const size=new DataView(bytes).getUint32(0,true);
    const model=JSON.parse(new TextDecoder().decode(new Uint8Array(bytes,4,size)));
    if(model.version!==1||model.scale!==1e-5||!model.groups?.length)throw Error('Unsupported GEM asset');
    let offset=4+size;
    for(const group of model.groups){
      if(!Number.isInteger(group.link)||group.link<0||group.link>7||group.indices%3)throw Error('Invalid GEM link');
      group.data=new Int16Array(bytes,offset,6*group.vertices);
      offset+=group.data.byteLength;
      group.triangles=new Uint16Array(bytes,offset,group.indices);
      offset+=group.triangles.byteLength;
    }
    if(offset!==bytes.byteLength)throw Error('Incorrect GEM asset length');
    return model;
  }
  static async loadModel(){
    const response=await fetch('/gem.bin');
    if(!response.ok)throw Error('GEM geometry unavailable');
    return ArmView.parseModel(await response.arrayBuffer());
  }
  // The original 395 mm extrusion spans z=−222…173 mm in the mesh.
  // Both sockets are separated by the z=0 plane. Translate only the upper
  // socket and tube end together, leaving the printed fittings rigid.
  static standVertices(data,length){
    const shift=Math.round((length-.395)*1e5),vertices=data.slice();
    for(let i=2;i<vertices.length;i+=6)if(data[i]>0)vertices[i]+=shift;
    return vertices;
  }
  // The printed shoulder and twist housings on this arm are white, with
  // dark vents and red servo inserts. Leave the shared model untouched.
  static physicalColor({part,link,color}){
    if(part==='body'&&(link===1||link===3)){
      const [r,g,b]=color;
      if(r<.12&&g<.12&&b<.12)return [.98,.98,1];
      if(r>.95&&b<.05&&g>.4)return g>.9?[.12,.12,.14]:[.64,.08,.11];
    }
    return color;
  }
  installModel(model){
    const gl=this.gl;
    const upload=(type,data)=>{
      const buffer=gl.createBuffer();
      gl.bindBuffer(type,buffer);
      gl.bufferData(type,data,gl.STATIC_DRAW);
      return buffer;
    };
    this.gemScale=this.S(model.scale,model.scale,model.scale);
    // The wide camera in this scene has its own post, off the arm.
    this.groups=model.groups.filter(g=>this.physical?
      g.part==='stand'||g.part==='body'&&g.link<=4:g.part!=='headMount').map(g=>({
      standData:g.part==='stand'?g.data:null,link:g.link,part:g.part,side:g.side,pivot:g.pivot,
      color:this.physical?ArmView.physicalColor(g):g.color,count:g.indices,
      buffer:upload(gl.ARRAY_BUFFER,g.data),elements:upload(gl.ELEMENT_ARRAY_BUFFER,g.triangles)
    }));
    this.draw();
  }
  gemArm({frames}){
    if(!this.groups)return;
    const gl=this.gl,wrist=frames[6],base=this.T(0,0,this.geometry.offsets[0][2]+.000037),stand=this.T(0,0,.300);
    const length=this.geometry.tube_length??.395;
    for(const g of this.groups)if(g.standData&&g.length!==length){
      g.length=length;
      gl.bindBuffer(gl.ARRAY_BUFFER,g.buffer);
      gl.bufferData(gl.ARRAY_BUFFER,ArmView.standVertices(g.standData,length),gl.STATIC_DRAW);
    }
    // PincOpen's parallel 40 mm links are vertical at a 40 mm pad gap.
    const heldBlock=this.scene.blocks?.items.some(b=>b.held);
    const delta=Math.max(this.q[7]/2,this.ball?.held?this.ball.r:heldBlock?this.scene.blocks.size/2:0)-.020;
    const rise=.040-Math.sqrt(.040**2-delta**2);
    const angle=Math.asin(delta/.040);
    gl.enableVertexAttribArray(this.pos);
    gl.enableVertexAttribArray(this.normal);
    for(const g of this.groups){
      let frame=g.link?frames[g.link-1]:g.part==='stand'?stand:base;
      if(g.part==='jaw')frame=this.mul(wrist,this.T(0,g.side*delta,rise));
      if(g.part==='rod'){
        const pivot=this.T(0,g.pivot,-.0686);
        const rotation=this.Rx(g.side*angle);
        frame=this.mul(wrist,this.mul(pivot,this.mul(rotation,this.T(0,-g.pivot,.0686))));
      }
      const m=this.mul(frame,this.gemScale);
      const highlight=!this.optical&&g.link>0&&this.selected?.index===g.link-1;
      gl.bindBuffer(gl.ARRAY_BUFFER,g.buffer);
      gl.vertexAttribPointer(this.pos,3,gl.SHORT,false,12,0);
      gl.vertexAttribPointer(this.normal,3,gl.SHORT,true,12,6);
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,g.elements);
      gl.uniformMatrix4fv(this.model,false,m);
      gl.uniformMatrix4fv(this.mvp,false,this.mul(this.vp,m));
      gl.uniform3fv(this.color,highlight?[.12,.4,.98]:g.color);
      gl.drawElements(gl.TRIANGLES,g.count,gl.UNSIGNED_SHORT,0);
    }
    if(!this.physical&&!this.pov)this.lens(wrist,this.geometry.cameras.wrist);
  }

  physicalCamera(points,aspect,f){
    // Match the recorded bench perspective. Keep the post fixed during
    // normal motion, widening only when a link approaches a viewport edge.
    const top=Math.max(...points.map(p=>p[2]))+.05;
    const center=[0,.07,top/2],cx=Math.cos(this.yaw),sx=Math.sin(this.yaw),
      cp=Math.cos(this.pitch),sp=Math.sin(this.pitch);
    let distance=1.17;
    for(const [x,y,z] of [...points,[0,0,0]]){
      // Project into the orbit camera basis. A 55 mm margin around each
      // joint covers the housing between this origin and the next.
      const along=cx*x+sx*(y-center[1]),side=cx*(y-center[1])-sx*x;
      const height=cp*(z-center[2])-sp*along,depth=sp*(z-center[2])+cp*along;
      distance=Math.max(distance,depth+Math.max(
        f*Math.abs(side)/aspect+.055*Math.hypot(1,f/aspect),
        f*Math.abs(height)+.055*Math.hypot(1,f)));
    }
    return {center,distance};
  }
  draw(){
    const gl=this.gl,box=this.canvas.getBoundingClientRect(),ratio=Math.min(devicePixelRatio||1,2);
    const optics=this.gem&&this.optical&&this.geometry.cameras[this.head?'head':'wrist'];
    const width=optics?.width||this.resolution?.[0]||Math.max(1,Math.round(box.width*ratio));
    const height=optics?.height||this.resolution?.[1]||Math.max(1,Math.round(box.height*ratio));
    if(this.canvas.width!==width)this.canvas.width=width;if(this.canvas.height!==height)this.canvas.height=height;
    gl.viewport(0,0,width,height);
    gl.clearColor(.044,.067,.12,1);gl.enable(gl.DEPTH_TEST);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);gl.useProgram(this.program);
    if(!this.q)return;
    const pose=this.gem?ArmView.gemPose(this.q,this.geometry):null;
    let center=this.gem?(this.trayView?[.188,.14,.025]:[.14,.08,.215]):[.2,0,.38],upVector=[0,0,1];
    let d=this.distance*(this.gem?Math.max(1,.9*height/width):1);
    if(this.manual&&this.gem){
      // Leave room above the shoulder for the elbow and its drag handle.
      center=[.12,.04,.285];d*=1.16;
    }
    const physicalF=1/Math.tan(.55/2);
    if(this.physical){
      // The fifth origin marks the end of the fourth link. Include the stand
      // and keep a raised arm in view without resetting the operator's zoom.
      pose.points.length=5;
      const fit=this.physicalCamera(pose.points,width/height,physicalF);
      center=fit.center;d=this.distance*fit.distance;
    }
    let eye=[center[0]+d*Math.cos(this.pitch)*Math.cos(this.yaw),center[1]+d*Math.cos(this.pitch)*Math.sin(this.yaw),center[2]+d*Math.sin(this.pitch)];
    if(this.head){
      if(this.gem){
        const mount=this.geometry.cameras.head;
        upVector=mount.up;
        eye=mount.eye;
        center=eye.map((v,i)=>v+mount.forward[i]);
      }else{eye=[1.15,-1.32,1.52];center=[.34,.04,.22];}
    }else if(this.pov&&this.gem){
      const mount=pose.frames[6],lens=this.geometry.cameras.wrist;
      eye=ArmView.point(mount,lens.eye);
      center=ArmView.point(mount,lens.eye.map((v,i)=>v+lens.forward[i]));
      upVector=ArmView.point(mount,lens.up,0);
    }else if(this.pov){
      let mount=this.mul(this.Rz(this.q[0]),this.T(0,0,this.geometry.base_height));
      for(let i=0;i<3;i++)mount=this.mul(this.mul(mount,this.Ry(this.q[i+1])),this.T(0,0,this.geometry.links[i]));
      mount=this.mul(mount,this.Rz(this.q[4]));
      eye=ArmView.point(mount,[0,0,.08]);
      center=eye.map((v,i)=>v+mount[8+i]);upVector=[mount[0],mount[1],mount[2]];
    }
    const norm=v=>{const n=Math.hypot(...v);return v.map(x=>x/n);},cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]],dot=(a,b)=>a.reduce((s,x,i)=>s+x*b[i],0);
    const z=norm(eye.map((x,i)=>x-center[i])),x=norm(cross(upVector,z)),y=cross(z,x);
    const view=[x[0],y[0],z[0],0,x[1],y[1],z[1],0,x[2],y[2],z[2],0,-dot(x,eye),-dot(y,eye),-dot(z,eye),1],aspect=this.canvas.width/this.canvas.height,
      f=this.physical?physicalF:optics?aspect/Math.tan(optics.hfov_deg*Math.PI/360):1/Math.tan((this.optical ? .95 : .67)/2),near=this.optical ? .003 : .025,far=25;
    this.camera={eye,x,y,z,f,aspect};
    this.vp=this.mul([f/aspect,0,0,0,0,f,0,0,0,0,-(far+near)/(far-near),-1,0,0,-2*far*near/(far-near),0],view);
    if(this.gem){
      this.points=pose.points;
      this.gemBench(pose);
      this.gemArm(pose);
      return;
    }
    this.render(this.box,this.mul(this.T(0,0,-.013),this.S(1.7,1.7,.02)),[.075,.095,.19]);
    this.render(this.grid,this.I(),[.17,.20,.32],gl.LINES);
    if(this.pickupSurface){this.render(this.pickupSurface,this.I(),[.12,.17,.29]);this.render(this.pickupEdge,this.I(),[.34,.43,.63],gl.LINES);}
    const drop=this.scene.drop_zone||[.5,.38,0];
    this.render(this.box,this.mul(this.T(drop[0],drop[1],drop[2]+.003),this.S(.24,.24,.004)),this.ball?.placed?[.23,.65,.43]:[.13,.32,.93]);
    if(this.ball?.p){const r=this.ball.r||.024;this.render(this.sphere,this.mul(this.T(...this.ball.p),this.S(r,r,r)),[.957,.482,.145]);}
    if(this.target&&!this.optical)this.render(this.cross,this.T(...this.target),[.56,.66,1.0],gl.LINES);
    this.render(this.cylinder,this.S(.19,.19,.07),[.22,.29,.35]);
    this.render(this.cylinder,this.mul(this.T(0,0,.07),this.S(.105,.105,.15)),[.65,.71,.73]);
    if(!this.q||this.head)return;
    let frame=this.mul(this.Rz(this.q[0]),this.T(0,0,this.geometry.base_height));
    this.points=[[0,0,this.geometry.base_height]];
    const joint=i=>this.render(this.sphere,this.mul(frame,this.S(.058,.058,.058)),this.selected?.index===i?[.13,.32,.93]:[.18,.23,.37]);
    for(let i=0;i<3;i++){
      frame=this.mul(frame,this.Ry(this.q[i+1]));joint(i+1);
      const length=this.geometry.links[i];
      this.render(this.cylinder,this.mul(frame,this.S(i===2?.035:.043,i===2?.035:.043,length)),[.76,.82,.84]);
      this.render(this.cylinder,this.mul(this.mul(frame,this.T(0,0,.035)),this.S(.049,.049,.055)),[.14,.21,.27]);
      frame=this.mul(frame,this.T(0,0,length));this.points.push([frame[12],frame[13],frame[14]]);
    }
    frame=this.mul(frame,this.Rz(this.q[4]));joint(4);
    this.render(this.box,this.mul(this.mul(frame,this.T(0,0,.035)),this.S(.1,.06,.07)),[.2,.29,.36]);
    for(const side of [-1,1])this.render(this.box,this.mul(this.mul(frame,this.T(side*(this.q[5]/2+.015),0,.10)),this.S(.018,.025,.14)),[.8,.85,.86]);
    const tip=this.mul(frame,this.T(0,0,.15));this.points.push([tip[12],tip[13],tip[14]]);
    if(!this.optical)this.render(this.cross,tip,[.56,.66,1.0],gl.LINES);
  }
};
