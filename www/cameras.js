'use strict';

// The workload supplies a fixed multipart header and a bounded JPEG length.
// A fetch chunk can split any field or contain several complete images.
function sceneFrames(accept){
  let header='',part=null,offset=0;
  return chunk=>{
    for(let i=0;i<chunk.length;){
      if(!part){
        header+=String.fromCharCode(chunk[i++]);
        if(header.length>128)throw Error('Oversized camera header');
        if(!header.endsWith('\r\n\r\n'))continue;
        const match=/^--frame\r\nContent-Type: image\/jpeg\r\nContent-Length: (\d{1,7})\r\n\r\n$/i.exec(header);
        if(!match||+match[1]<4||+match[1]>2*1024*1024)throw Error('Invalid camera header');
        part=new Uint8Array(+match[1]+2); // Includes trailing CRLF.
        offset=0;
        header='';
      }
      const count=Math.min(chunk.length-i,part.length-offset);
      part.set(chunk.subarray(i,i+count),offset);
      i+=count;
      offset+=count;
      if(offset===part.length){
        if(part.at(-2)!==13||part.at(-1)!==10)throw Error('Invalid camera part');
        accept(part.subarray(0,-2));
        part=null;
      }
    }
  };
}

// Each feed can be replaced independently by a forwarded MJPEG endpoint.
// Camera data never enters the control connection.
window.CameraFeed = class {
  constructor({id,canvas,frame,status,tag}){
    this.canvas=canvas;
    this.frame=frame;
    this.tag=tag;
    this.status=status;
    const query=new URLSearchParams(window.location.search);
    const sources=query.getAll(id);
    this.virtual=sources.length===0;
    this.role=id==='head'?'scene':'wrist';
    this.autoScene=this.virtual&&!query.getAll('scene').includes('virtual');
    frame.dataset.source=this.virtual?'virtual':'mjpeg';
    tag.textContent=this.virtual?'Virtual':'MJPEG';
    canvas.hidden=true;
    if(this.virtual){
      this.setOnline(false);
      return;
    }
    const url=sources.length===1&&this.streamURL(sources[0]);
    if(!url){
      status.textContent='Invalid source';
      return;
    }

    status.textContent='Connecting';
    const image=this.image=document.createElement('img');
    image.className='camera-stream';
    image.alt=id==='wrist'?'PincOpen wrist camera':'Workspace camera';
    image.referrerPolicy='no-referrer';
    image.draggable=false;
    image.hidden=true;
    const unavailable=()=>{
      this.destroy();
      status.textContent='Unavailable';
    };
    const show=()=>{
      if(!image.naturalWidth||!image.naturalHeight)return unavailable();
      clearTimeout(this.timeout);
      image.hidden=false;
      this.dimensions(image.naturalWidth,image.naturalHeight);
    };
    image.onload=show;
    image.onerror=unavailable;
    // Some browsers expose a decoded MJPEG frame before firing load.
    this.timeout=setTimeout(show,10000);
    frame.prepend(image);
    image.src=url;
  }

  // Managed consoles only steer from these two device-provided feeds.
  // Old simulator bookmarks and forwarded video cannot replace either one.
  useUSB(){
    if(this.image)this.destroy();
    this.virtual=false;
    this.autoScene=true;
    this.canvas.hidden=true;
    if(!this.scene){
      this.frame.dataset.source='missing';
      this.tag.textContent='USB';
      this.sceneStatus('Waiting');
    }
  }

  // Show the same decoded frame at the controls without another stream or
  // an interactive surface. Skip the second draw while it is offscreen.
  attachPreview(canvas,status){
    this.previewStatus=status;
    new IntersectionObserver(([entry])=>{
      this.preview=entry.isIntersecting?canvas:null;
      if(!this.preview)canvas.hidden=true;
    }).observe(canvas.parentElement);
  }

  sceneStatus(label){
    if(this.status.textContent!==label)this.status.textContent=label;
    if(this.previewStatus&&this.previewStatus.textContent!==label)this.previewStatus.textContent=label;
  }

  // Once selected, never substitute the simulated bench for a lost camera.
  showScene(){
    if(!this.autoScene||this.connection||this.retry)return;
    if(!this.scene){
      this.virtual=false;
      this.canvas.hidden=true;
      this.frame.dataset.source='scene';
      this.tag.textContent='Physical';
      const screen=this.scene=document.createElement('canvas');
      screen.hidden=true;
      screen.setAttribute('aria-label','Physical '+this.role+' camera');
      this.frame.prepend(screen);
      this.retryDelay=1000;
    }
    if(document.hidden)return;
    const connection=this.connection=new AbortController();
    this.sceneStatus('Connecting');
    this.timeout=setTimeout(()=>this.sceneFailed(connection),10000);
    this.readScene(connection).catch(()=>this.sceneFailed(connection));
  }

  async readScene(connection){
    const response=await fetch('/camera/'+this.role+'.mjpg',{signal:connection.signal,
      mode:'same-origin',redirect:'error',cache:'no-store'});
    if(!response.ok||!/^multipart\/x-mixed-replace;\s*boundary=frame$/i.test(response.headers.get('content-type')))
      throw Error('Scene stream unavailable');
    const reader=response.body.getReader();
    // Drain the network while decoding. Keep at most the newest pending frame.
    let pending=null,decoding=false;
    const paint=async()=>{
      decoding=true;
      while(pending&&!connection.signal.aborted){
        const {bytes,received}=pending;
        pending=null;
        const image=await createImageBitmap(new Blob([bytes],{type:'image/jpeg'}));
        try{
          if(connection.signal.aborted)return;
          const remaining=1500-(performance.now()-received);
          if(remaining<=0)throw Error('Stale camera image');
          for(const screen of [this.scene,this.preview]){
            if(!screen)continue;
            if(screen.width!==image.width)screen.width=image.width;
            if(screen.height!==image.height)screen.height=image.height;
            screen.getContext('2d').drawImage(image,0,0);
            screen.hidden=false;
          }
          this.sceneReceived=received;
          this.dimensions(image.width,image.height);
          this.retryDelay=1000;
          clearTimeout(this.timeout);
          this.timeout=setTimeout(()=>this.sceneFailed(connection),remaining);
        }finally{image.close();}
      }
      decoding=false;
    };
    const parse=sceneFrames(bytes=>{
      pending={bytes,received:performance.now()};
      if(!decoding)paint().catch(()=>this.sceneFailed(connection));
    });
    while(!connection.signal.aborted){
      const {value,done}=await reader.read();
      if(done)throw Error('Scene stream ended');
      parse(value);
    }
  }

  sceneLive(){
    return !!this.connection&&!document.hidden&&!this.scene.hidden&&performance.now()-this.sceneReceived<1500;
  }

  sceneFailed(connection){
    if(connection!==this.connection)return;
    this.pauseScene();
    this.sceneStatus('Retrying');
    this.retry=setTimeout(()=>{this.retry=null;this.showScene();},this.retryDelay);
    this.retryDelay=Math.min(5000,this.retryDelay*2);
  }

  pauseScene(){
    if(!this.scene)return;
    window.teleop?.cameraLost(this);
    this.connection?.abort();
    this.connection=null;
    clearTimeout(this.timeout);
    clearTimeout(this.retry);
    this.retry=null;
    this.scene.hidden=true;
    if(this.preview)this.preview.hidden=true;
    this.sceneStatus('Waiting');
  }

  streamURL(value){
    // A link may select a forwarded feed, never an arbitrary remote origin
    // or a URL carrying credentials. Require an explicit camera path.
    if(!/^(?:https?:\/\/[a-z0-9.:-]+)?\/(?:[\w-]+\/)*[\w.-]+\.mjpe?g$/i.test(value))return null;
    let url;
    try{url=new URL(value,window.location.origin);}
    catch{return null;}
    const forwarded=url.protocol==='http:'&&['127.0.0.1','localhost'].includes(url.hostname);
    if(!forwarded&&url.origin!==window.location.origin)return null;
    return url.href;
  }

  dimensions(width,height){
    this.sceneStatus(width+' × '+height);
  }

  setOnline(online){
    if(!this.virtual)return;
    if(this.canvas.hidden===online)this.canvas.hidden=!online;
    if(online)this.dimensions(this.canvas.width,this.canvas.height);
    else if(this.status.textContent!=='Waiting')this.status.textContent='Waiting';
  }

  destroy(){
    this.pauseScene();
    if(!this.image)return;
    clearTimeout(this.timeout);
    this.image.onload=this.image.onerror=null;
    this.image.removeAttribute('src');
    this.image.remove();
    this.image=null;
  }
};
