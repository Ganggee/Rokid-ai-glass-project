// Task 2 (meal food-name candidates) scenarios for run-aiui-checks.mjs.
// Real FastAPI backend + SQLite + synthetic tray photos; the on-device LanguageModel is MOCKED (fixed replies),
// so these prove the page flow and fallbacks, not that any real model recognises food.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const MEAL = 'pages/meal/meal.ink';
const W = 1512;
const H = 1134;
const box = (cx, cy, ax, ay) => [+((cx - ax) / W).toFixed(3), +((cy - ay) / H).toFixed(3), +((2 * ax) / W).toFixed(3), +((2 * ay) / H).toFixed(3)];
export const REPLY = JSON.stringify({ foods: [
  { temp_id: 'F1', label_ko: '쌀밥', alternatives: ['잡곡밥'], location_hint: 'top-left', bbox_normalized: box(430, 420, 170, 130), confidence_label: 'likely' },
  { temp_id: 'F2', label_ko: '배추김치', location_hint: 'top-right', bbox_normalized: box(1080, 400, 150, 110), confidence_label: 'likely' },
  { temp_id: 'F3', label_ko: '계란후라이', alternatives: ['삶은달걀'], location_hint: 'bottom-left', bbox_normalized: box(450, 820, 140, 110) },
  { temp_id: 'F4', label_ko: '새싹샐러드', location_hint: 'bottom-right', bbox_normalized: box(1060, 800, 160, 120) },
  { temp_id: 'F5', label_ko: '숟가락' },
], image_issues: [] });

function withTimeout(ws, ms) {
  const cfg = path.join(ws, 'lib/config.js');
  fs.writeFileSync(cfg, fs.readFileSync(cfg, 'utf8').replace('FOOD_VISION_TIMEOUT_MS: 30000', 'FOOD_VISION_TIMEOUT_MS: ' + ms));
  return ws;
}

