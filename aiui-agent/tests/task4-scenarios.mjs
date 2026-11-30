// Task 4 (field work log) scenarios for run-aiui-checks.mjs: real FastAPI + SQLite, mocked camera / STT.
// These prove the page flow and server contract, not that RV101 STT or the camera behave the same way.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const WL = 'pages/worklog/worklog.ink';
const HOME = 'pages/index/index.ink';
const DEMO = '케어센스 센서 2개 부족, 내일 보충 필요';

export async function task4Scenarios(ctx) {
  const { check, assert, tick, openPage, makeRuntime, makeImage, prepareWorkspace, Backend, TOKEN, tmp } = ctx;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'task4-backend-'));
  const be = new Backend(dir);
  be.seed();
  await be.start();
  const ws = prepareWorkspace(be.base, TOKEN);
  const photo = makeImage('meal_before', path.join(tmp, 't4.jpg'));
  const photo2 = makeImage('meal_after', path.join(tmp, 't4b.jpg'));
  const confirmed = async () => (await be.api('/api/v1/worklogs')).count;
  const walkToSave = async (p) => { for (let i = 0; i < 8 && p.data().view === 'review'; i++) await p.call('nextStep'); };

  try {
    await check('TASK4 home lists the work log next to the existing menus (inventory, meal, diary kept)', async () => {
      const rt = makeRuntime();
      const p = await openPage(ws, HOME, rt);
      await p.call('openWorklog');
      assert(rt.state.navigation.pop() === '/pages/worklog/worklog', 'navigates to worklog');
      for (const m of ['openInventory', 'openMeal', 'openDiary']) { await p.call(m); }
      assert(rt.state.navigation.join(',') === '/pages/inventory/inventory,/pages/meal/meal,/pages/diary/diary', 'old menus kept');
    });

    await check('TASK4 E2E: new log -> photo -> voice -> "heard" check -> template draft -> 3 review steps -> save x3 -> 1 record -> restart -> list -> CSV', async () => {
      const rt = makeRuntime({ photo, speechEnabled: true, speech: [DEMO] });
      const p = await openPage(ws, WL, rt);
      await p.call('newLog');
      let d = p.data();
      assert(d.view === 'compose' && /작성 중|Editing/.test(d.saveLine), 'compose, not saved: ' + d.saveLine);
      await p.call('takePhoto');
      assert(p.data().photoCount === 1 && /사진 촬영 완료|Photo taken/.test(p.data().photoLine), 'photo line: ' + p.data().photoLine);
      await p.call('voice');
      assert(p.data().view === 'heard' && p.data().heardText === DEMO, 'heard view');
      await p.call('useHeard');
      assert(/음성 인식 완료|Speech recognised/.test(p.data().sttLine), 'stt line: ' + p.data().sttLine);
      assert(await confirmed() === 0, 'no record yet');
      await p.call('tidy');
      d = p.data();
      assert(d.view === 'review' && d.stepCount === 3, 'steps info/obs/follow-up, got ' + d.stepCount);
      await p.call('nextStep');
      assert(p.data().step.items[0].text === '케어센스 센서 2개 부족', 'observation: ' + JSON.stringify(p.data().step.items));
      await p.call('nextStep');
      assert(p.data().step.key === 'follow_up_actions' && p.data().step.items[0].text === '내일 보충 필요', 'follow-up step');
      await p.call('nextStep');
      assert(p.data().view === 'saveq', 'save question');
      assert(await confirmed() === 0, 'still no record before Save');
      await Promise.all([p.call('save'), p.call('save'), p.call('save')]);
      d = p.data();
      assert(d.view === 'saved' && /서버 저장 완료|Saved on server/.test(d.savedLines[0].line) && /사진 1|Photos 1/.test(d.savedLines[1].line), 'saved: ' + JSON.stringify(d.savedLines));
      assert(await confirmed() === 1, 'exactly one record');
      assert(rt.storage.get('worklog.journal.v1') === undefined, 'journal cleared');
      await be.stop();
      await be.start();
      const p2 = await openPage(ws, WL, makeRuntime());
      await p2.call('filterAll');
      assert(p2.data().listItems.length === 1 && /확인 필요/.test(p2.data().listItems[0].line), 'list after restart: ' + JSON.stringify(p2.data().listItems));
      await p2.call('openDetail', { id: p2.data().listItems[0].id });
      assert(p2.data().detailLines.some((l) => /후속|Follow-up/.test(l.line) && /내일 보충 필요/.test(l.line)), 'detail lines');
      const buf = Buffer.from(await (await fetch(be.base + '/api/v1/worklogs/export?format=csv', { headers: { Authorization: 'Bearer ' + TOKEN } })).arrayBuffer());
      assert(buf[0] === 0xef && buf[1] === 0xbb && buf[2] === 0xbf, 'UTF-8 BOM for Excel');
      assert(buf.toString('utf8').includes('케어센스 센서 2개 부족'), 'CSV has the Korean text');
    });

    await check('TASK4 cancel -> draft removed, no record', async () => {
      const before = await confirmed();
      const rt = makeRuntime({ speechEnabled: true, speech: ['하이카디 체험 장비 외관 정상'] });
      const p = await openPage(ws, WL, rt);
      await p.call('newLog');
      const draftId = rt.storage.get('worklog.journal.v1').draftId;
      await p.call('voice');
      await p.call('useHeard');
      await p.call('discard');
      assert(p.data().view === 'home' && await confirmed() === before, 'no record');
      const g = await fetch(be.base + '/api/v1/worklogs/' + draftId, { headers: { Authorization: 'Bearer ' + TOKEN } });
      assert(g.status === 404, 'draft deleted on the server');
    });

    await check('TASK4 no speech on device -> typed text works; STT corrected by hand keeps raw + edited', async () => {
      const p = await openPage(ws, WL, makeRuntime());
      await p.call('newLog');
      await p.call('voice');
      assert(/텍스트|Type/.test(p.data().message), 'suggests text: ' + p.data().message);
      await p.call('openText');
      await p.call('onTextInput', { detail: { value: '하이카디 체험 장비 외관 정상' } });
      await p.call('useText');
      await p.call('tidy');
      await walkToSave(p);
      await p.call('save');
      const id = p.data().savedLines[0].line.match(/ID (\w+)/)[1];
      const item = (await be.api('/api/v1/worklogs?q=' + encodeURIComponent('외관 정상'))).items.find((x) => x.id.startsWith(id));
      const full = await be.api('/api/v1/worklogs/' + item.id);
      assert(full.transcription_method === 'typed_hud' && full.record_status === '정상', 'typed + normal');

      const rt = makeRuntime({ speechEnabled: true, speech: ['케어센스 센서 두 개 부족'] });
      const q = await openPage(ws, WL, rt);
      await q.call('newLog');
      await q.call('voice');
      await q.call('editHeard');
      await q.call('onTextInput', { detail: { value: '케어센스 센서 세 개 부족' } });
      await q.call('useText');
      const wid = rt.storage.get('worklog.journal.v1').draftId;
      const dr = await be.api('/api/v1/worklogs/' + wid);
      assert(dr.raw_transcript === '케어센스 센서 두 개 부족' && dr.edited_transcript === '케어센스 센서 세 개 부족' && dr.transcription_method === 'device_stt', 'raw vs edited: ' + JSON.stringify([dr.raw_transcript, dr.edited_transcript]));
      await q.call('discard');
    });

    await check('TASK4 unclear action -> wearer moves it to "done" -> saved as completed, status follows', async () => {
      const p = await openPage(ws, WL, makeRuntime({ speechEnabled: true, speech: ['하이카디 체험 장비 외관 정상, 패치 한 개 교체'] }));
      await p.call('newLog');
      await p.call('voice');
      await p.call('useHeard');
      await p.call('tidy');
      while (p.data().step.key !== 'actions_unclear') await p.call('nextStep');
      await p.call('openItem', { id: p.data().step.items[0].id });
      assert(p.data().view === 'item' && p.data().itemText === '패치 1개 교체', 'item view');
      await p.call('moveTo', { to: 'actions_completed' });
      await walkToSave(p);
      await p.call('save');
      const all = (await be.api('/api/v1/worklogs?q=' + encodeURIComponent('패치'))).items;
      const full = await be.api('/api/v1/worklogs/' + all[0].id);
      assert(full.structured.actions_completed[0] === '패치 1개 교체' && full.structured.actions_unclear.length === 0, 'moved');
      assert(full.structured.status === '조치 완료' && full.structure_source === 'user_edited', 'status ' + full.structured.status);
    });

    await check('TASK4 lost save response -> "not confirmed" -> reopen -> check status finds it saved (1 record)', async () => {
      const before = await confirmed();
      const lossy = async (url, init) => {
        const r = await fetch(url, init);
        if (/\/confirm$/.test(String(url))) throw new Error('connection reset (simulated)');
        return r;
      };
      const rt = makeRuntime({ fetch: lossy, speechEnabled: true, speech: [DEMO] });
      const p = await openPage(ws, WL, rt);
      await p.call('newLog');
      await p.call('voice');
      await p.call('useHeard');
      await p.call('tidy');
      await walkToSave(p);
      await p.call('save');
      assert(p.data().view === 'pending' && /미확인|not confirmed/.test(p.data().pendingText), 'pending: ' + p.data().pendingText);
      assert(!/서버 저장 완료|Saved on server/.test(p.data().saveLine), 'never shown as saved');
      const p2 = await openPage(ws, WL, makeRuntime({ storage: rt.storage }));
      assert(p2.data().view === 'saved', 'recovered as saved on reopen, got ' + p2.data().view);
      assert(await confirmed() === before + 1, 'exactly one');
    });

    await check('TASK4 server down while writing -> kept on device, not "saved" -> server back -> send again -> continue', async () => {
      await be.stop();
      const rt = makeRuntime();
      const p = await openPage(ws, WL, rt);
      await p.call('newLog');
      assert(/서버 연결 안 됨|No server/.test(p.data().message), 'offline message: ' + p.data().message);
      await p.call('openText');
      await p.call('onTextInput', { detail: { value: '전시회 부스 운영, 배너 파손' } });
      await p.call('useText');
      assert(/임시 보관|kept on device/.test(p.data().message), 'kept locally: ' + p.data().message);
      assert(rt.storage.get('worklog.journal.v1').transcript === '전시회 부스 운영, 배너 파손', 'journal has text');
      await be.start();
      const p2 = await openPage(ws, WL, makeRuntime({ storage: rt.storage }));
      assert(p2.data().view === 'pending', 'pending on reopen');
      await p2.call('checkPending');
      const j = rt.storage.get('worklog.journal.v1');
      assert(j.draftId && p2.data().view === 'compose', 'draft created and text sent');
      const dr = await be.api('/api/v1/worklogs/' + j.draftId);
      assert(dr.raw_transcript === '전시회 부스 운영, 배너 파손', 'server has the text');
      await p2.call('discard');
    });

    await check('TASK4 camera failure / duplicate photo / max 3 photos', async () => {
      const rt = makeRuntime({ photo: null });
      const p = await openPage(ws, WL, rt);
      await p.call('newLog');
      await p.call('takePhoto');
      assert(p.data().photoCount === 0 && /카메라|Camera/.test(p.data().message), 'camera error');
      rt.state.photo = photo;
      await p.call('takePhoto');
      await p.call('takePhoto');
      assert(p.data().photoCount === 1 && /같은 사진|Same photo/.test(p.data().photoLine), 'duplicate: ' + p.data().photoLine);
      rt.state.photo = photo2;
      await p.call('takePhoto');
      rt.state.photo = makeImage('blank', path.join(tmp, 't4c.png'));
      await p.call('takePhoto');
      rt.state.photo = makeImage('qr', path.join(tmp, 't4d.png'), 'X');
      await p.call('takePhoto');
      assert(p.data().photoCount === 3 && /최대|Max/.test(p.data().message), 'max photos: ' + p.data().photoCount + ' ' + p.data().message);
      await p.call('discard');
    });

    await check('TASK4 photo attached but photo AI off: review says "attached (not analysed by AI)", no photo-AI button', async () => {
      const rt = makeRuntime({ photo, speechEnabled: true, speech: [DEMO] });
      const p = await openPage(ws, WL, rt);
      await p.call('newLog');
      await p.call('takePhoto');
      await p.call('voice');
      await p.call('useHeard');
      assert(p.data().photoAiAvailable === false, 'photo AI reported unavailable');
      await p.call('tidy');
      const info = p.data().step.lines.join(' | ');
      assert(/사진 1 장 첨부 \(AI 분석 안 함\)|Photos 1 attached \(not analysed by AI\)/.test(info), 'info line: ' + info);
      assert(!p.data().step.lines.some((l) => /사진 AI 분석 1|Photo AI analysed/.test(l)), 'never shown as analysed');
      await p.call('discard');
    });
  } finally {
    await be.stop();
  }

  // photo AI (mock provider): candidates stay apart; only "observation" or "delete" are allowed; saved only after moving
  const vdir = fs.mkdtempSync(path.join(os.tmpdir(), 'task4-vision-'));
  const reply = JSON.stringify({ labels_seen: ['CareSens Air DEMO KIT'], product_names_seen: ['케어센스 에어'],
    visible_state: ['상자 열림', '센서 교체 완료됨'] });
  const vbe = new Backend(vdir, { WORKLOG_VISION_PROVIDER: 'mock', WORKLOG_VISION_MOCK_JSON: reply });
  vbe.seed();
  await vbe.start();
  try {
    const vws = prepareWorkspace(vbe.base, TOKEN);
    await check('TASK4 photo AI (mock): candidates step -> no "done" move -> move to observation -> save keeps only the moved one', async () => {
      const rt = makeRuntime({ photo, speechEnabled: true, speech: [DEMO] });
      const p = await openPage(vws, WL, rt);
      await p.call('newLog');
      await p.call('takePhoto');
      await p.call('voice');
      await p.call('useHeard');
      assert(p.data().photoAiAvailable === true, 'photo AI available');
      await p.call('tidyPhotoAi');
      let d = p.data();
      assert(d.view === 'review' && d.stepCount === 4, 'info/obs/follow-up/photo candidates, got ' + d.stepCount);
      assert(d.step.lines.some((l) => /사진 AI 분석 1\/1 \(데모\)|Photo AI analysed 1\/1 \(demo\)/.test(l)), 'analysed line: ' + d.step.lines.join(' | '));
      for (let i = 0; i < 3; i++) await p.call('nextStep');
      d = p.data();
      assert(d.step.key === 'visual_observation_candidates', 'photo step: ' + d.step.key);
      const texts = d.step.items.map((x) => x.text);
      assert(texts.indexOf('[사진 1] 보이는 상태: 상자 열림') >= 0 && !texts.some((x) => /완료/.test(x)), 'candidates: ' + texts.join(' | '));
      const box = d.step.items.find((x) => /상자 열림/.test(x.text));
      await p.call('openItem', { id: box.id });
      assert(p.data().view === 'item' && p.data().itemFromPhoto === true, 'photo item view');
      await p.call('moveTo', { to: 'actions_completed' });
      assert(p.data().view === 'item', 'a photo cannot become a completed action');
      await p.call('moveTo', { to: 'observations' });
      await walkToSave(p);
      await p.call('save');
      assert(p.data().view === 'saved', 'saved');
      const list = await vbe.api('/api/v1/worklogs');
      const rec = await vbe.api('/api/v1/worklogs/' + list.items[0].id);
      const obs = rec.structured.observations;
      assert(obs.indexOf('[사진 1] 보이는 상태: 상자 열림') >= 0 && obs.indexOf('케어센스 센서 2개 부족') >= 0, 'obs: ' + obs.join(' | '));
      assert(rec.structured.visual_observation_candidates.length === 0, 'unmoved candidates not kept');
    });
  } finally {
    await vbe.stop();
  }
}
