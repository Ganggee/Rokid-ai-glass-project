# API

Base: `http(s)://<host>:<port>` · OpenAPI UI: `/docs` · JSON spec: `/openapi.json`
Auth: every `/api/v1/*` call needs `Authorization: Bearer <API_TOKEN>`.

## Error schema
```json
{"error": {"code": "INSUFFICIENT_STOCK", "message": "Insufficient stock: 0 ea available, 1 requested.", "details": {"stock_qty": 0, "requested": 1}}}
```
| HTTP | code | 의미 |
|---|---|---|
| 401 | `UNAUTHORIZED` | 토큰 없음/불일치 |
| 422 | `VALIDATION_ERROR` | 요청 형식 오류 (`details.errors`) |
| 404 | `PRODUCT_NOT_FOUND`, `NOT_FOUND`, `ANALYSIS_NOT_FOUND` | 대상 없음 |
| 400 | `CONFIRMATION_REQUIRED` | `confirmed` ≠ true → **쓰기 없음** |
| 409 | `INSUFFICIENT_STOCK` | 음수 재고 방지 |
| 409 | `IDEMPOTENCY_KEY_REUSED` | 같은 키, 다른 내용 |
| 409 | `STOCK_CHANGED_SINCE_VIEW` | 실사 중 재고가 바뀜(`details.stock_qty` = 현재값) → **쓰기 없음**, 차이를 다시 확인 |
| 409 | `IMPORT_HAS_ERRORS`, `IMPORT_ALREADY_COMMITTED` | import 커밋 차단 |
| 409 | `BEFORE_PHOTO_REQUIRED`, `PHOTOS_REQUIRED` | 식사 단계 순서 |
| 413 / 415 | `PAYLOAD_TOO_LARGE` / `UNSUPPORTED_MEDIA_TYPE` | 업로드 제한 |

