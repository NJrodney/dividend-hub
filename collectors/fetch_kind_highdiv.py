"""
KIND 분리과세(고배당) 플래그 빠른 패치 스크립트
==================================================
KIND에서 고배당기업 리스트만 받아서 기존 market_data.json과
dart_dividend.json에 `hd: 1` / `highdiv: true` 플래그만 추가합니다.

특징:
  ✓ DART 배당 조회 생략 (분리과세 플래그만 업데이트)
  ✓ 주가 조회 생략
  ✓ 우선주도 본주 기준으로 자동 상속
  ✓ 1분 이내 완료

사용법:
  python fetch_kind_highdiv.py

입력: market_data.json, dart_dividend.json (같은 폴더)
출력: 두 파일에 분리과세 플래그 추가해서 덮어쓰기

필요 패키지:
  pip install requests beautifulsoup4
"""

import sys
import os
import re
import json
import time
from datetime import datetime

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    print("=" * 60)
    print("  [설치 필요] pip install requests beautifulsoup4")
    print("=" * 60)
    sys.exit(1)


MARKET_FILE = "market_data.json"
DART_DIV_FILE = "dart_dividend.json"
KIND_BASE = "https://kind.krx.co.kr"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
      "AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Safari/537.36")
NOW = datetime.now()
CUR_YEAR = NOW.year


def get_kind_highdiv_stocks(debug=False):
    """KIND 고배당기업 리스트 수집 (분리과세 해당)"""
    sel_year = str(CUR_YEAR - 1)
    print(f"  조회 연도: {sel_year}년 사업보고서 기준")

    s = requests.Session()
    s.headers["User-Agent"] = UA
    url = KIND_BASE + "/valueup/dividend.do"
    main = url + "?method=valueupHighDividendMain"
    s.get(main, timeout=15)

    stocks = {}   # {name: stock_code}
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

        if not rows or "조회된" in rows[0].get_text():
            break

        for row in rows:
            tds = row.find_all("td")
            if not tds or not tds[0].get_text(strip=True).isdigit():
                continue

            name = tds[1].get_text(strip=True) if len(tds) > 1 else ""
            stock_code = ""

            # href에서 6자리 추출
            for td in tds:
                for a in td.find_all("a"):
                    href = a.get("href", "")
                    if href and not href.startswith("#"):
                        m = re.search(r"(\d{6})", href)
                        if m:
                            stock_code = m.group(1)
                            break
                if stock_code:
                    break

            # 폴백: 공시번호(20...) 제외한 6자리
            if not stock_code:
                row_html = str(row)
                m_list = re.findall(r"[^\d](\d{6})[^\d]", row_html)
                for cand in m_list:
                    if not cand.startswith("20"):
                        stock_code = cand
                        break

            if name:
                stocks[name] = stock_code.zfill(6) if stock_code else ""

        if len(rows) < 100:
            break
        page += 1
        time.sleep(0.3)

    # 디버그: 처음 10개 샘플 출력
    if debug and stocks:
        print("  [디버그] 처음 10개 종목 샘플:")
        for i, (nm, cd) in enumerate(list(stocks.items())[:10]):
            print(f"    {i+1}. {repr(nm)} → 코드 {repr(cd) if cd else '(없음)'}")
        codes_found = sum(1 for c in stocks.values() if c)
        print(f"  [디버그] 코드 추출: {codes_found}/{len(stocks)}개")

    return stocks


