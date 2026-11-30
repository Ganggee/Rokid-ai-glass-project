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
  structure(id, mode, analyzePhotos) {
    return request(base + '/' + encodeURIComponent(id) + '/structure', { method: 'POST',
      json: { mode: mode || 'rules', analyze_photos: Boolean(analyzePhotos) }, timeoutMs: 40000 });
  },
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
// photo AI candidates (only after an explicit "photo AI" request); never part of the record unless moved to observations
export const PHOTO_CAT = 'visual_observation_candidates';
const PROBLEM = /(부족|누락|파손|고장|불량|오염|손상|분실|만료|미작동|깨짐|결함|오작동|빠짐|빠졌|이상(?!\s*(없|무))|문제(?!\s*없))/;
const NORMAL = /(정상|양호|이상\s*없|문제\s*없|이상\s*무)/;
// same as worklog_parser.NOT_DONE: a stated "not done" keeps the log in "check needed"
const NOT_DONE = /(안\s*(했|함|됨|됐|해|된)|못\s*(했|함|해|됨)|(하|되)지\s*(않|못)|않았|못했|미완료|미완|미실시|미조치|완료\s*(안|못|되지)|아직\s*안)/;

// same as worklog_parser.NOT_DONE_2 (failed / skipped / refused / postponed / told not to)
const NOT_DONE_2 = /(실패|불가|생략|깜[빡박]\s*(했|함|잊)|빠뜨|(교체|보충|수리|세척|충전|설치|조치|교환|부착|연결)\s*없이|취소|연기\s*(했|함|됨|하기로)|미뤘|미룸|거부|거절|말라|말래|아님|아니었|않음|중단|포기|(^|[^가-힣])못\s+[가-힣]|(^|[^가-힣])안\s+(끝|마치|마쳤|했|함|됨|돼|되|해))/;

// same as worklog_parser.NOT_RIGHT (a state / wrong / partial result: 미연결됨, 잘못 연결됨, 반쯤 교체함, 2개만교체함)
const STEMS = '교체|보충|수리|세척|충전|설치|회수|전달|정리|반납|폐기|소독|조치|교환|재부착|부착|연결|업데이트|포장|발송|청소|준비|주문';
const NOT_RIGHT = new RegExp('(미\\s*(' + STEMS + ')|잘못|거꾸로|반대로|느슨|헐겁|덜\\s|반쯤|[0-9가-힣%]만\\s*(' + STEMS + ')|(^|[^가-힣])(안|못)\\s*하(고|지|여|였))');

export function statusOf(s) {
  if (s.follow_up_actions.length || s.actions_unclear.length
    || s.observations.some((o) => PROBLEM.test(o) || NOT_DONE.test(o) || NOT_DONE_2.test(o) || NOT_RIGHT.test(o))) return '확인 필요';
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
  if (from === PHOTO_CAT && to && to !== 'observations') return s;  // a photo can show a state, never a completed action
  const n = JSON.parse(JSON.stringify(s));
  const item = (n[from] || []).splice(index, 1)[0];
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
    photoLineOf(s, t),
  ].filter(Boolean), items: [] }];
  const titles = { observations: t.wlObs, actions_completed: t.wlDone, follow_up_actions: t.wlTodo, actions_unclear: t.wlUnclear };
  CATS.forEach((c) => {
    if (c !== 'observations' && !s[c].length) return;
    steps.push({ key: c, title: titles[c], lines: s[c].length ? [] : [t.wlNone],
      items: s[c].map((text, i) => ({ id: c + ':' + i, cat: c, index: i, text })) });
  });
  const vc = s[PHOTO_CAT] || [];
  if (vc.length) {
    steps.push({ key: PHOTO_CAT, title: t.wlPhotoAiCands, lines: [t.wlPhotoAiNote],
      items: vc.map((text, i) => ({ id: PHOTO_CAT + ':' + i, cat: PHOTO_CAT, index: i, text })) });
  }
  return steps;
}

// "attached" and "analysed by AI" are never shown as the same thing
export function photoLineOf(s, t) {
  const pa = s.photo_analysis || {};
  const attached = pa.photos_attached !== undefined ? pa.photos_attached : (s.photo_ids || []).length;
  if (!attached) return '';
  if (pa.status === 'ok') {
    return t.wlPhotoAiDone + ' ' + (pa.photos_analyzed || 0) + '/' + attached + (pa.is_demo ? ' (' + t.wlDemo + ')' : '');
  }
  const why = { disabled: t.wlPhotoAiOff, failed: t.wlPhotoAiFail, skipped: t.wlPhotoAiSkipped }[pa.status] || t.wlPhotoNotAnalyzed;
  return t.wlPhotos + ' ' + attached + ' ' + t.wlAttached + ' (' + why + ')';
}

export function listLine(item) {
  return item.work_date + ' · ' + (item.work_type || '-') + ' · ' + (item.record_status || item.status) + (item.photo_count ? ' · ' + item.photo_count + 'p' : '');
}
