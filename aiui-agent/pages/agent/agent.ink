<script def>
{
  "navigationBarTitleText": "AI Agent",
  "description": "Common AI agent page: the user speaks (or taps a canned request in the simulator); the server LLM agent picks a tool (inventory, meal, device guide, work log) and answers with success, a question, a capture request or a confirmation. The glasses only capture speech/photos, show the result and send the confirm/cancel tap; every data change runs on the server after the confirm tap."
}
</script>

<script setup>
import wx from 'wx';
import { isServerConfigured } from '../../lib/api-client.js';
import { CONFIG } from '../../lib/config.js';
import { capturePhoto, detectCodesOnDevice, recognizeOnce, speakText, speakThenListen, speechAvailable } from '../../lib/device.js';
import { agentClient, sessionId, statusLabel, transportError } from '../../lib/agent-client.js';
import { strings } from '../../lib/i18n.js';
import { acceptEnter, stepSelection } from '../../lib/glass-keys.js';
import { queryText, transcriptIssue } from '../../lib/voice-router.js';

// SpeechRecognition failure -> stt_status sent to the server (the server answers STT_* without calling the model)
function sttStatus(error) {
  const m = String((error && error.message) || error || '');
  if (m === 'SPEECH_UNAVAILABLE') return { status: 'unavailable', error: m };
  if (m === 'SPEECH_TIMEOUT') return { status: 'timeout', error: m };
  return { status: 'error', error: m.slice(0, 60) };
}

function sttText(stt, t) {
  if (stt.status === 'empty') return t.agSttEmpty;
  if (stt.status === 'unavailable') return t.agSttUnavailable;
  return t.agSttError + (stt.error ? ' (' + stt.error + ')' : '');
}