## Inventory (Task 1)
| Method | Path | 설명 |
|---|---|---|
| GET | `/health` | 공개. 상태·제품 수 |
| GET | `/api/v1/inventory/connection-check` | **인증 필요, 읽기 전용.** 안경 연결 배지용. 200이면 네트워크·TLS·토큰·SQLite 읽기가 모두 동작함. `{ok, server_time, version, products, excel_sync:{enabled, state, reason_text, pending_export, change_seq, exported_seq, content_not_preserved}}` (Task 1 P0-A, P1-B) |
| GET | `/api/v1/inventory/products?query=` | 이름/ID/별칭/분류/코드 검색 |
| GET | `/api/v1/inventory/products/{product_id}` | 단건 |
| POST | `/api/v1/inventory/use` | `{product_id, quantity, idempotency_key, confirmed, client_timestamp?, source?, note?}` → `{product, transaction, replayed}` |
| GET | `/api/v1/inventory/operations/{idempotency_key}` | `{applied, transaction, product}` — 네트워크 오류 후 재전송 대신 확인 |
| GET | `/api/v1/inventory/transactions?product_id=&limit=` | 이력(최신순) |
| POST | `/api/v1/inventory/resolve-code` | `{code, code_type: auto|qr|barcode}` → 정확 매칭만 |
| POST | `/api/v1/inventory/resolve-image` | 이미지(multipart `file` / `image/*` raw / `{image_base64}`) → `matched | candidates | unrecognized` + `evidence` |
| GET | `/api/v1/inventory/recognition-stats` | QR/바코드/OCR 결과 카운트(정확도 아님) |
| GET | `/api/v1/inventory/recognition-capabilities` | 사용 가능한 인식 단계: QR, OCR 설치 언어, Vision 공급자(none/mock/anthropic) (Task 1 P1-A) |
| POST | `/api/v1/inventory/recognition-feedback` | `{method: qr|barcode|ocr|vision|manual, outcome: selected|rejected|manual_fallback, product_id?}` — 통계 전용, 재고 변경 없음 (P1-A) |
| POST/GET | `/api/v1/inventory/device-reports` | 실기기 점검 증거 기록 `{kind, outcome: ok|fail|partial, client?, detail(≤4 KB)}` (P0-B) |
| POST | `/api/v1/inventory/diagnostics/photo` | 카메라 사진 형식·크기·디코딩 결과만 반환, **사진 저장 안 함** (P0-B) |
| POST | `/api/v1/inventory/stock-count` | 실사: `{product_id, counted_qty, expected_stock, idempotency_key, confirmed, note?}` → `{status: adjusted|no_change, diff, product, transaction, replayed}`. 차이를 `adjust`(source `stock_count`) 1건으로 기록, 차이 0이면 쓰기 없음. 실사 중 재고가 바뀌면 409 `STOCK_CHANGED_SINCE_VIEW` (P1-C) |
| PUT | `/api/v1/inventory/products/{id}/low-stock-threshold` | `{low_stock_threshold: int|null}` — 서버 전용(Excel 열 아님), 재고 변경 없음 (P1-C) |
| GET | `/api/v1/inventory/products/{id}/status` | `{product, low_stock, low_stock_threshold, expiry:{status: expired|expiring_soon|ok|none|unparsed, days_left, expiration_date}, lot_model}` (P1-C) |
| GET | `/api/v1/inventory/alerts` | `{low_stock[], expiry[], expiry_unparsed[], warning_days}` — `EXPIRY_WARNING_DAYS` 기본 60 (P1-C) |
| GET | `/api/v1/inventory/lots/{lot_no}` | 이 LOT를 가진 제품 행(제품당 LOT 1개 구조, LOT별 재고 없음) (P1-C) |
| GET | `/api/v1/inventory/report?days=30` | 거래 유형·출처별 건수, 실사 횟수, 알림 수, 인식 결과·사용자 선택 비율(**정확도 아님**) (P1-C) |
| POST | `/api/v1/inventory/parse-command` | `{text}` → `{intent, product, quantity, requires_confirmation}` — **쓰기 없음** |
| POST | `/api/v1/inventory/import/preview` | multipart `file`(.csv/.xlsx), `column_mapping`(JSON), `sheet` → 검증 결과 + `batch_id` |
| POST | `/api/v1/inventory/import/commit` | `{batch_id, mode: seed|adjust|metadata, skip_invalid_rows}` |

예:
```powershell
$h = @{ Authorization = "Bearer $env:API_TOKEN" }
Invoke-RestMethod http://127.0.0.1:8000/api/v1/inventory/products -Headers $h
$body = @{ product_id="CARE-SENS-AIR-SENSOR"; quantity=1; idempotency_key=[guid]::NewGuid().ToString(); confirmed=$true } | ConvertTo-Json
Invoke-RestMethod http://127.0.0.1:8000/api/v1/inventory/use -Method Post -Headers $h -ContentType 'application/json' -Body $body
```

