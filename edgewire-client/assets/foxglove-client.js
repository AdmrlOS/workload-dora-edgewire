'use strict';
async function refreshFoxglove(){
  const status=document.getElementById('foxglove-status'),address=document.getElementById('foxglove-url');
  try{
    const response=await fetch('/viewer/foxglove',{cache:'no-store'});
    if(!response.ok)throw new Error('Connection status unavailable');
    const state=await response.json();
    status.textContent=state.message;
    for(const [id,key] of [['foxglove-open','desktop_url'],['foxglove-web','web_url']]){
      const link=document.getElementById(id);link.hidden=!state[key];
      if(state[key])link.href=state[key];else link.removeAttribute('href');
    }
    document.getElementById('foxglove-layout-status').textContent=state.local?'Import the supplied arm layout to see the simulated scene.':state.layout_id?'Saved layout: '+state.layout_id:state.available?'To select the supplied arm layout automatically, save it in Foxglove once and set FOXGLOVE_LAYOUT_ID in local.mk. Otherwise Foxglove uses its current layout.':'';
    address.textContent=state.url||'Use the separate Foxglove forward';
    document.getElementById('foxglove-copy').disabled=!state.url;
    document.getElementById('foxglove-route').textContent=state.local?'Local Dora preview':state.authenticated?'EdgeWire authenticated · '+state.path+' · device '+state.device_id:state.available?'Waiting for Foxglove to connect. Uses the same Admiral sign-in as the arm.':'For manual or hosted gateways, start a separate foxglove EdgeWire forward.';
  }catch(_){status.textContent='Keep the local arm client running, then refresh this page.';}
}
document.getElementById('foxglove-copy').onclick=async()=>{
  try{await navigator.clipboard.writeText(document.getElementById('foxglove-url').textContent);document.getElementById('foxglove-copy').textContent='Copied';}
  catch(_){document.getElementById('foxglove-status').textContent='Select and copy the WebSocket address above.';}
};
refreshFoxglove();setInterval(refreshFoxglove,1500);
