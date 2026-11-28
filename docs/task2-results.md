# Task 2 결과 — 식단 Vision AI + 식전·식후 영양 분석 고도화 (2026-11-28, 개발 샌드박스)

브랜치 `feature/task2-multimodal-meal-vision` (Task 1 브랜치 8b14c49 위에 쌓음 — Task 1의 LanguageModel 하네스 mock·오류 상세를 재사용).
증거 분류: `BACKEND PASS`(pytest) · `AIUI HARNESS PASS`(공식 bench 로더 + 실제 서버, **LanguageModel은 mock**) · `SIMULATOR PASS` · `RV101 PASS` · `NOT VERIFIED`.

## 테스트 실행 기록 (이번에 새로 실행한 로그 기준)
| 시점 | pytest | AIUI 하네스 (`--with-server`) |
|---|---|---|
| main @ 8018690 (별도 worktree) | 213 passed | 24/24 |
| Task 1 브랜치 8b14c49 (작업 시작점) | 251 passed | 42/42 |
| Task 2 완료 | **291 passed** (+40) | **50/50** (+8 TASK2) |

기존 식사 시나리오(MEAL ×4)와 식사 일지 시나리오는 변경 없이 통과. `pages/diary`, `lib/diary-client.js`, `meal_diary.py`는 수정하지 않음.

## 기능별 상태
| 기능 | 상태 | 증거 |
|---|---|---|
| 기기 `LanguageModel` 이미지 질의(768 px data URL) + 오류 분류 | 구현 | AIUI HARNESS PASS (mock: 정상 / 이미지 미지원 / create 실패 / JSON 아님 / 시간 초과) · RV101 **NOT VERIFIED** |
| 응답 검증(복수 음식, 잘못된 JSON, 0개, 거절, 중복 ID, 범위 밖 박스, 비음식, 숫자 무시) | 구현 | BACKEND PASS `test_food_vision.py` |
| 서버 공급자 none / mock / anthropic / openai_compatible + 오류 분류(시간 초과·HTTP) | 구현 | BACKEND PASS (mock·가짜 응답·연결 실패) · 실제 API **NOT VERIFIED** |
| 기기 실패 → 서버 → 수동 폴백, 실패 사유 표시 | 구현 | BACKEND PASS, AIUI HARNESS PASS |
| 영양 이름 정확 일치만 자동(계란후라이 → 자동 매칭 없음, 대안 삶은달걀은 후보) | 구현 | BACKEND PASS |
| 모델 박스 ↔ OpenCV 영역 연결, 1영역 1음식, 겹침 경고(합산 안 함) | 구현 | BACKEND PASS |
| 분석 결과 근거 필드(food_name, recognition_source, region_source, before/after_area, unknown_reason) | 구현 | BACKEND PASS |
| 국물류 비율 보류, 흰 밥 미검출, 같은 색 음식 측정 불가 | 구현 | BACKEND PASS (합성 이미지) |
| HUD: AI ON(기기/서버) / AI DEMO / AI OFF / SERVER 오프라인, 후보 확인·바꾸기·제외·g, 다시 찍기, 수동 라벨 | 구현 | AIUI HARNESS PASS · 화면 렌더링·한글·포커스 **NOT VERIFIED** |
| 결과 출처 표시 [AI]/[DEMO], 재촬영 안내 | 구현 | AIUI HARNESS PASS |
| 식사 일지 기록 멱등(같은 세션 2회 → 1건) | 기존 유지 | BACKEND PASS, AIUI HARNESS PASS |
| 실제 사진 평가 스크립트 + 주석 양식 + 지표 정의 | 구현 | BACKEND PASS (합성 이미지·mock으로 스크립트 동작만 확인) |
| SAM 2 분할 | 기존 플러그인 자리만, 설치·검증 안 함 | `model_plugin.available=false` 그대로 표시 |

## 합격 기준 대비
| 기준 | 판정 |
|---|---|
| 실제 이미지 1장 이상에서 타이핑 없이 음식명 후보 제안 | **NOT VERIFIED.** 경로(사진 → 모델 → 검증 → 후보 화면)는 동작하지만, 실제 멀티모달 모델을 호출할 키/기기가 없어 **고정 응답(mock)으로만** 확인. 실제 판정은 `task2-real-device-test.md` 1절 또는 서버 공급자 + `evaluate_real_meals.py`로 필요 |
| 미지원 환경에서 수동 모드 정상 | PASS (AIUI HARNESS, BACKEND) |
| 기존 식사 계산 회귀 없음 | PASS (기존 테스트 전부 통과, 합성 이미지 비율 오차 기존 허용치 내) |

## 측정하지 않은 값
실기기 지연, 촬영 성공률, 실제 사진 Top-1/Top-3, ROI 연결 성공률, 실제 섭취 비율 오차 — 모두 **공란**. 합성 이미지 결과를 실기기 성능으로 쓰지 않습니다.

## 알려진 한계
- 가림(손·숟가락) 감지 못함 → 섭취 과대 추정 가능. 복합 음식은 재료별 분리 없음.
- 모델 박스는 힌트. 정확한 음식 윤곽은 OpenCV 후보 또는 PC 관리자 화면의 수동 박스에 의존.
- 기본 Rokid 비서의 인식 결과는 사용하지 않음(가져올 API 없음).
- 기기 모델에 사진이 어디로 전송되는지(호스트/클라우드), 비용·보관 정책은 Rokid 문서에 없음 → 확인 필요.

## 병합 전 재점검 (2026-11-29)
| ID | 내용 | 결과 |
|---|---|---|
| MEAL-01 | 401/403은 `auth_failed`로 따로 표시(이전에는 `model_unavailable`로 섞임). 음식 1개·같은 음식 두 곳·mock과 실제 구분 테스트 추가 | 수정 · BACKEND PASS. 실제 모델 음식 인식은 여전히 **NOT VERIFIED** |
| MEAL-02 | `method=model`에서 플러그인이 "사용 가능"이어도 `masks()`가 한 번도 호출되지 않았음(재현: 호출 0회). 이제 식전·식후 사진을 플러그인으로 분할해 영역 면적을 계산(`analysis_method: model_mask_<name>`), 실패·영역 내 마스크 없음이면 OpenCV + `model_plugin.fallback_reason` | 수정 · 가짜 플러그인으로 BACKEND PASS. 실제 SAM 2 실행·정확도 **NOT VERIFIED**(torch·가중치 없음) |
| MEAL-03 | 같은 영역을 두 음식으로 넣으면 합계가 두 배(재현: 18.6 + 18.6 = 37.2 kcal, totals_complete=true). 이제 겹치는 항목은 각각 표시하되 합계에서 제외(`counted_in_totals: false`, 경고). 음식별 `recognition_status`와 `intake_status`를 따로 표시 | 수정 · BACKEND PASS |
