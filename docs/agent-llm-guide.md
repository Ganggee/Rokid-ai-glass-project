# LLM AI Agent 실행·인수인계 가이드 (Gemini Flash)

대상: 이 PoC를 이어받는 개발자. 구조·결과는 `reports/rokid-agent-llm-implementation.md`, API는 [api.md](api.md) "LLM AI agent".
상태 표기: IMPLEMENTED / MOCK TEST PASSED / LIVE API VERIFIED / SIMULATOR VERIFIED / DEVICE VERIFIED / NOT VERIFIED / BLOCKED / DEFERRED.

## 1. 필요한 환경
- Python 3.10+ (개발 세션 3.13에서 시험), `pip install -r backend/requirements.txt` (`google-genai>=3.7` 포함).
- Node.js 18+ (AIUI 하네스용), `git clone --depth 1 https://github.com/yodaos-project/AIUI ../AIUI`.
- 실제 모델 시험: Google AI Studio API 키 1개. 로컬 GPU 불필요.

## 2. Gemini API 키와 모델 ID
1. https://aistudio.google.com/apikey 에서 키 발급 (회사 계정 정책 확인. 유료 등급이 아니면 입력이 학습에 쓰일 수 있으니 **DEMO 데이터만**).
2. 모델 ID는 코드에 고정하지 않는다. https://ai.google.dev/gemini-api/docs/models 에서 Function calling + Image input을 지원하는
   현재 Flash 모델을 고른다 (2026-12 문서 기준 예: `gemini-3.8-flash`. 종료 예정(deprecation) 표를 먼저 확인).
3. 서버 `.env`에만 기록 (AIUI `lib/config.js`, AIX, Git, 채팅/메일에 넣지 않음):
   ```
   LLM_PROVIDER=gemini
   LLM_MODEL=gemini-3.8-flash
   GEMINI_API_KEY=<발급 키>
   # 선택: 기존 기능도 같은 모델로 (빈 *_MODEL/*_API_KEY는 LLM_MODEL/GEMINI_API_KEY 사용)
   VISION_PROVIDER=gemini
   FOOD_VISION_PROVIDER=gemini
   WORKLOG_LLM_PROVIDER=gemini
   ```
4. 확인: `python scripts/agent_live_check.py` → 함수 호출 / 구조화 JSON / 이미지 입력 / 잘못된 모델 오류 4개 PASS면 LIVE API VERIFIED.
   키가 없으면 `BLOCKED: GEMINI_API_KEY REQUIRED`(종료 코드 2). 서버 실행 중이면 `GET /api/v1/agent/status`로도 확인.
5. 키가 없을 때 에이전트는 가짜 답을 만들지 않는다: `LLM_NOT_CONFIGURED` 오류 + (재고 단순 조회만) 규칙 기반 조회임을 표시.

## 3. 백엔드 실행 (WSL)
감사 보고서 기준 배포 경로는 `/home/rokid/rokid-poc` 이다 (이번 개발 세션에서는 접근하지 못해 **NOT VERIFIED**). 배포 전 코드 버전을 기록한다.
```bash
cd /home/rokid/rokid-poc
git fetch origin && git checkout claude/project-thread-smhgdu   # PR 병합 후에는 main
git rev-parse --short HEAD > DEPLOYED_COMMIT.txt                  # 배포 코드 버전 기록
python3 -m pip install -r backend/requirements.txt
cp -n .env.example .env && nano .env                              # API_TOKEN, LLM_* 설정
python3 scripts/seed_demo_data.py --reset --with-agent-demo       # 테스트 DB만! 운영 DB에는 --reset 금지
python3 -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
```
- **테스트 DB 분리**: `.env`의 `DATABASE_PATH=data/agent-test.sqlite3`처럼 별도 파일을 쓰고, 운영 DB 경로로 seed/평가를 실행하지 않는다.
  `scripts/eval_agent.py`는 항상 임시 폴더의 DEMO 복사본만 사용한다.
