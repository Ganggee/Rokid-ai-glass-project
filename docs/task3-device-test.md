# Task 3 — 실기기(RV101) / Simulator 확인 절차 (의료기기 사용가이드)

> 모든 항목 **NOT VERIFIED**. 하네스·CI 통과는 안경 실동작이 아닙니다.
> 실제 제품 답변 확인은 승인된 공식 매뉴얼을 등록한 뒤에만 가능합니다(1절). 그 전에는 DEMO X100/Y200으로만 시험합니다.

## 0. 준비
```powershell
python scripts/import_manuals.py --demo                                   # DEMO 가상 장치 문서
python scripts/import_manuals.py --manifest private\manuals\manifest.csv  # 승인된 실제 문서(있을 때)
python scripts/import_manuals.py --list
python -m uvicorn backend.app.main:create_app --factory --host 0.0.0.0 --port 8000
```
안경 배포: `python scripts/configure_agent.py --base-url https://<서버> --token <토큰>` → AIUI Studio Import(`aiui-agent/`) → Device Simulation Preview → Build & Review → Package AIX → Hi Rokid → Settings → Developer → Update glasses resource package.

## 1. 실제 매뉴얼 등록 (사용자 작업)
1. `docs/task3-manual-input-template.csv`를 `private/manuals/manifest.csv`로 복사, PDF를 `private/manuals/<제품>/`에 둠(Git에 올리지 않음).
2. 제목·버전·개정일은 **문서 표지에 적힌 그대로**. 처음에는 `approval_status=pending`.
   `model`은 카탈로그 모델과 같아야 합니다(HICARDI-M350=`M350`, CARESENS-AIR=`CareSens Air`, DR-NOON=`Dr.Noon`; 대소문자·공백·`-`는 무시).
   다른 모델이면 `MODEL_MISMATCH`로 거부됩니다 — 모델마다 `backend/app/services/guide_search.py` `CATALOG`에 별도 product_id를 먼저 추가하세요.
3-1. 승인 전에 추출 확인: `python scripts/verify_manual.py --pdf <파일> --expect-model <모델> --expect-version <판> --expect <페이지별 확인 문구.csv>`.
   표·다단·그림 페이지는 `layout_flags`로 표시되고, 그 페이지를 인용한 답변에는 "인쇄본 확인" 경고가 붙습니다.
3. `--manifest`로 등록 → `--list`로 페이지 수·누락 페이지·`ocr_required` 확인. 스캔본이면 `--ocr` 재시도 후 결과 원문 검토.
4. 내용 검토 후 `python scripts/import_manuals.py --approve <document_id>`. 승인 전에는 답변에 쓰이지 않음.

## 2. 체크리스트
| # | 항목 | 기대 결과 | Simulator | RV101 |
|---|---|---|---|---|
| G1 | 홈 메뉴 | 재고·식사 분석·식사 일지·의료기기 사용가이드·현장 업무일지 모두 열림 | | |
| G2 | 제품 목록 | 승인 문서 없는 제품은 "승인된 문서 없음", DEMO는 "DEMO" 표시 | | |
| G3 | 한국어 음성 질문 | "연결이 안 될 때 어디부터 점검해?" 인식 원문이 맞는지 | | |
| G4 | 답변 표시 | 1화면에 단계 1개 + "출처: 문서명 v버전 p.페이지". 긴 원문 전체를 띄우지 않음 | | |
| G5 | 단계 이동 | 버튼/음성 "다음", "이전", 첫·마지막 단계 안내 | | |
| G6 | 다시 읽기 | "이 단계 다시 알려줘" → TTS(한국어 발음), 불가 시 화면 문구 | | |
| G7 | 출처 | "어떤 매뉴얼의 몇 페이지야?" → 문서명·버전·페이지·발췌 | | |
| G8 | 경고 | 경고/주의 문구가 단계보다 먼저, 원문 그대로 | | |
| G9 | 제품 모호/불일치 | "하이카디 연결 방법"(모델 없음) → 모델 확인, X100 선택 중 Y200 질문 → 섞지 않고 선택 요청 | | |
| G10 | 문서 없는 질문 | "펌웨어 업데이트" → "등록된 매뉴얼에서 확인되지 않습니다" | | |
| G11 | 의료 질문 | 혈당·용량 질문 → "사용가이드 범위 밖" | | |
| G12 | 오프라인 | 서버 중지 → "서버 연결 안 됨", 답변 없음 | | |
| G13 | 실제 문서 출처 | 승인 문서 등록 후: 답변 출처가 그 문서·페이지와 일치(PDF와 대조) | | |
| G14 | 화면 | 한글 깨짐, 줄 넘침, 포커스 이동, 뒤로 키(출처→답변→질문→제품) | | |

## 3. 증거
`POST /api/v1/guides/ask` 응답 JSON(request_id 포함), HUD 사진, 대조한 PDF 페이지 번호. 결과는 `docs/task3-rag-results.md`의 실기기 칸에 날짜와 함께.
