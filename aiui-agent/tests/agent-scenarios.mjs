// AI agent page scenarios for run-aiui-checks.mjs: real FastAPI + SQLite + the server agent, with the MOCK LLM
// provider driven by a script file (AGENT_MOCK_SCRIPT). They prove the page <-> server contract (status views,
// confirm/cancel, capture flow, real error causes), NOT that Gemini picks the right tool: that is scripts/eval_agent.py.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const AG = 'pages/agent/agent.ink';
const HOME = 'pages/index/index.ink';
const SENSOR = 'CARE-SENS-AIR-SENSOR';

const SCRIPT = {
  rules: [
    { contains: 'QR', step: { calls: [{ name: 'inventory_scan_qr', args: {} }] } },
    { contains: '2개 사용', step: { calls: [{ name: 'inventory_prepare_use_stock', args: { product_id: SENSOR, quantity: 2 } }] } },
    { contains: '재고', step: { calls: [{ name: 'inventory_get_stock', args: { product_id: SENSOR } }] } },
  ],
  after_tool: { text: '(mock) 케어센스 에어 센서 재고를 확인했습니다.' },
  default: { text: '(mock) 무엇을 도와드릴까요?' },
};

export async function agentScenarios(ctx) {
  const { check, assert, tick, openPage, makeRuntime, makeImage, prepareWorkspace, Backend, TOKEN, tmp } = ctx;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'agent-backend-'));
  const scriptPath = path.join(dir, 'mock-script.json');
  fs.writeFileSync(scriptPath, JSON.stringify(SCRIPT));
  const be = new Backend(dir, { LLM_PROVIDER: 'mock', AGENT_MOCK_SCRIPT: scriptPath, LLM_MODEL: '' });
  be.seed();
  await be.start();
  const ws = prepareWorkspace(be.base, TOKEN);
  const qrPhoto = makeImage('qr', path.join(tmp, 'agent-qr.png'), SENSOR);

  try {
    await check('AGENT home: AI agent is a menu entry after the existing ones (RV101 order kept) and a voice command', async () => {
      const rt = makeRuntime();
      const p = await openPage(ws, HOME, rt);
      for (let i = 0; i < 6; i++) await p.call('next');
      assert(p.data().menuLabel === p.data().t.agent, 'label: ' + p.data().menuLabel);
      await p.call('activate');
      assert(rt.state.navigation.pop() === '/pages/agent/agent', 'menu -> agent');
      const rt2 = makeRuntime({ speechEnabled: true, speech: ['AI 에이전트 열어 줘'] });
      const p2 = await openPage(ws, HOME, rt2);
      await p2.call('voice');
      assert(rt2.state.navigation.join() === '/pages/agent/agent', 'voice -> agent: ' + rt2.state.navigation.join());
    });

    await check('AGENT voice "사용" -> confirmation view, no change; double confirm tap -> one decrement; DEMO label (mock)', async () => {
      const before = await be.stock(SENSOR);
      const uses = await be.uses();
      const rt = makeRuntime({ speechEnabled: true, speech: ['케어센스 센서 2개 사용했어'] });
      const p = await openPage(ws, AG, rt);
      await p.call('talk');
      let d = p.data();
      assert(d.view === 'confirm' && d.confirmation && d.confirmation.quantity === 2, 'confirm view: ' + JSON.stringify(d));
      assert(d.heard === '케어센스 센서 2개 사용했어', 'heard line');
      assert(d.demo === true, 'mock provider must be labelled DEMO');
      assert(await be.stock(SENSOR) === before, 'no stock change before confirm');
      await Promise.all([p.call('confirm'), p.call('confirm')]);
      d = p.data();
      assert(d.view === 'done' && d.confirmation === null, 'done: ' + JSON.stringify(d));
      assert(await be.stock(SENSOR) === before - 2, 'stock -2 once');
      assert(await be.uses() === uses + 1, 'exactly one use transaction');
    });

    await check('AGENT cancel on the confirmation -> cancelled view, stock unchanged', async () => {
      const before = await be.stock(SENSOR);
      const p = await openPage(ws, AG, makeRuntime());
      await p.call('newChat');
      await p.call('sendText', '케어센스 센서 2개 사용했어');
      assert(p.data().view === 'confirm', 'confirm first');
      await p.call('cancel');
      const d = p.data();
      assert(d.view === 'cancelled' && d.confirmation === null, 'cancelled: ' + JSON.stringify(d));
      assert(await be.stock(SENSOR) === before, 'unchanged');
    });

    await check('AGENT RV101 keys: on a confirmation Enter = Cancel (default), Down+Enter = Confirm once', async () => {
      const key = (code) => ({ code, prevented: false, preventDefault() { this.prevented = true; } });
      const before = await be.stock(SENSOR);
      const p = await openPage(ws, AG, makeRuntime());
      await p.call('newChat');
      await p.call('sendText', '케어센스 센서 2개 사용했어');
      await p.call('onKeyUp', key('Enter'));
      assert(p.data().view === 'cancelled' && await be.stock(SENSOR) === before, 'default key action cancels: ' + p.data().view);
      await p.call('sendText', '케어센스 센서 2개 사용했어');
      assert(p.data().view === 'confirm', 'confirm again');
      const down = key('ArrowDown');
      await p.call('onKeyUp', down);
      assert(down.prevented && p.data().keySelection === p.data().t.agConfirmBtn, 'selection: ' + p.data().keySelection);
      await tick(400); // Enter debounce (350 ms)
      await p.call('onKeyUp', key('Enter'));
      assert(p.data().view === 'done' && await be.stock(SENSOR) === before - 2, 'confirmed once: ' + p.data().view);
    });

    await check('AGENT read-only question -> success view with the stock (tool result, not model text)', async () => {
      const p = await openPage(ws, AG, makeRuntime());
      await p.call('newChat');
      await p.call('sendText', '케어센스 센서 재고 알려줘');
      const d = p.data();
      assert(d.view === 'done' && /\d+/.test(d.message), 'stock answer: ' + d.message);
    });

    await check('AGENT "QR 찍어줘" -> capture view -> photo upload -> server decodes -> product resolved', async () => {
      const rt = makeRuntime({ photo: qrPhoto });
      const p = await openPage(ws, AG, rt);
      await p.call('newChat');
      await p.call('sendText', 'QR 찍어줘');
      let d = p.data();
      assert(d.view === 'capture' && d.action && d.action.purpose === 'inventory_qr', 'capture view: ' + JSON.stringify(d));
      await p.call('capture');
      d = p.data();
      assert(d.view !== 'error', 'no error: ' + d.errorCode + ' ' + d.message);
      assert(/케어센스|CareSens/.test(d.message), 'resolved product in message: ' + d.message);
    });

    await check('AGENT capture: camera failure is reported as CAMERA_FAILED (not "AI did not understand")', async () => {
      const p = await openPage(ws, AG, makeRuntime({ photo: null }));
      await p.call('newChat');
      await p.call('sendText', 'QR 찍어줘');
      await p.call('capture');
      const d = p.data();
      assert(d.view === 'capture' && d.errorCode === 'CAMERA_FAILED', 'camera error: ' + JSON.stringify(d));
    });

    await check('AGENT STT: no SpeechRecognition -> STT_UNAVAILABLE; recognizer error -> STT_ERROR (model never called)', async () => {
      const p = await openPage(ws, AG, makeRuntime({ speechEnabled: false }));
      await p.call('talk');
      let d = p.data();
      assert(d.view === 'error' && /^STT_UNAVAILABLE/.test(d.errorCode), 'unavailable: ' + JSON.stringify(d));
      const p2 = await openPage(ws, AG, makeRuntime({ speechEnabled: true, speech: [] }));
      await p2.call('talk');
      d = p2.data();
      assert(d.view === 'error' && /^STT_/.test(d.errorCode) && d.errorCode !== 'STT_UNAVAILABLE', 'stt error: ' + JSON.stringify(d));
    });

    await check('AGENT wrong token -> UNAUTHORIZED; server down -> SERVER_UNREACHABLE', async () => {
      const ws2 = prepareWorkspace(be.base, 'wrong-token-xxxxxxxx');
      const p = await openPage(ws2, AG, makeRuntime());
      await p.call('sendText', '케어센스 센서 재고 알려줘');
      assert(p.data().errorCode === 'UNAUTHORIZED', 'auth: ' + JSON.stringify(p.data()));
      const ws3 = prepareWorkspace('http://127.0.0.1:9', TOKEN);
      const p3 = await openPage(ws3, AG, makeRuntime());
      await p3.call('sendText', '케어센스 센서 재고 알려줘');
      assert(p3.data().errorCode === 'SERVER_UNREACHABLE', 'network: ' + JSON.stringify(p3.data()));
    });
  } finally {
    await be.stop();
  }
}
