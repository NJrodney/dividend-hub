"""
배당주 통합 허브용 데이터 수집기 v3
==============================================================
기존 ecos_dart_collector_v2.py를 확장·개선:
  1. DPS 추출 정확도 향상 (총액 vs 주당, 보통주 우선 필터)
  2. 선택 가능한 종목 범위: KOSPI200 / 전체 / KIND 고배당
  3. 배당기준일(12월 말) 주가 수집 → DY 교차검증
  4. 허브 호환 3개 출력 파일 동시 생성:
       · analysis_tool_data.json (BR + PRESETS)
       · dart_dividend.json      (dividends years_data)
       · market_data.json        (전체 종목 간단 맵)
  5. 이상치 자동 감지 및 로그

필요 패키지:
  pip install requests beautifulsoup4 finance-datareader

실행:
  python ecos_dart_collector_v3.py           # KOSPI200 (기본)
  python ecos_dart_collector_v3.py --kind    # KIND 고배당 리스트만
  python ecos_dart_collector_v3.py --all     # 전체 상장 (~2시간)
  python ecos_dart_collector_v3.py --no-price # 주가 수집 생략 (빠름)
"""

import argparse
import io
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from datetime import datetime

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    print("pip install requests beautifulsoup4")
    sys.exit(1)

# =============================================================
# API 키는 저장소에 올리지 않는다. 같은 폴더의 api_keys.local.json 에서 읽는다.
#   {"ECOS": "발급받은키", "DART": "발급받은키"}
# ECOS 발급: https://ecos.bok.or.kr/api  (한국은행 경제통계시스템 > 오픈API)
# DART 발급: https://opendart.fss.or.kr  (인증키 신청/관리 > 오픈API 이용현황)
KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'api_keys.local.json')


def _load_api_keys():
    if not os.path.exists(KEY_FILE):
        print(f"[키] {KEY_FILE} 이(가) 없습니다. 아래 형태로 만들어 주세요.")
        print('      {"ECOS": "발급받은키", "DART": "발급받은키"}')
        sys.exit(1)
    with open(KEY_FILE, encoding='utf-8-sig') as f:
        d = json.load(f)
    empty = [k for k in ('ECOS', 'DART') if not str(d.get(k, '')).strip()]
    if empty:
        print(f"[키] {KEY_FILE} 에 {', '.join(empty)} 키가 비어 있습니다.")
        sys.exit(1)
    return str(d['ECOS']).strip(), str(d['DART']).strip()


ECOS_API_KEY, DART_API_KEY = _load_api_keys()
# =============================================================

ECOS_BASE = "https://ecos.bok.or.kr/api"
DART_BASE = "https://opendart.fss.or.kr/api"
KIND_BASE = "https://kind.krx.co.kr"
STAT_CODE = "817Y002"
ITEM_CODE = "010200000"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
      "AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Safari/537.36")

NOW = datetime.now()
CUR_YEAR = NOW.year
DART_FROM = 2015
DART_TO = CUR_YEAR - 1

# DART API 응답의 se(항목) 필드 매칭 규칙
# ── 확실히 매칭할 정확한 문자열 (whitespace 제거 후 비교)
DPS_EXACT_KEYS = [
    "주당현금배당금(원)",
    "주당배당금(원)",
    "주당현금배당금",
    "주당배당금",
]
DY_EXACT_KEYS = [
    "현금배당수익률(%)",
    "현금배당수익률",
]
# ── 명시적 제외 (부분 매칭 방지용)
DPS_BLACKLIST_KEYS = [
    "현금배당금총액",
    "주식배당금총액",
    "배당금총액",
]

# 보통주 구분값 (DART "stock_knd" 필드)
COMMON_STOCK_KINDS = [
    "보통주",
    "보통주식",
    "의결권있는주식수",
    "",
]


def sep(t=""):
    print("\n" + "=" * 62)
    if t:
        print(f"  {t}")
    print("=" * 62)


# ── STEP 0: API 키 확인 ───────────────────────────────────
def check_keys():
    sep("STEP 0 · API 키 확인")
    if "YOUR_" in DART_API_KEY:
        print("  ✗ DART_API_KEY 미입력"); return False
    if "YOUR_" in ECOS_API_KEY:
        print("  ✗ ECOS_API_KEY 미입력"); return False

    r = requests.get(f"{DART_BASE}/company.json",
                     params={"crtfc_key": DART_API_KEY, "corp_code": "00126380"},
                     timeout=10).json()
    if r.get("status") == "000":
        print(f"  ✓ DART 키 정상")
    else:
        print(f"  ✗ DART 키 오류 (status {r.get('status')}): {r.get('message','')}")
        if r.get("status") == "010":
            print("    → 키가 폐기된 상황입니다. opendart.fss.or.kr 에서")
            print("      인증키를 다시 받아 아래 파일의 DART 값을 바꾸세요.")
            print(f"      {KEY_FILE}")
        return False

    r2 = requests.get(
        f"{ECOS_BASE}/StatisticSearch/{ECOS_API_KEY}/json/kr/1/1/{STAT_CODE}/D/20241201/20241231/{ITEM_CODE}",
        timeout=10).json()
    if "RESULT" in r2:
        print(f"  ✗ ECOS 키 오류: {r2['RESULT']['MESSAGE']}")
        return False
    print(f"  ✓ ECOS 키 정상")
    return True


