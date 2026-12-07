<script def>
{
  "navigationBarTitleText": "Meal Analysis",
  "description": "Before/after meal photos: start a meal, take a before photo, get food-name candidates from the on-device multimodal model (or the server, or label manually), confirm or change them and optional serving grams, take an after photo, and show the estimated eaten share and, when grams are known, estimated nutrients. The header shows AI ON / AI OFF (manual) / SERVER offline. Results are estimates, not measurements."
}
</script>

<script setup>
import { describeError, isServerConfigured } from '../../lib/api-client.js';
import { dateLabel, diaryClient } from '../../lib/diary-client.js';
import { CONFIG } from '../../lib/config.js';
import { capturePhoto } from '../../lib/device.js';
import { onDeviceAvailability, photoDataUrl, recognizeOnDevice, serverImageDataUrl } from '../../lib/food-vision-client.js';
import { strings } from '../../lib/i18n.js';
import {
  GRAM_OPTIONS, foodChoices, foodLine, foodRowText, forgetSession, mealClient, positionText, recallSession, rememberSession,
  sourceTag, whyText, totalsText,
} from '../../lib/meal-client.js';

export default {
  data: {
    t: {},
    view: 'start', // start | before | foods | label | after | busy | result | logmeal | noserver
    sessionShort: '',
    regions: [],
    message: '',
    busyText: '',
    resultLines: [],
    resultSummary: '',
    resultWarnings: [],
    isDemo: false,
    canAnalyze: false,
    aiMode: 'CHECKING', // CHECKING | AI_ON_DEVICE | AI_ON_SERVER | AI_DEMO | AI_OFF | OFFLINE
    aiText: '',
    foods: [],
    foodsTitle: '',
    resultGuide: '',
    needsCheck: false,
  },

  onLoad() {
    this.sid = null;
    this.busy = false;
    this.labelOptions = [];
    this.prompt = '';
    this.recognition = null;
    const t = strings();
    this.setData({ t, aiText: t.aiChecking });
  },

  async onShow() {
    if (!isServerConfigured()) { this.setData({ view: 'noserver', aiMode: 'AI_OFF', aiText: this.data.t.aiOff }); return; }
    await this.refreshAi();
    if (this.sid) return;
    const sid = recallSession();
    if (sid) return this.resume(sid);
  },

  // Header badge: never says "AI" unless a model will actually be asked. On-device availability() only says a
  // model config exists; whether it reads images is learned from the first real image prompt (see recognizeBefore).
  async refreshAi() {
    const { t } = this.data;
    const mode = CONFIG.FOOD_VISION_MODE || 'auto';
    const cap = await mealClient.visionCapabilities();
    if (!cap.ok) {
      const offline = cap.error && (cap.error.kind === 'NETWORK' || cap.error.kind === 'TIMEOUT');
      this.setData({ aiMode: offline ? 'OFFLINE' : 'AI_OFF', aiText: offline ? t.serverOffline : t.aiOff });
      return;
    }
    this.prompt = cap.data.prompt || '';
    this.serverAi = cap.data.external && cap.data.external.available ? (cap.data.external.is_demo ? 'AI_DEMO' : 'AI_ON_SERVER') : null;
    this.deviceAi = mode === 'auto' && !this.deviceImageFailed ? (await onDeviceAvailability()) === 'available' : false;
    let aiMode = 'AI_OFF';
    if (mode !== 'off') aiMode = this.deviceAi ? 'AI_ON_DEVICE' : (this.serverAi || 'AI_OFF');
    const text = { AI_ON_DEVICE: t.aiOnDevice, AI_ON_SERVER: t.aiOnServer, AI_DEMO: t.aiDemo, AI_OFF: t.aiOff }[aiMode];
    this.setData({ aiMode, aiText: text });
  },

  onKeyUp(event) {
    if (event && event.code === 'Backspace' && (this.data.view === 'label' || this.data.view === 'foods')) {
      if (event.preventDefault) event.preventDefault();
      this.setData({ view: 'before' });
    }
  },

  // ---------------------------------------------------------------- session
  async startMeal() {
    const { t } = this.data;
    if (this.busy) return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.loading, message: '' });
    const r = await mealClient.createSession();
    this.busy = false;
    if (!r.ok) { this.setData({ view: 'start', busyText: '', message: describeError(r, t) }); return; }
    this.sid = r.data.session_id;
    rememberSession(this.sid);
    this.confirmedAllEaten = [];
    this.setData({ view: 'before', busyText: '', sessionShort: this.sid.slice(0, 6), regions: [], resultLines: [] });
  },

  async resume(sid) {
    const { t } = this.data;
    const r = await mealClient.getSession(sid);
    if (!r.ok) { forgetSession(); this.setData({ view: 'start', message: r.status === 404 ? '' : describeError(r, t) }); return; }
    this.sid = sid;
    const s = r.data;
    this.setData({ sessionShort: sid.slice(0, 6) });
    if (s.status === 'created') { this.setData({ view: 'before' }); return; }
    if (s.status === 'before_captured') {
      const detected = (s.photos.before && s.photos.before.detected_regions) || [];
      this.buildRegions(detected, null);
      this.setData({ view: 'label' });
      return;
    }
    if (s.status === 'after_captured') { this.setData({ view: 'after', canAnalyze: true }); return; }
    const res = await mealClient.results(sid);
    if (res.ok) this.showResult(res.data); else this.setData({ view: 'after', canAnalyze: true });
  },

  restart() {
    forgetSession();
    this.sid = null;
    this.confirmedAllEaten = [];
    this.setData({ view: 'start', message: '', regions: [], resultLines: [], resultWarnings: [], canAnalyze: false });
  },

  // ---------------------------------------------------------------- photos
  async captureBefore() { return this.capture('before'); },

  async captureAfter() { return this.capture('after'); },

  async capture(kind) {
    const { t } = this.data;
    if (this.busy || !this.sid) return;
    this.busy = true;
    const backView = kind === 'before' ? 'before' : 'after';
    let photo;
    try {
      photo = await capturePhoto('telephoto'); // interactive call site: invoked from a tap
    } catch (error) {
      this.busy = false;
      this.setData({ view: backView, message: t.errCamera + ' (' + String(error && error.message) + ')' });
      return;
    }
    this.setData({ view: 'busy', busyText: t.uploading, message: '' });
    const wantAi = kind === 'before' && this.data.aiMode !== 'AI_OFF' && (CONFIG.FOOD_VISION_MODE || 'auto') !== 'off';
    const r = await mealClient.uploadPhoto(this.sid, kind, photo, { visionImage: wantAi && this.deviceAi });
    if (!r.ok) { this.busy = false; this.setData({ view: backView, busyText: '', message: describeError(r, t) }); return; }
    if (kind === 'before') {
      this.buildRegions(r.data.detected_regions || [], r.data.label_options || []);
      if (wantAi) await this.recognizeBefore(photo, r.data);
      else this.setData({ view: 'label', busyText: '' });
      this.busy = false;
      return;
    }
    this.busy = false;
    this.setData({ view: 'after', busyText: '', canAnalyze: true });
    return this.analyze();
  },

  // ---------------------------------------------------------------- AI food candidates (Task 2)
  // on-device LanguageModel (image prompt) -> server provider -> manual labels. Nothing is saved until "Confirm".
  async recognizeBefore(photo, upload) {
    const { t } = this.data;
    this.setData({ view: 'busy', busyText: t.recognizing });
    let body = { source: 'auto' };
    if (this.deviceAi) {
      const dataUrl = serverImageDataUrl(upload.vision_image) || photoDataUrl(photo);
      const res = await recognizeOnDevice({ dataUrl, prompt: this.prompt, timeoutMs: CONFIG.FOOD_VISION_TIMEOUT_MS });
      if (res.status === 'MODEL_UNAVAILABLE' || res.status === 'IMAGE_UNSUPPORTED') this.deviceImageFailed = true;
      body = res.rawText
        ? { source: 'on_device_vlm', raw_text: res.rawText, latency_ms: res.latencyMs }
        : { source: 'on_device_vlm', device_status: res.status, latency_ms: res.latencyMs };
    }
    const r = await mealClient.recognizeFoods(this.sid, body);
    if (!r.ok) {
      this.setData({ view: 'label', busyText: '', message: t.aiFailed + ' (' + describeError(r, t) + ') - ' + t.aiOff });
      return;
    }
    const rec = r.data;
    this.recognition = rec;
    if (this.deviceImageFailed) await this.refreshAi();
    if (!rec.foods.length) {
      const why = rec.status === 'no_food' ? t.aiNoFood : t.aiFailed + ' (' + rec.status + ')';
      this.setData({ view: 'label', busyText: '', message: why + ' - ' + t.aiOff });
      return;
    }
    const foods = rec.foods.map((f) => {
      const row = { tempId: f.temp_id, choices: foodChoices(f), choiceIndex: 0, excluded: false, gramsIndex: 0,
        position: f.location_hint, hasRegion: Boolean(f.region), region: f.region, regionSource: f.region_source,
        aiLabel: f.label_ko, warn: (f.warnings || []).length > 0, evidence: f.evidence || '' };
      row.text = foodRowText(row, t, CONFIG.UI_LANG);
      row.toggleText = t.exclude;
      return row;
    });
    const privacy = (rec.warnings || []).some((w) => String(w).indexOf('privacy') === 0);
    this.setData({ view: 'foods', busyText: '', foods, foodsTitle: rec.is_demo ? t.foodsTitleDemo : t.foodsTitle,
      message: privacy ? t.privacyWarn : '' });
  },

  _updateFood(i, patch) {
    const foods = this.data.foods.slice();
    const row = Object.assign({}, foods[i], patch);
    row.text = foodRowText(row, this.data.t, CONFIG.UI_LANG);
    row.toggleText = row.excluded ? this.data.t.include : this.data.t.exclude;
    foods[i] = row;
    this.setData({ foods });
  },

  changeFood(event) {
    const i = this._idx(event);
    const row = this.data.foods[i];
    if (!row || row.excluded) return;
    this._updateFood(i, { choiceIndex: (row.choiceIndex + 1) % row.choices.length });
  },

  toggleFood(event) {
    const i = this._idx(event);
    if (!this.data.foods[i]) return;
    this._updateFood(i, { excluded: !this.data.foods[i].excluded });
  },

  cycleFoodGrams(event) {
    const i = this._idx(event);
    const row = this.data.foods[i];
    if (!row || row.excluded) return;
    this._updateFood(i, { gramsIndex: (row.gramsIndex + 1) % GRAM_OPTIONS.length });
  },

  async confirmFoods() {
    const { t } = this.data;
    if (this.busy) return;
    const rec = this.recognition || {};
    const items = this.data.foods.filter((f) => !f.excluded).map((f) => {
      const c = f.choices[f.choiceIndex];
      const item = { label: c.name, recognition_source: rec.recognition_source, ai_label: f.aiLabel,
        region_source: f.regionSource, recognition_id: rec.recognition_id };
      if (c.refId) item.nutrition_ref_id = c.refId;
      if (f.region) item.before_region = f.region;
      const g = GRAM_OPTIONS[f.gramsIndex];
      if (g) { item.initial_serving_grams = g; item.serving_source = 'user'; }
      return item;
    });
    if (!items.length) { this.setData({ message: t.keepOne }); return; }
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.saving });
    const r = await mealClient.setItems(this.sid, items);
    this.busy = false;
    if (!r.ok) { this.setData({ view: 'foods', busyText: '', message: describeError(r, t) }); return; }
    this.setData({ view: 'after', busyText: '', message: '' });
  },

  manualLabels() {
    this.setData({ view: 'label', message: this.data.t.aiOff });
  },

  retakeBefore() {
    if (this.busy) return;
    this.recognition = null;
    this.setData({ view: 'before', foods: [], message: '' });
  },

  retakeAfter() {
    if (this.busy) return;
    this.confirmedAllEaten = [];  // a new after photo needs a new look
    this.setData({ view: 'after', resultGuide: '', message: '' });
  },

  // ---------------------------------------------------------------- labelling
  buildRegions(detected, labelOptions) {
    const { t } = this.data;
    if (labelOptions) this.labelOptions = [{ id: null, food_name: '-' }].concat(labelOptions);
    if (!this.labelOptions.length) this.labelOptions = [{ id: null, food_name: '-' }];
    const regions = detected.map((d) => ({
      id: d.id, region: d.region, labelIndex: 0, gramsIndex: 0,
      text: this.regionText(d.id, d.position, 0, 0),
      position: d.position,
    }));
    this.setData({ regions, message: regions.length ? '' : t.unrecognized });
  },

  regionText(id, position, labelIndex, gramsIndex) {
    const { t } = this.data;
    const label = this.labelOptions[labelIndex] ? this.labelOptions[labelIndex].food_name : '-';
    const g = GRAM_OPTIONS[gramsIndex];
    return id + ' ' + positionText(position, CONFIG.UI_LANG) + '  ' + t.label + ': ' + label + '  ' + t.grams + ': ' + (g ? g + 'g' : t.gramsNone);
  },

  _idx(event) {
    if (event && typeof event.index === 'number') return event.index;
    const ds = (event && event.currentTarget && event.currentTarget.dataset) || (event && event.target && event.target.dataset) || {};
    return parseInt(ds.index, 10);
  },

  _updateRegion(i, patch) {
    const regions = this.data.regions.slice();
    const r = Object.assign({}, regions[i], patch);
    r.text = this.regionText(r.id, r.position, r.labelIndex, r.gramsIndex);
    regions[i] = r;
    this.setData({ regions });
  },

  cycleLabel(event) {
    const i = this._idx(event);
    if (!(i >= 0) || !this.data.regions[i]) return;
    this._updateRegion(i, { labelIndex: (this.data.regions[i].labelIndex + 1) % this.labelOptions.length });
  },

  cycleGrams(event) {
    const i = this._idx(event);
    if (!(i >= 0) || !this.data.regions[i]) return;
    this._updateRegion(i, { gramsIndex: (this.data.regions[i].gramsIndex + 1) % GRAM_OPTIONS.length });
  },

  async saveItems() {
    const { t } = this.data;
    if (this.busy) return;
    const items = this.data.regions.filter((r) => r.labelIndex > 0).map((r) => {
      const opt = this.labelOptions[r.labelIndex];
      const item = { label: opt.food_name, nutrition_ref_id: opt.id, before_region: r.region };
      const g = GRAM_OPTIONS[r.gramsIndex];
      if (g) { item.initial_serving_grams = g; item.serving_source = 'user'; }
      return item;
    });
    if (!items.length) { this.setData({ view: 'after', message: t.skipLabels }); return; }
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.saving });
    const r = await mealClient.setItems(this.sid, items);
    this.busy = false;
    if (!r.ok) { this.setData({ view: 'label', busyText: '', message: describeError(r, t) }); return; }
    this.setData({ view: 'after', busyText: '', message: '' });
  },

  skipLabels() {
    this.setData({ view: 'after', message: this.data.t.skipLabels });
  },

  // ---------------------------------------------------------------- analysis
  async analyze() {
    const { t } = this.data;
    if (this.busy || !this.sid) return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.analyzing });
    const r = await mealClient.analyze(this.sid, 'auto', this.confirmedAllEaten || []);
    this.busy = false;
    if (!r.ok) { this.setData({ view: 'after', busyText: '', canAnalyze: true, message: describeError(r, t) }); return; }
    this.showResult(r.data);
  },

  // the after photo showed no food for this item: only the wearer can say it was all eaten (then it is 100 %)
  confirmAllEaten(event) {
    const i = this._idx(event);
    const row = (this.data.resultLines || [])[i];
    if (!row || !row.confirmable || this.busy) return;
    this.confirmedAllEaten = (this.confirmedAllEaten || []).concat([i]);
    return this.analyze();
  },

  // ---------------------------------------------------------------- log the analysed meal in the diary
  chooseLogMeal() {
    if (!this.sid || this.busy) return;
    this.setData({ view: 'logmeal', message: '' });
  },

  async logMealAs(event) {
    const { t } = this.data;
    const ds = (event && event.currentTarget && event.currentTarget.dataset) || (event && event.target && event.target.dataset) || {};
    const meal = (event && event.meal) || ds.meal;
    if (!meal || this.busy || !this.sid) return;
    this.busy = true;
    this.setData({ view: 'busy', busyText: t.saving });
    const r = await diaryClient.fromSession(this.sid, meal); // idempotent per analysis on the server
    this.busy = false;
    if (!r.ok) { this.setData({ view: 'result', busyText: '', message: describeError(r, t) }); return; }
    this.setData({ view: 'result', busyText: '', message: t.saved + ': ' + dateLabel(r.data.log.log_date, r.data.log.meal_type, CONFIG.UI_LANG) });
  },

  backToResult() {
    this.setData({ view: 'result' });
  },

  showResult(res) {
    const { t } = this.data;
    const lines = (res.foods || []).slice(0, 6).map((f, i) => ({ id: String(i), line: sourceTag(f, t) + foodLine(f, t) + whyText(f, t),
      confirmable: f.needs_user_confirmation === 'all_eaten' }));
    const all = (res.foods || []).reduce((acc, f) => acc.concat(f.warnings || []), (res.warnings || []).slice());
    const misaligned = all.some((w) => /^(alignment_failed|camera_distance_changed|after_area_larger_than_before)/.test(String(w)));
    let summary = t.estimate + ' · ' + res.confidence;
    const tot = totalsText(res, t);
    if (tot) summary += ' · ' + tot;
    const warnings = (res.warnings || []).slice(0, 3).map((w, i) => ({ id: String(i), line: '! ' + String(w).slice(0, 60) }));
    this.setData({ view: 'result', busyText: '', resultLines: lines, resultSummary: summary, resultWarnings: warnings, isDemo: Boolean(res.is_demo),
      needsCheck: lines.some((l) => l.confirmable),
      resultGuide: misaligned ? t.retakeGuide : '' });
  },
};
</script>

