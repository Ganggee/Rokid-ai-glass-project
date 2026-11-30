# Task 1 P1-C — LOT/유효기간 구조 평가

> 결론: **현재 PoC는 "제품 1행 = LOT 1개·유효기간 1개"입니다. 다중 LOT 재고를 지원한다고 말하지 않습니다.**
> 실제 운영에서 같은 제품의 여러 LOT가 동시에 선반에 있다면 별도 테이블이 필요합니다(아래 3절). 이번 과업에서는 만들지 않았습니다.

## 1. 지금 되는 것
| 기능 | 방법 | 한계 |
|---|---|---|
| 제품의 LOT·유효기간 표시 | `products.lot_no`, `products.expiration_date` (Excel 열과 같음) | 한 값만 |
| 유효기간 경고 | `GET /api/v1/inventory/alerts`, `/products/{id}/status` — 지남 / `EXPIRY_WARNING_DAYS`(기본 60일) 이내 임박 / 날짜 해석 불가 | 제품 행의 날짜 기준. 섞여 있는 LOT 중 가장 빠른 날짜는 알 수 없음 |
| LOT로 제품 찾기 | `GET /api/v1/inventory/lots/{lot_no}` | 제품 행의 **현재** lot_no만 일치 |
| QR의 LOT 확인 | DEMO 라벨 `RDP1|P=…|L=…` 해석 시 DB의 LOT와 다르면 `lot_mismatch` 경고 | 경고만. LOT별 차감 없음 |
| 낮은 재고 | `PUT /products/{id}/low-stock-threshold` (서버 전용 설정, Excel 열 아님) | 제품 합계 기준 |

## 2. 다중 LOT가 필요한지 판단하는 질문 (사용자 확인 필요)
1. 같은 제품의 서로 다른 LOT가 동시에 보관되는가? (예: 센서 LOT A 5개 + LOT B 15개)
2. 사용 기록에 "어느 LOT를 썼는지"가 필요한가? (회수·리콜 추적, 선입선출 감사)
3. 실제 라벨(GS1 등)에 LOT·유효기간이 인쇄되어 있고 카메라로 읽을 수 있는가? (현재 GS1은 **감지만**, 해석 NOT VERIFIED)

셋 다 "아니오"면 현재 구조로 충분합니다. 하나라도 "예"면 3절이 필요합니다.

## 3. 필요할 때의 설계안 (미구현, 제안)
- 새 테이블 `stock_lots(product_id, lot_no, expiration_date, qty CHECK(qty>=0), PRIMARY KEY(product_id, lot_no))` — additive.
- `products.stock_qty`는 `SUM(stock_lots.qty)`와 같게 유지(같은 트랜잭션), 기존 API·Excel은 합계를 계속 사용.
- `inventory_transactions`에 `lot_no` 열 추가(nullable, additive). 사용 시 LOT를 QR에서 읽거나 HUD에서 선택, 없으면 가장 빠른 유효기간(FEFO) 제안 → **사람이 확인**.
- Excel: `lots` 시트를 따로 두는 방식 검토. 현재 3-way 병합은 제품 단위라 LOT 단위 병합은 새로 설계·시험해야 함.
- 기존 데이터 이전: 각 제품의 현재 (lot_no, expiration_date, stock_qty)를 한 행으로 복사 — 삭제 없음.
- 예상 작업: 백엔드·마이그레이션·테스트 2–3일, Excel LOT 시트 병합 2–3일, HUD LOT 선택 1–2일 + 실기기 확인.

## 4. 근거
- `backend/tests/test_task1_ops.py` (BACKEND PASS): 유효기간 규칙, 알림, LOT 조회, 낮은 재고, 실사.
- `backend/tests/test_task1_recognition.py`: RDP1 LOT 불일치.
