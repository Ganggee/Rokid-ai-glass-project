# Task 1 — 실기기·Simulator 체크리스트 (재고관리)

이 세션에서는 AIUI Studio·Simulator·RV101을 직접 조작할 수 없었습니다. 아래 항목은 모두 **NOT VERIFIED** 상태이며, 사용자가 직접 수행하고 결과를 기록해야 합니다.
자동 검증 범위(BACKEND PASS / AIUI HARNESS PASS)는 `docs/task1-progress.md`를 보세요.

메뉴 이름 근거: 공식 `yodaos-project/AIUI` `documentation/0-guide/quickstart/quickstart.en-US.md`, `documentation/7-tools/editor.en-US.md` (2026-11-27 커밋 7406fdd 기준). Studio 버전에 따라 이름이 다를 수 있으니, 실제로 누른 메뉴 이름을 결과란에 적어 주세요.

## 0. 사전 준비

### 0-1. 서버를 안경이 접근할 수 있는 곳에 두기
안경의 HTTP 요청은 **안경 → 블루투스 → Hi Rokid 폰 앱 → 인터넷** 경로로 나갑니다. PC의 `localhost`/`127.0.0.1`은 안경에서 보이지 않습니다.

| 방법 | 서버 실행 위치 | 주소 예 | 비고 |
|---|---|---|---|
| A. 클라우드 VM + TLS | VM | `https://poc.example.com` | 권장. Caddy/nginx로 443 |
| B. 터널 | 개발 PC | `cloudflared tunnel --url http://127.0.0.1:8000` 이 출력한 `https://…` | 빠른 시험용. PoC 전용 토큰만 사용 |
| C. 같은 Wi-Fi | 개발 PC | `http://<PC-IP>:8000` (`--host 0.0.0.0`, 방화벽 허용) | HTTP 허용 여부 NOT VERIFIED |

```powershell
# PC
python -m uvicorn backend.app.main:create_app --factory --host 0.0.0.0 --port 8000
# 폰 브라우저에서 https://<host>/health 가 {"status":"ok"...} 로 열려야 함
python scripts\smoke_test.py --base-url https://<host> --no-write
```

### 0-2. Excel 동기화(선택, U4·U5용)
`.env`에 `INVENTORY_XLSX_PATH=C:\Users\<me>\OneDrive\PoC\inventory_test.xlsx` 처럼 **시험용 새 경로**를 지정합니다. 운영 중인 회사 Excel을 바로 지정하지 마세요(서식·추가 시트가 보존되지 않음, `docs/task1-progress.md` P1-B).

### 0-3. Agent 설정과 Import
```powershell
python scripts\configure_agent.py --base-url https://<host> --token <PoC 전용 API_TOKEN>
```
1. AIUI Studio(Global) → **Import from local folder** → 저장소의 `aiui-agent/` 폴더.
   - GitHub Import는 저장소 URL + 경로 `aiui-agent` + 브랜치 `feature/task1-inventory-device-integration`. 이 방식에서는 `lib/config.js`가 빈 값이라 **LOCAL DEMO**로 동작합니다.
2. **Device Simulation → Preview**로 Simulator를 엽니다. Temple Controls에서 click, double-click, swipe backward/forward를 쓸 수 있습니다.
3. **Build & Review → Package AIX**를 실행합니다. Studio 버전에 따라 "Repackage and Save"일 수 있습니다. 성공하면 패키지가 클라우드에 동기화됩니다.
4. Hi Rokid 앱 → **Settings → Developer → Update glasses resource package**를 실행하고 "Agent resource package downloaded successfully"를 확인합니다.
5. 안경에서 "Hi Rokid, open Rokid Dual PoC" 또는 앱 목록으로 실행합니다.
6. 시험이 끝나면 `python scripts\configure_agent.py --reset`을 실행합니다. URL·토큰이 든 config.js를 커밋하지 마세요.

## 1. 체크리스트

결과란 표기는 `SIM PASS` / `SIM FAIL` / `RV101 PASS` / `RV101 FAIL` / `N/A`입니다. 증거란의 API는 §2 명령으로 조회합니다.

### 연결 상태 (P0-A)
| ID | 조작 | 기대값 | 증거 | SIM | RV101 |
|---|---|---|---|---|---|
| C1 | config 빈 값으로 패키징 → Home | `LOCAL DEMO · 안경 저장소(서버 아님)`, "연결 재확인" 버튼 없음 | 스크린샷 | | |
| C2 | config 설정 후 Home | `SERVER 연결됨 <host> · NNms` | 기기 점검 → 연결 → `device-reports?kind=connection` | | |
| C3 | 서버 중지 또는 폰 비행기 모드 → 재고 화면 진입 | `SERVER 오프라인 …`, 목록은 캐시로 보이고 "1개 사용" 시 `서버 연결 안 됨 - 차감하지 않음` | 스크린샷 + `transactions`에 새 use 없음 | | |
| C4 | 잘못된 토큰으로 패키징 | `SERVER 인증 실패 <host>` | 스크린샷 + 서버 `api_logs` 401 | | |
| C5 | 오프라인 상태에서 서버를 다시 켜고 "연결 재확인" | `SERVER 연결됨`으로 바뀜 | 스크린샷 | | |

