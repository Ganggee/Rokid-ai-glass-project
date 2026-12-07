<script def>
{
  "navigationBarTitleText": "Device User Guide",
  "description": "Medical-device user guide: choose a product, ask by voice or text (e.g. how to connect, what to check before use), and read the answer one step at a time with the manual title, version and page. Answers come only from registered approved manuals; products without an approved manual show 'no approved manual'. Not medical advice. Voice commands: next, previous, read again, which page, change product."
}
</script>

<script setup>
import { describeError, isServerConfigured } from '../../lib/api-client.js';
import { CONFIG } from '../../lib/config.js';
import { recognizeOnce, speakText, speechAvailable } from '../../lib/device.js';
import { citeLine, guideClient, hudScreens, parseGuideCommand, reasonText } from '../../lib/guide-client.js';
import { strings } from '../../lib/i18n.js';

export default {
  data: {
    t: {},
    view: 'products', // products | ask | text | busy | answer | source | notanswer | noserver
    products: [],
    productName: '',
    draftText: '',
    answerLine: '',
    screenIndex: 0,
    screenCount: 0,
    screenTitle: '',
    screenBody: '',
    screenCite: '',
    demoLine: '',
    warnLine: '',
    sourceLines: [],
    reasonLine: '',
    candidates: [],
    message: '',
    busyText: '',
  },

  onLoad() {
    this.busy = false;
    this.product = null;
    this.result = null;
    this.screens = [];
    this.lastQuestion = '';
    this.setData({ t: strings() });
  },

  async onShow() {
    if (!isServerConfigured()) { this.setData({ view: 'noserver' }); return; }
    if (!this.product) return this.loadProducts();
  },

  onKeyUp(event) {
    if (!event || event.code !== 'Backspace') return;
    const v = this.data.view;
    if (v === 'products' || v === 'noserver') return;
    if (event.preventDefault) event.preventDefault();
    if (v === 'source') this.setData({ view: 'answer' });
    else if (v === 'answer' || v === 'text' || v === 'notanswer') this.setData({ view: 'ask', message: '' });
    else if (v === 'ask') this.changeProduct();
  },

  // ---------------------------------------------------------------- products
  async loadProducts() {
    const { t } = this.data;
    this.setData({ view: 'busy', busyText: t.loading });
    const r = await guideClient.products();
    if (!r.ok) { this.setData({ view: 'noserver', busyText: '', message: describeError(r, t) }); return; }
    this.productList = r.data.items;
    const products = r.data.items.map((p) => ({ id: p.product_id,
      line: p.name + ' · ' + (p.has_approved_manual ? (p.is_demo ? t.gdDemo : t.gdDocs + ' ' + p.manuals.length) : t.gdNoDoc) }));
    this.setData({ view: 'products', busyText: '', products, message: t.gdChooseProduct });
  },

  selectProduct(event) {
    const ds = (event && event.currentTarget && event.currentTarget.dataset) || (event && event.target && event.target.dataset) || {};
    const id = (event && event.id) || ds.id;
    const p = (this.productList || []).find((x) => x.product_id === id);
    if (!p) return;
    this.product = p;
    this.setData({ view: 'ask', productName: p.name, message: p.has_approved_manual ? this.data.t.gdDisclaimer : this.data.t.gdNoManual,
      candidates: [] });
    if (this.pendingQuestion) {
      const q = this.pendingQuestion;
      this.pendingQuestion = '';
      return this.ask(q);
    }
  },

  changeProduct() {
    if (this.busy) return;
    this.product = null;
    this.result = null;
    return this.loadProducts();
  },

  // ---------------------------------------------------------------- asking
  async askVoice() {
    const { t } = this.data;
    if (this.busy || this.listening) return;
    if (!speechAvailable()) { this.setData({ message: t.noSpeech + ' · ' + t.gdAskText }); return; }
    const view = this.data.view;
    this.listening = true;
    this.setData({ busyText: t.listening, message: '' });
    let text = '';
    try {
      text = await recognizeOnce(CONFIG.SPEECH_LANG, 10000);
    } catch (error) {
      this.setData({ busyText: '', message: t.noSpeech + ' (' + String(error && error.message) + ')' });
      return;
    } finally {
      this.listening = false;
    }
    if (this.data.view !== view) {
      this.setData({ busyText: '' });
      return;
    }
    this.setData({ busyText: '' });
    return this.handleSpeech(text);
  },

  // Also used for typed commands in the Simulator and by tests.
  handleSpeech(text) {
    const cmd = parseGuideCommand(text);
    const inAnswer = this.data.view === 'answer' || this.data.view === 'source';
    if (cmd.kind === 'empty') { this.setData({ message: this.data.t.noSpeech }); return; }
    if (inAnswer && cmd.kind === 'next') return this.nextScreen();
    if (inAnswer && cmd.kind === 'prev') return this.prevScreen();
    if (inAnswer && cmd.kind === 'repeat') return this.repeat();
    if (inAnswer && cmd.kind === 'source') return this.showSource();
    if (cmd.kind === 'product') return this.changeProduct();
    return this.ask(cmd.text || text);
  },

  openText() {
    this.setData({ view: 'text', draftText: '' });
  },

  onTextInput(event) {
    const v = event && event.detail ? event.detail.value : '';
    this.setData({ draftText: String(v || '').slice(0, 500) });
  },

  askText() {
    const q = (this.data.draftText || '').trim();
    if (!q) return;
    return this.ask(q);
  },

  async ask(question) {
    const { t } = this.data;
    if (this.busy) return;
    this.busy = true;
    this.lastQuestion = question;
    this.setData({ view: 'busy', busyText: t.gdSearching, message: '' });
    const r = await guideClient.ask(question, this.product ? this.product.product_id : null);
    this.busy = false;
    if (!r.ok) { this.setData({ view: 'ask', busyText: '', message: t.gdOffline + ' · ' + describeError(r, t) }); return; }
    const res = r.data;
    this.result = res;
    if (!res.answerable) {
      const candidates = (res.product_candidates || []).map((p) => ({ id: p.product_id, line: p.name }));
      if (candidates.length) this.pendingQuestion = question;  // re-asked after the wearer picks the product
      const notes = (res.safety_notes || []).map((n) => n.text + ' (' + citeLine(n.citation, t) + ')');
      this.setData({ view: 'notanswer', busyText: '', reasonLine: reasonText(res, t), candidates,
        sourceLines: notes.map((line, i) => ({ id: String(i), line })) });
      return;
    }
    this.screens = hudScreens(res, t);
    this.setData({ answerLine: res.answer, demoLine: res.is_demo ? t.gdNotVerified : '',
      warnLine: (res.other_sources || []).length ? t.gdOtherDoc : '' });
    this.showScreen(0);
  },

  chooseCandidate(event) {
    const ds = (event && event.currentTarget && event.currentTarget.dataset) || (event && event.target && event.target.dataset) || {};
    const id = (event && event.id) || ds.id;
    const p = (this.productList || []).find((x) => x.product_id === id);
    if (p) { this.product = p; this.setData({ productName: p.name }); }
    const q = this.pendingQuestion || this.lastQuestion;
    this.pendingQuestion = '';
    if (q) return this.ask(q);
  },

  // ---------------------------------------------------------------- answer screens (one step per screen)
  showScreen(i) {
    const { t } = this.data;
    const n = this.screens.length;
    const idx = Math.max(0, Math.min(i, n - 1));
    const s = this.screens[idx];
    this.setData({ view: 'answer', busyText: '', screenIndex: idx, screenCount: n, screenTitle: s.title, screenBody: s.body,
      screenCite: citeLine(s.cite, t), message: '' });
  },

  nextScreen() {
    if (this.data.screenIndex + 1 >= this.data.screenCount) { this.setData({ message: this.data.t.gdEnd }); return; }
    this.showScreen(this.data.screenIndex + 1);
  },

  prevScreen() {
    if (this.data.screenIndex === 0) { this.setData({ message: this.data.t.gdStart }); return; }
    this.showScreen(this.data.screenIndex - 1);
  },

  repeat() {
    const text = this.data.screenTitle + '. ' + this.data.screenBody;
    if (!speakText(text)) this.setData({ message: this.data.t.ttsUnavailable });
  },

  showSource() {
    const { t } = this.data;
    const res = this.result || {};
    const lines = (res.citations || []).map((c) => citeLine(c, t) + ' · ' + (c.section || ''));
    const cur = this.screens[this.data.screenIndex];
    if (cur && cur.cite && cur.cite.excerpt) lines.unshift('"' + cur.cite.excerpt.replace(/\s+/g, ' ').slice(0, 120) + '"');
    (res.other_sources || []).forEach((c) => lines.push(t.gdOtherDoc + ': ' + citeLine(c, t)));
    this.setData({ view: 'source', sourceLines: lines.map((line, i) => ({ id: String(i), line })) });
  },

  backToAnswer() { this.setData({ view: 'answer' }); },

  newQuestion() { this.setData({ view: 'ask', message: '' }); },
};
</script>