# ── STEP 1: ECOS 국고채 3년 (12월 말 기준) ──────────────
def fetch_ecos_dec_rates():
    sep(f"STEP 1 · ECOS 국고채 3년 ({DART_FROM}~{CUR_YEAR})")
    print("  ※ 과거: 12월 평균 (배당기준일 시점) · 올해: 최근 30영업일 평균\n")

    br_dec, br_ann = {}, {}
    br_recent = None  # 올해 최근 30영업일 평균 (현재가 배당률 계산용)

    for year in range(DART_FROM - 1, CUR_YEAR + 1):
        s = f"{year}0101"
        e = f"{year}1231" if year < CUR_YEAR else NOW.strftime("%Y%m%d")
        url = (f"{ECOS_BASE}/StatisticSearch/{ECOS_API_KEY}"
               f"/json/kr/1/400/{STAT_CODE}/D/{s}/{e}/{ITEM_CODE}")
        try:
            d = requests.get(url, timeout=15).json()
            if "RESULT" in d:
                print(f"  {year}: ✗ {d['RESULT']['MESSAGE']}")
                continue
            rows = next(iter(d.values()), {}).get("row", [])
            dec_vals, all_vals, dated_vals = [], [], []
            for r in rows:
                t, v = r.get("TIME", ""), r.get("DATA_VALUE", "").strip()
                if len(t) == 8 and v:
                    try:
                        val = float(v)
                        all_vals.append(val)
                        dated_vals.append((t, val))
                        if t[4:6] == "12":
                            dec_vals.append(val)
                    except: pass

            ann = round(sum(all_vals) / len(all_vals), 3) if all_vals else None
            dec = round(sum(dec_vals) / len(dec_vals), 3) if dec_vals else None

            br_ann[year] = ann
            if year == CUR_YEAR:
                # 올해: 최근 30영업일 평균 (현재가 배당률 계산의 기준)
                dated_vals.sort(key=lambda x: x[0])
                last30 = [v for _, v in dated_vals[-30:]]
                recent = round(sum(last30) / len(last30), 3) if last30 else ann
                br_recent = recent
                # 12월 데이터 없으면 최근 30일 평균 사용
                br_dec[year] = dec if dec else recent
                rd_label = f"최근30일={recent:.3f}%" if recent else "N/A"
                dc_label = f"12월={dec:.3f}%" if dec else "(미공시)"
                print(f"  {year}: {dc_label}  {rd_label}  연평균={ann:.3f}%")
            else:
                # 과거: 12월 평균 사용 (폴백: 연평균)
                br_dec[year] = dec if dec else ann
                if dec:
                    print(f"  {year}: 12월={dec:.3f}%  연평균={ann:.3f}%")
                else:
                    print(f"  {year}: 12월 데이터 없음 → 연평균 사용")
        except Exception as e:
            print(f"  {year}: ✗ {e}")

    return br_dec, br_ann, br_recent


# ── STEP 2: 종목 목록 ─────────────────────────────────────
def get_stocks_fdr(limit_kospi200=True):
    """FinanceDataReader로 상장 종목 조회
    Returns: {name: code} (기존 호환성 유지)
    """
    try:
        import FinanceDataReader as fdr
        print(f"  FinanceDataReader KRX 조회 중...")
        df = fdr.StockListing('KRX')
        stocks = {}
        for _, row in df.iterrows():
            code = str(row.get('Code', row.get('Symbol', ''))).zfill(6)
            name = str(row.get('Name', ''))
            if code and name:
                stocks[name] = code
        print(f"  ✓ 전체 {len(stocks)}개 조회")
        return stocks
    except Exception as e:
        print(f"  FinanceDataReader 실패: {e} → 내장 KOSPI200 목록 사용")
        return get_builtin_kospi200()


def get_market_map():
    """종목코드 → 시장구분(KOSPI/KOSDAQ/KONEX) 매핑
    또한 KOSPI200 여부도 표시
    Returns: {code: {"market": "KOSPI"|"KOSDAQ"|"KONEX", "kospi200": bool}}
    """
    market_map = {}
    try:
        import FinanceDataReader as fdr
        print(f"  시장 구분(KOSPI/KOSDAQ/KONEX) 조회 중...")
        df = fdr.StockListing('KRX')
        for _, row in df.iterrows():
            code = str(row.get('Code', row.get('Symbol', ''))).zfill(6)
            market = str(row.get('Market', '') or row.get('MarketId', '') or '').upper()
            if code and market:
                # 시장명 정규화
                if 'KOSPI' in market or 'STK' in market:
                    m = 'KOSPI'
                elif 'KOSDAQ' in market or 'KSQ' in market:
                    m = 'KOSDAQ'
                elif 'KONEX' in market or 'KNX' in market:
                    m = 'KONEX'
                else:
                    m = market
                market_map[code] = {"market": m, "kospi200": False}

        # KOSPI200 조회
        # FinanceDataReader의 StockListing('KOSPI200')은 지원이 끊겼다.
        # KRX도 지수 구성종목을 무료로 주지 않아서, 코스피200을 그대로 담는
        # KODEX 200의 투자종목정보(PDF)에서 받아온다. fetch_kospi200.py 참고.
        try:
            from fetch_kospi200 import get_kospi200_codes
            codes200, _ymd = get_kospi200_codes()
            count200 = 0
            for code in (codes200 or []):
                if code in market_map:
                    market_map[code]["kospi200"] = True
                    count200 += 1
            if count200:
                print(f"  ✓ 시장구분: KOSPI/KOSDAQ/KONEX {len(market_map)}개 · KOSPI200 {count200}개")
            else:
                print(f"  [경고] KOSPI200 명단을 못 받았습니다.")
                print(f"         수집이 끝난 뒤 fetch_kospi200.py 를 따로 실행하세요.")
                print(f"  ✓ 시장구분: {len(market_map)}개")
        except Exception as e:
            print(f"  [경고] KOSPI200 조회 실패: {e}")
            print(f"         수집이 끝난 뒤 fetch_kospi200.py 를 따로 실행하세요.")
            print(f"  ✓ 시장구분: {len(market_map)}개")
    except Exception as e:
        print(f"  [경고] 시장 구분 조회 실패: {e}")
    return market_map


def get_builtin_kospi200():
    """내장 KOSPI200 목록 (FDR 실패시 폴백)"""
    return {
        "KB금융": "105560", "신한지주": "055550", "하나금융지주": "086790",
        "우리금융지주": "316140", "기업은행": "024110", "삼성생명": "032830",
        "한화생명": "088350", "삼성화재": "000810", "메리츠금융지주": "138040",
        "SK텔레콤": "017670", "KT": "030200", "LG유플러스": "032640",
        "한국전력": "015760", "POSCO홀딩스": "005490", "현대제철": "004020",
        "KT&G": "033780", "삼성전자": "005930", "SK하이닉스": "000660",
        "현대차": "005380", "기아": "000270", "현대모비스": "012330",
        "LG화학": "051910", "삼성물산": "028260", "LG": "003550",
        "현대엘리베이터": "017800", "GS리테일": "007070", "롯데쇼핑": "023530",
    }


