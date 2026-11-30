# Task 3 결과 — 의료기기 사용가이드 RAG (2026-11-28, 개발 샌드박스)

브랜치 `feature/task3-medical-device-rag` — Task 4 브랜치(d21aeb0) 위에 쌓음. 증거: `UNIT PASS` · `API E2E PASS` · `AIUI HARNESS PASS`(공식 bench 로더·validator + 실제 서버, STT/TTS mock) · `SIMULATOR PASS` · `RV101 PASS` · `NOT VERIFIED`.

## 테스트 실행 기록 (이번에 새로 실행한 로그 기준)
| 시점 | pytest | AIUI 하네스 (`--with-server`) |
|---|---|---|
| Task 4 브랜치 d21aeb0 (시작점) | 319 passed | 58/58 |
| Task 3 완료 | **342 passed** (`test_guides.py` 23개) | **63/63** (+5 TASK3) |

> **정정 (병합 전 재점검 TEST-01):** 위 342는 샌드박스 결과입니다. 같은 커밋(c197642)의 GitHub CI는 **339 passed + 3 skipped**였습니다. 건너뛴 3개: `test_v2_database_is_migrated_additively`(CI가 depth 1로 checkout → git 이력 없음), `test_korean_label_ocr_when_kor_installed`(CI에 tesseract kor 없음), `test_guides.py` 스캔 PDF OCR(pdf2image·poppler 없음). CI에 이력·kor·poppler·pdf2image를 설치해 지금은 건너뛰는 테스트가 없습니다. 현재 수치는 `docs/review/pre-merge-final-review.md`.

기존 재고·식사 분석·식사 일지·업무일지 시나리오 모두 통과(변경 없음).

## 공식 문서 상태
| 제품 | 승인 문서 | 답변 |
|---|---|---|
| 하이카디 M350 | **없음** | `no_approved_manual` ("승인된 문서 없음") |
| 케어센스 에어 | **없음** | `no_approved_manual` |
| 닥터눈 | **없음** | `no_approved_manual` |
| DEMO 가상 장치 X100 / Y200 | DEMO fixture | 답변(모두 `is_demo: true`, `verified_manual: false`) |

## 시험 항목별
| 항목 | 결과 | 증거 |
|---|---|---|
| 페이지 보존·머리말/꼬리말·쪽번호 제거·절 단위 청크 | 동작 | UNIT PASS |
| 파일 중복(같은 SHA) → 1건 | 동작 | UNIT PASS |
| 문서 교체(새 판 활성, 이전 판 보존·비활성, 오래된 판은 활성화 안 됨) → 답변에 이전 판 섞이지 않음 | 동작 | API E2E PASS |
| 누락 페이지 기록 / 텍스트 없는 PDF = `ocr_required`(등록 성공 아님) / OCR 선택 | 동작 | UNIT PASS (생성 PDF) |
| 제품 A·B 문서 섞이지 않음, 선택 제품과 질문 제품 불일치 → 선택 요청 | 동작 | API E2E PASS, AIUI HARNESS PASS |
| 모호한 계열명("하이카디") → 모델 확인 | 동작 | API E2E PASS |
| 출처 없는 질문 → `not_in_manual`, 단계 0개 | 동작 | API E2E PASS, AIUI HARNESS PASS |
| 의료 질문 / 경고 무시 요청 → 범위 밖 / 안내 거절(경고 원문은 표시) | 동작 | API E2E PASS |
| 경고 원문 유지, 질문 관련 경고 먼저 | 동작 | UNIT PASS, AIUI HARNESS PASS (변이 검사: 경고 숨기면 실패) |
| 충돌 문서(같은 제품 두 문서) → 한 문서로 답, 다른 문서 경고 | 동작 | API E2E PASS |
| 지시 삽입 문구 → 청크 격리, 답변에 안 나옴 | 동작 | UNIT PASS |
| LLM 미설정 → 추출형 / 잘못된 JSON·근거 없는 단계 → 추출형 폴백 / 외부 공급자는 승인 플래그 없으면 차단 / 네트워크 장애 폴백 | 동작 | API E2E PASS (mock·가짜 서버) |
| 질문 원문 미저장(해시만), 토큰 필요 | 동작 | API E2E PASS |
| 페이지 보기, 버전 비교(X100 v1.0→v1.1 "3초간"→"5초간") | 동작 | API E2E PASS |
| E2E: 제품 → 음성 질문 → 검색 → 페이지 근거 → 단계 화면 → 다음 → 다시 읽기(TTS) → 출처 → 이전 | 동작 | AIUI HARNESS PASS |
| 오프라인 → "서버 연결 안 됨", 가짜 답 없음 | 동작 | AIUI HARNESS PASS |

## 미완료 / NOT VERIFIED
- **P1-1 실제 승인 매뉴얼 인덱싱·모델별 검색 검증**: 문서 미제공으로 미실행.
- **P1-2 임베딩 재순위화**: 미구현(이 환경에 모델·네트워크 없음). 검색은 BM25 키워드만. 버전 비교·페이지 보기는 구현.
- **P2 카메라 제품 식별·사내 권한 관리**: 미착수(승인 전 적용 금지).
- RV101/Simulator: 한국어 STT·TTS, HUD 표시·포커스·뒤로 키 — `docs/task3-device-test.md` G1–G14.
- 실제 LLM 공급자 호출.
- 실제 PDF(표·다단·이미지 캡션)의 추출 품질: 생성 PDF로만 시험.