- 스키마 v8 (agent_sessions / agent_confirmations / agent_turns)은 서버 시작 시 자동 추가된다. 기존 테이블은 바꾸지 않는다.
  되돌리기: 이전 코드로 돌아가도 새 테이블은 무시된다 (필요하면 세 테이블만 DROP).

## 4. Cloudflare Tunnel
기존 방식 그대로 ([aiui-studio-deploy.md](aiui-studio-deploy.md)). 이번 작업에서 **회사 Cloudflare 설정은 변경하지 않았다**.
빠른 시험: `cloudflared tunnel --url http://127.0.0.1:8000` → 발급 `https://…trycloudflare.com`. 고정 터널 설정 변경은 담당자 승인 후.

## 5. AIUI Studio 설정과 AIX 패키징
1. `python scripts/configure_agent.py --base-url https://<터널 주소> --token <API_TOKEN>` (Gemini 키는 넣지 않는다. 안경에는 백엔드 토큰만).
2. AIUI Studio → Import from local folder → `aiui-agent/` → Device Simulation → Preview.
3. 홈 첫 버튼 **AI 에이전트** (`pages/agent/agent`) → 말하기/촬영/확인/취소. 기존 메뉴(재고·식사·일지·가이드·업무일지)는 그대로.
4. Build & Review → Package AIX. 패키징 직후 커밋 ID와 날짜를 기록한다 (예: `AIX 2026-12-xx from <commit>`).
5. `configure_agent.py`로 바뀐 `lib/config.js`는 **커밋하지 않는다** (CI 검사가 빈 값만 허용).

## 6. RV101 설치·시험 절차 (DEVICE 단계, 미실시)
Hi Rokid → Settings → Developer → Update glasses resource package → "Hi Rokid, open Rokid Dual PoC" → AI 에이전트.
각 항목의 화면 문구·서버 `agent_turns` 기록(상태, 도구, 지연)을 함께 기록한다.
| # | 말하기/동작 | 기대 결과 |
|---|---|---|
| 1 | "NW400 재고 알려줘" | 재고 숫자, 상단 상태 "완료", DEMO 표시 없음(실제 모델) |
| 2 | "그거 두 개 사용 처리해 줘" → "아니 하나만" | 확인 화면 수량 2 → 1, 재고 변화 없음 |
| 3 | 확인 버튼 두 번 빠르게 | 1개만 차감, 두 번째는 "이미 처리" |
| 4 | "NW400 1개 사용"·"NW400 사용했어"·"하나도 안 썼어" | 1개 확인 / 수량 질문 / 변경 없음 (400개 해석 없음) |
| 5 | "QR코드 찍어 줘" → 촬영 | 촬영 대기 → 업로드 중 → 제품명. 미등록 QR = `QR_UNREGISTERED` |
| 6 | 마이크 막고 말하기 | `STT_*` (AI 오류로 표시되지 않음) |
| 7 | 와이파이 끄고 말하기 | `SERVER_UNREACHABLE` |
| 8 | "오늘 점심에 제육볶음이랑 밥 반 공기 먹었어" → 확인 | 식사일지 1건 |
| 9 | "X100 연결이 안 되면 어떻게 해?" → "세 번째 단계 다시" | 매뉴얼 원문 단계 + 출처(DEMO) |
| 10 | 업무일지 긴 문장 → "장소는 데모 병원 A야" → 확인 | 예정 작업이 완료로 기록되지 않음 |
한국어 STT/TTS 품질, 카메라 `takePhoto`·`BarcodeDetector` 동작은 실기기에서만 확인 가능 (현재 NOT VERIFIED).

