/* Native WebGL renderer. Joint positions come exclusively from Dora driver feedback. */
'use strict';
window.ArmView = class {
  constructor(canvas,options={}) {
    this.pov=!!options.pov;this.driveMode=true;this.sensitivity=1;
    this.canvas=canvas;this.gl=canvas.getContext('webgl',{antialias:true,alpha:false});
    if(!this.gl) throw Error('WebGL is unavailable in this browser');
    this.q=null;this.geometry={base_height:.22,links:[.44,.36,.16]};this.scene={};this.pickupKey=null;
    this.yaw=-.95;this.pitch=.60;this.distance=2.25;this.selected=null;this.ball=null;this.target=null;
    const gl=this.gl;
    const shader=(type,source)=>{const s=gl.createShader(type);gl.shaderSource(s,source);gl.compileShader(s);if(!gl.getShaderParameter(s,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(s));return s;};
    this.program=gl.createProgram();
    gl.attachShader(this.program,shader(gl.VERTEX_SHADER,`attribute vec3 aPosition;attribute vec3 aNormal;uniform mat4 uMVP;uniform mat4 uModel;varying vec3 vNormal;void main(){gl_Position=uMVP*vec4(aPosition,1.0);vNormal=mat3(uModel)*aNormal;}`));
    gl.attachShader(this.program,shader(gl.FRAGMENT_SHADER,`precision mediump float;uniform vec3 uColor;varying vec3 vNormal;void main(){float light=.5+.5*max(0.0,dot(normalize(vNormal),normalize(vec3(-.4,-.7,1.0))));gl_FragColor=vec4(uColor*light,1.0);}`));
    gl.linkProgram(this.program);if(!gl.getProgramParameter(this.program,gl.LINK_STATUS))throw Error('Could not link WebGL program');
    this.pos=gl.getAttribLocation(this.program,'aPosition');this.normal=gl.getAttribLocation(this.program,'aNormal');
    this.mvp=gl.getUniformLocation(this.program,'uMVP');this.model=gl.getUniformLocation(this.program,'uModel');this.color=gl.getUniformLocation(this.program,'uColor');
    this.cylinder=this.mesh(this.cylinderData());this.sphere=this.mesh(this.sphereData());this.box=this.mesh(this.boxData());this.cross=this.mesh([-.025,0,0,0,0,1,.025,0,0,0,0,1,0,-.025,0,0,0,1,0,.025,0,0,0,1,0,0,-.025,0,0,1,0,0,.025,0,0,1]);
    const grid=[];for(let i=-10;i<=10;i++){const n=i*.15;grid.push(-1.5,n,0,0,0,1,1.5,n,0,0,0,1,n,-1.5,0,0,0,1,n,1.5,0,0,0,1);}this.grid=this.mesh(grid);
    let drag=null;
    canvas.addEventListener('pointerdown',e=>{
      if(!this.q)return;
      canvas.focus?.();
      const hit=!e.altKey&&e.button===0?(this.pov||this.driveMode?{kind:'drive',label:'Drive gripper · drag across the tray'}:this.pick(e.clientX,e.clientY)):null;
      if(hit){this.selected=hit;this.onSelect?.(hit);this.draw();}
      const active=hit&&this.onEdit?.({phase:'start',...hit,positions:this.q.slice(),point:this.points.at(-1).slice()});
      drag=active?{...hit,x:e.clientX,y:e.clientY,q:this.q.slice(),point:this.points.at(-1).slice(),right:this.camera.x.slice(),up:this.camera.y.slice(),sensitivity:Number.isFinite(this.sensitivity)?Math.max(.5,Math.min(3,this.sensitivity)):1}:hit?null:{kind:'orbit',x:e.clientX,y:e.clientY,yaw:this.yaw,pitch:this.pitch};
      if(drag){drag.pointerId=e.pointerId;canvas.setPointerCapture(e.pointerId);}e.preventDefault();
    });
    const movePointer=e=>{
      if(!drag||e.pointerId!==drag.pointerId)return;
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
      if(!cancelled&&event&&(event.clientX!==(drag.lastX??drag.x)||event.clientY!==(drag.lastY??drag.y))){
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
    canvas.addEventListener('wheel',e=>{e.preventDefault();if(this.pov)return;this.distance=Math.max(1.5,Math.min(4,this.distance+e.deltaY*.002));this.draw();},{passive:false});
    window.addEventListener('resize',()=>this.draw());this.draw();
  }
  I(){return [1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1];}
  mul(a,b){const c=Array(16).fill(0);for(let j=0;j<4;j++)for(let i=0;i<4;i++)for(let k=0;k<4;k++)c[j*4+i]+=a[k*4+i]*b[j*4+k];return c;}
  T(x,y,z){const m=this.I();m[12]=x;m[13]=y;m[14]=z;return m;}
  S(x,y,z){const m=this.I();m[0]=x;m[5]=y;m[10]=z;return m;}
  Rz(a){const c=Math.cos(a),s=Math.sin(a);return [c,s,0,0,-s,c,0,0,0,0,1,0,0,0,0,1];}
  Ry(a){const c=Math.cos(a),s=Math.sin(a);return [c,0,-s,0,0,1,0,0,s,0,c,0,0,0,0,1];}
  mesh(data){const gl=this.gl,b=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,b);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(data),gl.STATIC_DRAW);return {buffer:b,count:data.length/6};}
  cylinderData(){const v=[],n=32;const p=(a,z,nz=0)=>[Math.cos(a),Math.sin(a),z,nz?0:Math.cos(a),nz?0:Math.sin(a),nz];for(let i=0;i<n;i++){const a=i*2*Math.PI/n,b=(i+1)*2*Math.PI/n;v.push(...p(a,0),...p(b,0),...p(b,1),...p(a,0),...p(b,1),...p(a,1));v.push(0,0,0,0,0,-1,...p(b,0,-1),...p(a,0,-1),0,0,1,0,0,1,...p(a,1,1),...p(b,1,1));}return v;}
  sphereData(){const out=[],p=(a,b)=>{const x=Math.sin(a)*Math.cos(b),y=Math.sin(a)*Math.sin(b),z=Math.cos(a);return [x,y,z,x,y,z];};for(let i=0;i<16;i++)for(let j=0;j<24;j++){const a=i*Math.PI/16,b=(i+1)*Math.PI/16,c=j*2*Math.PI/24,d=(j+1)*2*Math.PI/24;out.push(...p(a,c),...p(b,c),...p(b,d),...p(a,c),...p(b,d),...p(a,d));}return out;}
  boxData(){const out=[];for(let axis=0;axis<3;axis++)for(const sign of [-1,1]){const n=[0,0,0];n[axis]=sign;const a=(axis+1)%3,b=(axis+2)%3;const corners=[[-1,-1],[1,-1],[1,1],[-1,1]].map(([x,y])=>{const p=[0,0,0];p[axis]=sign*.5;p[a]=x*.5;p[b]=y*.5;return [...p,...n];});for(const i of [0,1,2,0,2,3])out.push(...corners[i]);}return out;}
  setState(positions,geometry,ball,scene){if(!Array.isArray(positions)||positions.length!==6||!positions.every(Number.isFinite))return;this.q=positions.slice();this.geometry=geometry;this.ball=ball||null;this.scene=scene||{};this.setPickupArea(this.scene.pickup_area,ball?.r||.024);this.draw();}
  setPickupArea(area,radius){
    const key=JSON.stringify([area,radius]);if(key===this.pickupKey)return;this.pickupKey=key;
    for(const mesh of [this.pickupSurface,this.pickupEdge])if(mesh)this.gl.deleteBuffer(mesh.buffer);
    this.pickupSurface=null;this.pickupEdge=null;
    if(!area||![area.inner_radius,area.outer_radius,area.min_yaw,area.max_yaw].every(Number.isFinite)||area.inner_radius<=radius||area.outer_radius<=area.inner_radius||area.max_yaw<=area.min_yaw)return;
    const inner=area.inner_radius-radius,outer=area.outer_radius+radius,margin=Math.asin(radius/area.inner_radius),start=area.min_yaw-margin,end=area.max_yaw+margin;
    const surface=[],edge=[],point=(r,a,z)=>[r*Math.cos(a),r*Math.sin(a),z,0,0,1];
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
  pick(x,y){
    if(!this.points)return null;
    const projected=this.points.map(p=>this.project(p));
    if(Math.hypot(x-projected.at(-1)[0],y-projected.at(-1)[1])<28)return {kind:'tool',label:'Tool · drag in the view plane'};
    for(let i=projected.length-2;i>=0;i--){
      const a=projected[i],b=projected[i+1],dx=b[0]-a[0],dy=b[1]-a[1];
      const t=Math.max(0,Math.min(1,((x-a[0])*dx+(y-a[1])*dy)/(dx*dx+dy*dy||1)));
      if(Math.hypot(x-a[0]-t*dx,y-a[1]-t*dy)<18){const index=Math.min(i+1,3);return {kind:'joint',index,label:['Base','Shoulder','Elbow','Wrist pitch'][index]+' · drag to rotate'};}
    }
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
  draw(){
    const gl=this.gl,box=this.canvas.getBoundingClientRect(),ratio=Math.min(devicePixelRatio||1,2);
    const width=Math.max(1,Math.round(box.width*ratio)),height=Math.max(1,Math.round(box.height*ratio));
    if(this.canvas.width!==width)this.canvas.width=width;if(this.canvas.height!==height)this.canvas.height=height;gl.viewport(0,0,this.canvas.width,this.canvas.height);
    gl.clearColor(.035,.051,.149,1);gl.enable(gl.DEPTH_TEST);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);gl.useProgram(this.program);
    let eye=[this.distance*Math.cos(this.pitch)*Math.cos(this.yaw),this.distance*Math.cos(this.pitch)*Math.sin(this.yaw),.5+this.distance*Math.sin(this.pitch)],center=[0,0,.4],upVector=[0,0,1];
    if(this.pov&&this.q){
      let mount=this.mul(this.Rz(this.q[0]),this.T(0,0,this.geometry.base_height));
      for(let i=0;i<3;i++)mount=this.mul(this.mul(mount,this.Ry(this.q[i+1])),this.T(0,0,this.geometry.links[i]));
      mount=this.mul(mount,this.Rz(this.q[4]));
      const camera=this.mul(mount,this.T(0,0,.08));eye=[camera[12],camera[13],camera[14]];
      center=eye.map((v,i)=>v+mount[8+i]);upVector=[mount[0],mount[1],mount[2]];
    }
    const norm=v=>{const n=Math.hypot(...v);return v.map(x=>x/n);},cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]],dot=(a,b)=>a.reduce((s,x,i)=>s+x*b[i],0);
    const z=norm(eye.map((x,i)=>x-center[i])),x=norm(cross(upVector,z)),y=cross(z,x);
    const view=[x[0],y[0],z[0],0,x[1],y[1],z[1],0,x[2],y[2],z[2],0,-dot(x,eye),-dot(y,eye),-dot(z,eye),1],f=1/Math.tan((this.pov ? .95 : .65)/2),aspect=this.canvas.width/this.canvas.height,near=this.pov ? .008 : .05,far=25;
    this.camera={eye,x,y,z,f,aspect};
    this.vp=this.mul([f/aspect,0,0,0,0,f,0,0,0,0,-(far+near)/(far-near),-1,0,0,-2*far*near/(far-near),0],view);
    this.render(this.box,this.mul(this.T(0,0,-.013),this.S(1.7,1.7,.02)),[.075,.095,.19]);
    this.render(this.grid,this.I(),[.17,.20,.32],gl.LINES);
    if(this.pickupSurface){this.render(this.pickupSurface,this.I(),[.12,.17,.29]);this.render(this.pickupEdge,this.I(),[.34,.43,.63],gl.LINES);}
    const drop=this.scene.drop_zone||[.5,.38,0];
    this.render(this.box,this.mul(this.T(drop[0],drop[1],drop[2]+.003),this.S(.24,.24,.004)),this.ball?.placed?[.23,.65,.43]:[.13,.32,.93]);
    if(this.ball?.p){const r=this.ball.r||.024;this.render(this.sphere,this.mul(this.T(...this.ball.p),this.S(r,r,r)),[.957,.482,.145]);}
    if(this.target&&!this.pov)this.render(this.cross,this.T(...this.target),[.56,.66,1.0],gl.LINES);
    this.render(this.cylinder,this.S(.19,.19,.07),[.22,.29,.35]);
    this.render(this.cylinder,this.mul(this.T(0,0,.07),this.S(.105,.105,.15)),[.65,.71,.73]);
    if(!this.q)return;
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
    if(!this.pov)this.render(this.cross,tip,[.56,.66,1.0],gl.LINES);
  }
};
