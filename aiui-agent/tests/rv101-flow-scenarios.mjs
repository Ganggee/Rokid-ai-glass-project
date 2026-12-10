// RV101 field-test flows (2026-12-10) for run-aiui-checks.mjs: home voice routing with the whole sentence kept,
// touchpad focus -> select -> next screen -> back on the guide / work-log / stock-count screens, guide documents,
// broad guide question -> covered topics, work-log draft from one sentence, stock count without a book change,
// drug permit answer with its MFDS source, Chinese-only transcript refused. Real FastAPI + SQLite; STT is mocked.
// This is the AIUI logic harness, not the Simulator and not the device.
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const HOME = 'pages/index/index.ink';
const GUIDE = 'pages/guide/guide.ink';
const WORKLOG = 'pages/worklog/worklog.ink';
const INV = 'pages/inventory/inventory.ink';
const AGENT_PAGE = 'pages/agent/agent.ink';

function key(code) {
  return { code, prevented: false, preventDefault() { this.prevented = true; } };
}

// synthetic test documents (not manufacturer text): one assembly-only product and one with several sections
const GLIA_MD = `<!-- page: 1 -->
# 글리아 청진기 조립 순서

1. 헤드에 진동판을 끼웁니다.
2. 헤드와 Y자 연결부를 튜브로 잇습니다.
3. 귀관 끝에 이어팁을 끼웁니다.

# 조립 구성품

헤드, 진동판, 튜브, Y자 연결부, 귀관, 이어팁으로 구성됩니다.
`;
const AIR_MD = `<!-- page: 46 -->
# 센서 부착 순서

1. 라벨에서 유효기간을 확인합니다.
2. 부착 부위를 알코올 솜으로 닦고 말립니다.
3. 어플리케이터를 수평으로 대고 버튼을 누릅니다.

<!-- page: 53 -->
# 센서 연결이 안 될 때 조치

1. 센서와 스마트 기기를 가까이 둡니다.
2. 블루투스를 껐다 켭니다.
`;

async function press(p, ...codes) {
  for (const c of codes) await p.call('onKeyUp', key(c));
}

// ArrowDown until the highlighted label matches, then Enter
async function pick(p, re, limit = 25) {
  for (let i = 0; i < limit; i++) {
    await press(p, 'ArrowDown');
    if (re.test(p.data().keySelection)) {
      await new Promise((r) => setTimeout(r, 400));  // acceptEnter debounce (350 ms)
      await press(p, 'Enter');
      return true;
    }
  }
  throw new Error('no option ' + re + ' (last ' + p.data().keySelection + ')');
}

