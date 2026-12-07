// Client for the server LLM agent (/api/v1/agent/*). The glasses only capture input (speech text, photos,
// taps) and show results; the model, the tools and every data change run on the server. No API key for the model
// is ever stored here: only the existing backend bearer token (lib/config.js).
import wx from 'wx';
import { CONFIG } from './config.js';
import { request } from './api-client.js';
import { newIdempotencyKey } from './ids.js';
import { readJson, writeJson } from './storage.js';

const SESSION_KEY = 'agent.session.v1';

// One conversation per device; a new one after 30 min of inactivity (the server expires it too).
export function sessionId(forceNew) {
  const now = Date.now();
  const saved = forceNew ? null : readJson(SESSION_KEY, null);
  if (saved && saved.id && now - (saved.at || 0) < 30 * 60 * 1000) {
    writeJson(SESSION_KEY, { id: saved.id, at: now });
    return saved.id;
  }
  const id = newIdempotencyKey('rv101').slice(0, 60);
  writeJson(SESSION_KEY, { id, at: now });
  return id;
}

function rid() { return newIdempotencyKey('req').slice(0, 60); }

export const agentClient = {
  // stt: { status: 'ok'|'empty'|'error'|'timeout'|'unavailable', error }
  chat(session, text, inputType, stt, confirmationId) {
    const body = { session_id: session, request_id: rid(), input_type: inputType || 'voice', message: String(text || '').slice(0, 1000),
      stt_status: (stt && stt.status) || 'ok' };
    if (stt && stt.error) body.stt_error = String(stt.error).slice(0, 60);
    if (confirmationId) body.confirmation_id = confirmationId;
    return request('/api/v1/agent/chat', { method: 'POST', json: body, timeoutMs: CONFIG.AGENT_TIMEOUT_MS || 45000 });
  },
  confirm(session, confirmationId) {
    return request('/api/v1/agent/confirm', { method: 'POST', json: { session_id: session, confirmation_id: confirmationId, request_id: rid() } });
  },
  cancel(session, confirmationId) {
    const body = { session_id: session, request_id: rid() };
    if (confirmationId) body.confirmation_id = confirmationId;
    return request('/api/v1/agent/cancel', { method: 'POST', json: body });
  },
  // code: string decoded on the device (QR) or null; photo: { data: ArrayBuffer, mimeType } or null
  media(session, purpose, actionId, code, photo) {
    const fields = { session_id: session, purpose, action_id: actionId || '', request_id: rid() };
    if (code) fields.code = String(code).slice(0, 500);
    if (!photo) return request('/api/v1/agent/media', { method: 'POST', json: fields });
    const mimeType = photo.mimeType || 'image/jpeg';
    const canMultipart = typeof FormData === 'function' && typeof Blob === 'function';
    const mode = CONFIG.UPLOAD_MODE === 'auto' ? (canMultipart ? 'multipart' : 'base64') : CONFIG.UPLOAD_MODE;
    if (mode === 'multipart') {
      const form = new FormData();
      Object.keys(fields).forEach((k) => form.append(k, fields[k]));
      form.append('file', new Blob([photo.data], { type: mimeType }), purpose);
      return request('/api/v1/agent/media', { method: 'POST', formData: form, timeoutMs: CONFIG.UPLOAD_TIMEOUT_MS });
    }
    return request('/api/v1/agent/media', { method: 'POST', json: Object.assign({}, fields, {
      image_base64: wx.arrayBufferToBase64(photo.data), mime_type: mimeType }), timeoutMs: CONFIG.UPLOAD_TIMEOUT_MS });
  },
};

// HTTP/transport failure -> the real cause (never "AI did not understand" for a network or token problem)
export function transportError(r, t) {
  const e = (r && r.error) || {};
  if (e.kind === 'NOT_CONFIGURED') return { code: 'NOT_CONFIGURED', text: t.errNotConfigured };
  if (e.kind === 'TIMEOUT') return { code: 'SERVER_TIMEOUT', text: t.agErrServerTimeout };
  if (e.kind === 'NETWORK') return { code: 'SERVER_UNREACHABLE', text: t.agErrNetwork };
  if (r && r.status === 401) return { code: 'UNAUTHORIZED', text: t.errAuth };
  if (r && r.status === 413) return { code: 'PAYLOAD_TOO_LARGE', text: t.agErrTooLarge };
  return { code: e.code || 'HTTP_' + ((r && r.status) || 0), text: (e.code ? e.code + ': ' : '') + (e.message || t.errUnknown) };
}

// short status label per server status (HUD line 1)
export function statusLabel(status, t) {
  return ({ success: t.agDone, confirmation_required: t.agConfirmQ, action_required: t.agCapture,
    clarification_required: t.agQuestion, cancelled: t.agCancelled, error: t.agFailed })[status] || status;
}
