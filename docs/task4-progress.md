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
| P1 | AIUI 업무일지 화면(사진·음성·텍스트·단계별 확인·항목 이동·저장·목록·상세) + 홈 메뉴 + 기기 저널(응답 유실·오프라인 복구) | 완료 | 2796fe8 | AIUI HARNESS PASS (TASK4 ×8, 변이 검사) · 화면·STT·카메라 RV101 **NOT VERIFIED** |
| P2 | PC 관리자 화면 /admin/worklogs(검색·수정 이력·삭제·사진 제거·PC 입력·내보내기·보관 정책), 요약 읽어주기(speakText), purge 스크립트 | 완료 | ece5e8f | BACKEND PASS(HTML에 데이터 없음, API 인증, 로그에 본문 없음) · 관리자 화면 브라우저 조작 **NOT VERIFIED**(JS 문법 검사만) |
| P3 | 사진 기반 제품 후보, 다른 과업과 자동 연결 | 미착수 (선택 범위) | | |

## 작업 후 (새로 실행한 결과)
- `python3 -m pytest backend/tests -q` → **319 passed** (+28 Task 4)
- `node aiui-agent/tests/run-aiui-checks.mjs --aiui-repo /tmp/aiui-src/jsar --with-server` → **58/58** (+8 TASK4; 공식 validator가 새 페이지 포함 통과)
- 기존 재고·식사 분석·식사 일지·기기 점검 페이지와 서비스 파일 변경 없음 (`git diff 976e434 -- aiui-agent/pages/{inventory,meal,diary,diag}` 비어 있음)

## 병합 전 최종 재점검 (pre-merge review)
| ID | 문제 (재현 테스트로 확인) | 수정 | 테스트 |
|---|---|---|---|
| WORKLOG-02 | "센서 교체 안 했음", "점검 미완료", "완료 안 됨"이 **완료**로, "교체 필요 없음"이 **후속 조치**로 저장됨 | `NOT_DONE`/`NO_NEED` 절 판정(관찰로 원문 그대로, 상태 "확인 필요"), "했으나/했지만" 대조절 분리. HUD `statusOf`도 같은 규칙 | `test_not_done_is_never_recorded_as_done` (10건) |
| WORKLOG-01 | 사진 "첨부"와 "AI 분석"이 화면에서 구분되지 않음, 후보 경로 없음 | 선택형 `worklog_vision`(none/mock/food_vision), 명시 요청 시만, 후보는 별도 목록·관찰로만 이동·미이동 후보는 저장 시 버림, 원인/완료 표현 필터, 민감 사진 제외, 불일치 경고 | 음성만 / 사진만 / 음성+사진 / 불일치 / 미지원 / 실패 / 사용자 수정 후 저장 / 민감 사진 / 모델 privacy 신호 + AIUI 2건 |

- `python3 -m pytest backend/tests -q` → **340 passed** (이 브랜치)
- AIUI harness → **60/60**

독립 리뷰(5회) 후 추가 변경: 완료는 사람만 표시(`WORKLOG_RULES_MARK_DONE=false` 기본), 실패·잘못된 결과·부분·전언·질문 표현 처리. 상세와 최신 수치는 `docs/review/pre-merge-final-review.md`(Task 3 브랜치).

## 미검증 (NOT VERIFIED)
- 사진 AI 실제 공급자(`WORKLOG_VISION_PROVIDER=food_vision`) 호출 — mock만 시험
- RV101: 카메라 연속 촬영, 한국어 STT 결과, textarea 입력 수단, HUD 한글·줄 넘침·포커스·뒤로 키, TTS 한국어 — `docs/task4-device-checklist.md` W1–W20
- 외부 AI 정리 공급자(anthropic / openai_compatible) 실제 호출, 기기 LanguageModel 정리(`device_llm`)
- 관리자 화면 실제 브라우저 조작, PDF 한글 렌더링 육안 확인(파일 생성만 테스트)

## 실기기 결과
(아직 없음)

## 다음 세션에서 이어가기
```bash
git fetch origin && git checkout feature/task4-field-worklog
python3 -m pytest backend/tests -q
node aiui-agent/tests/run-aiui-checks.mjs --aiui-repo ../AIUI --with-server --python python
```