def main():
    print("=" * 62)
    print("  KIND 분리과세 플래그 빠른 패치")
    print("=" * 62)

    # ────── 1. KIND 조회 ──────
    print("\n[1/3] KIND 고배당기업 리스트 조회 중...")
    t0 = time.time()
    highdiv = get_kind_highdiv_stocks(debug=True)
    elapsed = time.time() - t0
    print(f"  ✓ KIND 고배당 {len(highdiv)}개 종목 ({elapsed:.1f}초)")

    if not highdiv:
        print("\n  [오류] KIND에서 종목을 받지 못했습니다.")
        print("  네트워크 또는 KIND 서버 상태를 확인하세요.")
        return

    # 이름 정규화 (공백 제거 등) 및 종목코드 세트 구축
    highdiv_names = set(highdiv.keys())
    highdiv_names_norm = {re.sub(r"\s", "", n): n for n in highdiv.keys()}
    highdiv_codes = set(c for c in highdiv.values() if c)

    # ────── 2. market_data.json 업데이트 ──────
    print(f"\n[2/3] {MARKET_FILE} 업데이트 중...")
    if not os.path.exists(MARKET_FILE):
        print(f"  [경고] {MARKET_FILE} 파일이 없습니다. 건너뜀.")
    else:
        with open(MARKET_FILE, "r", encoding="utf-8") as f:
            market = json.load(f)

        market_entries = market.get("market", market)

        # 디버그: market_data 샘플 출력
        print("  [디버그] market_data.json 처음 10개 종목 샘플:")
        for i, (nm, info) in enumerate(list(market_entries.items())[:10]):
            code = info.get("c", "") if isinstance(info, dict) else ""
            print(f"    {i+1}. {repr(nm)} (c={repr(code)})")

        # 매칭 샘플: KIND 첫 10개가 market에 있는지 확인
        print("\n  [디버그] KIND 이름으로 market 직접 매칭 시도 (처음 5개):")
        for i, nm in enumerate(list(highdiv_names)[:5]):
            in_market = nm in market_entries
            norm_nm = re.sub(r"\s", "", nm)
            in_market_norm = any(re.sub(r"\s", "", k) == norm_nm for k in market_entries.keys())
            print(f"    KIND '{nm}' → market 직접매칭 {in_market}, 공백제거매칭 {in_market_norm}")

        # 1차: 이름으로 매칭 (보통주 위주)
        matched_common = 0
        matched_by_name_norm = 0
        matched_by_code = 0

        # 보통주 corp 이름 → code 매핑 (우선주 상속용)
        common_code_to_name = {}  # {code: name}
        for name, info in market_entries.items():
            if not isinstance(info, dict):
                continue
            code = info.get("c")
            if code and info.get("t") != "pref":  # 보통주만
                common_code_to_name[code] = name

        # 고배당 대상 보통주의 코드 집합 (우선주 상속용)
        highdiv_common_codes = set()

        for name, info in market_entries.items():
            if not isinstance(info, dict):
                continue
            code = info.get("c")
            is_pref = info.get("t") == "pref"

            # 이미 분리과세면 건너뜀
            if info.get("hd"):
                if not is_pref:
                    highdiv_common_codes.add(code)
                continue

            matched = False

            if not is_pref:
                # 보통주: 이름 또는 코드로 매칭
                in_names = name in highdiv_names
                norm = re.sub(r"\s", "", name)
                in_names_norm = norm in highdiv_names_norm
                in_codes = code in highdiv_codes if code else False

                # 첫 10개 보통주 디버그 (처음 몇 건만)
                if matched_common + matched_by_name_norm + matched_by_code < 3 and (in_names or in_names_norm or in_codes):
                    print(f"    [루프 디버그] name={repr(name)} code={repr(code)} is_pref={is_pref}")
                    print(f"      in_highdiv_names={in_names}, in_norm={in_names_norm}, in_codes={in_codes}")

                if in_names:
                    matched = True
                    matched_by_name_norm += 1
                elif in_names_norm:
                    matched = True
                    matched_by_name_norm += 1
                elif in_codes:
                    matched = True
                    matched_by_code += 1

                if matched:
                    info["hd"] = 1
                    matched_common += 1
                    highdiv_common_codes.add(code)

        print(f"  ✓ 보통주 {matched_common}개 매칭 (이름 {matched_by_name_norm}, 코드 {matched_by_code})")

        # 2차: 우선주 상속 (본주 코드 = 우선주코드 끝자리 0)
        matched_pref = 0
        for name, info in market_entries.items():
            if not isinstance(info, dict):
                continue
            if info.get("t") != "pref":
                continue
            if info.get("hd"):  # 이미 설정
                continue

            code = info.get("c", "")
            if len(code) == 6:
                # 보통주 코드 추정: 끝자리 0
                common_code = code[:-1] + "0"
                if common_code in highdiv_common_codes:
                    info["hd"] = 1
                    matched_pref += 1

        print(f"  ✓ 우선주 {matched_pref}개 본주 상속")

        # 메타 업데이트 + 저장
        market["highdiv_updated_at"] = NOW.strftime("%Y-%m-%d %H:%M")
        with open(MARKET_FILE, "w", encoding="utf-8") as f:
            json.dump(market, f, ensure_ascii=False, separators=(",", ":"))
        print(f"  💾 저장 완료 (보통주 {matched_common} + 우선주 {matched_pref} = {matched_common + matched_pref}개 분리과세)")

    # ────── 3. dart_dividend.json 업데이트 ──────
    print(f"\n[3/3] {DART_DIV_FILE} 업데이트 중...")
    if not os.path.exists(DART_DIV_FILE):
        print(f"  [경고] {DART_DIV_FILE} 파일이 없습니다. 건너뜀.")
    else:
        with open(DART_DIV_FILE, "r", encoding="utf-8") as f:
            dart_div = json.load(f)

        dividends = dart_div.get("dividends", {})

        # 보통주 corp_code 수집 (우선주 상속용)
        highdiv_corp_codes = set()
        matched_common = 0

        for name, info in dividends.items():
            if not isinstance(info, dict):
                continue
            is_pref = info.get("stock_type") == "preferred"
            if info.get("highdiv"):
                if not is_pref and info.get("corp_code"):
                    highdiv_corp_codes.add(info["corp_code"])
                continue

            if not is_pref:
                code = info.get("stock_code", "")
                matched = False
                if name in highdiv_names:
                    matched = True
                elif re.sub(r"\s", "", name) in highdiv_names_norm:
                    matched = True
                elif code in highdiv_codes:
                    matched = True

                if matched:
                    info["highdiv"] = True
                    matched_common += 1
                    if info.get("corp_code"):
                        highdiv_corp_codes.add(info["corp_code"])

        print(f"  ✓ 보통주 {matched_common}개 매칭")

        # 우선주 상속 (같은 corp_code면 분리과세 대상)
        matched_pref = 0
        for name, info in dividends.items():
            if not isinstance(info, dict):
                continue
            if info.get("stock_type") != "preferred":
                continue
            if info.get("highdiv"):
                continue
            if info.get("corp_code") in highdiv_corp_codes:
                info["highdiv"] = True
                matched_pref += 1

        print(f"  ✓ 우선주 {matched_pref}개 본주 상속")

        dart_div["highdiv_updated_at"] = NOW.strftime("%Y-%m-%d %H:%M")
        with open(DART_DIV_FILE, "w", encoding="utf-8") as f:
            json.dump(dart_div, f, ensure_ascii=False, indent=2)
        print(f"  💾 저장 완료 (보통주 {matched_common} + 우선주 {matched_pref} = {matched_common + matched_pref}개 분리과세)")

    # ────── 완료 ──────
    total_elapsed = time.time() - t0
    print()
    print("=" * 62)
    print(f"  ✓ 완료 · 총 소요시간 {total_elapsed:.1f}초")
    print("=" * 62)
    print()
    print("  👉 허브에서 아래 순서로 업로드하세요:")
    print("     1. analysis_tool_data.json (이전 파일 그대로)")
    print("     2. dart_dividend.json (방금 업데이트됨)")
    print("     3. market_data.json (방금 업데이트됨)")
    print()
    print("  👉 관심종목 화면의 '동기화' 버튼을 눌러 반영하세요.")
    print()


if __name__ == "__main__":
    main()
