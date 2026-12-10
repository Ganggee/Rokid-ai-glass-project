// Runtime configuration for the AIUI agent.
//
// Keep this file free of real secrets in Git. Fill API_BASE_URL / API_TOKEN locally
// with `python scripts/configure_agent.py --base-url https://... --token ...`
// (or edit in AIUI Studio's Code tab) before packaging the AIX.
//
// API_BASE_URL = ''  -> LOCAL DEMO mode: inventory persists in on-device wx storage
//                       (single device, not authoritative); meal analysis is disabled.
// API_BASE_URL set   -> SERVER mode: SQLite on the FastAPI server is the source of truth.
//                       Must be reachable from the glasses (traffic goes over Bluetooth
//                       through the Hi Rokid phone app) — use HTTPS, not localhost.
export const CONFIG = {
  API_BASE_URL: '',
  API_TOKEN: '',
  UI_LANG: 'ko', // 'ko' | 'en' — switch to 'en' if Korean glyphs do not render on the device
  // Recognition language passed to SpeechRecognition.lang (documented writable property). Korean PoC: 'ko-KR'.
  // Whether the RV101 host honours it is NOT VERIFIED; pages also reject Chinese-only transcripts and ask again.
  SPEECH_LANG: 'ko-KR', // '' = host default
  REQUEST_TIMEOUT_MS: 15000,
  UPLOAD_TIMEOUT_MS: 45000,
  UPLOAD_MODE: 'auto', // 'auto' | 'multipart' | 'base64'
  // Task 2: food-name candidates. 'auto' = on-device LanguageModel first, then the server provider (if the
  // server has FOOD_VISION_PROVIDER set), then manual labels. 'server' skips the on-device model; 'off' = manual.
  FOOD_VISION_MODE: 'auto', // 'auto' | 'server' | 'off'
  FOOD_VISION_TIMEOUT_MS: 30000,
  // LLM agent page: server-side Gemini call(s) + tools; longer than a plain API call
  AGENT_TIMEOUT_MS: 45000,
};
