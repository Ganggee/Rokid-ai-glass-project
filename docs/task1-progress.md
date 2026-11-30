# Task 1 — 재고관리 기기 연동 고도화: 진행 기록

브랜치: `feature/task1-inventory-device-integration` (기준: `main` @ 8018690, 2026-11-06).
지시서: Claude Code 실행 프롬프트 1/4 (과업 1). 과업 2·3·4, `pages/meal`, `pages/diary`는 변경하지 않음.

증거 분류: `BACKEND PASS`(pytest) · `AIUI HARNESS PASS`(공식 bench 로더 + 실제 서버, 렌더링 없음) · `SIMULATOR PASS` · `RV101 PASS` · `NOT VERIFIED`.

## 작업 전 기준선 (2026-11-28)
- `python3 -m pytest -q` → 213 passed
- `node aiui-agent/tests/run-aiui-checks.mjs --aiui-repo /tmp/aiui-src/jsar --with-server` → 24/24
- 문제: Home/재고 화면은 `API_BASE_URL`·`API_TOKEN`이 들어 있으면 실제 연결과 무관하게 `SERVER <host>`로 표시. 오프라인에서도 확인 화면까지 진행됨. 차감 후 Excel 반영 여부를 안경에서 알 수 없음.

## 작업 후 (2026-11-28, 03efe15 이후)
- `python3 -m pytest backend/tests -q` → 251 passed (+38)
- `node aiui-agent/tests/run-aiui-checks.mjs --aiui-repo /tmp/aiui-src/jsar --with-server` → 42/42 (+18 TASK1)
- `pages/meal`, `pages/diary` 변경 없음 (`git diff origin/main -- aiui-agent/pages/meal aiui-agent/pages/diary` 비어 있음)

## 상태표
| 항목 | 상태 | 커밋 | 증거 |
|---|---|---|---|
| P0-A 연결 상태 판정 (LOCAL/MISCONFIGURED/OFFLINE/AUTH_FAILED/SERVER_ERROR/CONNECTED) | 완료 | 11d7b9b | BACKEND PASS (`test_task1_connection.py`), AIUI HARNESS PASS (TASK1 home ×2) |
| P0-A 오프라인 차감 차단·완료/실패/미확정 표시·재확인 시 자동 복구 | 완료 | 11d7b9b | AIUI HARNESS PASS (TASK1 offline, uncertain) + 변이 검사 |
| P0-A E2E 20→19→재진입 19→서버 재기동 19→Excel 19→Excel +5→안경 24, 이력 use 1·adjust 1 | 완료 | 11d7b9b | AIUI HARNESS PASS (TASK1 E2E) |
| P0-A 연타·재전송·끊김 중복 차감 0 | 완료 | 11d7b9b | AIUI HARNESS PASS (double confirm, lost response, never reached) |
| P0-A 네트워크 이벤트(`onNetworkStatus`) — offline 즉시 표시, online 시 실제 재확인 | 완료 | d4f36cc | AIUI HARNESS PASS |
| P0-B 기기 점검 화면(`pages/diag`) + 증거 로그 API(`device-reports`, `diagnostics/photo`), schema v3 additive | 완료 | 96b03c0 | BACKEND PASS (v2→v3 마이그레이션 포함), AIUI HARNESS PASS |
| P0-B 실기기 체크리스트 `docs/task1-device-checklist.md`, 보안 `docs/task1-security.md` | 완료 | 1983ccd | 문서 |
| P1-A 코드 규칙: 정확 일치 → DEMO `RDP1` 라벨(LOT·일련번호·유효기간, LOT 불일치 표시) → GS1 감지만 | 완료 | 505b0bc | BACKEND PASS `test_task1_recognition.py` |
| P1-A OCR 언어: 설치 언어 확인, 없는 언어는 eng 대체 + 근거 기록, 한국어 라벨 OCR | 완료 | 505b0bc | BACKEND PASS (kor 팩 설치 환경에서 '하이카디 패치' → HICARDI-PATCH 후보) |
| P1-A Vision 3단계(선택): none/mock/anthropic, 카탈로그 내 ID만·최대 3개·확신도·근거, 실패 시 수동 목록 | 완료(anthropic은 NOT VERIFIED) | 505b0bc | BACKEND PASS, AIUI HARNESS PASS (mock) |
| P1-A 사용자 선택 기록 `recognition-feedback` (selected/rejected/manual_fallback) | 완료 | 505b0bc | BACKEND PASS, AIUI HARNESS PASS |
| P1-A 기기 AI(LanguageModel) 이미지 입력 점검 버튼 | 완료(실기기 NOT VERIFIED) | 505b0bc | AIUI HARNESS PASS (mock) |
| P1-B 비보존 내용(서식·추가 시트/열·수식·메모·병합 등) 감지 → 교체 직전 백업(최근 20개) → 알림·확인, 미리보기에서 사전 경고 | 완료 | 8ba700f | BACKEND PASS `test_task1_excel_reliability.py` (로컬 디스크) |
| P1-B 관리 화면 표시: 잠금·내보내기 지연(초)·충돌·양쪽 병합·오류 행·수식 오류·충돌 사본·미보존 | 완료 | 8ba700f | BACKEND PASS |
| P1-B OneDrive/Google Drive 실측 계획 `docs/task1-excel-drive-test-plan.md` | 문서 완료, 실측 NOT VERIFIED | 8ba700f | 문서 |
| P1-C 실사 모드: 세기(±1/±10/음성 숫자) → 차이 → 확인 → `adjust`(stock_count) 1건, 연타·재전송 1회, 실사 중 사용이 있으면 409 후 새 차이 재확인 | 완료 | 03efe15 | BACKEND PASS `test_task1_ops.py` (+변이 검사), AIUI HARNESS PASS (TASK1 count ×3) |
| P1-C 낮은 재고 기준·유효기간 경고·LOT 조회·상세 화면 상태 줄 | 완료 | 03efe15 | BACKEND PASS, AIUI HARNESS PASS (TASK1 detail) |
| P1-C 보고서 `GET /report` (거래·실사·알림·인식 결과·사용자 선택 비율, 정확도 아님) | 완료 | 03efe15 | BACKEND PASS |
| P1-C 다중 LOT 평가 `docs/task1-lot-evaluation.md` — **다중 LOT 미지원**, 설계안만 | 문서 | 03efe15 | 문서 |

