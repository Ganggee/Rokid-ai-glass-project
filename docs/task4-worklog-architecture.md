# Task 4 — 현장 음성·사진 업무일지 구조

> 핵심: **사진 + 말한 내용 → 초안 → 사람이 확인 → 저장.** 저장 버튼을 누르기 전에는 기록이 아닙니다.
> 업무일지는 사실 기록입니다. 말하지 않은 수치·장소·기기 상태·조치 완료 여부는 만들지 않습니다.

## 1. 흐름
```
[안경] 새 기록 ─ client_draft_id를 기기에 먼저 저장 ─▶ POST /worklogs (draft)
   ├─ 사진 찍기 (탭 1번 = 사진 1장, 최대 3장) ─▶ POST /worklogs/{id}/photos?captured_at=<기기 시각>
   │     서버: 디코딩 검사 → JPEG 재인코딩(EXIF/GPS 제거) → UPLOAD_DIR/worklogs/<id>/ (식단 사진과 분리)
   ├─ 음성 설명 (recognizeOnce) ─▶ "지금 인식된 음성: …" 확인 ─▶ 사용 / 다시 말하기 / 텍스트로 수정
   │     또는 텍스트 입력(textarea) / PC 관리자 입력
   │     ─▶ POST /transcribe-text {raw_transcript, edited_transcript, transcription_method}  (음성 파일은 보내지 않음)
   ├─ 템플릿 정리 / AI 정리 ─▶ POST /structure  (미리보기만, 저장 아님)
   ├─ 3–5단계 확인: 작업 정보 → 관찰 → (완료 조치) → (후속 조치) → (완료 여부 확인 필요)
   │     항목을 눌러 관찰/완료/후속/확인 필요로 옮기거나 삭제
   └─ "이 내용으로 저장할까요?" ─ 저장 ─ confirm key를 기기에 먼저 저장 ─▶ POST /confirm  (유일한 저장)
         응답 200이면 "서버 저장 완료 · ID · 시각 · 사진 n장", 응답 유실이면 "저장 여부 미확인" → 상태 확인
[PC]  /admin/worklogs: 검색, 상세(사진은 토큰으로 받아 표시), 수정(이력), 삭제, PC 입력, CSV/Excel/ZIP/PDF
```

## 2. 상태와 저장 규칙
| 상태 | 의미 | 목록에 보임 | 정리 |
|---|---|---|---|
| `draft` | 작성 중. **기록 아님** | `status=draft`로만 | `WORKLOG_DRAFT_TTL_HOURS`(24) 지나면 사진 포함 삭제. 취소 버튼 = 즉시 삭제 |
| `confirmed` | 사람이 확인한 기록. `version` 1부터 | 기본 목록 | 삭제 전까지 보관. 사진 파일은 `WORKLOG_PHOTO_RETENTION_DAYS`(14) 후 삭제(메타는 남음) |
| `deleted` | 숨김(소프트 삭제). 사진은 즉시 삭제 | `status=deleted`로만 | `WORKLOG_DELETED_KEEP_DAYS`(7) 후 완전 삭제. `hard=true`면 즉시 |

- **중복 방지**: 초안 생성은 `client_draft_id`, 저장은 `idempotency_key`로 멱등. 연타·재전송·응답 유실 후 재시도 = 1건. 같은 키에 다른 내용 = 409.
- **수정**: `PATCH /worklogs/{id}` + `base_version`(낙관적 잠금, 어긋나면 409 `VERSION_CONFLICT`). 변경 전·후는 `worklog_revisions`에 남음.
- **복구**: 기기 저널(`worklog.journal.v1`)에 초안 ID·저장 키·확인한 내용을 보관 → 앱 재시작 시 서버 상태를 물어 이어 감. 오프라인에서 쓴 텍스트는 기기에 남고, 서버가 돌아오면 "상태 확인"으로 다시 보냄. **사진은 오프라인 보관하지 않음**(메모리만, 재시도 버튼).

## 3. 구조화 (2단계)
| 단계 | 무엇 | AI 여부 |
|---|---|---|
| 1. 규칙 (`worklog_parser.py`, 항상) | 문장 나누기 → 각 절을 관찰 / 완료 / 후속 / 완료 여부 불명 / 맥락으로 분류, 한글 수량("두 개"→"2개") 정규화, 제품·작업 유형 키워드, 상태·요약 템플릿 | **AI 아님** |
| 2. 선택 AI (`worklog_llm.py`) | 1단계 결과를 다듬기(문구·묶기·요약). 서버 공급자(`WORKLOG_LLM_PROVIDER`) 또는 기기 `LanguageModel` 응답(`mode=device_llm`) | AI — 단, 아래 검사를 통과한 항목만 사용 |

분류 규칙(규칙·AI 공통):
- "필요·예정·내일·해야·요청" 등이 있으면 **후속 조치**. 절대 완료로 쓰지 않음.
- **완료는 사람만 표시합니다(기본 `WORKLOG_RULES_MARK_DONE=false`, 병합 전 재점검).** 조치 단어가 있는 절은 "센서 3개 교체했음"처럼 완료로 들려도 말한 그대로 **완료 여부 확인 필요**에 들어가고, 사람이 HUD(항목 → "완료로") 또는 관리자 화면에서 옮겨야 "완료 조치"가 됩니다. 독립 리뷰 5회 동안 규칙을 고쳐도 "센서 안 연결했음", "오연결했음", "50% 충전했음" 같은 표현이 계속 완료로 분류되어, 규칙이 완료를 단정하지 않게 했습니다.
- `WORKLOG_RULES_MARK_DONE=true`면 이전처럼 규칙이 완료를 표시합니다: 완료 어미가 조치 단어 바로 뒤에 붙고(교체함·교체는 했으나·세척 완료했습니다) 부정·실패·보류·시도·전언·부분·잘못·미-·조건·의도·질문 표현이 없을 때만. 알려진 위험: 목록에 없는 표현은 여전히 잘못 분류될 수 있음.
- 부정·실패·잘못된 결과("안 했음", "미연결됨", "잘못 연결됨")는 **관찰**(원문 그대로), 상태 "확인 필요".
- 장소·담당은 사람이 입력한 값만. 없으면 비우고 `uncertain_fields`에 "장소", "담당자".

