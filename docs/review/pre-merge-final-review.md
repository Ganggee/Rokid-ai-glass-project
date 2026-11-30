# 병합 전 최종 재점검 (pre-merge final review)

- 점검 대상: 스택 PR #2 → #3 → #4 → #5 (`feature/task1-inventory-device-integration` → `task2-multimodal-meal-vision` → `task4-field-worklog` → `task3-medical-device-rag`)
- 방식: 결함 재현 테스트 → 원인 → 수정 → 회귀 테스트 → 전체 테스트 → **독립 리뷰(별도 Reviewer Agent, 6회)** → 재수정 → 판정
- `main`에는 병합하지 않았습니다. 강제 푸시·rebase 없음(부모 브랜치를 자식에 `git merge`로 전파).
- 테스트 수준 표기: UNIT / API E2E / AIUI SIM(하네스) / RV101 DEVICE / NOT VERIFIED

## A. 결함 표

"확정"은 재현 테스트로 실패를 먼저 확인한 것입니다. 수정 커밋은 해당 과업 브랜치에 있고 위 브랜치로 전파되었습니다.

| ID | 문제 | 판정 | 원인 | 수정 커밋 (브랜치) | 회귀 테스트 |
|---|---|---|---|---|---|
| RAG-01 | LLM이 매뉴얼 지시를 바꿔 말해도(부정 제거, 켜/끄 반전, 숫자·한계 변경, 단계 누락) 통과 | 확정 | 단어 겹침만으로 "근거 있음" 판정 | 735e91d, 1903a85, b476091, 652746d, 10ca806, e6dbbf3 (task3) | `test_guide_safety.py` |
| RAG-01 (리뷰 2–4차) | 이중 부정, "하면 안됩니다", 전/후, 숫자 자리 바꿈, 색, 다른 절 문장 삽입, 반복, `-20°C`→`20°C` 표시, 단계 없는 답, 비슷한 다른 줄 표시 | 확정 | 바꿔 말하기를 규칙으로 잡으려 한 설계 자체의 한계 | **설계 변경**: LLM은 원문 단계 문장과 정확히 같을 때만 "확인"하고, 화면에는 항상 원문 단계·원문 인용만 표시. 원문 단계가 없으면 LLM 미사용 | 동일 |
| RAG-02 | 다른 모델 매뉴얼이 답변에 섞임, 질문 속 다른 모델(X200) 미감지 | 확정 | 제품 ID만으로 검색, 모델 비교 없음 | bef6090, 1903a85, b476091, 652746d (task3) | `test_guide_models.py` |
| RAG-02 (리뷰 3–4차) | E101·CR2032·IP67 등 일반 코드를 모델 불일치로 거절, `Y2000`을 Y200으로 인식 | 확정 | 너무 넓은 모델 판정, 부분 문자열 별칭 일치 | 카탈로그 모델 형태(X100/Y200/M350)만 모델로 보고, 별칭은 단어 단위로 일치 | 동일 |
| RAG-03 | 데모/실제 매뉴얼 구분, PDF 추출 품질 | 개선 | — | bef6090 (task3): `layout_flags`(이미지·표·다단·글자 적음) 경고, `scripts/verify_manual.py` | `test_manual_extraction.py` |
| MEAL-01 | 401/403 인증 실패가 `model_unavailable`로 표시 | 확정 | HTTP 상태 분류 누락 | 2263c98 (task2) | `test_food_vision.py` |
| MEAL-02 | `method=model`인데 플러그인 `masks()`를 호출하지 않음 | 확정 | 연결 코드 없음 | 2263c98 (task2) | `test_meal_review.py` (FakeSam/BrokenSam) |
| MEAL-03 | 같은 영역 두 음식이 합계에 두 번 | 확정 | 겹침 검사 없음 | 2263c98, f56a240, ede50fb, 9bfb587, 6cfac54, 995dec5 (task2) | `test_meal_review.py` |
| MEAL-03 (리뷰 2–5차) | 큰 상자 안 작은 영역 미검출, 다각형 경계상자로 판단해 떨어진 음식 제외, 잘못된 영역·NaN이 HTTP 500, 깊게 중첩된 모델 응답 JSON이 HTTP 500 | 확정 | IoU·경계상자 사용, 영역 형식 검증 없음, RecursionError 미처리 | 그린 모양 기준 겹침(작은 영역 비율), 영역 형식·유한값·범위 검증(422), 깊은 JSON은 invalid_json | 동일 |
| WORKLOG-01 | "사진 첨부"와 "사진 AI 분석" 구분 없음 | 확정 | 사진 분석 경로 자체가 없음 | e0a2655 (task4) | `test_worklogs.py` 9건 + AIUI 2건 |
| WORKLOG-02 | "안 했음"·"미완료"가 완료로, "필요 없음"이 후속 조치로 저장 | 확정 | 완료 단어가 어디 있든 완료로 판정 | e0a2655, cf58f61, 04dd769, 4fee969, 5b59115, 6c59c13 (task4) | `test_worklogs.py` |
| WORKLOG-02 (리뷰 2–6차) | 실패·보류·시도·전언·질문·부분·다른 동사(안내함·검토함·시작함) 57개 표현이 완료로 저장, 4차 수정의 `됨` 어미 때문에 "센서 미연결됨"이 완료로(회귀) | 확정 | 금지어 목록 방식의 한계, 상태 표현과 완료 혼동 | **설계 변경**: 완료 어미가 조치 단어 바로 뒤에 붙고 보류·부분·조건·의도·질문·잘못/미-/덜/반쯤 표현이 없을 때만 "완료", 나머지는 관찰 또는 "완료 여부 불명확"(확인 필요). 5차 후 **기본값을 '완료는 사람만 표시'(`WORKLOG_RULES_MARK_DONE=false`)로 변경** — 규칙·AI는 완료를 단정하지 않고 말한 그대로 "완료 여부 확인 필요"에 둠 | 동일 |
| INV-01/02 | 재고 일관성·E2E 재검토 | 결함 없음 | — | — | 기존 soak(원장 합계 = 재고, Excel = DB) 유지 |
| INV (리뷰 1차) | 재고 Excel 내보내기 수식 주입(`=HYPERLINK`) | 확정 | 문자열 셀을 수식으로 저장 | 40c61c6 (task1): 문자열 셀은 텍스트(inlineStr)로 | `test_excel_sync.py` |
| MIG-01 | 가장 초기 v1 DB(768faa0)에서 식사 사진 업로드 HTTP 500 | 확정 | `meal_images.detected_regions` 이전 누락 | 1eb8b96 (task1) | `test_task1_connection.py` |
| MIG-02 (리뷰 1차) | 첫 v2 DB(7037086)에서 Excel 내보내기 실패 | 확정 | 버전 변경 없이 `excel_exports` 구조 변경 | 40c61c6 (task1): 테이블 재구성, 기존 기준점 보존, 옛 테이블 보관 | `test_task1_connection.py` |
| TEST-01 | CI 339 passed + 3 skipped (문서 342) | 원인 식별 | 얕은 checkout, tesseract kor·pdf2image 미설치 | 327a599, 50180b7 | CI `-rs`, 이제 skip 0 |
| TEST-02 | 순차 스키마 이전 | 추가 | — | ce66d5d, 5638184 (task3) | `test_schema_migrations.py` 22건 |
| TEST-03 | 보안 점검 | 점검 | — | — | 아래 C |
| 하네스 | TASK1 상세 화면 고정 50 ms 대기로 CI 1회 실패 | 확정(불안정) | 두 번째 요청을 기다리지 않음 | 959f554 (task1) | 하네스 |

