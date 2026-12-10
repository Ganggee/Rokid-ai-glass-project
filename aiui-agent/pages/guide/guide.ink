<script def>
{
  "navigationBarTitleText": "Device User Guide",
  "description": "Medical-device user guide: choose a product with the touchpad (or say the product and the question on the home screen), then ask by voice or open its registered documents (title, version, contents, page text). Answers come only from registered approved manuals, one step at a time with document, version and page; a broad question first shows the topics the registered material covers. Once a product is chosen, follow-up questions keep it. Not medical advice. Voice commands: next, previous, read again, which page, change product."
}
</script>

<script setup>
import { describeError, isServerConfigured } from '../../lib/api-client.js';
import { CONFIG } from '../../lib/config.js';
import { recognizeOnce, speakText, speechAvailable } from '../../lib/device.js';
import { handleMenuKey, showView } from '../../lib/glass-keys.js';
import { citeLine, docLine, guideClient, hudScreens, parseGuideCommand, reasonText } from '../../lib/guide-client.js';
import { strings } from '../../lib/i18n.js';
import { queryText, transcriptIssue } from '../../lib/voice-router.js';

export default {
  data: {
    t: {},
    // products | product | docs | outline | page | ask(legacy alias of product) | text | busy | answer | source
    // | notanswer | topics | noserver
    view: 'products',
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
    topics: [],
    docs: [],
    docTitle: '',
    sections: [],
    pageTitle: '',
    pageLines: [],
    heardLine: '',
    message: '',
    busyText: '',
    keySelection: '',
  },

  onLoad(query) {
    this.busy = false;
    this.product = null;
    this.result = null;
    this.screens = [];
    this.lastQuestion = '';
    // from the home voice route: "/pages/guide/guide?product=GLIA-STETHOSCOPE&q=글리아 청진기 사용법 알려줘"
    this.initialProduct = query && query.product ? queryText(query.product) : '';
    this.initialQuestion = query && query.q ? queryText(query.q).slice(0, 300) : '';
    this.setData({ t: strings() });
  },

  async onShow() {
    if (!isServerConfigured()) { this.setData({ view: 'noserver' }); return; }
    if (this.product) return;
    await this.loadProducts();
    if (this.initialProduct || this.initialQuestion) {
      const pid = this.initialProduct;
      const q = this.initialQuestion;
      this.initialProduct = '';
      this.initialQuestion = '';
      const p = (this.productList || []).find((x) => x.product_id === pid);
      if (p) this.setProduct(p);
      if (q) return this.ask(q);
      if (p) return this.openProduct();
    }
  },

  // ---------------------------------------------------------------- touchpad (documented key-up codes)
  keyOptions() {
    const { t, view, products, candidates, topics, docs, sections, screenIndex, screenCount } = this.data;
    const rows = (items, method) => items.map((x) => [x.line, method, { id: x.id }]);
    switch (view) {
      case 'products': return rows(products, 'selectProduct');
      case 'product':
      case 'ask': return [[t.gdAskVoice, 'askVoice'], [t.gdOpenDocs, 'openDocs'], [t.gdChangeProduct, 'changeProduct']];
      case 'docs': return [...rows(docs, 'openDoc'), [t.back, 'openProduct']];
      case 'outline': return [...rows(sections, 'openSection'), [t.gdAskVoice, 'askVoice'], [t.gdBackDocs, 'openDocs']];
      case 'page': return [[t.gdNextPage, 'nextPage'], [t.gdPrevPage, 'prevPage'], [t.gdAskAbout, 'askVoice'],
        [t.gdSections, 'backToOutline']];
      case 'text': return [[t.gdAsk, 'askText'], [t.cancel, 'newQuestion']];
      case 'answer': return [...(screenIndex + 1 < screenCount ? [[t.gdNext, 'nextScreen']] : []),
        ...(screenIndex > 0 ? [[t.gdPrev, 'prevScreen']] : []), [t.gdSourceBtn, 'showSource'], [t.gdCommand, 'askVoice'],
        [t.gdRepeat, 'repeat'], [t.gdOpenDocs, 'openDocs'], [t.gdNewQ, 'newQuestion']];
      case 'source': return [[t.back, 'backToAnswer']];
      case 'topics': return [...rows(topics, 'askTopic'), [t.gdAskVoice, 'askVoice'], [t.gdOpenDocs, 'openDocs'],
        [t.gdChangeProduct, 'changeProduct']];
      case 'notanswer': return [...rows(candidates, 'chooseCandidate'), [t.gdNewQ, 'newQuestion'], [t.gdChangeProduct, 'changeProduct']];
      default: return [];
    }
  },

  go(view, patch) { showView(this, view, patch, () => this.keyOptions()); },

  onKeyUp(event) {
    if (!event) return;
    if (event.code === 'Backspace') return this.back(event);
    if (this.busy || this.listening) { if (['ArrowUp', 'ArrowDown', 'Enter'].includes(event.code) && event.preventDefault) event.preventDefault(); return; }
    return handleMenuKey(this, event, this.keyOptions());
  },

  back(event) {
    const v = this.data.view;
    if (v === 'products' || v === 'noserver') return;  // host default: leave the page
    if (event && event.preventDefault) event.preventDefault();
    if (this.stopSpeech) { const stop = this.stopSpeech; this.stopSpeech = null; stop(); return; }
    if (this.busy) return;
    if (v === 'source') this.go('answer');
    else if (v === 'page') this.go('outline');
    else if (v === 'outline') this.go('docs');
    else if (v === 'docs' || v === 'answer' || v === 'text' || v === 'notanswer' || v === 'topics') this.openProduct();
    else if (v === 'product' || v === 'ask') this.changeProduct();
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
    this.go('products', { busyText: '', products, message: t.gdChooseProduct });
  },

  setProduct(p) {
    this.product = p;
    this.setData({ productName: p.name });
  },

  selectProduct(event) {
    const ds = (event && event.currentTarget && event.currentTarget.dataset) || (event && event.target && event.target.dataset) || {};
    const id = (event && event.id) || ds.id;
    const p = (this.productList || []).find((x) => x.product_id === id);
    if (!p) return;
    this.setProduct(p);
    this.setData({ candidates: [], topics: [] });
    if (this.pendingQuestion) {
      const q = this.pendingQuestion;
      this.pendingQuestion = '';
      return this.ask(q);
    }
    return this.openProduct();
  },

  openProduct() {
    if (!this.product) return this.changeProduct();
    const { t } = this.data;
    this.go('product', { busyText: '', message: this.product.has_approved_manual ? t.gdProductHint + ' · ' + t.gdDisclaimer : t.gdNoManual });
  },

  changeProduct() {
    if (this.busy) return;
    this.product = null;
    this.result = null;
    this.setData({ productName: '' });
    return this.loadProducts();
  },

  // ---------------------------------------------------------------- registered documents
  async openDocs() {
    const { t } = this.data;
    if (this.busy || !this.product) return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.loading });
    const r = await guideClient.manuals(this.product.product_id);
    this.busy = false;
    if (!r.ok) { this.go('product', { busyText: '', message: t.gdOffline + ' · ' + describeError(r, t) }); return; }
    const docs = r.data.items.filter((d) => d.status === 'indexed' && (d.approval_status === 'approved' || d.approval_status === 'demo'))
      .map((d) => ({ id: d.id, line: docLine(d) + (d.revision_date ? ' (' + d.revision_date + ')' : '') }));
    this.go('docs', { busyText: '', docs, message: docs.length ? t.gdDocsTitle : t.gdNoDocs });
  },

  async openDoc(event) {
    const { t } = this.data;
    const id = (event && event.id) || (event && event.currentTarget && event.currentTarget.dataset && event.currentTarget.dataset.id);
    if (!id || this.busy) return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.loading });
    const r = await guideClient.outline(id);
    this.busy = false;
    if (!r.ok) { this.go('docs', { busyText: '', message: describeError(r, t) }); return; }
    this.doc = r.data;
    const sections = r.data.sections.map((x, i) => ({ id: String(i), page: x.page, line: 'p.' + x.page + ' ' + x.section }));
    this.go('outline', { busyText: '', docTitle: docLine(r.data.manual), sections, message: t.gdSections });
  },

  openSection(event) {
    const i = Number((event && event.id) || 0);
    const sec = this.data.sections[i];
    if (sec) return this.showPage(sec.page);
  },

  async showPage(page) {
    const { t } = this.data;
    if (!this.doc || this.busy) return;
    this.busy = true;
    const r = await guideClient.page(this.doc.manual.id, page);
    this.busy = false;
    if (!r.ok) { this.setData({ message: describeError(r, t) }); return; }
    this.docPage = page;
    const lines = [];
    r.data.blocks.filter((b) => !b.quarantined).forEach((b) => {
      String(b.text || '').split('\n').map((x) => x.trim()).filter(Boolean).forEach((x) => lines.push(x));
    });
    this.go('page', { pageTitle: docLine(this.doc.manual) + ' p.' + page, message: lines.length ? '' : t.gdPageEmpty,
      pageLines: lines.slice(0, 14).map((line, i) => ({ id: String(i), line })) });
  },

  nextPage() {
    const pages = (this.doc && this.doc.text_pages) || [];
    const next = pages.find((p) => p > this.docPage);
    if (next === undefined) { this.setData({ message: this.data.t.gdEnd }); return; }
    return this.showPage(next);
  },

  prevPage() {
    const pages = ((this.doc && this.doc.text_pages) || []).filter((p) => p < this.docPage);
    if (!pages.length) { this.setData({ message: this.data.t.gdStart }); return; }
    return this.showPage(pages[pages.length - 1]);
  },

  backToOutline() { this.go('outline'); },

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
      text = await recognizeOnce(CONFIG.SPEECH_LANG, 10000, (stop) => { this.stopSpeech = stop; });
    } catch (error) {
      this.setData({ busyText: '', message: t.noSpeech + ' (' + String(error && error.message) + ')' });
      return;
    } finally {
      this.listening = false;
      this.stopSpeech = null;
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
    const { t } = this.data;
    const cmd = parseGuideCommand(text);
    const inAnswer = this.data.view === 'answer' || this.data.view === 'source';
    if (cmd.kind === 'empty') { this.setData({ message: t.noSpeech }); return; }
    if (transcriptIssue(text) === 'non_korean') {
      this.setData({ heardLine: t.heardLabel + ': ' + text, message: t.sttNonKorean });
      return;
    }
    this.setData({ heardLine: t.heardLabel + ': ' + text });
    if (inAnswer && cmd.kind === 'next') return this.nextScreen();
    if (inAnswer && cmd.kind === 'prev') return this.prevScreen();
    if (inAnswer && cmd.kind === 'repeat') return this.repeat();
    if (inAnswer && cmd.kind === 'source') return this.showSource();
    if (this.data.view === 'page' && cmd.kind === 'next') return this.nextPage();
    if (this.data.view === 'page' && cmd.kind === 'prev') return this.prevPage();
    if (cmd.kind === 'product') return this.changeProduct();
    return this.ask(cmd.text || text);
  },

  openText() {
    this.go('text', { draftText: '' });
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

  askTopic(event) {
    const i = Number((event && event.id) || 0);
    const tp = this.data.topics[i];
    if (tp) return this.ask(tp.section);
  },

  async ask(question) {
    const { t } = this.data;
    if (this.busy) return;
    this.busy = true;
    this.lastQuestion = question;
    this.setData({ view: 'busy', busyText: t.gdSearching, message: '' });
    const r = await guideClient.ask(question, this.product ? this.product.product_id : null);
    this.busy = false;
    if (!r.ok) { this.go(this.product ? 'product' : 'products', { busyText: '', message: t.gdOffline + ' · ' + describeError(r, t) }); return; }
    const res = r.data;
    this.result = res;
    // the server resolved the product from the question: keep it so follow-ups need no product name
    if (res.product && (!this.product || this.product.product_id !== res.product.product_id)) {
      const p = (this.productList || []).find((x) => x.product_id === res.product.product_id);
      if (p) this.setProduct(p);
    }
    if (res.reason === 'scope_overview') {
      const topics = (res.topics || []).map((tp, i) => ({ id: String(i), section: tp.section,
        line: tp.section + ' · p.' + tp.page }));
      const first = (res.topics || [])[0];
      this.go('topics', { busyText: '', topics, reasonLine: res.answer,
        message: first ? t.gdSource + ': ' + first.title + ' v' + first.version : '' });
      return;
    }
    if (!res.answerable) {
      const candidates = (res.product_candidates || []).map((p) => ({ id: p.product_id, line: p.name }));
      if (candidates.length) this.pendingQuestion = question;  // re-asked after the wearer picks the product
      const notes = (res.safety_notes || []).map((n) => n.text + ' (' + citeLine(n.citation, t) + ')');
      this.go('notanswer', { busyText: '', reasonLine: reasonText(res, t), candidates,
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
    if (p) this.setProduct(p);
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
    const patch = { busyText: '', screenIndex: idx, screenCount: n, screenTitle: s.title, screenBody: s.body,
      screenCite: citeLine(s.cite, t), message: '' };
    if (this.data.view === 'answer') this.setData(patch);  // keep the highlighted button while stepping
    else this.go('answer', patch);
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
    this.go('source', { sourceLines: lines.map((line, i) => ({ id: String(i), line })) });
  },

  backToAnswer() { this.go('answer'); },

  newQuestion() { this.openProduct(); },
};
</script>

<page>
  <view class="screen">
    <view class="top">
      <text class="title">{{t.guide}}</text>
      <text class="mode">{{productName}}</text>
    </view>
    <text class="label" ink:if="{{keySelection}}">› {{keySelection}}</text>

    <view class="body" ink:if="{{view === 'products'}}">
      <scroll-view class="list" scroll-y="true">
        <button tabindex="{{100 + index}}" ink:for="{{products}}" class="row {{item.line === keySelection ? 'sel' : ''}}" data-id="{{item.id}}" bindtap="selectProduct">{{item.line}}</button>
      </scroll-view>
    </view>

    <view class="body" ink:elif="{{view === 'product' || view === 'ask'}}">
      <text class="line" ink:if="{{heardLine}}">{{heardLine}}</text>
      <view class="actions">
        <button tabindex="1" class="act primary {{keySelection === t.gdAskVoice ? 'sel' : ''}}" bindtap="askVoice">{{t.gdAskVoice}}</button>
        <button tabindex="2" class="act {{keySelection === t.gdOpenDocs ? 'sel' : ''}}" bindtap="openDocs">{{t.gdOpenDocs}}</button>
        <button tabindex="3" class="act" bindtap="openText">{{t.gdAskText}}</button>
        <button tabindex="4" class="act {{keySelection === t.gdChangeProduct ? 'sel' : ''}}" bindtap="changeProduct">{{t.gdChangeProduct}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'docs'}}">
      <scroll-view class="list" scroll-y="true">
        <button tabindex="{{100 + index}}" ink:for="{{docs}}" class="row {{item.line === keySelection ? 'sel' : ''}}" data-id="{{item.id}}" bindtap="openDoc">{{item.line}}</button>
      </scroll-view>
      <view class="actions">
        <button tabindex="5" class="act" bindtap="openProduct">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'outline'}}">
      <text class="label">{{docTitle}}</text>
      <scroll-view class="list" scroll-y="true">
        <button tabindex="{{100 + index}}" ink:for="{{sections}}" class="row {{item.line === keySelection ? 'sel' : ''}}" data-id="{{item.id}}" bindtap="openSection">{{item.line}}</button>
      </scroll-view>
    </view>

    <view class="body" ink:elif="{{view === 'page'}}">
      <text class="label">{{pageTitle}}</text>
      <scroll-view class="list" scroll-y="true">
        <text ink:for="{{pageLines}}" class="line">{{item.line}}</text>
      </scroll-view>
      <view class="actions">
        <button tabindex="6" class="act primary" bindtap="nextPage">{{t.gdNextPage}}</button>
        <button tabindex="7" class="act" bindtap="prevPage">{{t.gdPrevPage}}</button>
        <button tabindex="8" class="act" bindtap="askVoice">{{t.gdAskAbout}}</button>
        <button tabindex="9" class="act" bindtap="backToOutline">{{t.gdSections}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'text'}}">
      <textarea tabindex="10" class="input" value="{{draftText}}" placeholder="{{t.gdQuestionHint}}" maxLength="500" bindinput="onTextInput" />
      <view class="actions">
        <button tabindex="11" class="act primary" bindtap="askText">{{t.gdAsk}}</button>
        <button tabindex="12" class="act" bindtap="newQuestion">{{t.cancel}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'answer'}}">
      <text class="label">{{screenTitle}}</text>
      <text class="name">{{screenBody}}</text>
      <text class="line">{{screenCite}}</text>
      <text class="warn" ink:if="{{warnLine}}">{{warnLine}}</text>
      <text class="line" ink:if="{{demoLine}}">{{demoLine}}</text>
      <view class="actions">
        <button tabindex="13" class="act primary" bindtap="nextScreen">{{t.gdNext}}</button>
        <button tabindex="14" class="act" bindtap="prevScreen">{{t.gdPrev}}</button>
        <button tabindex="15" class="act" bindtap="showSource">{{t.gdSourceBtn}}</button>
        <button tabindex="16" class="act" bindtap="askVoice">{{t.gdCommand}}</button>
        <button tabindex="17" class="act" bindtap="repeat">{{t.gdRepeat}}</button>
        <button tabindex="18" class="act" bindtap="newQuestion">{{t.gdNewQ}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'source'}}">
      <scroll-view class="list" scroll-y="true">
        <text ink:for="{{sourceLines}}" class="line">{{item.line}}</text>
      </scroll-view>
      <view class="actions">
        <button tabindex="19" class="act" bindtap="backToAnswer">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'topics'}}">
      <text class="name">{{reasonLine}}</text>
      <text class="label">{{t.gdScopeTitle}}</text>
      <scroll-view class="list" scroll-y="true">
        <button tabindex="{{100 + index}}" ink:for="{{topics}}" class="row {{item.line === keySelection ? 'sel' : ''}}" data-id="{{item.id}}" bindtap="askTopic">{{item.line}}</button>
      </scroll-view>
    </view>

    <view class="body" ink:elif="{{view === 'notanswer'}}">
      <text class="name">{{reasonLine}}</text>
      <scroll-view class="list" scroll-y="true">
        <button tabindex="{{100 + index}}" ink:for="{{candidates}}" class="row {{item.line === keySelection ? 'sel' : ''}}" data-id="{{item.id}}" bindtap="chooseCandidate">{{item.line}}</button>
        <text ink:for="{{sourceLines}}" class="line">{{item.line}}</text>
      </scroll-view>
      <view class="actions">
        <button tabindex="20" class="act" bindtap="newQuestion">{{t.gdNewQ}}</button>
        <button tabindex="21" class="act" bindtap="changeProduct">{{t.gdChangeProduct}}</button>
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
.sel {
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