AI 결과 검사(`worklog_llm.ground`):
- 항목의 숫자가 원문에 없으면 제거. 항목 단어의 70% 이상이 원문에 없으면 제거(`ungrounded_item_dropped`).
- AI가 "완료"로 쓴 항목은 원문의 같은 조치 단어가 들어간 절을 다시 확인 → '필요'면 후속으로, 완료 표현이 없으면 확인 필요로 옮김. 기본 설정(`WORKLOG_RULES_MARK_DONE=false`)에서는 AI의 완료 항목도 모두 확인 필요로 옮김.
- 제품명은 원문 또는 사람이 입력한 제품에 있을 때만. 장소·담당·날짜·사진은 AI 값을 쓰지 않음.
- JSON 아님·스키마 위반·근거 있는 항목 0개·시간 초과·키 없음 → 규칙 초안 그대로(경고 표시).

**무엇이 실제 AI인가**: 기본 설정(`WORKLOG_LLM_PROVIDER=none`)에서는 AI가 전혀 쓰이지 않습니다. 음성→텍스트는 기기의 음성 인식(STT)이고, 정리는 규칙입니다. AI 정리는 공급자를 설정했을 때만, 위 검사를 통과한 문구만 반영됩니다.

## 4. 사진
- 형식: JPEG/PNG/WEBP만(바이트를 실제로 디코딩해 확인). 크기 `WORKLOG_MAX_PHOTO_MB`(10), 개수 `WORKLOG_MAX_PHOTOS`(3).
- 같은 바이트 재업로드 → 새로 저장하지 않고 기존 사진 반환(`duplicate: true`).
- `captured_at`(기기 시각, 기기가 보낸 그대로)과 `uploaded_at`(서버 시각)을 따로 저장. 위치는 수집하지 않음.
- **사진 첨부 ≠ 사진 AI 분석.** 기본(`WORKLOG_VISION_PROVIDER=none`)은 첨부만 하며 HUD 확인 화면에 "사진 n 장 첨부 (AI 분석 안 함)"으로 표시.
- 사진 AI 분석은 사람이 "사진 AI 분석 후 정리"를 누를 때만(`structure`의 `analyze_photos: true`) 실행. 공급자: `mock`(데모 고정 응답) 또는 `food_vision`(FOOD_VISION_* 키 재사용, NOT VERIFIED).
- 결과는 `visual_observation_candidates`("[사진 1] 라벨: …", "제품명: …", "보이는 상태: …")에만 들어가고 음성 내용과 합치지 않음. 사람이 "관찰로" 옮긴 항목만 기록에 남고, 옮기지 않은 후보는 저장 시 버림. 사진 후보는 "완료/후속/불명확"으로 옮길 수 없음.
- 원인·완료 여부·라벨에 없는 수치는 필터로 제거. 사람이 민감 표시한 사진(`privacy_flag`)은 보내지 않음. 모델이 사람·문서가 보인다고 하면 후보 없이 경고만.
- 사진의 제품과 음성의 제품이 다르면 `photo_voice_mismatch` 경고(자동으로 바꾸지 않음). 분석 실패·미지원이어도 텍스트 일지는 그대로 저장 가능.
- 사진으로 결함·고장 원인을 판정하지 않음.
- 확정 기록의 사진도 "이 사진 제거"로 지울 수 있음(이력에 남음) — 얼굴·문서가 찍힌 경우.

## 5. 파일
| 영역 | 파일 |
|---|---|
| API | `backend/app/routers/worklogs.py`, `routers/admin_worklogs.py` |
| 서비스 | `services/worklog_service.py`, `worklog_parser.py`, `worklog_llm.py`, `worklog_export.py` |
| 스키마 | `schemas.py` (`Worklog*`), `models.py` v5 (`worklogs`, `worklog_photos`, `worklog_revisions`) |
| 안경 | `aiui-agent/pages/worklog/worklog.ink`, `lib/worklog-client.js`, `app.json`, `pages/index`, `lib/i18n.js` |
| 도구 | `scripts/purge_worklogs.py` |
| 테스트 | `backend/tests/test_worklogs.py`, `aiui-agent/tests/task4-scenarios.mjs` |

## 6. API 요약
`POST /api/v1/worklogs` · `PATCH /{id}/draft` · `POST /{id}/photos` · `GET|DELETE /{id}/photos/{pid}` · `POST /{id}/transcribe-text` ·
`POST /{id}/structure` · `POST /{id}/confirm` · `GET /worklogs?date_from=&date_to=&product=&work_type=&q=&status=` · `GET /{id}` ·
`PATCH /{id}` · `GET /{id}/revisions` · `DELETE /{id}` · `GET /export?format=csv|xlsx|zip|pdf` · `POST /purge?dry_run=` · `GET /capabilities`.
상세: `docs/api.md` "Field work log (Task 4)".

## 7. 범위 밖 (future scope)
- 다중 사용자·권한 분리(현재 토큰 1개, 1인 시험). 작성자는 가명 ID.
- 사진 기반 제품 후보(P3), 재고·식사 기록과 자동 연결(P3) — 사용자 동의·확인 설계 후.
- 음성 파일 저장(기본 저장 안 함). 저장하려면 별도 동의·보관 정책 필요.
