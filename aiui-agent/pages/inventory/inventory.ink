<script def>
{
  "navigationBarTitleText": "Inventory",
  "description": "Find a product (list, QR/barcode photo, product photo, voice), show its stock and record use after an explicit confirmation. Stock persists on the server (SERVER mode) or in device storage (LOCAL DEMO mode). The header shows the real connection state; use is blocked while the server is not reachable, and each operation ends as done, failed (no change) or uncertain (check status)."
}
</script>

<script setup>
import wx from 'wx';
import { describeError, uploadImage } from '../../lib/api-client.js';
import { checkConnection, connectionText, excelText } from '../../lib/connection.js';
import { diffText, parseCount, statusLine } from '../../lib/count.js';
import { parseCommand } from '../../lib/command-parser.js';
import { capturePhoto, detectCodesOnDevice, recognizeOnce, speechAvailable } from '../../lib/device.js';
import { CONFIG } from '../../lib/config.js';
import { strings } from '../../lib/i18n.js';
import { newIdempotencyKey } from '../../lib/ids.js';
import {
  clearPending, confirmedUse, inventoryBackend, loadPending, reconcilePending,
} from '../../lib/inventory-client.js';

function shortTime(iso) {
  const s = String(iso || '');
  return s.length >= 16 ? s.slice(5, 16).replace('T', ' ') : s;
}

// Which step failed, so an upload/network failure is never reported as a camera failure (audit #4).
function stageError(stage, t) {
  if (stage === 'camera') return t.errCamera;
  if (stage === 'decode') return t.errDecode;
  return t.errUpload;
}

// Server evidence -> short reason: unmapped code value, OCR unavailable, image AI off (audit #6).
function resolveReason(data, t) {
  const ev = (data && data.evidence) || [];
  const parts = [];
  ev.forEach((e) => {
    if ((e.method === 'qr' || e.method === 'barcode') && !e.mapped) parts.push(t.codeUnmapped + ' ' + String(e.raw_value || '').slice(0, 20));
    else if (e.method === 'ocr' && e.status) parts.push(t.ocrOff);
    else if (e.method === 'vision' && e.available === false) parts.push(t.visionOff);
    else if (e.method === 'vision' && e.error) parts.push(t.visionErr + ' ' + e.error);
  });
  if (!parts.length && ev.length === 1 && ev[0].method === 'qr' && !ev[0].raw_value) parts.push(t.noCode);
  return parts.length ? ' (' + parts.join(', ') + ')' : '';
}

