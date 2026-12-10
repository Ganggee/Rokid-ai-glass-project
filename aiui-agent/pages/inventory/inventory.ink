<script def>
{
  "navigationBarTitleText": "Inventory",
  "description": "Find a product (list, QR/barcode photo, product photo, voice), show its stock and record use after an explicit confirmation. Stock persists on the server (SERVER mode) or in device storage (LOCAL DEMO mode). The header shows the real connection state; use is blocked while the server is not reachable, and each operation ends as done, failed (no change) or uncertain (check status)."
}
</script>

<script setup>
import wx from 'wx';
import { stepSelection, acceptEnter } from '../../lib/glass-keys.js';
import { describeError, uploadImage } from '../../lib/api-client.js';
import { checkConnection, connectionText, excelText } from '../../lib/connection.js';
import { diffText, parseCount, statusLine } from '../../lib/count.js';
import { parseCommand } from '../../lib/command-parser.js';
import { capturePhoto, detectCodesOnDevice, recognizeOnce, speechAvailable } from '../../lib/device.js';
import { CONFIG } from '../../lib/config.js';
import { strings } from '../../lib/i18n.js';
import { newIdempotencyKey } from '../../lib/ids.js';
import { parseStocktake, stripCodes } from '../../lib/stocktake.js';
import { queryText, transcriptIssue } from '../../lib/voice-router.js';
import {
  clearPending, confirmedReceipt, confirmedUse, inventoryBackend, loadPending, reconcilePending,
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

function historyRow(tx) {
  const delta = (tx.quantity_delta > 0 ? '+' : '') + tx.quantity_delta;
  const source = tx.source === 'aiui_qr' ? ' · QR' : '';
  return { id: String(tx.id), line: shortTime(tx.created_at) + '  ' + delta + ' → ' + tx.stock_after + source };
}

export default {
  data: {
    t: {},
    mode: 'LOCAL',
    modeText: '',
    // list | detail | confirm | busy | pending | candidates | history | countPick | count | countDiff | countConfirm | countPending
    view: 'list',
    countEntered: false,
    products: [],
    product: null,
    quantity: 1,
    qtyAfter: 0,
    qtyAction: 'use',
    qrSelected: false,
    message: '',
    busyText: '',
    candidates: [],
    candidateTitle: '',
    history: [],
    pendingText: '',
    keySelection: '',
    qrHistory: [],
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

  onLoad(query) {
    this.focusQr = query && query.focus === 'qr';
    this.qrProductId = query && query.qrProductId;
    this.qrAction = query && query.qrAction;
    // home voice route: count = "NW400 실제 수량은 8개야" / "재고실사 시작", cmd = "케어센스 센서 재고 알려줘"
    this.countText = query && query.count ? queryText(query.count).slice(0, 200) : '';
    this.cmdText = query && query.cmd ? queryText(query.cmd).slice(0, 200) : '';
    const t = strings();
    this.backend = inventoryBackend();
    this.busy = false;
    this.pendingKey = '';
    this.setData({ t, mode: this.backend.mode, modeText: t.connChecking });
  },

  async onShow() {
    await this.boot();
    if (this.countText && this.data.view === 'list') {
      const text = this.countText;
      this.countText = '';
      return this.startCountFromText(text);
    }
    if (this.cmdText && this.data.view === 'list') {
      const text = this.cmdText;
      this.cmdText = '';
      this.setData({ lastHeard: text });
      return this.handleCommandText(text, 'list');
    }
    if (this.qrProductId && this.data.view === 'list') {
      const product = this.data.products.find((item) => item.product_id === this.qrProductId);
      if (product) {
        this.qrProductId = '';
        await this.showProduct(product, 'aiui_qr');
        if (this.qrAction === 'use') this.startUseQuantity();
        else if (this.qrAction === 'receipt') this.startReceiptQuantity();
        this.qrAction = '';
        return;
      }
    }
    if (this.focusQr && this.data.view === 'list') {
      this.keyIndex = 0;
      this.keyView = 'list';
      this.setData({ keySelection: this.data.t.scanQr });
    }
  },

  onHide() { this.cancelSpeech(); },
  onUnload() { this.cancelSpeech(); },

  cancelSpeech() {
    if (!this.stopSpeech) return;
    const stop = this.stopSpeech;
    this.stopSpeech = null;
    stop();
    this.busy = false;
    this.setData({ busyText: '' });
  },

  async boot() {
    const c = await this.refreshConnection();
    if (this.backend.mode === 'SERVER' && c.state !== 'CONNECTED') {
      // never reconcile or write while the server is unreachable; show the journal as uncertain
      if (loadPending()) this.setData({ keySelection: '', view: 'pending', pendingText: this.data.t.uncertain });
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
      this.setData({ keySelection: '', view: 'pending', quantity: result.op.quantity, pendingText: t.notApplied + ': ' + result.op.productId + ' x' + result.op.quantity,
        product: { product_id: result.op.productId, product_name: result.op.productId, stock_qty: '-', unit: '' } });
    } else if (result.state === 'unknown') {
      this.pendingKey = result.op.key;
      this.setData({ keySelection: '', view: 'pending', pendingText: t.uncertain, message: describeError(result, t) });
    }
  },

  // ---------------------------------------------------------------- navigation
  selectProduct(event) {
    if (this.busy || !['list', 'candidates'].includes(this.data.view)) return;
    const id = (event && event.id) || (event && event.currentTarget && event.currentTarget.dataset && event.currentTarget.dataset.id)
      || (event && event.target && event.target.dataset && event.target.dataset.id);
    const fromCandidates = this.data.view === 'candidates' ? this.data.candidates.find((p) => p.product_id === id) : null;
    const product = fromCandidates || this.data.products.find((p) => p.product_id === id);
    if (!product) return;
    if (fromCandidates) this.sendFeedback(this.candidateSource || 'ocr', 'selected', id);
    return this.showProduct(product);
  },

  async showProduct(product, source = 'aiui') {
    this.useSource = source;
    this.focusQr = false;
    this.setData({ qrHistory: [], busyText: '' });
    this.setData({ keySelection: '', view: 'detail', product, qrSelected: source === 'aiui_qr',
      message: '', candidates: [], statusLine: '' });
    const r = await this.backend.get(product.product_id);
    if (r.ok && this.data.product?.product_id === product.product_id && this.data.view === 'detail') {
      this.setData({ product: r.data });
    }
    await this.loadStatusLine(product.product_id);
    if (source === 'aiui_qr') await this.loadQrHistory(product.product_id);
  },

  async loadQrHistory(productId) {
    const result = await this.backend.transactions(productId);
    if (this.useSource !== 'aiui_qr' || this.data.product?.product_id !== productId) return;
    this.setData({ qrHistory: result.ok ? result.data.items.slice(0, 2).map(historyRow) : [] });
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
    this.useSource = 'aiui';
    this.setData({ keySelection: '', view: 'list', message: '', candidates: [], qrHistory: [], opText: '', opStatus: '' });
    return this.loadProducts();
  },

  keyOptions() {
    const { t, products, candidates, view, mode, connState, qrSelected } = this.data;
    const productActions = (items) => items.map((product) => [
      product.label || product.product_name, 'selectProduct', { id: product.product_id },
    ]);
    const recheck = mode === 'SERVER' && connState !== 'CONNECTED' ? [[t.recheck, 'recheck']] : [];
    switch (view) {
      case 'list': {
        const scan = [t.scanQr, 'scanQr'];
        const actions = [...(mode === 'SERVER' ? [[t.countStart, 'startCountPick']] : []), [t.photoId, 'identifyByPhoto'], [t.voice, 'voiceCommand'],
          [t.refresh, 'loadProducts'], [t.diag, 'openDiag'], ...recheck];
        return this.focusQr ? [scan, ...productActions(products), ...actions]
          : [...productActions(products), scan, ...actions];
      }
      case 'detail': return [...(qrSelected ? [[t.qrUse, 'startUseQuantity'],
        ...(mode === 'SERVER' ? [[t.qrReceipt, 'startReceiptQuantity']] : [])] : [[t.useOne, 'askUseOne']]),
        [t.history, 'showHistory'], [t.voice, 'voiceCommand'],
        ...(mode === 'SERVER' ? [[t.countMode, 'startCount']] : []), [t.back, 'goBack'], ...recheck];
      case 'confirm': return [[t.cancel, 'cancelUse'], [t.confirm, 'confirmUse'], [t.voice, 'voiceCommand']];
      case 'countPick': return [...products.map((p) => [p.product_name, 'pickCountProduct', { id: p.product_id }]), [t.back, 'goBack']];
      // the counted quantity is only a number on the HUD until "check difference"; nothing is sent here
      case 'count': return [[t.countCheckDiff, 'checkCountDiff'], ['+1', 'countPlus1'], ['-1', 'countMinus1'],
        ['+10', 'countPlus10'], ['-10', 'countMinus10'], [t.voice, 'countVoice'], [t.cancel, 'cancelCount']];
      case 'countDiff': return this.data.countQty === this.data.countExpected
        ? [[t.countFinish, 'finishCount'], [t.countEdit, 'editCount']]
        : [[t.countEdit, 'editCount'], [t.countApplyBook, 'askCountApply'], [t.cancel, 'cancelCount']];
      case 'countConfirm': return [[t.cancel, 'cancelCountApply'], [this.data.qtyAction === 'receipt' ? t.confirm : t.countApplyConfirm, 'confirmCount']];
      case 'pending': return [[t.checkStatus, 'checkPending'], [t.retry, 'retryPending'], [t.back, 'discardPending']];
      case 'countPending': return [[t.checkStatus, 'checkCountStatus'], [t.retry, 'retryCount'], [t.back, 'leaveCountPending']];
      case 'candidates': return [...productActions(candidates), [t.manualSelect, 'manualFallback']];
      case 'history': return [[t.back, 'closeHistory']];
      default: return [];
    }
  },

  closeHistory() { this.setData({ keySelection: '', view: 'detail', busyText: '', message: '' }); },

  onKeyUp(event) {
    if (!event) return;
    const { code } = event;
    const view = this.data.view;
    if (code === 'Backspace' && this.stopSpeech) {
      event.preventDefault();
      this.cancelSpeech();
      return;
    }
    if (code === 'Backspace' && view !== 'list') {
      event.preventDefault();
      if (this.busy) return;
      if (view === 'confirm') this.cancelUse();
      else if (view === 'quantity') this.cancelCount();
      else if (view === 'countConfirm') this.cancelCountApply();
      else if (view === 'count' || view === 'countDiff') this.cancelCount();
      else if (view === 'countPick') this.goBack();
      else if (view === 'history') this.closeHistory();
      else if (view === 'countPending') this.leaveCountPending();
      else this.goBack();
      return;
    }
    if (!['ArrowUp', 'ArrowDown', 'Enter'].includes(code)) return;
    event.preventDefault();
    if (this.busy) return;
    if (view === 'quantity') {
      if (code === 'ArrowUp') this.changeQuantity(1);
      else if (code === 'ArrowDown') this.changeQuantity(-1);
      else if (acceptEnter(this)) this.reviewQuantity();
      return;
    }
    const options = this.keyOptions();
    if (!options.length) return;
    const active = this.keyView === view && this.data.keySelection ? this.keyIndex : 0;
    this.keyIndex = code === 'Enter' ? Math.min(active, options.length - 1)
      : stepSelection(active, code === 'ArrowUp' ? -1 : 1, options.length);
    this.keyView = view;
    const [label, method, arg] = options[this.keyIndex];
    this.setData({ keySelection: label });
    if (code === 'Enter' && acceptEnter(this)) return this[method](arg);
  },

  // ---------------------------------------------------------------- use flow
  startUseQuantity() { this.startQuantity('use'); },
  startReceiptQuantity() { this.startQuantity('receipt'); },

  startQuantity(action) {
    const { t, product } = this.data;
    if (!product || this.busy || this.serverUnavailable()) {
      if (product && this.serverUnavailable()) this.setData({ message: t.offlineBlocked });
      return;
    }
    if (action === 'use' && product.stock_qty < 1) {
      this.setData({ message: t.errInsufficient });
      return;
    }
    this.countKey = '';
    this.setData({ view: 'quantity', keySelection: '', quantity: 1, qtyAction: action,
      qtyAfter: product.stock_qty + (action === 'receipt' ? 1 : -1), countExpected: product.stock_qty,
      message: '', opStatus: '', opText: '', excelLine: '' });
  },

  changeQuantity(delta) { this.setQuantity(this.data.quantity + delta); },
  quantityPlus() { this.changeQuantity(1); },
  quantityMinus() { this.changeQuantity(-1); },
  setQuantity(quantity) {
    const { qtyAction, countExpected } = this.data;
    const limit = qtyAction === 'use' ? Math.min(countExpected, 1000) : Math.min(1000, 1000000 - countExpected);
    if (!Number.isInteger(quantity) || limit < 1) return;
    const next = Math.max(1, Math.min(limit, quantity));
    this.setData({ quantity: next, qtyAfter: countExpected + (qtyAction === 'receipt' ? next : -next) });
  },

  reviewQuantity() {
    if (this.busy || this.data.view !== 'quantity') return;
    if (this.data.qtyAction === 'use') return this.askUse(this.data.quantity);
    this.setData({ countQty: this.data.qtyAfter, countDiff: '+' + this.data.quantity });
    return this.askCountApply();
  },

  askUse(quantity) {
    if (!['detail', 'quantity'].includes(this.data.view) || !this.data.product || this.busy) return;
    if (this.serverUnavailable()) {
      this.setData({ opStatus: 'failed', opText: this.data.t.offlineBlocked, message: this.data.t.offlineBlocked });
      return;
    }
    const q = typeof quantity === 'number' && quantity > 0 ? quantity : 1;
    this.pendingKey = newIdempotencyKey('use'); // one key per confirmation screen: double taps reuse it
    this.keyView = 'confirm';
    this.keyIndex = 0;
    this.setData({ keySelection: this.data.t.cancel, view: 'confirm', quantity: q,
      qtyAfter: Number(this.data.product.stock_qty) - q, message: '', opStatus: '', opText: '', excelLine: '' });
  },

  askUseOne() {
    this.askUse(1);
  },

  cancelUse() {
    if (this.busy || this.data.view !== 'confirm') return;
    this.pendingKey = '';
    this.setData({ keySelection: '', view: 'detail', message: this.data.t.cancelled });
  },

  async confirmUse() {
    const { t, product, quantity } = this.data;
    if (this.busy || !product || this.data.view !== 'confirm') return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.saving });
    const r = await confirmedUse(this.backend, product.product_id, quantity, this.pendingKey, this.useSource);
    this.busy = false;
    if (r.ok) {
      const p = r.data.product;
      this.pendingKey = '';
      const where = this.backend.mode === 'SERVER' ? t.serverSaved : t.connLocal;
      this.setData({ keySelection: '', view: 'detail', product: p, busyText: '', message: t.done + ': ' + p.stock_qty + ' ' + p.unit + ' ' + t.remaining,
        opStatus: 'done', opText: t.opDone + ' · ' + where });
      await this.loadProducts();
      if (this.useSource === 'aiui_qr') await this.loadQrHistory(p.product_id);
      await this.checkExcel(3);
      return;
    }
    if (r.uncertain) {
      this.setData({ keySelection: '', view: 'pending', busyText: '', pendingText: t.uncertain, message: describeError(r, t),
        opStatus: 'uncertain', opText: t.opUncertain + ' · ' + t.checkStatus });
      await this.refreshConnection();
      return;
    }
    this.pendingKey = '';
    const reason = (r.error && r.error.kind === 'STORAGE') ? t.errStorage : describeError(r, t);
    this.setData({ keySelection: '', view: 'detail', busyText: '', message: reason, opStatus: 'failed', opText: t.opFailed + ' · ' + reason });
  },

  async checkPending() {
    const { t } = this.data;
    if (this.busy) return;
    this.busy = true;
    this.setData({ busyText: t.loading });
    const result = await reconcilePending(this.backend);
    this.busy = false;
    if (result.state === 'applied') {
      this.setData({ keySelection: '', view: 'detail', product: result.product, busyText: '', message: t.recovered + ': ' + result.product.stock_qty + ' ' + result.product.unit,
        opStatus: 'done', opText: t.opDone + ' · ' + t.serverSaved });
    } else if (result.state === 'not_applied') {
      this.setData({ busyText: '', pendingText: t.notApplied });
    } else if (result.state === 'none') {
      this.setData({ keySelection: '', view: 'list', busyText: '' });
    } else {
      this.setData({ busyText: '', message: describeError(result, t) });
    }
  },

  async retryPending() {
    const op = loadPending();
    if (!op || this.busy) return;
    const product = this.data.products.find((p) => p.product_id === op.productId);
    if (!product) {
      this.setData({ message: this.data.t.notApplied });
      return;
    }
    this.useSource = op.source || 'aiui';
    this.pendingKey = op.key; // SAME key: the server applies it at most once
    if (op.receipt) {
      this.countKey = op.key;
      this.setData({ keySelection: '', view: 'countConfirm', qtyAction: 'receipt', quantity: op.quantity,
        countExpected: op.expected, countQty: op.expected + op.quantity, qtyAfter: op.expected + op.quantity,
        countDiff: '+' + op.quantity, product });
      return;
    }
    this.setData({ keySelection: '', view: 'confirm', quantity: op.quantity, qtyAfter: product.stock_qty - op.quantity,
      product });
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
    this.setData({ keySelection: '', view: 'count', qtyAction: 'count', countQty: product.stock_qty, countExpected: product.stock_qty, countDiff: '0',
      countEntered: false, message: t.countHelp, opStatus: '', opText: '', excelLine: '' });
  },

  // stock count from the list: choose the product first
  startCountPick() {
    const { t } = this.data;
    if (this.busy) return;
    if (this.backend.mode !== 'SERVER' || !this.backend.stockCount) { this.setData({ message: t.countNeedServer }); return; }
    this.keyView = 'countPick';
    this.keyIndex = 0;
    this.setData({ keySelection: '', view: 'countPick', product: null, message: t.countSteps });
  },

  async pickCountProduct(event) {
    const id = (event && event.id) || (event && event.currentTarget && event.currentTarget.dataset && event.currentTarget.dataset.id);
    const product = this.data.products.find((p) => p.product_id === id);
    if (!product || this.busy) return;
    await this.showProduct(product);
    this.startCount();
  },

  // "재고실사 시작" / "NW400 실사할래" / "NW400 실제 수량은 8개야": same flow as the menu, never applied by itself
  async startCountFromText(text) {
    const { t } = this.data;
    if (transcriptIssue(text) === 'non_korean') { this.setData({ lastHeard: text, message: t.sttNonKorean }); return; }
    const st = parseStocktake(text, this.data.products);
    const product = st.product || (this.data.view !== 'list' && this.data.view !== 'countPick' ? this.data.product : null);
    if (!product) {
      this.startCountPick();
      this.setData({ lastHeard: text, message: t.heard + ': ' + text + ' · ' + (/[A-Za-z]+\s?\d/.test(text) ? t.countUnknownProduct : t.countPick) });
      return;
    }
    if (!this.data.product || this.data.product.product_id !== product.product_id || this.data.view === 'list' || this.data.view === 'countPick') {
      await this.showProduct(product);
    }
    if (this.data.view !== 'count') this.startCount();
    if (this.data.view !== 'count') return;  // server unavailable etc.: startCount left a message
    this.setData({ lastHeard: text });
    if (st.quantity !== null && st.quantity !== undefined) {
      this.setCount(st.quantity);
      this.setData({ countEntered: true });
      return this.checkCountDiff();
    }
    this.setData({ message: t.heard + ': ' + text + ' · ' + t.countHelp });
  },

  checkCountDiff() {
    if (this.busy || this.data.view !== 'count') return;
    this.keyView = 'countDiff';
    this.keyIndex = 0;
    this.setData({ keySelection: '', view: 'countDiff', countEntered: true, message: this.data.t.countNotApplied });
  },

  editCount() {
    if (this.busy) return;
    this.countKey = '';
    this.keyView = 'count';
    this.keyIndex = 0;
    this.setData({ keySelection: '', view: 'count', message: this.data.t.countHelp });
  },

  finishCount() {
    if (this.busy) return;
    this.countKey = '';
    this.setData({ keySelection: '', view: 'detail', message: this.data.t.countNoChange });
  },

  setCount(n) {
    const q = Math.max(0, Math.min(1000000, n));
    this.setData({ countQty: q, countDiff: diffText(q, this.data.countExpected), countEntered: true });
  },
  countPlus1() { this.setCount(this.data.countQty + 1); },
  countMinus1() { this.setCount(this.data.countQty - 1); },
  countPlus10() { this.setCount(this.data.countQty + 10); },
  countMinus10() { this.setCount(this.data.countQty - 10); },

  cancelCount() {
    if (this.busy) return;
    this.countKey = '';
    const counting = this.data.qtyAction === 'count';
    this.setData({ keySelection: '', view: 'detail', message: counting ? this.data.t.countCancelled : this.data.t.cancelled });
  },

  askCountApply() {
    const { t, countQty, countExpected } = this.data;
    if (this.busy) return;
    if (countQty === countExpected) { this.setData({ keySelection: '', view: 'detail', message: t.countNoChange }); return; }
    if (this.serverUnavailable()) { this.setData({ opStatus: 'failed', opText: t.offlineBlocked, message: t.offlineBlocked }); return; }
    this.countKey = newIdempotencyKey('cnt'); // one key per confirmation screen: double taps reuse it
    this.keyView = 'countConfirm';
    this.keyIndex = 0;
    this.setData({ keySelection: this.data.t.cancel, view: 'countConfirm', message: '' });
  },

  cancelCountApply() {
    if (this.busy) return;
    if (this.data.qtyAction === 'receipt' && loadPending()) return this.leaveCountPending();
    this.countKey = '';
    const receipt = this.data.qtyAction === 'receipt';
    this.setData({ keySelection: '', view: receipt ? 'quantity' : 'countDiff',
      message: receipt ? this.data.t.cancelled : this.data.t.cancelled + ' · ' + this.data.t.countNotApplied });
  },

  async confirmCount() {
    const { t, product, countQty, countExpected } = this.data;
    if (this.busy || !product || this.data.view !== 'countConfirm' || !this.countKey) return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.saving });
    const receipt = this.data.qtyAction === 'receipt';
    const r = receipt ? await confirmedReceipt(this.backend, product.product_id, countQty - countExpected, countExpected, this.countKey)
      : await this.backend.stockCount(product.product_id, countQty, countExpected, this.countKey);
    this.busy = false;
    return this.afterCount(r);
  },

  async afterCount(r) {
    const { t } = this.data;
    if (r.ok) {
      this.countKey = '';
      const p = r.data.product;
      const msg = r.data.status === 'no_change' ? t.countNoChange
        : (this.data.qtyAction === 'receipt' ? t.qrReceiptDone : t.countDone) + ': '
          + (r.data.diff > 0 ? '+' : '') + r.data.diff + ' -> ' + p.stock_qty + ' ' + p.unit;
      this.setData({ keySelection: '', view: 'detail', product: p, busyText: '', message: msg, opStatus: 'done', opText: t.opDone + ' · ' + t.serverSaved + ' · ' + msg });
      await this.loadProducts();
      await this.loadStatusLine(p.product_id);
      if (r.data.status !== 'no_change') await this.checkExcel(3);
      return;
    }
    const kind = r.error && r.error.kind;
    if (kind === 'NETWORK' || kind === 'TIMEOUT' || kind === 'BAD_RESPONSE' || r.status >= 500) {
      // keep the key: "check status" asks the server, "retry" resends the SAME key (applied at most once)
      this.setData({ keySelection: '', view: 'countPending', busyText: '', pendingText: t.countUncertain, message: describeError(r, t),
        opStatus: 'uncertain', opText: t.opUncertain + ' · ' + t.checkStatus });
      await this.refreshConnection();
      return;
    }
    this.countKey = '';
    if (r.error && r.error.code === 'STOCK_CHANGED_SINCE_VIEW' && r.error.details) {
      const now = r.error.details.stock_qty;
      const receipt = this.data.qtyAction === 'receipt';
      this.setData({ keySelection: '', view: receipt ? 'quantity' : 'count', busyText: '', countExpected: now,
        countDiff: diffText(this.data.countQty, now),
        product: Object.assign({}, this.data.product, { stock_qty: now }),
        message: t.countStockChanged + ' (' + t.stock + ' ' + now + ')', opStatus: 'failed', opText: t.opFailed + ' · ' + t.countStockChanged });
      if (receipt) this.setQuantity(this.data.quantity);
      return;
    }
    const reason = describeError(r, t);
    this.setData({ keySelection: '', view: this.data.qtyAction === 'receipt' ? 'quantity' : 'count',
      busyText: '', message: reason, opStatus: 'failed', opText: t.opFailed + ' · ' + reason });
  },

  async checkCountStatus() {
    const { t } = this.data;
    if (this.busy || !this.countKey) return;
    this.busy = true;
    const s = await this.backend.operationStatus(this.countKey);
    this.busy = false;
    if (!s.ok) { this.setData({ message: describeError(s, t) }); return; }
    if (s.data.applied) {
      if (loadPending()?.key === this.countKey) clearPending();
      return this.afterCount({ ok: true, data: { status: 'adjusted', diff: s.data.transaction.quantity_delta, product: s.data.product } });
    }
    this.setData({ pendingText: t.notApplied, message: t.notApplied });
  },

  async retryCount() {
    if (!this.countKey || this.busy) return;
    this.setData({ keySelection: '', view: 'countConfirm' });
    return this.confirmCount();
  },

  leaveCountPending() {
    this.countKey = '';
    if (this.data.qtyAction === 'receipt' && loadPending()) {
      this.setData({ keySelection: '', view: 'pending', pendingText: this.data.t.uncertain });
      return;
    }
    return this.goBack();
  },

  async countVoice() {
    const { t } = this.data;
    if (this.busy) return;
    if (!speechAvailable()) { this.setData({ message: t.noSpeech }); return; }
    this.setData({ message: t.countVoiceHint });
    this.busy = true;
    let text = '';
    try {
      text = await recognizeOnce(CONFIG.SPEECH_LANG, 8000, (stop) => { this.stopSpeech = stop; });
    } catch (error) {
      this.setData({ message: t.noSpeech + ' (' + String(error && error.message) + ')' });
      return;
    } finally {
      this.busy = false;
      this.stopSpeech = null;
    }
    return this.handleCountText(text);
  },

  // Also used for typed text in the Simulator and by tests. Never applies anything by itself.
  handleCountText(text) {
    const { t } = this.data;
    if (transcriptIssue(text) === 'non_korean') { this.setData({ lastHeard: text, message: t.heardLabel + ': ' + text + ' · ' + t.sttNonKorean }); return; }
    if (this.data.view === 'count') {
      // "NW400 실제 수량은 8개야" while counting another product: switch to the named product first
      const st = parseStocktake(text, this.data.products);
      if (st.product && this.data.product && st.product.product_id !== this.data.product.product_id) return this.startCountFromText(text);
    }
    const n = parseCount(stripCodes(text));
    if (n === null) { this.setData({ lastHeard: text, message: t.heard + ': ' + text + ' / ' + t.unrecognized }); return; }
    if (this.data.view === 'quantity') {
      if (!/^(?:수량(?:은|을)?\s*)?[0-9가-힣]+(?:\s*[가-힣]+){0,3}\s*[.!~]*$/.test(text.trim())
          || /[A-Za-z]|[+-]|\d\s*\.\s*\d|\d+\D+\d+|에서|중에|말고|마세요|않/.test(text) || n < 1) {
        this.setData({ lastHeard: text, message: t.qrSayQuantity });
        return;
      }
      this.setQuantity(n);
    } else this.setCount(n);
    this.setData({ lastHeard: text, message: t.heard + ': ' + text });
  },

  // ---------------------------------------------------------------- history
  async showHistory() {
    const { t, product } = this.data;
    this.setData({ keySelection: '', view: 'history', busyText: t.loading, history: [] });
    const r = await this.backend.transactions(product ? product.product_id : null);
    if (this.data.view !== 'history') return;
    if (!r.ok) {
      this.setData({ busyText: '', message: describeError(r, t) });
      return;
    }
    const history = r.data.items.slice(0, 8).map(historyRow);
    this.setData({ busyText: '', history });
  },

  // ---------------------------------------------------------------- QR / barcode
  async scanQr() {
    const { t } = this.data;
    if (this.busy) return;
    this.busy = true;
    this.setData({
      view: 'busy',
      busyText: t.scanQr + '...',
      message: '',
      opStatus: '',
      opText: '',
      excelLine: ''
    });
    let stage = 'camera';
    try {
      const photo = await capturePhoto('wide');
      stage = 'decode';
      const codes = await detectCodesOnDevice(photo);
      if (codes && codes.length) {
        for (const code of codes) {
          const r = await this.backend.resolveCode(code);
          if (r.ok && r.data.status === 'matched') { this.busy = false; return this.showProduct(r.data.product, 'aiui_qr'); }
          if (!r.ok) {
            this.busy = false;
            return this.applyResolve(r, 'aiui_qr');
          }
        }
        this.busy = false;
        this.setData({ keySelection: '', view: 'list', busyText: '', message: t.noCode + ': ' + codes[0] });
        return;
      }
      if (this.backend.mode === 'SERVER') {
        stage = 'upload';
        this.setData({ busyText: t.uploading });
        const r = await uploadImage('/api/v1/inventory/resolve-image', photo, 'qr');
        this.busy = false;
        return this.applyResolve(r, 'aiui_qr');
      }
      this.busy = false;
      this.setData({ keySelection: '', view: 'list', busyText: '', message: t.noCode });
    } catch (error) {
      this.busy = false;
      this.setData({ keySelection: '', view: 'list', busyText: '', message: stageError(stage, t) + ' (' + String(error && error.message) + ')' });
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
      this.setData({ keySelection: '', view: 'list', busyText: '', message: stageError(stage, t) + ' (' + String(error && error.message) + ')' });
    }
  },

  applyResolve(r, useSource = 'aiui') {
    const { t } = this.data;
    if (!r.ok) {
      this.setData({ keySelection: '', view: 'list', busyText: '', message: describeError(r, t) });
      return;
    }
    if (r.data.status === 'matched') return this.showProduct(r.data.product, useSource);
    if (r.data.status === 'candidates' && r.data.candidates.length) {
      // Candidates are never a match: the wearer picks one, then the use still needs its own confirmation.
      const source = r.data.candidate_source || (r.data.candidates[0] && r.data.candidates[0].source) || 'ocr';
      this.candidateSource = source;
      const candidates = r.data.candidates.map((c) => Object.assign({}, c.product, {
        label: c.product.product_name + (c.confidence ? ' · ' + c.confidence : ''),
        reason: c.reason ? String(c.reason).slice(0, 60) : '',
        source: c.source || source,
      }));
      this.setData({ keySelection: '', view: 'candidates', busyText: '', candidates, candidateTitle: source === 'vision' ? t.visionCandidates : t.candidates,
        message: source === 'vision' ? t.visionCandidates : t.candidates });
      return;
    }
    this.setData({ keySelection: '', view: 'list', busyText: '', message: t.unrecognized + resolveReason(r.data, t) });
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
    this.busy = true;
    this.setData({ busyText: t.listening, message: '', opText: '', opStatus: '' });
    let text;
    let stop;
    try {
      text = await recognizeOnce(CONFIG.SPEECH_LANG, 10000, (cancel) => {
        stop = cancel;
        this.stopSpeech = cancel;
      });
      if (this.stopSpeech !== stop) return;
    } catch (error) {
      if (stop && this.stopSpeech !== stop) return;
      this.setData({ busyText: '', message: t.noSpeech + ' (' + String(error && error.message) + ')' });
      return;
    } finally {
      if (!stop || this.stopSpeech === stop) {
        this.stopSpeech = null;
        this.busy = false;
      }
    }
    this.setData({ busyText: '', lastHeard: text });
    return this.handleCommandText(text, returnView);
  },

  // Also used for typed text in the Simulator and by tests.
  async handleCommandText(text, returnView) {
    const { t } = this.data;

    if (!text) {
      this.setData({ message: t.sttEmpty });
      return;
    }

    if (transcriptIssue(text) === 'non_korean') {
      this.setData({ message: t.heardLabel + ': ' + text + ' · ' + t.sttNonKorean });
      return;
    }

    // 음성 명령어 공백 제거 및 소문자 변환
    const command = String(text).toLowerCase().replace(/\s+/g, '');

    // 재고 실사 (실제 수량 입력 -> 차이 확인. 장부 반영은 별도 확인)
    if (/(실사|실제수량|세어보니|세보니|재고조사)/.test(command) && this.backend.mode === 'SERVER') {
      return this.startCountFromText(text);
    }

    // QR코드 및 바코드 촬영
    if (
      /(qr|큐알|바코드)/.test(command) &&
      /(촬영|찍|스캔|인식)/.test(command)
    ) {
      return this.scanQr();
    }

    // 제품 사진 촬영
    if (
      /(제품|상품)/.test(command) &&
      /(촬영|사진|찍|인식)/.test(command)
    ) {
      return this.identifyByPhoto();
    }

    // 기존 변수 및 명령 처리 로직 유지
    const view = returnView || this.data.view;
    const product = this.data.product;
    const pendingKey = this.pendingKey;
    let cmd;
    
    if (this.backend.mode === 'SERVER' && this.backend.parseCommand) {
      const r = await this.backend.parseCommand(text);
      cmd = r.ok ? r.data : parseCommand(text, this.data.products);
    } else {
      cmd = parseCommand(text, this.data.products);
    }
    if (this.busy || this.data.view !== view || this.data.product?.product_id !== product?.product_id
      || this.pendingKey !== pendingKey) return;
    if (cmd.intent === 'confirm') { if (view === 'confirm') return this.confirmUse(); this.setData({ message: t.heard + ': ' + text }); return; }
    if (cmd.intent === 'cancel') { if (view === 'confirm') return this.cancelUse(); return this.goBack(); }
    if (view === 'detail' && cmd.intent === 'use' && product &&
      (!cmd.product || cmd.product.product_id === product.product_id)) {
      this.askUse(cmd.quantity || 1);
      return;
    }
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
    <text class="label" ink:if="{{keySelection}}">› {{keySelection}}</text>
    <button class="act small" ink:if="{{mode === 'SERVER' && connState !== 'CONNECTED' && view !== 'busy'}}" bindtap="recheck">{{t.recheck}}</button>

    <view class="body" ink:if="{{view === 'list'}}">
      <view class="actions">
        <button class="act" bindtap="scanQr">{{t.scanQr}}</button>
        <button class="act" ink:if="{{mode === 'SERVER'}}" bindtap="startCountPick">{{t.countStart}}</button>
      </view>
      <text class="label">{{t.products}}</text>
      <scroll-view class="list" scroll-y="true">
        <button ink:for="{{products}}" class="row" data-id="{{item.product_id}}" bindtap="selectProduct">{{item.product_name}} · {{item.stock_qty}} {{item.unit}}</button>
      </scroll-view>
      <view class="actions">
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
      <text class="label" ink:if="{{qrHistory.length}}">{{t.history}}</text>
      <text ink:for="{{qrHistory}}" ink:key="id" class="label">{{item.line}}</text>
      <view class="actions">
        <button class="act primary" ink:if="{{qrSelected}}" bindtap="startUseQuantity">{{t.qrUse}}</button>
        <button class="act primary" ink:else bindtap="askUseOne">{{t.useOne}}</button>
        <button class="act" ink:if="{{qrSelected && mode === 'SERVER'}}" bindtap="startReceiptQuantity">{{t.qrReceipt}}</button>
        <button class="act" bindtap="voiceCommand">{{t.voice}}</button>
        <button class="act" bindtap="showHistory">{{t.history}}</button>
        <button class="act" ink:if="{{mode === 'SERVER'}}" bindtap="startCount">{{t.countMode}}</button>
        <button class="act" bindtap="goBack">{{t.back}}</button>
      </view>
      <text class="sub" ink:if="{{statusLine}}">{{statusLine}}</text>
    </view>

    <view class="body" ink:elif="{{view === 'quantity'}}">
      <text class="name">{{product.product_name}} · {{qtyAction === 'receipt' ? t.qrReceipt : t.qrUse}}</text>
      <text class="meta">{{t.stock}} {{countExpected}} → {{qtyAfter}} {{product.unit}}</text>
      <text class="qty">{{quantity}} {{product.unit}}</text>
      <text class="label">{{t.qrSwipeQuantity}}</text>
      <view class="actions">
        <button class="act" bindtap="quantityMinus">−1</button>
        <button class="act" bindtap="quantityPlus">+1</button>
        <button class="act" bindtap="countVoice">{{t.voice}}</button>
        <button class="act primary" bindtap="reviewQuantity">{{t.qrReview}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'countPick'}}">
      <text class="label">{{t.countPick}}</text>
      <scroll-view class="list" scroll-y="true">
        <button ink:for="{{products}}" class="row {{item.product_name === keySelection ? 'sel' : ''}}" data-id="{{item.product_id}}" bindtap="pickCountProduct">{{item.product_name}} · {{t.countBook}} {{item.stock_qty}} {{item.unit}}</button>
      </scroll-view>
      <view class="actions">
        <button class="act" bindtap="goBack">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'count'}}">
      <text class="name">{{t.countMode}} · {{product.product_name}}</text>
      <text class="meta">{{t.countBook}} {{countExpected}} {{product.unit}}</text>
      <view class="stock">
        <text class="label">{{t.countCounted}}</text>
        <text class="qty">{{countQty}}</text>
        <text class="unit">{{countEntered ? t.countEntered : t.countNotEntered}}</text>
      </view>
      <text class="label" ink:if="{{lastHeard}}">{{t.heardLabel}}: {{lastHeard}}</text>
      <view class="actions">
        <button class="act primary" bindtap="checkCountDiff">{{t.countCheckDiff}}</button>
        <button class="act" bindtap="countPlus1">+1</button>
        <button class="act" bindtap="countMinus1">-1</button>
        <button class="act" bindtap="countPlus10">+10</button>
        <button class="act" bindtap="countMinus10">-10</button>
        <button class="act" bindtap="countVoice">{{t.voice}}</button>
        <button class="act" bindtap="cancelCount">{{t.cancel}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'countDiff'}}">
      <text class="name">{{t.countDiffTitle}} · {{product.product_name}}</text>
      <text class="meta">{{t.countBook}} {{countExpected}} · {{t.countCounted}} {{countQty}} {{product.unit}}</text>
      <view class="stock">
        <text class="label">{{t.countDiff}}</text>
        <text class="qty">{{countDiff}}</text>
        <text class="unit">{{product.unit}}</text>
      </view>
      <view class="actions">
        <button class="act" ink:if="{{countQty === countExpected}}" bindtap="finishCount">{{t.countFinish}}</button>
        <button class="act" bindtap="editCount">{{t.countEdit}}</button>
        <button class="act primary" ink:if="{{countQty !== countExpected}}" bindtap="askCountApply">{{t.countApplyBook}}</button>
        <button class="act" ink:if="{{countQty !== countExpected}}" bindtap="cancelCount">{{t.cancel}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'countConfirm'}}">
      <text class="name">{{qtyAction === 'receipt' ? t.qrReceiptConfirm : t.countConfirmQ}}</text>
      <text class="meta">{{product.product_name}}: {{countExpected}} -> {{countQty}} ({{countDiff}}) {{product.unit}}</text>
      <view class="actions">
        <button class="act" bindtap="cancelCountApply">{{t.cancel}}</button>
        <button class="act primary" bindtap="confirmCount">{{qtyAction === 'receipt' ? t.confirm : t.countApplyConfirm}}</button>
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
      <text class="meta">{{t.stock}} {{product.stock_qty}} → {{qtyAfter}} {{product.unit}}</text>
      <view class="actions">
        <button class="act" bindtap="cancelUse">{{t.cancel}}</button>
        <button class="act primary" bindtap="confirmUse">{{t.confirm}}</button>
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
        <button class="act" bindtap="closeHistory">{{t.back}}</button>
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
.sel {
  color: #40ff5e;
  border: 2px solid #40ff5e;
  background-color: rgba(64, 255, 94, 0.12);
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