<page>
  <view class="screen">
    <view class="top">
      <text class="title">{{t.guide}}</text>
      <text class="mode">{{productName}}</text>
    </view>

    <view class="body" ink:if="{{view === 'products'}}">
      <scroll-view class="list" scroll-y="true">
        <button tabindex="{{100 + index}}" ink:for="{{products}}" class="row" data-id="{{item.id}}" bindtap="selectProduct">{{item.line}}</button>
      </scroll-view>
    </view>

    <view class="body" ink:elif="{{view === 'ask'}}">
      <view class="actions">
        <button tabindex="1" class="act primary" bindtap="askVoice">{{t.gdAskVoice}}</button>
        <button tabindex="2" class="act" bindtap="openText">{{t.gdAskText}}</button>
        <button tabindex="3" class="act" bindtap="changeProduct">{{t.gdChangeProduct}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'text'}}">
      <textarea tabindex="4" class="input" value="{{draftText}}" placeholder="{{t.gdQuestionHint}}" maxLength="500" bindinput="onTextInput" />
      <view class="actions">
        <button tabindex="5" class="act primary" bindtap="askText">{{t.gdAsk}}</button>
        <button tabindex="6" class="act" bindtap="newQuestion">{{t.cancel}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'answer'}}">
      <text class="label">{{screenTitle}}</text>
      <text class="name">{{screenBody}}</text>
      <text class="line">{{screenCite}}</text>
      <text class="warn" ink:if="{{warnLine}}">{{warnLine}}</text>
      <text class="line" ink:if="{{demoLine}}">{{demoLine}}</text>
      <view class="actions">
        <button tabindex="7" class="act primary" bindtap="nextScreen">{{t.gdNext}}</button>
        <button tabindex="8" class="act" bindtap="prevScreen">{{t.gdPrev}}</button>
        <button tabindex="9" class="act" bindtap="repeat">{{t.gdRepeat}}</button>
        <button tabindex="10" class="act" bindtap="showSource">{{t.gdSourceBtn}}</button>
        <button tabindex="11" class="act" bindtap="askVoice">{{t.gdCommand}}</button>
        <button tabindex="12" class="act" bindtap="newQuestion">{{t.gdNewQ}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'source'}}">
      <scroll-view class="list" scroll-y="true">
        <text ink:for="{{sourceLines}}" class="line">{{item.line}}</text>
      </scroll-view>
      <view class="actions">
        <button tabindex="13" class="act" bindtap="backToAnswer">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'notanswer'}}">
      <text class="name">{{reasonLine}}</text>
      <scroll-view class="list" scroll-y="true">
        <button tabindex="{{100 + index}}" ink:for="{{candidates}}" class="row" data-id="{{item.id}}" bindtap="chooseCandidate">{{item.line}}</button>
        <text ink:for="{{sourceLines}}" class="line">{{item.line}}</text>
      </scroll-view>
      <view class="actions">
        <button tabindex="14" class="act" bindtap="newQuestion">{{t.gdNewQ}}</button>
        <button tabindex="15" class="act" bindtap="changeProduct">{{t.gdChangeProduct}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'noserver'}}">
      <text class="name">{{t.gdOffline}}</text>
      <text class="line">{{t.errNotConfigured}}</text>
    </view>

    <view class="body" ink:else>
      <text class="name">{{busyText}}</text>
    </view>

    <text class="status" ink:if="{{busyText && view !== 'busy'}}">{{busyText}}</text>
    <text class="status" ink:if="{{message}}">{{message}}</text>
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
  font-size: 17px;
  line-height: 22px;
  font-weight: 500;
}
.list {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.row {
  color: rgba(64, 255, 94, 0.72);
  font-size: 13px;
  line-height: 18px;
  padding: 4px 8px;
  border: 1px solid rgba(64, 255, 94, 0.24);
  border-radius: 4px;
  text-align: left;
}
.row:focus {
  color: #40ff5e;
  border: 2px solid #40ff5e;
  background-color: rgba(64, 255, 94, 0.12);
}
.line {
  color: rgba(64, 255, 94, 0.72);
  font-size: 13px;
  line-height: 18px;
}
.actions {
  display: flex;
  flex-direction: row;
  flex-wrap: wrap;
  gap: 6px;
}
.act {
  color: rgba(64, 255, 94, 0.72);
  font-size: 14px;
  line-height: 18px;
  padding: 6px 10px;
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
.label {
  color: rgba(64, 255, 94, 0.72);
  font-size: 12px;
  line-height: 16px;
}
.input {
  color: #40ff5e;
  font-size: 14px;
  line-height: 20px;
  min-height: 80px;
  padding: 6px;
  border: 1px solid rgba(64, 255, 94, 0.48);
  border-radius: 4px;
  background-color: #000000;
}
.warn {
  color: #ffd27a;
  font-size: 12px;
  line-height: 16px;
}
.status {
  color: #40ff5e;
  font-size: 13px;
  line-height: 18px;
}
</style>
