// Stock count (재고 실사) helpers: product + counted quantity from one sentence (pure, no device APIs).
// "NW400 실제 수량은 8개야" -> NW400 product, 8. Digits glued to letters (NW400, M350) are model codes, never counts.
import { parseCount } from './count.js';
import { parseCommand } from './command-parser.js';

const CODE = /[A-Za-z]+[\s-]?\d+[A-Za-z]?/g;
const compact = (s) => String(s || '').toLowerCase().replace(/[\s\-_.()]/g, '');

export function stripCodes(text) {
  return String(text || '').replace(CODE, ' ');
}

export function findProduct(text, products) {
  const viaNames = parseCommand(text, products).product;
  if (viaNames) return viaNames;
  const c = compact(text);
  for (const p of products || []) {
    const names = [p.product_name, p.product_id].concat(p.aliases || []);
    const codes = names.join(' ').match(CODE) || [];
    if (codes.some((code) => compact(code).length >= 3 && c.indexOf(compact(code)) >= 0)) return p;
  }
  return null;
}

// Quantity only when the sentence says one ("8개", "여덟 개", "수량은 8"); "재고실사 시작" -> null.
export function countedQuantity(text) {
  const s = stripCodes(text);
  // a number, a counter (개) or 'none': a bare '열' in '열어 줘' is not ten
  if (!/(\d|개|없음|없어|없다)/.test(s)) return null;
  return parseCount(s);
}

export function parseStocktake(text, products) {
  return { product: findProduct(text, products), quantity: countedQuantity(text) };
}
