'use strict';
// A browser WebTransport connection. Native EdgeWire terminates at the gateway.
// This adapter never falls back to WebSocket or a reliable stream.
class DatagramTransport {
  constructor(config,credential,onmessage,onclose){
    this.config=config;this.credential=credential;this.onmessage=onmessage;this.onclose=onclose;
    this.readyState=0;this.bufferedAmount=0;this.packet=0;this.session=null;this.fragments=new Map();
    this.client=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
    this.pending=new Map();this.lastState=-1;this.closed=false;this.busy=false;
    this.request=new AbortController();this.retiredSessions=new Set();
  }
  async open(){
    if(!globalThis.WebTransport)throw Object.assign(new Error('This browser does not support WebTransport. Use a browser with HTTP/3 datagrams enabled.'),{retryable:false});
    const body=JSON.stringify({credential:this.credential});
    this.credential=null;
    const response=await fetch('/session',{method:'POST',headers:{'Content-Type':'application/json'},body,signal:this.request.signal});
    if(!response.ok)throw Object.assign(new Error(await response.text()),{retryable:response.status>=500||[408,429].includes(response.status)});
    const grant=await response.json(),options={requireUnreliable:true,congestionControl:'low-latency'};
    if(this.closed)throw new Error('Connection closed');
    if(this.config.certificate_hash){
      const hash=this.config.certificate_hash;
      if(!/^[a-f0-9]{64}$/.test(hash))throw Object.assign(new Error('Invalid development certificate pin'),{retryable:false});
      options.serverCertificateHashes=[{algorithm:'sha-256',value:Uint8Array.from(hash.match(/../g),v=>parseInt(v,16))}];
    }
    this.transport=new WebTransport(grant.url,options);
    this.transport.closed.then(()=>this.finish(),()=>this.finish());
    await this.transport.ready;
    if(this.closed)throw new Error('Connection closed');
    if(this.transport.datagrams.maxDatagramSize<1000)throw Object.assign(new Error('The network datagram limit is too small for this demo'),{retryable:false});
    this.transport.datagrams.outgoingMaxAge=20;
    this.transport.datagrams.incomingMaxAge=100;
    this.transport.datagrams.outgoingHighWaterMark=1;
    this.transport.datagrams.incomingHighWaterMark=64;
    this.writer=this.transport.datagrams.writable.getWriter();
    this.reader=this.transport.datagrams.readable.getReader();
    this.readyState=1;
    this.sendHello();
    this.hello=setInterval(()=>this.sendHello(),500);
    this.read().catch(()=>this.close());
  }
  sendHello(){
    // Keep requesting full snapshots until this session has supplied geometry.
    this.send(JSON.stringify({type:'hello',motor_ui:true,arm_feedback:!!this.armReady}));
  }
  send(raw){
    if(this.readyState!==1)return;
    const data=JSON.parse(raw),key=data.type;
    // Coalesce each replaceable kind, while preserving pending ownership messages.
    this.pending.set(key,{data,at:performance.now()});
    if(this.pending.size>8){this.close();return;}
    this.flush();
  }
  async flush(){
    if(this.busy)return;this.busy=true;
    try{
      while(this.pending.size&&this.readyState===1){
        const key=['gem_stop','release','claim','target','hello','ping','metrics'].find(k=>this.pending.has(k))||this.pending.keys().next().value;
        const {data,at}=this.pending.get(key);this.pending.delete(key);
        if(performance.now()-at>20)continue;
        const packet=new TextEncoder().encode(JSON.stringify({...data,_client:this.client,_packet:++this.packet,session_id:this.session}));
        if(packet.length>1000)throw new Error('Command exceeds datagram limit');
        this.bufferedAmount=packet.length;
        await this.writer.write(packet);
        this.bufferedAmount=0;
      }
    }catch(_){this.close();}finally{this.busy=false;this.bufferedAmount=0;}
  }
  async read(){
    while(!this.closed){
      const {value,done}=await this.reader.read();if(done)break;
      if(value.byteLength>1000)continue;
      let frame;try{frame=JSON.parse(new TextDecoder().decode(value));}catch(_){continue;}
      if(frame.type==='route'){this.onmessage({data:JSON.stringify(frame)});continue;}
      if(frame._client!==this.client)continue;
      if(frame.type==='fragment'){
        frame=this.reassemble(frame);if(!frame)continue;
      }
      if(frame.session_id&&this.retiredSessions.has(frame.session_id))continue;
      if(frame.type==='state'){
        if(frame.state.boot_id!==this.boot){this.boot=frame.state.boot_id;this.lastState=-1;}
        if(frame.state.sequence<this.lastState)continue;
        this.lastState=frame.state.sequence;
      }
      if(frame.type==='state'||frame.type==='session')this.acceptSession(frame.session_id);
      if(frame.type==='state')this.armReady=frame.state.gem?.arm?.admiral===true;
      this.onmessage({data:JSON.stringify(frame)});
    }
    this.close();
  }
  acceptSession(id){
    if(!id||id===this.session)return;
    if(this.session){
      this.retiredSessions.add(this.session);
      if(this.retiredSessions.size>8)this.retiredSessions.delete(this.retiredSessions.values().next().value);
      this.pending.clear();
      this.fragments.clear();
    }
    this.armReady=false;
    this.session=id;
  }
  reassemble(frame){
    const now=performance.now();
    for(const [id,entry] of this.fragments)if(now-entry.at>350)this.fragments.delete(id);
    if(!Number.isSafeInteger(frame.id)||!Number.isInteger(frame.total)||frame.total<1||frame.total>28||!Number.isInteger(frame.part)||frame.part<0||frame.part>=frame.total||typeof frame.data!=='string'||frame.data.length>800)return null;
    if(!this.fragments.has(frame.id)){
      if(this.fragments.size>=4)this.fragments.delete(this.fragments.keys().next().value);
      this.fragments.set(frame.id,{at:now,total:frame.total,parts:new Map()});
    }
    const entry=this.fragments.get(frame.id);if(entry.total!==frame.total)return null;
    let part;try{part=Uint8Array.from(atob(frame.data),c=>c.charCodeAt(0));}catch(_){return null;}
    entry.parts.set(frame.part,part);
    if(entry.parts.size!==entry.total)return null;
    this.fragments.delete(frame.id);
    const bytes=new Uint8Array([...entry.parts.values()].reduce((n,p)=>n+p.length,0));
    let offset=0;for(let i=0;i<entry.total;i++){bytes.set(entry.parts.get(i),offset);offset+=entry.parts.get(i).length;}
    if(bytes.length>16384)return null;
    try{return JSON.parse(new TextDecoder().decode(bytes));}catch(_){return null;}
  }
  finish(){
    if(this.closed)return;this.closed=true;this.readyState=3;clearInterval(this.hello);
    this.request.abort();
    this.pending.clear();this.fragments.clear();this.onclose?.();
  }
  close(){this.transport?.close();this.finish();}
}