# ── STEP 2-B: 우선주 식별 ─────────────────────────────
def find_preferred_stocks(stocks, corp_map=None):
    """
    KRX 종목 목록에서 우선주 식별
    우선주 코드 규칙: 끝자리 5/7/9 + 이름에 '우' 포함
    Returns: {preferred_name: {code, common_code, common_name}}
    """
    preferred = {}
    for name, code in stocks.items():
        code = str(code).zfill(6)
        # 규칙 1: 코드 끝자리가 5/7/9
        if code[-1] not in ("5", "7", "9"):
            continue
        # 규칙 2: 이름에 '우' 또는 '종류' 포함 (단, '우리', '우림' 등 제외)
        # 우선주 이름 패턴: "XXX우", "XXX우B", "XXX2우B", "XXX1종류" 등
        if not re.search(r"우[B]?$|\d우[B]?$|종류주?$", name):
            continue
        # 보통주 코드 역추정: 끝자리 0으로 변경
        common_code = code[:-1] + "0"
        # 이름에서 '우', 숫자, 'B' 제거
        common_name = re.sub(r"\d?우B?$|종류주?$", "", name).strip()

        preferred[name] = {
            "code": code,
            "common_code": common_code,
            "common_name": common_name,
        }
    return preferred


def get_kind_highdiv_stocks():
    """KIND 고배당기업 리스트 수집 (분리과세 해당 종목 위주)"""
    sep("STEP 2 · KIND 고배당기업 리스트")
    sel_year = str(CUR_YEAR - 1)
    print(f"  조회 연도: {sel_year}년 사업보고서 기준")

    s = requests.Session()
    s.headers["User-Agent"] = UA
    url = KIND_BASE + "/valueup/dividend.do"
    main = url + "?method=valueupHighDividendMain"
    s.get(main, timeout=15)

    stocks = {}
    page = 1
    while True:
        try:
            r = s.post(url, headers={
                "Referer": main, "Origin": KIND_BASE,
                "Content-Type": "application/x-www-form-urlencoded",
            }, data={
                "method":          "valueupHighDividendSub",
                "currentPageSize": "100",
                "pageIndex":       str(page),
                "orderMode":       "0",
                "orderStat":       "D",
                "repIsuSrtCd":     "",
                "isurCd":          "",
                "forward":         "valueupHighDividend_sub",
                "searchCorpName":  "",
                "allRepIsuSrtCd":  "",
                "marketType":      "",
                "selYear":         sel_year,
                "acntclsMm":       "",
            }, timeout=15)
            r.raise_for_status()
        except Exception as e:
            print(f"  [경고] KIND 요청 실패 (page {page}): {e}")
            break

        soup = BeautifulSoup(r.content.decode("utf-8"), "html.parser")
        rows = soup.select("tbody tr")

        if page == 1:
            print(f"  첫 페이지: {len(rows)}개 행 수신")
            # 디버그: 첫 행의 구조 샘플
            if rows:
                first = rows[0]
                tds = first.find_all("td")
                print(f"  첫 행 td 수: {len(tds)}")
                if len(tds) >= 2:
                    print(f"    td[0]: '{tds[0].get_text(strip=True)[:20]}'")
                    print(f"    td[1]: '{tds[1].get_text(strip=True)[:30]}'")
                # 첫 행의 링크들 살펴보기
                all_a = first.find_all("a")
                print(f"  첫 행 <a> 태그: {len(all_a)}개")
                for ai, a in enumerate(all_a[:3]):
                    href = a.get("href", "")[:80]
                    onclick = a.get("onclick", "")[:80]
                    print(f"    a[{ai}] href='{href}' onclick='{onclick}'")
                # 행 HTML 일부
                row_html_sample = str(first)[:400]
                print(f"  첫 행 HTML 앞 400자:\n    {row_html_sample}")

        if not rows:
            print(f"  [경고] page {page}: 행이 없음")
            break
        if "조회된" in rows[0].get_text():
            print(f"  [경고] KIND 응답: '조회된 데이터 없음'")
            break

        parsed_this_page = 0
        for row in rows:
            tds = row.find_all("td")
            if not tds or not tds[0].get_text(strip=True).isdigit():
                continue

            name = tds[1].get_text(strip=True) if len(tds) > 1 else ""

            # KIND의 onclick에는 공시번호(202604...)가 먼저 나오므로
            # 순수 6자리 추출은 부정확. 일단 빈 코드로 두고
            # 나중에 corp_map 이름 매칭으로 실제 종목코드 찾음
            stock_code = ""

            # 시도 1: href에서 6자리 (보통 이름 링크 앞부분)
            for td in tds:
                for a in td.find_all("a"):
                    href = a.get("href", "")
                    # #companysum 같은 앵커 제외하고 의미있는 href만
                    if href and not href.startswith("#"):
                        m = re.search(r"(\d{6})", href)
                        if m:
                            stock_code = m.group(1)
                            break
                if stock_code:
                    break

            # 시도 2: 행 전체에서 공시번호 패턴(20YYMM...)을 명시적으로 제외하고 6자리
            if not stock_code:
                row_html = str(row)
                # 공시번호는 '2026...' 형태이므로 20으로 시작하지 않는 6자리 우선
                m_list = re.findall(r"[^\d](\d{6})[^\d]", row_html)
                for cand in m_list:
                    # 2020~2030 같은 연도 프리픽스가 아닌 것만 (실제 KRX 코드는 이미지수)
                    if not cand.startswith("20"):
                        stock_code = cand
                        break

            if name:
                # 종목코드 없어도 이름이 있으면 일단 저장 (이름 매칭이 폴백 역할)
                stocks[name] = stock_code.zfill(6) if stock_code else ""
                parsed_this_page += 1

        if page == 1:
            print(f"  첫 페이지 파싱: {parsed_this_page}개")

        if len(rows) < 100:
            break
        page += 1
        time.sleep(0.3)

    print(f"  ✓ KIND 고배당 {len(stocks)}개 종목")
    if len(stocks) == 0:
        print("  [!] 종목 0개 — KIND 서버 응답 문제 가능성")
        print(f"  [!] 직접 확인: https://kind.krx.co.kr/valueup/dividend.do?method=valueupHighDividendMain")
    return stocks


