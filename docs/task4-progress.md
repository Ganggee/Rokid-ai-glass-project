# Task 4 — 현장 음성·사진 업무일지: 진행 기록

브랜치 `feature/task4-field-worklog` — Task 2 브랜치(976e434) 위에 쌓음. Task 3은 저장소에 **없음**(브랜치·코드 없음) → 홈에는 Task 4 메뉴만 추가하고 Task 3을 만들지 않음.
증거 분류: `BACKEND PASS` · `AIUI HARNESS PASS`(공식 bench 로더 + 실제 서버, 카메라·STT는 mock) · `SIMULATOR PASS` · `RV101 DEVICE PASS` · `NOT VERIFIED`.

## 기준선 (2026-11-28, 작업 시작 시 새로 실행)
- Task 2 브랜치 976e434: pytest 291 passed, AIUI 하네스 50/50

## 상태표
| 단계 | 항목 | 상태 | 커밋 | 증거 |
|---|---|---|---|---|
| P0 | schema v5(worklogs / worklog_photos / worklog_revisions, additive), 설정 WORKLOG_* | 완료 | 5d179f3 | BACKEND PASS |
| P0 | 초안 생성(client_draft_id 재시도 멱등), 사진 1–3장(EXIF/GPS 제거, 중복 SHA, 크기·형식 검사, 식단과 분리된 폴더), 전사 원문/수정본 분리 | 완료 | 5d179f3 | BACKEND PASS `test_worklogs.py` |
| P0 | 규칙 구조화(관찰 / 완료 / 후속 / 완료 여부 불명 / 맥락, 불확실 필드, 숫자 정규화) — AI 없이 동작 | 완료 | 5d179f3 | BACKEND PASS |
| P0 | 미리보기 ≠ 확정, confirm 멱등(연타·재전송 1건), 취소 시 0건, 수정 이력·버전 충돌, 소프트/하드 삭제, 보관 정책(초안 만료·사진 14일·삭제 7일) | 완료 | 5d179f3 | BACKEND PASS |
| P1 | CSV(UTF-8 BOM, 수식 주입 차단) / XLSX / ZIP(사진 포함 선택) / PDF(reportlab 있을 때) | 완료 | 5d179f3 | BACKEND PASS |
| P2 | 선택 AI 정리(mock / anthropic / openai_compatible / 기기 LanguageModel 응답): 엄격 스키마 + 근거 검사(말하지 않은 숫자·항목 제거, '필요'는 완료로 못 씀) + 규칙 폴백 | 완료(실제 공급자 NOT VERIFIED) | 5d179f3 | BACKEND PASS |
| P1 | AIUI 업무일지 화면 + 홈 메뉴 + 클라이언트 | 진행 예정 | | |
| P2 | PC 관리자 화면 /admin/worklogs, 음성 읽어주기, 복구 UX | 진행 예정 | | |

## 다음 세션에서 이어가기
```bash
git fetch origin && git checkout feature/task4-field-worklog
python3 -m pytest backend/tests -q
node aiui-agent/tests/run-aiui-checks.mjs --aiui-repo ../AIUI --with-server --python python
```
