// Food-name candidates with the glasses' own multimodal model (Task 2 P0-A), using only documented APIs:
//   import { LanguageModel } from 'language-model'  (references/apis/ai.md)
//   LanguageModel.availability() -> 'available' | 'unavailable'   (only says a model config exists)
//   LanguageModel.create() -> session; session.prompt([{ role:'user', content:[{type:'text'},{type:'image_url'}] }])
//   wx.arrayBufferToBase64(buffer)   (references/apis/wx.md) for the data: URL
// Whether the host model really reads images is NOT known from availability(): only a real image prompt
// tells. We never read the default Rokid assistant's results (no such API exists); everything runs here.
// The reply text is sent to the server, which is the authority for validation (food_vision.validate_reply).
import { LanguageModel } from 'language-model';
import wx from 'wx';

export const PROMPT_VERSION = "food-v1";
// Must equal backend/app/services/food_vision.py BASE_PROMPT (checked by backend/tests/test_food_vision.py).
export const BASE_PROMPT = "You see ONE photo of a meal tray or plate taken by smart glasses. List every distinct food you can see (a tray usually has several).\nRules:\n- label_ko: the dish name in Korean as commonly written (e.g. 쌀밥, 배추김치, 미역국). If unsure, add up to 2 alternatives.\n- Do NOT estimate weight, grams, portion size, calories or nutrients.\n- Do NOT list plates, bowls, trays, cutlery, cups, napkins, people or text as foods.\n- If no food is visible, return an empty foods list.\n- location_hint: one of top-left, top-center, top-right, center-left, center, center-right, bottom-left, bottom-center, bottom-right.\n- bbox_normalized: [x, y, width, height] as fractions 0..1 of the image, or null if unsure.\n- confidence_label: likely or uncertain.\n- image_issues: add person_visible, face_visible, document_visible or screen_visible if such things are visible; not_a_meal, too_dark, blurry or partial_view if relevant.\nReply with JSON only, no prose:\n{\"foods\":[{\"temp_id\":\"F1\",\"label_ko\":\"쌀밥\",\"alternatives\":[\"잡곡밥\"],\"location_hint\":\"top-left\",\"bbox_normalized\":[0.05,0.1,0.3,0.3],\"confidence_label\":\"uncertain\",\"evidence\":\"<= 60 chars, what you saw\"}],\"image_issues\":[]}";

export const DEVICE_ERRORS = ['MODEL_UNAVAILABLE', 'IMAGE_UNSUPPORTED', 'PROMPT_ERROR', 'TIMEOUT', 'INVALID_JSON', 'REFUSED', 'UNKNOWN'];

const NO_IMAGE = /(can(no|')t see (the |an |any )?image|no image|cannot view|unable to (see|view) (the )?image|이미지를 (볼|확인할) 수 없|사진을 (볼|확인할) 수 없|이미지가 (없|첨부되지))/i;
const REFUSAL = /(sorry|can't help|cannot help|unable to|i can(no|')t|not able to|죄송|도와드릴 수 없|할 수 없)/i;

export function photoDataUrl(photo) {
  if (!photo || !photo.data) return '';
  return 'data:' + (photo.mimeType || 'image/jpeg') + ';base64,' + wx.arrayBufferToBase64(photo.data);
}

// The server's downscaled, metadata-free copy of the before photo (POST .../photos/before?vision_image=1).
export function serverImageDataUrl(visionImage) {
  if (!visionImage || !visionImage.base64) return '';
  return 'data:' + (visionImage.mime_type || 'image/jpeg') + ';base64,' + visionImage.base64;
}

export function classifyError(error) {
  const msg = String((error && (error.message || error.name)) || error || '');
  if (/TIMEOUT/i.test(msg)) return 'TIMEOUT';
  if (/image|vision|multimodal|image_url/i.test(msg)) return 'IMAGE_UNSUPPORTED';
  if (/unavailable|defaultModel|model|config/i.test(msg)) return 'MODEL_UNAVAILABLE';
  if (/content|role|prompt|message|invalid/i.test(msg)) return 'PROMPT_ERROR';
  return 'UNKNOWN';
}

// Light, local reading of the reply for the HUD status only. The server re-validates everything.
export function quickCheck(text) {
  const s = String(text || '');
  const start = [s.indexOf('{'), s.indexOf('[')].filter((i) => i >= 0);
  if (!start.length) return NO_IMAGE.test(s) ? 'IMAGE_UNSUPPORTED' : (REFUSAL.test(s) ? 'REFUSED' : 'INVALID_JSON');
  const i = Math.min.apply(null, start);
  const close = s[i] === '{' ? '}' : ']';
  try {
    const data = JSON.parse(s.slice(i, s.lastIndexOf(close) + 1));
    const foods = Array.isArray(data) ? data : (data && data.foods);
    if (!Array.isArray(foods)) return 'INVALID_JSON';
    return foods.length ? 'ok' : 'no_food';
  } catch (e) {
    return 'INVALID_JSON';
  }
}

export async function onDeviceAvailability() {
  try {
    return await LanguageModel.availability();
  } catch (error) {
    return 'unavailable';
  }
}

// Returns { status: 'ok' | 'no_food' | one of DEVICE_ERRORS, rawText, latencyMs, error }.
export async function recognizeOnDevice(opts) {
  const o = opts || {};
  const t0 = Date.now();
  const done = (status, rawText, error) => ({ status, rawText: rawText || null, latencyMs: Date.now() - t0, error: error || null });
  if (!o.dataUrl) return done('PROMPT_ERROR', null, 'no image');
  if ((await onDeviceAvailability()) !== 'available') return done('MODEL_UNAVAILABLE', null, 'availability: unavailable');
  let session = null;
  try {
    session = await LanguageModel.create(o.model ? { model: o.model } : {});
  } catch (error) {
    return done('MODEL_UNAVAILABLE', null, String((error && error.message) || error).slice(0, 80));
  }
  let timer = null;
  try {
    const answer = await Promise.race([
      session.prompt([{ role: 'user', content: [
        { type: 'text', text: o.prompt || BASE_PROMPT },
        { type: 'image_url', image_url: { url: o.dataUrl } }] }]),
      new Promise((resolve, reject) => { timer = setTimeout(() => reject(new Error('TIMEOUT')), o.timeoutMs || 30000); }),
    ]);
    const text = String(answer || '');
    const q = quickCheck(text);
    return done(q, text, q === 'ok' || q === 'no_food' ? null : q);
  } catch (error) {
    return done(classifyError(error), null, String((error && error.message) || error).slice(0, 80));
  } finally {
    if (timer) clearTimeout(timer);
    try { if (session) session.destroy(); } catch (e) { /* ignore */ }
  }
}
