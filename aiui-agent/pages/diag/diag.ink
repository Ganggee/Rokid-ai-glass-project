<script def>
{
  "navigationBarTitleText": "Device check",
  "description": "On-device checks for the Task 1 device checklist: real connection, camera photo format and size, raw speech transcript, key codes and Korean display. Results are logged on the server as evidence. Never changes stock."
}
</script>

<script setup>
import wx from 'wx';
import { LanguageModel } from 'language-model';
import { request, uploadImage } from '../../lib/api-client.js';
import { checkConnection, connectionText } from '../../lib/connection.js';
import { CONFIG } from '../../lib/config.js';
import { capturePhoto, recognizeOnce, speechAvailable } from '../../lib/device.js';
import { strings } from '../../lib/i18n.js';

const CLIENT = 'aiui-agent diag';

export default {
  data: {
    t: {},
    connText: '',
    connState: 'CHECKING',
    lines: [],
    keyLog: '',
    inputLog: '',
    showSample: false,
    busyText: '',
  },

  onLoad() {
    this.busy = false;
    this.keys = [];
    this.inputs = [];
    this.backArmedAt = 0;
    this.lineSeq = 0;
    this.setData({ t: strings() });
  },

  onShow() {
    return this.checkConn();
  },

  addLine(text) {
    this.lineSeq += 1;
    const lines = [{ id: String(this.lineSeq), text: String(text).slice(0, 90) }].concat(this.data.lines).slice(0, 6);
    this.setData({ lines });
  },

  async report(kind, outcome, detail) {
    const { t } = this.data;
    if (this.data.connState !== 'CONNECTED') return t.diagNotSaved;
    const r = await request('/api/v1/inventory/device-reports', { method: 'POST', json: { kind, outcome, client: CLIENT, detail } });
    return r.ok ? t.diagSaved + ' #' + r.data.id : t.diagNotSaved + ' (' + ((r.error && (r.error.code || r.error.kind)) || '') + ')';
  },

  async checkConn() {
    if (this.busy) return;
    this.busy = true;
    const { t } = this.data;
    const c = await checkConnection();
    this.setData({ connState: c.state, connText: connectionText(c, t) });
    const saved = await this.report('connection', c.state === 'CONNECTED' ? 'ok' : 'fail',
      { state: c.state, host: c.host, latency_ms: c.latencyMs, reason: c.reason || null, server_time: c.serverTime || null });
    this.addLine(t.diagConn + ': ' + c.state + (c.latencyMs !== null ? ' ' + c.latencyMs + 'ms' : '') + ' · ' + saved);
    this.busy = false;
  },

  async checkCamera() {
    const { t } = this.data;
    if (this.busy) return;
    this.busy = true;
    this.setData({ busyText: t.diagCamera + '...' });
    let photo;
    try {
      photo = await capturePhoto('wide'); // interactive call site (tap handler)
    } catch (error) {
      this.busy = false;
      this.setData({ busyText: '' });
      const saved = await this.report('camera', 'fail', { error: String(error && error.message) });
      this.addLine(t.diagCamera + ': ' + t.errCamera + ' (' + String(error && error.message) + ') · ' + saved);
      return;
    }
    this.lastPhoto = photo;
    const bytes = photo.data && photo.data.byteLength ? photo.data.byteLength : 0;
    let line = t.diagCamera + ': ' + photo.mimeType + ' ' + bytes + 'B';
    if (this.data.connState === 'CONNECTED') {
      const r = await uploadImage('/api/v1/inventory/diagnostics/photo', photo, 'diag', {
        'X-Client': CLIENT, 'X-Client-Mime': photo.mimeType, 'X-Client-Bytes': bytes, 'X-Client-Mode': 'wide' });
      if (r.ok) {
        line += ' -> ' + r.data.width + 'x' + r.data.height + ' ' + r.data.server_mime_type
          + (r.data.decoded_codes.length ? ' QR:' + r.data.decoded_codes[0] : '') + ' · ' + t.diagSaved + ' #' + r.data.report_id;
      } else {
        line += ' -> upload ' + ((r.error && (r.error.code || r.error.kind)) || 'fail');
      }
    } else {
      line += ' · ' + t.diagNotSaved;
    }
    this.busy = false;
    this.setData({ busyText: '' });
    this.addLine(line);
  },

  async checkSpeech() {
    const { t } = this.data;
    if (this.busy) return;
    if (!speechAvailable()) {
      const saved = await this.report('speech', 'fail', { error: 'SpeechRecognition unavailable', lang: CONFIG.SPEECH_LANG || '' });
      this.addLine(t.diagSpeech + ': ' + t.noSpeech + ' · ' + saved);
      return;
    }
    this.busy = true;
    this.setData({ busyText: t.listening });
    let text = '';
    let err = '';
    try {
      text = await recognizeOnce(CONFIG.SPEECH_LANG, 10000); // interactive call site
    } catch (error) {
      err = String(error && error.message);
    }
    this.busy = false;
    this.setData({ busyText: '' });
    const saved = await this.report('speech', err ? 'fail' : (text ? 'ok' : 'partial'),
      { transcript: text, length: text.length, lang: CONFIG.SPEECH_LANG || '(host default)', error: err || null });
    this.addLine(t.diagSpeech + ': "' + (text || err || '-') + '" · ' + saved);
  },

  // On-device LanguageModel with an image_url part (apis/ai.md). Whether a data: URL of a captured
  // photo is accepted is NOT documented, so this check records what the device actually does.
  async checkAi() {
    const { t } = this.data;
    if (this.busy) return;
    if (!this.lastPhoto) { this.addLine(t.diagAi + ': ' + t.diagAiNeedPhoto); return; }
    this.busy = true;
    this.setData({ busyText: t.diagAi + '...' });
    const detail = { availability: null, image_prompt: null, error: null };
    try {
      detail.availability = await LanguageModel.availability();
      if (detail.availability === 'available') {
        const url = 'data:' + this.lastPhoto.mimeType + ';base64,' + wx.arrayBufferToBase64(this.lastPhoto.data);
        const session = await LanguageModel.create({});
        const answer = await Promise.race([
          session.prompt([{ role: 'user', content: [
            { type: 'text', text: 'Reply with one word: YES if you can see an image in this message, otherwise NO.' },
            { type: 'image_url', image_url: { url } }] }]),
          new Promise((resolve, reject) => setTimeout(() => reject(new Error('TIMEOUT')), 30000)),
        ]);
        detail.image_prompt = String(answer || '').slice(0, 40);
        try { session.destroy(); } catch (e) { /* ignore */ }
      }
    } catch (error) {
      detail.error = String((error && error.message) || error).slice(0, 80);
    }
    this.busy = false;
    this.setData({ busyText: '' });
    const outcome = detail.error ? 'fail' : (detail.image_prompt ? 'ok' : 'partial');
    const saved = await this.report('ai', outcome, detail);
    this.addLine(t.diagAi + ': ' + (detail.availability || '-') + ' / ' + (detail.image_prompt || detail.error || '-') + ' · ' + saved);
  },

  showDisplay() {
    this.setData({ showSample: true });
  },

  async displayVerdict(ok) {
    const { t } = this.data;
    this.setData({ showSample: false });
    const saved = await this.report('display', ok ? 'ok' : 'fail', { sample: t.diagSample, ui_lang: CONFIG.UI_LANG, qty_font_px: 44 });
    this.addLine(t.diagDisplay + ': ' + (ok ? t.diagLooksOk : t.diagLooksBad) + ' · ' + saved);
  },

  displayOk() { return this.displayVerdict(true); },

  displayBad() { return this.displayVerdict(false); },

  recordInput(text) {
    this.inputs = this.inputs.concat(text).slice(-4);
    this.setData({ inputLog: this.inputs.join(' · ') });
  },

  testTap() { this.recordInput('tap'); },

  onKeyDown(event) {
    if (!event || !event.code) return;
    this.recordInput('DOWN ' + event.code);
    this.keys = this.keys.concat([event.code]).slice(-12);
    this.setData({ keyLog: this.keys.join(' ') });
  },

  onKeyUp(event) {
    if (event && event.code) this.recordInput('UP ' + event.code);
    if (event && event.code === 'Backspace') {
      const now = Date.now();
      if (now - this.backArmedAt > 3000) {
        // first Backspace is recorded and kept on this page; a second one within 3 s goes back normally
        if (event.preventDefault) event.preventDefault();
        this.backArmedAt = now;
        this.addLine(this.data.t.diagPressBackAgain);
      }
    }
  },

  async saveKeys() {
    const { t } = this.data;
    const saved = await this.report('keys', this.keys.length ? 'ok' : 'partial', { codes: this.keys, sequence: this.inputs });
    this.addLine(t.diagKeys + ': ' + (this.keys.join(' ') || '-') + ' · ' + saved);
  },
};
</script>

