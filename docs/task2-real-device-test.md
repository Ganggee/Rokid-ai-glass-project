# Task 2 — RV101 실기기 / Simulator 확인 절차

> 이 문서의 모든 항목은 **아직 실행하지 않았습니다(NOT VERIFIED)**. 결과를 채워 주세요.
> 촬영은 **식판만**. 사람 얼굴·이름표·의료 문서가 화면에 들어가지 않게 하세요.

## 0. 준비
1. 서버: `.env`에 `API_TOKEN`, (선택) `FOOD_VISION_PROVIDER`. 기본값 `none`이면 서버 AI는 꺼짐 → 기기 모델만 시험.
2. 안경: `python scripts/configure_agent.py --base-url https://<서버> --token <토큰>` → AIUI Studio Import → Preview → Package AIX → Hi Rokid 업데이트 (`docs/task1-device-checklist.md` 1절과 같음).
3. `lib/config.js` `FOOD_VISION_MODE`: `auto`(기본) / `server` / `off`.

## 1. LanguageModel 이미지 지원 판정 (가장 먼저)
기기 점검 화면 → "카메라" → "기기 AI 이미지" 또는 식사 분석에서 식전 촬영.

| 판정 | 조건 | 기록 |
|---|---|---|
| AVAILABLE | `availability()` = `available` | ☐ |
| IMAGE PROMPT PASS | 식판 사진에 대해 JSON 음식 목록이 돌아옴(후보 화면이 뜸, 상단 `AI ON (기기)`) | ☐ |
| IMAGE PROMPT FAIL | "이미지를 볼 수 없다" / 오류 / 시간 초과 → 수동 라벨 화면, 메시지에 사유(`image_unsupported` 등), 상단 `AI OFF` | ☐ 사유: |
| NOT VERIFIED | 위를 실행하지 못함 | ☐ |

증거: `GET /api/v1/meals/<sid>/recognitions` JSON(상태·지연), HUD 사진.

## 2. 체크리스트
| # | 항목 | 기대 결과 | 결과 |
|---|---|---|---|
| M1 | 카메라 권한·촬영 | 식전 버튼 1회 = 사진 1장, 실패 시 "카메라" 오류 문구 | |
| M2 | 전송 | 업로드 후 "음식 자동 인식 중..." 표시 | |
| M3 | 음식 후보 | 2–3줄짜리 행(이름·위치·영양 OK/없음·g). 숟가락·접시는 없음 | |
| M4 | 수정 | 바꾸기(대안/영양표 이름 순환), 제외/포함, g 순환이 화면에 바로 반영 | |
| M5 | 확인 전 저장 없음 | 확인 누르기 전 서버 `items` 비어 있음 | |
| M6 | 식후 촬영 | 정렬 후 결과 화면. 정렬 불량이면 "식후 다시 찍기" 안내 | |
| M7 | 결과 HUD | `[AI]` 표시, 비율 %, g/kcal는 g 입력한 음식만, 국물류는 "비율 계산 안 함" | |
| M8 | 식사 일지 | 같은 결과를 두 번 기록해도 1건 | |
| M9 | 오프라인 | 서버 끊김 → 상단 `SERVER 오프라인`, 분석 진행 안 함 | |
| M10 | 수동 폴백 | 기기 AI 없음 + 서버 AI 없음 → 바로 기존 라벨 화면 | |
| M11 | 글자·겹침 | 한글 깨짐, 행 겹침, 포커스 이동(위/아래), 뒤로 키(후보 화면 → 식전 단계) | |
| M12 | 지연 | 촬영 → 후보 표시까지 초(3회) | |

## 3. 측정 지표 (측정한 값만 기입, 모르면 공란)
| 지표 | 정의 | 값 |
|---|---|---|
| 카메라 촬영 성공률 | 성공 촬영 / 촬영 시도 | |
| 업로드 성공률 | 업로드 200 / 촬영 성공 | |
| 음식 후보 생성률 | 후보 ≥ 1개인 세트 / 세트 | |
| 자동 → 수동 전환율 | 수동 라벨로 간 세트 / 세트 | |
| Top-1 / Top-3 일치 | 실제 음식 = 모델 1순위 / 1순위·대안·영양표 후보 중 하나 | |
| ROI 연결 성공 | `opencv_detected_*` 영역이 붙은 음식 / 확인한 음식 | |
| 추론 지연 ms | `recognitions.latency_ms` 중앙값·최대 | |
| 정렬 성공률 | `alignment.status = ok` / 분석 | |

PC에서 서버 공급자로 재는 방법: `scripts/evaluate_real_meals.py` (`sample-data/real-meal-eval/README.md`).