### 독립 리뷰 이력 (별도 Reviewer Agent, 작성자와 다른 에이전트가 직접 실행해 재현한 것만 보고)

| 차수 | 대상 커밋 | 찾은 것 (재현됨) | 조치 |
|---|---|---|---|
| 1 | ce66d5d | High 2: RAG-01 바꿔 말하기 11종 통과, WORKLOG-02 12개 표현 완료 저장 · Medium 4: 재고 Excel 수식 주입, 첫 v2 DB 이전 실패, 포함 영역 이중 합산, (Low) 다른 모델 질문 | 모두 수정 |
| 2 | 5638184 | High 3: `-20°C` 부호 소실, 다른 절 문장 삽입·반복, WORKLOG-02 11개 · Medium: 일반 코드 모델 오인, 다각형 경계상자 오판 | 모두 수정 |
| 3 | 68702cc | High 3: 단계 없는 답의 검사 생략, WORKLOG-02 34개, 잘못된 영역 HTTP 500 · Medium: 비슷한 다른 줄 표시, 원문자 단계 소실, `Y2000` 오인 | 모두 수정 |
| 4 | a3270ca | RAG-01·RAG-02·MEAL 유지 확인(LLM/none 비교 40회 차이 0) · High 1(회귀): `미연결됨` 완료 · Medium: 원문자 변환이 본문 손상, `chunk_ids` 정수·깊은 JSON HTTP 500 | 모두 수정 |
| 5 | 10ca806 | 유지: 가이드 LLM 잘못된 응답 28종, 깊은 JSON · High: 업무일지 30/32 표현이 여전히 완료(이전 커밋과 동일), 식사 Vision 400자리 정수 HTTP 500 · Medium: `이미` 오분류, 원문자 본문 손상 | **설계 변경**: 완료는 사람만 표시(기본). 나머지 수정 |
| 6 | e6dbbf3 | **High 없음.** 유지: 기본값에서 4개 모드 × 40개 문장 모두 자동 완료 0건, 사람 표시 후 저장·목록·CSV/XLSX 정상, 설정값 15종에도 시작 정상, 원문자 32줄, 식사 상자 값 38종 HTTP 500 없음 · Medium: 관리자 새 일지 확정 시 상태가 이전 값 유지, AI 요약이 "모두 완료함", 0 크기 상자가 확정에서 422 · Low: `on` 미인식 | 모두 수정(9fd5479, 60d8d9e). Medium 수정이라 7차 리뷰는 하지 않음 |

