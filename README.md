# 경단기 경쟁사 모니터링 파이프라인 (해커스 경찰용)

**해커스 경찰** 관점에서 경쟁사 **경단기(`gyung.conects.com`)**의 랜딩 페이지, 프리패스 가격, 배너·이벤트, 클라이언트 사이드 A/B 테스트(ABT), 그리고 구글 광고 투명성 센터(`(주)에스티유니타스`) 집행 소재를 GitHub Actions + Git Diff로 자동 추적하고 Google Sheets로 동기화하는 저장소입니다.

## 수집 구조 (하이브리드 운영)

경단기(`gyung.conects.com`)는 **해외 IP(GitHub Actions 기본 러너) 접속 시 `403 Forbidden`을 반환**하며, 구글 광고 투명성 센터(`adstransparency.google.com`)는 해외 IP에서도 정상 수집됩니다. 이를 고려해 안전하게 분리 동작합니다:

1. **GitHub Actions (`.github/workflows/monitor.yml`, 일 3회 KST 09:00·15:00·21:00):**
   - `LANDING_PROXY_URL` Secret이 없으면 자동으로 `--only google_ads` 모드로 실행되어 기존 한국 IP 랜딩 스냅샷을 **보존한 채** 구글 광고 투명성 센터만 갱신합니다.
   - 한국 프록시 Secret(`LANDING_PROXY_URL`)을 등록하면 Actions에서도 `--only all`로 전체 수집합니다.
   - HTTP 403/차단 페이지는 실패(`status_ok=false`)로 차단해 기존 정상 스냅샷을 덮어쓰지 않습니다.
2. **한국 IP 로컬 PC 동기화 (`scripts/run_local_sync.ps1`):**
   - Windows 작업 스케줄러 또는 수동 실행으로 경단기 랜딩 6개 페이지(가격·배너·이벤트·ABT) + 구글 광고 + 구글 시트 동기화 + GitHub 푸시까지 한 번에 수행합니다.

## 주요 기능

1. **랜딩·프로모션·가격 스냅샷 & Git Diff**
   - `gyung.conects.com` 메인, 경찰채용/승진/간부 프리패스, T-PASS, 이벤트 목록 수집
   - 동적 노이즈(타임스탬프·`_gl`·랜덤 쿼리·중복 UI)를 제거하고 정렬된 JSON으로 저장해 유의미한 변동만 Git Diff에 기록
2. **클라이언트 사이드 ABT 탐지 & 트래커 감시**
   - 쿠키·로컬 스토리지가 초기화된 다중 클린 세션(기본 6회) 접속으로 DOM/가격/CTA 해시 분기 탐지
   - 실험 툴(Optimizely, VWO, Hackle, Amplitude 등), `dataLayer`, 실험 의심 쿠키 및 마케팅 픽셀 추적
3. **구글 광고 투명성 센터 추적 (`(주)에스티유니타스`)**
   - `SearchCreatives` RPC와 프리뷰 `content.js`를 수동 수신하여(광고 클릭 없음) 포맷, 최초/최종 노출일, 생존일수, 경단기 키워드 매칭 소재를 추출
4. **생존 일수(Longevity) & Google Sheets 동기화**
   - 배너·이벤트·가격·구글 소재의 최초/최근 관측일과 생존일수를 `reports/longevity_state.json`에 누적
   - `시트1`, `배너_이벤트`, `가격_CTA`, `구글광고`, `변경이력` 탭 자동 업데이트

## 로컬 수동 실행

```powershell
# 전체 수집 + 구글 시트 동기화 + GitHub 푸시 (한국 IP PC)
powershell -ExecutionPolicy Bypass -File scripts/run_local_sync.ps1

# 개별 실행
python scripts/run_monitor.py --only all        # 랜딩 + 구글 광고
python scripts/run_monitor.py --only landing    # 경단기 랜딩만
python scripts/run_monitor.py --only google_ads # 구글 광고만
```

## GitHub Actions Secret 설정 (선택)

GitHub 저장소의 **Settings → Secrets and variables → Actions → New repository secret**에서 추가할 수 있습니다:

- `GOOGLE_SERVICE_ACCOUNT_JSON`: Google 서비스 계정 JSON 키 전체 내용 (원격 시트 자동 동기화용)
- `LANDING_PROXY_URL`: 한국 주거용/고정 프록시 URL (예: `http://user:pass@host:port`, 등록 시 Actions에서도 경단기 랜딩 직접 수집)