### 차감·영구 저장 (P0-A)
| ID | 조작 | 기대값 | 증거 | SIM | RV101 |
|---|---|---|---|---|---|
| U1 | 재고 → CareSens Air Sensor → 1개 사용 → 사용 확인 | 확인 화면이 먼저 나옴. 확인 후 `19`, `완료 · 서버 저장됨` | `transactions?product_id=CARE-SENS-AIR-SENSOR`에 use 1건 | | |
| U2 | Agent 완전 종료 → 재실행 → 재고 | 19 유지 | 스크린샷 | | |
| U3 | 서버 재기동 → 재고 | 19 유지 | 스크린샷 | | |
| U4 | U1 직후 화면 하단 | `Excel 저장됨`(동기화를 켠 경우) 또는 `Excel 동기화 꺼짐` | 링크된 xlsx의 stock_qty = 19 | | |
| U5 | Excel에서 센서 수량 +5 저장 → 30초 후 재고 새로고침 | 24 | `transactions`에 adjust +5 (source excel_sync) | | |
| U6 | 사용 확인에서 Enter/탭을 빠르게 2~3회 | 차감 1회 | `transactions` use 1건 | | |
| U7 | 사용 확인 직후 폰 비행기 모드 | `미확정 · 처리 여부 확인`. 재연결 후 "연결 재확인" 또는 "처리 여부 확인"을 누르면 `이전 요청 반영 확인` | use 1건(2건이면 FAIL) | | |
| U8 | 재고 0인 품목 사용 | `실패(변경 없음) · 재고 부족` | use 없음 | | |
| U9 | LOCAL 모드에서 20→19 → Agent 종료/재실행 | 19 | 스크린샷 | | |

### 기기 기능 (P0-B, 재고 목록 → "기기 점검")
| ID | 조작 | 기대값 | 증거 | SIM | RV101 |
|---|---|---|---|---|---|
| D1 | 카메라 | 시스템 프리뷰 후 촬영. 줄에 `image/… NNNB -> WxH …` 표시 | `device-reports?kind=camera`: `server_mime_type`, `width`, `height`, `client.mime_type`. Simulator 웹캠과 RV101 카메라는 결과를 따로 적음 | | |
| D2 | 음성 인식 → "케어센스 센서 한 개 사용" | 따옴표 안에 인식 원문이 그대로 표시됨 | `device-reports?kind=speech`: `transcript`, `lang`. 한국어 STT 지원 여부를 여기서 판정 | | |
| D3 | Enter, 방향(스와이프), Backspace를 누른 뒤 "키 기록 저장" | 눌린 `event.code`가 순서대로 표시됨. Backspace는 1회째 기록, 3초 안 2회째에 뒤로 | `device-reports?kind=keys`: `codes` | | |
| D4 | 화면 → 한글 문장과 큰 숫자 19 확인 → "잘 보임" 또는 "깨짐/겹침" | 한글이 깨지지 않고 숫자와 라벨이 겹치지 않음 | `device-reports?kind=display` | | |
| D5 | 재고 화면의 모든 버튼으로 포커스 이동 | 포커스 테두리가 보이고, Enter로 실행됨 | 스크린샷 | | |
| D6 | 상세·확인·이력 화면에서 Backspace | 상세·이력은 목록으로, 확인 화면은 취소(변경 없음) | 스크린샷 + use 없음 | | |
| D7 | 한글이 깨질 때 | `configure_agent.py --lang en` 후 재패키징하면 영어로 표시 | 스크린샷 | | |

### 인식 (P1-A)
| ID | 조작 | 기대값 | 증거 | SIM | RV101 |
|---|---|---|---|---|---|
| Q1 | DEMO QR(`CARE-SENS-AIR-SENSOR`) 촬영 | 제품 상세로 이동, 차감 없음 | `recognition-stats` qr matched | | |
| Q2 | 매핑 없는 QR 촬영 | `인식 실패 - 목록에서 선택`, 차감 없음 | `resolve-image` evidence의 raw_value | | |
| Q3 | 제품 라벨 글자 촬영 | 후보 목록 표시. 선택 전에는 차감 없음 | `recognition-stats` ocr | | |

## 2. 증거 조회 (PowerShell)
```powershell
$h = @{ Authorization = "Bearer <API_TOKEN>" }; $b = "https://<host>/api/v1/inventory"
Invoke-RestMethod "$b/device-reports?limit=50" -Headers $h | ConvertTo-Json -Depth 6
Invoke-RestMethod "$b/transactions?product_id=CARE-SENS-AIR-SENSOR" -Headers $h | ConvertTo-Json -Depth 4
Invoke-RestMethod "$b/excel-sync/status" -Headers $h | ConvertTo-Json -Depth 4
Invoke-RestMethod "$b/recognition-stats" -Headers $h
```
`device-reports`의 `client` 값은 페이지가 스스로 적는 라벨입니다. 어느 기기에서 보냈는지 증명하지 않으므로, Simulator와 RV101은 시험 시간대로 구분해 기록하세요.

## 3. 결과 기록 양식
```
날짜/시간:            Studio 버전:            Hi Rokid 앱 버전:          안경 펌웨어:
서버 위치(A/B/C):     UI_LANG:                SPEECH_LANG:
항목별 결과: C1 … Q3 (위 표의 SIM/RV101 칸)
실패 항목 메모 / 스크린샷 파일명:
device-reports 조회 결과 첨부 여부:
```
