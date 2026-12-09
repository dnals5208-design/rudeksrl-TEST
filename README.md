# 경단기 경쟁사 모니터링 파이프라인 (해커스 경찰용)

**해커스 경찰** 관점에서 경쟁사 **경단기(`gyung.conects.com`)**의 랜딩 페이지, 프리패스 가격, 배너·이벤트, 클라이언트 사이드 A/B 테스트(ABT), 그리고 구글 광고 투명성 센터(`(주)에스티유니타스`) 집행 소재를 GitHub Actions + Git Diff로 자동 추적하고 Google Sheets로 동기화하는 저장소입니다.

## 주요 기능

1. **랜딩·프로모션·가격 스냅샷 & Git Diff**
   - `gyung.conects.com` 메인, 경찰채용/승진/간부 프리패스, T-PASS, 이벤트 목록 수집
   - 동적 노이즈(타임스탬프·랜덤 쿼리·중복 UI)를 제거하고 정렬된 JSON으로 저장해 유의미한 변동만 Git Diff에 기록
2. **클라이언트 사이드 ABT 탐지 & 트래커 감시**
   - 쿠키·로컬 스토리지가 초기화된 다중 클린 세션(기본 6회) 접속으로 DOM/가격/CTA 해시 분기 탐지
   - 실험 툴(Optimizely, VWO, Hackle, Amplitude 등), `dataLayer`, 실험 의심 쿠키 및 마케팅 픽셀 추적
3. **구글 광고 투명성 센터 추적 (`(주)에스티유니타스`)**
   - `SearchCreatives` RPC와 프리뷰 `content.js`를 수동 수신하여(광고 클릭 없음) 포맷, 최초/최종 노출일, 생존일수, 경단기 키워드 매칭 소재를 추출
4. **생존 일수(Longevity) & Google Sheets 동기화**
   - 배너·이벤트·가격·구글 소재의 최초/최근 관측일과 생존일수를 `reports/longevity_state.json`에 누적
   - `시트1`, `배너_이벤트`, `가격_CTA`, `구글광고`, `변경이력` 탭 자동 업데이트

## 디렉터리 구조

```text
.
├── .github/workflows/monitor.yml   # 일 3회(KST 09:00, 15:00, 21:00) 자동 실행 워크플로
├── targets.yaml                    # 감시 대상 URL, ABT 세션 수, 키워드, 시트 URL 설정
├── requirements.txt
├── scripts/
│   ├── models.py                   # Strict Typed 데이터 모델 & 직렬화/검증
│   ├── collect_landing.py          # 랜딩 수집, 노이즈 제거, 다중 세션 ABT 탐지
│   ├── collect_google_ads.py       # 구글 광고 투명성 센터 수집 (클릭 없음)
│   ├── diff_and_report.py          # 스냅샷 Diff, 생존일수 집계, 마크다운 리포트 생성
│   ├── run_monitor.py              # 전체 파이프라인 실행 엔트리포인트
│   └── sync_gsheet.py              # Google Sheets 동기화
├── snapshots/                      # 정규화된 최신 스냅샷 JSON (Git Diff 대상)
├── reports/
│   ├── LATEST_REPORT.md            # 최신 한국어 요약 리포트
│   ├── longevity_state.json        # 항목별 최초/최근 관측일 및 생존일수 DB
│   └── change_log.jsonl            # 누적 변경 이력 (Diff 이벤트)
└── tests/
    └── test_monitor.py             # 단위 테스트
```

## 로컬 수동 실행

```bash
pip install -r requirements.txt
playwright install chromium
python scripts/run_monitor.py
```

구글 시트까지 로컬에서 동기화하려면 서비스 계정 JSON 경로를 지정합니다:

```powershell
$env:GOOGLE_SERVICE_ACCOUNT_FILE = "c:\path\to\service_account.json"
python scripts/sync_gsheet.py
```

## GitHub Actions에서 Google Sheets 연동하기

GitHub 저장소의 **Settings → Secrets and variables → Actions → New repository secret**에서 아래 Secret을 추가하면 원격 스케줄 실행 시에도 구글 시트가 자동 업데이트됩니다.

- Name: `GOOGLE_SERVICE_ACCOUNT_JSON`
- Value: Google 서비스 계정 JSON 키 파일 전체 내용 (시트에 편집 권한이 있는 계정)

> 참고: `GOOGLE_SERVICE_ACCOUNT_JSON` Secret이 등록되지 않은 경우에도 `sync_gsheet.py`는 경고만 출력하고 정상 종료하므로 GitHub 스냅샷/리포트 커밋은 계속 동작합니다.