## Meals (Task 2)
| Method | Path | 설명 |
|---|---|---|
| POST | `/api/v1/meals/sessions` | `{note?}` → `{session_id}` (201) |
| GET | `/api/v1/meals/sessions` | 최근 세션 |
| GET | `/api/v1/meals/vision-capabilities` | 음식명 인식 순서(`on_device_vlm → external_vlm → manual`), 서버 공급자 상태(`ai_server: ON|OFF`, mock이면 `is_demo`), 기기에 보낼 `prompt`(`food-v1`) (Task 2) |
| POST | `/api/v1/meals/{id}/photos/before?vision_image=1` | 사진 → `detected_regions[]`(라벨 없음), `label_options[]`. `vision_image=1`이면 기기 LanguageModel용 축소 JPEG(최대 768 px, 메타데이터 없음) `vision_image{mime_type,width,height,bytes,base64}` 추가 |
| POST | `/api/v1/meals/{id}/recognize-foods` | `{source: on_device_vlm|external_vlm|auto, raw_text?, device_status?, latency_ms?, model?, fallback_external=true}` → `{recognition_id, status, recognition_source: on_device_vlm|external_vlm|demo|manual, ai_mode: AI_ON|AI_DEMO|AI_OFF_MANUAL, foods[], dropped[], image_issues[], warnings[], unlabeled_regions[], attempts[], label_options[]}`. **items를 쓰지 않음**(HUD 확인 후 `/items`). 식전 사진 없으면 409 (Task 2) |
| GET | `/api/v1/meals/{id}/recognitions` | 인식 시도 이력(상태·출처·지연) |
| POST | `/api/v1/meals/{id}/photos/after` | 식전 사진 필요 |
| GET | `/api/v1/meals/{id}/photos/{before|after}` | 인증 필요, `no-store` |
| GET | `/api/v1/meals/{id}` | 상태, 사진 메타, items, 최신 분석 |
| POST | `/api/v1/meals/{id}/items` | `{items:[{label, nutrition_ref_id?, initial_serving_grams?, serving_source?: user|demo_assumption, before_region?, after_region?, recognition_source?, ai_label?, region_source?, recognition_id?}]}` (전체 교체; Task 2 필드는 선택) |
| POST | `/api/v1/meals/{id}/analyze` | `{method: auto|manual|model}` |
| GET | `/api/v1/meals/{id}/results` | 최신 분석 |
| DELETE | `/api/v1/meals/{id}` | 세션·사진 삭제 |
| GET | `/api/v1/nutrition/search?q=&remote=` | 로컬 참조(100g당) + 선택 MFDS(미검증) |
| GET | `/api/v1/nutrition/references`, `/capabilities` | 참조 목록, OCR/모델/MFDS 상태 |
| GET | `/admin/meals` | PC 관리자 화면(수동 박스, 수동 업로드) |

Region: `{"type":"bbox","x":..,"y":..,"w":..,"h":..}` 또는 `{"type":"polygon","points":[[x,y],...]}` — 원본 사진 픽셀 좌표.

`recognize-foods`의 `foods[]`: `temp_id, label_ko, alternatives[≤3], location_hint, bbox_normalized[x,y,w,h]|null, confidence_label: likely|uncertain`(확률 아님)`, evidence, nutrition{exact_ref_id, exact_name, candidates[]}, region, region_id, region_source: opencv_detected_via_vlm_bbox|opencv_detected_via_location_hint|vlm_bbox_hint|none, warnings[]`. `status`: `ok|no_food|invalid_json|refused|image_unsupported|model_unavailable|timeout|prompt_error|provider_error|disabled`.

`analyze` 응답 `foods[]` 필드 (Task 2 추가: `food_name, recognition_source, ai_label, region_source, before_area, after_area, liquid_food, unknown_reason`): `label, before_mask_area_px, after_mask_area_px, estimated_remaining_ratio, estimated_consumed_ratio, initial_serving_grams|null, estimated_consumed_grams|null, kcal|null, carbs_g|null, protein_g|null, fat_g|null, source, nutrition_ref_id, assumptions[], warnings[], analysis_method, is_demo`.
최상위: `analysis_id, analysis_method, requested_method, model_plugin, is_demo, confidence(low|medium), alignment, image_quality, warnings[], totals, totals_complete, disclaimer`.

## Schema (SQLite)
`products`, `product_codes`, `inventory_transactions`(append-only), `import_batches`, `recognition_events`, `meal_sessions`, `meal_images`, `meal_items`, `nutrition_references`, `meal_analyses`, `api_logs` — 정의: `backend/app/models.py`.

