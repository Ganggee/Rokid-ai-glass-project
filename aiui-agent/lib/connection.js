// Connection badge for the HUD (Task 1 P0-A).
//
// A configured API_BASE_URL is NOT proof of a connection. The state is decided
// only by real responses:
//   LOCAL          API_BASE_URL and API_TOKEN both empty -> LOCAL DEMO (device storage)
//   MISCONFIGURED  only one of API_BASE_URL / API_TOKEN set
//   OFFLINE        GET /health failed (network, timeout, TLS, non-JSON)
//   AUTH_FAILED    /health ok but the authenticated read returned 401
//   SERVER_ERROR   /health ok but the authenticated read failed otherwise
//   CONNECTED      /health ok AND GET /api/v1/inventory/connection-check returned 200
// The last result is stored for display only ("last checked"); a stored CONNECTED is never
// reused as the current state — every screen entry re-checks.
import { CONFIG } from './config.js';
import { request } from './api-client.js';
import { writeJson, readJson } from './storage.js';

export const CONN_KEY = 'conn.last.v1';

function host() {
  try { return new URL(CONFIG.API_BASE_URL).host; } catch (error) { return CONFIG.API_BASE_URL; }
}

export async function checkConnection() {
  const base = { checkedAt: new Date().toISOString(), host: host(), latencyMs: null, excel: null, products: null };
  if (!CONFIG.API_BASE_URL && !CONFIG.API_TOKEN) return Object.assign(base, { state: 'LOCAL', host: '' });
  if (!CONFIG.API_BASE_URL || !CONFIG.API_TOKEN) return Object.assign(base, { state: 'MISCONFIGURED' });
  const t0 = Date.now();
  const health = await request('/health', { noAuth: true, timeoutMs: 8000 });
  if (!health.ok) {
    const out = Object.assign(base, { state: 'OFFLINE', reason: (health.error && health.error.kind) || 'NETWORK' });
    writeJson(CONN_KEY, out);
    return out;
  }
  const check = await request('/api/v1/inventory/connection-check', { timeoutMs: 8000 });
  base.latencyMs = Date.now() - t0;
  let out;
  if (check.ok) {
    out = Object.assign(base, { state: 'CONNECTED', products: check.data.products, excel: check.data.excel_sync || null,
      serverTime: check.data.server_time });
  } else if (check.status === 401) {
    out = Object.assign(base, { state: 'AUTH_FAILED' });
  } else if (check.error && (check.error.kind === 'NETWORK' || check.error.kind === 'TIMEOUT')) {
    out = Object.assign(base, { state: 'OFFLINE', reason: check.error.kind });
  } else {
    out = Object.assign(base, { state: 'SERVER_ERROR', reason: (check.error && (check.error.code || check.error.kind)) || 'HTTP' });
  }
  writeJson(CONN_KEY, out);
  return out;
}

export function lastCheck() {
  return readJson(CONN_KEY, null);
}

function hhmm(iso) {
  const s = String(iso || '');
  return s.length >= 16 ? s.slice(11, 16) : '';
}

// One short HUD line per state.
export function connectionText(c, t) {
  if (!c) return t.connChecking;
  if (c.state === 'LOCAL') return t.connLocal;
  if (c.state === 'MISCONFIGURED') return t.connMisconfigured;
  if (c.state === 'CONNECTED') return t.connConnected + ' ' + c.host + (c.latencyMs !== null ? ' · ' + c.latencyMs + 'ms' : '');
  if (c.state === 'AUTH_FAILED') return t.connAuthFailed + ' ' + c.host;
  if (c.state === 'SERVER_ERROR') return t.connServerError + ' (' + c.reason + ')';
  return t.connOffline + ' ' + c.host + (c.reason ? ' (' + c.reason + ')' : '') + ' ' + hhmm(c.checkedAt);
}

// Excel mirror line after a stock change (server-side sync status; never claims "saved" early).
export function excelText(excel, t) {
  if (!excel || !excel.enabled) return t.excelOff;
  if (excel.state === 'ok' && !excel.pending_export) return t.excelSaved;
  if (excel.pending_export && (excel.state === 'ok' || excel.state === 'unknown')) return t.excelPending;
  return t.excelAttention + ': ' + String(excel.reason_text || excel.state).slice(0, 60);
}
