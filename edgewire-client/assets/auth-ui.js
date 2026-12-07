'use strict';
// Only approval URLs and status reach the page. Account and EdgeWire tokens
// remain inside the loopback client; /session returns a single-use WT ticket.
class AdmiralSignIn {
  constructor(connect,disconnect){
    this.connect=connect;this.disconnect=disconnect;this.state=null;this.connecting=false;this.connected=false;this.autoConnect=true;this.timer=null;
    this.el=id=>document.getElementById(id);
    this.el('token-login').hidden=true;this.el('admiral-login').hidden=false;
    this.el('gateway-label').textContent='Admiral account';
    this.el('gateway-description').textContent='Sign in through Admiral. This app gets the connection tokens for your robot automatically.';
    this.el('admiral-signin').onclick=()=>this.signIn();
    this.el('admiral-connect').onclick=()=>this.openConnection();
    this.el('admiral-signout').onclick=()=>this.signOut();
    this.el('admiral-cancel').onclick=()=>this.signOut();
  }
  async request(path,method='GET'){
    const response=await fetch(path,{method,cache:'no-store'});
    if(!response.ok)throw new Error(await response.text());
    return response.json();
  }
  show(status){
    const previous=this.state?.state,wasConnected=this.shownConnected;
    this.state=status;
    const ready=status.state==='signed_in',pending=['pending','starting'].includes(status.state);
    this.el('auth-status').textContent=status.message;
    this.el('admiral-signin').hidden=ready||pending;
    this.el('admiral-connect').hidden=!ready;
    this.el('admiral-connect').disabled=this.connecting||this.connected;
    this.el('admiral-connect').textContent=this.connected?'Connected':this.connecting?'Connecting…':'Connect to robot →';
    this.el('admiral-signout').hidden=!ready;
    this.el('connection-summary').textContent=this.connected?'Admiral account':this.connecting?'Connecting…':ready?'Connect to robot':pending?'Approve sign-in':'Sign in';
    this.el('gateway-login').dataset.state=this.connected?'connected':this.connecting?'connecting':status.state;
    if(pending&&previous!==status.state)this.el('gateway-login').open=true;
    if(this.connected&&!wasConnected)this.el('gateway-login').open=false;
    this.shownConnected=this.connected;
    this.el('auth-approval').hidden=!pending;
    const link=this.el('admiral-approve');
    link.hidden=!status.verification_url;
    // The backend validates HTTPS approval links before exposing one.
    if(status.verification_url)link.href=status.verification_url;
    this.el('auth-code').textContent=status.user_code||'';
    clearTimeout(this.timer);
    if(pending)this.timer=setTimeout(()=>this.refresh(),1000);
    if(ready&&this.autoConnect&&!this.connecting&&!this.connected){this.autoConnect=false;this.openConnection();}
  }
  async refresh(){
    try{this.show(await this.request('/auth/status'));}
    catch(_){this.el('auth-status').textContent='Cannot reach the local client. Keep its Terminal window open.';}
  }
  async signIn(){
    this.el('admiral-signin').disabled=true;this.autoConnect=true;
    try{
      const status=await this.request('/auth/start','POST');this.show(status);
      if(status.verification_url)window.open(status.verification_url,'_blank','noopener,noreferrer');
    }catch(error){this.el('auth-status').textContent=error.message;}
    finally{this.el('admiral-signin').disabled=false;}
  }
  async openConnection(){
    if(this.connecting||this.connected)return;
    this.connecting=true;this.show(this.state);
    try{this.connected=!!(await this.connect());}
    finally{this.connecting=false;this.autoConnect=false;await this.refresh();}
  }
  ended(){this.connected=false;this.connecting=false;this.autoConnect=false;if(this.state)this.show(this.state);}
  async signOut(){
    this.autoConnect=false;this.disconnect();this.ended();clearTimeout(this.timer);
    this.el('admiral-signout').disabled=true;this.el('admiral-cancel').disabled=true;
    try{this.show(await this.request('/auth/logout','POST'));}
    catch(_){await this.refresh();this.el('auth-status').textContent='Could not finish signing out. Close the local client to end this app session.';}
    finally{this.el('admiral-signout').disabled=false;this.el('admiral-cancel').disabled=false;}
  }
}
