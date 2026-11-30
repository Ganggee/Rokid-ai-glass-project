# Task 4 — 업무일지 데이터 정책 (PoC)

> 저장소는 **Public**입니다. 실제 직원·환자·거래처 정보, 실제 음성 녹취, 병원 장비 사진, 토큰, 내보낸 파일은 커밋하지 않습니다.

## 1. 무엇을 수집하고 무엇을 하지 않는가
| 항목 | 수집 | 비고 |
|---|---|---|
| 사진 | 사용자가 누를 때만 1장씩, 최대 3장 | 상시 촬영·녹화 없음. EXIF/GPS 제거 후 재인코딩 |
| 음성 | **파일 저장 안 함** | 기기 STT 결과 텍스트만 서버로(`raw_transcript`) |
| 텍스트 | 원문(`raw_transcript`)과 수정본(`edited_transcript`) 분리 | 최대 2000자 |
| 위치(GPS) | **수집 안 함** | 사진 EXIF GPS도 제거. 장소는 사람이 입력한 텍스트만 |
| 연락처·주변 사람 음성 | 수집 안 함 | |
| 작성자 | 가명 ID(`WORKLOG_AUTHOR_ID`, 기본 `poc-user-1`) | 실명 아님 |

## 2. 보관 기간 (설정값)
| 대상 | 기본 | 설정 | 처리 |
|---|---|---|---|
| 확정 안 된 초안 | 24시간 | `WORKLOG_DRAFT_TTL_HOURS` | 사진 포함 완전 삭제 |
| 사진 파일 | 업로드 후 14일 | `WORKLOG_PHOTO_RETENTION_DAYS` | 파일 삭제, 메타(크기·SHA·시각)만 남음 |
| 소프트 삭제된 기록 | 7일 | `WORKLOG_DELETED_KEEP_DAYS` | 행·이력 완전 삭제 (사진은 삭제 즉시 지움) |
| 확정 기록 텍스트 | 삭제 요청 전까지 | — | `DELETE`(soft/hard) |

정리는 서버 시작 시 1회 자동, 그리고 `python scripts/purge_worklogs.py --apply` 또는 관리자 화면 "보관정책 적용".

## 3. 접근
- 모든 `/api/v1/worklogs*`는 Bearer 토큰 필요(기존 `require_token`). 사진은 인증된 `GET /worklogs/{id}/photos/{pid}`로만, `Cache-Control: no-store`.
- `/admin/worklogs` HTML에는 데이터가 없음. 토큰은 브라우저 sessionStorage에만. 사진은 토큰으로 받아 blob URL로 표시.
- 서버 접근 로그(`api_logs`)에는 메서드·경로·상태·시간만. 본문·토큰·사진은 남지 않음(테스트로 확인).
- 사진 파일 경로는 API 응답에 노출하지 않음(`url`만).
- **운영 환경 공개 배포는 사용자 승인 전 하지 않음.** 외부에서 접근해야 하면 `docs/task1-device-checklist.md`의 HTTPS/터널 방식 + 토큰 교체.

## 4. 외부 AI 제공자
- 기본 `WORKLOG_LLM_PROVIDER=none`: 외부로 아무것도 보내지 않음.
- 설정하면 **텍스트만**(원문 최대 2000자 + 규칙 초안) 공급자에게 전송. **사진은 보내지 않음.**
- 사진은 `WORKLOG_VISION_PROVIDER`(기본 `none`)를 따로 켜고, 사람이 "사진 AI 분석 후 정리"를 누른 경우에만 전송. 민감 표시 사진은 제외. 결과는 후보일 뿐 사람이 옮겨야 기록됨.
- 키는 서버 `.env`에만. `aiui-agent/lib/config.js`·AIX·Git에 넣지 않음.
- 공급자의 데이터 보관·학습 사용 조건을 먼저 확인. 환자·실명이 들어간 원문은 보내지 말 것.
- 기기 `LanguageModel`(`mode=device_llm`)을 쓰면 원문이 Rokid 호스트 경로로 전송될 수 있음(경로·보관 정책은 Rokid 문서에 없음 → 확인 필요).

## 5. 시험 자료 규칙
- 장소는 "DEMO 전시장 B홀" 같은 가상 이름, 장비는 DEMO 키트, 사진은 생성 이미지·빈 식판·데모 키트만.
- 실제 의료 현장 촬영은 PoC 완료 기준이 아님. 허가 없는 병원·환자·거래처 정보 사용 금지.
- `is_demo` 기본 true(`WORKLOG_IS_DEMO`). 실제 업무 기록을 시작할 때만 false로 바꾸고, 그 전에 이 정책을 다시 검토.

## 6. 사람이 보이는 사진
- 업로드 단계에서 얼굴 자동 감지는 하지 않음(미구현). 촬영 전 HUD 문구와 체크리스트로 안내.
- 확정 후라도 "이 사진 제거"(관리자 화면, 또는 `DELETE /photos/{pid}` + `confirmed`)로 즉시 삭제, 이력에 사유 기록.