## B. 과업별 검증

### RAG (Task 3)
- 기본값(`GUIDE_LLM_PROVIDER=none`)은 원문 추출 답변이며 LLM 없이 동작. 실제 LLM 공급자는 **NOT VERIFIED**.
- LLM을 켜도 화면의 단계·인용은 항상 원문 추출 답변과 같습니다. LLM은 "이 원문 단계가 질문의 답이 맞다"를 확인하는 역할만 하며, 문장을 바꾸거나 빼거나 순서를 바꾸면 LLM 답 전체를 버립니다. 즉 **현재 LLM은 표현을 다듬지 못합니다**(안전을 위해 의도한 제한).
- 다른 모델: 등록 시 `UNKNOWN_PRODUCT`/`MODEL_MISMATCH` 거절, 검색은 카탈로그 모델 문서만, 질문에 다른 카탈로그형 모델 코드나 다른 제품명이 있으면 `model_mismatch`.
- 실제 매뉴얼(케어센스 에어, 하이카디, 닥터눈): **NOT VERIFIED — INPUT REQUIRED**. `docs/task3-manual-input-template.csv`로 승인된 실제 매뉴얼과 기대 문장(페이지별)을 받아 `scripts/verify_manual.py`로 PASS / FAIL_PAGE_SHIFT / FAIL_NOT_EXTRACTED를 확인해야 합니다. 저장소에는 실제 매뉴얼을 넣지 않습니다.

### MEAL (Task 2)
- 상태 분리: `auth_failed` / `model_unavailable` / `invalid_json` / `timeout` 등, mock 결과는 `is_demo`·`demo_suggested_confirmed`로 실제와 구분.
- SAM2 등 플러그인: 설치·연결되면 실제 `masks()` 사용(`model_plugin.used=true`), 없거나 실패하면 OpenCV로 돌아가고 `fallback_reason` 표시. 실제 SAM2 가중치로는 **NOT VERIFIED**.
- 인식 상태(`recognition_status`)와 섭취 계산 상태(`intake_status`) 분리. 처음 제공량이 없으면 g·kcal은 `null` + 이유(지어내지 않음). 액체는 `liquid_food` 표시.
- 겹친 영역은 각각 보여 주되 합계에서 제외하고 `totals_complete=false`.