export default {
  data: {
    t: {},
    mode: 'LOCAL',
    modeText: '',
    view: 'list', // list | detail | confirm | busy | pending | candidates | history | count | countConfirm | countPending
    products: [],
    product: null,
    quantity: 1,
    message: '',
    busyText: '',
    candidates: [],
    candidateTitle: '',
    history: [],
    pendingText: '',
    lastHeard: '',
    connState: 'CHECKING',
    opStatus: '', // '' | done | failed | uncertain
    opText: '',
    excelLine: '',
    statusLine: '',
    countQty: 0,
    countExpected: 0,
    countDiff: '0',
  },

  onLoad() {
    const t = strings();
    this.backend = inventoryBackend();
    this.busy = false;
    this.pendingKey = '';
    this.setData({ t, mode: this.backend.mode, modeText: t.connChecking });
  },

  onShow() {
    return this.boot();
  },

  async boot() {
    const c = await this.refreshConnection();
    if (this.backend.mode === 'SERVER' && c.state !== 'CONNECTED') {
      // never reconcile or write while the server is unreachable; show the journal as uncertain
      if (loadPending()) this.setData({ view: 'pending', pendingText: this.data.t.uncertain });
      await this.loadProducts();
      return;
    }
    await this.recoverPending();
    await this.loadProducts();
  },

  // ---------------------------------------------------------------- connection badge
  async refreshConnection() {
    const { t } = this.data;
    const c = await checkConnection();
    this.conn = c;
    this.setData({ connState: c.state, modeText: connectionText(c, t) });
    return c;
  },

  async recheck() {
    if (this.busy) return;
    this.busy = true;
    const c = await this.refreshConnection();
    this.busy = false;
    if (this.backend.mode === 'SERVER' && c.state === 'CONNECTED') {
      this.setData({ message: '' });
      await this.recoverPending(); // automatic recovery of an uncertain operation once the server is back
    }
    await this.loadProducts();
  },

  // Documented Page lifecycle (events.md "Network Status"). 'online' does not prove the server is
  // reachable, so it only triggers a real re-check; 'offline' flips the badge at once (no request).
  onNetworkStatus(event) {
    if (this.backend.mode !== 'SERVER' || !event) return;
    if (event.online === false || event.status === 'offline') {
      const c = { state: 'OFFLINE', reason: 'NETWORK_OFFLINE', checkedAt: new Date().toISOString(), host: (this.conn && this.conn.host) || '', latencyMs: null };
      this.conn = c;
      this.setData({ connState: 'OFFLINE', modeText: connectionText(c, this.data.t) });
      return;
    }
    return this.recheck();
  },

  openDiag() {
    wx.navigateTo({ url: '/pages/diag/diag', fail: (res) => this.setData({ message: (res && res.errMsg) || 'navigate failed' }) });
  },

  serverUnavailable() {
    return this.backend.mode === 'SERVER' && this.data.connState !== 'CONNECTED';
  },

  // Excel mirror status after a successful change (server-side export runs asynchronously).
  async checkExcel(attempts) {
    const { t } = this.data;
    if (this.backend.mode !== 'SERVER') { this.setData({ excelLine: '' }); return; }
    this.setData({ excelLine: t.excelChecking });
    for (let i = 0; i < (attempts || 3); i++) {
      const c = await checkConnection();
      if (c.state !== 'CONNECTED') { this.setData({ excelLine: t.excelAttention + ': ' + connectionText(c, t) }); return; }
      const line = excelText(c.excel, t);
      this.setData({ excelLine: line });
      if (!c.excel || !c.excel.enabled || !c.excel.pending_export) return;
      await new Promise((resolve) => setTimeout(resolve, 1500));
    }
  },

  // ---------------------------------------------------------------- data loading
  async loadProducts() {
    const { t } = this.data;
    this.setData({ busyText: t.loading });
    const r = await this.backend.list();
    if (r.ok) {
      this.setData({ products: r.data.items, busyText: '' });
      if (this.data.product) {
        const fresh = r.data.items.find((p) => p.product_id === this.data.product.product_id);
        if (fresh) this.setData({ product: fresh });
      }
      return;
    }
    const cache = this.backend.cached ? this.backend.cached() : null;
    this.setData({
      busyText: '',
      products: cache ? cache.items : [],
      message: describeError(r, t) + (cache ? ' / ' + t.cached : ''),
    });
  },

  async recoverPending() {
    const { t } = this.data;
    if (!loadPending()) return;
    const result = await reconcilePending(this.backend);
    if (result.state === 'applied') {
      this.setData({ message: t.recovered + ': ' + result.product.product_name + ' ' + result.product.stock_qty + ' ' + result.product.unit });
    } else if (result.state === 'not_applied') {
      this.pendingKey = result.op.key;
      this.setData({ view: 'pending', quantity: result.op.quantity, pendingText: t.notApplied + ': ' + result.op.productId + ' x' + result.op.quantity,
        product: { product_id: result.op.productId, product_name: result.op.productId, stock_qty: '-', unit: '' } });
    } else if (result.state === 'unknown') {
      this.pendingKey = result.op.key;
      this.setData({ view: 'pending', pendingText: t.uncertain, message: describeError(result, t) });
    }
  },

  // ---------------------------------------------------------------- navigation
  selectProduct(event) {
    const id = (event && event.id) || (event && event.currentTarget && event.currentTarget.dataset && event.currentTarget.dataset.id)
      || (event && event.target && event.target.dataset && event.target.dataset.id);
    const fromCandidates = this.data.view === 'candidates' ? this.data.candidates.find((p) => p.product_id === id) : null;
    const product = fromCandidates || this.data.products.find((p) => p.product_id === id);
    if (!product) return;
    if (fromCandidates) this.sendFeedback(this.candidateSource || 'ocr', 'selected', id);
    this.showProduct(product);
  },

  async showProduct(product) {
    this.setData({ view: 'detail', product, message: '', candidates: [], statusLine: '' });
    const r = await this.backend.get(product.product_id);
    if (r.ok) this.setData({ product: r.data });
    await this.loadStatusLine(product.product_id);
  },

  // low stock / expiry line (SERVER only; LOCAL DEMO has no thresholds)
  async loadStatusLine(productId) {
    if (this.backend.mode !== 'SERVER' || !this.backend.productStatus) return;
    const st = await this.backend.productStatus(productId);
    if (st.ok && this.data.product && this.data.product.product_id === productId) {
      this.setData({ statusLine: statusLine(st.data, this.data.t) });
    }
  },

  goBack() {
    if (this.busy) return;
    this.setData({ view: 'list', message: '', candidates: [], opText: '', opStatus: '' });
    return this.loadProducts();
  },

  onKeyUp(event) {
    if (event && event.code === 'Backspace' && this.data.view !== 'list') {
      if (event.preventDefault) event.preventDefault();
      const v = this.data.view;
      if (v === 'confirm') this.cancelUse();
      else if (v === 'countConfirm') this.cancelCountApply();
      else if (v === 'count') this.cancelCount();
      else if (v !== 'countPending') this.goBack();
    }
  },

  // ---------------------------------------------------------------- use flow
  askUse(quantity) {
    if (!this.data.product || this.busy) return;
    if (this.serverUnavailable()) {
      this.setData({ opStatus: 'failed', opText: this.data.t.offlineBlocked, message: this.data.t.offlineBlocked });
      return;
    }
    const q = typeof quantity === 'number' && quantity > 0 ? quantity : 1;
    this.pendingKey = newIdempotencyKey('use'); // one key per confirmation screen: double taps reuse it
    this.setData({ view: 'confirm', quantity: q, message: '', opStatus: '', opText: '', excelLine: '' });
  },

  askUseOne() {
    this.askUse(1);
  },

  cancelUse() {
    if (this.busy) return;
    this.pendingKey = '';
    this.setData({ view: 'detail', message: this.data.t.cancelled });
  },

  async confirmUse() {
    const { t, product, quantity } = this.data;
    if (this.busy || !product || this.data.view !== 'confirm') return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.saving });
    const r = await confirmedUse(this.backend, product.product_id, quantity, this.pendingKey);
    this.busy = false;
    if (r.ok) {
      const p = r.data.product;
      this.pendingKey = '';
      const where = this.backend.mode === 'SERVER' ? t.serverSaved : t.connLocal;
      this.setData({ view: 'detail', product: p, busyText: '', message: t.done + ': ' + p.stock_qty + ' ' + p.unit + ' ' + t.remaining,
        opStatus: 'done', opText: t.opDone + ' · ' + where });
      await this.loadProducts();
      await this.checkExcel(3);
      return;
    }
    if (r.uncertain) {
      this.setData({ view: 'pending', busyText: '', pendingText: t.uncertain, message: describeError(r, t),
        opStatus: 'uncertain', opText: t.opUncertain + ' · ' + t.checkStatus });
      await this.refreshConnection();
      return;
    }
    this.pendingKey = '';
    const reason = (r.error && r.error.kind === 'STORAGE') ? t.errStorage : describeError(r, t);
    this.setData({ view: 'detail', busyText: '', message: reason, opStatus: 'failed', opText: t.opFailed + ' · ' + reason });
  },

  async checkPending() {
    const { t } = this.data;
    if (this.busy) return;
    this.busy = true;
    this.setData({ busyText: t.loading });
    const result = await reconcilePending(this.backend);
    this.busy = false;
    if (result.state === 'applied') {
      this.setData({ view: 'detail', product: result.product, busyText: '', message: t.recovered + ': ' + result.product.stock_qty + ' ' + result.product.unit,
        opStatus: 'done', opText: t.opDone + ' · ' + t.serverSaved });
    } else if (result.state === 'not_applied') {
      this.setData({ busyText: '', pendingText: t.notApplied });
    } else if (result.state === 'none') {
      this.setData({ view: 'list', busyText: '' });
    } else {
      this.setData({ busyText: '', message: describeError(result, t) });
    }
  },

  async retryPending() {
    const op = loadPending();
    if (!op || this.busy) return;
    this.pendingKey = op.key; // SAME key: the server applies it at most once
    this.setData({ view: 'confirm', quantity: op.quantity,
      product: this.data.products.find((p) => p.product_id === op.productId) || this.data.product });
  },

  discardPending() {
    clearPending();
    this.pendingKey = '';
    return this.goBack();
  },

  // ---------------------------------------------------------------- stock count (Task 1 P1-C)
  // counted -> difference -> explicit confirm -> ONE adjust transaction on the server.
  // expected = stock shown when counting started; if it changed meanwhile the server refuses (409)
  // and the HUD shows the new difference instead of overwriting a use it did not see.
  startCount() {
    const { t, product } = this.data;
    if (!product || this.busy) return;
    if (this.backend.mode !== 'SERVER' || !this.backend.stockCount) { this.setData({ message: t.countNeedServer }); return; }
    if (this.serverUnavailable()) { this.setData({ opStatus: 'failed', opText: t.offlineBlocked, message: t.offlineBlocked }); return; }
    this.countKey = '';
    this.setData({ view: 'count', countQty: product.stock_qty, countExpected: product.stock_qty, countDiff: '0',
      message: '', opStatus: '', opText: '', excelLine: '' });
  },

  setCount(n) {
    const q = Math.max(0, Math.min(1000000, n));
    this.setData({ countQty: q, countDiff: diffText(q, this.data.countExpected) });
  },
  countPlus1() { this.setCount(this.data.countQty + 1); },
  countMinus1() { this.setCount(this.data.countQty - 1); },
  countPlus10() { this.setCount(this.data.countQty + 10); },
  countMinus10() { this.setCount(this.data.countQty - 10); },

  cancelCount() {
    if (this.busy) return;
    this.countKey = '';
    this.setData({ view: 'detail', message: this.data.t.cancelled });
  },

  askCountApply() {
    const { t, countQty, countExpected } = this.data;
    if (this.busy) return;
    if (countQty === countExpected) { this.setData({ view: 'detail', message: t.countNoChange }); return; }
    if (this.serverUnavailable()) { this.setData({ opStatus: 'failed', opText: t.offlineBlocked, message: t.offlineBlocked }); return; }
    this.countKey = newIdempotencyKey('cnt'); // one key per confirmation screen: double taps reuse it
    this.setData({ view: 'countConfirm', message: '' });
  },

  cancelCountApply() {
    if (this.busy) return;
    this.countKey = '';
    this.setData({ view: 'count', message: this.data.t.cancelled });
  },

  async confirmCount() {
    const { t, product, countQty, countExpected } = this.data;
    if (this.busy || !product || this.data.view !== 'countConfirm' || !this.countKey) return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.saving });
    const r = await this.backend.stockCount(product.product_id, countQty, countExpected, this.countKey);
    this.busy = false;
    return this.afterCount(r);
  },

  async afterCount(r) {
    const { t } = this.data;
    if (r.ok) {
      this.countKey = '';
      const p = r.data.product;
      const msg = r.data.status === 'no_change' ? t.countNoChange
        : t.countDone + ': ' + (r.data.diff > 0 ? '+' : '') + r.data.diff + ' -> ' + p.stock_qty + ' ' + p.unit;
      this.setData({ view: 'detail', product: p, busyText: '', message: msg, opStatus: 'done', opText: t.opDone + ' · ' + t.serverSaved + ' · ' + msg });
      await this.loadProducts();
      await this.loadStatusLine(p.product_id);
      if (r.data.status !== 'no_change') await this.checkExcel(3);
      return;
    }
    const kind = r.error && r.error.kind;
    if (kind === 'NETWORK' || kind === 'TIMEOUT' || kind === 'BAD_RESPONSE' || r.status >= 500) {
      // keep the key: "check status" asks the server, "retry" resends the SAME key (applied at most once)
      this.setData({ view: 'countPending', busyText: '', pendingText: t.countUncertain, message: describeError(r, t),
        opStatus: 'uncertain', opText: t.opUncertain + ' · ' + t.checkStatus });
      await this.refreshConnection();
      return;
    }
    this.countKey = '';
    if (r.error && r.error.code === 'STOCK_CHANGED_SINCE_VIEW' && r.error.details) {
      const now = r.error.details.stock_qty;
      this.setData({ view: 'count', busyText: '', countExpected: now, countDiff: diffText(this.data.countQty, now),
        product: Object.assign({}, this.data.product, { stock_qty: now }),
        message: t.countStockChanged + ' (' + t.stock + ' ' + now + ')', opStatus: 'failed', opText: t.opFailed + ' · ' + t.countStockChanged });
      return;
    }
    const reason = describeError(r, t);
    this.setData({ view: 'count', busyText: '', message: reason, opStatus: 'failed', opText: t.opFailed + ' · ' + reason });
  },

  async checkCountStatus() {
    const { t } = this.data;
    if (this.busy || !this.countKey) return;
    this.busy = true;
    const s = await this.backend.operationStatus(this.countKey);
    this.busy = false;
    if (!s.ok) { this.setData({ message: describeError(s, t) }); return; }
    if (s.data.applied) {
      return this.afterCount({ ok: true, data: { status: 'adjusted', diff: s.data.transaction.quantity_delta, product: s.data.product } });
    }
    this.setData({ pendingText: t.notApplied, message: t.notApplied });
  },

  async retryCount() {
    if (!this.countKey || this.busy) return;
    this.setData({ view: 'countConfirm' });
    return this.confirmCount();
  },

  leaveCountPending() {
    this.countKey = '';
    return this.goBack();
  },

  async countVoice() {
    const { t } = this.data;
    if (this.busy) return;
    if (!speechAvailable()) { this.setData({ message: t.noSpeech }); return; }
    this.setData({ message: t.countVoiceHint });
    let text = '';
    try {
      text = await recognizeOnce(CONFIG.SPEECH_LANG, 8000);
    } catch (error) {
      this.setData({ message: t.noSpeech + ' (' + String(error && error.message) + ')' });
      return;
    }
    return this.handleCountText(text);
  },

  // Also used for typed text in the Simulator and by tests. Never applies anything by itself.
  handleCountText(text) {
    const { t } = this.data;
    const n = parseCount(text);
    if (n === null) { this.setData({ lastHeard: text, message: t.heard + ': ' + text + ' / ' + t.unrecognized }); return; }
    this.setCount(n);
    this.setData({ lastHeard: text, message: t.heard + ': ' + text });
  },

  // ---------------------------------------------------------------- history
  async showHistory() {
    const { t, product } = this.data;
    this.setData({ view: 'history', busyText: t.loading, history: [] });
    const r = await this.backend.transactions(product ? product.product_id : null);
    if (!r.ok) {
      this.setData({ busyText: '', message: describeError(r, t) });
      return;
    }
    const history = r.data.items.slice(0, 8).map((x) => ({
      id: String(x.id),
      line: shortTime(x.created_at) + '  ' + x.product_id.slice(0, 14) + '  ' + (x.quantity_delta > 0 ? '+' : '') + x.quantity_delta + ' -> ' + x.stock_after,
    }));
    this.setData({ busyText: '', history });
  },

  // ---------------------------------------------------------------- QR / barcode
  async scanQr() {
    const { t } = this.data;
    if (this.busy) return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.scanQr + '...', message: '', opText: '', opStatus: '' });
    let stage = 'camera';
    try {
      const photo = await capturePhoto('wide');
      stage = 'decode';
      const codes = await detectCodesOnDevice(photo);
      if (codes && codes.length) {
        for (const code of codes) {
          const r = await this.backend.resolveCode(code);
          if (r.ok && r.data.status === 'matched') { this.busy = false; return this.showProduct(r.data.product); }
        }
        this.busy = false;
        this.setData({ view: 'list', busyText: '', message: t.noCode + ': ' + codes[0] });
        return;
      }
      if (this.backend.mode === 'SERVER') {
        stage = 'upload';
        this.setData({ busyText: t.uploading });
        const r = await uploadImage('/api/v1/inventory/resolve-image', photo, 'qr');
        this.busy = false;
        return this.applyResolve(r);
      }
      this.busy = false;
      this.setData({ view: 'list', busyText: '', message: t.noCode });
    } catch (error) {
      this.busy = false;
      this.setData({ view: 'list', busyText: '', message: stageError(stage, t) + ' (' + String(error && error.message) + ')' });
    }
  },

  // ---------------------------------------------------------------- product photo (OCR / candidates)
  async identifyByPhoto() {
    const { t } = this.data;
    if (this.busy) return;
    if (this.backend.mode !== 'SERVER') { this.setData({ message: t.needServer }); return; }
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.photoId + '...', message: '', opText: '', opStatus: '' });
    let stage = 'camera';
    try {
      const photo = await capturePhoto('telephoto');
      stage = 'upload';
      this.setData({ busyText: t.uploading });
      const r = await uploadImage('/api/v1/inventory/resolve-image', photo, 'product');
      this.busy = false;
      return this.applyResolve(r);
    } catch (error) {
      this.busy = false;
      this.setData({ view: 'list', busyText: '', message: stageError(stage, t) + ' (' + String(error && error.message) + ')' });
    }
  },

  applyResolve(r) {
    const { t } = this.data;
    if (!r.ok) { this.setData({ view: 'list', busyText: '', message: describeError(r, t) }); return; }
    if (r.data.status === 'matched') return this.showProduct(r.data.product);
    if (r.data.status === 'candidates' && r.data.candidates.length) {
      // Candidates are never a match: the wearer picks one, then the use still needs its own confirmation.
      const source = r.data.candidate_source || (r.data.candidates[0] && r.data.candidates[0].source) || 'ocr';
      this.candidateSource = source;
      const candidates = r.data.candidates.map((c) => Object.assign({}, c.product, {
        label: c.product.product_name + (c.confidence ? ' · ' + c.confidence : ''),
        reason: c.reason ? String(c.reason).slice(0, 60) : '',
        source: c.source || source,
      }));
      this.setData({ view: 'candidates', busyText: '', candidates, candidateTitle: source === 'vision' ? t.visionCandidates : t.candidates,
        message: source === 'vision' ? t.visionCandidates : t.candidates });
      return;
    }
    this.setData({ view: 'list', busyText: '', message: t.unrecognized + resolveReason(r.data, t) });
  },

  sendFeedback(method, outcome, productId) {
    if (this.backend.mode !== 'SERVER' || !this.backend.feedback) return;
    this.backend.feedback(method, outcome, productId); // fire-and-forget analytics
  },

  manualFallback() {
    if (this.data.view === 'candidates') this.sendFeedback(this.candidateSource || 'ocr', 'manual_fallback', null);
    return this.goBack();
  },

  // ---------------------------------------------------------------- voice
  async voiceCommand() {
    const { t } = this.data;
    if (this.busy) return;
    if (!speechAvailable()) { this.setData({ message: t.noSpeech }); return; }
    const returnView = this.data.view;
    this.setData({ busyText: t.listening, message: '', opText: '', opStatus: '' });
    let text = '';
    try {
      text = await recognizeOnce(CONFIG.SPEECH_LANG, 10000);
    } catch (error) {
      this.setData({ busyText: '', message: t.noSpeech + ' (' + String(error && error.message) + ')' });
      return;
    }
    this.setData({ busyText: '', lastHeard: text });
    return this.handleCommandText(text, returnView);
  },

  // Also used for typed text in the Simulator and by tests.
  async handleCommandText(text, returnView) {
    const { t } = this.data;
    if (!text) { this.setData({ message: t.sttEmpty }); return; }
    let cmd;
    if (this.backend.mode === 'SERVER' && this.backend.parseCommand) {
      const r = await this.backend.parseCommand(text);
      cmd = r.ok ? r.data : parseCommand(text, this.data.products);
    } else {
      cmd = parseCommand(text, this.data.products);
    }
    const view = returnView || this.data.view;
    if (cmd.intent === 'confirm') { if (view === 'confirm') return this.confirmUse(); this.setData({ message: t.heard + ': ' + text }); return; }
    if (cmd.intent === 'cancel') { if (view === 'confirm') return this.cancelUse(); return this.goBack(); }
    if (cmd.product && cmd.intent === 'use') {
      await this.showProduct(cmd.product);
      this.askUse(cmd.quantity || 1);
      this.setData({ message: t.heard + ': ' + text });
      return;
    }
    if (cmd.product) { await this.showProduct(cmd.product); this.setData({ message: t.heard + ': ' + text }); return; }
    this.setData({ message: t.heard + ': ' + text + ' / ' + t.unrecognized });
  },
};
</script>