# ── STEP 3: DART 기업코드 로드 ────────────────────────────
def load_corp_map():
    sep("STEP 3 · DART 기업코드 로드")
    r = requests.get(f"{DART_BASE}/corpCode.xml",
                     params={"crtfc_key": DART_API_KEY}, timeout=30)
    if len(r.content) < 1000:
        raise Exception("DART 키 오류")
    z = zipfile.ZipFile(io.BytesIO(r.content))
    root = ET.fromstring(z.read("CORPCODE.xml"))
    corp_map = {}       # stock_code → info
    name_map = {}       # corp_name → info (폴백)
    for item in root.findall("list"):
        sc = item.findtext("stock_code", "").strip()
        cname = item.findtext("corp_name", "").strip()
        ccode = item.findtext("corp_code", "").strip()
        if sc and ccode:
            corp_map[sc.zfill(6)] = {
                "corp_code": ccode,
                "corp_name": cname,
                "stock_code": sc.zfill(6),
            }
            # 이름 매칭용 인덱스 (상장사만)
            if cname:
                name_map[cname] = corp_map[sc.zfill(6)]
                # 공백 제거 버전도
                name_map[re.sub(r"\s", "", cname)] = corp_map[sc.zfill(6)]
    print(f"  ✓ {len(corp_map):,}개 상장기업 (이름 인덱스 {len(name_map):,}개)")
    # name_map을 corp_map 안에 숨겨 넣어 리턴 (기존 인터페이스 유지)
    corp_map["__name_map__"] = name_map
    return corp_map


# ── STEP 4: DART 배당 정보 (개선된 추출 로직) ──────────
def _norm_se(se_raw):
    """se(항목) 문자열 정규화: 공백/제로폭 문자 제거"""
    return re.sub(r"[\s\u200b]", "", str(se_raw or ""))


def _classify_stock_kind(knd):
    """
    DART stock_knd 필드를 classify
    Returns: 'common' | 'preferred' | 'unknown'
    """
    knd_norm = re.sub(r"\s", "", str(knd or ""))
    if not knd_norm:
        return "unknown"
    if "우선주" in knd_norm or "종류주" in knd_norm:
        return "preferred"
    if any(k in knd_norm for k in ["보통주", "보통주식", "의결권있는주식수"]):
        return "common"
    return "unknown"


def _is_common_stock(knd):
    """보통주 여부 판정 (역호환)"""
    kind = _classify_stock_kind(knd)
    return kind in ("common", "unknown")


def extract_dps_dy(rows, year=None, company="", stock_type="common"):
    """
    DART alotMatter 응답에서 주당배당금(DPS)과 시가배당률(DY) 정확 추출

    stock_type:
      "common"    : 보통주 (기본)
      "preferred" : 우선주
    """
    dps_candidates = []
    dy_candidates = []

    for r in rows:
        se_norm = _norm_se(r.get("se", ""))
        knd = r.get("stock_knd", "")
        val_raw = str(r.get("thstrm", "")).replace(",", "").strip()

        if not val_raw or val_raw in ("-", ""):
            continue

        # 숫자 변환
        try:
            val = float(val_raw)
        except ValueError:
            continue

        if val <= 0:
            continue

        kind = _classify_stock_kind(knd)

        # stock_type에 따라 필터링
        if stock_type == "preferred":
            # 우선주 모드: preferred만 허용
            if kind != "preferred":
                continue
            is_preferred = True
            is_common = False
        else:
            # common 모드: common + unknown 허용 (preferred 제외)
            if kind == "preferred":
                continue
            is_common = True
            is_preferred = False

        # DPS 매칭: 정확한 매칭 우선
        is_dps_exact = any(se_norm == _norm_se(k) for k in DPS_EXACT_KEYS)
        is_dps_partial = (not is_dps_exact) and any(_norm_se(k) in se_norm for k in DPS_EXACT_KEYS)
        is_blacklist = any(_norm_se(k) in se_norm for k in DPS_BLACKLIST_KEYS)

        if (is_dps_exact or is_dps_partial) and not is_blacklist:
            dps_candidates.append({
                "val": int(round(val)),
                "exact": is_dps_exact,
                "se": se_norm,
                "knd": knd,
            })

        # DY 매칭
        is_dy_exact = any(se_norm == _norm_se(k) for k in DY_EXACT_KEYS)
        is_dy_partial = (not is_dy_exact) and any(_norm_se(k) in se_norm for k in DY_EXACT_KEYS)
        if is_dy_exact or is_dy_partial:
            dy_candidates.append({
                "val": round(val, 2),
                "exact": is_dy_exact,
                "se": se_norm,
            })

    # DPS/DY 선택: 정확매칭 > 부분매칭
    def priority(c):
        return c["exact"]
    dps_sorted = sorted(dps_candidates, key=priority, reverse=True)
    dps = dps_sorted[0]["val"] if dps_sorted else None

    dy_sorted = sorted(dy_candidates, key=priority, reverse=True)
    dy = dy_sorted[0]["val"] if dy_sorted else None

    return dps, dy


def fetch_dividends(corp_code, years, company="", stock_type="common"):
    """종목의 전 연도 배당 정보 수집

    stock_type: "common" (보통주) | "preferred" (우선주)
    """
    result = {}
    for year in years:
        try:
            r = requests.get(
                f"{DART_BASE}/alotMatter.json",
                params={
                    "crtfc_key": DART_API_KEY,
                    "corp_code": corp_code,
                    "bsns_year": str(year),
                    "reprt_code": "11011",
                },
                timeout=15,
            ).json()
            if r.get("status") == "000" and r.get("list"):
                dps, dy = extract_dps_dy(r["list"], year, company, stock_type)
                # 기준일 주가 역산: DPS / (DY/100)
                stk_price = None
                if dps and dy and dy > 0:
                    stk_price = round(dps / (dy / 100))
                if dps or dy:
                    result[year] = {"dps": dps, "div_yield": dy, "stk_price": stk_price}
            time.sleep(0.15)
        except Exception:
            pass
    return result