### WORKLOG (Task 4)
- 사진 첨부 ≠ 사진 AI 분석. 기본은 첨부만(HUD: "사진 1 장 첨부 (AI 분석 안 함)"). 사진 AI는 사람이 요청할 때만, 결과는 후보 목록에만, 사람이 "관찰"로 옮긴 것만 저장, 완료·후속으로는 못 옮김.
- **기본: 완료는 사람만 표시.** "센서 3개 교체했음"도 초안에서는 "완료 여부 확인 필요"에 말한 그대로 들어가고, 착용자가 HUD에서 항목 → "완료로"를 한 번 눌러야 "완료 조치"로 저장됩니다. 독립 리뷰 5회 동안 한국어 규칙이 매번 일부 미완료·잘못된 결과 표현을 완료로 분류했기 때문입니다. `WORKLOG_RULES_MARK_DONE=true`로 이전 자동 표시를 켤 수 있으나 위험이 남습니다(**INPUT REQUIRED**: 어느 쪽으로 운영할지).
- 확정 시 상태·요약·"조치 완료 여부" 표시는 저장되는 목록에서 다시 계산(관리자 화면·AI 요약이 목록과 다른 말을 할 수 없음).
- 중복·재시도·취소·이력·보관·내보내기·수식 주입·EXIF 제거: 기존 테스트 유지, 모두 통과.

### INV (Task 1)
- 재고 변경은 서버에서 `confirmed: true` + `BEGIN IMMEDIATE` + 키당 1회, 음수 불가 — 기존 동시성·soak 테스트 통과. Vision은 카탈로그 후보만 제시하고 재고를 바꾸지 않음(테스트).
- LOT: "제품 1행 = LOT 1개·유효기간 1개" 한계를 `docs/task1-lot-evaluation.md`에 명시. 다중 LOT 미지원.

## C. 자동 검증 결과 (최신 커밋, 샌드박스 = GitHub CI 동일)

