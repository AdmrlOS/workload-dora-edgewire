'use strict';

class RecordingControls {
  constructor(element, sendAction, beforeReplay) {
    this.panel = element('recording-panel');
    this.record = element('record-motion');
    this.replay = element('replay-motion');
    this.stop = element('stop-recording');
    this.status = element('recording-status');
    this.detail = element('recording-detail');
    this.sendAction = sendAction;
    this.beforeReplay = beforeReplay;
    this.record.onclick = () => this.request('record');
    this.replay.onclick = () => this.request('replay');
    this.stop.onclick = () => this.request('stop');
  }

  get replaying() {
    return this.state?.mode === 'replaying' || this.pending?.action === 'replay';
  }

  request(action) {
    const button = {record: this.record, replay: this.replay, stop: this.stop}[action];
    if (button.disabled || !this.live || this.pending) return;
    if (action === 'replay') this.beforeReplay();
    const bytes = crypto.getRandomValues(new Uint8Array(8));
    const id = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('');
    const now = performance.now();
    this.pending = {action, id, session: this.session, start: now, sent: -Infinity, acknowledged: false};
    this.error = '';
    this.advance(now);
    this.render();
  }

  response(frame) {
    if (!frame.request_id || !['recording_ack', 'error'].includes(frame.type)) return false;
    if (this.pending?.id === frame.request_id) {
      if (frame.type === 'error') {
        if (frame.message !== 'Recording request expired; try again') {
          this.error = frame.message;
          this.pending = null;
        }
      } else {
        this.pending.acknowledged = true;
      }
      this.render();
    }
    return true;
  }

  update(state, live, session, token, boot) {
    if (this.boot !== boot || this.session !== session) {
      this.pending = null;
      this.error = '';
    }
    this.boot = boot;
    this.session = session;
    this.token = token;
    this.state = state;
    this.live = Boolean(live && session && token && state);
    if (this.pending) this.advance(performance.now());
    this.render();
  }

  advance(now) {
    const request = this.pending;
    const expectedMode = {record: 'recording', replay: 'replaying', stop: 'idle'}[request.action];
    if (this.state?.request_id === request.id && this.state.error) {
      this.error = this.state.error;
      this.pending = null;
      return;
    }
    if (this.state?.mode === expectedMode) {
      this.pending = null;
      return;
    }
    if (now - request.start >= 4000) {
      this.pending = null;
      this.error = 'No confirmation from the device. Check the connection and try again.';
      return;
    }
    if (this.live && !request.acknowledged && now - request.sent >= 300) {
      request.sent = now;
      this.sendAction({type: 'recording', action: request.action, request_id: request.id,
                       freshness_token: this.token});
    }
  }

  render() {
    const mode = this.state?.mode;
    const hasTake = this.state?.samples > 0;
    const available = this.live && !this.pending;
    this.record.disabled = !available || mode !== 'idle';
    this.replay.disabled = !available || mode !== 'idle' || !hasTake;
    this.stop.disabled = !available || !['recording', 'replaying'].includes(mode);
    this.stop.title = mode === 'recording' ? 'Finish recording' : 'Stop replay';
    this.panel.dataset.mode = mode || 'offline';

    const pendingText = {record: 'Starting recording…', replay: 'Starting replay…', stop: 'Stopping…'};
    const status = this.error || (!this.pending && this.state?.error) || (!this.live ? 'Waiting for the Dora arm' :
      this.pending ? pendingText[this.pending.action] :
      mode === 'recording' ? 'Recording' : mode === 'replaying' ? 'Replaying in a loop' :
      hasTake ? 'Recording ready' : 'Ready to record');
    if (this.status.textContent !== status) this.status.textContent = status;
    const seconds = (Math.max(0, this.state?.duration_ms || 0) / 1000).toFixed(1);
    const detail = !this.live ? '' : mode === 'replaying' ? `Loop ${this.state.loop} · ${seconds} s per loop` :
      mode === 'recording' ? `${seconds} s captured · Press Stop to finish` :
      hasTake ? `${seconds} s · Record replaces this take` : 'Record a drag or a pick-and-place.';
    if (this.detail.textContent !== detail) this.detail.textContent = detail;
  }
}