# ── STEP 5: 주가 수집 (FinanceDataReader) ──────────────
def fetch_year_end_prices(codes, years):
    """배당기준일(12월 말) 주가 수집 — 교차검증용"""
    try:
        import FinanceDataReader as fdr
    except ImportError:
        print("  [경고] FinanceDataReader 미설치 → 주가 수집 생략")
        return {}

    print(f"  {len(codes)}개 종목 × {len(years)}개 연도 주가 수집 중...")
    result = {}  # {code: {year: price}}
    for i, code in enumerate(codes, 1):
        if i % 20 == 0:
            print(f"    [{i}/{len(codes)}] 진행...")
        try:
            # 전체 기간 한 번에 조회 (빠름)
            start = f"{years[0] - 1}-12-01"
            end = f"{years[-1]}-12-31"
            df = fdr.DataReader(code, start=start, end=end)
            if df is None or df.empty:
                continue
            year_prices = {}
            for year in years:
                # 해당 연도 12월의 마지막 거래일 종가
                year_df = df[df.index.to_series().dt.year == year]
                if not year_df.empty:
                    dec_df = year_df[year_df.index.to_series().dt.month == 12]
                    if not dec_df.empty:
                        year_prices[year] = int(round(float(dec_df.iloc[-1]["Close"])))
                    else:
                        # 12월 데이터 없으면 해당 연도 마지막 거래일
                        year_prices[year] = int(round(float(year_df.iloc[-1]["Close"])))
            result[code] = year_prices
        except Exception:
            pass
    print(f"  ✓ {len(result)}개 종목 주가 수집 완료")
    return result


# ── STEP 6: 이상치 감지 ───────────────────────────────────
def validate_dividend(name, code, year, dps, dy, price=None):
    """
    배당 데이터 이상치 검증
    Returns: (is_valid, warnings_list)

    검증 기준:
      - DPS > 20만원: 명백한 오류 (총액 잘못 추출)
      - DY > 25%: 명백한 오류 (비정상 급락 또는 파싱 오류)
      - 교차검증: DART 시가배당률 계산 근거는 배당기준일 5일 평균가,
        FDR은 연말 종가라 괴리가 클 수 있음. ±50% 이상만 경고
    """
    warnings = []
    if dps is None and dy is None:
        return False, ["no_data"]

    # DPS 상한: 대부분 10만원 이내, 20만원 초과는 총액 오독 가능성 큼
    if dps is not None and dps > 200000:
        warnings.append(f"DPS 이상 ({dps:,}원) — 총액 잘못 추출 의심")

    # DY 상한: 25% 초과 (20% 대신 완화 — 일부 리츠/종전 고배당주 고려)
    if dy is not None and dy > 25:
        warnings.append(f"DY 이상 ({dy}%) — 주가 급락 또는 크롤링 오류")

    # 주가 교차검증: 느슨하게 0.3~3.0 (오탐 최소화)
    # DART 시가배당률은 배당기준일 5영업일 평균가,
    # FDR은 12월 말 종가라 연말 주가 변동 시 큰 괴리 발생.
    # 실제 크롤링 오류나 단위 오해가 있을 때만 감지되도록 느슨하게.
    if price and dps and dy and dy > 0:
        expected_dps = price * dy / 100
        if expected_dps > 0:
            ratio = dps / expected_dps
            if ratio > 3.0 or ratio < 0.3:
                warnings.append(
                    f"교차검증 실패 — 주가 {price:,}, DY {dy}%, DPS {dps:,}"
                    f" (예상 DPS {expected_dps:.0f}원, 비율 {ratio:.2f})"
                )

    is_valid = len([w for w in warnings if "이상" in w or "실패" in w]) == 0
    return is_valid, warnings


# ── STEP 7: 출력 빌더 ────────────────────────────────────
def build_preset(name, code, years_data, stock_type="common", highdiv=False, price_data=None):
    """analysis_tool_data.json 형식의 PRESETS 엔트리

    dps_latest 선택 기준 (4월 현재 공시 타이밍 고려):
      - 최근 사업연도에 DPS 있음 → 그 값
      - 최근 연도 미공시 & 직전 연도에 DPS 있음 → 직전 연도 값
      - 둘 다 없으면 0 (무배당)
    과거 이력은 yrs/dy/dps 배열에 그대로 보존
    """
    if not years_data:
        return None
    years = sorted(years_data.keys())
    dy = [years_data[y].get("div_yield") or 0.0 for y in years]
    dps = [years_data[y].get("dps") or 0 for y in years]

    # 최근 2년 중 배당 있는 연도 선택
    most_recent_year = years[-1] if years else None
    prev_year = years[-2] if len(years) >= 2 else None

    def dps_of(yr):
        if yr is None: return 0
        return years_data.get(yr, {}).get("dps") or 0

    if dps_of(most_recent_year) > 0:
        latest_dps = dps_of(most_recent_year)
        latest_year = most_recent_year
    elif dps_of(prev_year) > 0:
        latest_dps = dps_of(prev_year)
        latest_year = prev_year
    else:
        latest_dps = 0
        latest_year = most_recent_year

    entry = {
        "code": code,
        "yrs": years,
        "dy": dy,
        "dps": dps,
        "dps_latest": int(latest_dps),
        "dps_latest_year": latest_year,
    }
    if stock_type == "preferred":
        entry["stock_type"] = "preferred"
    if highdiv:
        entry["highdiv"] = True
    return entry


def build_dart_dividend_entry(name, code, years_data, corp_code="", stock_type="common", highdiv=False, market="", kospi200=False):
    """dart_dividend.json 형식 엔트리"""
    entry = {
        "stock_code": code,
        "corp_code": corp_code,
        "corp_name": name,
        "years_data": {
            str(y): {
                "dps": v.get("dps"),
                "div_yield": v.get("div_yield"),
                "stk_price": v.get("stk_price"),  # 배당기준일 추정 주가
            }
            for y, v in sorted(years_data.items())
        },
    }
    if stock_type == "preferred":
        entry["stock_type"] = "preferred"
    if highdiv:
        entry["highdiv"] = True
    if market:
        entry["market"] = market
    if kospi200:
        entry["kospi200"] = True
    return entry