export default {
  data: {
    t: {},
    view: 'idle', // idle | listening | thinking | capture | uploading | confirm | clarify | done | cancelled | error
    configured: false,
    heard: '',
    statusText: '',
    message: '',
    errorCode: '',
    demo: false,
    confirmation: null,
    action: null,
    options: [],
    qrProduct: null,
    voiceLoop: false,
    playing: false,
    keySelection: '',
  },

  onLoad(query) {
    const t = strings();
    // sentence spoken on the home screen ("스티렌정 성분 알려줘"): sent once, as voice input, when the page shows
    this.initialText = query && query.q ? queryText(query.q).slice(0, 1000) : '';
    this.session = sessionId(false);
    this.busy = false;
    this.voiceGeneration = 0;
    this.setData({ t, configured: isServerConfigured(), message: t.agHint });
  },

  onShow() {
    this.hidden = false;
    this.setData({ configured: isServerConfigured() });
    if (this.initialText) {
      const text = this.initialText;
      this.initialText = '';
      if (!this.data.configured) { this.fail('NOT_CONFIGURED', this.data.t.errNotConfigured); return; }
      this.setData({ heard: text });
      return this.send(text, 'voice', { status: 'ok' });
    }
  },

  // clear the previous result before every new action, so an old message is never read as the new outcome
  reset(view, statusText) {
    this.setData({ view, statusText: statusText || '', message: '', errorCode: '', demo: false, options: [],
      qrProduct: null, keySelection: '' });
  },

  fail(code, text) {
    this.setData({ view: 'error', statusText: this.data.t.agFailed, errorCode: code, message: text, confirmation: null });
  },

  toggleVoiceLoop() {
    if (this.data.voiceLoop) return this.stopVoiceLoop();
    if (this.busy || !this.data.configured || !speechAvailable()) return this.talk();
    this.setData({ voiceLoop: true });
    return this.talk(true);
  },

  stopVoiceLoop() {
    this.voiceGeneration++;
    this.setData({ voiceLoop: false, playing: false, statusText: this.data.playing ? '' : this.data.statusText });
    if (this.stopPlayback) { const stop = this.stopPlayback; this.stopPlayback = null; stop(); }
    if (this.stopSpeech) { const stop = this.stopSpeech; this.stopSpeech = null; stop(); }
  },

  async listenAfterReply(message) {
    const generation = ++this.voiceGeneration;
    this.setData({ playing: true, statusText: this.data.t.agPlaying });
    await speakThenListen(message, (stop) => { this.stopPlayback = stop; });
    if (generation !== this.voiceGeneration || this.hidden || !this.data.voiceLoop) return;
    this.stopPlayback = null;
    this.setData({ playing: false });
    return this.talk(true);
  },

  async talk(automatic) {
    const { t } = this.data;
    if (this.busy || this.data.playing) return;
    const handsFree = automatic === true;
    if (!this.data.configured) { this.fail('NOT_CONFIGURED', t.errNotConfigured); return; }
    const previous = { ...this.data };
    this.busy = true;
    this.reset('listening', t.agListening);
    this.setData({ heard: '' });
    let text = '';
    let stt = { status: 'ok' };
    if (!speechAvailable()) {
      stt = { status: 'unavailable', error: 'SPEECH_UNAVAILABLE' };
    } else {
      try {
        text = await recognizeOnce(CONFIG.SPEECH_LANG, 10000, (stop) => { this.stopSpeech = stop; });
        if (!text) stt = { status: 'empty' };
      } catch (error) {
        if (String((error && error.message) || '') === 'SPEECH_CANCELLED') {
          this.stopSpeech = null;
          this.busy = false;
          this.setData({ view: previous.view, statusText: '', message: previous.message || t.agHint,
            options: previous.options, qrProduct: previous.qrProduct });
          return;
        }
        stt = sttStatus(error);
      }
      this.stopSpeech = null;
    }
    this.busy = false;
    if (handsFree && stt.status !== 'ok') {
      this.stopVoiceLoop();
      this.setData({ view: previous.view, statusText: '', message: previous.message || sttText(stt, t),
        options: previous.options, qrProduct: previous.qrProduct });
      return;
    }
    if (stt.status !== 'ok') {
      // shown locally and also logged by the server as STT_* (no model call, never "AI did not understand")
      this.setData({ heard: '' });
      await this.send('', 'voice', stt);
      if (this.data.view === 'error' && !this.data.message) this.fail('STT_' + stt.status.toUpperCase(), sttText(stt, t));
      return;
    }
    this.setData({ heard: text });
    if (transcriptIssue(text) === 'non_korean') {
      if (handsFree) this.stopVoiceLoop();
      this.setData({ view: 'error', statusText: t.agFailed, errorCode: 'STT_NON_KOREAN', message: t.sttNonKorean });
      return;
    }
    await this.send(text, 'voice', { ...stt, autoListen: handsFree });
  },

  // typed/canned input (simulator, tests); same server path as voice
  async sendText(text) {
    if (this.busy) return;
    if (!this.data.configured) { this.fail('NOT_CONFIGURED', this.data.t.errNotConfigured); return; }
    this.setData({ heard: String(text || '') });
    await this.send(String(text || ''), 'text', { status: 'ok' });
  },

  async send(text, inputType, stt) {
    const { t } = this.data;
    this.busy = true;
    this.reset('thinking', t.agThinking);
    const pending = this.data.confirmation;
    const r = await agentClient.chat(this.session, text, inputType, stt, pending && pending.id);
    this.busy = false;
    this.handle(r);
  },

  handle(r) {
    const { t } = this.data;
    if (!r || !r.ok) {
      // the agent answers its own errors with HTTP 200 + status "error"; anything else is transport/auth/server
      if (r && r.data && r.data.status) { this.apply(r.data); return; }
      const e = transportError(r, t);
      this.fail(e.code, e.text);
      return;
    }
    this.apply(r.data);
  },

  apply(d) {
    const { t } = this.data;
    const llm = d.llm || {};
    const demo = Boolean(d.is_demo) || llm.live === false;
    const result = d.result || {};
    const isQr = d.status === 'success' && (d.tools || []).some((tool) => tool.name === 'media.inventory_qr');
    const base = { statusText: statusLabel(d.status, t), message: d.message || '', demo, errorCode: '', options: [],
      qrProduct: isQr ? result.product : null };
    if (d.status === 'confirmation_required' && d.confirmation) {
      this.setData(Object.assign(base, { view: 'confirm', confirmation: d.confirmation, action: null }));
    } else if (d.status === 'action_required' && d.action) {
      this.setData(Object.assign(base, { view: 'capture', action: d.action, confirmation: null }));
    } else if (d.status === 'clarification_required') {
      const c = d.clarification || {};
      this.setData(Object.assign(base, { view: 'clarify', options: (c.options || []).slice(0, 4), confirmation: null }));
    } else if (d.status === 'cancelled') {
      this.setData(Object.assign(base, { view: 'cancelled', confirmation: null, action: null }));
    } else if (d.status === 'error') {
      const e = d.error || {};
      this.setData(Object.assign(base, { view: 'error', errorCode: e.code || 'AGENT_ERROR', confirmation: null }));
    } else {
      this.setData(Object.assign(base, { view: 'done', confirmation: null, action: null }));
    }
    if (this.hidden) return;
    if (this.data.voiceLoop && !isQr && ['success', 'clarification_required'].includes(d.status)) {
      this.listenAfterReply(this.data.message);
    } else if (this.data.message) {
      speakText(this.data.message);
    }
  },

  // action_required -> camera -> (on-device QR decode) -> upload; each stage reports its own failure
  async capture() {
    const { t } = this.data;
    const action = this.data.action;
    if (this.busy || !action) return;
    this.busy = true;
    this.reset('uploading', t.agUploading);
    let photo = null;
    try {
      photo = await capturePhoto(action.camera_mode || 'default');
    } catch (error) {
      this.busy = false;
      this.setData({ view: 'capture', statusText: t.agCapture, errorCode: 'CAMERA_FAILED',
        message: t.agErrCamera + ' (' + String((error && error.message) || error) + ')' });
      return;
    }
    let code = null;
    if (action.purpose === 'inventory_qr') {
      const codes = await detectCodesOnDevice(photo); // null = no on-device decoder: the server decodes the photo
      if (codes && codes.length) code = codes[0];
    }
    try {
      const r = await agentClient.media(this.session, action.purpose, action.action_id, code, code ? null : photo);
      if (!r.ok && !(r.data && r.data.status)) {
        const e = transportError(r, t);
        this.setData({ view: 'capture', statusText: t.agCapture, errorCode: e.code,
          message: (code ? t.agErrCodeLookup : t.errUpload) + ' · ' + e.text });
        return;
      }
      this.handle(r);
    } catch (error) {
      this.setData({ view: 'capture', statusText: t.agCapture, errorCode: 'MEDIA_UPLOAD_FAILED', message: t.errUpload });
    } finally {
      this.busy = false;
    }
  },

  async pick(e) {
    const ds = (e && e.currentTarget && e.currentTarget.dataset) || (e && e.target && e.target.dataset) || e || {};
    const label = ds.label || '';
    if (label) await this.sendText(label);
  },

  openQrStock(action) {
    if (this.busy || !this.data.qrProduct) return;
    const id = encodeURIComponent(this.data.qrProduct.product_id);
    wx.navigateTo({ url: '/pages/inventory/inventory?qrProductId=' + id + '&qrAction=' + action });
  },

  qrUse() { this.openQrStock('use'); },
  qrReceipt() { this.openQrStock('receipt'); },

  async confirm() {
    const { t } = this.data;
    const c = this.data.confirmation;
    if (this.busy || !c) return;
    this.busy = true;
    this.reset('thinking', t.agProcessing);
    const r = await agentClient.confirm(this.session, c.id);
    this.busy = false;
    this.setData({ confirmation: null });
    this.handle(r);
  },

  async cancel() {
    const { t } = this.data;
    if (this.busy) return;
    const c = this.data.confirmation;
    this.busy = true;
    this.reset('thinking', t.agProcessing);
    const r = await agentClient.cancel(this.session, c && c.id);
    this.busy = false;
    this.setData({ confirmation: null, action: null });
    this.handle(r);
  },

  // RV101 touchpad/keys (documented key-up codes, same pattern as the other pages): Up/Down select, Enter runs,
  // Backspace = cancel the pending confirmation / capture, or stop listening. On a confirmation, Cancel is first.
  keyOptions() {
    const { t, view, options, qrProduct, voiceLoop, playing } = this.data;
    if (playing || (view === 'listening' && voiceLoop)) return [[t.agStopVoice, 'stopVoiceLoop']];
    const talk = [[t.agTalk, 'talk'], [voiceLoop ? t.agStopVoice : t.agContinueVoice, 'toggleVoiceLoop'], [t.agNew, 'newChat']];
    if (view === 'confirm') return [[t.agCancelBtn, 'cancel'], [t.agConfirmBtn, 'confirm'], ...talk];
    if (view === 'capture') return [[t.agCaptureBtn, 'capture'], [t.agCancelBtn, 'cancel'], ...talk];
    if (view === 'clarify') return [...options.map((o) => [o.label, 'pick', { label: o.label }]), ...talk];
    if (['thinking', 'uploading', 'listening'].includes(view)) return [];
    return qrProduct ? [[t.qrUse, 'qrUse'], [t.qrReceipt, 'qrReceipt'], ...talk] : talk;
  },

  onKeyUp(event) {
    if (!event) return;
    const { code } = event;
    if (code === 'Backspace') {
      event.preventDefault();
      if (this.data.voiceLoop && (this.stopPlayback || this.stopSpeech)) return this.stopVoiceLoop();
      if (this.stopSpeech) { const stop = this.stopSpeech; this.stopSpeech = null; stop(); return; }
      if (!this.busy && (this.data.view === 'confirm' || this.data.view === 'capture')) return this.cancel();
      return;
    }
    if (!['ArrowUp', 'ArrowDown', 'Enter'].includes(code)) return;
    event.preventDefault();
    if (this.busy && !(this.data.voiceLoop && this.data.view === 'listening')) return;
    const opts = this.keyOptions();
    if (!opts.length) return;
    const view = this.data.view;
    const active = this.keyView === view && this.data.keySelection ? this.keyIndex : 0;
    this.keyIndex = code === 'Enter' ? Math.min(active, opts.length - 1)
      : stepSelection(active, code === 'ArrowUp' ? -1 : 1, opts.length);
    this.keyView = view;
    const [label, method, arg] = opts[this.keyIndex];
    this.setData({ keySelection: label });
    if (code === 'Enter' && acceptEnter(this)) return this[method](arg);
  },

  onHide() { this.hidden = true; this.stopVoiceLoop(); },
  onUnload() { this.onHide(); },

  newChat() {
    if (this.busy) return;
    this.stopVoiceLoop();
    this.session = sessionId(true);
    this.setData({ view: 'idle', heard: '', statusText: '', message: this.data.t.agHint, errorCode: '', demo: false,
      confirmation: null, action: null, options: [], qrProduct: null, keySelection: '' });
  },
};
</script>

