<script def>
{
  "navigationBarTitleText": "Field Work Log",
  "description": "Field voice & photo work log: start a new log, take up to 3 photos (one per tap), describe the work by voice or text, review a draft (observed / done / follow-up / unclear) one step at a time, then save it on the server. Nothing is a record until Save; the header separates photo taken, speech recognised and saved on server. Past logs can be listed by date and product."
}
</script>

<script setup>
import { describeError, isServerConfigured } from '../../lib/api-client.js';
import { CONFIG } from '../../lib/config.js';
import { capturePhoto, recognizeOnce, speakText, speechAvailable } from '../../lib/device.js';
import { strings } from '../../lib/i18n.js';
import { handleMenuKey, showView } from '../../lib/glass-keys.js';
import { queryText, transcriptIssue } from '../../lib/voice-router.js';
import { newIdempotencyKey } from '../../lib/ids.js';
import {
  clearJournal, listLine, loadJournal, moveItem, newJournal, PHOTO_CAT, photoLineOf, reviewSteps, saveJournal, worklogClient,
} from '../../lib/worklog-client.js';

const MOVE_TARGETS = ['observations', 'actions_completed', 'follow_up_actions', 'actions_unclear'];

function shortId(id) { return String(id || '').slice(0, 6); }
function localTime(iso) {
  try { return new Date(iso).toLocaleString(); } catch (e) { return String(iso || ''); }
}