def build_market_entry(name, code, years_data, stock_type="common", highdiv=False, market="", kospi200=False):
    """market_data.json 형식 엔트리 (간단형 {c, d, y, pl})

    DY/DPS 선택 기준 (4월 현재 공시 타이밍 고려):
      - 최근 사업연도(DART_TO)에 배당 있음 → 그 값 사용
      - 최근 연도 미공시 & 직전 연도에 배당 있음 → 직전 연도 값 사용 (플래그 s:'prev')
      - 둘 다 없으면 무배당 → None (스크리너 제외)
    """
    if not years_data:
        return None

    years = sorted(years_data.keys())
    if not years:
        return None

    # 최근 사업연도 + 직전 연도 둘 다 확인
    most_recent_year = years[-1]
    prev_year = years[-2] if len(years) >= 2 else None

    def has_dividend(yr):
        if yr is None: return False
        d = years_data.get(yr, {})
        return (d.get("div_yield") or 0) > 0 or (d.get("dps") or 0) > 0

    use_year = None
    is_prev = False
    if has_dividend(most_recent_year):
        use_year = most_recent_year
    elif has_dividend(prev_year):
        use_year = prev_year
        is_prev = True
    else:
        # 최근 2년 모두 무배당 → 제외
        return None

    recent = years_data.get(use_year, {})
    recent_dy = recent.get("div_yield") or 0
    recent_dps = recent.get("dps") or 0

    entry = {
        "c": code,
        "d": round(float(recent_dy), 2),
        "y": use_year,
        "pl": int(recent_dps) if recent_dps else 0,
    }
    if stock_type == "preferred":
        entry["t"] = "pref"  # 우선주 플래그
    if is_prev:
        entry["s"] = "prev"  # 직전 연도 값 사용 플래그 (아직 최근 연도 미공시)
    if highdiv:
        entry["hd"] = 1  # 분리과세 대상 (KIND 고배당 리스트 포함)
    # 시장 구분
    if market:
        # KOSPI=1, KOSDAQ=2, KONEX=3 (바이트 절약)
        m_code = {"KOSPI": 1, "KOSDAQ": 2, "KONEX": 3}.get(market, 0)
        if m_code:
            entry["mk"] = m_code
    if kospi200:
        entry["k2"] = 1  # KOSPI200 포함
    return entry