<page>
  <view class="screen">
    <text class="title">{{t.agent}}</text>
    <text class="status" ink:if="{{statusText}}">{{statusText}}</text>
    <text class="demo" ink:if="{{demo}}">{{t.agDemo}}</text>
    <text class="heard" ink:if="{{heard}}">{{t.agHeard}}: {{heard}}</text>
    <text class="msg" ink:if="{{message}}">{{message}}</text>
    <text class="code" ink:if="{{errorCode}}">[{{errorCode}}]</text>
    <text class="heard" ink:if="{{keySelection}}">› {{keySelection}}</text>
    <view class="row" ink:if="{{view === 'confirm'}}">
      <button tabindex="1" class="act" bindtap="cancel">{{t.agCancelBtn}}</button>
      <button tabindex="2" class="act" bindtap="confirm">{{t.agConfirmBtn}}</button>
    </view>
    <view class="row" ink:if="{{view === 'capture'}}">
      <button tabindex="1" class="act" bindtap="capture">{{t.agCaptureBtn}}</button>
      <button tabindex="2" class="act" bindtap="cancel">{{t.agCancelBtn}}</button>
    </view>
    <view class="col" ink:if="{{view === 'clarify' && options.length}}">
      <button tabindex="{{10 + index}}" class="act" ink:for="{{options}}" data-label="{{item.label}}" bindtap="pick">{{item.label}}</button>
    </view>
    <view class="row" ink:if="{{qrProduct}}">
      <button tabindex="3" class="act" bindtap="qrUse">{{t.qrUse}}</button>
      <button tabindex="4" class="act" bindtap="qrReceipt">{{t.qrReceipt}}</button>
    </view>
    <view class="row" ink:if="{{view !== 'thinking' && view !== 'uploading' && view !== 'listening' && !playing}}">
      <button tabindex="30" class="item" bindtap="talk">{{t.agTalk}}</button>
      <button tabindex="31" class="act" bindtap="toggleVoiceLoop">{{voiceLoop ? t.agStopVoice : t.agContinueVoice}}</button>
      <button tabindex="32" class="act" bindtap="newChat">{{t.agNew}}</button>
    </view>
    <button class="act" ink:if="{{voiceLoop && (view === 'listening' || playing)}}" bindtap="stopVoiceLoop">{{t.agStopVoice}}</button>
  </view>
