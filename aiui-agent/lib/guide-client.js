// Medical-device user guide (Task 3). The server answers ONLY from registered, approved manuals; this file turns
// the answer into short HUD screens and reads simple voice commands. It never adds steps of its own.
import { request } from './api-client.js';

const base = '/api/v1/guides';

export const guideClient = {
  health() { return request(base + '/health'); },
  products() { return request(base + '/products'); },
  manuals(productId) { return request(base + '/manuals?product_id=' + encodeURIComponent(productId)); },
  outline(documentId) { return request(base + '/manuals/' + encodeURIComponent(documentId) + '/outline'); },
  page(documentId, page) { return request(base + '/manuals/' + encodeURIComponent(documentId) + '/pages/' + Number(page)); },
  ask(question, productId) {
    return request(base + '/ask', { method: 'POST', json: { question, product_id: productId || null }, timeoutMs: 30000 });
  },
};

// Voice commands while an answer is on screen. Anything else is treated as a new question.
// (No \b: in JS regexes Hangul is not a 'word' character, so \b never matches after '다음'.)
export function parseGuideCommand(text) {
  const t = String(text || '').replace(/\s+/g, ' ').trim();
  if (!t) return { kind: 'empty' };
  if (/^(다음 단계|다음|넥스트|next)(\s|$|[.!?])/i.test(t)) return { kind: 'next' };
  if (/^(이전 단계|이전|전 단계|뒤로|previous|back)(\s|$|[.!?])/i.test(t)) return { kind: 'prev' };
  if (/(다시 (읽어|알려|말해)|이 단계 다시|한 번 더|repeat)/i.test(t)) return { kind: 'repeat' };
  if (/(몇 ?페이지|어떤 매뉴얼|출처|근거|어디에 (나와|있어)|source|which page)/i.test(t)) return { kind: 'source' };
  if (/(제품 (변경|바꿔)|다른 제품|change product)/i.test(t)) return { kind: 'product' };
  return { kind: 'question', text: t };
}

export function citeLine(c, t) {
  if (!c) return '';
  return t.gdSource + ': ' + c.title + ' v' + c.version + ' p.' + c.page;
}

// HUD screens: safety notes first (never hidden), then the manual's steps. Each screen keeps its citation.
export function hudScreens(res, t) {
  const screens = [];
  (res.safety_notes || []).forEach((n) => screens.push({ kind: 'safety', title: t.gdSafety, body: n.text, cite: n.citation }));
  (res.steps || []).forEach((s) => screens.push({ kind: 'step', title: s.order + '/' + res.steps.length + ' ' + s.title,
    body: s.body, cite: s.citations && s.citations[0] }));
  return screens;
}

const REASONS = {
  product_required: 'gdProductRequired', model_ambiguous: 'gdModelAmbiguous', product_ambiguous: 'gdProductRequired',
  product_mismatch: 'gdMismatch', model_mismatch: 'gdModelMismatch', no_approved_manual: 'gdNoManual', not_in_manual: 'gdNotInManual',
  out_of_scope_medical: 'gdOutOfScope', unsafe_request: 'gdUnsafe', unknown_product: 'gdProductRequired',
  scope_overview: null,
};

export function reasonText(res, t) {
  const key = REASONS[res.reason];
  return key ? t[key] : (res.answer || '');
}

// '제목 v판본' for document rows and the HUD header
export function docLine(d) {
  return (d.manual_title || d.title || '') + ' v' + (d.manual_version || d.version || '');
}
