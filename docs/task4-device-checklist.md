# Task 4 — RV101 / Simulator 확인 절차 (현장 업무일지)

> 이 문서의 항목은 **아직 실행하지 않았습니다(NOT VERIFIED)**. 테스트 하네스 통과는 RV101 통과가 아닙니다.
> 촬영 대상: DEMO 키트·빈 책상 등. 사람 얼굴·환자·병원 정보·거래처 서류가 화면에 들어가지 않게 하세요.

## 0. 준비
1. 서버 `.env`: `API_TOKEN`, (기본) `WORKLOG_LLM_PROVIDER=none`. `python -m uvicorn backend.app.main:create_app --factory --host 0.0.0.0 --port 8000` (HTTPS/터널은 `docs/task1-device-checklist.md` 1절).
2. 안경: `python scripts/configure_agent.py --base-url https://<서버> --token <토큰>` → AIUI Studio Import(`aiui-agent/`) → Device Simulation Preview → Build & Review → Package AIX → Hi Rokid → Settings → Developer → Update glasses resource package.
3. PC: `http://<서버>/admin/worklogs` 에서 토큰 입력.

## 1. 체크리스트
| # | 항목 | 기대 결과 | Simulator | RV101 |
|---|---|---|---|---|
| W1 | 홈 메뉴 | 재고관리·식사 분석·식사 일지·**현장 업무일지** 모두 보임, 각각 열림 | | |
| W2 | 새 기록 | 상단 "작성 중 (저장 전)" | | |
| W3 | 사진 1장 | 탭 1번에 1장. "사진 1/3 · 사진 촬영 완료". 같은 사진 재전송 시 "같은 사진" | | |
| W4 | 사진 4장째 | "사진은 최대 3장", 서버 사진 3장 | | |
| W5 | 카메라 권한 거부/실패 | "카메라 사용 불가" 문구, 앱 멈춤 없음 | | |
| W6 | 음성 설명 | "지금 인식된 음성: …" 표시 → 사용/다시 말하기/텍스트로 수정 | | |
| W7 | 한국어 STT | 예시 발화 "케어센스 에어 데모 키트 확인. 센서 두 개 부족하고, 내일 추가 준비 필요." 인식 원문 기록 | | |
| W8 | 텍스트 입력 | textarea에 입력 가능한지(입력 수단: 폰 키보드? 미확인) | | |
| W9 | 템플릿 정리 | 작업 정보 → 관찰(센서 2개 부족) → 후속(내일 추가 준비 필요). 완료 조치 없음 | | |
| W10 | 항목 이동 | 항목 탭 → 관찰로/완료로/후속으로/확인 필요로/삭제 | | |
| W11 | 저장 | "서버 저장 완료 · ID · 시각 · 사진 n장". PC 목록에 1건 | | |
| W12 | 연타 | 저장 3번 눌러도 PC 목록 1건 | | |
| W13 | 비행기 모드/서버 중지 중 저장 | "저장 여부 미확인" 또는 "서버 저장 안 됨 - 기기에 임시 보관". 절대 "서버 저장 완료" 아님 | | |
| W14 | 재연결 후 | 앱 다시 열기 → 상태 확인 → 1건만 저장(또는 이어 쓰기) | | |
| W15 | 앱 종료 후 재진입(작성 중) | "이전 작성 내용 복구" | | |
| W16 | 이전 일지 | 오늘/최근 7일/전체, 제품 필터, 상세 | | |
| W17 | 요약 읽기 | TTS 들리는지(한국어 발음), 불가 시 "음성 출력 불가 - 화면 확인" 문구 | | |
| W18 | 화면 | 한글 깨짐, 2–4줄 넘침, 버튼 포커스 이동, 뒤로 키(항목→검토→작성→홈) | | |
| W19 | PC 내보내기 | CSV를 Excel로 열어 한글 정상, Excel/ZIP(사진)/PDF 다운로드 | | |
| W20 | 사진 EXIF | 내려받은 사진에 위치 정보 없음(Windows 파일 속성 → 자세히) | | |

## 2. 증거
- `GET /api/v1/worklogs/<id>` JSON(원문·수정본·transcription_method·사진 captured_at/uploaded_at), `GET /<id>/revisions`
- HUD 사진/영상, 내보낸 CSV 스크린샷
- 결과는 `docs/task4-progress.md`의 "실기기 결과"에 날짜·기기 버전과 함께 기록. 하네스 결과와 섞지 않음.