</page>

<style>
.screen {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  padding: 12px 16px;
  box-sizing: border-box;
  background-color: #000000;
  gap: 6px;
}
.title {
  color: #40ff5e;
  font-size: 20px;
  line-height: 24px;
  font-weight: 500;
}
.status {
  color: #40ff5e;
  font-family: monospace;
  font-size: 14px;
  line-height: 18px;
}
.demo {
  color: rgba(64, 255, 94, 0.72);
  font-size: 12px;
  line-height: 16px;
  border: 1px solid rgba(64, 255, 94, 0.48);
  padding: 2px 6px;
}
.heard {
  color: rgba(64, 255, 94, 0.48);
  font-size: 12px;
  line-height: 16px;
}
.msg {
  color: rgba(64, 255, 94, 0.88);
  font-size: 16px;
  line-height: 22px;
}
.code {
  color: rgba(64, 255, 94, 0.48);
  font-family: monospace;
  font-size: 11px;
  line-height: 14px;
}
.row {
  display: flex;
  flex-direction: row;
  gap: 10px;
  margin-top: 6px;
}
.col {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.item {
  color: rgba(64, 255, 94, 0.72);
  font-size: 18px;
  line-height: 24px;
  padding: 8px 14px;
  border: 1px solid rgba(64, 255, 94, 0.48);
  border-radius: 6px;
  background-color: #000000;
}
.item:focus {
  color: #40ff5e;
  border: 2px solid #40ff5e;
  background-color: rgba(64, 255, 94, 0.12);
}
.act {
  color: rgba(64, 255, 94, 0.72);
  font-size: 15px;
  line-height: 20px;
  padding: 6px 10px;
  border: 1px solid rgba(64, 255, 94, 0.48);
  border-radius: 4px;
  background-color: #000000;
}
.act:focus {
  color: #40ff5e;
  border: 2px solid #40ff5e;
  background-color: rgba(64, 255, 94, 0.12);
}
</style>