<page>
  <view class="screen">
    <view class="top">
      <text class="title">{{t.meal}}</text>
      <text class="mode">{{aiText}} {{sessionShort}}</text>
    </view>

    <view class="body" ink:if="{{view === 'start'}}">
      <view class="actions">
        <button tabindex="1" class="act primary" bindtap="startMeal">{{t.newMeal}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'before'}}">
      <text class="name">{{t.before}}</text>
      <view class="actions">
        <button tabindex="2" class="act primary" bindtap="captureBefore">{{t.before}}</button>
        <button tabindex="3" class="act" bindtap="restart">{{t.restart}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'foods'}}">
      <text class="label">{{foodsTitle}}</text>
      <scroll-view class="list" scroll-y="true">
        <view ink:for="{{foods}}" class="region">
          <text class="line">{{item.text}}</text>
          <view class="actions">
            <button tabindex="{{100 + index * 3 + 0}}" class="act small" data-index="{{index}}" bindtap="changeFood">{{t.change}}</button>
            <button tabindex="{{100 + index * 3 + 1}}" class="act small" data-index="{{index}}" bindtap="toggleFood">{{item.toggleText}}</button>
            <button tabindex="{{100 + index * 3 + 2}}" class="act small" data-index="{{index}}" bindtap="cycleFoodGrams">{{t.grams}}</button>
          </view>
        </view>
      </scroll-view>
      <view class="actions">
        <button tabindex="4" class="act primary" bindtap="confirmFoods">{{t.saveItems}}</button>
        <button tabindex="5" class="act" bindtap="retakeBefore">{{t.retake}}</button>
        <button tabindex="6" class="act" bindtap="manualLabels">{{t.manualLabel}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'label'}}">
      <text class="label">{{t.regions}}</text>
      <scroll-view class="list" scroll-y="true">
        <view ink:for="{{regions}}" class="region">
          <text class="line">{{item.text}}</text>
          <view class="actions">
            <button tabindex="{{100 + index * 2}}" class="act small" data-index="{{index}}" bindtap="cycleLabel">{{t.label}}</button>
            <button tabindex="{{101 + index * 2}}" class="act small" data-index="{{index}}" bindtap="cycleGrams">{{t.grams}}</button>
          </view>
        </view>
      </scroll-view>
      <view class="actions">
        <button tabindex="7" class="act primary" bindtap="saveItems">{{t.saveItems}}</button>
        <button tabindex="8" class="act" bindtap="skipLabels">{{t.skipLabels}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'after'}}">
      <text class="name">{{t.after}}</text>
      <view class="actions">
        <button tabindex="9" class="act primary" bindtap="captureAfter">{{t.after}}</button>
        <button tabindex="10" class="act" ink:if="{{canAnalyze}}" bindtap="analyze">{{t.analyze}}</button>
        <button tabindex="11" class="act" bindtap="restart">{{t.restart}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'result'}}">
      <text class="name">{{t.resultTitle}}</text>
      <text class="meta">{{resultSummary}}</text>
      <text class="badge" ink:if="{{isDemo}}">{{t.demo}}</text>
      <scroll-view class="list" scroll-y="true">
        <view ink:for="{{resultLines}}" class="region">
          <text class="line">{{item.line}}</text>
          <button tabindex="{{index + 100}}" class="act small" ink:if="{{item.confirmable}}" data-index="{{index}}" bindtap="confirmAllEaten">{{t.confirmAllEaten}}</button>
        </view>
        <text ink:for="{{resultWarnings}}" class="warn">{{item.line}}</text>
      </scroll-view>
      <text class="warn" ink:if="{{resultGuide}}">{{resultGuide}}</text>
      <view class="actions">
        <button tabindex="12" class="act" ink:if="{{resultGuide || needsCheck}}" bindtap="retakeAfter">{{t.retakeAfter}}</button>
        <button tabindex="13" class="act primary" bindtap="chooseLogMeal">{{t.logMeal}}</button>
        <button tabindex="14" class="act" bindtap="analyze">{{t.analyze}}</button>
        <button tabindex="15" class="act" bindtap="restart">{{t.newMeal}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'logmeal'}}">
      <text class="name">{{t.chooseMeal}}</text>
      <view class="actions">
        <button tabindex="16" class="act" data-meal="breakfast" bindtap="logMealAs">{{t.breakfast}}</button>
        <button tabindex="17" class="act" data-meal="lunch" bindtap="logMealAs">{{t.lunch}}</button>
        <button tabindex="18" class="act" data-meal="dinner" bindtap="logMealAs">{{t.dinner}}</button>
        <button tabindex="19" class="act" data-meal="snack" bindtap="logMealAs">{{t.snack}}</button>
        <button tabindex="20" class="act" bindtap="backToResult">{{t.back}}</button>
      </view>
    </view>

    <view class="body" ink:elif="{{view === 'noserver'}}">
      <text class="name">{{t.needServer}}</text>
      <text class="meta">{{t.errNotConfigured}}</text>
    </view>

    <view class="body" ink:else>
      <text class="name">{{busyText}}</text>
    </view>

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
.name {
  color: #40ff5e;
  font-size: 20px;
  line-height: 26px;
  font-weight: 500;
}
.meta {
  color: rgba(64, 255, 94, 0.72);
  font-family: monospace;
  font-size: 12px;
  line-height: 16px;
}
.badge {
  color: #40ff5e;
  font-size: 11px;
  line-height: 14px;
  letter-spacing: 0.08em;
  border: 1px solid #40ff5e;
  border-radius: 2px;
  padding: 0 4px;
}
.list {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.region {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 4px 0;
  border-bottom: 1px solid rgba(64, 255, 94, 0.24);
}
.line {
  color: rgba(64, 255, 94, 0.72);
  font-size: 13px;
  line-height: 18px;
}
.warn {
  color: rgba(64, 255, 94, 0.48);
  font-size: 11px;
  line-height: 15px;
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
.small {
  font-size: 12px;
  line-height: 16px;
  padding: 3px 8px;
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
