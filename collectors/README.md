# 데이터 수집기

허브가 읽는 JSON 3개(`analysis_tool_data.json`, `dart_dividend.json`, `market_data.json`)를
만드는 스크립트입니다. 서버와 같은 폴더가 아니어도 되고, 실행한 폴더에 JSON을 씁니다.

## 먼저 할 일 — API 키

스크립트와 같은 폴더에 `api_keys.local.json` 을 만듭니다. 저장소에는 올라가지 않습니다.

```json
{
  "ECOS": "발급받은키",
  "DART": "발급받은키"
}
```

- ECOS (한국은행 국고채 금리): https://ecos.bok.or.kr/api 에서 오픈API 인증키 신청
- DART (배당 공시): https://opendart.fss.or.kr 에서 인증키 신청.
  이미 계정이 있으면 인증키 신청/관리 > 오픈API 이용현황 에서 확인.
  재발급 버튼은 없고, 마이페이지 > 탈퇴하기 로 탈퇴 후 재가입해야 새 키가 나옵니다.

## 필요한 패키지

```
pip install requests finance-datareader beautifulsoup4 pandas xlrd
```

## 스크립트

| 스크립트 | 걸리는 시간 | 하는 일 |
|---|---|---|
| `fetch_br_recent.py` | 10초 | 국고채 3년 금리만 갱신 → `analysis_tool_data.json` |
| `ecos_dart_collector_v3.py --kind --pref` | 15분 | 전체 재수집 → JSON 3개 모두 새로 만듦 |
| `fetch_all_prices.py` | 5~10분 | 현재가(`cp`) 채우기 → `market_data.json` |
| `fetch_kind_highdiv.py` | 1분 | 분리과세 플래그만 갱신 (더하기만, 지우지 않음) |
| `fetch_kospi200.py` | 10초 | 코스피200 표시(`k2`) 갱신 → `market_data.json` |

`ecos_dart_collector_v3.py` 의 인자는 `--kind`, `--all`, `--no-price`, `--pref`, `--pref-only` 입니다.

## 실행 순서 주의

`ecos_dart_collector_v3.py` 는 `market_data.json` 을 처음부터 새로 만들기 때문에 현재가(`cp`)가
날아갑니다. 전체 재수집을 돌린 뒤에는 반드시 `fetch_all_prices.py` 를 다시 돌려야 합니다.

```
python ecos_dart_collector_v3.py --kind --pref
python fetch_all_prices.py
```

윈도우 콘솔이 cp949 면 한글 출력에서 멈출 수 있습니다. `python -X utf8 <스크립트>` 로 돌리세요.

## 코스피200 명단

KRX 는 지수 구성종목을 무료로 주지 않습니다. `data.krx.co.kr` 은 로그인이 필요하고,
`index.krx.co.kr` 은 구매 요청으로 안내합니다. FinanceDataReader 의
`StockListing('KOSPI200')` 도 지원이 끊겼습니다.

그래서 `fetch_kospi200.py` 는 코스피200을 그대로 담는 ETF 인 KODEX 200 의
투자종목정보(PDF)를 씁니다. 운용사가 매일 공시하는 공개 자료이고 로그인이 없습니다.
명단이 180~220개 범위를 벗어나면 자료가 깨진 것으로 보고 파일을 고치지 않습니다.

코스피200은 해마다 6월·12월에 바뀝니다. 그때 다시 돌리면 됩니다.

## 알려진 문제

- `fetch_kind_highdiv.py` 는 종목명으로 매칭하기 때문에 사명이 바뀌면 못 찾습니다.
  (예: 에스에프에이 → SFA, 케이카 → KG모빌리티플랫폼, 코윈테크 → 코윈로보틱스)
- `dart_debug.py` 등 이 폴더에 없는 디버그 스크립트들은 실행 즉시 `dart_dividend.json` 을
  결과로 덮어씁니다. 진단 목적으로 돌리지 마세요.