export async function rv101FlowScenarios(ctx) {
  const { check, assert, openPage, makeRuntime, prepareWorkspace, Backend, TOKEN, ROOT, PYTHON } = ctx;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'rv101-flow-'));
  const be = new Backend(dir, { LLM_PROVIDER: 'none', GUIDE_LLM_PROVIDER: 'none', WORKLOG_LLM_PROVIDER: 'none' });
  execFileSync(PYTHON, ['scripts/seed_demo_data.py', '--reset', '--with-agent-demo'], { cwd: ROOT, env: be.env(), stdio: 'pipe' });
  const man = path.join(dir, 'manuals');
  fs.mkdirSync(man);
  fs.writeFileSync(path.join(man, 'glia.md'), GLIA_MD);
  fs.writeFileSync(path.join(man, 'air.md'), AIR_MD);
  fs.writeFileSync(path.join(man, 'manifest.csv'), 'product_id,model,manual_title,version,revision_date,language,source_kind,approval_status,file_path,sha256\n'
    + 'GLIA-STETHOSCOPE,Glia Stethoscope,TEST 글리아 조립 요약,T-1,2026-12-01,ko,text,approved,glia.md,\n'
    + 'CARESENS-AIR,CareSens Air,TEST 케어센스 에어 요약,T-REV5,2026-10-01,ko,text,approved,air.md,\n');
  execFileSync(PYTHON, ['scripts/import_manuals.py', '--manifest', path.join(man, 'manifest.csv')], { cwd: ROOT, env: be.env(), stdio: 'pipe' });
  await be.start();
  const ws = prepareWorkspace(be.base, TOKEN);
  try {
    await check('RV101 home voice keeps the sentence: guide / work log / count / inventory / agent; Chinese-only is not run', async () => {
      const cases = [
        ['글리아 청진기 사용법 알려줘', /^\/pages\/guide\/guide\?product=GLIA-STETHOSCOPE&q=/],
        ['케어센스 에어 사용법 알려줘', /^\/pages\/guide\/guide\?product=CARESENS-AIR&q=/],
        ['업무일지 써 줘', /^\/pages\/worklog\/worklog\?mode=new$/],
        ['이전 업무일지 보여 줘', /^\/pages\/worklog\/worklog\?mode=list$/],
        ['오늘 입고 검수 완료했다고 업무일지에 적어 줘', /^\/pages\/worklog\/worklog\?mode=new&text=/],
        ['NW400 재고실사 시작', /^\/pages\/inventory\/inventory\?count=/],
        ['스티렌정 성분 알려줘', /^\/pages\/agent\/agent\?q=/],
        ['의료기기 사용가이드 열어 줘', /^\/pages\/guide\/guide$/],
      ];
      for (const [speech, re] of cases) {
        const rt = makeRuntime({ speechEnabled: true, speech: [speech] });
        const p = await openPage(ws, HOME, rt);
        await p.call('voice');
        assert(rt.state.navigation.length === 1 && re.test(rt.state.navigation[0]), speech + ' -> ' + rt.state.navigation.join());
        assert(p.data().voiceStatus.indexOf(speech) >= 0, 'heard text shown: ' + p.data().voiceStatus);
      }
      const rt = makeRuntime({ speechEnabled: true, speech: ['今天入库检查完成了'] });
      const p = await openPage(ws, HOME, rt);
      await p.call('voice');
      assert(rt.state.navigation.length === 0 && /한국어가 아닌/.test(p.data().voiceStatus), 'chinese: ' + p.data().voiceStatus);
    });

    await check('RV101 guide from home: broad question -> covered topics (doc+version) -> pick by touchpad -> cited steps -> follow-up keeps product', async () => {
      const rt = makeRuntime({ speechEnabled: true, speech: ['조립 순서 알려줘'] });
      const p = await openPage(ws, GUIDE, rt, { product: 'GLIA-STETHOSCOPE', q: encodeURIComponent('글리아 청진기 사용법 알려줘') });
      let d = p.data();
      assert(d.view === 'topics' && d.productName === '글리아 청진기', 'topics view: ' + d.view + ' ' + d.reasonLine);
      assert(d.topics.length === 2 && /조립 순서/.test(d.topics[0].line) && /TEST 글리아 조립 요약 vT-1/.test(d.message), 'topics: ' + JSON.stringify(d.topics) + d.message);
      await pick(p, /조립 순서/);
      d = p.data();
      assert(d.view === 'answer' && d.screenBody === '헤드에 진동판을 끼웁니다.' && /TEST 글리아 조립 요약 vT-1 p\.1/.test(d.screenCite), 'answer: ' + d.view + d.screenCite);
      await pick(p, /^다음$|Next/);
      assert(p.data().screenIndex === 1, 'next step by touchpad');
      await p.call('newQuestion');
      await p.call('askVoice');  // "조립 순서 알려줘" without the product name
      d = p.data();
      assert(d.view === 'answer' && /p\.1/.test(d.screenCite), 'follow-up kept product: ' + d.view + ' ' + d.message);
      await pick(p, /근거|출처|Source/);
      assert(p.data().view === 'source' && p.data().sourceLines.some((l) => /TEST 글리아 조립 요약 vT-1 p\.1/.test(l.line)), 'source');
      await press(p, 'Backspace');
      assert(p.data().view === 'answer', 'back to answer');
    });

    await check('RV101 guide tab by touchpad: product -> documents (title v version) -> contents -> page text -> back restores -> voice question with version', async () => {
      const rt = makeRuntime({ speechEnabled: true, speech: ['센서 부착 방법 알려줘'] });
      const p = await openPage(ws, GUIDE, rt);
      assert(p.data().view === 'products', 'product list');
      await pick(p, /케어센스 에어/);
      let d = p.data();
      assert(d.view === 'product' && d.productName === '케어센스 에어', 'product view: ' + d.view);
      await pick(p, /문서 보기|Documents/);
      d = p.data();
      assert(d.view === 'docs' && /TEST 케어센스 에어 요약 vT-REV5/.test(d.docs[0].line), 'docs: ' + JSON.stringify(d.docs));
      await pick(p, /TEST 케어센스/);
      d = p.data();
      assert(d.view === 'outline' && d.sections.map((x) => x.line).join('|') === 'p.46 센서 부착 순서|p.53 센서 연결이 안 될 때 조치', 'outline: ' + JSON.stringify(d.sections));
      await pick(p, /p\.53/);
      d = p.data();
      assert(d.view === 'page' && /vT-REV5 p\.53/.test(d.pageTitle) && d.pageLines.some((l) => /블루투스/.test(l.line)), 'page: ' + d.pageTitle);
      await pick(p, /이전 쪽|Prev page/);
      assert(/p\.46/.test(p.data().pageTitle), 'prev page goes to p.46');
      await press(p, 'Backspace');
      assert(p.data().view === 'outline' && /p\.53/.test(p.data().keySelection), 'back restores the contents position: ' + p.data().keySelection);
      await pick(p, /음성 질문|Ask \(voice\)/);
      d = p.data();
      assert(d.view === 'answer' && /vT-REV5 p\.46/.test(d.screenCite), 'voice question cites version + page: ' + d.screenCite);
    });

    await check('RV101 work log: home sentence -> heard draft -> use -> draft review -> save -> past logs by touchpad -> detail -> back restores', async () => {
      const rt = makeRuntime({ speechEnabled: true });
      const p = await openPage(ws, WORKLOG, rt, { mode: 'new', text: encodeURIComponent('오늘 입고 검수 완료했다') });
      let d = p.data();
      assert(d.view === 'heard' && d.heardText === '오늘 입고 검수 완료했다', 'heard: ' + d.view + ' ' + d.heardText);
      await press(p, 'Enter');  // first choice = use
      d = p.data();
      assert(d.view === 'compose' && /입고 검수/.test(d.sttLine), 'compose: ' + d.view);
      await pick(p, /템플릿 정리|Template/);
      assert(p.data().view === 'review', 'review: ' + p.data().view);
      for (let i = 0; i < 6 && p.data().view === 'review'; i++) await p.call('nextStep');
      assert(p.data().view === 'saveq', 'save question');
      await new Promise((r) => setTimeout(r, 400));
      await press(p, 'ArrowDown');
      assert(/저장|Save/.test(p.data().keySelection), 'save highlighted: ' + p.data().keySelection);
      await new Promise((r) => setTimeout(r, 400));
      await press(p, 'Enter');
      assert(p.data().view === 'saved', 'saved: ' + p.data().view + ' ' + p.data().message);
      await pick(p, /이전 일지|Past logs/);
      d = p.data();
      assert(d.view === 'list' && d.listItems.length === 1, 'list: ' + JSON.stringify(d.listItems));
      await pick(p, new RegExp(d.listItems[0].line.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').slice(0, 10)));
      d = p.data();
      assert(d.view === 'detail' && d.detailLines.some((l) => /입고 검수/.test(l.line)), 'detail: ' + JSON.stringify(d.detailLines));
      await press(p, 'Backspace');
      assert(p.data().view === 'list' && p.data().keySelection === d.listItems[0].line, 'back restores list position');
    });

    await check('RV101 work log: cancelled voice draft is not saved; home menu moves between new / past by touchpad', async () => {
      const p = await openPage(ws, WORKLOG, makeRuntime(), { mode: 'new', text: encodeURIComponent('취소할 초안 내용') });
      assert(p.data().view === 'heard', 'heard');
      await pick(p, /작성 취소|Discard/);
      assert(p.data().view === 'home', 'discarded -> home: ' + p.data().view);
      const list = await be.api('/api/v1/worklogs?limit=50');
      assert(!list.items.some((x) => /취소할 초안/.test(JSON.stringify(x))), 'cancelled draft not in records');
      await press(p, 'ArrowDown');
      assert(/새 기록|New log/.test(p.data().keySelection), 'focus on new');
      await press(p, 'ArrowDown');
      assert(/이전 일지|Past logs/.test(p.data().keySelection), 'focus on past');
      await new Promise((r) => setTimeout(r, 400));
      await press(p, 'Enter');
      assert(p.data().view === 'list', 'past logs opened');
    });

    await check('RV101 stock count: "NW400 실제 수량은 8개야" -> book vs counted difference -> cancel -> book unchanged; touchpad count from the list', async () => {
      const before = await be.stock('NW400-DEMO');
      const p = await openPage(ws, INV, makeRuntime(), { count: encodeURIComponent('NW400 실제 수량은 8개야') });
      let d = p.data();
      assert(d.view === 'countDiff' && d.countQty === 8 && d.countExpected === before && d.countDiff === String(8 - before), 'diff: ' + JSON.stringify([d.view, d.countQty, d.countExpected, d.countDiff]));
      await pick(p, /^취소$|^Cancel$/);
      assert(p.data().view === 'detail' && /그대로|unchanged/.test(p.data().message), 'cancelled: ' + p.data().message);
      assert(await be.stock('NW400-DEMO') === before, 'book stock unchanged');
      // menu path: list -> 재고 실사 -> product -> +1 -> difference -> re-enter -> voice "8개" -> difference
      const q = await openPage(ws, INV, makeRuntime({ speechEnabled: true, speech: ['8개'] }));
      await pick(q, /재고 실사|Stock count/);
      assert(q.data().view === 'countPick', 'count pick');
      await pick(q, /NW400/);
      d = q.data();
      assert(d.view === 'count' && d.countExpected === before && d.product.product_id === 'NW400-DEMO', 'count view');
      await pick(q, /^\+1$/);
      await pick(q, /차이 확인|Check difference/);
      assert(q.data().view === 'countDiff' && q.data().countDiff === '+1', 'diff +1');
      await pick(q, /수량 다시 입력|Re-enter/);
      await pick(q, /음성|Voice/);
      assert(q.data().countQty === 8, 'voice 8 for the chosen product: ' + q.data().countQty);
      await pick(q, /차이 확인|Check difference/);
      assert(q.data().view === 'countDiff', 'diff again');
      assert(await be.stock('NW400-DEMO') === before, 'still unchanged before apply');
    });

    await check('RV101 stock count apply: confirm once -> one adjust; "재고실사 시작" without product asks for the product', async () => {
      const p = await openPage(ws, INV, makeRuntime(), { count: encodeURIComponent('NW400 실제 수량은 8개야') });
      await pick(p, /장부에 반영|Apply to book/);
      assert(p.data().view === 'countConfirm', 'final confirmation');
      await pick(p, /^반영 확인$|^Apply$/);
      assert(await be.stock('NW400-DEMO') === 8, 'applied once');
      const q = await openPage(ws, INV, makeRuntime(), { count: encodeURIComponent('재고실사 시작') });
      assert(q.data().view === 'countPick', 'no product -> pick: ' + q.data().view);
    });

    await check('RV101 agent from home: "스티렌정 성분 알려줘" -> MFDS permit answer with source (no model needed); dosing request refused', async () => {
      const p = await openPage(ws, AGENT_PAGE, makeRuntime(), { q: encodeURIComponent('스티렌정 성분 알려줘') });
      const d = p.data();
      assert(d.view === 'done' && /동아에스티/.test(d.message) && /애엽95%에탄올 연조엑스/.test(d.message) && /60 밀리그램/.test(d.message)
        && /식약처/.test(d.message) && /200500248/.test(d.message), 'drug: ' + d.view + ' ' + d.message);
      await p.call('sendText', '배 아픈데 무슨 약 먹어야 해?');
      assert(/범위가 아닙니다/.test(p.data().message), 'symptom request refused: ' + p.data().message);
      const rt = makeRuntime({ speechEnabled: true, speech: ['斯替伦片成分'] });
      const q = await openPage(ws, AGENT_PAGE, rt);
      await q.call('talk');
      assert(q.data().errorCode === 'STT_NON_KOREAN', 'chinese transcript not sent: ' + q.data().errorCode);
    });
  } finally {
    await be.stop();
  }
}
