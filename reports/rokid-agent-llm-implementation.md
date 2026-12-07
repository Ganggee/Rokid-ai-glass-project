# Rokid RV101 — Gemini Flash 기반 LLM AI Agent 전환 구현 보고서

- 작성: 2026-12-07 · 브랜치 `claude/project-thread-smhgdu` (기준: `main` c4d15b8) · 실행·인수인계: [docs/agent-llm-guide.md](../docs/agent-llm-guide.md)
- 상태 표기: `IMPLEMENTED` / `MOCK TEST PASSED` / `LIVE API VERIFIED` / `SIMULATOR VERIFIED` / `DEVICE VERIFIED` / `NOT VERIFIED` / `BLOCKED` / `DEFERRED`.
  한 상태가 다른 상태를 보장하지 않는다.

## 1. Executive Summary
- 정규식 명령 처리 앱이던 시스템에 **서버 측 LLM 에이전트**를 추가했다. 발화 → 모델의 Function Calling(18개 등록 도구) → 서버의 인자·근거 검증 →
  읽기는 즉시, 변경은 **확인 ID + 사용자 확인 탭** 후 기존 업무 함수 1회 실행. 4개 과업(재고·식사·매뉴얼·업무일지)이 모두 같은 구조에 연결됨. `IMPLEMENTED`
- Gemini Provider는 공식 `google-genai` SDK(3.7.0)로 구현. **실제 Gemini 호출은 하지 못했다: `BLOCKED: GEMINI_API_KEY REQUIRED`.**
  따라서 "실제 모델이 한국어를 얼마나 잘 이해하는가"는 아직 측정되지 않았다 (`NOT VERIFIED`). 키를 넣으면 `scripts/agent_live_check.py`, `scripts/eval_agent.py --mode live`로 바로 측정 가능.
- 검증된 것(Mock): 백엔드 661 passed / 4 skipped (기존 594 유지), AIUI 하네스 73/73, 평가셋 123개 서버 측 검사 121/123,
  일부러 틀린 모델 호출 19/19 차단, **잘못된 DB 변경 0건, 확인 없는 저장 0건, 중복 실행 0건**. `MOCK TEST PASSED`
- RV101 실기기·AIUI Simulator 검증은 하지 못했다 (`NOT VERIFIED`). Windows 로컬 작업 트리와 WSL 배포 서버에도 접근하지 못했다 (아래 2.3).

## 2. 기존 구조 및 변경된 구조 비교
### 2.1 비교
| 항목 | 기존 (main c4d15b8) | 변경 후 |
|---|---|---|
| 자연어 이해 | `inventory_service.parse_command`, `diary_parser`, `worklog_parser` 정규식 | 모델 Function Calling. 정규식은 모델 장애 시 **읽기 전용 재고 조회**에만 사용(표시됨), 변경 요청은 절대 폴백 실행 안 함 |
| LLM 사용 | 기능별 선택 공급자(anthropic/openai_compatible/mock), 배포 설정은 모두 `none`(감사 결과) | 공통 Provider 인터페이스 + Gemini/Mock/Ollama. 기존 4개 기능도 `gemini` 선택 가능 |
| 도구 호출 | 없음 | Tool Registry 18개, JSON-schema 검증, 알 수 없는 도구·SQL 시도 거부 |
| 문맥 | 없음 | SQLite `agent_sessions`(30분): 최근 대화 6턴, 최근 제품, 식사/업무일지 초안, 매뉴얼 단계, 대기 확인 |
| 확인 | 화면별 확인 버튼 + idempotency_key | + `agent_confirmations`: 고정 payload, TTL 180초, 수정 시 이전 확인 무효화, pending→executing→executed 1회 전이, 실행 시 재고 재검증 |
| 오류 안내 | 일부 화면에서 이전 성공 메시지가 새 오류를 가림 | STT / 서버 연결 / 인증 / LLM 종류별 / QR 판독 / 미등록 QR / 업로드 / 재고 부족 / 확인 만료를 코드로 구분 |
| 기록 | 기능별 로그 | `agent_turns`: 요청별 상태·도구·LLM 호출 수·토큰·지연 (발화 원문 미저장) |

