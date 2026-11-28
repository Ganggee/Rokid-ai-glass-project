// Task 1 P1-C stock count helpers (pure functions, no device APIs).
//
// parseCount: the number a wearer says during a stock count. Speech recognizers usually return digits
// ("18개"); Korean words are a fallback for 0-99 (native: 하나..아흔아홉, sino: 일..구십구).
// Returns null when no number is recognised — the HUD then keeps the current value (never guesses).

const NATIVE_ONES = { 하나: 1, 한: 1, 둘: 2, 두: 2, 셋: 3, 세: 3, 석: 3, 넷: 4, 네: 4, 넉: 4, 다섯: 5, 여섯: 6, 일곱: 7, 여덟: 8, 아홉: 9 };
const NATIVE_TENS = { 열: 10, 스물: 20, 스무: 20, 서른: 30, 마흔: 40, 쉰: 50, 예순: 60, 일흔: 70, 여든: 80, 아흔: 90 };
const SINO = { 영: 0, 공: 0, 일: 1, 이: 2, 삼: 3, 사: 4, 오: 5, 육: 6, 칠: 7, 팔: 8, 구: 9 };

function nativeNumber(s) {
  // tens (+ ones) anywhere: "열여덟", "스물 두 개"
  const tens = s.match(/(열|스물|스무|서른|마흔|쉰|예순|일흔|여든|아흔)\s*(하나|한|둘|두|셋|세|석|넷|네|넉|다섯|여섯|일곱|여덟|아홉)?/);
  if (tens) return NATIVE_TENS[tens[1]] + (tens[2] ? NATIVE_ONES[tens[2]] : 0);
  // ones alone only as "<word>개" or the whole utterance: "네" on its own also means "yes", so "네" needs "개"
  const ones = s.match(/(하나|한|둘|두|셋|세|석|넷|네|넉|다섯|여섯|일곱|여덟|아홉)\s*개/);
  if (ones) return NATIVE_ONES[ones[1]];
  const whole = s.replace(/[\s.!?]/g, '');
  if (whole !== '네' && whole !== '한' && Object.prototype.hasOwnProperty.call(NATIVE_ONES, whole)) return NATIVE_ONES[whole];
  return null;
}

function sinoNumber(s) {
  const m = s.match(/([일이삼사오육칠팔구])?\s*십\s*([일이삼사오육칠팔구])?|^\s*([영공일이삼사오육칠팔구])\s*(개|$)/);
  if (!m) return null;
  if (m[3]) return SINO[m[3]];
  return (m[1] ? SINO[m[1]] : 1) * 10 + (m[2] ? SINO[m[2]] : 0);
}

export function parseCount(text) {
  const s = String(text || '').trim();
  if (!s) return null;
  const d = s.match(/(\d{1,6})/);
  if (d) return parseInt(d[1], 10);
  if (/(없음|없어|영개|빵)/.test(s)) return 0;
  const sino = sinoNumber(s);
  if (sino !== null) return sino;
  return nativeNumber(s);
}

export function diffText(counted, expected) {
  const d = counted - expected;
  return (d > 0 ? '+' : '') + d;
}

// One status line for the detail screen: low stock first, then expiry.
export function statusLine(st, t) {
  if (!st) return '';
  const parts = [];
  if (st.low_stock) parts.push(t.lowStock + ' (' + t.threshold + ' ' + st.low_stock_threshold + ')');
  const e = st.expiry || {};
  if (e.status === 'expired') parts.push(t.expired + ' ' + e.expiration_date);
  else if (e.status === 'expiring_soon') parts.push(t.expiringSoon + ' ' + e.days_left + t.daysLeft);
  else if (e.expiration_date) parts.push(t.expiry + ' ' + e.expiration_date);
  return parts.join(' · ');
}
