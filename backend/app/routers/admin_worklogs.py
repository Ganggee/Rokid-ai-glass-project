"""PC admin page for field work logs (Task 4). Like the other admin pages, the HTML contains NO data: every request
is made by the page with the bearer token the operator types in (sessionStorage only). Photos are fetched with the
token and shown as blob: URLs, so no unauthenticated image URL exists. Do not expose this server publicly."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(tags=["admin"])

WORKLOG_HTML = r"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>Field work log admin</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<style>
 body{font-family:system-ui,sans-serif;margin:16px;background:#0b0f0c;color:#d7f5dc}
 h1{font-size:18px;margin:0 0 8px} h2{font-size:15px;margin:16px 0 6px}
 input,select,button,textarea{background:#101a12;color:#d7f5dc;border:1px solid #3c6b45;border-radius:4px;padding:4px 6px}
 textarea{width:100%;min-height:60px} button{cursor:pointer} .row{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:4px 0}
 table{border-collapse:collapse;font-size:13px;width:100%} td,th{border:1px solid #2c4a31;padding:3px 6px;text-align:left;vertical-align:top}
 tr.sel{background:#16301b} .warn{color:#ffd27a} .demo{background:#ffd27a;color:#000;padding:0 4px;border-radius:3px;font-size:11px}
 .cols{display:flex;gap:16px;flex-wrap:wrap} .cols>div{flex:1;min-width:340px} img{max-width:220px;border:1px solid #3c6b45;margin:4px}
 pre{white-space:pre-wrap;font-size:11px;max-height:220px;overflow:auto;background:#101a12;padding:6px} label{font-size:12px}
</style></head><body>
<h1>현장 업무일지 — PC 관리 <small><a href="/admin/meals" style="color:#9fd">meals</a></small></h1>
<p class="warn">DEMO/비식별 자료만 입력하세요. 환자·병원·거래처 실명, 얼굴이 보이는 사진은 올리지 마세요. 이 서버를 인터넷에 공개하지 마세요.</p>
<div class="row">Token <input id="token" type="password" size="28"> <button onclick="saveToken()">Use</button>
 <button onclick="loadList()">새로고침</button></div>
<div class="row">기간 <input id="from" type="date"> ~ <input id="to" type="date"> 제품 <input id="product" size="10">
 유형 <input id="wtype" size="12"> 검색 <input id="q" size="12"> 상태 <select id="status"><option>confirmed</option><option>draft</option><option>deleted</option></select>
 <button onclick="loadList()">검색</button>
 내보내기 <button onclick="dl('csv')">CSV</button><button onclick="dl('xlsx')">Excel</button><button onclick="dl('zip')">ZIP(사진)</button><button onclick="dl('pdf')">PDF</button>
 <button onclick="purge(true)">보관정책 미리보기</button><button onclick="purge(false)">보관정책 적용</button></div>
<div class="cols">
 <div><h2>목록</h2><table id="list"><thead><tr><th>작업일</th><th>유형</th><th>상태</th><th>제품</th><th>사진</th><th>v</th></tr></thead><tbody></tbody></table></div>
 <div><h2>상세 / 수정</h2><div id="detail">목록에서 선택하세요.</div></div>
</div>
<h2>PC에서 새 기록 (안경 입력 대체)</h2>
<div class="row"><label>장소(가상) <input id="nloc" size="16"></label><label>담당(가명) <input id="nwho" size="10"></label>
 <label>제품 <input id="nprod" size="14"></label><label>작업일 <input id="ndate" type="date"></label>
 <label>사진(최대 3) <input id="nphotos" type="file" accept="image/jpeg,image/png,image/webp" multiple></label></div>
<textarea id="ntext" maxlength="2000" placeholder="설명 (예: 데모 키트 확인, 구성품 하나 부족, 내일 준비 필요)"></textarea>
<div class="row"><button onclick="newDraft('rules')">템플릿 정리</button><button onclick="newDraft('llm')">AI 정리(설정된 경우)</button>
 <span id="nstate"></span></div>
<div id="preview"></div>
<pre id="raw"></pre>
<script>
let token = sessionStorage.getItem('poc-token') || ''; document.getElementById('token').value = token;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const H = () => ({Authorization: 'Bearer ' + token});
async function api(path, opt = {}) {
  const r = await fetch(path, {...opt, headers: {...(opt.headers || {}), ...H(), ...(opt.json !== undefined ? {'Content-Type': 'application/json'} : {})},
    body: opt.json !== undefined ? JSON.stringify(opt.json) : opt.body});
  const body = (r.headers.get('content-type') || '').includes('json') ? await r.json() : null;
  if (!r.ok) { alert((body && body.error && (body.error.code + ': ' + body.error.message)) || r.status); throw new Error(r.status); }
  return body;
}
function saveToken(){ token = document.getElementById('token').value.trim(); sessionStorage.setItem('poc-token', token); loadList(); }
function filters(){ const p = new URLSearchParams(); const m = {date_from:'from', date_to:'to', product:'product', work_type:'wtype', q:'q', status:'status'};
  for (const [k, id] of Object.entries(m)) { const v = document.getElementById(id).value.trim(); if (v) p.set(k, v); } return p; }
let current = null;
async function loadList(){
  const d = await api('/api/v1/worklogs?' + filters().toString());
  document.querySelector('#list tbody').innerHTML = d.items.map(x => `<tr data-id="${esc(x.id)}" onclick="openLog('${esc(x.id)}')"><td>${esc(x.work_date)}</td><td>${esc(x.work_type)}</td>
    <td>${esc(x.record_status || x.status)}</td><td>${esc((x.products || []).join(', '))}</td><td>${x.photo_count}</td><td>${x.version}${x.is_demo ? ' <span class="demo">DEMO</span>' : ''}</td></tr>`).join('');
}
const LISTS = [['observations','관찰'],['actions_completed','완료 조치'],['follow_up_actions','후속 조치'],['actions_unclear','완료 여부 확인 필요']];
async function openLog(id){
  const d = await api('/api/v1/worklogs/' + id); current = d;
  document.querySelectorAll('#list tr').forEach(tr => tr.classList.toggle('sel', tr.dataset.id === id));
  const s = d.structured || d.preview || {};
  const revs = (await api('/api/v1/worklogs/' + id + '/revisions')).items;
  let html = `<div class="row"><b>${esc(d.work_date)}</b> ${esc(d.status)} v${d.version} ${d.is_demo ? '<span class="demo">DEMO</span>' : ''} · ${esc(d.transcription_method || '')} · ${esc(d.structure_source || '')}</div>
   <div class="row"><label>음성 원문</label></div><pre>${esc(d.raw_transcript)}</pre>${d.edited_transcript ? '<label>수정본</label><pre>' + esc(d.edited_transcript) + '</pre>' : ''}`;
  if (d.status === 'confirmed') {
    html += `<div class="row"><label>유형 <input id="e_type" value="${esc(s.work_type)}"></label><label>상태 <select id="e_status">${['정상','조치 완료','확인 필요','기록'].map(v => `<option ${v === s.status ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
      <label>장소 <input id="e_loc" value="${esc(s.location)}"></label><label>담당 <input id="e_who" value="${esc(s.assignee)}"></label></div>`
      + LISTS.map(([k, l]) => `<label>${l} (한 줄에 하나)</label><textarea id="e_${k}">${esc((s[k] || []).join('\n'))}</textarea>`).join('')
      + `<label>요약</label><textarea id="e_summary">${esc(s.summary)}</textarea>
      <div class="row"><input id="e_note" placeholder="수정 사유" size="30"><button onclick="saveEdit()">수정 저장(이력 남김)</button>
      <button onclick="del(false)">삭제(보관 후 정리)</button><button onclick="del(true)">즉시 완전 삭제</button></div>`;
  }
  html += '<div id="photos"></div><h2>변경 이력</h2><pre>' + esc(revs.map(r => `v${r.version} ${r.kind} ${r.changed_at}${r.note ? ' — ' + r.note : ''}`).join('\n')) + '</pre>';
  document.getElementById('detail').innerHTML = html;
  const box = document.getElementById('photos');
  for (const p of d.photos) {
    const wrap = document.createElement('div');
    wrap.innerHTML = `<small>${esc(p.captured_at || '-')} (촬영, 기기 시각) / ${esc(p.uploaded_at)} (업로드)</small> `;
    if (p.available) {
      const blob = await (await fetch(p.url, {headers: H()})).blob();
      const img = document.createElement('img'); img.src = URL.createObjectURL(blob); wrap.appendChild(img);
    } else wrap.innerHTML += '<i>보관기간 지나 삭제됨</i>';
    if (d.status === 'confirmed') { const b = document.createElement('button'); b.textContent = '이 사진 제거'; b.onclick = () => rmPhoto(p.photo_id); wrap.appendChild(b); }
    box.appendChild(wrap);
  }
  document.getElementById('raw').textContent = JSON.stringify(s, null, 1);
}
const lines = id => document.getElementById(id).value.split('\n').map(x => x.trim()).filter(Boolean);
async function saveEdit(){
  const changes = {work_type: document.getElementById('e_type').value.trim(), status: document.getElementById('e_status').value,
    location: document.getElementById('e_loc').value.trim() || null, assignee: document.getElementById('e_who').value.trim() || null,
    summary: document.getElementById('e_summary').value};
  for (const [k] of LISTS) changes[k] = lines('e_' + k);
  await api('/api/v1/worklogs/' + current.id, {method: 'PATCH', json: {base_version: current.version, confirmed: true, changes, note: document.getElementById('e_note').value || null}});
  await openLog(current.id); loadList();
}
async function del(hard){
  if (!confirm(hard ? '기록·이력·사진을 지금 완전히 삭제합니다. 계속할까요?' : '목록에서 숨기고 사진을 지웁니다(텍스트는 보관기간 후 정리). 계속할까요?')) return;
  await api('/api/v1/worklogs/' + current.id, {method: 'DELETE', json: {confirmed: true, hard, reason: 'admin'}});
  document.getElementById('detail').innerHTML = '삭제됨'; loadList();
}
async function rmPhoto(pid){
  if (!confirm('이 사진을 기록에서 제거할까요? (이력에 남음)')) return;
  await api('/api/v1/worklogs/' + current.id + '/photos/' + pid, {method: 'DELETE', json: {confirmed: true, reason: 'admin: sensitive'}});
  openLog(current.id);
}
async function dl(fmt){
  const r = await fetch('/api/v1/worklogs/export?format=' + fmt + '&' + filters().toString(), {headers: H()});
  if (!r.ok) { const b = await r.json(); alert(b.error.code + ': ' + b.error.message); return; }
  const a = document.createElement('a'); a.href = URL.createObjectURL(await r.blob()); a.download = 'worklogs.' + fmt; a.click();
}
async function purge(dry){ const r = await api('/api/v1/worklogs/purge?dry_run=' + dry, {method: 'POST'}); alert(JSON.stringify(r)); loadList(); }
let draftId = null, previewData = null;
async function newDraft(mode){
  const text = document.getElementById('ntext').value.trim(); if (!text) { alert('설명을 입력하세요'); return; }
  const files = [...document.getElementById('nphotos').files].slice(0, 3);
  const body = {client_draft_id: 'pc-' + crypto.randomUUID(), location_text: document.getElementById('nloc').value || null,
    assignee_text: document.getElementById('nwho').value || null, products_text: document.getElementById('nprod').value || null};
  if (document.getElementById('ndate').value) body.work_date = document.getElementById('ndate').value;
  const d = await api('/api/v1/worklogs', {method: 'POST', json: body}); draftId = d.id;
  for (const f of files) {
    const fd = new FormData(); fd.append('file', f);
    await api('/api/v1/worklogs/' + draftId + '/photos?source=admin' + (f.lastModified ? '&captured_at=' + encodeURIComponent(new Date(f.lastModified).toISOString()) : ''), {method: 'POST', body: fd});
  }
  await api('/api/v1/worklogs/' + draftId + '/transcribe-text', {method: 'POST', json: {raw_transcript: text, transcription_method: 'typed_admin'}});
  previewData = (await api('/api/v1/worklogs/' + draftId + '/structure', {method: 'POST', json: {mode}})).preview;
  document.getElementById('nstate').textContent = '미리보기 (아직 저장 안 됨) · ' + previewData.structure_source + (previewData.warnings.length ? ' · 경고 ' + previewData.warnings.length : '');
  document.getElementById('preview').innerHTML = LISTS.map(([k, l]) => `<label>${l}</label><textarea id="p_${k}">${esc((previewData[k] || []).join('\n'))}</textarea>`).join('')
    + `<label>요약</label><textarea id="p_summary">${esc(previewData.summary)}</textarea><div class="row">확인 필요: ${esc(previewData.uncertain_fields.join(', '))}
    <button onclick="confirmNew()">확인 후 저장</button><button onclick="cancelNew()">취소(초안 삭제)</button></div>`;
}
async function confirmNew(){
  const s = {...previewData}; for (const [k] of LISTS) s[k] = lines('p_' + k); s.summary = document.getElementById('p_summary').value;
  await api('/api/v1/worklogs/' + draftId + '/confirm', {method: 'POST', json: {idempotency_key: 'pcc-' + draftId, confirmed: true, structured: s}});
  document.getElementById('preview').innerHTML = ''; document.getElementById('nstate').textContent = '저장 완료'; loadList();
}
async function cancelNew(){ await api('/api/v1/worklogs/' + draftId, {method: 'DELETE', json: {confirmed: true}}); document.getElementById('preview').innerHTML = ''; document.getElementById('nstate').textContent = '취소됨'; }
if (token) loadList();
</script></body></html>"""


@router.get("/admin/worklogs", response_class=HTMLResponse, include_in_schema=False)
def worklog_admin_page():
    return HTMLResponse(WORKLOG_HTML, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