export default {
  data: {
    t: {},
    view: 'home', // home | compose | heard | text | review | item | saveq | saved | pending | list | detail | busy | noserver
    photoCount: 0,
    maxPhotos: 3,
    photoLine: '',
    sttLine: '',
    saveLine: '',
    transcript: '',
    heardText: '',
    draftText: '',
    aiAvailable: false,
    photoAiAvailable: false,
    itemFromPhoto: false,
    stepIndex: 0,
    stepCount: 0,
    step: null,
    itemText: '',
    savedLines: [],
    listItems: [],
    listFilter: 'week',
    productFilter: '',
    detailLines: [],
    message: '',
    busyText: '',
    pendingText: '',
    uploadFailed: false,
    stepTitle: '',
    productLabel: '',
    keySelection: '',
    fromVoice: false,
  },

  onLoad(query) {
    // home voice route: mode=new (+ text = the spoken content) or mode=list
    this.entry = query && query.mode ? { mode: query.mode, text: query.text ? queryText(query.text).slice(0, 2000) : '' } : null;
    this.busy = false;
    this.journal = null;
    this.structured = null;
    this.lastPhoto = null;
    this.item = null;
    this.detail = null;
    this.setData({ t: strings() });
  },

  async onShow() {
    if (!isServerConfigured()) { this.go('noserver'); return; }
    const cap = await worklogClient.capabilities();
    if (cap.ok) {
      this.setData({ aiAvailable: Boolean(cap.data.llm && cap.data.llm.available), maxPhotos: cap.data.max_photos || 3,
        photoAiAvailable: Boolean(cap.data.photo_ai && cap.data.photo_ai.available) });
    }
    if (this.journal) return;
    const j = loadJournal();
    if (j) { this.entry = null; return this.recover(j); }  // an unfinished draft first: never silently replaced
    if (this.entry) {
      const entry = this.entry;
      this.entry = null;
      if (entry.mode === 'list') return this.openList();
      if (entry.mode === 'new') {
        await this.newLog();
        if (entry.text) return this.showHeard(entry.text, true);
      }
    }
  },

  // ---------------------------------------------------------------- touchpad (documented key-up codes)
  keyOptions() {
    const { t, view, transcript, aiAvailable, photoCount, photoAiAvailable, uploadFailed, step, stepIndex, itemFromPhoto,
      listItems } = this.data;
    const rows = (items, method) => (items || []).map((x) => [x.line || x.text, method, { id: x.id }]);
    switch (view) {
      case 'home': return [[t.wlNew, 'newLog'], [t.wlList, 'openList']];
      case 'compose': return [[t.wlVoice, 'voice'], ...(transcript ? [[t.wlTidy, 'tidy']] : []),
        ...(transcript && aiAvailable ? [[t.wlTidyAi, 'tidyAi']] : []), [t.wlPhoto, 'takePhoto'],
        ...(transcript && photoCount > 0 && photoAiAvailable ? [[t.wlTidyPhotoAi, 'tidyPhotoAi']] : []),
        ...(uploadFailed ? [[t.wlRetryUpload, 'uploadLast']] : []), [t.wlText, 'openText'], [t.wlDiscard, 'discard']];
      case 'heard': return [[t.wlUse, 'useHeard'], [t.wlSayAgain, 'voice'], [t.wlEditText, 'editHeard'], [t.wlDiscard, 'discard']];
      case 'text': return [[t.wlUse, 'useText'], [t.cancel, 'goCompose']];
      case 'review': return [[t.wlNext, 'nextStep'], ...rows(step && step.items, 'openItem'),
        ...(stepIndex > 0 ? [[t.wlPrev, 'prevStep']] : []), [t.back, 'goCompose']];
      case 'item': return [[t.wlToObs, 'moveTo', { to: 'observations' }],
        ...(itemFromPhoto ? [] : [[t.wlToDone, 'moveTo', { to: 'actions_completed' }], [t.wlToTodo, 'moveTo', { to: 'follow_up_actions' }],
          [t.wlToUnclear, 'moveTo', { to: 'actions_unclear' }]]), [t.wlDelete, 'moveTo', { to: 'delete' }]];
      case 'saveq': return [[t.wlSave, 'save'], [t.wlKeepEditing, 'keepEditing'], [t.wlDiscard, 'discard']];
      case 'saved': return [[t.wlList, 'openList'], [t.wlNew, 'newLog'], [t.wlRead, 'readSummary']];
      case 'pending': return [[t.wlCheck, 'checkPending'], [t.wlDiscard, 'discard']];
      case 'list': return [...rows(listItems, 'openDetail'), [t.wlToday, 'filterToday'], [t.wlWeek, 'filterWeek'],
        [t.wlAll, 'filterAll'], [this.data.productLabel, 'cycleProduct'], [t.back, 'goHome']];
      case 'detail': return [[t.back, 'backToList'], [t.wlRead, 'readSummary']];
      default: return [];
    }
  },

  go(view, patch) { showView(this, view, patch, () => this.keyOptions()); },

  onKeyUp(event) {
    if (!event) return;
    if (event.code !== 'Backspace') {
      if (this.busy || this.listening) { if (['ArrowUp', 'ArrowDown', 'Enter'].includes(event.code) && event.preventDefault) event.preventDefault(); return; }
      return handleMenuKey(this, event, this.keyOptions());
    }
    if (this.data.view === 'home') return;  // host default: leave the page
    if (event.preventDefault) event.preventDefault();
    const v = this.data.view;
    if (v === 'item') this.go('review');
    else if (v === 'heard' || v === 'text' || v === 'review' || v === 'saveq') this.go('compose');
    else if (v === 'detail') this.go('list');
    else if (v !== 'busy' && v !== 'pending') this.goHome();
  },

  goHome() {
    if (this.busy) return;
    this.go('home', { message: '' });
  },

  // ---------------------------------------------------------------- journal / recovery
  persist(patch) {
    this.journal = Object.assign({}, this.journal || newJournal(), patch || {});
    saveJournal(this.journal);
  },

  async recover(j) {
    const { t } = this.data;
    this.journal = j;
    if (!j.draftId) {  // never reached the server: offer to send it again
      this.go('pending', { pendingText: t.wlNotSaved, transcript: j.transcript || '' });
      return;
    }
    const r = await worklogClient.get(j.draftId);
    if (r.ok && r.data.status === 'confirmed') return this.showSaved(r.data, t.wlRecovered);
    if (r.ok && r.data.status === 'draft') {
      this.applyDraft(r.data);
      if (j.confirmKey && j.structured) {  // confirm was sent but the answer was lost
        this.structured = j.structured;
        this.go('pending', { pendingText: t.wlUnsure });
        return;
      }
      this.go('compose', { message: t.wlRecovered });
      return;
    }
    if (r.status === 404) { clearJournal(); this.journal = null; return; }
    this.go('pending', { pendingText: t.wlNotSaved, message: describeError(r, t) });
  },

  applyDraft(d) {
    const { t } = this.data;
    const text = d.edited_transcript || d.raw_transcript || '';
    this.setData({ photoCount: d.photo_count || 0, transcript: text,
      photoLine: t.wlPhotos + ' ' + (d.photo_count || 0) + '/' + this.data.maxPhotos,
      sttLine: text ? t.wlSttDone + ': ' + text.slice(0, 40) : '', saveLine: t.wlDraft });
  },

  // ---------------------------------------------------------------- new log
  async newLog() {
    const { t } = this.data;
    if (this.busy) return;
    this.structured = null;
    this.journal = null;
    this.persist(newJournal());  // client_draft_id first: a retry after a lost response reuses the same draft
    this.go('compose', { photoCount: 0, transcript: '', photoLine: t.wlPhotos + ' 0/' + this.data.maxPhotos,
      sttLine: '', saveLine: t.wlDraft, message: '' });
    return this.ensureDraft();
  },

  async ensureDraft() {
    const { t } = this.data;
    if (this.journal && this.journal.draftId) return true;
    const r = await worklogClient.create(this.journal.clientDraftId, {});
    if (!r.ok) { this.setData({ message: t.wlOffline + ' · ' + describeError(r, t) }); return false; }
    this.persist({ draftId: r.data.id });
    return true;
  },

  // ---------------------------------------------------------------- photos (one tap = one photo)
  async takePhoto() {
    const { t } = this.data;
    if (this.busy) return;
    if (this.data.photoCount >= this.data.maxPhotos) { this.setData({ message: t.wlMaxPhotos }); return; }
    let photo;
    try {
      photo = await capturePhoto('default');  // interactive call site: invoked from this tap
    } catch (error) {
      this.setData({ message: t.errCamera + ' (' + String(error && error.message) + ')' });
      return;
    }
    this.lastPhoto = { photo, capturedAt: new Date().toISOString() };  // device clock, sent as captured_at
    this.setData({ photoLine: t.wlPhotoDone + ' · ' + t.wlPhotoUploading });
    return this.uploadLast();
  },

  async uploadLast() {
    const { t } = this.data;
    if (!this.lastPhoto || this.busy) return;
    this.busy = true;
    const ok = await this.ensureDraft();
    const r = ok ? await worklogClient.uploadPhoto(this.journal.draftId, this.lastPhoto.photo, this.lastPhoto.capturedAt) : null;
    this.busy = false;
    if (!r || !r.ok) {
      this.setData({ uploadFailed: true, photoLine: t.wlPhotoDone + ' · ' + t.wlPhotoFail, message: r ? describeError(r, t) : t.wlOffline });
      return;
    }
    this.lastPhoto = null;
    const n = r.data.duplicate ? this.data.photoCount : this.data.photoCount + 1;
    this.setData({ uploadFailed: false, photoCount: n, photoLine: t.wlPhotos + ' ' + n + '/' + this.data.maxPhotos + (r.data.duplicate ? ' · ' + t.wlDuplicate : ' · ' + t.wlPhotoDone),
      message: '' });
  },

  // ---------------------------------------------------------------- voice / text
  async voice() {
    const { t } = this.data;
    if (this.busy || this.listening) return;
    if (!speechAvailable()) { this.setData({ message: t.noSpeech + ' · ' + t.wlText }); return; }
    const view = this.data.view;
    this.listening = true;
    this.setData({ busyText: t.listening, message: '' });
    let text = '';
    try {
      text = await recognizeOnce(CONFIG.SPEECH_LANG, 15000);
    } catch (error) {
      this.setData({ busyText: '', message: t.noSpeech + ' (' + String(error && error.message) + ') · ' + t.wlText });
      return;
    } finally {
      this.listening = false;
    }
    if (this.data.view !== view) {
      this.setData({ busyText: '' });
      return;
    }
    this.setData({ busyText: '' });
    if (!text) { this.setData({ message: t.noSpeech + ' · ' + t.wlText }); return; }
    return this.showHeard(text, false);
  },

  // recognised text is shown first; nothing is sent until "use". Chinese-only text is never used.
  showHeard(text, fromHome) {
    const { t } = this.data;
    if (transcriptIssue(text) === 'non_korean') {
      this.go('compose', { message: t.heardLabel + ': ' + text + ' · ' + t.sttNonKorean });
      return;
    }
    this.method = 'device_stt';
    this.rawStt = text;
    this.go('heard', { heardText: text, fromVoice: Boolean(fromHome), message: fromHome ? t.wlFromVoice : t.wlDraftOnly });
  },

  useHeard() { return this.saveTranscript(this.rawStt, null, 'device_stt'); },

  editHeard() {
    this.go('text', { draftText: this.data.heardText });
  },

  openText() {
    this.rawStt = null;
    this.go('text', { draftText: this.data.transcript || '' });
  },

  onTextInput(event) {
    const v = event && event.detail ? event.detail.value : '';
    this.setData({ draftText: String(v || '').slice(0, 2000) });
  },

  async useText() {
    const text = (this.data.draftText || '').trim();
    if (!text) { this.setData({ message: this.data.t.wlNoText }); return; }
    if (this.rawStt) return this.saveTranscript(this.rawStt, text, 'device_stt');  // STT corrected by hand
    return this.saveTranscript(text, null, 'typed_hud');
  },

  async saveTranscript(raw, edited, method) {
    const { t } = this.data;
    if (this.busy) return;
    this.persist({ transcript: edited || raw, rawTranscript: raw, method });
    this.busy = true;
    const ok = await this.ensureDraft();
    const r = ok ? await worklogClient.transcript(this.journal.draftId, raw, edited, method) : null;
    this.busy = false;
    const text = edited || raw;
    if (!r || !r.ok) {
      this.go('compose', { transcript: text, sttLine: t.wlSttDone + ': ' + text.slice(0, 40),
        message: t.wlNotSaved + (r ? ' · ' + describeError(r, t) : '') });
      return;
    }
    this.go('compose', { transcript: text, sttLine: t.wlSttDone + ': ' + text.slice(0, 40), message: '' });
  },

  // ---------------------------------------------------------------- draft preview + review (nothing saved yet)
  tidy() { return this.structure('rules'); },
  tidyAi() { return this.structure('llm'); },
  tidyPhotoAi() { return this.structure('rules', true); },  // explicit request: photos are sent for AI analysis only here

  async structure(mode, analyzePhotos) {
    const { t } = this.data;
    if (this.busy) return;
    if (!this.data.transcript) { this.setData({ message: t.wlNoText }); return; }
    this.busy = true;
    this.go('busy', { busyText: t.loading });
    const r = await worklogClient.structure(this.journal.draftId, mode, analyzePhotos);
    this.busy = false;
    if (!r.ok) { this.go('compose', { busyText: '', message: describeError(r, t) }); return; }
    this.structured = r.data.preview;
    const pa = this.structured.photo_analysis || {};
    const aiNote = (mode === 'llm' && this.structured.structure_source === 'rules') ? t.wlAiOff
      : (analyzePhotos && pa.status !== 'ok') ? photoLineOf(this.structured, t) : '';
    this.showStep(0, aiNote || t.wlPreview);
  },

  showStep(i, message) {
    const steps = reviewSteps(this.structured, this.data.t);
    const idx = Math.max(0, Math.min(i, steps.length - 1));
    this.go('review', { busyText: '', stepIndex: idx, stepCount: steps.length, step: steps[idx],
      stepTitle: steps[idx].title + ' (' + (idx + 1) + '/' + steps.length + ')',
      message: message === undefined ? '' : message });
  },

  nextStep() {
    if (this.data.stepIndex + 1 >= this.data.stepCount) { this.go('saveq', { message: '' }); return; }
    this.showStep(this.data.stepIndex + 1);
  },

  prevStep() { this.showStep(this.data.stepIndex - 1); },

  openItem(event) {
    const ds = (event && event.currentTarget && event.currentTarget.dataset) || (event && event.target && event.target.dataset) || {};
    const id = (event && event.id) || ds.id;
    const it = (this.data.step.items || []).find((x) => x.id === id);
    if (!it) return;
    this.item = it;
    this.go('item', { itemText: it.text, itemFromPhoto: it.cat === PHOTO_CAT });
  },

  moveTo(event) {
    const ds = (event && event.currentTarget && event.currentTarget.dataset) || (event && event.target && event.target.dataset) || {};
    const to = (event && event.to !== undefined) ? event.to : ds.to;
    if (!this.item) return;
    const target = to === 'delete' ? null : to;
    if (target !== null && MOVE_TARGETS.indexOf(target) < 0) return;
    if (this.item.cat === PHOTO_CAT && target !== null && target !== 'observations') return;
    this.structured = moveItem(this.structured, this.item.cat, this.item.index, target);
    const keys = reviewSteps(this.structured, this.data.t).map((s) => s.key);
    const back = keys.indexOf(this.data.step.key);
    this.item = null;
    this.showStep(back >= 0 ? back : this.data.stepIndex);
  },

  keepEditing() { this.showStep(0); },

  // ---------------------------------------------------------------- save (the only write of the record)
  async save() {
    const { t } = this.data;
    if (this.busy || !this.structured || !this.journal || !this.journal.draftId) return;
    const key = this.journal.confirmKey || newIdempotencyKey('wlc');
    this.persist({ confirmKey: key, structured: this.structured });  // before sending: a lost answer can be checked
    this.busy = true;
    this.go('busy', { busyText: t.saving });
    const r = await worklogClient.confirm(this.journal.draftId, key, this.structured);
    this.busy = false;
    if (r.ok) return this.showSaved(r.data);
    const kind = r.error && r.error.kind;
    if (kind === 'NETWORK' || kind === 'TIMEOUT' || kind === 'BAD_RESPONSE' || r.status >= 500) {
      this.go('pending', { busyText: '', pendingText: t.wlUnsure, message: describeError(r, t) });
      return;
    }
    this.persist({ confirmKey: null });
    this.go('saveq', { busyText: '', message: describeError(r, t) });
  },

  async checkPending() {
    const { t } = this.data;
    if (this.busy || !this.journal) return;
    if (!this.journal.draftId) {  // never reached the server: create the draft and send the text again
      this.busy = true;
      const ok = await this.ensureDraft();
      this.busy = false;
      if (!ok) return;
      if (this.journal.transcript) await this.saveTranscript(this.journal.rawTranscript || this.journal.transcript,
        this.journal.rawTranscript && this.journal.rawTranscript !== this.journal.transcript ? this.journal.transcript : null,
        this.journal.method || 'typed_hud');
      return;
    }
    const r = await worklogClient.get(this.journal.draftId);
    if (r.ok && r.data.status === 'confirmed') return this.showSaved(r.data);
    if (r.ok && this.journal.confirmKey && this.journal.structured) {
      this.structured = this.journal.structured;
      return this.save();  // same key: the server stores it at most once
    }
    if (r.ok) { this.applyDraft(r.data); this.go('compose'); return; }
    this.setData({ message: describeError(r, t) });
  },

  showSaved(d, note) {
    const { t } = this.data;
    clearJournal();
    this.journal = null;
    this.savedSummary = (d.structured && d.structured.summary) || d.summary || '';
    this.go('saved', { busyText: '', saveLine: t.wlSaved,
      savedLines: [
        { id: '0', line: t.wlSaved + ' · ID ' + shortId(d.id) + ' · v' + d.version },
        { id: '1', line: localTime(d.confirmed_at) + ' · ' + t.wlPhotos + ' ' + d.photo_count },
        { id: '2', line: this.savedSummary.slice(0, 80) },
      ], message: note || '' });
  },

  readSummary() {
    const text = this.savedSummary || (this.detail && this.detail.summary) || '';
    if (!speakText(text)) this.setData({ message: this.data.t.ttsUnavailable });
  },

  async discard() {
    if (this.busy) return;
    const j = this.journal;
    clearJournal();
    this.journal = null;
    this.structured = null;
    if (j && j.draftId) await worklogClient.discard(j.draftId);  // draft only: never a confirmed record
    this.go('home', { message: this.data.t.cancelled, photoCount: 0, transcript: '', sttLine: '', photoLine: '' });
  },

  // ---------------------------------------------------------------- past logs
  async openList() { return this.loadList(this.data.listFilter, this.data.productFilter); },
  filterToday() { return this.loadList('today', this.data.productFilter); },
  filterWeek() { return this.loadList('week', this.data.productFilter); },
  filterAll() { return this.loadList('all', ''); },

  cycleProduct() {
    const opts = ['', '케어센스', '하이카디'];
    const next = opts[(opts.indexOf(this.data.productFilter) + 1) % opts.length];
    return this.loadList(this.data.listFilter, next);
  },

  async loadList(filter, product) {
    const { t } = this.data;
    const today = new Date();
    const iso = (d) => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    const params = { limit: '20', product };
    if (filter === 'today') params.date_from = iso(today);
    if (filter === 'week') params.date_from = iso(new Date(today.getTime() - 6 * 86400000));
    this.go('busy', { busyText: t.loading });
    const r = await worklogClient.list(params);
    if (!r.ok) { this.go('home', { busyText: '', message: describeError(r, t) }); return; }
    const listItems = r.data.items.map((x) => ({ id: x.id, line: listLine(x) }));
    this.go('list', { busyText: '', listFilter: filter, productFilter: product, listItems,
      productLabel: t.wlProduct + ': ' + (product || t.wlAll),
      message: listItems.length ? '' : t.wlEmpty });
  },

  async openDetail(event) {
    const { t } = this.data;
    const ds = (event && event.currentTarget && event.currentTarget.dataset) || (event && event.target && event.target.dataset) || {};
    const id = (event && event.id) || ds.id;
    if (!id) return;
    const r = await worklogClient.get(id);
    if (!r.ok) { this.setData({ message: describeError(r, t) }); return; }
    const s = r.data.structured || {};
    this.detail = r.data;
    const lines = [r.data.work_date + ' · ' + (s.work_type || '') + ' · ' + (s.status || '')];
    [['observations', t.wlObs], ['actions_completed', t.wlDone], ['follow_up_actions', t.wlTodo], ['actions_unclear', t.wlUnclear]]
      .forEach(([k, label]) => { if ((s[k] || []).length) lines.push(label + ': ' + s[k].join('; ')); });
    lines.push(t.wlPhotos + ' ' + r.data.photo_count + ' · v' + r.data.version);
    this.go('detail', { detailLines: lines.map((line, i) => ({ id: String(i), line })) });
  },

  backToList() { this.go('list'); },

  goCompose() { this.go('compose', { message: '' }); },
};
</script>

