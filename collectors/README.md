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
| `fetch_valuation.py` | 20분 | EPS·BPS·배당성향 + 현재 PER·PBR → JSON 2개 |

`ecos_dart_collector_v3.py` 의 인자는 `--kind`, `--all`, `--no-price`, `--pref`, `--pref-only` 입니다.
`fetch_valuation.py` 는 `--dart`(연도별만), `--now`(현재값만), `--prune`(BPS 걸러내기만),
`--limit N`(시험용) 입니다. 인자가 없으면 세 단계를 차례로 다 합니다.

## 실행 순서 주의

`ecos_dart_collector_v3.py` 는 `market_data.json` 과 `dart_dividend.json` 을 처음부터 새로
만들기 때문에 현재가(`cp`)와 BPS 가 날아갑니다. 전체 재수집을 돌린 뒤에는 아래 순서로
다시 채워야 합니다.

```
python ecos_dart_collector_v3.py --kind --pref
python fetch_all_prices.py
python fetch_kospi200.py
python fetch_valuation.py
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

## EPS·BPS·PER·PBR

허브의 상대가치 화면에 손으로 넣던 값입니다. `fetch_valuation.py` 가 채웁니다.

연도별 EPS 와 배당성향은 DART 배당 공시(`alotMatter`)에 들어 있습니다. 수집기가 배당을
받을 때 쓰는 바로 그 표에 `(연결)주당순이익(원)`, `(연결)현금배당성향(%)` 줄이 있습니다.
한 번 부르면 당기·전기·전전기 3개 연도가 오므로 종목당 4번이면 2015~현재가 채워집니다.

연도별 BPS 는 `자본총계 ÷ 주식수` 로 구합니다. 자본총계는 DART 주요계정
(`fnlttSinglAcnt`), 주식수는 같은 배당 표의 `당기순이익 ÷ 주당순이익` 입니다.
연결 자본총계라 비지배지분이 섞여 있어 BPS 가 조금 높게 나옵니다.

PER·PBR 밴드는 허브가 화면에서 계산합니다. `그 해 주가 ÷ 그 해 EPS(또는 BPS)` 이고,
주가는 `dart_dividend.json` 의 `stk_price`(배당기준일 주가 역산값)를 씁니다. 그 해 공시
기준 그대로여서 액면분할이 있어도 주가와 EPS 의 기준이 어긋나지 않습니다. 다만 배당을
주지 않은 해에는 주가가 없어 그 해는 밴드에서 빠집니다.

현재값은 네이버에서 받습니다. 키가 필요 없습니다. 실적 기준(trailing) PER·EPS 를 쓰고,
추정값(`cper`, `ceps`)도 받아 두지만 밴드와 기준이 달라 자동으로 쓰지는 않습니다.

마지막으로 BPS 를 걸러냅니다. 주식수를 역산하는 과정에서 지배주주 몫과 전체가 섞여
있는 회사(지주회사 등)는 주식수가 몇 배씩 틀립니다. 그 해 PBR 을 지금 PBR(네이버)과
맞춰 보고 4배 넘게 벌어지면 그 종목 BPS 를 전부 지웁니다. PBR 은 비율이라 액면분할에는
영향이 없어서, 분할한 종목이 억울하게 걸리지는 않습니다. 2026-12-05 기준 16종목이
걸러졌고 662종목이 남았습니다. EPS 와 배당성향은 지우지 않습니다.

## 알려진 문제

- 액면분할한 종목은 과거 EPS·BPS 가 분할 전 기준이라 EPS 차트에 계단이 생깁니다.
  PER·PBR 밴드는 비율이라 영향이 없습니다.
- 배당을 주지 않은 해는 주가가 없어 밴드 점이 빠집니다. PER 점이 3개 이상인 종목은
  602개, PBR 점이 3개 이상인 종목은 567개입니다.
- 이익이 거의 없던 해는 PER 이 수백으로 찍힙니다. 실제 값이라 지우지 않았습니다.
  적정주가는 중앙값으로 계산하기 때문에 한두 해가 튀어도 흔들리지 않습니다.
- DART 주요계정은 회사에 따라 최근 3년치만 있습니다(신한지주 등). 그런 종목은
  PBR 점이 3개뿐입니다. EPS 는 배당 공시에서 받으므로 11년치가 다 있습니다.
- `fetch_kind_highdiv.py` 는 종목명으로 매칭하기 때문에 사명이 바뀌면 못 찾습니다.
  (예: 에스에프에이 → SFA, 케이카 → KG모빌리티플랫폼, 코윈테크 → 코윈로보틱스)
- `dart_debug.py` 등 이 폴더에 없는 디버그 스크립트들은 실행 즉시 `dart_dividend.json` 을
  결과로 덮어씁니다. 진단 목적으로 돌리지 마세요.
