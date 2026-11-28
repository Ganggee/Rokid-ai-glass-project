// Field work log client (Task 4). The server is the record; the device keeps a small journal so a lost response,
// an app exit or a dropped connection never produces a second record or a fake "saved" state.
//   journal = { clientDraftId, draftId, confirmKey, structured, transcript, method, at }
import { request, uploadImage } from './api-client.js';
import { newIdempotencyKey } from './ids.js';
import { readJson, remove, writeJson } from './storage.js';

const base = '/api/v1/worklogs';
export const JOURNAL_KEY = 'worklog.journal.v1';

export const worklogClient = {
  capabilities() { return request(base + '/capabilities'); },
  create(clientDraftId, fields) { return request(base, { method: 'POST', json: Object.assign({ client_draft_id: clientDraftId }, fields || {}) }); },
  get(id) { return request(base + '/' + encodeURIComponent(id)); },
  list(params) {
    const q = Object.keys(params || {}).filter((k) => params[k]).map((k) => k + '=' + encodeURIComponent(params[k])).join('&');
    return request(base + (q ? '?' + q : ''));
  },
  uploadPhoto(id, photo, capturedAt) {
    const q = '?source=glasses' + (capturedAt ? '&captured_at=' + encodeURIComponent(capturedAt) : '');
    return uploadImage(base + '/' + encodeURIComponent(id) + '/photos' + q, photo, 'worklog.jpg');
  },
  transcript(id, raw, edited, method) {
    return request(base + '/' + encodeURIComponent(id) + '/transcribe-text', { method: 'POST',
      json: { raw_transcript: raw, edited_transcript: edited || null, transcription_method: method } });
  },
  structure(id, mode) { return request(base + '/' + encodeURIComponent(id) + '/structure', { method: 'POST', json: { mode: mode || 'rules' }, timeoutMs: 40000 }); },
  confirm(id, key, structured) {
    return request(base + '/' + encodeURIComponent(id) + '/confirm', { method: 'POST', json: { idempotency_key: key, confirmed: true, structured } });
  },
  discard(id) { return request(base + '/' + encodeURIComponent(id), { method: 'DELETE', json: { confirmed: true, reason: 'cancelled on glasses' } }); },
};

export function loadJournal() { return readJson(JOURNAL_KEY, null); }
export function saveJournal(j) { return writeJson(JOURNAL_KEY, Object.assign({}, j, { at: new Date().toISOString() })); }
export function clearJournal() { return remove(JOURNAL_KEY); }
export function newJournal() { return { clientDraftId: newIdempotencyKey('wld'), draftId: null, confirmKey: null, structured: null, transcript: '', method: '' }; }

// ------------------------------------------------------------------ review helpers (pure; same rules as the server)
export const CATS = ['observations', 'actions_completed', 'follow_up_actions', 'actions_unclear'];
const PROBLEM = /(부족|누락|파손|고장|불량|오염|손상|분실|만료|미작동|깨짐|결함|오작동|이상(?!\s*(없|무))|문제(?!\s*없))/;
const NORMAL = /(정상|양호|이상\s*없|문제\s*없|이상\s*무)/;

export function statusOf(s) {
  if (s.follow_up_actions.length || s.actions_unclear.length || s.observations.some((o) => PROBLEM.test(o))) return '확인 필요';
  if (s.actions_completed.length) return '조치 완료';
  if (s.observations.length && s.observations.every((o) => NORMAL.test(o))) return '정상';
  return '기록';
}

export function summaryOf(s) {
  const head = (s.product_candidates.length ? s.product_candidates.join(' ') + ' ' : '') + s.work_type + '.';
  const parts = [head];
  if ((s.context || []).length) parts.push('내용: ' + s.context.join('; ') + '.');
  if (s.observations.length) parts.push('관찰: ' + s.observations.join('; ') + '.');
  if (s.actions_completed.length) parts.push('완료: ' + s.actions_completed.join('; ') + '.');
  if (s.follow_up_actions.length) parts.push('후속: ' + s.follow_up_actions.join('; ') + '.');
  if (s.actions_unclear.length) parts.push('완료 여부 확인 필요: ' + s.actions_unclear.join('; ') + '.');
  return parts.join(' ').slice(0, 1000);
}

// Move one item to another list (or delete with to=null). Returns a new object; marks it as edited by the person.
export function moveItem(s, from, index, to) {
  const n = JSON.parse(JSON.stringify(s));
  const item = n[from].splice(index, 1)[0];
  if (item === undefined) return s;
  if (to && n[to].indexOf(item) < 0) n[to].push(item);
  n.status = statusOf(n);
  n.uncertain_fields = (n.uncertain_fields || []).filter((u) => u !== '조치 완료 여부');
  if (n.actions_unclear.length) n.uncertain_fields.push('조치 완료 여부');
  n.summary = summaryOf(n);
  n.structure_source = 'user_edited';
  return n;
}

// The 3-5 review steps shown one by one on the HUD (empty lists are skipped except observations).
export function reviewSteps(s, t) {
  const steps = [{ key: 'info', title: t.wlInfo, lines: [
    s.work_date + ' · ' + s.work_type, (s.product_candidates.length ? s.product_candidates.join(', ') : t.wlNoProduct),
    s.uncertain_fields.length ? t.wlUncertain + ': ' + s.uncertain_fields.join(', ') : '',
  ].filter(Boolean), items: [] }];
  const titles = { observations: t.wlObs, actions_completed: t.wlDone, follow_up_actions: t.wlTodo, actions_unclear: t.wlUnclear };
  CATS.forEach((c) => {
    if (c !== 'observations' && !s[c].length) return;
    steps.push({ key: c, title: titles[c], lines: s[c].length ? [] : [t.wlNone],
      items: s[c].map((text, i) => ({ id: c + ':' + i, cat: c, index: i, text })) });
  });
  return steps;
}

export function listLine(item) {
  return item.work_date + ' · ' + (item.work_type || '-') + ' · ' + (item.record_status || item.status) + (item.photo_count ? ' · ' + item.photo_count + 'p' : '');
}
