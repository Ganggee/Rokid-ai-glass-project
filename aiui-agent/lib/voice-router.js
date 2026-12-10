// Home voice command -> page (pure functions, no device APIs; tested in tests/run-aiui-checks.mjs).
//
// RV101 field finding: the home page only opened a page when the whole sentence was a menu name, so
// "글리아 청진기 사용법 알려줘", "업무일지 써 줘" or "NW400 실사할래" did nothing. Now the sentence is kept and handed
// to the page that does the work (guide / work log / stock count / inventory), and anything else goes to the
// common AI agent page with the same sentence. Routing never changes data: every page still shows the heard text
// and needs its own confirmation before a stock change or a work-log save.

// Speech text that has Chinese characters and no Hangul: the recogniser chose the wrong language.
const HAN = /[㐀-䶿一-鿿豈-﫿]/;
const HANGUL = /[가-힣ᄀ-ᇿ㄰-㆏]/;

export function transcriptIssue(text) {
  const t = String(text || '').trim();
  if (!t) return 'empty';
  if (HAN.test(t) && !HANGUL.test(t)) return 'non_korean';
  return null;
}

// Products that have (or may get) a registered guide document; names as spoken.
export const GUIDE_PRODUCTS = [
  ['GLIA-STETHOSCOPE', /(글리아|glia)/i],
  ['CARESENS-AIR', /(케어\s*센스\s*에어|caresens\s*air)/i],
  ['HICARDI-M350', /(하이\s*카디|hicardi)/i],
  ['DR-NOON', /(닥터\s*눈|dr\.?\s*noon)/i],
  ['TOPCON-NW400', /(trc-?\s*nw\s*400|nw\s*400|엔더블유\s*사백)/i],
];

const GUIDE_WORDS = /(사용\s*법|사용\s*방법|방법|어떻게|조립|연결|부착|교체|주의|점검|설치|순서|알려|가이드|매뉴얼|설명서|보관|제거)/;
const STOCK_WORDS = /(재고|몇\s*개|남았|입고|사용했|썼어|차감)/;
const COUNT_WORDS = /(재고\s*실사|실사|실제\s*수량|세어\s*보니|세\s*보니|재고\s*조사|카운트)/;
const WORKLOG = /(업무\s*일지|작업\s*일지|현장\s*기록)/;
const WORKLOG_HISTORY = /(이전|지난|예전|저장된|목록|이력|보여|조회|찾아|확인)/;
// "...라고/다고 업무일지에 적어 줘": the words before the trigger are the content
const WORKLOG_CONTENT = /^(.*?)\s*(?:업무\s*일지|작업\s*일지)(?:에|로)?\s*(?:적어|기록해|써|남겨|작성해|넣어)/;

function clean(text) {
  return String(text || '').replace(/[.!?。]+$/, '').replace(/\s+/g, ' ').trim();
}

function q(params) {
  return Object.keys(params).filter((k) => params[k] !== undefined && params[k] !== '')
    .map((k) => k + '=' + encodeURIComponent(String(params[k]))).join('&');
}

export function worklogContent(text) {
  const t = clean(text);
  const m = t.match(WORKLOG_CONTENT);
  if (!m) return '';
  const body = String(m[1] || '').trim().replace(/다고$/, '다').replace(/이?라고$/, '')
    .replace(/\s*(라는\s*내용으로|내용으로|으로)$/, '').trim();
  return body.length >= 2 ? body : '';
}

// -> { kind, url } | { kind: 'issue', issue } ; menu = [[label, url, exactPattern], ...] from the home page
export function routeHomeSpeech(text, menu) {
  const raw = clean(text);
  const issue = transcriptIssue(raw);
  if (issue) return { kind: 'issue', issue };
  const command = raw.replace(/\s*(열어 줘|열어줘|열기)$/, '').trim();
  const exact = (menu || []).find(([, , pattern]) => pattern && pattern.test(command));
  if (exact) return { kind: 'menu', url: exact[1] };
  if (WORKLOG.test(raw)) {
    const content = worklogContent(raw);
    if (content) return { kind: 'worklog', url: '/pages/worklog/worklog?' + q({ mode: 'new', text: content }) };
    if (WORKLOG_HISTORY.test(raw)) return { kind: 'worklog', url: '/pages/worklog/worklog?mode=list' };
    return { kind: 'worklog', url: '/pages/worklog/worklog?mode=new' };
  }
  if (COUNT_WORDS.test(raw)) return { kind: 'count', url: '/pages/inventory/inventory?' + q({ count: raw }) };
  const guide = GUIDE_PRODUCTS.find(([, pattern]) => pattern.test(raw));
  if (guide && GUIDE_WORDS.test(raw) && !STOCK_WORDS.test(raw)) {
    return { kind: 'guide', url: '/pages/guide/guide?' + q({ product: guide[0], q: raw }) };
  }
  if (STOCK_WORDS.test(raw)) return { kind: 'inventory', url: '/pages/inventory/inventory?' + q({ cmd: raw }) };
  return { kind: 'agent', url: '/pages/agent/agent?' + q({ q: raw }) };
}

// Query values: the runtime may or may not decode them already; decode once, only when it is still encoded.
export function queryText(value) {
  const s = String(value || '');
  if (!/%[0-9A-Fa-f]{2}/.test(s)) return s;
  try { return decodeURIComponent(s); } catch (error) { return s; }
}