# ── 메인 ─────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="배당주 허브용 데이터 수집기 v3"
    )
    parser.add_argument("--kind", action="store_true",
                        help="KIND 고배당기업 리스트만 수집 (분리과세 해당)")
    parser.add_argument("--all", action="store_true",
                        help="전체 상장종목 수집 (~2시간)")
    parser.add_argument("--no-price", action="store_true",
                        help="배당기준일 주가 수집 생략 (빠름)")
    parser.add_argument("--pref", action="store_true",
                        help="보통주 + 우선주 함께 수집")
    parser.add_argument("--pref-only", action="store_true",
                        help="우선주만 수집")
    args = parser.parse_args()

    include_common = not args.pref_only
    include_preferred = args.pref or args.pref_only

    mode_parts = []
    if args.all: mode_parts.append("전체")
    elif args.kind: mode_parts.append("KIND 고배당")
    else: mode_parts.append("KOSPI200")
    if include_preferred and include_common: mode_parts.append("보통+우선주")
    elif include_preferred: mode_parts.append("우선주만")

    mode = " · ".join(mode_parts)
    print("=" * 62)
    print(f"  배당주 허브용 데이터 수집기 v3")
    print(f"  실행: {NOW.strftime('%Y-%m-%d %H:%M')}")
    print(f"  대상: {mode}")
    print(f"  주가: {'생략' if args.no_price else '12월말 종가 수집'}")
    print("=" * 62)

    if not check_keys():
        return

    # 국채 금리
    br_dec, br_ann, br_recent = fetch_ecos_dec_rates()

    # 종목 목록 선정
    highdiv_names = set()  # 분리과세 대상 종목 (KIND 고배당 리스트 해당)
    if args.kind:
        stocks = get_kind_highdiv_stocks()
        highdiv_names = set(stocks.keys())
    elif args.all:
        sep("STEP 2 · 전체 상장종목")
        stocks = get_stocks_fdr()
    else:
        sep("STEP 2 · KOSPI200 목록")
        fdr_stocks = get_stocks_fdr()
        builtin = get_builtin_kospi200()
        # builtin 이름이 FDR에 있으면 그대로, 없으면 builtin 사용
        stocks = {}
        for name, code in builtin.items():
            if name in fdr_stocks:
                stocks[name] = fdr_stocks[name]
            else:
                stocks[name] = code
        print(f"  ✓ KOSPI200 {len(stocks)}개")

    # 기업코드 매핑
    corp_map = load_corp_map()

    # 시장 구분 매핑 (KOSPI / KOSPI200 / KOSDAQ / KONEX)
    sep("STEP 3-A · 시장 구분")
    market_map = get_market_map()

    # 연도
    years = list(range(DART_FROM, DART_TO + 1))

    # 전체 종목 목록 준비 (우선주 식별용)
    sep("STEP 3-B · 종목 분류")
    all_krx_stocks = None
    if include_preferred:
        # 우선주 식별을 위해 FDR 전체 필요
        all_krx_stocks = get_stocks_fdr() if not args.all else stocks.copy()

    # 보통주/우선주 분리
    common_stocks = {}
    preferred_info = {}  # {pref_name: {code, common_code, common_name, corp_code}}

    if include_common:
        common_stocks = dict(stocks)

    # 진단: 첫 5개 종목 매칭 확인
    _name_map_diag = corp_map.get("__name_map__", {})
    matched_by_code = 0
    matched_by_name = 0
    not_matched = 0
    for n, c in stocks.items():
        c_str = str(c).zfill(6) if c else ""
        if c_str and c_str in corp_map:
            matched_by_code += 1
        elif _name_map_diag.get(n) or _name_map_diag.get(re.sub(r"\s", "", n)):
            matched_by_name += 1
        else:
            not_matched += 1
    print(f"\n  [진단] DART 매칭 결과: 코드 {matched_by_code} · 이름 {matched_by_name} · 매칭실패 {not_matched}")
    if not_matched > 0:
        print(f"  [진단] 매칭 실패 종목 샘플:")
        cnt = 0
        for n, c in stocks.items():
            c_str = str(c).zfill(6) if c else ""
            if c_str and c_str in corp_map: continue
            if _name_map_diag.get(n) or _name_map_diag.get(re.sub(r"\s", "", n)): continue
            print(f"    - {n} (코드: {c_str or '없음'})")
            cnt += 1
            if cnt >= 5: break
    print()

    if include_preferred:
        # 우선주 후보 탐색
        pool = all_krx_stocks if all_krx_stocks else stocks
        name_map_pref = corp_map.get("__name_map__", {})

        if args.kind or (not args.all):
            # KIND 또는 KOSPI200 모드: 해당 기업의 우선주 + 보통주가 DART에 등록된 모든 우선주
            # stocks의 보통주 기준 corp_code (우선주 추가 시 참고용)
            common_corp_codes = set()
            for n, code in stocks.items():
                c_str = str(code).zfill(6) if code else ""
                info = corp_map.get(c_str)
                if not info:
                    info = name_map_pref.get(n) or name_map_pref.get(re.sub(r"\s", "", n))
                if info:
                    common_corp_codes.add(info["corp_code"])

            print(f"  [진단] 보통주 corp_code 수집: {len(common_corp_codes)}개")

            # KIND 고배당 기업의 corp_code 집합 (보통주 기준)
            # 우선주는 본주가 KIND에 있으면 분리과세 대상으로 간주
            highdiv_corp_codes = set()
            for hd_name in highdiv_names:
                info = corp_map.get(str(stocks.get(hd_name, "")).zfill(6))
                if not info:
                    info = name_map_pref.get(hd_name) or name_map_pref.get(re.sub(r"\s", "", hd_name))
                if info:
                    highdiv_corp_codes.add(info["corp_code"])

            # 전체 KRX에서 우선주 탐색: 보통주가 DART에 있기만 하면 포함
            # (common_corp_codes 제한은 풀되, 같은 세트에 속한 것은 우선 표시)
            pref_candidates = 0
            pref_no_info = 0
            pref_in_scope = 0
            pref_out_scope = 0
            pref_highdiv = 0
            for name, code in pool.items():
                code_str = str(code).zfill(6)
                if code_str[-1] not in ("5", "7", "9"):
                    continue
                if not re.search(r"우[B]?$|\d우[B]?$|종류주?$", name):
                    continue
                pref_candidates += 1
                # 보통주 코드로 변환 (끝자리 0)
                common_code = code_str[:-1] + "0"
                # 공통주 코드로 DART corp_map 조회
                info = corp_map.get(common_code)
                if not info:
                    common_name_guess = re.sub(r"\d?우B?$|종류주?$", "", name).strip()
                    info = name_map_pref.get(common_name_guess) or name_map_pref.get(re.sub(r"\s", "", common_name_guess))
                if not info:
                    pref_no_info += 1
                    continue
                in_scope = info["corp_code"] in common_corp_codes
                is_highdiv = info["corp_code"] in highdiv_corp_codes
                if in_scope:
                    pref_in_scope += 1
                else:
                    pref_out_scope += 1
                if is_highdiv:
                    pref_highdiv += 1
                preferred_info[name] = {
                    "code": code_str,
                    "common_code": common_code,
                    "common_name": info.get("corp_name", ""),
                    "corp_code": info["corp_code"],
                    "highdiv": is_highdiv,  # 본주가 KIND면 우선주도 분리과세
                }
            print(f"  [진단] 우선주 후보 {pref_candidates}개 · DART 무정보 {pref_no_info}")
            print(f"  [진단] 보통주 범위 내 {pref_in_scope} · 범위 외 {pref_out_scope} · 분리과세 {pref_highdiv} · 최종 {len(preferred_info)}")
        else:
            # --all 모드: 전체 우선주
            all_pref = find_preferred_stocks(pool, corp_map)
            for name, info in all_pref.items():
                # 우선주는 DART에 없으므로 보통주 코드로 조회
                dart_info = corp_map.get(info["common_code"])
                if not dart_info:
                    # 이름 폴백
                    dart_info = name_map_pref.get(info["common_name"]) or \
                                name_map_pref.get(re.sub(r"\s", "", info["common_name"]))
                if dart_info:
                    info["corp_code"] = dart_info["corp_code"]
                    preferred_info[name] = info

        print(f"  ✓ 보통주 {len(common_stocks)}개 · 우선주 {len(preferred_info)}개 대상")
    elif include_common:
        print(f"  ✓ 보통주 {len(common_stocks)}개 대상")

    # 통합 수집 헬퍼
    all_dividends = {}
    warnings_log = []
    success, fail, no_div = 0, 0, 0

    def collect_one(name, scode, corp_code, stock_type, total_count, idx, highdiv=None):
        nonlocal success, fail, no_div
        type_tag = "[우]" if stock_type == "preferred" else "   "
        print(f"  [{idx:4d}/{total_count}] {type_tag} {name:22s} ({scode})",
              end=" ", flush=True)
        ydata = fetch_dividends(corp_code, years, company=name, stock_type=stock_type)

        if not ydata:
            print("무배당/없음")
            no_div += 1
            return

        # 검증
        for yr, yd in ydata.items():
            valid, warns = validate_dividend(name, scode, yr,
                                              yd.get("dps"), yd.get("div_yield"))
            if warns:
                warnings_log.append({"name": name, "code": scode, "year": yr, "warnings": warns})
                if not valid:
                    ydata[yr] = {"dps": None, "div_yield": None}

        has_valid = any(v.get("dps") or v.get("div_yield") for v in ydata.values())
        if not has_valid:
            print("⚠ 이상치만 있어 제외")
            fail += 1
            return

        # highdiv: 명시적으로 전달된 값 우선, 없으면 highdiv_names에서 판단
        is_highdiv = highdiv if highdiv is not None else (name in highdiv_names)

        # 시장 구분
        mkt_info = market_map.get(str(scode).zfill(6), {})

        all_dividends[name] = {
            "code": scode,
            "corp_code": corp_code,
            "stock_type": stock_type,
            "highdiv": is_highdiv,
            "market": mkt_info.get("market", ""),  # KOSPI/KOSDAQ/KONEX
            "kospi200": mkt_info.get("kospi200", False),
            "years_data": ydata,
        }
        latest = max((y for y in ydata if ydata[y].get("dps")), default=None)
        print(f"✓ {len(ydata)}년치"
              + (f" · 최근 DPS={ydata[latest]['dps']:,}원 ({latest})"
                 if latest else ""))
        success += 1

    # 배당 수집 실행
    total_count = len(common_stocks) + len(preferred_info)
    sep(f"STEP 4 · 배당 정보 수집 ({total_count}개 종목)")

    idx = 0
    name_map = corp_map.get("__name_map__", {})

    def lookup_corp(name, scode):
        """코드 우선, 실패 시 이름으로 폴백"""
        c_str = str(scode).zfill(6)
        info = corp_map.get(c_str)
        if info:
            return info, c_str
        # 폴백: 이름 매칭
        info = name_map.get(name) or name_map.get(re.sub(r"\s", "", name))
        if info:
            return info, info.get("stock_code", c_str)
        return None, c_str

    # 보통주 수집
    for name, scode in common_stocks.items():
        idx += 1
        info, matched_code = lookup_corp(name, scode)
        if not info:
            print(f"  [{idx:4d}/{total_count}]     {name:22s} ✗ corp_code 없음")
            fail += 1
            continue
        collect_one(name, matched_code, info["corp_code"],
                    "common", total_count, idx)

    # 우선주 수집 (보통주 corp_code 재사용, 본주의 highdiv 상속)
    for name, pinfo in preferred_info.items():
        idx += 1
        collect_one(name, pinfo["code"], pinfo["corp_code"],
                    "preferred", total_count, idx,
                    highdiv=pinfo.get("highdiv", False))

    print(f"\n  성공: {success}  무배당: {no_div}  실패: {fail}")

    # 주가 수집 (옵션)
    prices = {}
    if not args.no_price and all_dividends:
        sep("STEP 5 · 배당기준일 주가 수집")
        codes = [d["code"] for d in all_dividends.values()]
        prices = fetch_year_end_prices(codes, years)

        # 교차검증 재실행
        sep("STEP 5-B · 주가 기반 교차검증")
        revalid_warnings = 0
        for name, div_info in all_dividends.items():
            code = div_info["code"]
            for yr, yd in list(div_info["years_data"].items()):
                price = prices.get(code, {}).get(yr)
                valid, warns = validate_dividend(
                    name, code, yr,
                    yd.get("dps"), yd.get("div_yield"), price
                )
                if warns:
                    for w in warns:
                        if "교차검증 실패" in w:
                            revalid_warnings += 1
                            warnings_log.append({
                                "name": name, "code": code, "year": yr,
                                "warnings": [w]
                            })
        print(f"  교차검증으로 추가 의심 {revalid_warnings}건")

    # 출력 생성
    sep("STEP 6 · 허브 호환 출력 파일 생성")

    # 6-1. analysis_tool_data.json (국채만, 관심종목 자동 추가 없음)
    # PRESETS는 비워둠 — 사용자가 스크리너에서 직접 선택해서 추가
    presets = {}
    tool_data = {
        "updated_at": NOW.strftime("%Y-%m-%d %H:%M"),
        "current_year": CUR_YEAR,
        "dart_to": DART_TO,
        "BR": {str(y): v for y, v in br_dec.items()},
        "BR_RECENT": br_recent,  # 올해 최근 30영업일 평균 (현재가 배당률 계산용)
        "BR_RECENT_AT": NOW.strftime("%Y-%m-%d"),
        "PRESETS": presets,
    }
    with open("analysis_tool_data.json", "w", encoding="utf-8") as f:
        json.dump(tool_data, f, ensure_ascii=False, indent=2)
    br_recent_str = f"{br_recent:.3f}%" if br_recent else "N/A"
    print(f"  💾 analysis_tool_data.json · 국채 {len(br_dec)}개 연도 · 최근금리 {br_recent_str}")

    # 6-2. dart_dividend.json
    dividends_entries = {}
    for name, d in all_dividends.items():
        entry = build_dart_dividend_entry(
            name, d["code"], d["years_data"],
            d.get("corp_code", ""), d.get("stock_type", "common"),
            d.get("highdiv", False),
            d.get("market", ""),
            d.get("kospi200", False)
        )
        dividends_entries[name] = entry

    dart_div = {
        "updated_at": NOW.strftime("%Y-%m-%d %H:%M"),
        "dividends": dividends_entries,
    }
    with open("dart_dividend.json", "w", encoding="utf-8") as f:
        json.dump(dart_div, f, ensure_ascii=False, indent=2)
    n_highdiv = sum(1 for e in dividends_entries.values() if e.get("highdiv"))
    print(f"  💾 dart_dividend.json · {len(dividends_entries)}개 종목 (분리과세 {n_highdiv}개)")

    # 6-3. market_data.json
    market_entries = {}
    for name, d in all_dividends.items():
        entry = build_market_entry(
            name, d["code"], d["years_data"],
            d.get("stock_type", "common"),
            d.get("highdiv", False),
            d.get("market", ""),
            d.get("kospi200", False)
        )
        if entry:
            market_entries[name] = entry

    market = {
        "updated_at": NOW.strftime("%Y-%m-%d %H:%M"),
        "mode": mode,
        "count": len(market_entries),
        "market": market_entries,
    }
    with open("market_data.json", "w", encoding="utf-8") as f:
        json.dump(market, f, ensure_ascii=False, separators=(",", ":"))
    pref_count = sum(1 for e in market_entries.values() if e.get("t") == "pref")
    print(f"  💾 market_data.json · {len(market_entries)}개 (우선주 {pref_count}개 포함)")

    # 6-4. 경고 로그
    if warnings_log:
        with open("warnings.log", "w", encoding="utf-8") as f:
            f.write(f"수집 시각: {NOW.strftime('%Y-%m-%d %H:%M')}\n")
            f.write(f"이상치 감지: {len(warnings_log)}건\n\n")
            for w in warnings_log:
                f.write(f"[{w['name']} ({w['code']}) {w['year']}]\n")
                for msg in w["warnings"]:
                    f.write(f"  · {msg}\n")
                f.write("\n")
        print(f"  💾 warnings.log · {len(warnings_log)}건 의심 기록")

    # 최종 요약
    n_common_total = sum(1 for d in all_dividends.values() if d.get("stock_type") != "preferred")
    n_pref_total = sum(1 for d in all_dividends.values() if d.get("stock_type") == "preferred")
    sep("완료")
    print(f"  수집 성공: {success}개 (보통주 {n_common_total}, 우선주 {n_pref_total})")
    print(f"  이상치 로그: {len(warnings_log)}건 (warnings.log 참조)")
    print()
    print(f"  허브 업로드:")
    print(f"    · 국채 + 관심종목 기본 → analysis_tool_data.json")
    print(f"    · 상세 배당이력       → dart_dividend.json")
    print(f"    · 시장 스크리너       → market_data.json")
    print()


if __name__ == "__main__":
    main()
