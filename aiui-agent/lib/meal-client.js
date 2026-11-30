// Meal before/after API client. Image processing runs on the server only.
import { request, uploadImage } from './api-client.js';
import { readJson, remove, writeJson } from './storage.js';

const base = '/api/v1/meals';
const SESSION_KEY = 'meal.session.v1';

export const GRAM_OPTIONS = [null, 100, 150, 200, 250, 300];

export const mealClient = {
  createSession() { return request(base + '/sessions', { method: 'POST', json: {} }); },
  getSession(sid) { return request(base + '/' + sid); },
  uploadPhoto(sid, kind, photo, opts) {
    const q = opts && opts.visionImage ? '?vision_image=1' : '';
    return uploadImage(base + '/' + sid + '/photos/' + kind + q, photo, kind + '.jpg');
  },
  visionCapabilities() { return request(base + '/vision-capabilities'); },
  // Validation + nutrition names + region links on the server. Writes no items (the wearer confirms first).
  recognizeFoods(sid, body) { return request(base + '/' + sid + '/recognize-foods', { method: 'POST', json: body, timeoutMs: 60000 }); },
  setItems(sid, items) { return request(base + '/' + sid + '/items', { method: 'POST', json: { items } }); },
  // confirmedAllEaten: positions of foods the wearer confirmed as completely eaten (used only where the after photo
  // showed no food; an undetected after area is never counted as 100 % on its own)
  analyze(sid, method, confirmedAllEaten) {
    return request(base + '/' + sid + '/analyze', { method: 'POST',
      json: { method: method || 'auto', confirmed_all_eaten: confirmedAllEaten || [] }, timeoutMs: 60000 });
  },
  results(sid) { return request(base + '/' + sid + '/results'); },
};

export function rememberSession(sid) { return writeJson(SESSION_KEY, { sid, at: new Date().toISOString() }); }
export function recallSession() { const v = readJson(SESSION_KEY, null); return v && v.sid ? v.sid : null; }
export function forgetSession() { return remove(SESSION_KEY); }

const POS_KO = { 'top-left': '좌상', 'top-center': '중상', 'top-right': '우상', 'bottom-left': '좌하', 'bottom-center': '중하', 'bottom-right': '우하' };

export function positionText(position, lang) {
  return lang === 'en' ? String(position || '') : (POS_KO[position] || String(position || ''));
}

// HUD line for one analysed food. Never invents numbers: null stays "n/a".
export function foodLine(f, t) {
  const pct = f.estimated_consumed_ratio === null || f.estimated_consumed_ratio === undefined
    ? t.notComputable : Math.round(f.estimated_consumed_ratio * 100) + '%';
  let tail;
  if (f.estimated_consumed_grams === null || f.estimated_consumed_grams === undefined) {
    tail = f.estimated_consumed_ratio === null ? '' : ' · ' + t.gramsNone;
  } else {
    tail = ' · ' + Math.round(f.estimated_consumed_grams) + 'g';
    if (f.kcal !== null && f.kcal !== undefined) tail += ' · ' + Math.round(f.kcal) + 'kcal';
  }
  return f.label + ' ' + t.consumed + ' ' + pct + tail + (f.is_demo ? ' [' + t.demo + ']' : '') + (f.warnings && f.warnings.length ? ' !' : '');
}

const POS9_KO = { 'top-left': '좌상', 'top-center': '중상', 'top-right': '우상', 'center-left': '좌중', center: '가운데',
  'center-right': '우중', 'bottom-left': '좌하', 'bottom-center': '중하', 'bottom-right': '우하' };

// One AI candidate row -> choices the wearer can cycle: model label, its alternatives, nutrition-table names.
export function foodChoices(f) {
  const out = [];
  const add = (name, refId) => { if (name && !out.some((o) => o.name === name)) out.push({ name, refId: refId || null }); };
  const n = f.nutrition || {};
  add(f.label_ko, n.exact_ref_id);
  (f.alternatives || []).forEach((a) => {
    const c = (n.candidates || []).find((x) => x.via_alternative === a || x.food_name === a);
    add(a, c ? c.id : null);
  });
  (n.candidates || []).forEach((c) => add(c.food_name, c.id));
  return out;
}

export function foodRowText(row, t, lang) {
  if (row.excluded) return row.tempId + ' ' + row.choices[row.choiceIndex].name + ' · ' + t.excluded;
  const c = row.choices[row.choiceIndex];
  const pos = row.position ? (lang === 'en' ? row.position : (POS9_KO[row.position] || row.position)) : '';
  const g = GRAM_OPTIONS[row.gramsIndex];
  return row.tempId + ' ' + c.name + (pos ? ' · ' + pos : '') + ' · ' + (c.refId ? t.nutritionOf + ' OK' : t.nutritionNone)
    + ' · ' + (g ? g + 'g' : t.gramsNone) + (row.hasRegion ? '' : ' · ' + t.noRegion) + (row.warn ? ' !' : '');
}

export function sourceTag(f, t) {
  if (f.recognition_source === 'on_device_vlm' || f.recognition_source === 'external_vlm') return '[' + t.srcAi + '] ';
  if (f.recognition_source === 'demo') return '';  // foodLine already adds [DEMO]
  return '';
}

export function whyText(f, t) {
  if (f.unknown_reason === 'liquid_food_area_not_reliable') return ' (' + t.whyLiquid + ')';
  if (f.unknown_reason === 'no_region_for_item') return ' (' + t.whyNoRegion + ')';
  if (f.unknown_reason === 'after_food_mask_not_detected') return ' (' + t.whyNotDetected + ')';
  return '';
}

// Totals line: a partial sum is never shown as the whole meal
export function totalsText(res, t) {
  if (!res.totals || res.totals.kcal === null || res.totals.kcal === undefined) return '';
  const kcal = Math.round(res.totals.kcal) + 'kcal';
  if (res.totals_complete) return kcal;
  const left = (res.totals_excluded_foods || []).slice(0, 3).join(', ');
  return t.partialTotal + ' ' + kcal + (left ? ' (' + t.excludedFoods + ': ' + left + ')' : '');
}