## Meal diary (iteration 2)
| Method | Path | 설명 |
|---|---|---|
| POST | `/api/v1/meal-logs/parse-command` | `{text, now?}` → `{intent: record|view|read|confirm|cancel|unknown, date, date_status: ok|ask|future|out_of_range|missing, meal_type, items[] (영양 미리보기), questions[], warnings[], requires_confirmation}` — **쓰기 없음**. 날짜는 이 시점에 확정 |
| POST | `/api/v1/meal-logs` | `{log_date, meal_type, items:[{food_name, nutrition_ref_id?, quantity?, unit?, grams?}], idempotency_key, confirmed, source?, utterance?}` → `{log, replayed}`. 영양값은 서버가 재계산 후 **스냅숏** 저장. 미래 날짜 422 `FUTURE_DATE`, 365일 초과 422 `DATE_OUT_OF_RANGE` |
| POST | `/api/v1/meal-logs/from-session/{session_id}` | `{meal_type, log_date?, confirmed}` — 최신 분석 결과를 기록(분석당 1건, 재호출 `replayed`) |
| GET | `/api/v1/meal-logs?date=&meal_type=` | 해당 날짜 기록(삭제 제외) |
| GET | `/api/v1/meal-logs/summary?date=&meal_type=` | 합계, `totals_complete`, `has_demo`, `is_estimate`, `display_lines[]`, `speech_text`(≤150자·≤3문장, 미상·추정·DEMO 표기) |
| GET | `/api/v1/meal-logs/{id}` | 단건 |
| DELETE | `/api/v1/meal-logs/{id}?confirmed=true` | soft delete(`deleted_at`). 음성 삭제 없음 |

g 규칙(영양값은 항상 기준표 값이므로 kcal은 항상 `is_estimate=true`, 화면·`speech_text`에 '추정'): 말한 g → `stated`; 단위를 말하지 않았거나 단위가 기준표 `serving_unit`(음식=`인분`)과 같으면 수량×1회 제공량 → `serving_size`(추정); 그 외(예: '공기', '개') → g/kcal `null` + `null_reason`. 기준량이 100 mL인 음식은 1인분을 `volume_ml`(mL)로만 보여 주고 g·kcal은 `null`(`null_reason=volume_basis`). mL를 g로 바꾸지 않습니다.

## Inventory ↔ Excel sync (iteration 2)
| Method | Path | 설명 |
|---|---|---|
| POST | `/api/v1/inventory/excel-sync` | `{dry_run: true}`(기본) = 병합 계획 미리보기만. `{dry_run: false, confirmed: true}` = 외부 수정 3-way 병합 + 현재 재고 내보내기. `confirmed` 없으면 400. 미설정이면 409 `EXCEL_SYNC_DISABLED` |
| GET | `/api/v1/inventory/excel-sync/status` | 경로, `state`, `reason_text`(사람이 읽는 한 문장), `pending_export`, `change_seq/exported_seq`, 마지막 export/결과, 잠금 파일(Excel `~$`, LibreOffice `.~lock.#`)·충돌 사본, `cas_mode`(link/replace), 최근 이벤트. Task 1 P1-B: `indicators{locked, export_pending, seconds_since_last_export_while_pending, conflicts, merged_both_sides, invalid_rows, formula_rows, conflict_copies, content_not_preserved}`, `notice{at, backup, found[]}`, `notice_text`. 미리보기(`dry_run`) 응답에는 `not_preserved_on_export[]` |
| POST | `/api/v1/inventory/excel-sync/acknowledge-notice` | "유지되지 않은 내용" 알림 지우기(백업 파일은 유지). `{acknowledged}` (Task 1 P1-B) |
| POST | `/api/v1/inventory/excel-sync/resolve` | `{action: discard_file \| apply_file_values, dry_run?, confirmed}` — `blocked`/`needs_review`일 때 명시적 해결. discard_file = 파일 백업(`data/excel_backups/`) 후 DB 값으로 다시 내보내기. apply_file_values = 파일의 유효 행을 절대값으로 보고 `adjust` 기록 후 내보내기(`dry_run:true`로 미리보기). `confirmed` 없으면 400 |

`status` 응답(GET)에는 `state`(`ok` | `ok_with_rejected_rows` | `needs_review` | `blocked` | `error` | `pending_locked` | `waiting` | `disabled`), `last_error`, `stored`(동기화 테이블 행 수)가 있습니다. 실패한 상태에서 `ok`/`up_to_date`를 표시하지 않습니다.