<page>
  <view class="screen">
    <view class="top">
      <text class="title">{{t.inventory}}</text>
      <text class="mode">{{modeText}}</text>
    </view>
    <button class="act small" ink:if="{{mode === 'SERVER' && connState !== 'CONNECTED' && view !== 'busy'}}" bindtap="recheck">{{t.recheck}}</button>

    <view class="body" ink:if="{{view === 'list'}}">
      <text class="label">{{t.products}}</text>
      <scroll-view class="list" scroll-y="true">
        <button ink:for="{{products}}" class="row" data-id="{{item.product_id}}" bindtap="selectProduct">{{item.product_name}} · {{item.stock_qty}} {{item.unit}}</button>
      </scroll-view>
      <view class="actions">
        <button class="act" bindtap="scanQr">{{t.scanQr}}</button>
        <button class="act" bindtap="identifyByPhoto">{{t.photoId}}</button>
        <button class="act" bindtap="voiceCommand">{{t.voice}}</button>
        <button class="act" bindtap="loadProducts">{{t.refresh}}</button>
        <button class="act" bindtap="openDiag">{{t.diag}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'detail'}}">
      <text class="name">{{product.product_name}}</text>
      <text class="meta">{{product.product_id}} · LOT {{product.lot_no}}</text>
      <view class="stock">
        <text class="label">{{t.stock}}</text>
        <text class="qty">{{product.stock_qty}}</text>
        <text class="unit">{{product.unit}}</text>
      </view>
      <view class="actions">
        <button class="act primary" bindtap="askUseOne">{{t.useOne}}</button>
        <button class="act" bindtap="voiceCommand">{{t.voice}}</button>
        <button class="act" bindtap="showHistory">{{t.history}}</button>
        <button class="act" ink:if="{{mode === 'SERVER'}}" bindtap="startCount">{{t.countMode}}</button>
        <button class="act" bindtap="goBack">{{t.back}}</button>
      </view>
      <text class="sub" ink:if="{{statusLine}}">{{statusLine}}</text>
    </view>

    <view class="body" ink:elif="{{view === 'count'}}">
      <text class="name">{{t.countMode}} · {{product.product_name}}</text>
      <view class="stock">
        <text class="label">{{t.countTitle}}</text>
        <text class="qty">{{countQty}}</text>
        <text class="unit">{{t.countDiff}} {{countDiff}}</text>
      </view>
      <text class="meta">{{t.stock}} {{countExpected}} {{product.unit}}</text>
      <view class="actions">
        <button class="act" bindtap="countMinus1">-1</button>
        <button class="act" bindtap="countPlus1">+1</button>
        <button class="act" bindtap="countMinus10">-10</button>
        <button class="act" bindtap="countPlus10">+10</button>
        <button class="act" bindtap="countVoice">{{t.voice}}</button>
        <button class="act primary" bindtap="askCountApply">{{t.countApply}}</button>
        <button class="act" bindtap="cancelCount">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'countConfirm'}}">
      <text class="name">{{t.countConfirmQ}}</text>
      <text class="meta">{{product.product_name}}: {{countExpected}} -> {{countQty}} ({{countDiff}}) {{product.unit}}</text>
      <view class="actions">
        <button class="act primary" bindtap="confirmCount">{{t.confirm}}</button>
        <button class="act" bindtap="cancelCountApply">{{t.cancel}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'countPending'}}">
      <text class="name">{{pendingText}}</text>
      <view class="actions">
        <button class="act primary" bindtap="checkCountStatus">{{t.checkStatus}}</button>
        <button class="act" bindtap="retryCount">{{t.retry}}</button>
        <button class="act" bindtap="leaveCountPending">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'confirm'}}">
      <text class="name">{{t.confirmQ}}</text>
      <text class="meta">{{product.product_name}} x {{quantity}} {{product.unit}}</text>
      <text class="meta">{{t.stock}} {{product.stock_qty}} {{product.unit}}</text>
      <view class="actions">
        <button class="act primary" bindtap="confirmUse">{{t.confirm}}</button>
        <button class="act" bindtap="cancelUse">{{t.cancel}}</button>
        <button class="act" bindtap="voiceCommand">{{t.voice}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'pending'}}">
      <text class="name">{{pendingText}}</text>
      <view class="actions">
        <button class="act primary" bindtap="checkPending">{{t.checkStatus}}</button>
        <button class="act" bindtap="retryPending">{{t.retry}}</button>
        <button class="act" bindtap="discardPending">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'candidates'}}">
      <text class="label">{{candidateTitle}}</text>
      <scroll-view class="list" scroll-y="true">
        <view ink:for="{{candidates}}" class="cand">
          <button class="row" data-id="{{item.product_id}}" bindtap="selectProduct">{{item.label}}</button>
          <text class="line" ink:if="{{item.reason}}">{{item.reason}}</text>
        </view>
      </scroll-view>
      <view class="actions">
        <button class="act" bindtap="manualFallback">{{t.manualSelect}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'history'}}">
      <scroll-view class="list" scroll-y="true">
        <text ink:for="{{history}}" class="line">{{item.line}}</text>
      </scroll-view>
      <view class="actions">
        <button class="act" bindtap="goBack">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:else>
      <text class="name">{{busyText}}</text>
    </view>

    <text class="status" ink:if="{{busyText && view !== 'busy'}}">{{busyText}}</text>
    <text class="status" ink:if="{{opText}}">{{opText}}</text>
    <text class="sub" ink:if="{{excelLine}}">{{excelLine}}</text>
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
.label {
  color: rgba(64, 255, 94, 0.48);
  font-size: 12px;
  line-height: 16px;
}
.list {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.row {
  color: rgba(64, 255, 94, 0.72);
  font-size: 15px;
  line-height: 20px;
  padding: 6px 10px;
  border: 1px solid rgba(64, 255, 94, 0.24);
  border-radius: 4px;
  text-align: left;
}
.row:focus {
  color: #40ff5e;
  border: 2px solid #40ff5e;
  background-color: rgba(64, 255, 94, 0.12);
}
.name {
  color: #40ff5e;
  font-size: 20px;
  line-height: 26px;
  font-weight: 500;
}
.meta {
  color: rgba(64, 255, 94, 0.72);
  font-family: monospace;
  font-size: 13px;
  line-height: 18px;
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
.line {
  color: rgba(64, 255, 94, 0.72);
  font-family: monospace;
  font-size: 11px;
  line-height: 16px;
}
.cand {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.small {
  font-size: 12px;
  line-height: 16px;
  padding: 3px 8px;
}
.sub {
  color: rgba(64, 255, 94, 0.72);
  font-size: 12px;
  line-height: 16px;
}
.status {
  color: #40ff5e;
  font-size: 13px;
  line-height: 18px;
}
</style>