| 브랜치 (PR) | 커밋 | pytest | skipped | AIUI 하네스 |
|---|---|---|---|---|
| task1 (#2) | 959f554 | **254 passed** | 0 | **42/42** |
| task2 (#3) | 60d8d9e | **319 passed** | 0 | **50/50** |
| task4 (#4) | 9ae74e7 | **464 passed** | 0 | **60/60** |
| task3 (#5) | 711563b | **588 passed** | 0 | **65/65** |

- `ruff check backend scripts aiui-agent/tests` 통과.
- CI 경고 1건: starlette `TestClient`의 httpx 사용 지원 종료 예고(외부 라이브러리, 동작 영향 없음).
- 스키마 이전: `models.py`를 바꾼 **모든 과거 커밋 15개**의 DB를 만들어 현재 `init_db`(2회)로 이전 → 현재 테이블·열과 비교, 데이터 보존, 재고 사용·Excel 내보내기·식사·업무일지·가이드 API 동작 확인. 새 DB 시작도 확인.
- 보안(TEST-03):
  - 인증: OpenAPI의 경로 74개를 토큰 없이 호출 → `/health`만 200(설계상 공개), 나머지 401. `/docs`, `/openapi.json`은 공개(스키마만, 데이터 없음).
  - 경로 조작: 업로드·사진·매뉴얼 파일명은 DB 조회 또는 `Path(name).name` 후 사용(리뷰에서 우회 없음).
  - 비밀값·실데이터: 추적 파일과 전체 이력에서 토큰 패턴·`.env`·SQLite·실제 사진·실제 매뉴얼 없음. `config.js`는 빈 값. `sample-data/inventory_demo.xlsx`는 DEMO 값만.
  - 내보내기: 업무일지 CSV/XLSX와 재고 XLSX 모두 수식이 평가되지 않음.

## D. 남은 문제

### Critical
- 없음.

### High
- 없음. 독립 리뷰 1–5차에서 나온 High는 모두 수정하고 다음 차수에서 다시 확인했고, 6차 리뷰에서는 High가 나오지 않았습니다.

### Medium
- AIX 토큰: `configure_agent.py`로 넣은 토큰이 AIX 패키지에 평문 포함(`docs/task1-security.md`). PoC 전용 토큰 사용·시험 후 교체 필요. 권한 분리·짧은 수명 토큰은 미구현.
- RAG LLM 모드는 표현을 다듬지 못함(원문 확인만). 다듬기가 필요하면 사람이 승인한 문장 사전 같은 별도 설계가 필요.
- 업무일지: 기본값에서는 모든 완료를 사람이 한 번씩 눌러 표시해야 함(조작 증가). 자동 표시(`true`)를 켜면 규칙에 없는 한국어 표현이 잘못 분류될 위험이 다시 생김.

### Low
- `/docs`, `/openapi.json` 공개(운영 배포 시 끄는 것을 권장).
- "X 100"(띄어 쓴 코드)은 모델 코드로 볼 수 있어 다른 제품 질문에서 불일치로 거절될 수 있음.
- 하네스의 다른 고정 대기(`tick`)는 이번에 실패하지 않았지만 같은 위험이 있을 수 있음.
- CI의 starlette/httpx 지원 종료 경고.

### NOT VERIFIED
- RV101 실기기: 카메라, 한국어 STT, HUD 표시, TTS, 네트워크 끊김 — `docs/task*-device-*.md` 체크리스트.
- 실제 외부 AI 공급자(가이드 LLM, 식사 Vision, 업무일지 사진 AI, 업무일지 LLM 정리) 호출.
- 실제 SAM2 등 분할 모델 플러그인, 실제 Excel/LibreOffice에서 파일 열기(파일 내용은 테스트로 확인).

### INPUT REQUIRED
- 승인된 실제 매뉴얼(PDF)과 페이지별 기대 문장 → `scripts/verify_manual.py`.
- 다중 LOT 필요 여부(`docs/task1-lot-evaluation.md` 2절 질문 3개).
- 외부 AI 공급자 사용 승인과 키(서버 `.env`에만).
- 업무일지 완료 자동 표시 여부(`WORKLOG_RULES_MARK_DONE`, 기본 false).

## E. 최종 판정

**MERGE READY (PoC 기준, 사용자 승인 대기)**

근거:
- 지시서의 확정 결함(RAG-01/02, MEAL-01/02/03, WORKLOG-01/02, TEST-01)과 점검 중 새로 찾은 결함(MIG-01/02, 재고 Excel 수식 주입, 하네스 불안정)을 모두 재현 테스트로 확인한 뒤 수정했고, 4개 브랜치 전체 테스트와 AIUI 하네스가 샌드박스와 GitHub CI 모두에서 통과합니다(skip 0).
- 독립 리뷰 6회. 1–5차의 High는 모두 수정 후 다음 차수에서 다시 확인했고, 6차에는 High가 없었습니다. Critical은 처음부터 없었습니다.
- 안전 쪽으로 설계를 바꾼 두 가지는 사용자 확인이 필요합니다(아래). 바꾼 이유는 규칙을 고칠 때마다 리뷰에서 새 우회가 재현되었기 때문입니다.
  1. 가이드 LLM은 원문 단계를 "확인"만 하고 화면에는 항상 원문을 보여 줍니다(표현 다듬기 없음).
  2. 업무일지 "완료"는 기본적으로 사람만 표시합니다(`WORKLOG_RULES_MARK_DONE=false`).

MERGE READY의 범위: 서버·AIUI 페이지 로직의 PoC 기능과 안전 규칙. **RV101 실기기와 실제 외부 AI, 실제 매뉴얼은 NOT VERIFIED**이며 병합 판정에 포함하지 않았습니다(D 참고).

병합하지 않았습니다. 사용자 승인 후 #2 → #3 → #4 → #5 순서로 진행합니다.

## F. GitHub 상태

| PR | 브랜치 → 기준 | 머리 커밋 | 상태 | 최신 CI (push·pull_request 모두) |
|---|---|---|---|---|
| #2 | task1 → `main` | 959f554 | open, 병합 안 함 | 성공: backend 254 passed, aiui-agent 42/42 |
| #3 | task2 → task1 | 60d8d9e | open | 성공: 319 passed, 50/50 |
| #4 | task4 → task2 | 9ae74e7 | open | 성공: 464 passed, 60/60 |
| #5 | task3 → task4 | 711563b (이 문서 이전) | open | 성공: 588 passed, 65/65 |

- 모든 푸시는 일반 푸시(fast-forward). 강제 푸시·rebase·이력 재작성 없음. `main` 변경 없음.

병합 순서(사용자 승인 후): #2 → #3 → #4 → #5. 각 단계 후 다음 PR의 기준이 자동으로 바뀌는지 확인하고 CI를 다시 확인합니다.
