# Task 2 — 식단 Vision AI 구조 (음식명 후보 + 식전·식후 비교)

> 한 줄 요약: **별도 모델을 학습하지 않고**, 이미 있는 멀티모달 언어모델에게 식판 사진 1장을 보여 주고
> "보이는 음식 이름"만 JSON으로 받아 후보로 씁니다. 양(g)·칼로리는 모델에게 묻지 않습니다.
> 실제로 음식을 알아보는지는 **아직 어떤 실제 모델로도 확인하지 않았습니다(NOT VERIFIED)**. 이 저장소의 테스트는 고정 응답(mock)만 사용합니다.

## 1. 질문에 대한 답: "Rokid 기본 AI로 별도 학습 없이 음식을 알아볼 수 없나?"
- 공식 AIUI 문서(`skills/aiui-dev/references/apis/ai.md`, 2026-11-27 7406fdd 확인)에 `LanguageModel`이 있고, 사용자 메시지에
  `{type:'image_url', image_url:{url:'data:image/...;base64,...'}}`를 넣는 예시가 있습니다. 그래서 **우리 Agent 안에서 직접** 호출하는 경로를 1순위로 구현했습니다.
- 문서가 말하지 않는 것:
  - `availability()`는 "모델 설정이 있다"만 알려 줍니다. 모델 이름·제공사·비전 지원 여부는 알려 주지 않습니다 → **GPT 기반인지, 이미지를 실제로 읽는지 단정하지 않습니다.**
  - 기본 Rokid 비서가 따로 인식한 결과를 사용자 Agent가 받아오는 API는 **없습니다**. 그런 API를 가정하거나 만들지 않았습니다.
- 그래서 첫 실제 이미지 질의의 결과로 판단합니다: 응답이 JSON이면 사용, "이미지를 볼 수 없다"·모델 없음이면 그 기기에서는 AI OFF로 표시하고 다음 단계로 넘어갑니다.

## 2. 흐름
```
[안경] 식전 촬영 (takePhoto, 탭 핸들러에서 직접)
   │  업로드 ?vision_image=1  → 서버: 원본 정리 저장(EXIF 제거) + OpenCV 후보 영역(R1..) + 768px 사본(base64)
   ▼
[안경] LanguageModel.availability()==='available' ?
   ├─ 예 → session.prompt([text(prompt food-v1), image_url(768px data URL)])  (시간 제한 30 s)
   │        → 응답 원문 또는 오류 코드(MODEL_UNAVAILABLE / IMAGE_UNSUPPORTED / PROMPT_ERROR / TIMEOUT / ...)
   └─ 아니오 → 건너뜀
   ▼
[서버] POST /meals/{sid}/recognize-foods
   ├─ 원문 검증 (food_vision.validate_reply) ── 실패 시 ─┐
   ├─ 서버 공급자 (FOOD_VISION_PROVIDER, 선택) ◀─────────┘ (fallback_external)
   ├─ 영양 이름: nutrition_lookup.match() 정확 일치만 자동, 나머지는 후보
   ├─ 영역 연결: 모델 박스 ↔ OpenCV 후보 영역 (link_regions)
   └─ 기록: meal_recognitions (항목은 쓰지 않음)
   ▼
[안경] 후보 확인: 바꾸기(모델 이름 → 대안 → 영양표 이름) · 제외 · g 선택 · 다시 찍기 · 수동 라벨
   │  확인 → POST /items (recognition_source, ai_label, region_source 함께 저장)
   ▼
[안경] 식후 촬영 → POST /analyze (기존 정렬 SIFT/ORB/ECC + 영역 내 마스크 면적비) → 결과 HUD → 식사 일지(기존 멱등)
```

## 3. 모듈 분리
| 책임 | 파일 | 비고 |
|---|---|---|
| 음식 **이름** 후보 (무엇) | `backend/app/services/food_vision.py`, `aiui-agent/lib/food-vision-client.js` | 프롬프트 `food-v1`은 두 파일에 같은 문자열(테스트가 비교) |
| 세션 연결·기록 | `backend/app/services/meal_recognition.py` | 항목을 쓰지 않음. 사람이 확인한 뒤 `/items` |
| 음식 **영역** (어디) | `backend/app/vision/baseline_opencv.py` (기존) | 모델 박스는 힌트일 뿐 마스크로 쓰지 않음 |
| 선택 분할 모델 | `backend/app/vision/optional_food_model.py` (기존 + 연결) | `method=model`이고 플러그인이 있으면 식전·식후 마스크로 면적 계산(`model_mask_<name>`), 없거나 실패하면 OpenCV. 결과 `model_plugin{requested, available, used, fallback_reason}`. SAM 2 미설치가 기본, FoodSAM 필수 아님 |
| 영양 조회 | `backend/app/services/nutrition_lookup.py` (기존) | 텍스트 CSV. 이미지는 넣지 않음. 100 mL 기준 행은 값 비움(100 g 환산 안 함) |
| 섭취 계산 | `backend/app/services/meal_comparison.py` (기존 + 증분) | g은 초기 제공량이 있을 때만, 영양은 g + 100 g당 값이 있을 때만 |

