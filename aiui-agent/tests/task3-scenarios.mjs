// Task 3 (device user guide) scenarios for run-aiui-checks.mjs. Real FastAPI + SQLite with the DEMO
// virtual-device manuals imported; STT is mocked. Proves page flow and server contract, not RV101 behaviour.
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const GUIDE = 'pages/guide/guide.ink';
const HOME = 'pages/index/index.ink';

export async function task3Scenarios(ctx) {
  const { check, assert, openPage, makeRuntime, prepareWorkspace, Backend, TOKEN, ROOT, PYTHON } = ctx;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'task3-backend-'));
  const be = new Backend(dir);
  be.seed();
  execFileSync(PYTHON, ['scripts/import_manuals.py', '--demo'], { cwd: ROOT, env: be.env(), stdio: 'pipe' });
  await be.start();
  const ws = prepareWorkspace(be.base, TOKEN);
  try {
    await check('TASK3 home lists the device user guide; existing menus kept', async () => {
      const rt = makeRuntime();
      const p = await openPage(ws, HOME, rt);
      for (let i = 0; i < 6; i++) {
        await p.call('activate');
        await p.call('onShow');
        await p.call('next');
      }
      assert(rt.state.navigation.join(',') === [
        '/pages/inventory/inventory', '/pages/inventory/inventory?focus=qr', '/pages/meal/meal',
        '/pages/diary/diary', '/pages/guide/guide', '/pages/worklog/worklog',
      ].join(','), 'menus: ' + rt.state.navigation.join(','));
    });

    await check('TASK3 E2E: product -> voice question -> manual search -> page-cited steps -> next / prev / repeat (TTS) / source', async () => {
      const rt = makeRuntime({ tts: true, speechEnabled: true, speech: ['연결이 안 될 때 어디부터 점검해?', '다음', '이 단계 다시 알려줘', '어떤 매뉴얼의 몇 페이지야?'] });
      const p = await openPage(ws, GUIDE, rt);
      let d = p.data();
      assert(d.view === 'products' && d.products.some((x) => /하이카디 M350 · 승인된 문서 없음/.test(x.line)), 'real products show no manual: ' + JSON.stringify(d.products));
      await p.call('selectProduct', { id: 'DEMO-X100' });
      await p.call('askVoice');
      d = p.data();
      assert(d.view === 'answer' && d.screenCount === 4 && d.screenIndex === 0, 'answer screens: ' + d.view + ' ' + d.screenCount);
      assert(d.screenBody === '휴대폰의 블루투스가 켜져 있는지 확인합니다.' && /p\.5/.test(d.screenCite) && /v1\.0/.test(d.screenCite), 'step 1 + cite: ' + d.screenCite);
      assert(/DEMO/.test(d.demoLine), 'DEMO marked');
      await p.call('askVoice');                      // "다음"
      assert(p.data().screenIndex === 1 && /1미터/.test(p.data().screenBody), 'next step');
      await p.call('askVoice');                      // "이 단계 다시 알려줘"
      assert(rt.state.spoken.some((x) => /1미터/.test(x.text)), 'read again via TTS: ' + JSON.stringify(rt.state.spoken));
      await p.call('askVoice');                      // "몇 페이지"
      d = p.data();
      assert(d.view === 'source' && d.sourceLines.some((l) => /사용설명서 v1\.0 p\.5/.test(l.line)), 'source: ' + JSON.stringify(d.sourceLines));
      await p.call('backToAnswer');
      await p.call('prevScreen');
      assert(p.data().screenIndex === 0, 'prev');
      await p.call('prevScreen');
      assert(/첫 단계|First/.test(p.data().message), 'first step note');
    });

    await check('TASK3 safety notes come first and verbatim; real product without manual -> no steps', async () => {
      const p = await openPage(ws, GUIDE, makeRuntime());
      await p.call('selectProduct', { id: 'DEMO-X100' });
      await p.call('openText');
      await p.call('onTextInput', { detail: { value: '표시등이 빨간색으로 깜박이면?' } });
      await p.call('askText');
      let d = p.data();
      assert(d.view === 'answer' && /주의|Caution/.test(d.screenTitle) && d.screenBody.startsWith('주의:'), 'safety first: ' + d.screenTitle + ' ' + d.screenBody);
      await p.call('changeProduct');
      await p.call('selectProduct', { id: 'HICARDI-M350' });
      assert(/승인된 문서가 없어|No approved/.test(p.data().message), 'no-manual note');
      await p.call('openText');
      await p.call('onTextInput', { detail: { value: '하이카디 연결 방법 알려줘' } });
      await p.call('askText');
      d = p.data();
      assert(d.view === 'notanswer' && /승인된 문서|No approved/.test(d.reasonLine), 'not answerable: ' + d.reasonLine);
    });

    await check('TASK3 not in manual / medical question / product clarification', async () => {
      const p = await openPage(ws, GUIDE, makeRuntime({ speechEnabled: true, speech: ['펌웨어 업데이트 방법', '혈당이 250이면 인슐린 용량을 늘려야 해?'] }));
      await p.call('selectProduct', { id: 'DEMO-X100' });
      await p.call('askVoice');
      assert(p.data().view === 'notanswer' && /확인되지 않습니다|Not found/.test(p.data().reasonLine), 'not in manual');
      await p.call('newQuestion');
      await p.call('askVoice');
      assert(/범위 밖|Outside/.test(p.data().reasonLine), 'medical refused: ' + p.data().reasonLine);
      await p.call('changeProduct');
      await p.call('ask', 'Y200 연결 방법');           // no product chosen, product named in the question
      assert(p.data().view === 'answer' && /모드 버튼/.test(p.data().screenBody), 'Y200 answer: ' + p.data().screenBody);
      await p.call('changeProduct');
      await p.call('selectProduct', { id: 'DEMO-X100' });
      await p.call('ask', 'Y200 연결 방법');           // X100 selected, Y200 asked -> never mixed
      assert(p.data().view === 'notanswer' && /다릅니다|different/.test(p.data().reasonLine) && p.data().candidates.length === 2, 'mismatch');
      await p.call('chooseCandidate', { id: 'DEMO-Y200' });
      assert(p.data().view === 'answer' && /모드 버튼/.test(p.data().screenBody), 'after choosing Y200');
    });

    await check('TASK3 server down -> offline message, no fake answer', async () => {
      const p = await openPage(ws, GUIDE, makeRuntime());
      await p.call('selectProduct', { id: 'DEMO-X100' });
      await be.stop();
      await p.call('ask', '설치 방법');
      assert(['ask', 'product'].includes(p.data().view) && /서버 연결 안 됨|No server/.test(p.data().message), 'offline: ' + p.data().message);
      await be.start();
    });
  } finally {
    await be.stop();
  }
}