## 알려진 제약 (숨기지 않음)
- Excel 내보내기는 서식·추가 시트·추가 열·수식·메모·병합을 유지하지 않음 → 교체 직전 백업 + 관리 화면 알림 (`docs/task1-excel-drive-test-plan.md` 1절).
- 낮은 재고 기준은 서버 전용 설정(Excel 열 아님). 제품당 LOT 1개 구조 (`docs/task1-lot-evaluation.md`).
- 실사 미확정 상태는 페이지 메모리에만 보관(사용 차감용 저널과 분리, 잘못 재전송하면 차감되는 위험 방지). 페이지를 나가면 이력 화면에서 확인.
- 실사·낮은 재고 표시는 SERVER 모드만. LOCAL DEMO에서는 "서버 연결 필요" 안내.
- 음성 숫자 인식: 숫자(18) 우선, 한국어 0–99 보조. 단독 "네"는 숫자로 보지 않음. 실기기 음성 인식 결과 형식은 NOT VERIFIED.

## 실기기 검증 필요 (NOT VERIFIED)
`docs/task1-device-checklist.md`의 C1–C5, U1–U9, D1–D7, Q1–Q3 전부. 이 세션에서는 Simulator·RV101을 조작할 수 없었음.
`docs/task1-excel-drive-test-plan.md`의 D1–D10(OneDrive·Google Drive 동기화 폴더). 자동 테스트는 로컬 디스크에서만 실행됨.

## 다음 세션에서 이어가기
```bash
git fetch origin && git checkout feature/task1-inventory-device-integration
python3 -m pytest -q
node aiui-agent/tests/run-aiui-checks.mjs --aiui-repo ../AIUI --with-server --python python
```
상태표에서 "진행 예정"인 첫 항목부터 이어서 진행.