## 4. 응답 검증 규칙 (`validate_reply`)
- JSON만 사용. 코드 펜스(```json)와 앞뒤 문장은 잘라 냄. JSON이 없으면 `invalid_json` / 거절 문구면 `refused` / "이미지를 볼 수 없다"면 `image_unsupported`.
- 음식 최대 8개. 중복 `temp_id`는 제외(`duplicate_id`). 접시·숟가락·사람 등은 제외(`not_food`).
- `bbox_normalized`는 0..1 범위 `[x,y,w,h]`만. 벗어나면 박스만 버리고 음식은 남김(경고).
- `confidence_label`은 `likely|uncertain` **단어로만** 보관. 확률로 쓰지 않음.
- 모델이 g·kcal 같은 숫자를 보내도 **버림**(`model_numbers_ignored`).
- `image_issues`에 사람·얼굴·문서·화면이 있으면 HUD에 "식판만 다시 찍기" 경고.

## 5. 영역 연결 규칙 (`link_regions`)
1. 모델 박스와 OpenCV 후보 영역의 IoU ≥ 0.1 또는 박스 중심이 영역 안 → 그 영역 사용 (`opencv_detected_via_vlm_bbox`). 한 영역은 음식 하나에만.
2. 박스가 없으면 위치 힌트(좌상·우하 등)가 정확히 하나의 남은 영역과 같을 때만 사용 (`opencv_detected_via_location_hint`). "가운데" 계열은 모호해서 사용 안 함.
3. 그래도 없으면 모델 박스를 **힌트 영역**으로 사용 (`vlm_bbox_hint`) + "정확한 윤곽 아님" 경고. 다른 음식 영역과 겹치면 경고.
4. 아무것도 없으면 영역 없음 → 분석에서 `unknown_reason: no_region_for_item` (PC 관리자 화면에서 박스 지정 가능).
5. 두 음식 영역이 겹치면(IoU > 0.25) 양쪽에 경고. **합치지 않음.**

## 6. 측정 불가로 표시하는 경우 (`unknown_reason`)
| 상황 | 결과 |
|---|---|
| 국·탕·찌개·죽 (분류 또는 이름 끝) | 비율 `null`, `liquid_food_area_not_reliable` — 위에서 본 면적은 거의 줄지 않음 |
| 흰 접시 위 흰 밥 (OpenCV 후보에 없음) | 모델 박스가 있으면 힌트 영역으로 측정 + 경고, 없으면 `no_region_for_item` |
| 접시와 같은 색·질감 | `no_food_detected_in_before_region` |
| 식후에 면적이 커짐 (음식 추가·이동·정렬 실패) | 비율 `null`, 경고 + HUD "식후 다시 찍기" |
| 정렬 실패 / 카메라 거리 변화 / 밝기 차 | 경고, `confidence: low`, HUD 재촬영 안내 |
| 초기 제공량 g 없음 | 비율만, g·kcal `null` (`initial_serving_grams_unknown`) |
| 영양 정확 일치 없음 | g까지만, kcal `null` (`no_verified_nutrition_reference`) |
| 가림(손·숟가락이 음식을 덮음) | **감지하지 못함** — 섭취량이 과대 추정될 수 있음. 알려진 한계 |
| 복합 음식(비빔밥 등) | 한 음식으로만 취급. 재료별 분리 없음 |

## 7. 기기 내장 모델 vs 외부 API
| | 기기 `LanguageModel` | 서버 공급자 (`FOOD_VISION_PROVIDER`) |
|---|---|---|
| 키 | 필요 없음(호스트 설정) | 서버 `.env`에만. `config.js`·AIX에 넣지 않음 |
| 모델 | 알 수 없음(문서가 공개 안 함) | 설정한 모델 |
| 이미지 지원 | **미확인** — 첫 질의로 판정 | 공급자 문서 기준. 이 PoC에서는 **미확인** |
| 비용 | Rokid 측 정책(미확인) | 호출당 과금(공급자 요금표 확인 필요). 1회 = 768 px JPEG 1장 + 약 1 KB 프롬프트 |
| 개인정보 | 사진이 Rokid 호스트 경로로 전송될 수 있음(경로 미확인) | 사진 사본이 공급자에게 전송됨. 공급자의 데이터 보관 조건 확인 필요 |
| 지연 | 측정 안 함 | 측정 안 함 |

## 8. 저장·보존
- 원본 사진: 서버 `UPLOAD_DIR/meals/<sid>/`(EXIF 제거 재인코딩), 기존 `MEAL_RETENTION_DAYS`·`scripts/purge_uploads.py` 정책 그대로. Git에 넣지 않음.
- `meal_recognitions`: 모델 응답 앞부분 최대 1000자와 검증 결과만 저장(이미지 없음). 세션 삭제 시 함께 삭제.
- 모델에 보내는 사본은 768 px, 메타데이터 없음. 저장하지 않음.

## 9. 앞으로 볼 것 (이번 범위 아님)
- 실시간 프레임 자동 분석: 지금은 **사용자가 찍은 정지 사진 1장**만 분석합니다. 카메라 미리보기 위 오버레이·연속 프레임은 공식 API 확인 후 검토.
- SAM 2 분할: 플러그인 자리는 있으나 이번 과업에서 설치·검증하지 않음.
