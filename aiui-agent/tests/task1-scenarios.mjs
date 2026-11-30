// Task 1 (inventory device integration) scenarios for run-aiui-checks.mjs.
// Real FastAPI backend + real SQLite + real .xlsx file; mocked AIUI runtime (no rendering, no device).
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const INV = 'pages/inventory/inventory.ink';
const HOME = 'pages/index/index.ink';
const SENSOR = 'CARE-SENS-AIR-SENSOR';

export async function task1Scenarios(ctx) {
  const { check, assert, tick, openPage, makeRuntime, prepareWorkspace, Backend, TOKEN, PYTHON, ROOT, AGENT } = ctx;
  const here = path.join(ROOT, 'aiui-agent', 'tests');
  const excel = (cmd, file, ...args) => execFileSync(PYTHON, [path.join(here, 'excel_tool.py'), cmd, file, ...args], { cwd: ROOT }).toString().trim();

  // fresh backend with the Excel mirror enabled (poll 0.5 s so the test is quick)
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'task1-backend-'));
  const xlsx = path.join(dir, 'linked', 'inventory.xlsx');
  const be = new Backend(dir, { INVENTORY_XLSX_PATH: xlsx, INVENTORY_XLSX_POLL_SECONDS: '0.5' });
  be.seed();
  await be.start();
  const ws = prepareWorkspace(be.base, TOKEN);
  const until = async (fn, ms = 15000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { if (await fn()) return true; await tick(250); }
    return false;
  };
  const excelSynced = () => until(async () => {
    const c = await be.api('/api/v1/inventory/connection-check');
    return c.excel_sync.state === 'ok' && !c.excel_sync.pending_export;
  });

  try {
    await check('TASK1 home: unconfigured -> LOCAL (never shown as SERVER)', async () => {
      const p = await openPage(AGENT, HOME, makeRuntime());
      assert(p.data().connState === 'LOCAL' && /LOCAL DEMO/.test(p.data().modeText), 'LOCAL badge, got ' + p.data().modeText);
    });

    await check('TASK1 home: CONNECTED only after /health + authenticated read; URL-only -> MISCONFIGURED; wrong token -> AUTH_FAILED', async () => {
      const ok = await openPage(ws, HOME, makeRuntime());
      assert(ok.data().connState === 'CONNECTED' && /SERVER 연결됨|SERVER connected/.test(ok.data().modeText), 'connected: ' + ok.data().modeText);
      const half = await openPage(prepareWorkspace(be.base, ''), HOME, makeRuntime());
      assert(half.data().connState === 'MISCONFIGURED', 'misconfigured, got ' + half.data().connState);
      const bad = await openPage(prepareWorkspace(be.base, 'wrong-token-xxxxxxxx'), HOME, makeRuntime());
      assert(bad.data().connState === 'AUTH_FAILED', 'auth failed, got ' + bad.data().connState);
    });

    await check('TASK1 E2E: use 20->19 -> Excel saved 19 -> reopen 19 -> backend restart 19 -> Excel +5 edit -> glasses show 24', async () => {
      assert(await excelSynced(), 'initial export');
      assert(excel('read', xlsx, SENSOR) === '20', 'excel starts at 20');
      const rt = makeRuntime();
      const p = await openPage(ws, INV, rt);
      assert(p.data().connState === 'CONNECTED', 'connected');
      await p.call('selectProduct', { id: SENSOR });
      await p.call('askUseOne');
      await p.call('confirmUse');
      let d = p.data();
      assert(d.product.stock_qty === 19 && d.opStatus === 'done', 'done 19, got ' + d.opStatus + ' ' + d.product.stock_qty);
      assert(/서버 저장됨|saved on server/.test(d.opText), 'op text: ' + d.opText);
      assert(/Excel 저장됨|Excel saved/.test(d.excelLine), 'excel line after use: ' + d.excelLine);
      assert(excel('read', xlsx, SENSOR) === '19', 'excel file 19');
      const p2 = await openPage(ws, INV, makeRuntime());
      assert(p2.data().products.find((x) => x.product_id === SENSOR).stock_qty === 19, 'reopen 19');
      await be.stop();
      await be.start();
      const p3 = await openPage(ws, INV, makeRuntime());
      assert(p3.data().products.find((x) => x.product_id === SENSOR).stock_qty === 19, 'after restart 19');
      assert(await excelSynced(), 'synced after restart');
      assert(excel('read', xlsx, SENSOR) === '19', 'excel still 19 after restart');
      excel('add', xlsx, SENSOR, '5'); // a person restocks in Excel
      assert(await until(async () => (await be.stock(SENSOR)) === 24), 'server picked up the Excel edit');
      const p4 = await openPage(ws, INV, makeRuntime());
      assert(p4.data().products.find((x) => x.product_id === SENSOR).stock_qty === 24, 'glasses show 24');
      const tx = (await be.api('/api/v1/inventory/transactions?product_id=' + SENSOR)).items;
      assert(tx.filter((t) => t.tx_type === 'use').length === 1, 'one use');
      assert(tx.filter((t) => t.tx_type === 'adjust' && t.source === 'excel_sync' && t.quantity_delta === 5).length === 1, 'one +5 adjust from Excel');
    });

    await check('TASK1 double confirm + duplicate resend -> exactly one decrement', async () => {
      const before = await be.stock('HICARDI-PATCH');
      const p = await openPage(ws, INV, makeRuntime());
      await p.call('selectProduct', { id: 'HICARDI-PATCH' });
      await p.call('askUseOne');
      await Promise.all([p.call('confirmUse'), p.call('confirmUse'), p.call('confirmUse')]);
      assert(await be.stock('HICARDI-PATCH') === before - 1, 'one decrement for three taps');
    });

    await check('TASK1 offline: badge OFFLINE, use blocked with 0 POST, cached list shown; recheck after restart -> CONNECTED', async () => {
      const posts = [];
      const counting = async (url, init) => { if (String(url).endsWith('/use')) posts.push(url); return fetch(url, init); };
      const rt = makeRuntime({ fetch: counting });
      await openPage(ws, INV, rt); // fills the offline cache while online
      await be.stop();
      const p = await openPage(ws, INV, makeRuntime({ fetch: counting, storage: rt.storage }));
      let d = p.data();
      assert(d.connState === 'OFFLINE' && /오프라인|offline/.test(d.modeText), 'offline badge: ' + d.modeText);
      assert(d.products.length === 3, 'cached list shown while offline');
      await p.call('selectProduct', { id: SENSOR });
      await p.call('askUseOne');
      d = p.data();
      assert(d.view !== 'confirm' && d.opStatus === 'failed' && /차감하지 않음|nothing used/.test(d.opText), 'blocked: ' + d.view + ' ' + d.opText);
      assert(posts.length === 0, 'no POST /use while offline');
      await be.start();
      await p.call('recheck');
      assert(p.data().connState === 'CONNECTED', 'connected after recheck');
    });

    await check('TASK1 uncertain result while offline is kept; recheck reconciles automatically (no 2nd decrement)', async () => {
      const before = await be.stock(SENSOR);
      const lossy = async (url, init) => {
        const r = await fetch(url, init);
        if (String(url).endsWith('/api/v1/inventory/use')) throw new Error('connection reset (simulated)');
        return r;
      };
      const rt = makeRuntime({ fetch: lossy });
      const p = await openPage(ws, INV, rt);
      await p.call('selectProduct', { id: SENSOR });
      await p.call('askUseOne');
      await p.call('confirmUse');
      assert(p.data().opStatus === 'uncertain' && p.data().view === 'pending', 'uncertain, got ' + p.data().opStatus);
      await be.stop();
      const p2 = await openPage(ws, INV, makeRuntime({ storage: rt.storage }));
      assert(p2.data().view === 'pending' && p2.data().connState === 'OFFLINE', 'still pending while offline');
      await be.start();
      await p2.call('recheck');
      assert(/반영 확인|applied/.test(p2.data().message), 'reconciled: ' + p2.data().message);
      assert(rt.storage.get('inv.pendingOp.v1') === undefined, 'journal cleared');
      assert(await be.stock(SENSOR) === before - 1, 'exactly one decrement');
    });

    await check('TASK1 onNetworkStatus: offline flips badge without a request; online re-checks for real', async () => {
      const calls = [];
      const spy = async (url, init) => { calls.push(String(url)); return fetch(url, init); };
      const p = await openPage(ws, INV, makeRuntime({ fetch: spy }));
      assert(p.data().connState === 'CONNECTED', 'starts connected');
      const n = calls.length;
      await p.call('onNetworkStatus', { online: false, status: 'offline' });
      assert(p.data().connState === 'OFFLINE' && calls.length === n, 'offline without a network call');
      await p.call('selectProduct', { id: SENSOR });
      await p.call('askUseOne');
      assert(p.data().view !== 'confirm', 'use blocked after offline event');
      await p.call('onNetworkStatus', { online: true, status: 'online' });
      assert(p.data().connState === 'CONNECTED' && calls.some((u, i) => i >= n && u.endsWith('/connection-check')), 'online -> real re-check');
    });

    await check('TASK1 device check page: connection, camera format/size, raw transcript, keys, display -> evidence rows on server', async () => {
      const photo = ctx.makeImage('qr', path.join(dir, 'diag-qr.png'), 'CARE-SENS-AIR-SENSOR');
      const rt = makeRuntime({ photo, speechEnabled: true, speech: ['케어센스 센서 한 개 사용'] });
      const p = await openPage(ws, 'pages/diag/diag.ink', rt);
      assert(p.data().connState === 'CONNECTED', 'connected');
      await p.call('checkCamera');
      await p.call('checkSpeech');
      await tick(20);
      await p.call('onKeyDown', { code: 'ArrowDown' });
      await p.call('onKeyDown', { code: 'Enter' });
      let prevented = false;
      await p.call('onKeyDown', { code: 'Backspace' });
      await p.call('onKeyUp', { code: 'Backspace', preventDefault() { prevented = true; } });
      assert(prevented, 'first Backspace kept on the page and logged');
      await p.call('saveKeys');
      await p.call('showDisplay');
      assert(p.data().showSample === true, 'display sample shown');
      await p.call('displayBad');
      const lines = p.data().lines.map((l) => l.text).join(' | ');
      assert(/image\/png \d+B -> \d+x\d+ image\/png QR:CARE-SENS-AIR-SENSOR/.test(lines), 'camera line: ' + lines);
      assert(/"케어센스 센서 한 개 사용"/.test(lines), 'raw transcript shown: ' + lines);
      const reps = (await be.api('/api/v1/inventory/device-reports?limit=20')).items;
      const kinds = new Set(reps.map((r) => r.kind));
      for (const k of ['connection', 'camera', 'speech', 'keys', 'display']) assert(kinds.has(k), 'report ' + k);
      assert(reps.find((r) => r.kind === 'keys').detail.codes.join(',') === 'ArrowDown,Enter,Backspace', 'key codes');
      assert(reps.find((r) => r.kind === 'display').outcome === 'fail', 'display verdict recorded');
      assert(await be.stock(SENSOR) >= 0 && (await be.api('/api/v1/inventory/transactions?limit=500')).items.every((t) => t.source !== 'diag'), 'no stock change');
    });

    await check('TASK1 device check: on-device LanguageModel image probe records availability and reply', async () => {
      const photo = ctx.makeImage('qr', path.join(dir, 'diag-qr2.png'), 'HICARDI-PATCH');
      const rt = makeRuntime({ photo, languageModel: { availability: 'available', reply: 'YES' } });
      const p = await openPage(ws, 'pages/diag/diag.ink', rt);
      await p.call('checkAi');
      assert(/카메라 점검|Camera first/.test(p.data().lines[0].text), 'asks for a photo first');
      await p.call('checkCamera');
      await p.call('checkAi');
      const sent = rt.state.lmPrompts[0][0].content;
      assert(sent[1].type === 'image_url' && /^data:image\/png;base64,/.test(sent[1].image_url.url), 'image part sent as data URL');
      const rep = (await be.api('/api/v1/inventory/device-reports?kind=ai')).items[0];
      assert(rep.outcome === 'ok' && rep.detail.availability === 'available' && rep.detail.image_prompt === 'YES', JSON.stringify(rep));
      const rt2 = makeRuntime({ photo, languageModel: { availability: 'unavailable' } });
      const p2 = await openPage(ws, 'pages/diag/diag.ink', rt2);
      await p2.call('checkCamera');
      await p2.call('checkAi');
      const rep2 = (await be.api('/api/v1/inventory/device-reports?kind=ai')).items[0];
      assert(rep2.outcome === 'partial' && rep2.detail.availability === 'unavailable' && rt2.state.lmPrompts.length === 0, 'unavailable recorded');
    });

    await check('TASK1 device check without server: results shown, marked not logged', async () => {
      const p = await openPage(AGENT, 'pages/diag/diag.ink', makeRuntime({ photo: null }));
      await p.call('checkCamera');
      const lines = p.data().lines.map((l) => l.text).join(' | ');
      assert(/기록 안 됨|not logged/.test(lines) && /카메라|Camera/.test(lines), 'lines: ' + lines);
    });

    await check('TASK1 count: counted 18 (voice "열여덟 개") -> diff -2 -> confirm x3 -> one stock_count adjust -> Excel 18', async () => {
      const A = 'CARE-SENS-AIR-APPLICATOR';
      await be.api('/api/v1/inventory/stock-count', { method: 'POST', body: JSON.stringify({ product_id: A, counted_qty: 20,
        expected_stock: await be.stock(A), idempotency_key: 'prep-' + Date.now(), confirmed: true }) });
      const p = await openPage(ws, INV, makeRuntime());
      await p.call('selectProduct', { id: A });
      await tick(30);
      await p.call('startCount');
      let d = p.data();
      assert(d.view === 'count' && d.countQty === 20 && d.countExpected === 20, 'count starts at stock');
      await p.call('handleCountText', '열여덟 개');
      assert(p.data().countQty === 18 && p.data().countDiff === '-2', 'voice number: ' + p.data().countQty);
      await p.call('handleCountText', '네');
      assert(p.data().countQty === 18, '"네" is not a number');
      await p.call('countPlus1');
      await p.call('countMinus1');
      assert(await be.stock(A) === 20, 'nothing written before confirm');
      await p.call('askCountApply');
      assert(p.data().view === 'countConfirm', 'confirm screen');
      await Promise.all([p.call('confirmCount'), p.call('confirmCount'), p.call('confirmCount')]);
      d = p.data();
      assert(d.view === 'detail' && d.opStatus === 'done' && d.product.stock_qty === 18, 'done 18: ' + d.opText);
      const tx = (await be.api('/api/v1/inventory/transactions?product_id=' + A)).items.filter((t) => t.source === 'stock_count');
      assert(tx.length === 2 && tx[0].quantity_delta === -2, 'one count adjust (plus prep): ' + tx.length);
      assert(await until(async () => excel('read', xlsx, A) === '18'), 'excel 18');
    });

    await check('TASK1 count: a use during counting -> server refuses, HUD shows new difference, no overwrite', async () => {
      const p = await openPage(ws, INV, makeRuntime());
      await p.call('selectProduct', { id: SENSOR });
      await tick(30);
      const start = p.data().product.stock_qty;
      await p.call('startCount');
      await p.call('handleCountText', String(start - 2));
      await be.api('/api/v1/inventory/use', { method: 'POST', body: JSON.stringify({ product_id: SENSOR, quantity: 1,
        idempotency_key: 'other-' + Date.now(), confirmed: true }) });
      await p.call('askCountApply');
      await p.call('confirmCount');
      let d = p.data();
      assert(d.view === 'count' && d.opStatus === 'failed' && d.countExpected === start - 1 && d.countDiff === '-1',
        'refused with new diff: ' + d.view + ' ' + d.countExpected + ' ' + d.countDiff);
      assert(await be.stock(SENSOR) === start - 1, 'use kept, count not applied');
      await p.call('askCountApply');
      await p.call('confirmCount');
      assert(await be.stock(SENSOR) === start - 2, 'applied after re-confirm');
    });

    await check('TASK1 count: lost response -> uncertain -> check status finds it applied (same key, once)', async () => {
      const H = 'HICARDI-PATCH';
      const lossy = async (url, init) => {
        const r = await fetch(url, init);
        if (String(url).endsWith('/stock-count')) throw new Error('connection reset (simulated)');
        return r;
      };
      const p = await openPage(ws, INV, makeRuntime({ fetch: lossy }));
      await p.call('selectProduct', { id: H });
      await tick(30);
      const start = p.data().product.stock_qty;
      await p.call('startCount');
      await p.call('countPlus10');
      await p.call('askCountApply');
      await p.call('confirmCount');
      assert(p.data().view === 'countPending' && p.data().opStatus === 'uncertain', 'uncertain: ' + p.data().view);
      await p.call('checkCountStatus');
      assert(p.data().view === 'detail' && p.data().product.stock_qty === start + 10, 'found applied');
      const tx = (await be.api('/api/v1/inventory/transactions?product_id=' + H)).items.filter((t) => t.source === 'stock_count');
      assert(tx.length === 1, 'exactly one count');
    });

    await check('TASK1 detail: low-stock threshold and expiry line; offline count blocked', async () => {
      const r = await be.api('/api/v1/inventory/products/HICARDI-PATCH/low-stock-threshold', { method: 'PUT',
        body: JSON.stringify({ low_stock_threshold: 1000 }) });
      assert(r.low_stock_threshold === 1000, 'threshold set');
      const p = await openPage(ws, INV, makeRuntime());
      await p.call('selectProduct', { id: 'HICARDI-PATCH' });
      // the status line arrives from a second request; a fixed 50 ms wait failed once on a slow CI runner (f66e152)
      await until(() => Boolean(p.data().statusLine), 5000);
      assert(/재고 부족|Low stock/.test(p.data().statusLine) && /2027-09-30/.test(p.data().statusLine), 'line: ' + p.data().statusLine);
      await be.stop();
      await p.call('onNetworkStatus', { online: false });
      await p.call('startCount');
      assert(p.data().view === 'detail' && /차감하지 않음|nothing used/.test(p.data().opText), 'count blocked offline');
      await be.start();
      await be.api('/api/v1/inventory/products/HICARDI-PATCH/low-stock-threshold', { method: 'PUT', body: JSON.stringify({ low_stock_threshold: null }) });
    });

    await check('TASK1 LOCAL DEMO: count button hidden, startCount explains server is needed', async () => {
      const p = await openPage(AGENT, INV, makeRuntime());
      await p.call('selectProduct', { id: SENSOR });
      await p.call('startCount');
      assert(p.data().view === 'detail' && /서버|server/.test(p.data().message), 'needs server: ' + p.data().message);
    });

    await check('TASK1 recognition: no Vision configured -> unrecognized -> manual list (no stock change)', async () => {
      const photo = ctx.makeImage('blank', path.join(dir, 'blank.png'));
      const before = await be.stock(SENSOR);
      const p = await openPage(ws, INV, makeRuntime({ photo }));
      await p.call('identifyByPhoto');
      assert(p.data().view === 'list' && /인식 실패|Not recognized/.test(p.data().message), 'fallback: ' + p.data().message);
      assert(await be.stock(SENSOR) === before, 'unchanged');
    });
  } finally {
    await be.stop();
  }

  // separate backend with the DEMO Vision provider (fixed reply) to exercise the third stage end to end
  const vdir = fs.mkdtempSync(path.join(os.tmpdir(), 'task1-vision-'));
  const reply = JSON.stringify({ candidates: [
    { product_id: 'HICARDI-PATCH', confidence: 'medium', reason: 'white box with ECG patch drawing' },
    { product_id: 'NOT-A-PRODUCT', confidence: 'high', reason: 'hallucinated id' },
    { product_id: SENSOR, confidence: 'low', reason: 'round sensor' } ] });
  const vbe = new Backend(vdir, { VISION_PROVIDER: 'mock', VISION_MOCK_JSON: reply });
  vbe.seed();
  await vbe.start();
  const vws = prepareWorkspace(vbe.base, TOKEN);
  try {
    await check('TASK1 recognition: Vision candidates shown as AI candidates; pick -> detail -> still needs confirm; feedback logged', async () => {
      const photo = ctx.makeImage('blank', path.join(vdir, 'blank.png'));
      const posts = [];
      const spy = async (url, init) => { if (String(url).endsWith('/use')) posts.push(url); return fetch(url, init); };
      const p = await openPage(vws, INV, makeRuntime({ photo, fetch: spy }));
      await p.call('identifyByPhoto');
      let d = p.data();
      assert(d.view === 'candidates' && /AI 후보|AI candidates/.test(d.candidateTitle), 'vision candidates: ' + d.view + ' ' + d.candidateTitle);
      assert(d.candidates.map((c) => c.product_id).join(',') === 'HICARDI-PATCH,' + SENSOR, 'unknown id dropped: ' + d.candidates.map((c) => c.product_id));
      assert(/medium/.test(d.candidates[0].label) && /ECG/.test(d.candidates[0].reason), 'confidence + reason shown');
      await p.call('selectProduct', { id: 'HICARDI-PATCH' });
      await tick(30);
      d = p.data();
      assert(d.view === 'detail' && d.product.product_id === 'HICARDI-PATCH', 'detail after pick');
      await p.call('askUseOne');
      assert(p.data().view === 'confirm', 'confirmation still required');
      await p.call('cancelUse');
      assert(posts.length === 0 && await vbe.stock('HICARDI-PATCH') === 15, 'no decrement from a candidate');
      const stats = (await vbe.api('/api/v1/inventory/recognition-stats')).by_kind;
      assert(stats.vision.candidates === 1 && stats.vision.user_selected === 1, 'stats: ' + JSON.stringify(stats.vision));
    });

    await check('TASK1 recognition: candidates -> "목록에서 선택" -> list, manual fallback counted', async () => {
      const photo = ctx.makeImage('blank', path.join(vdir, 'blank2.png'));
      const p = await openPage(vws, INV, makeRuntime({ photo }));
      await p.call('identifyByPhoto');
      await p.call('manualFallback');
      await tick(30);
      assert(p.data().view === 'list', 'back to list');
      const stats = (await vbe.api('/api/v1/inventory/recognition-stats')).by_kind;
      assert(stats.vision.user_manual_fallback === 1, 'fallback counted');
    });
  } finally {
    await vbe.stop();
  }
}