## 7. 자동 테스트
```bash
python -m pytest backend/tests -q                                   # 661 passed, 4 skipped (기존 594 + 마이그레이션 1 + 에이전트 66)
node aiui-agent/tests/run-aiui-checks.mjs --aiui-repo ../AIUI --with-server --python python3   # 73/73
python scripts/eval_agent.py --mode oracle        # 서버 측 검사 (MOCK): 123개
python scripts/eval_agent.py --mode adversarial   # 잘못된 모델 호출 차단 (MOCK): 19개
python scripts/eval_agent.py --mode live --split test --out reports/agent-eval-live.json --sleep 1   # 실제 모델 (키 필요)
```
평가셋 `sample-data/agent_eval/scenarios.json`은 동결: dev(40)만 프롬프트 조정에 쓰고 test(83)는 보고용. 결과를 보고 기대값을 고치지 않는다.

## 8. 오류별 해결
| 화면/코드 | 원인 | 조치 |
|---|---|---|
| `LLM_NOT_CONFIGURED` | `LLM_PROVIDER=none` 또는 키/모델 없음 | `.env` 설정 후 서버 재시작 |
| `LLM_AUTH_FAILED` | 잘못된/폐기된 키 | AI Studio에서 키 확인·재발급 |
| `LLM_MODEL_UNAVAILABLE` | 종료·오타 모델 ID | 모델 문서에서 현재 ID로 교체 |
| `LLM_RATE_LIMITED` | 무료 등급 한도 | 잠시 후 재시도, 등급 확인 |
| `LLM_TIMEOUT` / `LLM_NETWORK` | 서버→Google 연결 | 프록시/방화벽, `LLM_TIMEOUT_SECONDS` |
| `UNAUTHORIZED` | 안경 토큰 ≠ 서버 `API_TOKEN` | `configure_agent.py` 다시 실행 |
| `SERVER_UNREACHABLE` / `SERVER_TIMEOUT` | 터널/네트워크 | 터널 상태, 폰 블루투스 연결 |
| `STT_EMPTY` / `STT_ERROR` / `STT_UNAVAILABLE` | 음성 인식 | 다시 말하기, 기기 음성 설정 |
| `QR_NOT_READ` / `QR_UNREGISTERED` | 판독 실패 / DB에 없는 코드 | 재촬영 / 재고 Excel에 qr_code 등록 |
| `PRODUCT_NOT_IDENTIFIED` | OCR 꺼짐(Tesseract 없음)·Vision 없음 | 메시지의 사유 확인, `VISION_PROVIDER=gemini` |
| `CONFIRMATION_EXPIRED` | 180초 경과 | 다시 요청 |
| `INSUFFICIENT_STOCK` | 확인 사이 재고 변경 | 재조회 |

## 9. 향후 Ollama Provider
`backend/app/agent/llm/ollama.py`(골격, `/api/chat` + tools, **NOT VERIFIED**). 교체: `LLM_PROVIDER=ollama`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`.
새 공급자는 `base.LLMProvider`(chat / generate_json / capabilities)만 구현하면 되고, 도구 호출을 못 하는 모델은 `capabilities.tool_calling=False`로
두면 에이전트가 `LLM_TOOLS_UNSUPPORTED`로 명시적으로 멈춘다. 교체 후 `eval_agent.py --mode live`로 같은 test 세트를 다시 돌려 비교한다.

## 10. PoC 종료 후 보안 조치
- Gemini 키 폐기(AI Studio), 서버 `API_TOKEN` 재발급. 감사에서 노출 가능성이 지적된 토큰은 안전하다고 가정하지 말고 **폐기·재발급**.
- 임시 Cloudflare 터널 중지, 공개 URL 폐기. 데모 DB·`uploads/`·`agent_turns` 삭제 (`agent_turns`에는 발화 원문 없음, 응답 JSON은 있음).
- 외부 LLM으로는 DEMO 데이터만 보냈는지 확인. 실제 환자·병원 정보, 회사 내부 매뉴얼은 승인 없이 보내지 않는다(이름은 자동 마스킹되지 않음).

## 11. 회사 인수인계 항목
정식 인증/RBAC·SSO, 사용자별 세션, 운영 모니터링, CI/CD, 데이터 거버넌스(외부 LLM 전송 승인 절차), Ollama 로컬 운영, 실제 승인 매뉴얼 등록,
실기기 성능 측정. 상세는 보고서 15장.
