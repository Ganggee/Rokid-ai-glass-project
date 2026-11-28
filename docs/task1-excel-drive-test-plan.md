# Task 1 — Excel 동기화: 클라우드 드라이브 실측 시험 계획

> 상태: **NOT VERIFIED.** 이 저장소의 자동 테스트는 로컬 디스크(같은 폴더)에서만 돌았습니다.
> OneDrive·Google Drive·SharePoint 동기화 폴더에서는 한 번도 실행하지 않았습니다. 아래 시험을 하기 전에는
> "드라이브에서 동작함"이라고 쓰지 마세요.

## 0. 원칙
- **운영용 엑셀 금지.** 회사에서 쓰는 원본(수식·서식 포함)을 `INVENTORY_XLSX_PATH`로 지정하지 마세요.
  빈 시험용 폴더에서 시작하고, 서버가 처음 만든 `inventory.xlsx`만 사용합니다.
- 서버 DB(SQLite)가 기준입니다. Excel은 거울(mirror)이며, 서버가 언제 만든 파일인지(export_id) 모르는 파일은 덮어쓰지 않습니다.
- 시험 데이터는 `sample-data/`의 DEMO 제품만 사용합니다.

## 1. 알려진 비보존 제약 (숨기지 않음)
내보내기는 DB 값으로 **새 통합문서**를 만듭니다. 그래서 사람이 넣은 다음 항목은 다음 내보내기 때 사라집니다.

| 항목 | 결과 | 대응 |
|---|---|---|
| 추가 시트(예: `메모`) | 삭제 | 교체 직전 원본 1부를 `<DB 폴더>/excel_backups/inventory-not-preserved-*.xlsx`에 보관(최근 20개) |
| inventory 시트의 추가 열(예: `memo`) | 삭제 | 같음 |
| 수식 | 값으로 바뀜(추가 시트의 수식은 시트와 함께 삭제). 계산값 없는 수식은 오류 행으로 거부 | 같음 + 관리 화면 "수식 오류" 표시 |
| 굵게·기울임·밑줄·채우기, 열 너비, 셀 병합, 메모(코멘트), 데이터 유효성, 조건부 서식 | 삭제 | 같음 |
| 거래 시트(`transactions`) 편집 | 반영 안 됨(읽기 전용, 매번 새로 씀) | 시트 1행에 안내 |

- 관리 화면 `/admin/inventory-sync`에 "유지되지 않은 내용" 알림과 백업 파일 이름이 뜹니다. "확인함"을 눌러야 사라집니다(백업은 남음).
- "Preview changes"에서는 반영 **전에** "Will NOT be preserved by the export" 표가 보입니다.
- 근거: `backend/tests/test_task1_excel_reliability.py` (BACKEND PASS, 로컬 디스크).

## 2. 준비
1. 시험용 동기화 폴더를 만든다: 예) `C:\Users\<나>\OneDrive\RokidPoC-TEST\`
2. `.env`: `INVENTORY_XLSX_PATH=C:\Users\<나>\OneDrive\RokidPoC-TEST\inventory.xlsx`, `INVENTORY_XLSX_POLL_SECONDS=5`
3. 서버 시작 → 몇 초 후 `inventory.xlsx`가 생기는지 확인. 관리 화면에서 상태 `ok` 확인.
4. 두 번째 PC(또는 웹 Excel/Google Sheets)에서 같은 폴더를 연다.

## 3. 시험 항목
기록: 각 항목마다 시각, 기대, 실제, 관리 화면 캡처, `GET /api/v1/inventory/excel-sync/status` JSON.

| # | 시나리오 | 기대 결과 |
|---|---|---|
| D1 | 안경/API로 1개 사용 | 서버 19, 수 초~수십 초 뒤 드라이브의 파일도 19. 지연 시간 기록 |
| D2 | 두 번째 PC Excel에서 재고 +5 저장 | 서버 24(이력 adjust 1). 다시 내보낸 파일 24 |
| D3 | Excel로 파일을 연 채 안경에서 사용 | 상태 `pending_locked`, "파일 잠금: 열려 있음", "내보내기 지연 N초". 파일을 닫으면 자동 저장. 수치 역전 없음 |
| D4 | Excel에서 +5 저장과 같은 순간 안경에서 -1 | 결과 24(양쪽 반영, "양쪽 병합" 1) 또는 needs_review. **절대 20/25 등 한쪽 유실 아님** |
| D5 | 두 PC에서 동시에 다른 값 저장 → 드라이브가 `inventory (PC-이름).xlsx` 같은 충돌 사본 생성 | 충돌 사본은 무시되고 "충돌 사본" 표시. 원본만 병합 |
| D6 | 굵게·열 너비·추가 시트 `메모`(수식 `=1+1`) 넣고 저장 → 안경에서 1개 사용 | 재고 값 병합, 서식·시트 삭제, 백업 파일 생성, 알림 표시 |
| D7 | 재고 칸에 `=20+1` 입력(웹 Excel) | 계산값이 저장되면 21로 반영(수식은 값으로 바뀜). 계산값이 없으면 "수식 오류" 1, needs_review |
| D8 | 드라이브 일시정지 상태로 사용 3회 → 재개 | 서버는 즉시 3회 반영. 재개 후 파일 최종값 일치, 중복 없음 |
| D9 | 오래된 사본(며칠 전 파일)을 덮어 저장 | 사용 기록이 되살아나지 않음(기준 스냅숏 병합) 또는 blocked + 해결 버튼 |
| D10 | Google Drive: Sheets로 열어 수정 후 xlsx로 저장되는지 / Google 형식으로 바뀌는지 | Google 형식(.gsheet)으로 바뀌면 **지원 안 함**으로 기록 |

## 4. 판정
- 모두 기대대로면 해당 드라이브를 "D1–D10 PASS (날짜, 드라이브 클라이언트 버전)"으로 `docs/poc-results.md`에 기록.
- 하나라도 수치 역전·유실이 있으면 **사용 중지**하고 status JSON과 `excel_sync_events`를 첨부해 보고.
- 지연(D1) 중앙값·최대값을 함께 적습니다. 실측 전에는 지연 목표를 약속하지 않습니다.