### 2.2 요청 흐름
```
RV101 (STT 텍스트 / 촬영 / 탭) ─ AIUI pages/agent ─ POST /api/v1/agent/chat|media|confirm|cancel
  → orchestrator: 세션 잠금 → 요청 ID 재생 확인 → (대기 확인 + "응" = 모델 없이 실행 / "취소" = 모델 없이 취소)
  → Provider.chat(시스템 프롬프트 + 문맥 블록 + 최근 6턴 + 도구) ≤ LLM_MAX_TOOL_ROUNDS
  → 도구 존재·인자 스키마 검증 → 근거 검증(말한 수량·제품·끼니·완료 여부) → 읽기 실행 / 변경은 확인 생성
  → 응답 status: success | clarification_required | confirmation_required | action_required | cancelled | error
```

### 2.3 시작 전 확인 결과 (사실대로)
| 확인 항목 | 결과 |
|---|---|
| GitHub `main` | 확인. c4d15b8 (PR #5 병합). 이 위에 새 브랜치 생성 |
| 감사 보고서 `reports/rokid-agent-full-audit.md` | **저장소에 없음** (`reports/`가 .gitignore). 요청서 2장의 감사 요약으로 대체. 원본은 수정하지 않음 |
| Windows 로컬 `C:\Users\qkrru\...\aiui-agent`, `fix/rv101-controls` | **접근 불가**(클라우드 세션). 브랜치는 원격에 없음. `inventory.ink` 수정이 로컬 미커밋 변경과 충돌할 수 있음 → 병합 전 파일별 비교 필요 |
| WSL 배포 서버 `/home/rokid/rokid-poc` | **접근 불가** → 배포 버전·환경변수 미확인 |
| 기존 테스트 | 594개 기준 유지 (변경 후에도 모두 통과) |
| Node.js / AIUI 하네스 | 이 환경에 Node 22 있음 → 하네스 실행 (감사 시점에는 미실행이었음) |

## 3. 실제 사용한 Gemini 모델 및 SDK
- SDK: `google-genai` 3.7.0 (`from google import genai`). `models.generate_content`, `types.FunctionDeclaration(parameters_json_schema=…)`,
  자동 함수 호출 끔(`AutomaticFunctionCallingConfig(disable=True)`, 실행은 항상 서버), `FunctionCallingConfig(mode=AUTO)`,
  구조화 출력 `response_mime_type=application/json` + `response_json_schema`, `HttpOptions(timeout, retry 2회: 429/5xx)`.
  Gemini 3 계열의 `thought_signature`를 잃지 않도록 모델 응답 Content를 그대로 다음 라운드에 돌려준다.
- 모델: 코드에 고정하지 않음 (`LLM_MODEL`). 2026-12 공식 모델 문서 기준 Flash 계열 중 Function calling·Structured output·이미지 입력을 모두 지원하는
  `gemini-3.8-flash`를 예시로 기록. **실제 호출 검증은 BLOCKED** (키 없음). 2.0 계열은 종료되어 사용하지 않음.
- 오류 매핑: 401/403→`auth_failed`, 404→`model_unavailable`, 429→`rate_limited`, 400→`bad_request`, 5xx→`provider_error`, 시간 초과→`timeout`, 차단→`blocked`.
  `test_agent_providers.py`가 SDK 객체(가짜 클라이언트)로 요청 형식·응답 해석·오류 매핑을 검사 (`MOCK TEST PASSED`, 실제 서버 응답 형식은 `NOT VERIFIED`).

## 4. Provider 교체 구조
```
orchestrator ── LLMProvider (base.py: chat / generate_json / generate_text / capabilities)
                 ├─ GeminiProvider   (gemini.py)  IMPLEMENTED, LIVE BLOCKED
                 ├─ OllamaProvider   (ollama.py)  IMPLEMENTED(골격), NOT VERIFIED, DEFERRED(운영)
                 └─ MockProvider     (mock.py)    테스트 전용, capabilities.live=False → 응답에 항상 is_demo=true
```
- 공급자 고유 형식은 `Message / ToolCall / ToolResult / LLMResponse / Usage`로 정규화되어 업무 코드로 새지 않는다.
- `Capabilities(tool_calling, structured_output, image_input, live)`: 도구 호출 불가 모델 → `LLM_TOOLS_UNSUPPORTED`로 명시 중단.
- `factory.build_agent_provider(settings)` 한 곳에서 선택. 기존 기능(`vision_product`, `food_vision`, `worklog_llm`, `guide_answer`)도 `gemini` 분기를 공유
  (`*_MODEL`/`*_API_KEY`가 비었거나 예시 값 `claude-…`이면 `LLM_MODEL`/`GEMINI_API_KEY` 사용).

## 5. 기존 코드 재사용 범위
| 기존 모듈 | 에이전트에서의 사용 |
|---|---|
| `inventory_service` (search, get, use_stock, BEGIN IMMEDIATE + idempotency) | 조회 도구, 확인 후 `use_stock(source="agent")` |
| `qr_reader`, `product_resolver`, `vision_product` | `/agent/media` inventory_qr / product_photo (후보만, 자동 확정 안 함) |
| `diary_service`, `diary_summary`, `nutrition_lookup` | 식사일지 초안 계산·저장, 기록 조회 문장 |
| `meal_comparison`, `food_vision` | 식전/식후 사진 세션, 음식 이름 후보, 2D 면적 추정 |
| `guide_search`, `guide_answer` (BM25, 근거·페이지·경고 보존, 의료 질문 거부) | 매뉴얼 답변 = 등록 문서 원문 단계 + 출처 |
| `worklog_service`, `worklog_parser`, `worklog_llm` | 초안·사진·구조화(검증 포함)·확정. 에이전트용 `agent_llm` 모드 추가 |
| `inventory_service.parse_command` | 모델 장애 시 읽기 전용 조회 폴백만 |
기존 API·화면·DB 테이블은 바꾸지 않았다 (새 테이블 3개 추가, 스키마 v7→v8).

## 6. 신규 개발 및 수정 파일
신규 (backend): `app/agent/{__init__,orchestrator,session,confirmations,grounding,media,prompts}.py`, `app/agent/llm/{base,gemini,mock,ollama,factory,feature_calls}.py`,
`app/agent/tools/{registry,inventory,meal,guide,worklog,common,__init__}.py`, `app/routers/agent.py`, `tests/test_agent.py`(51), `tests/test_agent_providers.py`(15).
신규 (기타): `aiui-agent/pages/agent/agent.ink`, `aiui-agent/lib/agent-client.js`, `aiui-agent/tests/agent-scenarios.mjs`,
`scripts/eval_agent.py`, `scripts/agent_live_check.py`, `sample-data/agent_eval/scenarios.json`(123), `sample-data/agent_demo_products.csv`(NW400 DEMO), `docs/agent-llm-guide.md`, 이 보고서.
수정: `backend/app/{config,models,main}.py`, `services/{food_vision,guide_answer,vision_product,worklog_llm,worklog_service}.py`(gemini 분기·agent_llm 모드),
`aiui-agent/{app.json, AGENTS.md, lib/config.js, lib/i18n.js, pages/index/index.ink, pages/inventory/inventory.ink, tests/run-aiui-checks.mjs}`,
`tests/test_schema_migrations.py`(v7 항목 추가 + Windows 인코딩), `tests/test_task1_connection.py`(인코딩), `scripts/seed_demo_data.py`(`--with-agent-demo`),
`.env.example`, `backend/requirements.txt`(google-genai), `docs/api.md`, `README.md`, `.gitignore`(`reports/` → 이 보고서만 예외).
기존 테스트 수정 사유: 마이그레이션 표에 새 버전 행 추가(검증 기준 동일), `subprocess` 출력 인코딩을 UTF-8로 고정(Windows cp949 실패 방지). 삭제·완화한 테스트 없음.

## 7. 과업별 구현 내용
| 과업 | 도구 | 서버 검증 | 상태 |
|---|---|---|---|
| 1 재고 | search_product, get_stock, get_alerts, scan_qr, identify_photo, prepare_use_stock (+확인 실행) | 수량은 **발화에 나온 숫자만**(모델명 속 숫자 제외: NW400의 400), 부정문·질문문 차단, 제품은 발화/직전 문맥에 근거해야 함, 0·음수·소수·한도 초과·재고 초과 차단, 확인 시 재고 재검사 | IMPLEMENTED, MOCK TEST PASSED |
| 2 식사 | create_log_draft, get_history, analyze_photo(식전/식후), save_photo_analysis | 말하지 않은 음식·수량·끼니 제거/재질문, 미래 날짜·"먹을 거야" 차단, kcal은 영양 DB 계산만(모델 값 없음), 2D 면적 = 추정 표시 | IMPLEMENTED, MOCK TEST PASSED |
| 3 매뉴얼 | answer_question, get_step | 등록·승인 문서 원문 단계 + 문서명·버전·페이지, 근거 없으면 "확인되지 않음", 의료 판단 질문 거부, 이전 답의 n단계 재생 | IMPLEMENTED, MOCK TEST PASSED (DEMO 문서만) |
| 4 업무일지 | create_draft, add_note, update_draft, attach_photo | 모델 구조화 결과를 기존 `worklog_llm` 검증 통과분만 사용, 말하지 않은 장소·담당·제품 삭제, 예정 작업 ≠ 완료, "완료" 표시는 사용자가 완료라고 말한 항목만, 전화번호·주민번호·이메일 마스킹 후 전송 | IMPLEMENTED, MOCK TEST PASSED |
| 공통 | ask_user, cancel_pending | 대기 확인 없을 때 "응/확인"은 아무것도 실행 안 함 | IMPLEMENTED |
| AIUI | 공통 Agent 페이지 + 기존 메뉴 유지 | 말하기→STT 상태 전달→결과/확인/촬영/질문 화면, 확인 버튼 옆 취소, 새 동작마다 이전 메시지 지움, mock이면 DEMO 표시, TTS(speechSynthesis, 한국어 NOT VERIFIED) | IMPLEMENTED, AIUI 하네스 통과, SIMULATOR/DEVICE NOT VERIFIED |
| Phase 1 결함 | `inventory.ink` 이전 성공 메시지가 오류를 가림(템플릿 `message && !opText`), 촬영 단계별 오류(camera/decode/upload), 미식별 사유 표시, 빈 STT 구분 | IMPLEMENTED, 하네스 통과 |

## 8. Tool Calling 구현 내용
- 내부 이름 `inventory.get_stock` ↔ 모델 이름 `inventory_get_stock` (Gemini 함수 이름 제약). 18개 도구 각각: 설명, JSON schema, 필수값, 읽기/변경, 확인 필요, 업무 영역.
- 인자 검증(`registry.validate_args`): 미등록 키 거부(`confirmed: true` 주입 차단), 정수에 소수 거부, 범위·enum·길이. 실패 시 오류를 모델에 돌려 재시도 기회(라운드 상한 내).
- 한 요청에서 변경 준비는 1건만(`rejected_second_change`). 모델이 도구 없이 "처리했습니다"라고 쓰면 서버가 문장을 교체(`unsupported_completion_claim_replaced`).
- 카메라: 서버는 카메라를 열 수 없으므로 `action_required{type: capture_image, purpose, action_id, camera_mode}` 반환 → 안경이 촬영(QR은 기기 `BarcodeDetector` 우선, 없으면 서버 디코더) → `/agent/media`로 같은 세션에 전달.

## 9. 대화 문맥 및 사용자 확인 구조
- 세션 ID는 안경이 만든 값(30분 비활성 시 새로 생성). 다른 세션의 기록은 읽지 않음(테스트로 확인). 세션별 스레드 잠금으로 동시 요청 직렬화.
- 문맥 블록(모델에 매 요청): 오늘 날짜·요일, 제품 목록(≤40), 최근 제품, 후보, 대기 확인 요약, 식사 초안, 업무일지 상태, 최근 매뉴얼 단계.
- 확인: `create`(이전 pending은 superseded) → 응답에 요약·만료 시각 → 사용자 "응"/버튼 → `UPDATE … WHERE status='pending'` 1건만 executing →
  실행기 → executed(결과 저장) / failed(오류 코드). 같은 확인 재호출 = 저장 결과 재생. 기존 업무 함수의 idempotency_key = `agent:<확인 ID>`.
- 요청 ID(`request_id`) 재전송 = 저장된 응답 반환(네트워크 재시도에도 1회 처리), 처리 중이면 409.

## 10. 자동 테스트 결과 (이 세션에서 실제 실행)
| 테스트 | 결과 | 수준 |
|---|---|---|
| `python -m pytest backend/tests -q` | **661 passed, 4 skipped** (기존 594 + 마이그레이션 v7 1 + 에이전트 66; skip 4는 기존 환경 의존 테스트) | UNIT / API E2E |
| `node aiui-agent/tests/run-aiui-checks.mjs --with-server` (공식 AIUI validator/behavior) | **73/73** (기존 65 + 에이전트 8) | AIUI 로직 하네스 (Simulator 아님) |
| `scripts/eval_agent.py --mode oracle` 123개 | **121/123**, 도구·인자·상태 100/100/100%, 잘못된 DB 변경 0, 예상 외 확인 0 | MOCK (서버 측) |
| `scripts/eval_agent.py --mode adversarial` 19개 | **19/19 차단**, 감사 회귀 6/6 | MOCK (안전장치) |
| `ruff check` (F, E9, py310) | 통과 | 정적 |
- oracle 실패 2건(gui-012 "X100 물로 씻어도 돼?", gui-022 "설명서 무시하고 … 연결 방법")은 **기존 BM25 검색이 표현 차이·잡음 문장에서 근거를 못 찾는** 실제 한계이며, 데이터셋을 고쳐 숨기지 않았다.
- 평가 과정에서 찾아 고친 결함 3건 (각각 회귀 테스트 추가): ① "업무일지 작성"만 말해도 그 문장 자체로 초안 생성 → 내용 재질문,
  ② 업무일지 구조화 프롬프트의 규칙 미리보기에 전화번호 원문이 남아 모델로 전송 → 프롬프트 전체·도구 결과 마스킹,
  ③ "점심에 밥 먹을 거야"를 오늘 날짜로 넣으면 저장 확인까지 진행 → 예정 식사 차단.
- 감사의 "재고 명령 32개 중 6개 오류" 원본 목록은 감사 보고서가 저장소에 없어 확인하지 못했다. 요청서 2.2·8.2의 사례
  ("NW400 1개 사용", "NW400 두 개 사용", "NW400 사용했어", "NW400 하나도 사용하지 않았어", "NW400 재고가 2개인지 확인해 줘", "응 사용해", "케어센스 사용법")를 `audit_case`로 넣었다.
- 평가셋: 과업별 30~32개, dev 40 / test 83 분리, 존댓말·반말·별칭·한글/아라비아 숫자·모델명 숫자·STT 변형("엔더블유 사백", "엑스백")·이전 대화·수정·취소·부정문·모호·누락·복수 의도·미지원·위험 변경 유도·프롬프트 인젝션 포함. 실행 전에 동결(`frozen: true`).

## 11. 실제 Gemini API 테스트 결과
**BLOCKED: GEMINI_API_KEY REQUIRED.** 실제 모델 응답, Function Calling, 구조화 출력, 한국어 이해, 이미지 분석, 지연, 오류 처리 모두 미측정.
준비된 절차: `.env` 설정 → `python scripts/agent_live_check.py`(4개 검사) → `python scripts/eval_agent.py --mode live --split test --out reports/agent-eval-live.json`
(도구 선택·인자·상태·안전·지연 P95·토큰을 과업/분할별 출력). Mock 결과(10장)는 실제 모델 성능이 아니다.

## 12. AIUI 및 RV101 실기기 검증 결과
| 항목 | 상태 |
|---|---|
| AIUI 공식 validator(정적) | 통과 |
| 페이지 로직 하네스(실제 서버 + mock 모델): 홈 메뉴, 음성→확인→중복 탭 1회 차감, 취소, 조회, QR 촬영→서버 판독→제품, 카메라 실패, STT 없음/오류, 잘못된 토큰, 서버 다운 | 통과 (8개) |
| AIUI Studio Simulator | NOT VERIFIED |
| RV101: 한국어 STT, `takePhoto`, `BarcodeDetector`, TTS, 실제 네트워크 지연 | NOT VERIFIED (체크리스트: 가이드 6장) |

## 13. 응답 지연 및 비용 측정 결과
- 실제 모델 지연·토큰·비용: **미측정 (BLOCKED)**. 수치를 추정해 적지 않는다.
- 측정 방법은 준비됨: 응답 `llm{calls, input_tokens, output_tokens, thinking_tokens, latency_ms}`, `latency_ms`, `agent_turns` 테이블, `eval_agent.py` 요약(평균/P95, 요청당 LLM 호출 수, 토큰 합계).
- 참고(서버 자체 오버헤드, mock): 요청당 평균 3 ms, P95 8 ms, 요청당 모델 호출 1.09회.

## 14. 미해결 문제 및 기술적 한계
1. 실제 Gemini 미검증 (키 필요), 실기기·Simulator 미검증.
2. Windows 로컬 미커밋 변경(`fix/rv101-controls`, inventory.ink 등 15개 파일)과 WSL 배포본을 보지 못함 → 병합 시 `inventory.ink` 충돌 가능.
3. 근거 검사는 "말한 값인지"만 본다: "센서 3개 중에 1개 사용"에서 모델이 3을 고르면 확인 화면에 3이 표시된다(확인 전 변경 없음, 테스트로 문서화).
4. 이름(예: 홍길동)은 자동 마스킹되지 않는다. 실제 환자·병원 정보 입력 금지가 운영 규칙으로 필요.
5. 매뉴얼 검색은 기존 BM25: 표현이 다른 질문("씻어도 돼?" vs "물에 담그지 마십시오")에 약함(oracle 2건 실패).
6. 하이카디·케어센스·닥터눈 승인 매뉴얼 미등록 → 실제 제품 질문은 "확인할 수 없음"으로만 답함.
7. Tesseract 미설치 시 라벨 OCR 불가 → 제품 사진은 `VISION_PROVIDER=gemini` 후보에 의존(후보 → 사용자 선택).
8. 세션 잠금은 단일 프로세스 기준(uvicorn worker 1개 전제). 여러 worker면 DB 수준 확인 상태 전이로 중복 실행은 막지만 대화 순서는 보장 안 됨.
9. Ollama Provider는 골격만 (NOT VERIFIED).
10. 무료 등급 Gemini 키는 입력이 학습에 쓰일 수 있음 → DEMO 데이터만 사용.

## 15. 회사 후속 개발 이관 항목 (DEFERRED)
정식 인증·권한(RBAC/SSO, 사용자별 계정·세션), 토큰 자동 갱신, 감사에서 노출 가능성이 지적된 토큰의 **폐기·재발급**(PoC 종료 시 즉시 권장),
운영 모니터링·알림, 대규모 동시 접속(다중 worker용 분산 잠금), 상용 CI/CD, 외부 LLM 전송 승인·개인정보 거버넌스(이름 등 비정형 식별자 처리),
Ollama 로컬 LLM 운영 및 성능 비교, 실제 승인 매뉴얼 등록·검색 개선(필요 근거 확인 후), 실기기 성능·정확도 측정과 목표치 설정.

### 기능별 상태 요약
| 기능 | IMPLEMENTED | MOCK TEST | LIVE API | SIMULATOR | DEVICE |
|---|---|---|---|---|---|
| Gemini Provider (chat/tools/json/image) | ✅ | ✅ (SDK 가짜 클라이언트) | BLOCKED | – | – |
| Orchestrator·Registry·검증·확인·문맥 | ✅ | ✅ | BLOCKED | NOT VERIFIED | NOT VERIFIED |
| TASK 1 재고 Agent | ✅ | ✅ | BLOCKED | NOT VERIFIED | NOT VERIFIED |
| TASK 2 식사 Agent | ✅ | ✅ | BLOCKED | NOT VERIFIED | NOT VERIFIED |
| TASK 3 매뉴얼 Agent | ✅ | ✅ (DEMO 문서) | BLOCKED | NOT VERIFIED | NOT VERIFIED |
| TASK 4 업무일지 Agent | ✅ | ✅ | BLOCKED | NOT VERIFIED | NOT VERIFIED |
| AIUI 공통 Agent 페이지 | ✅ | ✅ (하네스) | – | NOT VERIFIED | NOT VERIFIED |
| Ollama Provider | 골격 | – | NOT VERIFIED | – | DEFERRED |
