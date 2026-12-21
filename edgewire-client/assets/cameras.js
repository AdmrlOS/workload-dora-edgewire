'use strict';

// Each feed can be replaced independently by a forwarded MJPEG endpoint.
// Camera data never enters the control connection.
window.CameraFeed = class {
  constructor({id,canvas,frame,status,tag}){
    this.canvas=canvas;
    this.status=status;
    const sources=new URLSearchParams(window.location.search).getAll(id);
    this.virtual=sources.length===0;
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
    const label=width+' × '+height;
    if(this.status.textContent!==label)this.status.textContent=label;
  }

  setOnline(online){
    if(!this.virtual)return;
    if(this.canvas.hidden===online)this.canvas.hidden=!online;
    if(online)this.dimensions(this.canvas.width,this.canvas.height);
    else if(this.status.textContent!=='Waiting')this.status.textContent='Waiting';
  }

  destroy(){
    if(!this.image)return;
    clearTimeout(this.timeout);
    this.image.onload=this.image.onerror=null;
    this.image.removeAttribute('src');
    this.image.remove();
    this.image=null;
  }
};
