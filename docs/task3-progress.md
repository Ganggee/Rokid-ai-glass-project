# Task 3 — 의료기기 사용가이드 RAG: 진행 기록

브랜치 `feature/task3-medical-device-rag` — Task 4 브랜치(d21aeb0) 위에 쌓음(홈 메뉴·스키마 번호 충돌 방지). 병합 순서 #2 → #3 → #4 → 이 PR.
증거 분류: `UNIT PASS` · `API E2E PASS` · `AIUI HARNESS PASS` · `SIMULATOR PASS` · `RV101 PASS` · `NOT VERIFIED`.

## 문서 준비 상태 (2026-11-28 확인)
- 저장소·작업 환경에 **공식 매뉴얼 PDF 없음**(하이카디 M350 / 케어센스 에어 / 닥터눈). 만들거나 웹에서 가져오지 않음.
- 그래서 실제 제품 질문은 모두 `no_approved_manual`("승인된 문서 없음"). RAG 로직은 DEMO 가상 장치(X100, Y200) 문서로만 검증.
- 사용자 제공 양식: `docs/task3-manual-input-template.csv`.

## 기준선
- Task 4 브랜치 d21aeb0: pytest 319 passed, AIUI 하네스 58/58

## 상태표
| 단계 | 항목 | 상태 | 커밋 | 증거 |
|---|---|---|---|---|
| P0-1 | schema v6(manual_documents / manual_chunks / manual_ingest_events / guide_queries, additive) | 완료 | 07dff40 | UNIT PASS |
| P0-1 | 인덱서: PDF(pypdf)·텍스트, 페이지 보존, 머리말/꼬리말·쪽번호 제거, 장/절·페이지 경계 청크, 중복(SHA) 1건, 새 버전 교체(이전본 보존·비활성), 오래된 판 비활성, 누락 페이지 기록, 텍스트 없는 PDF = ocr_required(성공 처리 안 함), 선택 OCR, 지시문 격리 | 완료 | 07dff40 | UNIT PASS `test_guides.py` |
| P0-1 | 검색: 제품·모델·버전 필터 후 키워드/BM25(조사 제거 + 한글 2-gram), 문서명·버전·페이지·발췌 반환 | 완료 | 07dff40 | API E2E PASS |
| P0-2 | 답변: 제품 확인(모호/불일치/미선택), 범위 밖(의료·위험 요청), 승인 문서 없음, 매뉴얼에 없음, 추출형 단계(매뉴얼 문장 그대로 + 페이지), 경고문 원문 유지, 충돌 문서 경고(한 문서만 사용), 선택 LLM(근거 검사·폴백·외부 전송 승인 필요) | 완료 | 07dff40 | API E2E PASS + 변이 검사 |
| P0-3 | AIUI 가이드 화면: 제품 선택(승인 문서 없음 표시) → 음성/텍스트 질문 → 검색 중 → 경고 먼저(질문 관련 경고 우선, 원문 그대로) → 단계별 1화면 + 문서명·버전·페이지 → 다음/이전/다시 읽기(TTS)/출처/제품 변경, 제품 확인·불일치 시 후보 선택, 오프라인 표시. 홈 메뉴 추가(기존 4개 유지) | 완료 | 26a6a11 | AIUI HARNESS PASS (TASK3 ×5, 변이 검사) · RV101 **NOT VERIFIED** |
| P1-1 | 실제 승인 매뉴얼 인덱싱·모델별 검색 검증 | **미실행 — 문서 미제공** (양식 `docs/task3-manual-input-template.csv`) | | — |
| P1-2 | 페이지 보기(`/manuals/{id}/pages/{n}`), 같은 제품 버전 비교(`/compare`) | 완료 | f17627d | API E2E PASS |
| P1-2 | 임베딩 재순위화 | 미구현 (모델·네트워크 없음, BM25만) | | — |
| P2 | 카메라 제품 식별, 사내 문서 권한 관리 | 미착수 (승인 전 적용 금지) | | — |
| 문서 | task3-rag-architecture / manual-input-template / device-test / rag-results, api.md, architecture.md, README, AGENTS.md, .env.example | 완료 | f17627d | — |

## 작업 후 (새로 실행)
- pytest **342 passed** (+23 `test_guides.py`), AIUI 하네스 **63/63** (+5 TASK3)

> **정정 (병합 전 재점검 TEST-01):** 위 342는 샌드박스 결과입니다. 같은 커밋(c197642)의 GitHub CI는 **339 passed + 3 skipped**였습니다. 건너뛴 3개: `test_v2_database_is_migrated_additively`(CI가 depth 1로 checkout → git 이력 없음), `test_korean_label_ocr_when_kor_installed`(CI에 tesseract kor 없음), `test_guides.py` 스캔 PDF OCR(pdf2image·poppler 없음). CI에 이력·kor·poppler·pdf2image를 설치해 지금은 건너뛰는 테스트가 없습니다. 현재 수치는 `docs/review/pre-merge-final-review.md`.

## 실기기 결과
(아직 없음 — `docs/task3-device-test.md` G1–G14)