<page>
  <view class="screen">
    <view class="top">
      <text class="title">{{t.diag}}</text>
      <text class="mode">{{connText}}</text>
    </view>

    <text class="label">{{t.diagKeyHint}}: {{inputLog}}</text>

    <view class="body" ink:if="{{showSample}}">
      <text class="name">{{t.diagSample}}</text>
      <view class="stock">
        <text class="label">{{t.stock}}</text>
        <text class="qty">19</text>
        <text class="unit">ea</text>
      </view>
      <view class="actions">
        <button tabindex="1" class="act primary" bindtap="displayOk">{{t.diagLooksOk}}</button>
        <button tabindex="2" class="act" bindtap="displayBad">{{t.diagLooksBad}}</button>
      </view>
    </view>

    <view class="body" ink:else>
      <view class="actions">
        <button tabindex="3" class="act" bindtap="testTap">{{t.diagTapTest}}</button>
        <button tabindex="4" class="act" bindtap="checkConn">{{t.diagConn}}</button>
        <button tabindex="5" class="act" bindtap="checkCamera">{{t.diagCamera}}</button>
        <button tabindex="6" class="act" bindtap="checkSpeech">{{t.diagSpeech}}</button>
        <button tabindex="7" class="act" bindtap="checkAi">{{t.diagAi}}</button>
        <button tabindex="8" class="act" bindtap="showDisplay">{{t.diagDisplay}}</button>
        <button tabindex="9" class="act" bindtap="saveKeys">{{t.diagKeys}}</button>
      </view>
      <scroll-view class="list" scroll-y="true">
        <text ink:for="{{lines}}" class="line">{{item.text}}</text>
      </scroll-view>
    </view>

    <text class="status" ink:if="{{busyText}}">{{busyText}}</text>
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
.top {
  display: flex;
  flex-direction: row;
  justify-content: space-between;
  align-items: center;
}
.title {
  color: #40ff5e;
  font-size: 16px;
  line-height: 20px;
  font-weight: 500;
}
.mode {
  color: rgba(64, 255, 94, 0.48);
  font-family: monospace;
  font-size: 11px;
  line-height: 14px;
}
.body {
  display: flex;
  flex-direction: column;
  flex: 1;
  gap: 6px;
}
.name {
  color: #40ff5e;
  font-size: 20px;
  line-height: 26px;
  font-weight: 500;
}
.label {
  color: rgba(64, 255, 94, 0.48);
  font-size: 12px;
  line-height: 16px;
}
.stock {
  display: flex;
  flex-direction: row;
  align-items: flex-end;
  gap: 8px;
}
.qty {
  color: #40ff5e;
  font-family: monospace;
  font-size: 44px;
  line-height: 48px;
  font-weight: 500;
}
.unit {
  color: rgba(64, 255, 94, 0.72);
  font-size: 16px;
  line-height: 24px;
}
.list {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.line {
  color: rgba(64, 255, 94, 0.72);
  font-size: 12px;
  line-height: 16px;
}
.actions {
  display: flex;
  flex-direction: row;
  flex-wrap: wrap;
  gap: 6px;
}
.act {
  color: rgba(64, 255, 94, 0.72);
  font-size: 13px;
  line-height: 18px;
  padding: 5px 9px;
  border: 1px solid rgba(64, 255, 94, 0.48);
  border-radius: 4px;
}
.act:focus {
  color: #40ff5e;
  border: 2px solid #40ff5e;
  background-color: rgba(64, 255, 94, 0.12);
}
.primary {
  border: 1px solid rgba(64, 255, 94, 0.72);
}
.status {
  color: #40ff5e;
  font-size: 13px;
  line-height: 18px;
}
</style>