<page>
  <view class="screen">
    <view class="top">
      <text class="title">{{t.worklog}}</text>
      <text class="mode">{{saveLine}}</text>
    </view>
    <text class="label" ink:if="{{keySelection}}">› {{keySelection}}</text>

    <view class="body" ink:if="{{view === 'home'}}">
      <view class="actions">
        <button tabindex="1" class="act primary" bindtap="newLog">{{t.wlNew}}</button>
        <button tabindex="2" class="act" bindtap="openList">{{t.wlList}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'compose'}}">
      <text class="line">{{photoLine}}</text>
      <text class="line" ink:if="{{sttLine}}">{{sttLine}}</text>
      <view class="actions">
        <button tabindex="3" class="act" bindtap="takePhoto">{{t.wlPhoto}}</button>
        <button tabindex="4" class="act primary" bindtap="voice">{{t.wlVoice}}</button>
        <button tabindex="5" class="act" bindtap="openText">{{t.wlText}}</button>
        <button tabindex="6" class="act" ink:if="{{transcript}}" bindtap="tidy">{{t.wlTidy}}</button>
        <button tabindex="7" class="act" ink:if="{{transcript && aiAvailable}}" bindtap="tidyAi">{{t.wlTidyAi}}</button>
        <button tabindex="8" class="act" ink:if="{{transcript && photoCount > 0 && photoAiAvailable}}" bindtap="tidyPhotoAi">{{t.wlTidyPhotoAi}}</button>
        <button tabindex="9" class="act" bindtap="uploadLast" ink:if="{{uploadFailed}}">{{t.wlRetryUpload}}</button>
        <button tabindex="10" class="act" bindtap="discard">{{t.wlDiscard}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'heard'}}">
      <text class="label">{{t.wlHeard}}</text>
      <text class="name">{{heardText}}</text>
      <view class="actions">
        <button tabindex="11" class="act primary" bindtap="useHeard">{{t.wlUse}}</button>
        <button tabindex="12" class="act" bindtap="voice">{{t.wlSayAgain}}</button>
        <button tabindex="13" class="act" bindtap="editHeard">{{t.wlEditText}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'text'}}">
      <textarea tabindex="14" class="input" value="{{draftText}}" placeholder="{{t.wlTextHint}}" maxLength="2000" bindinput="onTextInput" />
      <view class="actions">
        <button tabindex="15" class="act primary" bindtap="useText">{{t.wlUse}}</button>
        <button tabindex="16" class="act" bindtap="goCompose">{{t.cancel}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'review'}}">
      <text class="label">{{stepTitle}}</text>
      <scroll-view class="list" scroll-y="true">
        <text ink:for="{{step.lines}}" class="line">{{item}}</text>
        <button tabindex="{{100 + index}}" ink:for="{{step.items}}" class="row {{item.text === keySelection ? 'sel' : ''}}" data-id="{{item.id}}" bindtap="openItem">{{item.text}}</button>
      </scroll-view>
      <view class="actions">
        <button tabindex="17" class="act primary" bindtap="nextStep">{{t.wlNext}}</button>
        <button tabindex="18" class="act" ink:if="{{stepIndex > 0}}" bindtap="prevStep">{{t.wlPrev}}</button>
        <button tabindex="19" class="act" bindtap="goCompose">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'item'}}">
      <text class="label">{{t.wlItemQ}}</text>
      <text class="name">{{itemText}}</text>
      <view class="actions">
        <button tabindex="20" class="act" data-to="observations" bindtap="moveTo">{{t.wlToObs}}</button>
        <button tabindex="21" class="act" ink:if="{{!itemFromPhoto}}" data-to="actions_completed" bindtap="moveTo">{{t.wlToDone}}</button>
        <button tabindex="22" class="act" ink:if="{{!itemFromPhoto}}" data-to="follow_up_actions" bindtap="moveTo">{{t.wlToTodo}}</button>
        <button tabindex="23" class="act" ink:if="{{!itemFromPhoto}}" data-to="actions_unclear" bindtap="moveTo">{{t.wlToUnclear}}</button>
        <button tabindex="24" class="act" data-to="delete" bindtap="moveTo">{{t.wlDelete}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'saveq'}}">
      <text class="name">{{t.wlSaveQ}}</text>
      <text class="line">{{t.wlPhotos}} {{photoCount}} {{t.wlAttached}} · {{t.wlDraft}}</text>
      <view class="actions">
        <button tabindex="25" class="act primary" bindtap="save">{{t.wlSave}}</button>
        <button tabindex="26" class="act" bindtap="keepEditing">{{t.wlKeepEditing}}</button>
        <button tabindex="27" class="act" bindtap="discard">{{t.wlDiscard}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'saved'}}">
      <text ink:for="{{savedLines}}" class="line">{{item.line}}</text>
      <view class="actions">
        <button tabindex="28" class="act" bindtap="readSummary">{{t.wlRead}}</button>
        <button tabindex="29" class="act primary" bindtap="newLog">{{t.wlNew}}</button>
        <button tabindex="30" class="act" bindtap="openList">{{t.wlList}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'pending'}}">
      <text class="name">{{pendingText}}</text>
      <view class="actions">
        <button tabindex="31" class="act primary" bindtap="checkPending">{{t.wlCheck}}</button>
        <button tabindex="32" class="act" bindtap="discard">{{t.wlDiscard}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'list'}}">
      <scroll-view class="list" scroll-y="true">
        <button tabindex="{{100 + index}}" ink:for="{{listItems}}" class="row {{item.line === keySelection ? 'sel' : ''}}" data-id="{{item.id}}" bindtap="openDetail">{{item.line}}</button>
      </scroll-view>
      <view class="actions">
        <button tabindex="33" class="act" bindtap="filterToday">{{t.wlToday}}</button>
        <button tabindex="34" class="act" bindtap="filterWeek">{{t.wlWeek}}</button>
        <button tabindex="35" class="act" bindtap="filterAll">{{t.wlAll}}</button>
        <button tabindex="36" class="act" bindtap="cycleProduct">{{productLabel}}</button>
        <button tabindex="37" class="act" bindtap="goHome">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'detail'}}">
      <scroll-view class="list" scroll-y="true">
        <text ink:for="{{detailLines}}" class="line">{{item.line}}</text>
      </scroll-view>
      <view class="actions">
        <button tabindex="38" class="act" bindtap="readSummary">{{t.wlRead}}</button>
        <button tabindex="39" class="act" bindtap="backToList">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'noserver'}}">
      <text class="name">{{t.wlOffline}}</text>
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
.status {
  color: #40ff5e;
  font-size: 13px;
  line-height: 18px;
}
</style>