export async function task2Scenarios(ctx) {
  const { check, assert, tick, openPage, makeRuntime, makeImage, prepareWorkspace, Backend, TOKEN, tmp, backend, ws } = ctx;
  const before = makeImage('meal_before', path.join(tmp, 't2-before.jpg'));
  const after = makeImage('meal_after', path.join(tmp, 't2-after.jpg'));
  const blank = makeImage('blank', path.join(tmp, 't2-blank.png'));
  const lmOn = (reply) => ({ availability: 'available', reply });
  const fresh = async (p) => { if (p.data().view !== 'start') await p.call('restart'); await p.call('startMeal'); };

  await check('TASK2 AI ON (device): photo -> on-device image prompt -> AI candidates (spoon dropped) -> change/exclude/grams -> confirm -> after -> [AI] result -> diary once', async () => {
    const rt = makeRuntime({ photo: before, languageModel: lmOn(REPLY) });
    const p = await openPage(ws, MEAL, rt);
    assert(p.data().aiMode === 'AI_ON_DEVICE' && /AI ON/.test(p.data().aiText), 'badge: ' + p.data().aiText);
    await fresh(p);
    await p.call('captureBefore');
    let d = p.data();
    assert(d.view === 'foods', 'foods view, got ' + d.view + ' ' + d.message);
    assert(d.foods.map((f) => f.tempId).join(',') === 'F1,F2,F3,F4', 'non-food dropped: ' + d.foods.map((f) => f.tempId));
    const sent = rt.state.lmPrompts[0][0].content;
    assert(sent[0].type === 'text' && /JSON only/.test(sent[0].text) && /쌀밥/.test(sent[0].text), 'server prompt used');
    assert(sent[1].type === 'image_url' && /^data:image\/jpeg;base64,/.test(sent[1].image_url.url), 'image part');
    assert(sent[1].image_url.url.length < 300000, 'downscaled server copy sent, len ' + sent[1].image_url.url.length);
    assert(rt.state.lmDestroyed === 1, 'session destroyed');
    const sid = rt.storage.get('meal.session.v1').sid;
    assert((await backend.api('/api/v1/meals/' + sid)).items.length === 0, 'nothing saved before confirm');
    await p.call('changeFood', { index: 2 });               // 계란후라이 -> 삶은달걀
    assert(/삶은달걀/.test(p.data().foods[2].text), 'changed: ' + p.data().foods[2].text);
    await p.call('cycleFoodGrams', { index: 1 });           // 배추김치 100 g
    await p.call('toggleFood', { index: 0 });               // exclude rice
    await p.call('toggleFood', { index: 3 });               // exclude salad
    d = p.data();
    assert(/제외됨|excluded/.test(d.foods[0].text) && /100g/.test(d.foods[1].text), 'row texts: ' + d.foods.map((f) => f.text).join(' | '));
    await p.call('confirmFoods');
    assert(p.data().view === 'after', 'after view, got ' + p.data().view + ' ' + p.data().message);
    const s = await backend.api('/api/v1/meals/' + sid);
    assert(s.items.map((i) => i.label).join(',') === '배추김치,삶은달걀', 'items: ' + s.items.map((i) => i.label));
    assert(s.items.every((i) => i.recognition_source === 'on_device_vlm') && s.items[1].ai_label === '계란후라이', 'provenance kept');
    rt.state.photo = after;
    await p.call('captureAfter');
    await tick(50);
    d = p.data();
    assert(d.view === 'result' && /^\[AI\] 배추김치/.test(d.resultLines[0].line) && /kcal/.test(d.resultLines[0].line), 'result: ' + JSON.stringify(d.resultLines));
    assert(!/kcal/.test(d.resultLines[1].line), 'no grams -> no kcal for 삶은달걀: ' + d.resultLines[1].line);
    // the egg is completely gone in the after photo: n/a + reason + an "all eaten" button, never 100 % by itself
    assert(d.resultLines[1].confirmable && /산출 불가|n\/a/.test(d.resultLines[1].line)
      && /식후 사진에서 음식을 못 찾음|no food found/.test(d.resultLines[1].line), 'undetected: ' + d.resultLines[1].line);
    assert(!d.resultLines[0].confirmable, 'kimchi measured normally');
    assert(d.needsCheck === true, 'retake offered while a food is n/a');
    assert(/부분 합계|partial total/.test(d.resultSummary) && /삶은달걀/.test(d.resultSummary), 'partial total: ' + d.resultSummary);
    await p.call('confirmAllEaten', { index: 1 });
    await tick(50);
    d = p.data();
    assert(d.view === 'result' && /100%/.test(d.resultLines[1].line) && !d.resultLines[1].confirmable, 'confirmed: ' + d.resultLines[1].line);
    assert(/kcal/.test(d.resultLines[0].line), 'kimchi result kept: ' + d.resultLines[0].line);
    assert(d.needsCheck === false, 'nothing left to check');
    await p.call('chooseLogMeal');
    await p.call('logMealAs', { meal: 'dinner' });
    await p.call('chooseLogMeal');
    await p.call('logMealAs', { meal: 'dinner' });
    const logs = (await backend.api('/api/v1/meal-logs')).items.filter((l) => l.meal_session_id === sid);
    assert(logs.length === 1, 'one diary log, got ' + logs.length);
  });

  await check('TASK2 device model cannot read images -> manual labels, badge falls to AI OFF (no fake AI)', async () => {
    const rt = makeRuntime({ photo: before, languageModel: lmOn('I cannot see any image in this message.') });
    const p = await openPage(ws, MEAL, rt);
    await fresh(p);
    await p.call('captureBefore');
    const d = p.data();
    assert(d.view === 'label' && d.regions.length >= 2, 'manual label view, got ' + d.view);
    assert(/image_unsupported/.test(d.message) && /AI OFF/.test(d.message), 'reason shown: ' + d.message);
    assert(d.aiMode === 'AI_OFF' && /AI OFF/.test(d.aiText), 'badge AI OFF, got ' + d.aiText);
  });

  await check('TASK2 device errors: create() fails / invalid JSON / timeout -> manual label view each time', async () => {
    for (const [lm, cfgMs, expect] of [
      [{ availability: 'available', createError: 'no defaultModel configured' }, 30000, /model_unavailable/],
      [lmOn('here are the foods: rice, kimchi'), 30000, /invalid_json/],
      [{ availability: 'available', hang: true }, 150, /timeout/],
    ]) {
      const w = withTimeout(prepareWorkspace(backend.base, TOKEN), cfgMs);
      const p = await openPage(w, MEAL, makeRuntime({ photo: before, languageModel: lm }));
      await fresh(p);
      await p.call('captureBefore');
      assert(p.data().view === 'label' && expect.test(p.data().message), 'expected ' + expect + ', got ' + p.data().view + ' ' + p.data().message);
    }
  });

  await check('TASK2 AI OFF everywhere (default): badge says AI OFF, before photo -> manual label view directly', async () => {
    const rt = makeRuntime({ photo: before });
    const p = await openPage(ws, MEAL, rt);
    assert(p.data().aiMode === 'AI_OFF' && /AI OFF/.test(p.data().aiText), 'badge: ' + p.data().aiText);
    await fresh(p);
    await p.call('captureBefore');
    assert(p.data().view === 'label' && rt.state.lmPrompts.length === 0, 'manual, no model call');
  });

  await check('TASK2 camera cancelled in AI mode -> stays on before step, no model call, no upload', async () => {
    const rt = makeRuntime({ photo: null, languageModel: lmOn(REPLY) });
    const p = await openPage(ws, MEAL, rt);
    await fresh(p);
    const n = rt.state.requests.length;
    await p.call('captureBefore');
    assert(p.data().view === 'before' && /카메라|Camera/.test(p.data().message), 'camera error: ' + p.data().message);
    assert(rt.state.lmPrompts.length === 0 && rt.state.requests.length === n, 'nothing sent');
  });

  await check('TASK2 server unreachable -> badge SERVER offline', async () => {
    const dead = prepareWorkspace('http://127.0.0.1:9', TOKEN);
    const p = await openPage(dead, MEAL, makeRuntime({ languageModel: lmOn(REPLY) }));
    assert(p.data().aiMode === 'OFFLINE' && /오프라인|offline/.test(p.data().aiText), 'offline badge: ' + p.data().aiText);
  });

  await check('TASK2 unrelated after photo -> retake guide + "retake after" button', async () => {
    const rt = makeRuntime({ photo: before });
    const p = await openPage(ws, MEAL, rt);
    await fresh(p);
    await p.call('captureBefore');
    await p.call('cycleLabel', { index: 0 });
    await p.call('saveItems');
    rt.state.photo = blank;
    await p.call('captureAfter');
    await tick(50);
    assert(p.data().view === 'result' && /다시 찍기|retake/i.test(p.data().resultGuide), 'guide: ' + p.data().resultGuide);
    await p.call('retakeAfter');
    assert(p.data().view === 'after', 'back to after step');
  });

  // server-side DEMO provider: device model unavailable -> server mock reply, clearly marked DEMO
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'task2-backend-'));
  const be = new Backend(dir, { FOOD_VISION_PROVIDER: 'mock', FOOD_VISION_MOCK_JSON: REPLY });
  be.seed();
  await be.start();
  try {
    await check('TASK2 server provider (mock) when the device has no model: badge AI DEMO, DEMO title, result DEMO', async () => {
      const w = prepareWorkspace(be.base, TOKEN);
      const rt = makeRuntime({ photo: before });
      const p = await openPage(w, MEAL, rt);
      assert(p.data().aiMode === 'AI_DEMO' && /DEMO/.test(p.data().aiText), 'badge: ' + p.data().aiText);
      await fresh(p);
      await p.call('captureBefore');
      let d = p.data();
      assert(d.view === 'foods' && /DEMO/.test(d.foodsTitle) && rt.state.lmPrompts.length === 0, 'demo foods view: ' + d.view + ' ' + d.foodsTitle);
      await p.call('cycleFoodGrams', { index: 1 });
      await p.call('confirmFoods');
      rt.state.photo = after;
      await p.call('captureAfter');
      await tick(50);
      d = p.data();
      assert(d.view === 'result' && d.isDemo && /DEMO/.test(d.resultLines[0].line), 'DEMO result: ' + JSON.stringify(d.resultLines[0]));
    });
  } finally {
    await be.stop();
  }
}