자동 반영(`INVENTORY_XLSX_AUTO_APPLY=true`, 기본값)은 **안전한 변경만** 적용합니다: 알려진 export_id 기준(baseline)이 있고 conflict·invalid 행이 없을 때. 하나라도 있으면 `needs_review` — 아무것도 반영하지 않고, 파일을 덮어쓰지 않으며(사람의 수정이 보존됨), DB 변경은 pending export로 쌓였다가 파일이 고쳐지거나 `/admin/inventory-sync`에서 Apply하면 즉시 내보냅니다. 수동 Apply(`dry_run=false, confirmed=true`)는 유효한 행만 반영하고 거부된 행(바코드/QR 중복, DB 제약 위반 등)은 `plan.invalid`로 보고한 뒤 내보내기를 계속합니다. 서로 독립인 두 재고 차분을 더하는 `merge_delta`는 `plan.merges`(양쪽 보존)로 분류되며 conflict가 아닙니다.

관리 화면: `GET /admin/inventory-sync` (토큰 입력 방식은 `/admin/meals`와 같음; 미리보기, invalid/conflict 목록, Apply 버튼, 최근 이벤트).

`status` 값: `exported`, `merged_and_exported`, `up_to_date`, `pending_locked`, `needs_review`, `error`, `blocked`(export_id 미상 — 파일 덮어쓰지 않음), `deferred_locked_by_excel`, `deferred_unstable`, `deferred_unreadable`, `deferred_changed`(쓰는 순간 사람이 저장 — 사람의 저장본 유지, 다음 poll에 병합), `external_changes_pending_confirmation`, `preview`.

보관: 병합 기준 스냅숏은 최근 50회 또는 최근 90일(최대 5000 + 하루 1개, zlib 압축) 중 넓은 쪽 + 현재 파일의 export_id.

## Nutrition (iteration 2 changes)
- 응답 행에 `verification`(`official_file_import` > `mirror_cross_checked` > `single_mirror` > `web_transcribed` > `demo_mock`), `serving_size_g`, `serving_unit`, `basis`, `source_url`, `retrieved_at`.
- 자동 매칭은 이름/별칭 **정확 일치**만. 부분 일치와 일반어 별칭(`suggest_aliases`, 예: 된장국→호박된장국, 계란→달걀(생것))은 `candidates`로만 제공.
- 행 필드 추가: `serving_size_ml`(100 mL 기준 음식), `micro_verification`(당류·나트륨 검증 등급), `verification=legacy_api`(iteration 1 DB의 비DEMO 행).

