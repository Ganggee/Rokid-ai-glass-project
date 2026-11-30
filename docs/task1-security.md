# Task 1 — 토큰·보안 현황과 개선안

## 1. 현재 방식 (사실)
- 서버는 `/api/v1/*` 모든 요청에 `Authorization: Bearer <API_TOKEN>`을 요구합니다(`backend/app/deps.py`, `hmac.compare_digest`). `/health`와 관리 화면 HTML(`/admin/*`, 데이터 없음)만 공개입니다.
- 토큰은 **하나**입니다. 같은 토큰으로 조회, 차감(`/use`), import commit, Excel resolve, 식사 사진 업로드까지 전부 할 수 있습니다.
- 안경 쪽 토큰은 `aiui-agent/lib/config.js`에 평문으로 들어가고, `scripts/configure_agent.py`로 채운 뒤 **AIX 패키지 안에 그대로 포함**됩니다. AIX나 안경의 리소스 파일에 접근할 수 있는 사람은 토큰을 꺼낼 수 있다고 가정해야 합니다.
- Git에는 빈 값으로만 커밋됩니다. AIUI 하네스의 정적 검사(`committed config.js has no server URL or token`)와 CI가 이를 확인합니다. `.env`는 `.gitignore` 대상입니다.
- 서버 로그(`api_logs`)에는 메서드·경로·상태·시간만 남고, 토큰·본문·사진은 남지 않습니다. 기기 점검 기록(`device_reports`)은 사진을 저장하지 않고, 음성 원문은 100자에서 자릅니다.
- 요청 횟수 제한(rate limit)은 없습니다.

## 2. 위험
| 위험 | 영향 | 현재 완화 |
|---|---|---|
| AIX에서 토큰 추출 | 재고 차감·import·Excel 덮어쓰기까지 가능 | PoC 전용 토큰, 시험 후 교체 |
| 토큰이 Git에 커밋됨 | 공개 저장소에서 유출 | 빈 값 커밋 + CI 검사 |
| HTTP(평문)로 운용 | 같은 네트워크에서 토큰 탈취 | 문서상 HTTPS 권장(방법 A/B) |
| 터널 주소 공유 | 누구나 서버에 접근 시도 | 토큰 필수, 터널은 시험 중에만 |
| 무차별 대입 | 토큰 추측 | 32바이트 이상 임의값 권장, 실패는 `api_logs` 401로 확인 가능 |

## 3. PoC 운용 수칙 (지금 바로 적용)
1. 시험 전용 토큰을 새로 만듭니다: `python -c "import secrets; print(secrets.token_urlsafe(32))"`. 회사 다른 시스템의 비밀값을 재사용하지 마세요.
2. `.env`의 `API_TOKEN`과 `configure_agent.py --token`에 같은 값을 넣고, 시험이 끝나면 **서버 토큰을 바꿉니다**. 배포된 AIX의 토큰은 그 순간 무효가 됩니다.
3. 패키징이 끝나면 `python scripts\configure_agent.py --reset`을 실행하고 `git status`로 config.js가 변경 목록에 없는지 확인합니다.
4. 서버는 HTTPS(방법 A/B)로만 노출하고, 시험이 없을 때는 터널을 끕니다.
5. 실제 회사 재고 파일과 Excel 동기화 경로는 저장소 밖에 둡니다(`sample-data/real/`, `data/`는 gitignore).

## 4. 개선안 (다음 단계, 미구현)
| 단계 | 내용 | 효과 |
|---|---|---|
| ① 권한 분리 | `DEVICE_TOKEN`(조회·`/use`·`device-reports`·사진 업로드)과 `ADMIN_TOKEN`(import commit, `excel-sync` apply/resolve, 관리 화면)을 나눕니다. ADMIN_TOKEN이 없으면 지금처럼 하나로 동작하게 해 하위 호환을 지킵니다 | AIX에서 토큰이 새어도 import·Excel 덮어쓰기는 막힘 |
| ② 기기별 토큰 | 서버에 `device_tokens(id, label, hash, scopes, revoked_at)` 표를 둡니다. 기기마다 다른 토큰을 쓰고 하나만 폐기할 수 있습니다 | 분실·유출 기기만 차단 |
| ③ 짧은 수명 토큰 | 페어링 코드(예: 6자리, 5분) → 기기 토큰 발급 → 기기 저장소(`wx.setStorageSync`)에 보관합니다. AIX에는 토큰을 넣지 않습니다 | 패키지에 비밀값이 남지 않음 |
| ④ 요청 제한 | `/use`·인증 실패에 IP·토큰별 rate limit을 겁니다 | 무차별 대입·오작동 루프 억제 |
| ⑤ 감사 | `inventory_transactions.source`에 기기 라벨을 기록하고 관리 화면에서 조회합니다 | 누가 차감했는지 추적 |

①은 서버 변경만으로 가능하고 기존 테스트 구조와 맞습니다. ③은 안경 UI에 페어링 화면이 필요하므로 실기기 검증 후 진행하는 것이 맞습니다.