## Field work log (Task 4)
모두 `Authorization: Bearer <API_TOKEN>` 필요. **미리보기(`/structure`)와 확정(`/confirm`)은 분리** — confirm 전에는 기록이 아님.

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/v1/worklogs/capabilities` | 규칙 정리(항상), AI 공급자 상태, 사진 한도, 보관 정책, `audio_stored:false`, `location_collected:false` |
| POST | `/api/v1/worklogs` | 초안 `{client_draft_id?, work_date?, location_text?, assignee_text?, products_text?}` → 201. 같은 `client_draft_id` 재시도 = 같은 초안(`replayed`) |
| PATCH | `/api/v1/worklogs/{id}/draft` | 초안의 날짜·장소·담당·제품 수정 |
| POST | `/api/v1/worklogs/{id}/photos?captured_at=&source=glasses|admin` | 이미지(multipart `file` / raw `image/*` / JSON base64). JPEG/PNG/WEBP 디코딩 검사, EXIF/GPS 제거, 최대 `WORKLOG_MAX_PHOTOS`(409 `TOO_MANY_PHOTOS`), 같은 바이트 = `duplicate:true`. 초안만(409 `WORKLOG_NOT_DRAFT`) |
| GET | `/api/v1/worklogs/{id}/photos/{pid}` | 인증된 사진, `no-store` |
| DELETE | `/api/v1/worklogs/{id}/photos/{pid}` | 초안: 바로 삭제. 확정 기록: `{confirmed:true, reason}` 필요, 이력 기록 |
| POST | `/api/v1/worklogs/{id}/transcribe-text` | `{raw_transcript, edited_transcript?, transcription_method: device_stt|typed_hud|typed_admin}` (≤2000자, 빈 값 422 `TRANSCRIPT_REQUIRED`) |
| POST | `/api/v1/worklogs/{id}/structure` | `{mode: rules|llm|auto|device_llm, llm_text?}` → `preview{work_date, work_type, product_candidates, location, assignee, context[], observations[], actions_completed[], follow_up_actions[], actions_unclear[], status, summary, uncertain_fields[], photo_ids[], visual_observation_candidates[], is_demo, structure_source, warnings[]}`. 저장 아님 |
| POST | `/api/v1/worklogs/{id}/confirm` | `{idempotency_key, confirmed:true, structured}` → 확정(v1). 같은 키·같은 내용 = `replayed`, 같은 키·다른 내용 409 `IDEMPOTENCY_KEY_REUSED`, 다른 키 409 `WORKLOG_ALREADY_CONFIRMED`. 원문 없으면 422 |
| GET | `/api/v1/worklogs?date_from=&date_to=&product=&work_type=&q=&status=confirmed|draft|deleted&limit=` | 목록 |
| GET | `/api/v1/worklogs/{id}` | 상세(원문·수정본·구조화·사진 메타·이력 수) |
| PATCH | `/api/v1/worklogs/{id}` | `{base_version, confirmed:true, changes{...}, edited_transcript?, note?}` → version+1, 이력. 어긋나면 409 `VERSION_CONFLICT` |
| GET | `/api/v1/worklogs/{id}/revisions` | 변경 이력(confirm / patch / photo_removed / delete) |
| DELETE | `/api/v1/worklogs/{id}` | `{confirmed:true, hard?:false, reason?}` — 기본 소프트 삭제(사진 즉시 삭제, `WORKLOG_DELETED_KEEP_DAYS` 후 완전 삭제), `hard:true` 즉시. 초안은 항상 완전 삭제 |
| GET | `/api/v1/worklogs/export?format=csv|xlsx|zip|pdf&date_from=&date_to=&product=&work_type=&include_photos=` | 확정 기록만. CSV UTF-8 BOM, `= + - @ TAB CR`로 시작하는 칸은 `'` 접두(수식 주입 방지). ZIP = CSV + XLSX + photos/. PDF는 reportlab 있을 때(없으면 501 `PDF_UNAVAILABLE`) |
| POST | `/api/v1/worklogs/purge?dry_run=true` | 보관 정책 적용(만료 초안, 오래된 사진 파일, 삭제 보관기간 지난 기록) |
| GET | `/admin/worklogs` | PC 관리자 화면(HTML만, 데이터 없음) |


## Device user guide RAG (Task 3)
모두 Bearer 토큰 필요. 질문 원문은 저장하지 않음(`guide_queries`에 해시·결과·request_id만).

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/v1/guides/health` | 검색 가능 문서 수, 실제(비 DEMO) 승인 문서 수, 청크·격리 청크 수, 검색 방식(keyword-bm25), LLM 상태, OCR 여부 |
| GET | `/api/v1/guides/products` | 제품 목록 + `has_approved_manual`, `is_demo`, 활성 문서 |
| GET | `/api/v1/guides/manuals?product_id=&include_inactive=` | 문서·버전·승인·활성·페이지·누락 페이지(파일 경로 없음) |
| POST | `/api/v1/guides/search` | `{question, product_id, model?, manual_version?, limit≤20}` → 관련 청크 + `citations[{document_id, title, version, page, section, excerpt}]` |
| POST | `/api/v1/guides/ask` | `{question, product_id?, model?, manual_version?, use_llm=true}` → `{request_id, answerable, reason, answer, steps[{order, title, body, citations[]}], safety_notes[{text, citation}], citations[], other_sources[], model_used: extractive|llm:<provider>, is_demo, verified_manual, product, product_candidates[], disclaimer}`. `reason`: `ok | product_required | model_ambiguous | product_mismatch | unknown_product | no_approved_manual | not_in_manual | out_of_scope_medical | unsafe_request` |
| GET | `/api/v1/guides/manuals/{document_id}/pages/{page}` | 인용된 페이지의 색인 텍스트(격리 청크 표시) |
| GET | `/api/v1/guides/compare?from_id=&to_id=` | 같은 제품·모델 두 버전의 절별 줄 차이(다른 제품이면 422) |

등록·승인: `python scripts/import_manuals.py --demo | --manifest <csv> [--ocr] | --list | --approve <id> | --reject <id> | --deactivate <id>` (양식 `docs/task3-manual-input-template.csv`).

## LLM AI agent (/api/v1/agent)
모두 Bearer 토큰 필요. 모델(`LLM_PROVIDER`/`LLM_MODEL`, 키는 서버 `.env`만)이 발화를 이해해 **등록된 도구만** 고르고, 서버가 인자를 다시 검증한다.
업무 결과는 HTTP 200 + `status` ∈ `success | clarification_required | confirmation_required | action_required | cancelled | error`.
HTTP 오류는 요청 자체 문제: 401 토큰, 409 같은 `request_id` 처리 중, 413/415/422 잘못된 입력.

| Method | Path | 설명 |
|---|---|---|
| POST | `/api/v1/agent/chat` | `{session_id, request_id?, input_type: voice|text, message, stt_status: ok|empty|error|unavailable|timeout, stt_error?, confirmation_id?}`. STT 실패는 모델을 부르지 않고 `STT_*` 오류. 같은 `request_id` 재전송 = 저장된 응답(`replayed:true`) |
| POST | `/api/v1/agent/media` | `action_required`의 촬영 결과. multipart(`file`) / urlencoded / JSON(`image_base64`) + `session_id, purpose(inventory_qr|product_photo|meal_before|meal_after|worklog_photo), action_id?, code?`(기기에서 읽은 QR). 오류: `QR_NOT_READ`, `QR_UNREGISTERED`, `PRODUCT_NOT_IDENTIFIED`, `ACTION_MISMATCH` |
| POST | `/api/v1/agent/confirm` | `{session_id, confirmation_id, request_id?}` → 고정된 내용으로 1회 실행(재고는 이 시점에 다시 검사). 재호출 = 첫 결과(`replayed_execution:true`). `CONFIRMATION_EXPIRED / NOT_FOUND / NOT_PENDING`, `INSUFFICIENT_STOCK` |
| POST | `/api/v1/agent/cancel` | `{session_id, confirmation_id?}` → 대기 중 확인·촬영 요청 취소, 데이터 변경 없음 |
| GET | `/api/v1/agent/session/{id}` | 세션 상태(최근 제품, 초안, 대기 확인; 발화 원문 없음) |
| GET | `/api/v1/agent/status` | 공급자/모델/설정 상태(`BLOCKED: GEMINI_API_KEY REQUIRED` 등, 키는 절대 미포함), 도구 목록 |

응답 공통 필드: `message`, `confirmation{id, action, summary, expires_at, ...}`, `action{type: capture_image, purpose, action_id, camera_mode, hint}`,
`clarification{question, options[]}`, `result`, `error{code, message, retryable}`, `is_demo`, `llm{provider, model, live, calls, input_tokens, output_tokens, thinking_tokens, latency_ms}`,
`tools[{name, status}]`, `latency_ms`, `fallback`. `llm.live=false`(mock)면 항상 `is_demo=true`. 요청 로그(`agent_turns`)에는 발화 원문을 저장하지 않는다.
